import csv,json
import pytest
from sqlalchemy import select,func
from app.db import SessionLocal
from app.models import User,Email,Task,KnowledgeSource,Profile,PolicyRule,Approval
from app.dataset import import_dataset
from app import agent
from app.policies import auto_mail,current_rule_valid


def test_import_is_atomic_idempotent_and_keeps_answers_out_of_context(client,tmp_path):
    def write(name,rows):
        with (tmp_path/name).open('w') as f:
            writer=csv.DictWriter(f,fieldnames=list(rows[0]));writer.writeheader();writer.writerows(rows)
    write('org_structure.csv',[{'id':'p01','name':'Тест Руководитель','position':'Директор','role_for_leader':'руководитель','reports_to':'—'}, {'id':'p02','name':'Тест Начальник','position':'Начальник','role_for_leader':'руководитель руководителя','reports_to':'—'}])
    write('inbox.csv',[{'id':'m01','received':'2026-12-07 09:00','from_name':'Тест Начальник','from_email':'chief@example.com','subject':'Новости','body':'Обычный текст письма','category':'secret-category','expected_action':'SECRET_EXPECTED_LABEL','reason':'SECRET_REASON'}])
    write('tasks.csv',[{'id':'t01','task':'Тестовая задача','owner':'Тест Руководитель','due':'2099-12-24','status':'просрочена','source':'почта'}])
    (tmp_path/'leader_profile.md').write_text('## Правила\nПисьма руководству требуют утверждения.')
    (tmp_path/'calendar.ics').write_text('BEGIN:VCALENDAR\nVERSION:2.0\nBEGIN:VEVENT\nUID:test-event\nDTSTART:20261207T100000\nDTEND:20261207T110000\nSUMMARY:Встреча\nEND:VEVENT\nEND:VCALENDAR')
    with SessionLocal() as db:
        owner=db.scalar(select(User)).id
        profile,report=import_dataset(db,owner,tmp_path);db.commit()
        again,second=import_dataset(db,owner,tmp_path);db.commit()
        assert again.id==profile.id and second['already_imported']
        assert report['emails']==1 and report['events']==1 and report['warnings']
        email=db.scalar(select(Email).where(Email.profile_id==profile.id))
        assert email.received_at=='2026-12-07T09:00:00+03:00' and email.status=='new'
        assert 'SECRET' not in json.dumps({k:getattr(email,k) for k in ('body','explanation','summary')})
        task=db.scalar(select(Task).where(Task.profile_id==profile.id))
        assert task.due_at=='2099-12-24T18:00:00+03:00' and task.status!='overdue'
        assert profile.preferences['approval_senders']==['chief@example.com']
        assert db.scalar(select(func.count()).select_from(Email).where(Email.profile_id==profile.id))==1
        pid=profile.id
        target=Profile(owner_id=owner,name='Existing LIVE',timezone='Europe/Belgrade',preferences={'protocol_notifications':True,'approval_senders':['extra@example.com']});db.add(target);db.flush()
        imported,_=import_dataset(db,owner,tmp_path,profile_id=target.id);db.commit()
        assert imported.id==target.id and imported.name=='Existing LIVE'
        assert imported.preferences['protocol_notifications'] and imported.timezone=='Europe/Belgrade'
        assert set(imported.preferences['approval_senders'])=={'chief@example.com','extra@example.com'}
        again,report=import_dataset(db,owner,tmp_path,profile_id=target.id)
        assert report['already_imported']
        assert db.scalar(select(func.count()).select_from(Email).where(Email.profile_id==target.id))==1
        with pytest.raises(ValueError,match='не принадлежит'):
            import_dataset(db,'different-owner',tmp_path,profile_id=target.id)
    response=client.patch('/api/p/'+pid+'/profile',json={'name':'Новое имя','preferences':{'communication_style':'Кратко'}})
    assert response.status_code==200
    assert response.json()['preferences']['approval_senders']==['chief@example.com']


def test_leadership_blocks_autoreply_even_without_critical_words(ctx,monkeypatch):
    client,base,state,profiles=ctx;pid=profiles[0]['id']
    monkeypatch.setattr(agent,'llm_enabled',lambda *_: True)
    monkeypatch.setattr(agent,'generate',lambda *_args,**_kwargs:{'category':'automatic','priority':'normal','summary':'Информация','explanation':'Обычное письмо','draft':'Спасибо','confidence':1})
    with SessionLocal() as db:
        p=db.get(Profile,pid);p.preferences={**p.preferences,'approval_senders':['chief@example.com']}
        email=Email(profile_id=pid,message_id='leadership-test',sender='chief@example.com',subject='Новости',body='Посмотрите файл')
        db.add(email);db.flush()
        rule=PolicyRule(profile_id=pid,name='Новости',sender=email.sender,subject_contains='Новости',reply_template='Спасибо',enabled=True);db.add(rule);db.flush()
        agent.analyze_mail(db,pid,email)
        assert email.category=='decision' and 'руководства' in email.explanation
        assert auto_mail(db,pid,email) is None
        p.preferences={**p.preferences,'approval_senders':[]}
        action=auto_mail(db,pid,email);assert action is not None;db.flush()
        approval=db.scalar(select(Approval).where(Approval.action_id==action.id))
        p.preferences={**p.preferences,'approval_senders':['chief@example.com']}
        assert not current_rule_valid(db,action,approval)


