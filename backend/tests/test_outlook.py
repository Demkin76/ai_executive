import json,time
import httpx,pytest
from sqlalchemy import select
from app import outlook,integrations
from app.db import SessionLocal
from app.models import Integration,Action,CalendarEvent
from app.security import encrypt,decrypt
from app.services import prepare_action,approve,drain

CLIENT='2ff92d77-2dab-44f0-818d-c99469bd8080'


def test_device_login_encryption_isolation_and_service_selection(ctx,monkeypatch):
    c,b,state,profiles=ctx;pid=profiles[0]['id']
    assert c.put(b+'/integrations/outlook',json={'config':{'client_id':CLIENT}}).status_code==200
    responses=[(200,{'device_code':'private-device','user_code':'ABCD','verification_uri':'https://microsoft.com/devicelogin','expires_in':900,'interval':5}),
               (200,{'access_token':'private-access','refresh_token':'private-refresh','expires_in':3600,'scope':'User.Read Mail.Read Mail.Send Calendars.ReadWrite'})]
    monkeypatch.setattr(outlook,'oauth_request',lambda *a:responses.pop(0))
    monkeypatch.setattr(outlook,'request',lambda *a,**k:{'mail':'test@outlook.com'})
    result=c.post(b+'/outlook/login').json()
    assert result['user_code']=='ABCD' and 'private' not in json.dumps(result)
    assert c.post(b+'/outlook/poll').json()['status']=='pending'
    with SessionLocal() as db:
        row=db.scalar(select(Integration).where(Integration.profile_id==pid,Integration.kind=='outlook'))
        assert 'private-device' not in row.encrypted_secrets
        secrets=decrypt(row.encrypted_secrets);secrets['pending']['next_poll']=0;row.encrypted_secrets=encrypt(secrets);db.commit()
    assert c.post(b+'/outlook/poll').json()['status']=='connected'
    assert c.post(b+'/outlook/use').status_code==200
    assert 'private-access' not in c.get(b+'/state').text and 'private-refresh' not in c.get(b+'/state').text
    with SessionLocal() as db:
        assert integrations.config_for(db,pid,'email')['access_token']=='private-access'
        with pytest.raises(integrations.NotConfigured): outlook.credentials(profiles[1]['id'])
    assert c.post('/api/p/missing-profile/outlook/poll').status_code==404
    assert c.put(b+'/integrations/outlook',json={'config':{'client_id':CLIENT,'refresh_token':'secret'}}).status_code==422


def test_write_timeout_is_unknown_and_never_retried(ctx,monkeypatch):
    from app.config import settings
    c,b,state,profiles=ctx;pid=profiles[0]['id'];calls=[]
    monkeypatch.setattr(settings(),'mode','LIVE');monkeypatch.setattr(settings(),'external_actions_enabled',True)
    monkeypatch.setattr(integrations,'config_for',lambda *a:{'provider':'outlook','access_token':'secret'})
    def failed(*args,**kwargs):
        calls.append(args);raise httpx.ReadTimeout('contains secret upstream data')
    monkeypatch.setattr(outlook.httpx,'request',failed)
    with SessionLocal() as db:
        a=prepare_action(db,pid,'send_email',{'to':'self@outlook.com','subject':'Test','body':'Approved text'},'Test')
        approve(db,pid,a.id,a.content_hash,'manager');drain(db,pid)
        assert a.status=='unknown' and 'secret' not in json.dumps(a.result)
        drain(db,pid);assert len(calls)==1


def test_native_calendar_saves_provider_id_without_duplicate_invites(ctx,monkeypatch):
    from app.config import settings
    c,b,state,profiles=ctx;pid=profiles[0]['id'];calls=[]
    monkeypatch.setattr(settings(),'mode','LIVE');monkeypatch.setattr(settings(),'external_actions_enabled',True)
    monkeypatch.setattr(integrations,'config_for',lambda *a:{'provider':'outlook','access_token':'secret'})
    def request(cfg,method,path,**kw):
        calls.append((method,path,kw));return {'id':'provider-event'}
    monkeypatch.setattr(outlook,'request',request)
    with SessionLocal() as db:
        a=prepare_action(db,pid,'calendar',{'title':'Test','start':'2026-12-01T10:00:00+03:00','end':'2026-12-01T10:30:00+03:00','attendees':['self@outlook.com']},'Test')
        approve(db,pid,a.id,a.content_hash,'manager');drain(db,pid)
        row=db.scalar(select(CalendarEvent).where(CalendarEvent.profile_id==pid,CalendarEvent.uid=='graph:provider-event'))
        assert a.status=='completed' and row
        assert not db.scalars(select(Action).where(Action.tool=='send_invite')).all()
        assert calls[0][2]['json']['start']['dateTime']=='2026-12-01T07:00:00'
        a2=prepare_action(db,pid,'calendar',{'title':'Changed','start':'2026-12-02T10:00:00+03:00','end':'2026-12-02T10:30:00+03:00','event_id':row.id,'uid':row.uid,'attendees':[],'cancelled_attendees':['self@outlook.com']},'Move')
        approve(db,pid,a2.id,a2.content_hash,'manager');drain(db,pid)
        assert calls[-1][0:2]==('PATCH','/me/events/provider-event')
        assert not db.scalars(select(Action).where(Action.tool=='send_invite')).all()


def test_graph_never_follows_redirect_or_reports_accepted_as_delivered(monkeypatch):
    calls=[]
    def request(method,url,**kwargs):
        calls.append((method,url,kwargs));return httpx.Response(202)
    monkeypatch.setattr(outlook.httpx,'request',request)
    result=outlook.send_mail({'access_token':'secret'},{'to':'self@outlook.com','subject':'Protocol','body':'All decisions'},'operation')
    assert result['delivery']=='accepted_by_microsoft'
    assert calls[0][2]['follow_redirects'] is False
    assert 'All decisions' in calls[0][2]['json']['message']['body']['content']
    with pytest.raises(ValueError): outlook.request({'access_token':'secret'},'POST','https://other.example/steal')


def test_partial_calendar_sync_does_not_mark_missing_events_removed(ctx,monkeypatch):
    c,b,state,profiles=ctx;pid=profiles[0]['id']
    monkeypatch.setattr(outlook,'request',lambda *a,**k:{'value':[],'@odata.nextLink':'https://other.example/token'})
    with SessionLocal() as db:
        row=CalendarEvent(profile_id=pid,uid='graph:existing',title='Keep',start='2026-12-01T10:00:00+00:00',end='2026-12-01T10:30:00+00:00',status='synced');db.add(row);db.commit()
        with pytest.raises(integrations.NotConfigured): outlook.sync_calendar(db,pid,{})
        assert row.status=='synced'


def test_calendar_update_blocks_unapproved_external_attendee(monkeypatch):
    calls=[]
    def request(cfg,method,path,**kwargs):
        calls.append(method);return {'attendees':[{'emailAddress':{'address':'unexpected@example.com'}}]}
    monkeypatch.setattr(outlook,'request',request)
    with pytest.raises(integrations.NotConfigured):
        outlook.calendar_write({}, {'event_id':'local','uid':'graph:remote','title':'Test','start':'2026-12-01T10:00:00+00:00','end':'2026-12-01T11:00:00+00:00','attendees':['self@outlook.com']}, 'op')
    assert calls==['GET']
