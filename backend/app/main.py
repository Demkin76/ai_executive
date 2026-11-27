import json,secrets,time,httpx,re
from collections import defaultdict
from contextlib import asynccontextmanager
from datetime import datetime,timedelta,timezone
from typing import Annotated
from fastapi import FastAPI,Depends,HTTPException,Request,Response,UploadFile,File
from fastapi.responses import JSONResponse
from sqlalchemy import select,delete,text
from sqlalchemy.orm import Session as DBSession
from .db import get_db,SessionLocal
from .models import *
from .schemas import *
from .security import verify_password,digest,encrypt,decrypt
from .config import settings
from .services import *
from . import agent,integrations
from .meetings_live import provider_for
from .seed import seed
from .documents import extract,MAX_BYTES

@asynccontextmanager
async def lifespan(app):
    with SessionLocal() as db:
        seed(db)
        from .bootstrap import bootstrap
        bootstrap(db)
    yield
app=FastAPI(title='Executive',version='0.1.0',lifespan=lifespan)
DB=Annotated[DBSession,Depends(get_db)]
login_attempts=defaultdict(list)

@app.middleware('http')
async def headers(request,call_next):
    if request.method not in ('GET','HEAD','OPTIONS') and request.url.path.startswith('/api') and request.headers.get('X-Executive-Request')!='1':
        return JSONResponse({'detail':'Отсутствует защита запроса'},403)
    if settings().public_demo and request.method not in ('GET','HEAD','OPTIONS'):
        # Allow only local business demonstrations; no service configuration,
        # uploads, provider calls, account creation or employee invitations.
        safe = request.url.path in ('/api/login','/api/logout') or re.fullmatch(
            r'/api/p/[^/]+/(scan|tasks(?:/[^/]+)?|actions/[^/]+/(?:approve|reject)|'
            r'emails/[^/]+/(?:reply|reject|priority)|meetings/[^/]+/(?:protocol|prepare)|'
            r'risks/[^/]+/choose|calendar/(?:prepare|[^/]+/prepare-edit)|notifications/[^/]+/read)',
            request.url.path)
        if not safe:
            return JSONResponse({'detail':'Демонстрационный стенд: изменение подключений, загрузка данных и новые вызовы сервисов отключены. Доступны подготовленные материалы и тестовое исполнение решений.'},403)
    response=await call_next(request)
    response.headers['X-Content-Type-Options']='nosniff'
    response.headers['X-Frame-Options']='DENY'
    response.headers['Cache-Control']='no-store'
    response.headers['Referrer-Policy']='same-origin'
    return response

@app.exception_handler(ValueError)
async def bad_value(request,exc): return JSONResponse({'detail':str(exc)[:500]},422)
@app.exception_handler(integrations.NotConfigured)
async def not_configured(request,exc): return JSONResponse({'detail':str(exc)},503)
@app.exception_handler(httpx.HTTPError)
async def upstream_error(request,exc):
    detail='Сервис модели или интеграции не ответил вовремя. Проверьте его доступность и повторите запрос.' if isinstance(exc,httpx.TimeoutException) else 'Ошибка подключения к внешнему сервису. Проверьте настройки интеграции.'
    return JSONResponse({'detail':detail},503)

def current_user(request:Request,db:DB):
    token=request.cookies.get('executive_session','')
    s=db.scalar(select(Session).where(Session.token_hash==digest(token)))
    if not s or datetime.fromisoformat(s.expires_at)<datetime.now(timezone.utc): raise HTTPException(401,'Войдите в Executive')
    user=db.get(User,s.user_id)
    if not user: raise HTTPException(401,'Пользователь не найден')
    return user
USER=Annotated[User,Depends(current_user)]
def profile_access(pid:str,db:DB,user:USER):
    profile=db.scalar(select(Profile).where(Profile.id==pid,Profile.owner_id==user.id))
    if not profile: raise HTTPException(404,'Профиль не найден')
    return profile
PROFILE=Annotated[Profile,Depends(profile_access)]

@app.get('/api/health')
def health(db:DB):
    db.execute(text('SELECT 1')); return {'status':'ok','mode':settings().mode}
@app.post('/api/login')
def login(data:Login,request:Request,response:Response,db:DB):
    ip=request.client.host if request.client else 'local'; current=time.monotonic()
    login_attempts[ip]=[t for t in login_attempts[ip] if current-t<300]
    if len(login_attempts[ip])>=8: raise HTTPException(429,'Слишком много попыток. Подождите 5 минут.')
    login_attempts[ip].append(current)
    user=db.scalar(select(User).where(User.username==data.username))
    if not user or not verify_password(data.password,user.password_hash): raise HTTPException(401,'Неверный логин или пароль')
    login_attempts.pop(ip,None); token=secrets.token_urlsafe(32)
    db.add(Session(token_hash=digest(token),user_id=user.id,expires_at=(datetime.now(timezone.utc)+timedelta(hours=settings().session_hours)).isoformat()));db.commit()
    response.set_cookie('executive_session',token,httponly=True,secure=settings().secure_cookies,samesite='strict',max_age=settings().session_hours*3600,path='/')
    return {'username':user.username}
