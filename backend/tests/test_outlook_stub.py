from sqlalchemy import select
from app.db import SessionLocal
from app.models import Action,Integration,Meeting,Profile
from app.services import prepare_action,prepare_protocol,approve,drain
from app.config import settings
from app import integrations


def test_live_stub_requires_approval_and_never_becomes_real(ctx,monkeypatch):
    c,b,_,profiles=ctx
    assert c.post(b+'/outlook/stub').json()['status']=='simulated'
    assert c.post(b+'/integrations/email/test').json()['delivery']=='simulated'
    monkeypatch.setattr(settings(),'mode','LIVE');monkeypatch.setattr(settings(),'external_actions_enabled',True)
    def network_forbidden(*a,**k): raise AssertionError('stub must not call mail adapter')
    monkeypatch.setattr(integrations,'send_mail',network_forbidden)
    with SessionLocal() as db:
        p=db.get(Profile,profiles[0]['id']);p.preferences={**p.preferences,'protocol_recipients':['self@example.invalid']}
        m=db.scalar(select(Meeting).where(Meeting.profile_id==p.id))
        # No unrelated employee notifications or calendar writes in this mail test.
        m.protocol={**m.protocol,'tasks':[]}
        a=prepare_protocol(db,p.id,m);db.commit()
        assert a.payload['distribution']['mail_delivery']=='outlook_stub'
        assert not db.scalars(select(Action).where(Action.tool=='send_email')).all()
        row=db.scalar(select(Integration).where(Integration.profile_id==p.id,Integration.kind=='email'))
        row.config={'provider':'outlook'};db.commit() # Cannot upgrade an approved stub to a real send.
        approve(db,p.id,a.id,a.content_hash,'telegram_manager');drain(db,p.id)
        letters=db.scalars(select(Action).where(Action.tool=='send_email')).all()
        assert len(letters)==1
        letter=letters[0]
        assert letter.status=='simulated' and letter.result['provider']=='outlook_stub'
        assert letter.result['to']=='self@example.invalid'
        assert letter.result['body']==a.payload['distribution']['body']
        assert letter.attempts==1
        approve(db,p.id,a.id,a.content_hash,'telegram_manager');drain(db,p.id)
        assert len(db.scalars(select(Action).where(Action.tool=='send_email')).all())==1
        assert c.get('/api/p/'+profiles[1]['id']+'/state').json()['actions']==[]


def test_real_approval_cannot_silently_switch_to_stub(ctx,monkeypatch):
    c,b,_,profiles=ctx
    monkeypatch.setattr(settings(),'mode','LIVE');monkeypatch.setattr(settings(),'external_actions_enabled',True)
    with SessionLocal() as db:
        a=prepare_action(db,profiles[0]['id'],'send_email',{'to':'self@example.invalid','subject':'Test','body':'Body'},'test');db.commit()
        assert a.payload['mail_delivery']=='external'
        c.post(b+'/outlook/stub')
        result=approve(db,profiles[0]['id'],a.id,a.content_hash,'manager')
        assert result.status=='blocked' and 'Режим почты изменился' in result.result['error']
    import pytest
    with pytest.raises(integrations.NotConfigured,match='не читает входящие'):
        integrations.fetch_mail({'provider':'outlook_stub'})
