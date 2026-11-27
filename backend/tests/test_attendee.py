from contextlib import contextmanager
import httpx
import pytest
from sqlalchemy import select
from app import meetings_attendee as attendee, meetings_live, integrations
from app.config import settings
from app.db import SessionLocal
from app.models import Action, Meeting, MeetingSession


@pytest.mark.parametrize('meeting_url,zoom',[
    ('https://zoom.us/j/123',True),
    ('https://us05web.zoom.us/j/123',True),
    ('https://meet.google.com/abc-defg-hij',False),
])
def test_attendee_lifecycle_awaits_final_transcript_and_imports_once(ctx,monkeypatch,meeting_url,zoom):
    client,base,state,profiles=ctx;pid=profiles[0]['id'];calls=[]
    monkeypatch.setattr(meetings_live,'config_for',lambda *_:{'provider':'attendee','api_key':'test'})
    monkeypatch.setattr(settings(),'public_base_url','https://executive.example.com')
    current={'state':'joined_recording','transcription_state':'in_progress'}
    def request(cfg,method,path,body=None):
        calls.append((method,path,body))
        if path=='/bots' and method=='POST': return {'id':'bot_contract','state':'joining'}
        if path.endswith('/transcript'): return [{'speaker_name':'Иван','timestamp_ms':12500,'transcription':'Решение: проверить результат'}]
        return current
    monkeypatch.setattr(attendee,'request',request)
    with SessionLocal() as db:
        session=MeetingSession(profile_id=pid,title='Контракт Attendee',meeting_url=meeting_url);db.add(session);db.flush()
        action=Action(profile_id=pid,tool='join_meeting',payload={'session_id':session.id,'provider':'attendee','questions':['Статус?']},content_hash='test',idempotency_key='attendee-test')
        db.add(action);db.flush()
        assert meetings_live.dispatch(db,action)['status']=='joining'
        body=calls[0][2]
        assert body['deduplication_key']==action.id
        assert body['voice_agent_settings']=={'url' if zoom else 'screenshare_url':'https://executive.example.com/api/avatar'}
        assert body['transcription_settings']=={'meeting_closed_captions':{}}
        assert body.get('zoom_settings')==({'sdk':'web'} if zoom else None)
        assert 'ИИ-помощник' in body['bot_chat_message']['message'] and 'Статус?' in body['bot_chat_message']['message']
        meetings_live.refresh_session(db,pid,session)
        assert session.status=='joined_recording' and session.meeting_id is None
        assert not any(c[1].endswith('/transcript') for c in calls)
        current.update(state='ended',transcription_state='complete')
        meetings_live.refresh_session(db,pid,session);first=session.meeting_id
        assert first and '[12.5] Иван' in db.get(Meeting,first).transcript
        assert db.get(Meeting,first).status=='draft'
        meetings_live.refresh_session(db,pid,session)
        assert session.meeting_id==first and len(db.scalars(select(Meeting).where(Meeting.title=='Контракт Attendee')).all())==1
        action.tool='meeting_message';action.payload={**action.payload,'text':'<b>Уточнить статус</b>'}
        meetings_live.dispatch(db,action)
        assert calls[-1][1]=='/bots/bot_contract/send_chat_message'
        assert '&lt;b&gt;' in calls[-1][2]['message']
        action.tool='leave_meeting';meetings_live.dispatch(db,action)
        assert calls[-1][1]=='/bots/bot_contract/leave' and session.status=='leaving'


def test_attendee_connection_is_read_only_and_provider_is_bound_to_approval(ctx,monkeypatch):
    client,base,state,profiles=ctx;pid=profiles[0]['id']
    assert client.put(base+'/integrations/meetings',json={'config':{'provider':'invalid'}}).status_code==422
    assert client.put(base+'/integrations/meetings',json={'config':{'provider':'attendee'},'secrets':{'api_key':'attendee-private'}}).status_code==200
    calls=[]
    monkeypatch.setattr(attendee,'request',lambda cfg,method,path,body=None:calls.append((method,path)) or {'results':[]})
    assert client.post(base+'/integrations/meetings/test').json()['ok']
    assert calls==[('GET','/bots')]
    assert 'attendee-private' not in client.get(base+'/state').text
    a=client.post(base+'/live-meetings',json={'title':'Проверка','meeting_url':'https://zoom.us/j/123','consent_to_record':True}).json()
    assert a['payload']['provider']=='attendee' and 'attendee' in a['reason']
    assert client.put(base+'/integrations/meetings',json={'config':{'provider':'recall','region':'eu-central-1'}}).status_code==200
    with SessionLocal() as db:
        with pytest.raises(integrations.NotConfigured,match='Провайдер изменился'): meetings_live.dispatch(db,db.get(Action,a['id']))
        db.add(MeetingSession(profile_id=pid,title='Прежняя сессия',meeting_url='https://zoom.us/j/123',bot_id='old-bot'));db.commit()
    assert client.put(base+'/integrations/meetings',json={'config':{'provider':'attendee'}}).status_code==409
    other='/api/p/'+profiles[1]['id']
    assert client.put(other+'/integrations/meetings',json={'config':{'provider':'attendee'}}).status_code==200