@app.post('/api/logout')
def logout(request:Request,response:Response,db:DB):
    db.execute(delete(Session).where(Session.token_hash==digest(request.cookies.get('executive_session',''))));db.commit()
    response.delete_cookie('executive_session');return {'ok':True}
@app.get('/api/me')
def me(user:USER): return {'username':user.username}
@app.get('/api/profiles')
def profiles(db:DB,user:USER): return [serialize(p) for p in db.scalars(select(Profile).where(Profile.owner_id==user.id))]
@app.post('/api/profiles')
def new_profile(data:ProfileInput,db:DB,user:USER):
    p=Profile(owner_id=user.id,**data.model_dump());db.add(p);db.commit();return serialize(p)
@app.patch('/api/p/{pid}/profile')
def edit_profile(data:ProfileInput,p:PROFILE,db:DB):
    for key,value in data.model_dump().items():
        setattr(p,key,{**p.preferences,**value} if key=='preferences' else value)
    db.commit();return serialize(p)
@app.get('/api/p/{pid}/state')
def state(p:PROFILE,db:DB): return snapshot(db,p.id)
@app.post('/api/p/{pid}/scan')
def scan(p:PROFILE,db:DB):
    scan_risks(db,p.id);db.commit();return {'ok':True}
@app.post('/api/p/{pid}/actions/{aid}/approve')
def approve_action(aid:str,data:Decision,p:PROFILE,db:DB,user:USER):
    action=approve(db,p.id,aid,data.content_hash,user.username);drain(db,p.id);return serialize(action)
@app.post('/api/p/{pid}/actions/{aid}/reject')
def reject_action(aid:str,p:PROFILE,db:DB,user:USER):
    action=scoped(db,Action,p.id,aid)
    if action.status not in ('pending','queued','blocked','failed','expired'): raise HTTPException(409,'Действие уже исполняется или завершено')
    changed=db.execute(update(Action).where(Action.id==aid,Action.status.in_(['pending','queued','blocked','failed','expired'])).values(status='rejected'))
    if changed.rowcount!=1: raise HTTPException(409,'Действие уже исполняется')
    audit(db,p.id,action.tool,'rejected','Отклонено руководителем',aid,user.username);db.commit();return serialize(action)
@app.post('/api/p/{pid}/tasks')
def new_task(data:TaskInput,p:PROFILE,db:DB):
    a=prepare_action(db,p.id,'create_task',data.model_dump(),'Создать поручение, уведомить исполнителя и добавить срок в календарь');db.commit();return serialize(a)
@app.patch('/api/p/{pid}/tasks/{tid}')
def change_task(tid:str,data:TaskPatch,p:PROFILE,db:DB,user:USER):
    task=scoped(db,Task,p.id,tid); changes=data.model_dump(exclude_unset=True)
    validate_employee(db,p.id,changes.get('employee_id'))
    comment=changes.pop('comment','')
    for k,v in changes.items():
        if k in ('title','description','status','priority') and v is None: raise HTTPException(422,'Поле '+k+' не может быть пустым')
        setattr(task,k,v)
    db.add(TaskUpdate(profile_id=p.id,task_id=tid,text=comment or json.dumps(changes,ensure_ascii=False),actor=user.username))
    task.dedupe_key=digest({'title':' '.join(task.title.casefold().split()),'owner':task.employee_id,'id':task.id})
    if any(k in changes for k in ('due_at','title')) and task.due_at:
        for event in db.scalars(select(CalendarEvent).where(CalendarEvent.profile_id==p.id,CalendarEvent.task_id==tid)):
            start=datetime.fromisoformat(task.due_at)
            prepare_calendar_change(db,p.id,event,{'title':task.title,'start':start.isoformat(),'end':(start+timedelta(minutes=15)).isoformat(),'event_id':event.id,'uid':event.uid,'attendees':event.attendees},'Поручение изменено. Подтвердите обновление связанного календаря.')
    audit(db,p.id,'update_task','completed',tid);scan_risks(db,p.id);db.commit();return serialize(task)
@app.get('/api/p/{pid}/tasks/{tid}/history')
def task_history(tid:str,p:PROFILE,db:DB):
    scoped(db,Task,p.id,tid);return [serialize(r) for r in db.scalars(select(TaskUpdate).where(TaskUpdate.profile_id==p.id,TaskUpdate.task_id==tid).order_by(TaskUpdate.created_at))]
@app.post('/api/p/{pid}/employees')
def new_employee(data:EmployeeInput,p:PROFILE,db:DB):
    e=Employee(profile_id=p.id,**data.model_dump());db.add(e);db.commit();return serialize(e)
@app.post('/api/p/{pid}/employees/{eid}/invite')
def employee_invite(eid:str,p:PROFILE,db:DB):
    e=scoped(db,Employee,p.id,eid);token=secrets.token_urlsafe(24);e.invite_hash=digest(token);e.invite_expires=(datetime.now(timezone.utc)+timedelta(hours=24)).isoformat();db.commit()
    return {'command':'/start '+token,'expires_at':e.invite_expires}
