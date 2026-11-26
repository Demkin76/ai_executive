"""Transparent factual signals, never statistical probability claims."""
from datetime import datetime,timedelta,timezone
from collections import defaultdict

def insights(s):
    active=[t for t in s['tasks'] if t['status'] not in ('done','cancelled')];updates=defaultdict(list);sources=defaultdict(list)
    for u in s['task_updates']:updates[u['task_id']].append(u['created_at'])
    for src in s['task_sources']:sources[src['task_id']].append(src['source_id'])
    cutoff=datetime.fromisoformat(s['clock']['now'])-timedelta(days=7) if s.get('clock') else datetime.now(timezone.utc)-timedelta(days=7)
    stale=[{'task_id':t['id'],'title':t['title'],'last_activity':max(updates[t['id']]+[t['created_at']])} for t in active if datetime.fromisoformat(max(updates[t['id']]+[t['created_at']]))<cutoff]
    repeated=[{'task_id':t['id'],'title':t['title'],'source_count':len(sources[t['id']])} for t in s['tasks'] if len(sources[t['id']])>1]
    workload=[{'id':e['id'],'name':e['name'],'active':sum(t['employee_id']==e['id'] for t in active),'overdue':sum(t['employee_id']==e['id'] and t['status']=='overdue' for t in active)} for e in s['employees']]
    return {'stale':stale,'repeated':repeated,'workload':workload,'basis':'Нет обновлений 7 дней — сигнал запросить статус, а не доказательство отсутствия работы. Количество задач не измеряет сложность или загрузку в часах.'}
