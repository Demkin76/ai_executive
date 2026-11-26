from datetime import datetime, timedelta, timezone
import pytest
from pydantic import ValidationError
from sqlalchemy import select
from app.config import Settings, settings
from app.db import SessionLocal
from app.models import Task, Approval

def test_demo_clock_risks_calendar_and_real_approval_expiry(ctx, monkeypatch):
    c,b,s,ps=ctx
    simulated=datetime(2030,12,19,12,tzinfo=timezone.utc)
    due='2030-12-18T18:00:00+03:00'
    tid=s['tasks'][0]['id']
    with SessionLocal() as db:
        task=db.get(Task,tid);task.due_at=due;task.status='in_progress';db.commit()
    monkeypatch.setattr(settings(),'demo_now',simulated)
    assert c.post(b+'/scan').status_code==200
    state=c.get(b+'/state').json()
    task=next(t for t in state['tasks'] if t['id']==tid)
    assert task['status']=='overdue' and task['due_at']==due
    assert state['clock']=={'now':simulated.isoformat(),'simulated':True}
    risk=next(r for r in state['risks'] if r['task_id']==tid)
    assert '2030-12-19' in risk['evidence']
    a=c.post(b+'/risks/'+risk['id']+'/choose',json={'choice':'meeting'}).json()
    assert datetime.fromisoformat(a['payload']['start'])>simulated
    result=c.post(b+'/actions/'+a['id']+'/approve',json={'content_hash':a['content_hash']})
    assert result.json()['status']=='completed'
    with SessionLocal() as db:
        approval=db.scalar(select(Approval).where(Approval.action_id==a['id']))
        assert datetime.now(timezone.utc)<datetime.fromisoformat(approval.expires_at)<datetime.now(timezone.utc)+timedelta(minutes=31)
    # Auth remains valid despite years of business-time simulation.
    assert c.get('/api/me').status_code==200
    other=c.get('/api/p/'+ps[1]['id']+'/state').json()
    assert not any(t['id']==tid for t in other['tasks'])

@pytest.mark.parametrize('override',[{'mode':'LIVE','demo_now':'2030-12-19T12:00:00Z'}, {'demo_now':'2030-12-19T12:00:00'}, {'demo_now':'2030-12-19T12:00:00Z','external_actions_enabled':True}, {'public_demo':True,'external_actions_enabled':True}, {'public_demo':True,'llm_external_data_consent':True}])
def test_invalid_demo_configuration_fails_closed(override):
    with pytest.raises(ValidationError): Settings(_env_file=None,**override)

def test_public_demo_blocks_service_and_upload_paths_but_allows_local_approval(ctx,monkeypatch):
    c,b,s,_=ctx;monkeypatch.setattr(settings(),'public_demo',True)
    for method,path in [('PUT','/integrations/llm'),('POST','/integrations/llm/test'),('POST','/emails/sync'),('POST','/meetings/upload'),('POST','/speech/preview'),('POST','/live-meetings'),('POST','/chat'),('PATCH','/profile')]:
        assert c.request(method,b+path,json={}).status_code==403
    assert c.post('/api/profiles',json={'name':'untrusted'}).status_code==403
    a=c.post(b+'/emails/'+s['emails'][0]['id']+'/reply',json={'draft':'Проверка стенда'}).json()
    r=c.post(b+'/actions/'+a['id']+'/approve',json={'content_hash':a['content_hash']})
    assert r.json()['status']=='simulated'
    assert c.get(b+'/state').json()['public_demo'] is True