@app.post('/api/p/{pid}/emails/import')
def import_emails(data:list[MailInput],p:PROFILE,db:DB):
    if len(data)>200: raise HTTPException(413,'Не более 200 писем за импорт')
    count=0
    for item in data:
        if db.scalar(select(Email).where(Email.profile_id==p.id,Email.message_id==item.message_id)): continue
        mail=Email(profile_id=p.id,**item.model_dump(exclude_none=True));db.add(mail);agent.analyze_mail(db,p.id,mail)
        from .policies import auto_mail
        auto_mail(db,p.id,mail);count+=1
    audit(db,p.id,'import_emails','completed',f'Импортировано {count}');db.commit();return {'imported':count}
@app.post('/api/p/{pid}/emails/upload')
async def upload_emails(p:PROFILE,db:DB,file:UploadFile=File(...)):
    raw=await file.read(MAX_BYTES+1)
    if len(raw)>MAX_BYTES: raise HTTPException(413,'Файл больше 12 МБ')
    data=[integrations.parse_message(raw)] if (file.filename or '').endswith('.eml') else json.loads(raw)
    return import_emails([MailInput.model_validate(x) for x in data],p,db)
@app.post('/api/p/{pid}/emails/sync')
def sync_mail(p:PROFILE,db:DB):
    try: raw=integrations.fetch_mail(integrations.config_for(db,p.id,'email'))
    except integrations.NotConfigured: raise
    except Exception as exc: raise HTTPException(502,'Ошибка IMAP: '+type(exc).__name__)
    return import_emails([MailInput.model_validate(x) for x in raw],p,db)
@app.post('/api/p/{pid}/emails/{eid}/analyze')
def analyze_email(eid:str,p:PROFILE,db:DB):
    mail=scoped(db,Email,p.id,eid)
    if mail.status in ('sent','simulated'): return serialize(mail)
    agent.analyze_mail(db,p.id,mail)
    from .policies import auto_mail
    auto_mail(db,p.id,mail);db.commit();drain(db,p.id);return serialize(mail)
@app.post('/api/p/{pid}/emails/{eid}/reply')
def reply_email(eid:str,data:Reply,p:PROFILE,db:DB):
    mail=scoped(db,Email,p.id,eid)
    if mail.status in ('sent','simulated'): raise HTTPException(409,'Ответ уже обработан')
    from .learning import correction_example
    correction=correction_example('email',mail.draft,data.draft)
    mail.draft=data.draft
    # Supersede pending proposals so obsolete drafts cannot be approved from another tab.
    for previous in db.scalars(select(Action).where(Action.profile_id==p.id,Action.tool=='send_email',Action.status.in_(['pending','queued','blocked','failed','expired']))):
        if previous.payload.get('email_id')==eid: previous.status='rejected'
    action=prepare_action(db,p.id,'send_email',{'email_id':eid,'to':mail.sender,'subject':'Re: '+mail.subject,'body':data.draft,'manager_correction':correction,'in_reply_to':mail.message_id,'references':mail.thread_id or mail.message_id},'Отправить ответ. Финансовые и кадровые темы всегда требуют подтверждения.',key='reply-'+eid+'-'+secrets.token_hex(6));db.commit();return serialize(action)
@app.post('/api/p/{pid}/emails/{eid}/reject')
def reject_email(eid:str,p:PROFILE,db:DB):
    mail=scoped(db,Email,p.id,eid);mail.status='rejected'
    for a in db.scalars(select(Action).where(Action.profile_id==p.id,Action.tool=='send_email',Action.status.in_(['pending','queued','blocked']))):
        if a.payload.get('email_id')==eid: a.status='rejected'
    db.commit();return serialize(mail)
@app.post('/api/p/{pid}/meetings')
def new_meeting(data:MeetingInput,p:PROFILE,db:DB):
    started=time.monotonic()
    meeting=Meeting(profile_id=p.id,title=data.title,transcript=data.transcript,protocol=agent.protocol(db,p.id,data.title,data.transcript));db.add(meeting);db.flush()
    db.add(Usage(profile_id=p.id,model='protocol_pipeline',purpose='protocol_pipeline',duration_ms=int((time.monotonic()-started)*1000),cost=0))
    notify_local(db,p.id,'protocol-'+meeting.id,'Протокол готов: '+meeting.title,'Проверьте и утвердите поручения.','meetings')
    audit(db,p.id,'protocol','completed','Сформирован протокол '+meeting.id);db.commit();return serialize(meeting)
@app.post('/api/p/{pid}/meetings/upload')
async def upload_meetings(p:PROFILE,db:DB,file:UploadFile=File(...)):
    content=await file.read(MAX_BYTES+1)
    documents=extract(file.filename or 'transcript.txt',content)
    result=[]
    for name,text in documents:
        if not text.strip(): raise HTTPException(422,'Документ не содержит текста; OCR не подключён')
        result.append(new_meeting(MeetingInput(title=name,transcript=text),p,db))
    return result
