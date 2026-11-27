"""One process owns schedules and Telegram polling; outbox claims remain atomic."""
import threading,time,logging
from datetime import datetime,timedelta,timezone
from zoneinfo import ZoneInfo
from sqlalchemy import select
from apscheduler.schedulers.background import BackgroundScheduler
from .db import SessionLocal
from .models import *
from .services import scan_risks,drain,prepare_action,approve,audit,snapshot
from .integrations import config_for,fetch_mail
from .config import settings
from .security import digest
from .telegram_text import message_chunks
from .policies import auto_mail,authorize_notification_rule
logger=logging.getLogger('executive.worker')

def brief(db,profile,week=False):
    state=snapshot(db,profile.id);current=datetime.now(timezone.utc)
    pending=[a for a in state['actions'] if a['status']=='pending' and a['tool']!='notify']
    overdue=sum(t['status']=='overdue' for t in state['tasks'])
    local=current.astimezone(ZoneInfo(profile.timezone));start=local.replace(hour=0,minute=0,second=0,microsecond=0)
    if week: start-=timedelta(days=start.weekday())
    horizon=start+timedelta(days=7 if week else 1)
    represented={a['payload'].get('email_id') for a in pending if a['tool']=='send_email'}
    decisions=[m for m in state['emails'] if m['status']=='review' and m['category']=='decision' and m['id'] not in represented]
    events=sorted([e for e in state['events'] if e['status']!='removed' and start<=datetime.fromisoformat(e['start'])<horizon],key=lambda e:e['start'])
    lines=[f'{profile.name}, сводка Executive.',f'Режим: {settings().mode}. Часовой пояс: {profile.timezone}.',
           f'Вопросов в очереди: {len(pending)+len(decisions)}. Просроченных поручений: {overdue}.',
           'План недели:' if week else 'План дня:']
    lines.extend(e['title']+' · '+datetime.fromisoformat(e['start']).astimezone(ZoneInfo(profile.timezone)).strftime('%d.%m %H:%M') for e in events)
    if not events: lines.append('Встреч в календаре нет.')
    lines.append('Решения, которые ждут руководителя:')
    for mail in decisions:
        lines.append(f'• {mail["subject"]}\n{mail["summary"] or mail["explanation"]}\nПроверить: /email {mail["id"]}')
    for action in pending:
        title=action['payload'].get('title') or action['payload'].get('subject') or action['tool']
        lines.append(f'• {title}\n{action["reason"]}\nПроверить: /review {action["id"]}')
    if not pending and not decisions: lines.append('Нет ожидающих решений.')
    return '\n\n'.join(lines)

def tick():
    with SessionLocal() as db:
        for a in db.scalars(select(Action).where(Action.status=='running')):
            if datetime.fromisoformat(a.updated_at)<datetime.now(timezone.utc)-timedelta(minutes=5):
                a.status='unknown';a.result={'error':'Исполнитель был прерван. Проверьте внешний сервис перед повтором.'}
        for p in db.scalars(select(Profile)):
            scan_risks(db,p.id)
            from .protocol_delivery import queue_protocol_reviews
            queue_protocol_reviews(db,p)
            for t in db.scalars(select(Task).where(Task.profile_id==p.id,Task.status.in_(['at_risk','overdue']))):
                employee=db.get(Employee,t.employee_id) if t.employee_id else None
                if employee:
                    a=prepare_action(db,p.id,'notify',{'employee_id':employee.id,'chat_id':employee.telegram_id,'text':f'Напоминание: {t.title}. Срок: {t.due_at}. Сообщите статус.\nID: {t.id}'},'Плановое напоминание','reminder-'+t.id+'-'+datetime.now(timezone.utc).date().isoformat())
                    authorize_notification_rule(db,p,a,'auto_reminders')
            local=datetime.now(ZoneInfo(p.timezone));hour=int(p.preferences.get('brief_hour',9))
            if p.preferences.get('risk_notifications'):
                integration=db.scalar(select(Integration).where(Integration.profile_id==p.id,Integration.kind=='telegram'))
                if integration:
                    for risk in db.scalars(select(Risk).where(Risk.profile_id==p.id,Risk.status=='open')):
                        a=prepare_action(db,p.id,'notify',{'chat_id':str(integration.config.get('manager_id','')),'text':risk.title+'\n'+risk.evidence+'\n/risks — варианты решения'},'Уведомление руководителю о риске','risk-alert-'+risk.id+'-'+local.date().isoformat())
                        authorize_notification_rule(db,p,a,'risk_notifications')
            if p.preferences.get('morning_brief') and (local.weekday()<5 or p.preferences.get('brief_weekends',False)) and local.hour==hour and local.minute>=int(p.preferences.get('brief_minute',0)):
                integration=db.scalar(select(Integration).where(Integration.profile_id==p.id,Integration.kind=='telegram'))
                if integration:
                    a=prepare_action(db,p.id,'notify',{'chat_id':str(integration.config.get('manager_id','')),'text':brief(db,p,local.weekday()==0)},'Сводка по включённому расписанию','brief-'+p.id+'-'+local.date().isoformat())
                    authorize_notification_rule(db,p,a,'morning_brief')
        db.commit();drain(db)

