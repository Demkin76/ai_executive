from sqlalchemy import select
from app.db import SessionLocal
from app.models import Action,CalendarEvent,Integration,Meeting
from app.services import prepare_protocol,approve,drain,prepare_action
from app.config import settings
from app import integrations


def test_live_protocol_freezes_local_calendar_and_stub_invites(ctx,monkeypatch):
    c,b,_,profiles=ctx;pid=profiles[0]['id']
    c.put(b+'/integrations/calendar',json={'config':{'provider':'local'},'secrets':{}})
    c.post(b+'/outlook/stub')
    assert c.post(b+'/integrations/calendar/test').json()['ok']
    monkeypatch.setattr(settings(),'mode','LIVE');monkeypatch.setattr(settings(),'external_actions_enabled',True)
    def forbidden(*a,**k): raise AssertionError('No external calendar or SMTP')
    monkeypatch.setattr(integrations,'calendar_write',forbidden);monkeypatch.setattr(integrations,'smtp_connection',forbidden)
    with SessionLocal() as db:
        m=db.scalar(select(Meeting).where(Meeting.profile_id==pid))
        m.protocol={**m.protocol,'tasks':[{'title':'Контроль единого сценария','evidence':'Контроль','due_at':'2026-12-10T12:00:00+03:00','employee_id':None,'create_separate':True}]}
        a=prepare_protocol(db,pid,m);db.commit()
        assert a.payload['calendar_delivery']=='local'
        cfg=db.scalar(select(Integration).where(Integration.profile_id==pid,Integration.kind=='calendar'));cfg.config={'provider':'outlook'};db.commit()
        approve(db,pid,a.id,a.content_hash,'manager');drain(db,pid)
        events=db.scalars(select(CalendarEvent).where(CalendarEvent.profile_id==pid,CalendarEvent.title=='Контроль единого сценария')).all()
        assert len(events)==1 and events[0].status=='local' and events[0].task_id
        invite_event=prepare_action(db,pid,'calendar',{'calendar_delivery':'local','mail_delivery':'outlook_stub','title':'Контрольная встреча','start':'2026-12-10T13:00:00+03:00','end':'2026-12-10T13:15:00+03:00','attendees':['manager@example.invalid']},'meeting');db.commit()
        approve(db,pid,invite_event.id,invite_event.content_hash,'manager');drain(db,pid)
        invites=db.scalars(select(Action).where(Action.profile_id==pid,Action.tool=='send_invite')).all()
        assert len(invites)==1 and invites[0].status=='simulated'
        assert 'BEGIN:VCALENDAR' in invites[0].result['ics']
        approve(db,pid,invite_event.id,invite_event.content_hash,'manager');drain(db,pid)
        assert len(db.scalars(select(Action).where(Action.tool=='send_invite')).all())==1
        assert not db.scalar(select(CalendarEvent).where(CalendarEvent.profile_id==profiles[1]['id'],CalendarEvent.title=='Контрольная встреча'))