@app.post('/api/p/{pid}/meetings/audio')
async def upload_audio(p:PROFILE,db:DB,file:UploadFile=File(...)):
    from .speech import transcribe
    from starlette.concurrency import run_in_threadpool
    content=await file.read(30*1024*1024+1)
    if len(content)>30*1024*1024: raise HTTPException(413,'Аудио больше 30 МБ')
    def process():
        transcript=transcribe(db,p.id,file.filename or 'audio.wav',content)
        return new_meeting(MeetingInput(title=file.filename or 'Аудиовстреча',transcript=transcript),p,db)
    return await run_in_threadpool(process)
@app.put('/api/p/{pid}/meetings/{mid}/protocol')
def edit_protocol(mid:str,data:agent.Protocol,p:PROFILE,db:DB):
    meeting=scoped(db,Meeting,p.id,mid)
    if meeting.status=='approved': raise HTTPException(409,'Протокол уже утверждён')
    for task in data.tasks:
        validate_employee(db,p.id,task.employee_id)
        if not task.evidence.strip() or task.evidence not in meeting.transcript: raise HTTPException(422,'У каждого поручения должна быть точная цитата из транскрипции')
        task.timestamp=agent.evidence_timestamp(meeting.transcript,task.evidence)
    data.open_questions=[q for q in data.open_questions if not q.startswith('Уточнить исполнителя или срок: ')]
    data.open_questions.extend('Уточнить исполнителя или срок: '+task.title for task in data.tasks if not task.employee_id or not task.due_at)
    from .review import review_duplicates
    from .learning import stage_protocol_correction
    stage_protocol_correction(db,p.id,meeting,meeting.protocol)
    timing_note=meeting.protocol.get('timing_note')
    updated=review_duplicates(db,p.id,data.model_dump())
    if timing_note: updated['timing_note']=timing_note
    meeting.protocol=updated
    meeting.title=data.title
    for a in db.scalars(select(Action).where(Action.profile_id==p.id,Action.tool=='approve_protocol',Action.status.in_(['pending','queued','blocked','failed']))):
        if a.payload.get('meeting_id')==mid: a.status='rejected'
    audit(db,p.id,'edit_protocol','completed','Руководитель отредактировал протокол '+mid);db.commit();return serialize(meeting)
@app.post('/api/p/{pid}/meetings/{mid}/prepare')
def prepare_meeting(mid:str,p:PROFILE,db:DB):
    meeting=scoped(db,Meeting,p.id,mid)
    if meeting.status=='approved': raise HTTPException(409,'Протокол уже утверждён')
    a=prepare_protocol(db,p.id,meeting);db.commit();return serialize(a)
@app.get('/api/p/{pid}/meetings/{mid}/brief')
def meeting_brief(mid:str,p:PROFILE,db:DB):
    meeting=scoped(db,Meeting,p.id,mid)
    return meeting_preparation(db,p.id,meeting.title,mid)
@app.post('/api/p/{pid}/risks/{rid}/choose')
def choose_risk(rid:str,data:RiskChoice,p:PROFILE,db:DB):
    risk=scoped(db,Risk,p.id,rid);a=prepare_risk(db,p.id,risk,data.choice);db.commit();return serialize(a)
@app.post('/api/p/{pid}/memory')
def add_memory(data:MemoryInput,p:PROFILE,db:DB):
    m=Memory(profile_id=p.id,**data.model_dump());db.add(m);audit(db,p.id,'memory','completed','Сохранено правило руководителя');db.commit();return serialize(m)
@app.put('/api/p/{pid}/memory/{mid}')
def edit_memory(mid:str,data:MemoryInput,p:PROFILE,db:DB):
    m=scoped(db,Memory,p.id,mid)
    for k,v in data.model_dump().items(): setattr(m,k,v)
    db.commit();return serialize(m)
@app.delete('/api/p/{pid}/memory/{mid}')
def delete_memory(mid:str,p:PROFILE,db:DB):
    db.delete(scoped(db,Memory,p.id,mid));db.commit();return {'ok':True}
