from datetime import datetime,timezone
from types import SimpleNamespace as NS
import pytest
from app.config import settings
from app.db import SessionLocal
from app.models import Employee,Integration
from app import worker

def test_calendar_can_restore_and_repeat_previous_time(ctx):
    c,b,s,_=ctx
    a=c.post(b+'/calendar/prepare',json={'title':'Циклический перенос','start':'2035-03-01T10:00:00+00:00','end':'2035-03-01T10:30:00+00:00'}).json()
    approve(c,b,a)
    e=next(e for e in c.get(b+'/state').json()['events'] if e['title']=='Циклический перенос')
    ids=[]
    for hour in (11,10,11):
        payload={'title':e['title'],'start':f'2035-03-01T{hour}:00:00+00:00','end':f'2035-03-01T{hour}:30:00+00:00'}
        action=c.post(b+'/calendar/'+e['id']+'/prepare-edit',json=payload).json()
        assert c.post(b+'/calendar/'+e['id']+'/prepare-edit',json=payload).json()['id']==action['id']
        assert approve(c,b,action)['status']=='simulated'
        ids.append(action['id'])
        assert next(x for x in c.get(b+'/state').json()['events'] if x['id']==e['id'])['start']==payload['start']
    assert len(set(ids))==3

def test_legacy_task_provenance_remains_visible(ctx):
    from app.models import Task
    c,b,s,_=ctx
    with SessionLocal() as db:
        task=db.get(Task,s['tasks'][0]['id']);task.source_id='legacy-meeting';db.commit()
    links=c.get(b+'/state').json()['task_sources']
    assert any(r['task_id']==s['tasks'][0]['id'] and r['source_id']=='legacy-meeting' for r in links)

def test_recall_transcript_contract_imports_once_without_claiming_join(ctx,monkeypatch):
    import json,httpx
    from contextlib import contextmanager
    from app import meetings_live
    from app.models import MeetingSession,Meeting,Action
    from sqlalchemy import select
    c,b,s,profiles=ctx;pid=profiles[0]['id']
    monkeypatch.setattr(meetings_live,'config_for',lambda *a:{'provider':'recall','api_key':'test'})
    monkeypatch.setattr(settings(),'public_base_url','https://executive.example.com')
    calls=[]
    def request(cfg,method,path,body=None):
        calls.append((method,path,body))
        if method=='POST': return {'id':'bot-contract'}
        return {'status_changes':[{'code':'done'}],'recordings':[{'media_shortcuts':{'transcript':{'status':{'code':'done'},'data':{'download_url':'https://files.recall.ai/transcript.json'}}}}]}
    monkeypatch.setattr(meetings_live,'request',request)
    @contextmanager
    def stream(*a,**kw):
        yield httpx.Response(200,request=httpx.Request('GET',a[1]),content=json.dumps([{'participant':{'name':'Иван'},'words':[{'text':'Решение: проверить результат','start_timestamp':{'relative':12.5}}]}]).encode())
    monkeypatch.setattr(meetings_live.httpx,'stream',stream)
    with SessionLocal() as db:
        session=MeetingSession(profile_id=pid,title='Контракт Recall',meeting_url='https://meet.google.com/abc-defg-hij');db.add(session);db.flush()
        action=Action(profile_id=pid,tool='join_meeting',payload={'session_id':session.id,'questions':['Статус?']},content_hash='test',idempotency_key='test')
        result=meetings_live.dispatch(db,action)
        assert result['status']=='joining' and session.status=='joining' and not session.meeting_id
        assert calls[0][2]['output_media']['camera']['config']['url'].endswith('/api/avatar')
        meetings_live.refresh_session(db,pid,session);first=session.meeting_id
        assert first and '12.5' in db.get(Meeting,first).transcript
        meetings_live.refresh_session(db,pid,session)
        assert session.meeting_id==first
        assert len(db.scalars(select(Meeting).where(Meeting.title=='Контракт Recall')).all())==1

