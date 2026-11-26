"""Measured operational metrics; unknown prices remain unknown."""
from collections import Counter

def calculate(s):
    usage=s['usage'];llm=[u for u in usage if u['purpose'] not in ('avatar','stt','tts','protocol_pipeline')]
    costs={}
    for purpose in ('email','protocol','agent','stt','tts','avatar'):
        rows=[u for u in usage if u['purpose']==purpose];known=[u['cost'] for u in rows if u['cost'] is not None]
        costs[purpose]={'requests':len(rows),'known_cost_usd':sum(known),'unknown':len(rows)-len(known),'average_cost_usd':sum(known)/len(rows) if rows and len(known)==len(rows) else None,'average_ms':round(sum(u['duration_ms'] for u in rows)/len(rows)) if rows else None}
    sources=Counter(r['task_id'] for r in s['task_sources'])
    automatic={a['action_id'] for a in s['approvals'] if a['approved_by'].startswith('rule:')}
    auto=[a for a in s['actions'] if a['id'] in automatic and a['tool']=='send_email' and a['status'] in ('completed','simulated')]
    processed=sum(m['status']!='new' for m in s['emails'])
    pipelines=[u['duration_ms'] for u in usage if u['purpose']=='protocol_pipeline']
    return {'processed_emails':processed,'automatically_processed':len(auto),'automatic_percent':round(100*len(auto)/processed,1) if processed else 0,'automatic_simulated':sum(a['status']=='simulated' for a in auto),
            'approval_actions':sum(a['status']=='pending' for a in s['actions']),'done_tasks':sum(t['status']=='done' for t in s['tasks']),'overdue_tasks':sum(t['status']=='overdue' for t in s['tasks']),
            'repeated_tasks':sum(count>1 for count in sources.values()),'protocol_average_ms':round(sum(pipelines)/len(pipelines)) if pipelines else None,'llm_requests':len(llm),'costs':costs}
