import json, secrets, time
from datetime import datetime, timedelta, timezone
from sqlalchemy import select, update
from fastapi import HTTPException
from .models import *
from .security import digest
from .config import settings
from .business_clock import business_now,clock_state
from . import integrations
from .schemas import TaskInput
from .policies import external_gate,current_rule_valid

def serialize(obj): return {c.name:getattr(obj,c.name) for c in obj.__table__.columns}
def scoped(db,model,pid,id):
    obj=db.scalar(select(model).where(model.id==id,model.profile_id==pid))
    if not obj: raise HTTPException(404,'Запись не найдена')
    return obj

def audit(db,pid,tool,status,detail,action_id=None,actor='system'):
    db.add(Audit(profile_id=pid,tool=tool,status=status,detail=detail,action_id=action_id,actor=actor))

def snapshot(db,pid):
    mapping={'employees':Employee,'emails':Email,'meetings':Meeting,'tasks':Task,'task_updates':TaskUpdate,'memory':Memory,'actions':Action,'events':CalendarEvent,'risks':Risk,'audit':Audit,'usage':Usage,'rules':PolicyRule,'knowledge':KnowledgeSource,'meeting_sessions':MeetingSession,'task_sources':TaskSource,'notifications':Notification,'approvals':Approval}
    result={key:[serialize(r) for r in db.scalars(select(model).where(model.profile_id==pid)).all()] for key,model in mapping.items()}
    # Records created before TaskSource retain their original provenance as well.
    links={(r['task_id'],r['source_id']) for r in result['task_sources']}
    for task in result['tasks']:
        source=task.get('source_id')
        if source and source!='manual' and (task['id'],source) not in links:
            result['task_sources'].append({'id':'legacy-'+task['id'],'profile_id':pid,'task_id':task['id'],'source_id':source,'evidence':task.get('description',''),'created_at':task['created_at']})
    for employee in result['employees']:
        employee.pop('invite_hash',None); employee.pop('invite_expires',None)
    result['audit'].sort(key=lambda r:r['created_at'],reverse=True)
    result['emails'].sort(key=lambda r:(r['priority'] in ('critical','high'),r['received_at']),reverse=True)
    result['integrations']=[{'kind':r.kind,'config':r.config,'has_secrets':bool(r.encrypted_secrets),'status':r.status,'checked_at':r.checked_at} for r in db.scalars(select(Integration).where(Integration.profile_id==pid))]
    result['mode']=settings().mode
    result['external_enabled']=settings().external_actions_enabled
    result['llm_consent']=settings().llm_external_data_consent
    result['clock']=clock_state()
    result['public_demo']=settings().public_demo
    return result

def validate_employee(db,pid,eid):
    if eid: scoped(db,Employee,pid,eid)

def meeting_preparation(db,pid,title,meeting_id=None):
    words={w.casefold().strip('.,:;«»') for w in title.replace('·',' ').split() if len(w)>3}
    meetings=db.scalars(select(Meeting).where(Meeting.profile_id==pid).order_by(Meeting.created_at.desc())).all()
    related=[m for m in meetings if m.id!=meeting_id and any(w in m.title.casefold() for w in words)]
    source_ids={m.id for m in related}
    if meeting_id: source_ids.add(meeting_id)
    linked={r.task_id for r in db.scalars(select(TaskSource).where(TaskSource.profile_id==pid,TaskSource.source_id.in_(source_ids)))}
    questions=[]
    for task in db.scalars(select(Task).where(Task.profile_id==pid,Task.status.notin_(['done','cancelled']))):
        if task.source_id in source_ids or task.id in linked or any(w in task.title.casefold() for w in words):
            employee=db.get(Employee,task.employee_id) if task.employee_id else None
            questions.append({'task_id':task.id,'question':f'Каков результат поручения «{task.title}»? Исполнитель: {employee.name if employee else "не указан"}. Срок: {task.due_at or "не указан"}. Статус: {task.status}.'})
    return {'meeting':title,'questions':questions,'previous_meetings':[{'id':m.id,'title':m.title,'decisions':m.protocol.get('decisions',[]),'status':m.status} for m in related[:10]]}