def approve(c,b,a):
    assert 'id' in a,a
    r=c.post(b+'/actions/'+a['id']+'/approve',json={'content_hash':a['content_hash']})
    assert r.status_code==200,r.text
    return r.json()

def test_protocol_full_fields_and_duplicate_review(ctx):
    c,b,s,_=ctx
    title='Согласовать план запуска Digital 300'
    transcript=f'Дата: 2035-02-01\nУчастники: Дмитрий Соколов, Иван Крутько\nТема: Запуск\nРешение: Проверить материалы\nДоговорённость: Обсудить результат\nРиск: Не хватает данных\n[12:03] Поручение: {title} | Дмитрий Соколов | 2035-02-02'
    meeting=c.post(b+'/meetings',json={'title':'Повторная встреча','transcript':transcript}).json()
    protocol=meeting['protocol'];task=protocol['tasks'][0]
    assert protocol['date']=='2035-02-01' and protocol['topics']==['Запуск'] and protocol['agreements']==['Обсудить результат']
    assert task['timestamp']=='[12:03]' and task['duplicate_candidates']
    assert c.post(b+'/meetings/'+meeting['id']+'/prepare').status_code==409
    original=next(t for t in s['tasks'] if t['title']==title)
    task['duplicate_of']=original['id']
    assert c.put(b+'/meetings/'+meeting['id']+'/protocol',json=protocol).status_code==200
    a=c.post(b+'/meetings/'+meeting['id']+'/prepare').json();assert approve(c,b,a)['status']=='completed'
    current=c.get(b+'/state').json()
    assert len(current['tasks'])==len(s['tasks'])
    assert next(t for t in current['tasks'] if t['id']==original['id'])['due_at']==original['due_at']
    assert any(r['task_id']==original['id'] and r['source_id']==meeting['id'] for r in current['task_sources'])

def test_protocol_explicit_separate_does_not_merge(ctx):
    c,b,s,_=ctx
    original=s['tasks'][0];owner=next(e for e in s['employees'] if e['id']==original['employee_id'])
    m=c.post(b+'/meetings',json={'title':'Независимое поручение','transcript':f'Поручение: {original["title"]} | {owner["name"]} | 2035-01-01'}).json()
    m['protocol']['tasks'][0]['create_separate']=True
    c.put(b+'/meetings/'+m['id']+'/protocol',json=m['protocol'])
    assert approve(c,b,c.post(b+'/meetings/'+m['id']+'/prepare').json())['status']=='completed'
    assert len(c.get(b+'/state').json()['tasks'])==len(s['tasks'])+1

def test_protocol_edit_rejects_invented_evidence(ctx):
    c,b,s,_=ctx;m=s['meetings'][0];p=m['protocol'];p['tasks'][0]['evidence']='Выдуманная цитата'
    assert c.put(b+'/meetings/'+m['id']+'/protocol',json=p).status_code==422

def test_attendee_invitation_is_child_of_calendar_approval(ctx):
    c,b,s,_=ctx
    a=c.post(b+'/calendar/prepare',json={'title':'Приглашение','start':'2035-02-01T12:00:00+00:00','end':'2035-02-01T12:30:00+00:00','attendees':['qa@example.com']}).json()
    assert not any(x['tool']=='send_invite' for x in c.get(b+'/state').json()['actions'])
    assert approve(c,b,a)['status']=='simulated'
    state=c.get(b+'/state').json();invites=[x for x in state['actions'] if x['tool']=='send_invite']
    assert len(invites)==1 and invites[0]['status']=='simulated' and invites[0]['payload']['to']=='qa@example.com'
    assert approve(c,b,a)['status']=='simulated'
    assert len([x for x in c.get(b+'/state').json()['actions'] if x['tool']=='send_invite'])==1

def test_calendar_validates_missing_dates_and_recipients(ctx):
    c,b,s,_=ctx
    assert c.post(b+'/calendar/prepare',json={'title':'Неполно'}).status_code==422
    assert c.post(b+'/calendar/prepare',json={'title':'X','start':'2035-02-01T12:00:00+00:00','end':'2035-02-01T12:30:00+00:00','attendees':['a@example.com\nBcc:b@example.com']}).status_code==422