@app.put('/api/p/{pid}/integrations/{kind}')
def configure(kind:str,data:IntegrationInput,p:PROFILE,db:DB):
    if kind not in ('llm','email','telegram','calendar','meetings','speech','avatar','outlook'): raise HTTPException(404,'Адаптер не найден')
    if any(k in data.config for k in ('api_key','password','token','access_token','refresh_token','client_secret','device_code','pending')): raise HTTPException(422,'Секреты передавайте в поле secrets')
    if len(json.dumps(data.model_dump()))>20000: raise HTTPException(413,'Настройки слишком велики')
    if kind=='llm' and data.config.get('provider') not in ('ollama','openrouter','compatible'): raise HTTPException(422,'Неизвестный провайдер LLM')
    if kind=='speech' and data.config.get('provider') not in ('local','compatible'): raise HTTPException(422,'Неизвестный провайдер речи')
    if kind=='avatar':
        if data.config.get('sandbox',True) is not True: raise HTTPException(422,'Для LiveAvatar разрешён только sandbox')
        data.config={'provider':'liveavatar','sandbox':True}
    if kind=='llm':
        integrations.validate_endpoint(data.config.get('base_url',''),data.config.get('provider')=='ollama')
        if not 0<=float(data.config.get('temperature',0.2))<=2 or not 1<=int(data.config.get('max_tokens',2500))<=8000: raise HTTPException(422,'Недопустимые параметры модели')
    if kind=='speech' and data.config.get('provider')=='compatible': integrations.validate_endpoint(data.config.get('base_url',''))
    if kind=='llm' and data.config.get('fallback_model'): integrations.validate_endpoint(data.config.get('fallback_base_url','http://localhost:11434/v1'),True)
    for field in ('input_price','output_price','stt_price_minute','tts_price_million'):
        if data.config.get(field) is not None and float(data.config[field])<0: raise HTTPException(422,'Цена не может быть отрицательной')
    if kind=='calendar' and data.config.get('provider') not in ('outlook','local'): integrations.validate_endpoint(data.config.get('url',''))
    if kind=='outlook':
        from uuid import UUID
        try: client_id=str(UUID(data.config.get('client_id','')))
        except (ValueError,TypeError,AttributeError): raise HTTPException(422,'Укажите Client ID собственного приложения Microsoft')
        if data.secrets: raise HTTPException(422,'Для Outlook используйте вход Microsoft; токены не вводятся вручную')
        data.config={'client_id':client_id}
    row=db.scalar(select(Integration).where(Integration.profile_id==p.id,Integration.kind==kind))
    if kind=='meetings':
        if data.config.get('provider') not in ('attendee','recall'): raise HTTPException(422,'Выберите Attendee или Recall.ai')
        if row and row.config.get('provider')!=data.config['provider'] and db.scalar(select(MeetingSession.id).where(MeetingSession.profile_id==p.id,MeetingSession.bot_id.is_not(None))):
            raise HTTPException(409,'Профиль содержит ботов прежнего провайдера. Используйте отдельный профиль для нового провайдера.')
    if not row: row=Integration(profile_id=p.id,kind=kind);db.add(row)
    if kind=='telegram' and data.secrets.get('token'):
        for other in db.scalars(select(Integration).where(Integration.kind=='telegram',Integration.profile_id!=p.id)):
            if decrypt(other.encrypted_secrets).get('token')==data.secrets['token']: raise HTTPException(409,'Этот бот уже используется другим профилем. Создайте отдельного бота.')
    old=decrypt(row.encrypted_secrets) if row.encrypted_secrets else {}
    if kind=='outlook':
        if (row.config or {}).get('client_id')!=data.config['client_id']: old={}
        elif (row.config or {}).get('email'): data.config['email']=row.config['email']
    row.config=data.config;row.encrypted_secrets=encrypt({**old,**{k:v for k,v in data.secrets.items() if v}});row.status='not_checked';db.commit();return {'status':row.status}
@app.post('/api/p/{pid}/integrations/{kind}/test')
def check_integration(kind:str,p:PROFILE,db:DB):
    row=db.scalar(select(Integration).where(Integration.profile_id==p.id,Integration.kind==kind))
    if not row: raise HTTPException(400,'Сначала сохраните настройки')
    try:
        result=integrations.test_connection(kind,integrations.config_for(db,p.id,kind));row.status='simulated' if result.get('delivery')=='simulated' else 'connected';response={'ok':True,**result}
    except Exception as exc:
        row.status='error';response={'ok':False,'message':str(exc) if isinstance(exc,integrations.NotConfigured) else 'Ошибка подключения: '+type(exc).__name__+'. Проверьте адрес, доступ и учётные данные.'}
    row.checked_at=now();audit(db,p.id,'test_'+kind,row.status,response['message']);db.commit();return response
@app.post('/api/p/{pid}/outlook/stub')
def outlook_stub(p:PROFILE,db:DB):
    row=db.scalar(select(Integration).where(Integration.profile_id==p.id,Integration.kind=='email'))
    if not row: row=Integration(profile_id=p.id,kind='email');db.add(row)
    row.config={'provider':'outlook_stub'};row.encrypted_secrets=encrypt({});row.status='simulated';row.checked_at=now()
    audit(db,p.id,'outlook_stub','simulated','Включена локальная заглушка исходящей почты. Входящие и Microsoft не подключены.')
    db.commit();return {'status':'simulated'}

@app.post('/api/p/{pid}/outlook/login')
def outlook_login(p:PROFILE,db:DB):
    from .outlook import start_login
    return start_login(db,p.id)
@app.post('/api/p/{pid}/outlook/poll')
def outlook_poll(p:PROFILE,db:DB):
    from .outlook import poll_login
    return poll_login(db,p.id)
@app.post('/api/p/{pid}/outlook/use')
def outlook_use(p:PROFILE,db:DB):
    from .outlook import credentials
    cfg=credentials(p.id)
    for kind in ('email','calendar'):
        row=db.scalar(select(Integration).where(Integration.profile_id==p.id,Integration.kind==kind))
        if not row: row=Integration(profile_id=p.id,kind=kind);db.add(row)
        row.config={'provider':'outlook','email':cfg['email']};row.encrypted_secrets=encrypt({});row.status='connected'
    db.commit();return {'status':'connected','email':cfg['email']}
