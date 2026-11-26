"""Evidence-preserving duplicate review; no model may silently merge tasks."""
from difflib import SequenceMatcher
from sqlalchemy import select
from .models import Task,TaskSource,TaskUpdate

def normalized(value): return ' '.join(value.casefold().split())
def candidates(db,pid,title,employee_id=None):
    matches=[]
    for t in db.scalars(select(Task).where(Task.profile_id==pid)):
        similarity=SequenceMatcher(None,normalized(title),normalized(t.title)).ratio()
        if similarity>=0.76:
            matches.append({'id':t.id,'title':t.title,'employee_id':t.employee_id,'due_at':t.due_at,'status':t.status,'exact':normalized(title)==normalized(t.title) and employee_id==t.employee_id})
    return matches[:8]
def review_duplicates(db,pid,protocol):
    for t in protocol.get('tasks',[]):
        t['duplicate_candidates']=candidates(db,pid,t['title'],t.get('employee_id'))
    return protocol

def add_source(db,task,source_id,evidence):
    if source_id=='manual': return
    if not db.scalar(select(TaskSource).where(TaskSource.task_id==task.id,TaskSource.source_id==source_id)):
        db.add(TaskSource(profile_id=task.profile_id,task_id=task.id,source_id=source_id,evidence=evidence))
        db.add(TaskUpdate(profile_id=task.profile_id,task_id=task.id,text='Добавлен подтверждённый источник: '+source_id,actor='Руководитель'))