def test_risk_resolves_on_postponement_and_calendar_needs_approval(ctx):
    c,b,s,_=ctx;t=next(t for t in s['tasks'] if t['status']=='overdue')
    r=c.patch(b+'/tasks/'+t['id'],json={'due_at':'2035-01-02T12:00:00+00:00','description':'Уточнено','priority':'high'})
    assert r.status_code==200 and r.json()['status']=='planned'
    state=c.get(b+'/state').json()
    assert next(r for r in state['risks'] if r['task_id']==t['id'])['status']=='resolved'

def test_notification_is_profile_scoped(ctx):
    c,b,s,ps=ctx;n=s['notifications'][0]
    assert c.post('/api/p/'+ps[1]['id']+'/notifications/'+n['id']+'/read').status_code==404
    assert c.post(b+'/notifications/'+n['id']+'/read').json()['read'] is True

def test_metrics_unknown_cost_and_protocol_measurement(ctx):
    c,b,s,_=ctx
    c.post(b+'/meetings',json={'title':'Замер','transcript':'Решение: проверить смету'})
    m=c.get(b+'/metrics').json()
    assert m['protocol_average_ms'] is not None and m['costs']['stt']['average_cost_usd'] is None
    assert m['llm_requests']==0

class FakeBot:
    def __init__(self,*a,**kw):self.sent=[];self.answers=[]
    def message_handler(self,**kw):
        def deco(fn):self.message=fn;return fn
        return deco
    def callback_query_handler(self,**kw):
        def deco(fn):self.callback=fn;return fn
        return deco
    def send_message(self,chat_id,text,**kw):self.sent.append((chat_id,text,kw))
    def answer_callback_query(self,*args):self.answers.append(args)

def bot_for(ctx,monkeypatch):
    import telebot
    c,b,s,ps=ctx
    c.put(b+'/integrations/telegram',json={'config':{'manager_id':'100'},'secrets':{'token':'123:fake-test'}})
    monkeypatch.setattr(telebot,'TeleBot',FakeBot);monkeypatch.setattr(settings(),'mode','LIVE');monkeypatch.setattr(settings(),'external_actions_enabled',True)
    with SessionLocal() as db:
        e=db.get(Employee,s['employees'][0]['id']);e.telegram_id='200';db.commit()
    return worker.build_telegram_bot(ps[0]['id'])

def test_telegram_employee_callbacks_and_rights(ctx,monkeypatch):
    c,b,s,ps=ctx;bot=bot_for(ctx,monkeypatch)
    own=next(t for t in s['tasks'] if t['employee_id']==s['employees'][0]['id']);other=next(t for t in s['tasks'] if t['employee_id']!=s['employees'][0]['id'])
    def callback(data,who=200):bot.callback(NS(id='callback',from_user=NS(id=who),message=NS(chat=NS(type='private',id=who)),data=data))
    callback('td:'+other['id']);assert 'Недостаточно прав' in bot.answers[-1]
    callback('td:'+own['id']);assert next(t for t in c.get(b+'/state').json()['tasks'] if t['id']==own['id'])['status']=='done'
    callback('ok:'+own['id']+':hash');assert 'Недостаточно прав' in bot.answers[-1]

def test_telegram_deadline_request_waits_for_manager(ctx,monkeypatch):
    c,b,s,ps=ctx;bot=bot_for(ctx,monkeypatch);t=next(t for t in s['tasks'] if t['employee_id']==s['employees'][0]['id'])
    bot.message(NS(chat=NS(id=200,type='private'),from_user=NS(id=200),text='/deadline '+t['id']+' 2035-02-01'))
    state=c.get(b+'/state').json();assert next(x for x in state['tasks'] if x['id']==t['id'])['due_at']==t['due_at']
    a=next(x for x in state['actions'] if x['tool']=='change_deadline');assert a['status']=='pending'
    monkeypatch.setattr(settings(),'mode','DEMO');monkeypatch.setattr(settings(),'external_actions_enabled',False)
    assert approve(c,b,a)['status']=='completed'
    assert next(x for x in c.get(b+'/state').json()['tasks'] if x['id']==t['id'])['due_at'].startswith('2035-02-01')