def create_task(db,pid,data):
    item=TaskInput.model_validate(data)
    validate_employee(db,pid,item.employee_id)
    # Same normalized title/owner is treated conservatively as duplicate, across sources.
    key=digest({'title':' '.join(item.title.casefold().split()),'owner':item.employee_id})
    existing=db.scalar(select(Task).where(Task.profile_id==pid,Task.dedupe_key==key))
    from .review import add_source
    if item.duplicate_of:
        existing=scoped(db,Task,pid,item.duplicate_of)
    if existing and not item.create_separate:
        add_source(db,existing,item.source_id,item.description)
        return existing,False
    if item.create_separate: key=digest({'key':key,'new':uid()})
    task=Task(profile_id=pid,**item.model_dump(exclude={'duplicate_of','create_separate'}),dedupe_key=key,status='planned' if item.employee_id and item.due_at else 'clarification')
    db.add(task); db.flush()
    db.add(TaskUpdate(profile_id=pid,task_id=task.id,text='Поручение создано',actor='Руководитель'))
    add_source(db,task,item.source_id,item.description)
    audit(db,pid,'create_task','completed',task.title)
    return task,True

TOOLS={'approve_protocol','send_email','create_task','notify','calendar','risk_response','join_meeting','meeting_message','leave_meeting','avatar_speak','send_invite','change_deadline'}
def prepare_action(db,pid,tool,payload,reason,key=None):
    if tool not in TOOLS: raise HTTPException(400,'Инструмент не разрешён')
    if tool in ('send_email','send_invite') and 'mail_delivery' not in payload:
        payload={**payload,'mail_delivery':integrations.mail_delivery(db,pid)}
    if tool=='create_task':
        payload=TaskInput.model_validate(payload).model_dump(); validate_employee(db,pid,payload.get('employee_id'))
        if payload.get('duplicate_of'): scoped(db,Task,pid,payload['duplicate_of'])
        elif not payload.get('create_separate'):
            from .review import candidates
            exact=next((t for t in candidates(db,pid,payload['title'],payload.get('employee_id')) if t['exact']),None)
            if exact: payload['duplicate_of']=exact['id'];reason+=' Существующее поручение будет связано с новым источником; его срок и статус не изменятся.'
    if tool in ('calendar','create_task','approve_protocol','change_deadline','risk_response'):
        payload={**payload,'calendar_delivery':payload.get('calendar_delivery',integrations.calendar_delivery(db,pid)),'mail_delivery':payload.get('mail_delivery',integrations.mail_delivery(db,pid))}
    h=digest({'tool':tool,'payload':payload})
    key=key or h
    old=db.scalar(select(Action).where(Action.profile_id==pid,Action.idempotency_key==key))
    if old:
        if old.status not in ('rejected','expired') and (old.status in ('unknown','running','completed','simulated') or datetime.fromisoformat(old.created_at)+timedelta(hours=24)>datetime.now(timezone.utc)): return old
        key=digest({'previous':old.id,'new':uid()})
    action=Action(profile_id=pid,tool=tool,payload=payload,content_hash=h,idempotency_key=key,reason=reason)
    db.add(action); db.flush(); audit(db,pid,tool,'pending',reason,action.id)
    return action

