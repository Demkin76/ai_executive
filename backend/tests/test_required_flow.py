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