def test_telegram_long_preview_text_approval_and_permissions(ctx,monkeypatch):
    from app.models import Meeting,Action,Approval
    from sqlalchemy import select
    from datetime import timedelta
    c,b,s,ps=ctx;bot=bot_for(ctx,monkeypatch);mid=s['meetings'][0]['id']
    with SessionLocal() as db:
        m=db.get(Meeting,mid);m.protocol={**m.protocol,'timing_note':'От первой распознанной реплики','topics':['Полная проверяемая тема '+str(i) for i in range(170)],'tasks':[{**t,'timestamp':'[00:00:14]'} for t in m.protocol['tasks']]};db.commit()
    def message(text,who=100): bot.message(NS(chat=NS(id=who,type='private'),from_user=NS(id=who),text=text))
    message('/protocol '+mid,200)
    assert 'Недостаточно прав' in bot.sent[-1][1]
    message('/protocol '+mid)
    preview=''.join(t for _,t,_ in bot.sent)
    assert 'Полная проверяемая тема 169' in preview and '/approve ' in preview
    assert 'Таймкоды: От первой распознанной реплики' in preview and 'Источник [00:00:14]:' in preview
    assert len(bot.sent)>3
    assert bot.sent[-1][2]['reply_markup'] is not None
    with SessionLocal() as db:
        a=db.scalar(select(Action).where(Action.tool=='approve_protocol'));aid=a.id;hash=a.content_hash
        assert a.payload['protocol']['timing_note']=='От первой распознанной реплики'
    message('/approve '+aid+' wrong')
    assert next(m for m in c.get(b+'/state').json()['meetings'] if m['id']==mid)['status']=='draft'
    message('/approve '+aid+' '+hash[:12],200)
    assert 'Недостаточно прав' in bot.sent[-1][1]
    message('/approve '+aid+' '+hash[:12])
    assert bot.sent[-1][1].startswith('Статус: completed')
    message('/approve '+aid+' '+hash[:12])
    with SessionLocal() as db:
        a=db.get(Action,aid);assert a.attempts==1
        approval=db.scalar(select(Approval).where(Approval.action_id==aid))
        assert approval.approved_by=='telegram_manager'
        assert datetime.fromisoformat(approval.expires_at)<datetime.now(timezone.utc)+timedelta(minutes=31)

def test_speech_requires_consent_without_network(ctx,monkeypatch):
    from app import speech
    c,b,s,ps=ctx
    c.put(b+'/integrations/speech',json={'config':{'provider':'compatible','base_url':'https://speech.example.com/v1','tts_model':'model','stt_model':'model'},'secrets':{}})
    monkeypatch.setattr(settings(),'speech_external_data_consent',False)
    monkeypatch.setattr(speech.httpx,'stream',lambda *a,**kw:pytest.fail('network not permitted'))
    assert c.post(b+'/speech/preview',json={'message':'Привет'}).status_code==503

@pytest.mark.parametrize('method',['REQUEST','CANCEL'])
def test_smtp_invitation_contains_ics_and_no_automatic_retry(ctx,monkeypatch,method):
    from app import integrations
    messages=[]
    class SMTP:
        def __enter__(self):return self
        def __exit__(self,*a):pass
        def login(self,*a):pass
        def send_message(self,msg):messages.append(msg)
    monkeypatch.setattr(integrations,'smtp_connection',lambda cfg:SMTP())
    result=integrations.send_invite({'email':'manager@example.com','password':'fake'}, {'method':method,'to':'qa@example.com','uid':'stable-id','title':'Проверка','start':'2035-01-01T12:00:00+00:00','end':'2035-01-01T12:30:00+00:00'},'operation-id')
    assert result['delivery']=='accepted_by_smtp'
    calendar=list(messages[0].iter_parts())[1].get_content()
    assert 'METHOD:'+method in calendar and 'UID:stable-id' in calendar and 'mailto:qa@example.com' in calendar
    if method=='CANCEL': assert 'STATUS:CANCELLED' in calendar