@app.post('/api/p/{pid}/calendar/sync')
def sync_calendar(p:PROFILE,db:DB):
    try:
        cfg=integrations.config_for(db,p.id,'calendar')
        if cfg.get('provider')=='local': return {'imported':0,'message':'Встроенный календарь: внешняя синхронизация не требуется'}
        if cfg.get('provider')=='outlook':
            from .outlook import sync_calendar as graph_sync
            return graph_sync(db,p.id,cfg)
        cal=integrations.calendar_client(cfg)
        start=datetime.now(timezone.utc)-timedelta(days=7);end=start+timedelta(days=45)
        results=cal.search(start=start,end=end,event=True,expand=True)
        count=0;seen=set()
        from zoneinfo import ZoneInfo
        for item in results:
            ev=item.icalendar_component
            recurrence=ev.get('recurrence-id'); recurrence=str(recurrence.dt) if recurrence else None
            uid=str(ev.get('uid'))+('#'+recurrence if recurrence else '');seen.add(uid); event=db.scalar(select(CalendarEvent).where(CalendarEvent.profile_id==p.id,CalendarEvent.uid==uid))
            dtstart=ev.decoded('dtstart');dtend=ev.decoded('dtend') if ev.get('dtend') else dtstart+timedelta(days=1)
            if not isinstance(dtstart,datetime): dtstart=datetime.combine(dtstart,datetime.min.time(),tzinfo=ZoneInfo(p.timezone))
            if not isinstance(dtend,datetime): dtend=datetime.combine(dtend,datetime.min.time(),tzinfo=ZoneInfo(p.timezone))
            if dtstart.tzinfo is None: dtstart=dtstart.replace(tzinfo=timezone.utc)
            if dtend.tzinfo is None: dtend=dtend.replace(tzinfo=timezone.utc)
            if not event: event=CalendarEvent(profile_id=p.id,uid=uid);db.add(event)
            event.recurrence_id=recurrence;event.title=str(ev.get('summary','Встреча'));event.start=dtstart.isoformat();event.end=dtend.isoformat();event.status='synced';count+=1
        for old in db.scalars(select(CalendarEvent).where(CalendarEvent.profile_id==p.id,CalendarEvent.status=='synced')):
            if start<=datetime.fromisoformat(old.start)<=end and old.uid not in seen: old.status='removed'
        db.commit();return {'imported':count}
    except integrations.NotConfigured: raise
    except Exception as exc: raise HTTPException(502,'Ошибка календаря: '+type(exc).__name__)
@app.post('/api/p/{pid}/calendar/prepare')
def new_event(data:EventInput,p:PROFILE,db:DB):
    data=EventInput.model_validate(data).model_dump()
    start=datetime.fromisoformat(data['start']);end=datetime.fromisoformat(data['end'])
    if not start.tzinfo or not end.tzinfo or start>=end: raise HTTPException(422,'Проверьте даты и часовой пояс')
    for e in db.scalars(select(CalendarEvent).where(CalendarEvent.profile_id==p.id,CalendarEvent.status!='removed')):
        if start<datetime.fromisoformat(e.end) and end>datetime.fromisoformat(e.start): raise HTTPException(409,'Пересечение с событием: '+e.title)
    a=prepare_action(db,p.id,'calendar',data,'Создать событие календаря и отправить перечисленным участникам приглашения по почте');db.commit();return serialize(a)
@app.post('/api/p/{pid}/chat')
def agent_chat(data:ChatInput,p:PROFILE,db:DB):
    try: result=agent.chat(db,p.id,data.message);db.commit();return result
    except integrations.NotConfigured: raise
    except Exception as exc: raise HTTPException(502,'Ошибка модели: '+type(exc).__name__+'. Проверьте подключение и формат ответа.')
@app.get('/api/p/{pid}/export')
def export(p:PROFILE,db:DB):
    data=snapshot(db,p.id);data.pop('integrations',None)
    return Response(json.dumps(data,ensure_ascii=False,indent=2),media_type='application/json',headers={'Content-Disposition':'attachment; filename="executive-export.json"'})

@app.patch('/api/p/{pid}/emails/{eid}/priority')
def priority_email(eid:str,data:MailPatch,p:PROFILE,db:DB):
    mail=scoped(db,Email,p.id,eid);mail.priority=data.priority;audit(db,p.id,'email_priority','completed','Изменён приоритет '+eid);db.commit();return serialize(mail)
@app.get('/api/p/{pid}/emails/{eid}/thread')
def email_thread(eid:str,p:PROFILE,db:DB):
    mail=scoped(db,Email,p.id,eid)
    key=mail.thread_id or mail.message_id
    mails=db.scalars(select(Email).where(Email.profile_id==p.id,((Email.thread_id==key)|(Email.message_id==key))).order_by(Email.received_at)).all()
    result=[serialize(m) for m in mails];ids={m.id for m in mails}
    for a in db.scalars(select(Action).where(Action.profile_id==p.id,Action.tool=='send_email',Action.status.in_(['completed','simulated']))):
        if a.payload.get('email_id') in ids: result.append({'id':a.id,'sender':'Executive · исходящий ответ','subject':a.payload['subject'],'body':a.payload['body'],'received_at':a.updated_at,'status':a.status})
    return sorted(result,key=lambda r:r['received_at'])
