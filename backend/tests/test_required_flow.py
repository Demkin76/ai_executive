from sqlalchemy import select
from app.db import SessionLocal
from app.models import Profile,Email,Action
from app.worker import brief
from app import integrations

def test_brief_details_scoped_and_no_double_count(ctx):
    _,_,state,profiles=ctx
    with SessionLocal() as db:
        p=db.get(Profile,profiles[0]['id'])
        mail=db.scalar(select(Email).where(Email.profile_id==p.id))
        mail.category='decision';mail.status='review';mail.subject='Нужно решение по сроку';mail.summary='Подтвердить дату'
        db.flush()
        result=brief(db,p)
        assert 'Подтвердить дату' in result and '/email '+mail.id in result
        other=Email(profile_id=profiles[1]['id'],message_id='private',subject='ЧУЖОЕ РЕШЕНИЕ',sender='a@example.com',body='private',status='review',category='decision')
        db.add(other);db.flush()
        assert 'ЧУЖОЕ РЕШЕНИЕ' not in brief(db,p)
        a=Action(profile_id=p.id,tool='send_email',payload={'email_id':mail.id,'subject':mail.subject},content_hash='hash',idempotency_key='brief-test',reason='Проверить текст')
        db.add(a);db.flush()
        result=brief(db,p)
        assert '/email '+mail.id not in result and '/review '+a.id in result

def test_long_telegram_delivery_no_retry_on_partial_failure(monkeypatch):
    import telebot
    sent=[]
    class Bot:
        def __init__(self,*a,**kw): pass
        def send_message(self,chat,text):
            sent.append(text)
            if len(sent)==2: raise TimeoutError()
            return type('Message',(),{'message_id':1})()
    monkeypatch.setattr(telebot,'TeleBot',Bot)
    import pytest
    with pytest.raises(integrations.DeliveryUnknown):
        integrations.telegram_send({'token':'test'},{'chat_id':'manager','text':'x'*5000})
    assert len(sent)==2 and len(sent[0])<4096

def test_protocol_review_opt_in_scoped_once_and_no_auto_approval(ctx):
    from app.protocol_delivery import queue_protocol_reviews
    from app.models import Integration,Meeting
    c,b,state,profiles=ctx
    with SessionLocal() as db:
        p=db.get(Profile,profiles[0]['id'])
        db.add(Integration(profile_id=p.id,kind='telegram',config={'manager_id':'123'},encrypted_secrets=''))
        db.flush();queue_protocol_reviews(db,p)
        assert not db.scalars(select(Action).where(Action.tool=='notify')).all()
        p.preferences={**p.preferences,'protocol_notifications':True}
        queue_protocol_reviews(db,p);db.flush()
        notices=db.scalars(select(Action).where(Action.tool=='notify')).all()
        assert notices and all(a.payload['chat_id']=='123' and a.status=='queued' for a in notices)
        count=len(notices);notices[0].status='unknown';db.flush()
        queue_protocol_reviews(db,p);db.flush()
        assert len(db.scalars(select(Action).where(Action.tool=='notify')).all())==count
        assert all(m.status=='draft' for m in db.scalars(select(Meeting).where(Meeting.profile_id==p.id)))
        assert not db.scalars(select(Action).where(Action.profile_id==profiles[1]['id'])).all()

def test_distribution_is_bound_to_approval_not_later_preferences(ctx):
    from app.models import Meeting
    from app.services import prepare_protocol,approve,drain
    c,b,state,profiles=ctx
    with SessionLocal() as db:
        p=db.get(Profile,profiles[0]['id']);p.preferences={**p.preferences,'protocol_recipients':['test@outlook.com']}
        m=db.scalar(select(Meeting).where(Meeting.profile_id==p.id))
        a=prepare_protocol(db,p.id,m);db.commit()
        assert a.payload['distribution']['recipients']==['test@outlook.com']
        original=a.payload['distribution']['body']
        p.preferences={**p.preferences,'protocol_recipients':['changed@outlook.com']};db.commit()
        approve(db,p.id,a.id,a.content_hash,'manager');drain(db,p.id)
        sent=[x for x in db.scalars(select(Action).where(Action.tool=='send_email')) if x.payload.get('meeting_id')==m.id]
        assert len(sent)==1 and sent[0].payload['to']=='test@outlook.com'
        assert sent[0].payload['body']==original and sent[0].status=='simulated'
        approve(db,p.id,a.id,a.content_hash,'manager');drain(db,p.id)
        assert len(db.scalars(select(Action).where(Action.tool=='send_email')).all())==1