def test_keyless_ollama_omits_authorization(ctx,monkeypatch):
    import httpx
    from app.models import Integration
    client,base,state,profiles=ctx;pid=profiles[0]['id']
    client.put(base+'/integrations/llm',json={'config':{'provider':'ollama','base_url':'http://127.0.0.1:11434/v1','model':'local'},'secrets':{}})
    def response(url,**kwargs):
        assert 'Authorization' not in kwargs['headers']
        return httpx.Response(200,json={'choices':[{'message':{'content':'{"answer":"ok"}'}}]},request=httpx.Request('POST',url))
    monkeypatch.setattr(agent.httpx,'post',response)
    with SessionLocal() as db: assert agent.generate(db,pid,'test','JSON',{})=={'answer':'ok'}


def test_model_cannot_invent_customer_commitment(ctx,monkeypatch):
    client,base,state,profiles=ctx;pid=profiles[0]['id']
    monkeypatch.setattr(agent,'llm_enabled',lambda *_: True)
    monkeypatch.setattr(agent,'generate',lambda *_args,**_kwargs:{'category':'automatic','priority':'normal','summary':'Запрос срока','explanation':'Руководитель уже согласовал','draft':'Подтверждаем запуск до 25 декабря','confidence':1})
    with SessionLocal() as db:
        email=Email(profile_id=pid,message_id='commitment-test',sender='client@example.com',subject='Сроки запуска интеграции',body='Подтвердите, пожалуйста, что запуск будет до 25 декабря.')
        db.add(email);agent.analyze_mail(db,pid,email)
        assert email.category=='decision'
        assert 'Подтверждаем' not in email.draft and 'после согласования' in email.draft
        assert 'уже согласовал' not in email.explanation


@pytest.mark.parametrize('deadline',['2024-01-31','2024-01-31T18:00:00+03:00','несуществующая дата'])
def test_model_deadlines_without_evidence_become_questions(ctx,monkeypatch,deadline):
    client,base,state,profiles=ctx;pid=profiles[0]['id']
    quote='Нужно подготовить описание архитектуры.'
    transcript='00:00:07\nОбсуждаем проект.\n00:01:24\n'+quote
    monkeypatch.setattr(agent,'llm_enabled',lambda *_:True)
    monkeypatch.setattr(agent,'generate',lambda *a,**k:{'title':'Архитектура','tasks':[{'title':'Подготовить описание','evidence':quote,'due_at':deadline}]})
    with SessionLocal() as db:
        result=agent.protocol(db,pid,'Архитектура',transcript)
        assert result['tasks'][0]['due_at'] is None
        assert result['tasks'][0]['timestamp']=='[00:01:24]'
        assert result['open_questions']
    with pytest.raises(ValueError):agent.ExtractedTask(title='Ручная правка',evidence=quote,due_at='2024-01-31')


def test_protocol_keeps_exact_source_date_and_rejects_invented_quote(ctx,monkeypatch):
    client,base,state,profiles=ctx;pid=profiles[0]['id']
    quote='Подготовить описание 2026-12-10T18:00:00+03:00.'
    monkeypatch.setattr(agent,'llm_enabled',lambda *_:True)
    monkeypatch.setattr(agent,'generate',lambda *a,**k:{'title':'Архитектура','tasks':[{'title':'Описание','evidence':quote,'due_at':'2026-12-10T18:00:00+03:00'}]})
    with SessionLocal() as db:
        result=agent.protocol(db,pid,'Архитектура','00:02:00\n'+quote)
        assert result['tasks'][0]['due_at']=='2026-12-10T18:00:00+03:00'
        with pytest.raises(ValueError,match='точная цитата'):agent.protocol(db,pid,'Архитектура','Другая реплика.')


def test_evidence_recovers_source_timestamps_but_never_skips_spoken_words():
    source='00:00:07\nНужно подготовить описание.\n00:01:24\nИ согласовать архитектуру.'
    quote='Нужно подготовить описание.\nИ согласовать архитектуру.'
    restored=agent.source_evidence(source,quote)
    assert restored=='Нужно подготовить описание.\n00:01:24\nИ согласовать архитектуру.'
    assert restored in source
    altered='Нужно подготовить документ. И согласовать архитектуру.'
    assert agent.source_evidence(source,altered)==altered and altered not in source
    skipped='Нужно подготовить описание. Архитектуру.'
    assert agent.source_evidence(source,skipped)==skipped and skipped not in source
    ambiguous=source+'\n'+source
    assert agent.source_evidence(ambiguous,quote)==quote and quote not in ambiguous