def sync_inboxes():
    from .agent import analyze_mail
    with SessionLocal() as db:
        profiles=db.scalars(select(Profile)).all()
        for profile in profiles:
            if not profile.preferences.get('mail_sync'): continue
            try:
                messages=fetch_mail(config_for(db,profile.id,'email'));count=0
                for message in messages:
                    if db.scalar(select(Email).where(Email.profile_id==profile.id,Email.message_id==message['message_id'])): continue
                    mail=Email(profile_id=profile.id,**message);db.add(mail);analyze_mail(db,profile.id,mail);auto_mail(db,profile.id,mail);count+=1
                audit(db,profile.id,'mail_sync','completed',f'Получено новых писем: {count}');db.commit()
            except Exception as exc:
                db.rollback();audit(db,profile.id,'mail_sync','failed',type(exc).__name__);db.commit()

def sync_meetings():
    from .meetings_live import refresh_session
    with SessionLocal() as db:
        sessions=db.scalars(select(MeetingSession).where(MeetingSession.bot_id.is_not(None),MeetingSession.meeting_id.is_(None))).all()
        for session in sessions:
            try: refresh_session(db,session.profile_id,session);db.commit()
            except Exception as exc:
                db.rollback();audit(db,session.profile_id,'meeting_sync','failed',type(exc).__name__);db.commit()