@pytest.mark.parametrize('status',[401,503])
def test_attendee_errors_keep_uncertain_writes_from_retrying(monkeypatch,status):
    @contextmanager
    def stream(method,url,**kwargs):
        assert url=='https://app.attendee.dev/api/v1/bots'
        assert kwargs['headers']['Authorization']=='Token private'
        yield httpx.Response(status,request=httpx.Request(method,url),json={'error':'failure'})
    monkeypatch.setattr(attendee.httpx,'stream',stream)
    with pytest.raises(integrations.NotConfigured):attendee.request({'api_key':'private'},'GET','/bots')
    with pytest.raises(integrations.DeliveryUnknown if status==503 else integrations.NotConfigured):attendee.request({'api_key':'private'},'POST','/bots',{})


def test_attendee_empty_transcript_never_creates_protocol(ctx,monkeypatch):
    _,_,_,profiles=ctx;pid=profiles[0]['id']
    monkeypatch.setattr(attendee,'request',lambda cfg,method,path:[] if path.endswith('/transcript') else {'state':'ended','transcription_state':'complete'})
    with SessionLocal() as db:
        session=MeetingSession(profile_id=pid,title='Пустой',meeting_url='https://zoom.us/j/123',bot_id='bot_empty');db.add(session);db.flush()
        with pytest.raises(integrations.NotConfigured,match='пуст'):attendee.refresh(db,pid,session,{'api_key':'test'})
        assert session.meeting_id is None


def test_hosted_zoom_caption_envelope_and_absolute_time_are_normalized(ctx,monkeypatch):
    client,base,_,profiles=ctx;pid=profiles[0]['id']
    entries=[{'speaker_name':'ИИ-помощник','timestamp_ms':1795817289969,'transcription':{'transcript':'Лицензии не учтены.'}},
             {'speaker_name':'ИИ-помощник','timestamp_ms':1795817275843,'transcription':{'transcript':'Уточните требования к облаку.'}}]
    monkeypatch.setattr(attendee,'request',lambda cfg,method,path:entries if path.endswith('/transcript') else {'state':'ended','transcription_state':'complete'})
    from app.protocol_delivery import protocol_text
    with SessionLocal() as db:
        session=MeetingSession(profile_id=pid,title='Zoom captions',meeting_url='https://zoom.us/j/123',bot_id='bot_captions');db.add(session);db.flush()
        attendee.refresh(db,pid,session,{'api_key':'test'})
        meeting=db.get(Meeting,session.meeting_id)
        assert '[0.0] ИИ-помощник: Уточните требования к облаку.' in meeting.transcript
        assert '[14.1] ИИ-помощник: Лицензии не учтены.' in meeting.transcript
        assert 'не от начала видеозаписи' in meeting.protocol['timing_note']
        assert meeting.protocol['timing_note'] in protocol_text(db,pid,meeting.protocol)
        note=meeting.protocol['timing_note'];mid=meeting.id;payload={**meeting.protocol,'title':'Исправленный протокол','timing_note':'Подмена временной шкалы'};db.commit()
    edited=client.put(base+'/meetings/'+mid+'/protocol',json=payload)
    assert edited.status_code==200 and edited.json()['protocol']['timing_note']==note


@pytest.mark.parametrize('entries',[
    [{'timestamp_ms':float('nan'),'transcription':'text'}],
    [{'timestamp_ms':-1,'transcription':'text'}],
    [{'timestamp_ms':False,'transcription':'text'}],
    [{'transcription':'text'}],
    [{'timestamp_ms':1,'transcription':{'unknown':'text'}}],
    [{'timestamp_ms':1,'transcription':'a'},{'timestamp_ms':1795817275843,'transcription':'b'}],
])
def test_invalid_caption_metadata_is_not_silently_imported(entries):
    with pytest.raises(integrations.NotConfigured): attendee.transcript_text(entries)
