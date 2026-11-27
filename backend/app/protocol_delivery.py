"""Explicit protocol distribution and manager review; content is frozen before approval."""
from sqlalchemy import select
from .models import Action,Employee,Integration,Meeting
from .security import digest


def protocol_text(db,pid,protocol):
    lines=[]
    for field,label in [('title','Протокол'),('date','Дата'),('participants','Участники'),('topics','Темы'),('decisions','Решения'),('agreements','Договорённости'),('risks','Риски'),('open_questions','Открытые вопросы')]:
        value=protocol.get(field)
        if value: lines.append(label+': '+('; '.join(value) if isinstance(value,list) else str(value)))
    lines.append('Поручения:')
    if protocol.get('timing_note'): lines.append('Таймкоды: '+protocol['timing_note'])
    for i,task in enumerate(protocol.get('tasks',[]),1):
        employee=db.scalar(select(Employee).where(Employee.profile_id==pid,Employee.id==task.get('employee_id'))) if task.get('employee_id') else None
        lines.append(f'{i}. {task["title"]}\nИсполнитель: {employee.name if employee else "требует уточнения"}\nСрок: {task.get("due_at") or "требует уточнения"}\n{task.get("description", "")}\nИсточник {task.get("timestamp") or ""}: {task.get("evidence", "")}')
    return '\n\n'.join(lines)


def queue_protocol_reviews(db,profile):
    """Scheduled, opt-in manager-only notification. Never approves the business action."""
    if not profile.preferences.get('protocol_notifications'): return
    integration=db.scalar(select(Integration).where(Integration.profile_id==profile.id,Integration.kind=='telegram'))
    if not integration or not integration.config.get('manager_id'): return
    from .services import prepare_action,prepare_protocol
    from .policies import authorize_notification_rule
    from fastapi import HTTPException
    for meeting in db.scalars(select(Meeting).where(Meeting.profile_id==profile.id,Meeting.status=='draft')):
        try:
            action=prepare_protocol(db,profile.id,meeting)
            command='/review '+action.id
        except HTTPException as error:
            if error.status_code!=409: raise
            command='Есть похожие поручения: уточните связи в веб-интерфейсе, затем /protocol '+meeting.id
        key='protocol-review-'+meeting.id+'-'+digest(meeting.protocol)[:16]
        # Including failed/unknown prevents scheduled retries after ambiguous delivery.
        if db.scalar(select(Action.id).where(Action.profile_id==profile.id,Action.idempotency_key==key)): continue
        text='Новый протокол ждёт вашего решения.\n\n'+protocol_text(db,profile.id,meeting.protocol)+'\n\n'+command+'\nНичего не рассылается до вашего утверждения.'
        notification=prepare_action(db,profile.id,'notify',{'chat_id':str(integration.config['manager_id']),'text':text},'Доставить руководителю новый протокол по включённому правилу',key)
        authorize_notification_rule(db,profile,notification,'protocol_notifications')