def test_only_approved_corrections_enter_future_model_context(ctx):
    from app.agent import memory_text
    from app.models import Memory
    c,b,state,profiles=ctx;mail=state['emails'][0];pid=profiles[0]['id']
    a=c.post(b+'/emails/'+mail['id']+'/reply',json={'draft':'Коротко: сначала факты, затем следующий шаг.'}).json()
    with SessionLocal() as db:
        assert not db.scalars(select(Memory).where(Memory.kind=='correction')).all()
    c.post(b+'/actions/'+a['id']+'/approve',json={'content_hash':a['content_hash']})
    with SessionLocal() as db:
        memories=db.scalars(select(Memory).where(Memory.kind=='correction')).all()
        assert len(memories)==1 and 'Коротко: сначала факты' in memories[0].text
        assert any('Коротко: сначала факты' in x for x in memory_text(db,pid))
        assert not any('Коротко: сначала факты' in x for x in memory_text(db,profiles[1]['id']))
        memories[0].enabled=False;db.commit()
        assert not any('Коротко: сначала факты' in x for x in memory_text(db,pid))

def test_rejected_edit_is_not_learned(ctx):
    from app.models import Memory
    c,b,state,profiles=ctx
    a=c.post(b+'/emails/'+state['emails'][0]['id']+'/reply',json={'draft':'Не запоминать без утверждения'}).json()
    c.post(b+'/actions/'+a['id']+'/reject')
    with SessionLocal() as db: assert not db.scalars(select(Memory).where(Memory.kind=='correction')).all()


def test_correction_remembers_edit_at_end_of_long_document():
    from app.learning import correction_example
    prefix='Неизменённый текст. '*200
    correction=correction_example('protocol',prefix+'Обещаем завтра.',prefix+'Срок требует подтверждения.')
    assert 'Обещаем завтра.' in correction['before']
    assert 'Срок требует подтверждения.' in correction['after']


def test_imported_mail_analysis_applies_only_enabled_safe_rule(ctx,monkeypatch):
    from app import agent
    from app.models import Approval
    c,b,_,profiles=ctx
    c.post(b+'/outlook/stub')
    c.post(b+'/rules',json={'name':'Подтверждение получения дашборда','sender':'report@example.invalid','subject_contains':'Дашборд','reply_template':'Спасибо, обновление получено.','enabled':True})
    def analyze(db,pid,mail):mail.status='review';mail.category='information';mail.draft='Черновик модели'
    monkeypatch.setattr(agent,'analyze_mail',analyze)
    with SessionLocal() as db:
        safe=Email(profile_id=profiles[0]['id'],message_id='rule-safe',sender='report@example.invalid',subject='Дашборд обновлён',body='Показатели обновлены.')
        sensitive=Email(profile_id=profiles[0]['id'],message_id='rule-critical',sender='report@example.invalid',subject='Дашборд бюджета',body='Согласуйте бюджет 600 тысяч рублей.')
        db.add_all([safe,sensitive]);db.commit();safe_id=safe.id;critical_id=sensitive.id
    assert c.post(b+'/emails/'+safe_id+'/analyze').json()['status']=='simulated'
    c.post(b+'/emails/'+critical_id+'/analyze')
    assert c.post(b+'/emails/'+safe_id+'/analyze').json()['status']=='simulated'
    with SessionLocal() as db:
        actions=db.scalars(select(Action).where(Action.tool=='send_email')).all()
        assert len(actions)==1 and actions[0].payload['email_id']==safe_id
        assert actions[0].payload['body']=='Спасибо, обновление получено.' and actions[0].attempts==1
        assert db.scalar(select(Approval).where(Approval.action_id==actions[0].id)).approved_by.startswith('rule:')
