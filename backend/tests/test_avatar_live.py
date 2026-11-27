import hashlib
import json
import time
import pytest
from sqlalchemy import select
from app import avatar_live as avatar, meetings_attendee
from app.config import settings
from app.db import SessionLocal
from app.integrations import NotConfigured, DeliveryUnknown
from app.models import Action, MeetingSession
from app.services import prepare_action, approve


@pytest.fixture
def sandbox(ctx, monkeypatch, tmp_path):
    client, base, state, profiles = ctx
    for key, value in {'mode':'LIVE', 'external_actions_enabled':True,
                       'meeting_external_data_consent':True, 'paid_meetings_enabled':True,
                       'avatar_player_root':str(tmp_path/'public'), 'avatar_player_assets':str(tmp_path/'assets'),
                       'avatar_player_base_url':'https://example.com/isolated', 'avatar_piper_model':str(tmp_path/'voice.onnx'),
                       'avatar_audio_root':str(tmp_path/'audio')}.items():
        monkeypatch.setattr(settings(), key, value)
    (tmp_path/'assets').mkdir();(tmp_path/'assets/index.html').write_text('player')
    (tmp_path/'voice.onnx').write_text('test model')
    monkeypatch.setattr(avatar, 'config_for', lambda db,pid,kind: {'api_key':'private', 'sandbox':True} if kind=='avatar' else {'provider':'attendee'})
    monkeypatch.setattr(meetings_attendee, 'request', lambda *_: {'state':'joined_recording'})
    with SessionLocal() as db:
        session=MeetingSession(profile_id=profiles[0]['id'],title='Zoom',meeting_url='https://zoom.us/j/123',bot_id='bot_test',status='joined_recording')
        db.add(session);db.flush()
        join=prepare_action(db,session.profile_id,'join_meeting',{'session_id':session.id,'live_avatar':True},'test')
        join.status='completed';db.commit()
        avatar.prepare_player(join)
        directory,_=avatar.player_location(join)
        ids=(session.id,join.id)
    return ctx, ids, directory


def speech(db,pid,sid,jid):
    pcm=b'\0\0'*24000
    sha=hashlib.sha256(pcm).hexdigest();path=avatar.audio_file(pid,sha)
    path.parent.mkdir(parents=True,exist_ok=True);path.write_bytes(pcm)
    return prepare_action(db,pid,'avatar_speak',{'session_id':sid,'join_id':jid,'bot_id':'bot_test',
        'text':'Я ИИ-помощник Executive. Вопрос.', 'audio_sha256':sha, 'sandbox':True, 'avatar_id':avatar.AVATAR},'test')


def test_sandbox_approved_once_and_tokens_never_enter_api(sandbox,monkeypatch):
    (client,base,_,profiles),(sid,jid),directory=sandbox;pid=profiles[0]['id'];calls=[]
    def call(cfg,path,body,bearer=None):
        calls.append(path)
        if path.endswith('/token'):
            assert body=={'mode':'LITE','is_sandbox':True,'avatar_id':avatar.AVATAR}
            return {'session_id':'session-private','session_token':'token-private'}
        if path.endswith('/start'):
            return {'session_id':'session-private','max_session_duration':60,'livekit_url':'wss://test.livekit.cloud',
                    'livekit_client_token':'room-private','ws_url':'wss://test.liveavatar.com'}
        return {}
    monkeypatch.setattr(avatar,'call',call)
    def stream(data,pcm,event_id):
        assert json.loads((directory/'session.json').read_text())['livekit_client_token']=='room-private'
    monkeypatch.setattr(avatar,'speak_stream',stream)
    with SessionLocal() as db:
        a=speech(db,pid,sid,jid);db.commit()
        assert calls==[]
        a=approve(db,pid,a.id,a.content_hash,'test');assert a.status=='completed'
        approve(db,pid,a.id,a.content_hash,'test');assert a.attempts==1
    assert calls==['/v1/sessions/token','/v1/sessions/start','/v1/sessions/stop']
    assert json.loads((directory/'session.json').read_text())=={'status':'ended'}
    body=client.get(base+'/state').text
    for secret in ('token-private','room-private','session-private',str(directory)):
        assert secret not in body