def prepare_calendar_change(db,pid,event,payload,reason):
    payload={**payload,'calendar_delivery':integrations.calendar_delivery(db,pid),'mail_delivery':integrations.mail_delivery(db,pid)}
    payload={**payload,'cancelled_attendees':[email for email in event.attendees if email not in payload.get('attendees',[])]}
    previous=[a for a in db.scalars(select(Action).where(Action.profile_id==pid,Action.tool=='calendar')) if a.payload.get('event_id')==event.id]
    if any(a.status in ('queued','running','unknown') for a in previous):
        raise HTTPException(409,'Сначала проверьте результат предыдущего изменения события')
    for a in previous:
        if a.status in ('pending','blocked','failed'):
            if a.payload==payload: return a
            a.status='rejected';a.updated_at=now();audit(db,pid,'calendar','rejected','Заменено новым предложением изменения',a.id)
    completed=sorted((a for a in previous if a.status in ('completed','simulated')),key=lambda a:a.updated_at)
    key=digest({'event_id':event.id,'payload':payload,'previous':completed[-1].id if completed else None})
    return prepare_action(db,pid,'calendar',payload,reason,key)

def approve(db,pid,aid,expected_hash,actor):
    action=scoped(db,Action,pid,aid)
    if action.content_hash!=expected_hash: raise HTTPException(409,'Содержимое изменилось. Откройте действие и подтвердите заново.')
    if action.status in ('queued','running','completed','simulated'): return action
    if action.status not in ('pending','blocked','expired','failed'): raise HTTPException(409,'Это действие нельзя подтвердить повторно')
    if datetime.fromisoformat(action.created_at)+timedelta(hours=24)<datetime.now(timezone.utc):
        raise HTTPException(409,'Предложение старше 24 часов. Создайте новое с актуальным содержимым.')
    claimed=db.execute(update(Action).where(Action.id==aid,Action.status.in_(['pending','blocked','expired','failed']),Action.content_hash==expected_hash).values(status='queued',updated_at=now()))
    if claimed.rowcount!=1:
        db.rollback();db.refresh(action)
        if action.status in ('queued','running','completed','simulated'): return action
        raise HTTPException(409,'Состояние действия изменилось')
    old=db.scalar(select(Approval).where(Approval.action_id==aid))
    if old: db.delete(old); db.flush()
    db.add(Approval(profile_id=pid,action_id=aid,content_hash=expected_hash,approved_by=actor,expires_at=(datetime.now(timezone.utc)+timedelta(minutes=30)).isoformat()))
    action.status='queued'; action.updated_at=now(); audit(db,pid,action.tool,'approved','Утверждено конкретное содержимое; срок 30 минут',aid,actor)
    db.commit(); return execute(db,aid)

def child_action(db,parent,tool,payload,key):
    if tool=='calendar':
        payload={**payload,'calendar_delivery':parent.payload.get('calendar_delivery','external'),'mail_delivery':parent.payload.get('mail_delivery','external')}
    if tool=='send_invite': payload={**payload,'mail_delivery':parent.payload.get('mail_delivery','external')}
    child=prepare_action(db,parent.profile_id,tool,payload,'Входит в утверждённое действие '+parent.id,key)
    if child.status=='pending':
        approval=db.scalar(select(Approval).where(Approval.action_id==parent.id))
        db.add(Approval(profile_id=parent.profile_id,action_id=child.id,content_hash=child.content_hash,approved_by=approval.approved_by,expires_at=approval.expires_at))
        child.status='queued'
    return child

def task_effects(db,parent,task):
    # Derived only from fields shown in the parent approval; no model-generated recipients.
    if task.employee_id:
        employee=scoped(db,Employee,parent.profile_id,task.employee_id)
        child_action(db,parent,'notify',{'employee_id':employee.id,'chat_id':employee.telegram_id,'text':f'Поручение: {task.title}\nСрок: {task.due_at or "уточнить"}\nID: {task.id}'},'notify-task-'+task.id)
    if task.due_at:
        start=datetime.fromisoformat(task.due_at)
        child_action(db,parent,'calendar',{'title':task.title,'start':start.isoformat(),'end':(start+timedelta(minutes=15)).isoformat(),'task_id':task.id},'calendar-task-'+task.id)