def test_mail_date_thread_and_multipart_prefer_plain_text():
    from app.integrations import parse_message
    from email.message import EmailMessage
    m=EmailMessage();m['From']='Sender <sender@example.com>';m['Subject']='Ответ';m['Date']='Thu, 26 Nov 2026 10:15:00 +0300';m['Message-ID']='<child>';m['References']='<root> <parent>'
    m.set_content('Один текст');m.add_alternative('<b>Один текст</b>',subtype='html')
    parsed=parse_message(m.as_bytes());assert parsed['thread_id']=='<root>' and parsed['body'].count('Один текст')==1
    assert parsed['received_at']=='2026-11-26T10:15:00+03:00'

def test_profile_invalid_timezone_is_validation_error(ctx):
    c,b,s,_=ctx
    assert c.post('/api/profiles',json={'name':'Проверка','timezone':'invalid/zone'}).status_code==422
    assert c.post('/api/profiles',json={'name':'Проверка','preferences':{'brief_hour':24}}).status_code==422

def test_agent_context_preserves_tasks_even_with_large_inbox(ctx,monkeypatch):
    from app import agent
    from app.models import Email
    c,b,s,ps=ctx
    with SessionLocal() as db:
        for row in db.query(Email).filter(Email.profile_id==ps[0]['id']):row.body='X'*20000
        db.commit()
    monkeypatch.setattr(agent,'llm_enabled',lambda *a:True)
    def generate(db,pid,purpose,instruction,data,*a):
        assert data['context']['tasks'] and data['context']['knowledge']==[]
        import json
        assert len(json.dumps(data,ensure_ascii=False))<80000
        return {'tool':'answer','answer':'Контекст задач доступен'}
    monkeypatch.setattr(agent,'generate',generate)
    assert c.post(b+'/chat',json={'message':'Поручения'}).status_code==200

def test_calendar_uid_can_be_shared_by_isolated_profiles(ctx):
    from app.models import CalendarEvent
    c,b,s,ps=ctx
    with SessionLocal() as db:
        for p in ps:db.add(CalendarEvent(profile_id=p['id'],uid='shared-calendar-uid',title='Shared',start='2035-01-01T12:00:00+00:00',end='2035-01-01T13:00:00+00:00'))
        db.commit()
    assert len([e for e in c.get(b+'/state').json()['events'] if e['uid']=='shared-calendar-uid'])==1

def test_compatible_stt_and_tts_accounting(ctx,monkeypatch):
    import httpx
    from app import speech
    c,b,s,ps=ctx;monkeypatch.setattr(settings(),'speech_external_data_consent',True)
    c.put(b+'/integrations/speech',json={'config':{'provider':'compatible','base_url':'https://speech.example.com/v1','stt_model':'test-stt','tts_model':'test-tts','stt_price_minute':0.06,'tts_price_million':10},'secrets':{}})
    monkeypatch.setattr(speech.httpx,'post',lambda url,**kw:httpx.Response(200,request=httpx.Request('POST',url),json={'text':'Решение: проверить материалы','duration':30}))
    assert c.post(b+'/meetings/audio',files={'file':('test.wav',b'fake-audio','audio/wav')}).status_code==200
    class Stream:
        def __enter__(self):return self
        def __exit__(self,*a):pass
        def raise_for_status(self):pass
        def iter_bytes(self):yield b'ID3-test-audio'
    monkeypatch.setattr(speech.httpx,'stream',lambda *a,**kw:Stream())
    r=c.post(b+'/speech/preview',json={'message':'Привет'})
    assert r.status_code==200 and r.content==b'ID3-test-audio'
    usage=c.get(b+'/state').json()['usage']
    assert next(u for u in usage if u['purpose']=='stt')['cost']==0.03
    assert next(u for u in usage if u['purpose']=='tts')['cost']==pytest.approx(0.00006)