def build_telegram_bot(pid):
    import telebot
    with SessionLocal() as db: cfg=config_for(db,pid,'telegram')
    bot=telebot.TeleBot(cfg['token'],threaded=False)
    def identity(db,telegram_id):
        current=config_for(db,pid,'telegram')
        if str(telegram_id)==str(current.get('manager_id')): return 'manager',None
        e=db.scalar(select(Employee).where(Employee.profile_id==pid,Employee.telegram_id==str(telegram_id)))
        return ('employee',e) if e else ('unknown',None)
    def send(chat_id,text,markup=None):
        if not settings().external_actions_enabled: return
        if settings().mode=='DEMO' and str(chat_id) not in {x.strip() for x in settings().allowed_recipients.split(',')}: return
        try:
            chunks=message_chunks(text)
            for index,chunk in enumerate(chunks):
                bot.send_message(chat_id,chunk+'\n\n🤖 ИИ-помощник Executive',reply_markup=markup if index==len(chunks)-1 else None)
        except Exception as exc:
            logger.error('Telegram response failed: %s',type(exc).__name__)
            return
    def buttons(items):
        markup=telebot.types.InlineKeyboardMarkup()
        for title,callback in items: markup.add(telebot.types.InlineKeyboardButton(title,callback_data=callback))
        return markup
    def task_list(db,chat_id,employee=None,page=0):
        query=select(Task).where(Task.profile_id==pid)
        if employee: query=query.where(Task.employee_id==employee.id)
        tasks=db.scalars(query.order_by(Task.created_at).offset(page*8).limit(9)).all()
        if not tasks: send(chat_id,'Поручений нет.');return
        for task in tasks[:8]:
            send(chat_id,f'{task.title}\n{task.status} · {task.due_at or "уточнить срок"}\nID: {task.id}',buttons([('Принял','ta:'+task.id),('Выполнено','td:'+task.id),('Сообщить проблему','tp:'+task.id),('Запросить перенос','tl:'+task.id)]))
        if len(tasks)>8: send(chat_id,'Продолжение списка',buttons([('Следующие поручения','page:'+str(page+1))]))
    def show_action(db,chat_id,a):
        from .services import scoped
        p=a.payload;lines=[a.reason]
        if p.get('calendar_delivery')=='local': lines.append('Календарь: встроенный календарь Executive, без внешней синхронизации.')
        if p.get('mail_delivery')=='outlook_stub' or p.get('distribution',{}).get('mail_delivery')=='outlook_stub':
            lines.append('ЗАГЛУШКА OUTLOOK: тестовое письмо останется в Executive. Реальной отправки не будет.')
        for key,label in [('to','Получатель'),('subject','Тема'),('body','Текст'),('title','Название'),('text','Сообщение'),('due_at','Срок'),('start','Начало'),('end','Окончание')]:
            if p.get(key): lines.append(label+': '+str(p[key]))
        if p.get('distribution'):
            lines.append('Рассылка утверждённого протокола: '+', '.join(p['distribution']['recipients']))
            lines.append('Тема письма: '+p['distribution']['subject'])
            lines.append('Полный текст рассылки:\n'+p['distribution']['body'])
        if p.get('attendees'): lines.append('Приглашения по почте: '+', '.join(p['attendees']))
        if p.get('cancelled_attendees'): lines.append('Отмена приглашений по почте: '+', '.join(p['cancelled_attendees']))
        if p.get('duplicate_of'): lines.append('Связать источник с существующим поручением; его срок и статус сохраняются.')
        if p.get('protocol'):
            protocol=p['protocol']
            if protocol.get('timing_note'): lines.append('Таймкоды: '+protocol['timing_note'])
            for field,label in [('title','Встреча'),('date','Дата'),('participants','Участники'),('topics','Темы'),('decisions','Решения'),('agreements','Договорённости'),('risks','Риски'),('open_questions','Вопросы')]:
                value=protocol.get(field)
                if value: lines.append(label+': '+('; '.join(value) if isinstance(value,list) else str(value)))
            for t in p['protocol'].get('tasks',[]):
                linked=scoped(db,Task,pid,t['duplicate_of']) if t.get('duplicate_of') else None
                owner=linked.employee_id if linked else t.get('employee_id')
                due=linked.due_at if linked else t.get('due_at')
                e=db.get(Employee,owner) if owner else None
                lines.append(f'{t["title"]} — {e.name if e else "Уточнить исполнителя"} — {due or "Уточнить срок"}\nОписание: {t.get("description", "")}\nПриоритет: {t.get("priority", "normal")}\nИсточник {t.get("timestamp") or ""}: {t["evidence"]}')
                if linked: lines.append('Добавить источник к существующему поручению; его исполнитель, срок и статус сохраняются.')
                elif t.get('create_separate'): lines.append('Создать отдельное поручение по явному решению руководителя.')
        preview='\n\n'.join(lines)
        if len(preview)>20000: send(chat_id,'Объёмное действие: просмотрите полный текст и утвердите его в веб-интерфейсе.')
        else: send(chat_id,preview+'\n\nРежим: '+settings().mode+'\nПодтверждение относится только к этому тексту и действует 30 минут после утверждения.\nКоманда подтверждения: /approve '+a.id+' '+a.content_hash[:12],buttons([('Утвердить','ok:'+a.id+':'+a.content_hash[:12]),('Отклонить','no:'+a.id)]))
    @bot.message_handler(func=lambda m:True)
    def message(m):
        if m.chat.type!='private': return
        with SessionLocal() as db:
            role,employee=identity(db,m.from_user.id);txt=m.text or ''
            if txt.startswith('/start '):
                e=db.scalar(select(Employee).where(Employee.profile_id==pid,Employee.invite_hash==digest(txt.split(' ',1)[1])))
                if e and e.invite_expires and datetime.fromisoformat(e.invite_expires)>datetime.now(timezone.utc) and role=='unknown':
                    e.telegram_id=str(m.from_user.id);e.invite_hash=None;e.invite_expires=None;db.commit();send(m.chat.id,'Профиль привязан. /tasks — ваши поручения. /accept ID, /done ID, /problem ID текст, /deadline ID новый срок.');return
            if role=='unknown': return
            audit(db,pid,'telegram_in','received','Входящее сообщение; содержимое не журналируется',actor=role);db.commit()
            if txt.split(' ',1)[0] in ('/protocol','/review','/approve'):
                if role!='manager': send(m.chat.id,'Недостаточно прав: требуется руководитель.');return
                from .services import scoped,prepare_protocol
                parts=txt.split()
                try:
                    if len(parts)<2: raise ValueError('Missing ID')
                    if parts[0]=='/protocol':
                        meeting=scoped(db,Meeting,pid,parts[1])
                        if meeting.status=='approved': raise ValueError('Already approved')
                        a=prepare_protocol(db,pid,meeting);db.commit();show_action(db,m.chat.id,a)
                    elif parts[0]=='/review':
                        show_action(db,m.chat.id,scoped(db,Action,pid,parts[1]))
                    else:
                        a=scoped(db,Action,pid,parts[1])
                        if len(parts)!=3 or parts[2]!=a.content_hash[:12]: raise ValueError('Content changed')
                        a=approve(db,pid,a.id,a.content_hash,'telegram_manager');drain(db,pid)
                        send(m.chat.id,'Статус: '+a.status)
                except Exception:
                    db.rollback();send(m.chat.id,'Действие не принято. Проверьте ID, код содержимого, срок и актуальный статус в веб-интерфейсе.')
                return
            if txt.startswith(('/done ','/accept ','/problem ','/deadline ')):
                parts=txt.split(' ',2);t=db.scalar(select(Task).where(Task.profile_id==pid,Task.id==parts[1]))
                if not t or (role!='manager' and t.employee_id!=employee.id): send(m.chat.id,'Поручение недоступно.');return
                if txt.startswith('/deadline '):
                    if len(parts)<3: send(m.chat.id,'Укажите ISO-дату: /deadline ID 2026-12-01 или дату/время с часовым поясом.');return
                    try:
                        value=datetime.fromisoformat(parts[2].strip())
                        if value.tzinfo is None:
                            value=value.replace(tzinfo=ZoneInfo(db.get(Profile,pid).timezone))
                            if len(parts[2].strip())==10: value=value.replace(hour=18)
                        if value<=datetime.now(timezone.utc): raise ValueError('past')
                        a=prepare_action(db,pid,'change_deadline',{'task_id':t.id,'title':t.title,'due_at':value.isoformat()},'Исполнитель запросил перенос срока; требуется решение руководителя')
                        from .services import notify_local
                        notify_local(db,pid,'deadline-'+a.id,'Запрошен перенос: '+t.title,value.isoformat(),'audit')
                        db.add(TaskUpdate(profile_id=pid,task_id=t.id,text='Запрошен срок '+value.isoformat(),actor=employee.name if employee else 'Руководитель'));db.commit()
                        send(m.chat.id,'Запрос передан руководителю. До утверждения срок не изменён.')
                    except ValueError: send(m.chat.id,'Проверьте дату: требуется будущий срок в ISO-формате.')
                    return
                if txt.startswith('/done '): t.status='done'
                elif txt.startswith('/accept '): t.status='in_progress'
                elif txt.startswith('/problem '): t.status='at_risk'
                comment=parts[0]+': '+(parts[2] if len(parts)>2 else '')
                db.add(TaskUpdate(profile_id=pid,task_id=t.id,text=comment,actor=employee.name if employee else 'Руководитель'));scan_risks(db,pid);db.commit();send(m.chat.id,'Обновление записано. Запрос переноса срока должен утвердить руководитель.');return
            if txt=='/tasks' or role=='employee':
                task_list(db,m.chat.id,employee);return
            if txt.startswith('/reply '):
                parts=txt.split(' ',2)
                if len(parts)<3: send(m.chat.id,'Формат: /reply ID_письма текст ответа');return
                from .main import reply_email
                from .schemas import Reply
                profile=db.get(Profile,pid)
                try: a=reply_email(parts[1],Reply(draft=parts[2]),profile,db);send(m.chat.id,'Черновик подготовлен.',buttons([('Проверить ответ','view:'+a['id'])]))
                except Exception: send(m.chat.id,'Не удалось подготовить ответ. Проверьте письмо в веб-интерфейсе.')
                return
            if txt.startswith('/email '):
                from .services import scoped
                try:
                    mail=scoped(db,Email,pid,txt.split(' ',1)[1].strip())
                    send(m.chat.id,f'{mail.subject}\nОт: {mail.sender}\n{mail.summary}\n{mail.explanation}\n\nЧерновик: {mail.draft}\n\nИзменить: /reply {mail.id} текст',buttons([('Подготовить отправку','mail:'+mail.id)]))
                except Exception: send(m.chat.id,'Письмо недоступно.')
                return
            if txt=='/mail':
                mails=db.scalars(select(Email).where(Email.profile_id==pid,Email.status=='review').limit(4)).all()
                for mail in mails:
                    send(m.chat.id,f'{mail.subject}\nОт: {mail.sender}\n{mail.summary}\n\nЧерновик: {mail.draft}\n\nИзменить: /reply {mail.id} текст',buttons([('Подготовить отправку','mail:'+mail.id)]))
                return
            if txt=='/meetings':
                meetings=db.scalars(select(Meeting).where(Meeting.profile_id==pid,Meeting.status=='draft').limit(5)).all()
                for meeting in meetings: send(m.chat.id,meeting.title+'\nПоручений: '+str(len(meeting.protocol.get('tasks',[])))+'\nПросмотр: /protocol '+meeting.id,buttons([('Подготовить утверждение','protocol:'+meeting.id)]))
                return
            if txt=='/risks':
                for risk in db.scalars(select(Risk).where(Risk.profile_id==pid,Risk.status!='resolved').limit(4)):
                    send(m.chat.id,risk.title+'\n'+risk.evidence,buttons([('Встреча · 15 минут','rm:'+risk.id),('Письменный статус','rs:'+risk.id),('Наблюдать','ro:'+risk.id)]))
                return
            if txt in ('/start','/brief','/day','/week'):
                profile=db.get(Profile,pid);pending=db.scalars(select(Action).where(Action.profile_id==pid,Action.status=='pending').limit(5)).all()
                send(m.chat.id,brief(db,profile,txt=='/week')+'\n\nКоманды: /mail /meetings /tasks /risks /day /week',buttons([('Рассмотреть действие','view:'+a.id) for a in pending]));return
            from .agent import chat
            try: result=chat(db,pid,txt);db.commit();send(m.chat.id,result['answer'])
            except Exception: db.rollback();send(m.chat.id,'Не удалось обработать запрос. Проверьте модель в веб-интерфейсе.')
    @bot.callback_query_handler(func=lambda c:True)
    def callback(c):
        with SessionLocal() as db:
            role,employee=identity(db,c.from_user.id)
            if role=='unknown' or not c.message or c.message.chat.type!='private': bot.answer_callback_query(c.id,'Недостаточно прав');return
            parts=(c.data or '').split(':');command=parts[0];id=parts[1] if len(parts)>1 else ''
            if command=='page':
                try: page=max(0,min(int(id),1000))
                except ValueError: page=0
                task_list(db,c.message.chat.id,employee,page);bot.answer_callback_query(c.id);return
            if command in ('ta','td','tp','tl'):
                task=db.scalar(select(Task).where(Task.profile_id==pid,Task.id==id))
                if not task or (employee and task.employee_id!=employee.id): bot.answer_callback_query(c.id,'Недостаточно прав');return
                if command in ('tp','tl'):
                    send(c.message.chat.id,('/problem '+id+' описание препятствия') if command=='tp' else ('/deadline '+id+' YYYY-MM-DD'));bot.answer_callback_query(c.id);return
                if task.status in ('done','cancelled'): bot.answer_callback_query(c.id,'Поручение уже закрыто');return
                task.status='in_progress' if command=='ta' else 'done'
                db.add(TaskUpdate(profile_id=pid,task_id=id,text='Принято исполнителем' if command=='ta' else 'Исполнитель сообщил о выполнении',actor=employee.name if employee else 'Руководитель'))
                audit(db,pid,'telegram_task','completed',id,actor=role);scan_risks(db,pid);db.commit();send(c.message.chat.id,'Статус обновлён.');bot.answer_callback_query(c.id);return
            if role!='manager': bot.answer_callback_query(c.id,'Недостаточно прав');return
            audit(db,pid,'telegram_callback' ,'received','Команда: '+command,actor='manager');db.commit()
            try:
                from .services import scoped,prepare_protocol,prepare_risk
                if command=='mail':
                    from .main import reply_email
                    from .schemas import Reply
                    mail=scoped(db,Email,pid,id);data=reply_email(id,Reply(draft=mail.draft),db.get(Profile,pid),db);a=db.get(Action,data['id'])
                elif command=='protocol': a=prepare_protocol(db,pid,scoped(db,Meeting,pid,id));db.commit()
                elif command in ('rm','rs','ro'): a=prepare_risk(db,pid,scoped(db,Risk,pid,id),{'rm':'meeting','rs':'status','ro':'observe'}[command]);db.commit()
                else: a=scoped(db,Action,pid,id)
                if command=='ok':
                    if len(parts)!=3 or a.content_hash[:12]!=parts[2]: raise ValueError('Содержимое изменено')
                    a=approve(db,pid,a.id,a.content_hash,'telegram_manager');drain(db,pid);send(c.message.chat.id,'Статус: '+a.status)
                elif command=='no':
                    if a.status in ('pending','queued','blocked','failed','expired'): a.status='rejected';db.commit();send(c.message.chat.id,'Действие отклонено.')
                else:
                    show_action(db,c.message.chat.id,a)
            except Exception: db.rollback();send(c.message.chat.id,'Действие не принято. Проверьте актуальный статус в веб-интерфейсе.')
            bot.answer_callback_query(c.id)
    return bot