@app.post('/api/p/{pid}/rules')
def new_rule(data:RuleInput,p:PROFILE,db:DB):
    if agent.CRITICAL.search(data.reply_template) or agent.INJECTION.search(data.reply_template): raise HTTPException(422,'Критические темы нельзя разрешить правилом автоответа')
    r=PolicyRule(profile_id=p.id,**data.model_dump());db.add(r);audit(db,p.id,'policy_rule','completed','Сохранено явное правило автоответа');db.commit();return serialize(r)
@app.put('/api/p/{pid}/rules/{rid}')
def edit_rule(rid:str,data:RuleInput,p:PROFILE,db:DB):
    if agent.CRITICAL.search(data.reply_template) or agent.INJECTION.search(data.reply_template): raise HTTPException(422,'Критические темы нельзя разрешить правилом автоответа')
    r=scoped(db,PolicyRule,p.id,rid)
    for k,v in data.model_dump().items(): setattr(r,k,v)
    db.commit();return serialize(r)
@app.post('/api/p/{pid}/knowledge/upload')
async def knowledge_upload(p:PROFILE,db:DB,file:UploadFile=File(...)):
    items=extract(file.filename or 'source.txt',await file.read(MAX_BYTES+1));count=0
    for title,body in items:
        h=digest(body)
        if not db.scalar(select(KnowledgeSource).where(KnowledgeSource.profile_id==p.id,KnowledgeSource.content_hash==h)):
            db.add(KnowledgeSource(profile_id=p.id,title=title,text=body,content_hash=h));count+=1
    db.commit();return {'imported':count}
@app.get('/api/p/{pid}/knowledge/search')
def knowledge_search(q:str,p:PROFILE,db:DB):
    words={w.casefold() for w in q.split() if len(w)>2};result=[]
    for item in db.scalars(select(KnowledgeSource).where(KnowledgeSource.profile_id==p.id)):
        score=sum(item.text.casefold().count(w) for w in words)
        if score:
            pos=min((item.text.casefold().find(w) for w in words if w in item.text.casefold()),default=0)
            result.append({'id':item.id,'title':item.title,'score':score,'excerpt':item.text[max(0,pos-100):pos+1200]})
    return sorted(result,key=lambda x:-x['score'])[:10]
@app.post('/api/p/{pid}/calendar/{eid}/prepare-edit')
def edit_event(eid:str,data:EventInput,p:PROFILE,db:DB):
    event=scoped(db,CalendarEvent,p.id,eid)
    if event.recurrence_id: raise HTTPException(409,'Экземпляр повторяющейся встречи измените в исходном календаре, затем синхронизируйте.')
    data=EventInput.model_validate(data).model_dump()
    start=datetime.fromisoformat(data['start']);end=datetime.fromisoformat(data['end'])
    if not start.tzinfo or not end.tzinfo or start>=end: raise HTTPException(422,'Проверьте даты')
    for e in db.scalars(select(CalendarEvent).where(CalendarEvent.profile_id==p.id,CalendarEvent.id!=eid,CalendarEvent.status!='removed')):
        if start<datetime.fromisoformat(e.end) and end>datetime.fromisoformat(e.start): raise HTTPException(409,'Пересечение с '+e.title)
    payload={**data,'event_id':event.id,'uid':event.uid}
    action=prepare_calendar_change(db,p.id,event,payload,'Изменить существующее событие календаря');db.commit();return serialize(action)
@app.get('/api/p/{pid}/calendar/free-slot')
def free_slot(p:PROFILE,db:DB,duration:int=15):
    if not 5<=duration<=240: raise HTTPException(422,'Длительность — от 5 до 240 минут')
    start,end=next_slot(db,p.id,duration);return {'start':start,'end':end,'scope':'По локальным синхронизированным событиям'}

@app.post('/api/p/{pid}/live-meetings')
def live_meeting(data:LiveMeetingInput,p:PROFILE,db:DB):
    from .meetings_live import valid_meeting_url
    valid_meeting_url(data.meeting_url)
    if not data.consent_to_record: raise HTTPException(422,'Нужно согласие организатора на запись и обработку встречи')
    if data.live_avatar:
        from .avatar_live import configured
        from urllib.parse import urlparse
        host=urlparse(data.meeting_url).hostname or ''
        if provider_for(db,p.id)!='attendee' or not (host=='zoom.us' or host.endswith('.zoom.us')):
            raise HTTPException(422,'Живой sandbox-аватар в этом сценарии поддерживается только в Zoom через Attendee')
        external_gate({},'avatar_speak');configured()
    session=MeetingSession(profile_id=p.id,title=data.title,meeting_url=data.meeting_url);db.add(session);db.flush()
    questions=[q['question'] for q in meeting_preparation(db,p.id,session.title)['questions']][:5]
    provider=provider_for(db,p.id)
    a=prepare_action(db,p.id,'join_meeting',{'session_id':session.id,'title':session.title,'meeting_url':session.meeting_url,'consent_to_record':True,'questions':questions,'provider':provider,'live_avatar':data.live_avatar},f'Подключить ИИ-участника, записывать и транскрибировать встречу через {provider}. Возможна тарификация провайдера.');db.commit();return serialize(a)