def next_slot(db,pid,duration=15):
    from zoneinfo import ZoneInfo
    profile=db.get(Profile,pid); zone=ZoneInfo(profile.timezone)
    current=business_now().astimezone(zone)+timedelta(hours=1)
    current=current.replace(minute=0,second=0,microsecond=0)
    events=db.scalars(select(CalendarEvent).where(CalendarEvent.profile_id==pid,CalendarEvent.status!='removed')).all()
    for _ in range(24*14):
        if current.weekday()<5 and int(profile.preferences.get('work_start',9))<=current.hour<int(profile.preferences.get('work_end',18)):
            end=current+timedelta(minutes=duration)
            if end>current.replace(hour=int(profile.preferences.get('work_end',18))%24)+timedelta(days=int(profile.preferences.get('work_end',18))==24):
                current+=timedelta(hours=1);continue
            if all(end<=datetime.fromisoformat(e.start) or current>=datetime.fromisoformat(e.end) for e in events): return current.isoformat(),end.isoformat()
        current+=timedelta(hours=1)
    raise HTTPException(409,'Нет свободного окна в ближайшие две недели')

def prepare_protocol(db,pid,meeting):
    from .agent import Protocol
    validated=Protocol.model_validate(meeting.protocol).model_dump()
    if meeting.protocol.get('timing_note'):
        validated['timing_note']=meeting.protocol['timing_note']
    from .review import review_duplicates
    validated=review_duplicates(db,pid,validated)
    for task in validated['tasks']:
        validate_employee(db,pid,task.get('employee_id'))
        if task.get('duplicate_of'): scoped(db,Task,pid,task['duplicate_of'])
        if task['duplicate_candidates'] and not task.get('duplicate_of') and not task.get('create_separate'):
            raise HTTPException(409,'Есть похожие поручения. Выберите связь с существующим или создание отдельного поручения.')
    meeting.protocol=validated
    from .protocol_delivery import protocol_text
    from .schemas import EventInput
    recipients=EventInput.valid_emails(db.get(Profile,pid).preferences.get('protocol_recipients',[]))
    payload={'meeting_id':meeting.id,'protocol':validated}
    from .learning import protocol_correction
    correction=protocol_correction(db,pid,meeting)
    if correction: payload['manager_correction']=correction
    if recipients:
        payload['distribution']={'recipients':recipients,'subject':'Протокол: '+meeting.title,'body':protocol_text(db,pid,validated),'mail_delivery':integrations.mail_delivery(db,pid)}
    return prepare_action(db,pid,'approve_protocol',payload,'Утвердить протокол, создать поручения, уведомления исполнителям и события по срокам'+('; разослать полный протокол указанным получателям' if recipients else ''))

def prepare_risk(db,pid,risk,choice):
    task=scoped(db,Task,pid,risk.task_id)
    payload={'risk_id':risk.id,'task_id':task.id,'choice':choice,'title':task.title}
    if choice=='meeting':
        start,end=next_slot(db,pid); payload.update(start=start,end=end)
    if task.employee_id:
        employee=scoped(db,Employee,pid,task.employee_id)
        payload.update(employee_id=employee.id,chat_id=employee.telegram_id)
        if choice=='meeting' and employee.email: payload['attendees']=[employee.email]
    payload['text']=f'Просим сообщить статус, препятствия и предложить срок по поручению «{task.title}».' if choice=='status' else f'Обсуждение поручения «{task.title}»: {payload.get("start","")}'
    return prepare_action(db,pid,'risk_response',payload,'Выбран вариант: '+choice+'. Встреча планируется по локальному календарю; перед LIVE синхронизируйте занятость.')