def telegram_worker(pid):
    bot=build_telegram_bot(pid)
    bot.infinity_polling(timeout=20,long_polling_timeout=20,skip_pending=False,logger_level=logging.CRITICAL)

def main():
    logging.basicConfig(level=logging.INFO)
    scheduler=BackgroundScheduler();scheduler.add_job(tick,'interval',seconds=60,max_instances=1);scheduler.add_job(sync_inboxes,'interval',minutes=5,max_instances=1);scheduler.add_job(sync_meetings,'interval',minutes=2,max_instances=1);scheduler.start();tick()
    started={}
    while True:
        if settings().external_actions_enabled:
            with SessionLocal() as db:
                for row in db.scalars(select(Integration).where(Integration.kind=='telegram')):
                    fingerprint=digest(row.encrypted_secrets+str(row.config))
                    current=started.get(row.profile_id)
                    if current and current[0]!=fingerprint:
                        current[1].stop_polling();current[2].join(timeout=2)
                        if current[2].is_alive(): continue
                        started.pop(row.profile_id,None);current=None
                    if not current or not current[2].is_alive():
                        try: bot=build_telegram_bot(row.profile_id)
                        except Exception as exc:
                            logger.error('Telegram configuration invalid: %s',type(exc).__name__);continue
                        thread=threading.Thread(target=bot.infinity_polling,kwargs={'timeout':20,'long_polling_timeout':20,'skip_pending':False,'logger_level':logging.CRITICAL},daemon=True)
                        thread.start();started[row.profile_id]=(fingerprint,bot,thread)
        time.sleep(10)
if __name__=='__main__':
    try: main()
    except KeyboardInterrupt: pass