def test_uncertain_start_never_retries_and_invalidates_player(sandbox,monkeypatch):
    (_,_,_,profiles),(sid,jid),directory=sandbox;calls=[]
    def call(*args,**kwargs):
        calls.append(1);raise DeliveryUnknown('timeout')
    monkeypatch.setattr(avatar,'call',call)
    with SessionLocal() as db:
        a=speech(db,profiles[0]['id'],sid,jid);db.commit()
        a=approve(db,a.profile_id,a.id,a.content_hash,'test');assert a.status=='unknown'
        with pytest.raises(Exception):approve(db,a.profile_id,a.id,a.content_hash,'test')
        assert a.attempts==1
    assert len(calls)==1 and json.loads((directory/'session.json').read_text())['status']=='ended'


@pytest.mark.parametrize('problem',['audio','expired','not_joined','not_sandbox','DEMO'])
def test_speech_preconditions_block_before_provider_write(sandbox,monkeypatch,problem):
    (_,_,_,profiles),(sid,jid),directory=sandbox;calls=[]
    monkeypatch.setattr(avatar,'call',lambda *args,**kwargs:calls.append(1))
    with SessionLocal() as db:
        a=speech(db,profiles[0]['id'],sid,jid);db.commit()
        if problem=='audio':avatar.audio_file(a.profile_id,a.payload['audio_sha256']).write_bytes(b'changed')
        elif problem=='expired':avatar.write_session(directory,{'status':'waiting','created_at':time.time()-600})
        elif problem=='not_joined':monkeypatch.setattr(meetings_attendee,'request',lambda *_:{'state':'waiting_room'})
        elif problem=='not_sandbox':monkeypatch.setattr(avatar,'config_for',lambda *_:{'api_key':'private','sandbox':False})
        else:monkeypatch.setattr(settings(),'mode','DEMO')
        a=approve(db,a.profile_id,a.id,a.content_hash,'test');assert a.status=='blocked'
    assert calls==[] and not (directory/'started').exists()


def test_avatar_endpoint_is_profile_scoped_and_binds_speech(sandbox,monkeypatch):
    (client,base,_,profiles),(sid,jid),directory=sandbox
    calls=[]
    monkeypatch.setattr(avatar,'synthesize',lambda pid,text:calls.append((pid,text)) or ('a'*64,12.5))
    other='/api/p/'+profiles[1]['id']
    assert client.post(other+'/live-meetings/'+sid+'/avatar',json={'text':'Вопрос'}).status_code==404
    assert calls==[]
    response=client.post(base+'/live-meetings/'+sid+'/avatar',json={'text':'Уточните срок?'})
    assert response.status_code==200
    action=response.json();assert action['status']=='pending' and action['payload']['join_id']==jid
    assert action['payload']['text']=='Я ИИ-помощник Executive. Уточните срок?'
    assert action['payload']['audio_sha256']=='a'*64 and action['payload']['sandbox'] is True
    assert calls[0][0]==profiles[0]['id']


def test_separate_join_capabilities_and_no_reset(sandbox):
    (_,_,_,profiles),(sid,jid),directory=sandbox
    with SessionLocal() as db:
        join=db.get(Action,jid)
        with pytest.raises(NotConfigured):avatar.prepare_player(join)
        other=Action(profile_id=profiles[1]['id'],id=jid)
        assert avatar.player_location(other)[0]!=directory


@pytest.mark.parametrize('url', ['wss://webrtc-signaling.heygen.io/v1/test?session=opaque', 'wss://api.liveavatar.com/session'])
def test_hosted_signaling_address_is_supported(url):
    avatar.validate_stream_url(url)


@pytest.mark.parametrize('url', ['ws://webrtc-signaling.heygen.io', 'wss://webrtc-signaling.heygen.io.evil.test',
                               'wss://127.0.0.1', 'wss://private@api.liveavatar.com', 'wss://api.liveavatar.com:8080'])
def test_signaling_host_and_transport_cannot_be_substituted(url):
    with pytest.raises(DeliveryUnknown): avatar.validate_stream_url(url)