def execute(db,aid):
    started=time.monotonic()
    action=db.get(Action,aid)
    if not action or action.status!='queued': return action
    approval=db.scalar(select(Approval).where(Approval.action_id==aid))
    if not approval or not current_rule_valid(db,action,approval) or approval.content_hash!=digest({'tool':action.tool,'payload':action.payload}) or datetime.fromisoformat(approval.expires_at)<datetime.now(timezone.utc):
        action.status='expired'; audit(db,action.profile_id,action.tool,'expired','Подтверждение отсутствует, истекло или содержимое изменено',aid); db.commit(); return action
    changed=db.execute(update(Action).where(Action.id==aid,Action.status=='queued').values(status='running',attempts=Action.attempts+1,updated_at=now()))
    db.commit()
    if changed.rowcount!=1: db.refresh(action); return action
    pid=action.profile_id; p=action.payload; result={}; simulated=False; dispatched=False
    try:
        if action.tool=='approve_protocol':
            meeting=scoped(db,Meeting,pid,p['meeting_id'])
            if digest(meeting.protocol)!=digest(p['protocol']): raise ValueError('Протокол изменён после подготовки подтверждения')
            ids=[]
            for item in p['protocol']['tasks']:
                task,new=create_task(db,pid,{'title':item['title'],'employee_id':item.get('employee_id'),'due_at':item.get('due_at'),'description':item.get('description') or item['evidence'],'priority':item.get('priority','normal'),'source_id':meeting.id,'duplicate_of':item.get('duplicate_of'),'create_separate':item.get('create_separate',False)})
                ids.append(task.id)
                if new: task_effects(db,action,task)
            meeting.status='approved'
            notice=db.scalar(select(Notification).where(Notification.key==pid+':protocol-'+meeting.id))
            if notice: notice.read=True;notice.body='Протокол утверждён. Поручения обработаны.'
            distribution=p.get('distribution')
            deliveries=[]
            if distribution:
                for recipient in distribution['recipients']:
                    child=child_action(db,action,'send_email',{'meeting_id':meeting.id,'to':recipient,'subject':distribution['subject'],'body':distribution['body'],'mail_delivery':distribution.get('mail_delivery','external')},'protocol-mail-'+aid+'-'+digest(recipient)[:12])
                    deliveries.append(child.id)
            result={'task_ids':ids,'distribution_action_ids':deliveries}
        elif action.tool=='create_task':
            task,new=create_task(db,pid,{k:v for k,v in p.items() if k not in ('calendar_delivery','mail_delivery')})
            if new: task_effects(db,action,task)
            result={'task_id':task.id,'created':new}
        elif action.tool=='change_deadline':
            task=scoped(db,Task,pid,p['task_id']);task.due_at=p['due_at']
            task.status='planned' if task.employee_id else 'clarification'
            db.add(TaskUpdate(profile_id=pid,task_id=task.id,text='Утверждён новый срок: '+task.due_at,actor='Руководитель'))
            for event in db.scalars(select(CalendarEvent).where(CalendarEvent.profile_id==pid,CalendarEvent.task_id==task.id)):
                start=datetime.fromisoformat(task.due_at)
                child_action(db,action,'calendar',{'title':event.title,'start':start.isoformat(),'end':(start+timedelta(minutes=15)).isoformat(),'event_id':event.id,'uid':event.uid,'attendees':event.attendees},'deadline-event-'+action.id+'-'+event.id)
            scan_risks(db,pid);result={'task_id':task.id,'due_at':task.due_at}
        elif action.tool=='risk_response':
            risk=scoped(db,Risk,pid,p['risk_id']); risk.choice=p['choice']; risk.status='monitoring' if p['choice']=='observe' else 'action_prepared'
            if p['choice']=='meeting': child_action(db,action,'calendar',{'title':'Статус: '+p['title'],'start':p['start'],'end':p['end'],'task_id':p['task_id'],'attendees':p.get('attendees',[])},'risk-cal-'+action.id)
            if p['choice']!='observe': child_action(db,action,'notify',{'employee_id':p.get('employee_id'),'chat_id':p.get('chat_id'),'text':p['text']},'risk-notify-'+action.id)
            result={'risk_id':risk.id,'choice':p['choice']}
        elif action.tool=='avatar_speak':
            external_gate(p,action.tool)
            from .avatar_live import dispatch
            dispatched=True
            result=dispatch(db,action)
        elif action.tool in ('join_meeting','meeting_message','leave_meeting'):
            external_gate(p,action.tool)
            from .meetings_live import dispatch
            dispatched=True
            result=dispatch(db,action)
        else:
            # Demo sink is explicit and leaves verifiable local artifacts, never claims delivery.
            if action.tool=='calendar' and p.get('calendar_delivery')=='local':
                result={'delivery':'saved_locally','uid':p.get('uid') or 'executive-'+aid,'message':'Событие сохранено во встроенном календаре Executive.'}
            elif action.tool=='send_invite' and p.get('mail_delivery')=='outlook_stub':
                simulated=True;result=integrations.send_invite({'provider':'outlook_stub'},p,aid)
            elif action.tool=='send_email' and p.get('mail_delivery')=='outlook_stub':
                simulated=True
                result={'delivery':'simulated','provider':'outlook_stub','message':'Заглушка Outlook: письмо сохранено только в Executive. Во внешний сервис ничего не отправлено.','to':p['to'],'subject':p['subject'],'body':p['body']}
            elif settings().mode=='DEMO' and not settings().external_actions_enabled:
                simulated=True; result={'delivery':'simulated','message':'Тестовый адаптер. Во внешний сервис ничего не отправлено.'}
            else:
                if action.tool=='calendar' and integrations.calendar_delivery(db,pid)=='local':
                    raise integrations.NotConfigured('Календарь изменился. Подготовьте новое подтверждение для встроенного календаря.')
                if action.tool in ('send_email','send_invite') and integrations.mail_delivery(db,pid)=='outlook_stub':
                    raise integrations.NotConfigured('Режим почты изменился. Подготовьте новое подтверждение с заглушкой Outlook.')
                external_gate(p,action.tool)
                dispatched=True
                if action.tool=='send_email': result=integrations.send_mail(integrations.config_for(db,pid,'email'),p,aid)
                elif action.tool=='notify':
                    if p.get('employee_id'):
                        employee=scoped(db,Employee,pid,p['employee_id'])
                        if employee.telegram_id!=p.get('chat_id'): raise integrations.NotConfigured('Привязка Telegram изменилась. Подготовьте новое уведомление.')
                    if not p.get('chat_id'): raise integrations.NotConfigured('У исполнителя не привязан Telegram')
                    result=integrations.telegram_send(integrations.config_for(db,pid,'telegram'),p)
                elif action.tool=='send_invite': result=integrations.send_invite(integrations.config_for(db,pid,'email'),p,aid)
                elif action.tool=='calendar': result=integrations.calendar_write(integrations.config_for(db,pid,'calendar'),p,aid)
            if action.tool=='send_email' and p.get('email_id'):
                mail=scoped(db,Email,pid,p['email_id']); mail.status='simulated' if simulated else 'sent'
            if action.tool=='calendar':
                saved_uid=result.get('uid') or p.get('uid') or 'executive-'+aid
                existing=db.scalar(select(CalendarEvent).where(CalendarEvent.profile_id==pid,CalendarEvent.id==p.get('event_id'))) if p.get('event_id') else None
                if existing:
                    existing.uid=saved_uid;existing.title=p['title']; existing.start=p['start']; existing.end=p['end']; existing.status='local' if p.get('calendar_delivery')=='local' else 'simulated' if simulated else 'synced';existing.attendees=p.get('attendees',[])
                elif not db.scalar(select(CalendarEvent).where(CalendarEvent.profile_id==pid,CalendarEvent.uid==saved_uid)):
                    db.add(CalendarEvent(profile_id=pid,uid=saved_uid,title=p['title'],start=p['start'],end=p['end'],task_id=p.get('task_id'),attendees=p.get('attendees',[]),status='local' if p.get('calendar_delivery')=='local' else 'simulated' if simulated else 'synced'))
                for recipient in ([] if result.get('invitations_sent') else p.get('attendees',[])):
                    child_action(db,action,'send_invite',{**p,'to':recipient,'uid':p.get('uid') or 'executive-'+aid},'invite-'+aid+'-'+digest(recipient)[:12])
                for recipient in ([] if result.get('invitations_sent') else p.get('cancelled_attendees',[])):
                    child_action(db,action,'send_invite',{**p,'to':recipient,'uid':p.get('uid') or 'executive-'+aid,'method':'CANCEL'},'cancel-invite-'+aid+'-'+digest(recipient)[:12])
        from .learning import remember_approved_correction
        remember_approved_correction(db,action)
        action.status='simulated' if simulated else 'completed'; action.result=result;action.duration_ms=int((time.monotonic()-started)*1000);action.updated_at=now()
        audit(db,pid,action.tool,action.status,json.dumps(result,ensure_ascii=False),aid)
        db.commit()
    except Exception as exc:
        db.rollback(); action=db.get(Action,aid)
        if isinstance(exc,integrations.NotConfigured): status='blocked'; detail=str(exc)
        elif isinstance(exc,integrations.DeliveryUnknown): status='unknown'; detail=str(exc)
        elif dispatched: status='unknown'; detail='Результат внешнего действия требует проверки. Автоматический повтор запрещён.'
        else: status='failed'; detail='Ошибка исполнения: '+type(exc).__name__+'. Проверьте параметры и журнал сервиса.'
        action.status=status;action.duration_ms=int((time.monotonic()-started)*1000); action.result={'error':detail}; action.updated_at=now(); audit(db,pid,action.tool,status,detail,aid); db.commit()
    return action