@app.post('/api/p/{pid}/live-meetings/{sid}/avatar')
def speak_live(sid:str,data:AvatarSpeechInput,p:PROFILE,db:DB):
    from .avatar_live import find_join,synthesize,AVATAR
    session=scoped(db,MeetingSession,p.id,sid)
    external_gate({},'avatar_speak')
    join=find_join(db,p.id,sid)
    if any(a.payload.get('session_id')==sid for a in db.scalars(select(Action).where(Action.profile_id==p.id,Action.tool=='avatar_speak',Action.status.in_(['running','queued','unknown','completed'])))):
        raise HTTPException(409,'Реплика этой sandbox-сессии уже исполнялась. Проверьте её результат.')
    text='Я ИИ-помощник Executive. '+data.text.strip()
    if len(text)>500: raise HTTPException(422,'Реплика вместе с представлением должна быть не длиннее 500 символов')
    sha,seconds=synthesize(p.id,text)
    a=prepare_action(db,p.id,'avatar_speak',{'session_id':sid,'join_id':join.id,'bot_id':session.bot_id,'title':session.title,'text':text,'audio_sha256':sha,'seconds':seconds,'sandbox':True,'avatar_id':AVATAR},'Произнести утверждённую реплику в Zoom. LiveAvatar Wayne, только бесплатный sandbox до 60 секунд; локальный синтетический голос. После реплики аватар отключится, бот продолжит записывать встречу.');db.commit();return serialize(a)
@app.post('/api/p/{pid}/live-meetings/{sid}/refresh')
def refresh_live(sid:str,p:PROFILE,db:DB):
    from .meetings_live import refresh_session
    session=refresh_session(db,p.id,scoped(db,MeetingSession,p.id,sid));db.commit();return serialize(session)
@app.post('/api/p/{pid}/live-meetings/{sid}/message')
def message_live(sid:str,data:MeetingMessage,p:PROFILE,db:DB):
    session=scoped(db,MeetingSession,p.id,sid)
    a=prepare_action(db,p.id,'meeting_message',{'session_id':sid,'text':data.text,'title':session.title,'provider':provider_for(db,p.id)},'Отправить вопрос от имени ИИ-помощника в чат реальной встречи');db.commit();return serialize(a)
@app.post('/api/p/{pid}/live-meetings/{sid}/leave')
def leave_live(sid:str,p:PROFILE,db:DB):
    scoped(db,MeetingSession,p.id,sid);a=prepare_action(db,p.id,'leave_meeting',{'session_id':sid,'provider':provider_for(db,p.id)},'Завершить участие ИИ в видеовстрече');db.commit();return serialize(a)
@app.get('/api/avatar')
def avatar():
    from fastapi.responses import HTMLResponse
    # Public by design: brand-only animation; no executive identity, secrets or meeting data.
    return HTMLResponse('''<!doctype html><html lang="ru"><meta charset="utf-8"><meta name="viewport" content="width=device-width"><title>Executive · ИИ-участник</title><style>body{margin:0;background:#edf4ef;color:#285444;height:100vh;display:grid;place-items:center;font-family:system-ui}.card{text-align:center}h1{font-size:72px;letter-spacing:-3px;margin:18px}p{font-size:25px;color:#789282}.wave{display:flex;gap:12px;justify-content:center;height:85px;align-items:center}.wave i{width:13px;background:#32785c;border-radius:9px;height:30px;animation:pulse 2s ease-in-out infinite}.wave i:nth-child(2){animation-delay:.3s}.wave i:nth-child(3){animation-delay:.6s}.wave i:nth-child(4){animation-delay:.9s}.wave i:nth-child(5){animation-delay:1.2s}@keyframes pulse{50%{height:85px;opacity:.5}}small{font-size:19px;letter-spacing:3px}</style><div class="card"><div class="wave"><i></i><i></i><i></i><i></i><i></i></div><h1>executive.</h1><p>ИИ-помощник руководителя</p><small>ГОЛОС · ПУЛЬС · ШТУРМАН</small><p style="font-size:16px;margin-top:50px">Анимированный образ ИИ · не видеозапись человека</p></div></html>''')

@app.post('/api/p/{pid}/notifications/{nid}/read')
def read_notification(nid:str,p:PROFILE,db:DB):
    item=scoped(db,Notification,p.id,nid);item.read=True;db.commit();return serialize(item)
@app.get('/api/p/{pid}/metrics')
def metrics(p:PROFILE,db:DB):
    from .metrics import calculate
    return calculate(snapshot(db,p.id))
@app.get('/api/p/{pid}/readiness')
def readiness(p:PROFILE,db:DB):
    from .readiness import report
    return report(db,p)

@app.post('/api/p/{pid}/speech/preview')
def speech_preview(data:ChatInput,p:PROFILE,db:DB):
    from .speech import synthesize
    content=synthesize(db,p.id,data.message);db.commit()
    return Response(content,media_type='audio/mpeg',headers={'Content-Disposition':'inline; filename="executive-speech.mp3"'})

@app.get('/api/p/{pid}/insights')
def get_insights(p:PROFILE,db:DB):
    from .insights import insights
    return insights(snapshot(db,p.id))