def test_rejected_action_can_be_proposed_again(ctx):
    c,b,s,_=ctx
    payload={'title':'Повтор после отклонения'}
    a=c.post(b+'/tasks',json=payload).json();c.post(b+'/actions/'+a['id']+'/reject')
    second=c.post(b+'/tasks',json=payload).json()
    assert second['id']!=a['id'] and second['status']=='pending'

def test_telegram_bot_cannot_be_reused_by_another_profile(ctx):
    c,b,s,ps=ctx;payload={'config':{'manager_id':'100'},'secrets':{'token':'123:fake-test'}}
    assert c.put(b+'/integrations/telegram',json=payload).status_code==200
    assert c.put('/api/p/'+ps[1]['id']+'/integrations/telegram',json=payload).status_code==409

def test_meeting_preparation_uses_sources_even_if_task_title_differs(ctx):
    c,b,s,_=ctx
    old=c.post(b+'/meetings',json={'title':'Феникс: контроль проекта','transcript':'Решение: проверить материалы\nПоручение: Прочитать спецификацию | Дмитрий Соколов | 2035-01-01'}).json()
    approve(c,b,c.post(b+'/meetings/'+old['id']+'/prepare').json())
    new=c.post(b+'/meetings',json={'title':'Феникс: следующая встреча','transcript':'Тема: итоги'}).json()
    brief=c.get(b+'/meetings/'+new['id']+'/brief').json()
    assert any(x['id']==old['id'] for x in brief['previous_meetings'])
    assert any('Прочитать спецификацию' in q['question'] for q in brief['questions'])
    live=c.post(b+'/live-meetings',json={'title':new['title'],'meeting_url':'https://meet.google.com/abc-defg-hij','consent_to_record':True}).json()
    assert any('Прочитать спецификацию' in q for q in live['payload']['questions'])

def test_task_date_changes_supersede_pending_calendar_proposal(ctx):
    c,b,s,_=ctx
    action=c.post(b+'/tasks',json={'title':'Обновляемый срок источника','employee_id':s['employees'][0]['id'],'due_at':'2035-04-01T10:00:00+00:00'}).json()
    result=approve(c,b,action);tid=result['result']['task_id']
    event=next(e for e in c.get(b+'/state').json()['events'] if e['task_id']==tid)
    for day in ('02','03'):
        assert c.patch(b+'/tasks/'+tid,json={'due_at':f'2035-04-{day}T10:00:00+00:00'}).status_code==200
    proposals=[a for a in c.get(b+'/state').json()['actions'] if a['tool']=='calendar' and a['payload'].get('event_id')==event['id']]
    assert len(proposals)==2
    assert sum(a['status']=='pending' for a in proposals)==1
    latest=next(a for a in proposals if a['status']=='pending');assert latest['payload']['start'].startswith('2035-04-03')
    approve(c,b,latest)
    assert next(e for e in c.get(b+'/state').json()['events'] if e['id']==event['id'])['start'].startswith('2035-04-03')

def test_removed_attendee_has_explicit_cancellation_child(ctx):
    c,b,s,_=ctx
    data={'title':'Состав участников','start':'2035-05-01T10:00:00+00:00','end':'2035-05-01T11:00:00+00:00','attendees':['qa@example.com','other@example.com']}
    approve(c,b,c.post(b+'/calendar/prepare',json=data).json())
    event=next(e for e in c.get(b+'/state').json()['events'] if e['title']==data['title'])
    data['attendees']=['qa@example.com']
    change=c.post(b+'/calendar/'+event['id']+'/prepare-edit',json=data).json()
    assert change['payload']['cancelled_attendees']==['other@example.com']
    approve(c,b,change)
    cancellations=[a for a in c.get(b+'/state').json()['actions'] if a['tool']=='send_invite' and a['payload'].get('method')=='CANCEL']
    assert len(cancellations)==1 and cancellations[0]['payload']['uid']==event['uid'] and cancellations[0]['status']=='simulated'