def drain(db,pid=None):
    query=select(Action).where(Action.status=='queued')
    if pid: query=query.where(Action.profile_id==pid)
    for _ in range(4):
        rows=db.scalars(query.limit(100)).all()
        if not rows: break
        for row in rows: execute(db,row.id)

def scan_risks(db,pid):
    current=business_now()
    date_note=f' Моделируемая дата: {current.date().isoformat()}.' if clock_state()['simulated'] else ''
    for task in db.scalars(select(Task).where(Task.profile_id==pid)):
        risk=db.scalar(select(Risk).where(Risk.task_id==task.id))
        if task.status in ('done','cancelled'):
            if risk: risk.status='resolved'
            continue
        if task.due_at and datetime.fromisoformat(task.due_at)<current:
            task.status='overdue'
            if risk and risk.status=='resolved': risk.status='open'
            if risk: risk.evidence=f'Срок {task.due_at} прошёл. Выполнение не подтверждено.'+date_note
            if not risk:
                db.add(Risk(profile_id=pid,task_id=task.id,title='Просрочено: '+task.title,evidence=f'Срок {task.due_at} прошёл. Выполнение не подтверждено. Причина неизвестна; требуется статус исполнителя.'+date_note))
                audit(db,pid,'risk_scan','detected','Просрочено поручение '+task.id)
            notify_local(db,pid,'overdue-'+task.id+'-'+task.due_at,'Просрочено: '+task.title,'Запросите статус или выберите вариант в Штурмане.','risks')
        else:
            if risk and risk.status!='resolved': risk.status='resolved'
            if task.status=='overdue': task.status='planned' if task.employee_id and task.due_at else 'clarification'
        if task.due_at and current<=datetime.fromisoformat(task.due_at)<current+timedelta(days=1):
            if task.status=='planned': task.status='at_risk'
    db.flush()

def notify_local(db,pid,key,title,body='',target='overview'):
    key=pid+':'+key
    if not db.scalar(select(Notification).where(Notification.key==key)):
        db.add(Notification(profile_id=pid,key=key,title=title,body=body,target=target))
