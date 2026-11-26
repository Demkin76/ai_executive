"""Live meeting providers. No simulated successful live connections."""
from urllib.parse import urlparse
import httpx,time
from sqlalchemy import select
from .models import MeetingSession,Meeting,Usage,Integration
from .config import settings
from .integrations import config_for,NotConfigured,DeliveryUnknown,validate_endpoint
from .services import scoped,audit,notify_local
from . import agent

REGIONS={'us-east-1','us-west-2','eu-central-1','ap-northeast-1'}
def provider_for(db,pid):
    row=db.scalar(select(Integration).where(Integration.profile_id==pid,Integration.kind=='meetings'))
    return row.config.get('provider','attendee') if row else 'attendee'

def endpoint(cfg):
    region=cfg.get('region','eu-central-1')
    if region not in REGIONS: raise ValueError('Неизвестный регион Recall.ai')
    return f'https://{region}.recall.ai/api/v1'
def valid_meeting_url(url):
    parsed=urlparse(url);host=parsed.hostname or ''
    if parsed.scheme!='https' or not any(host==domain or host.endswith('.'+domain) for domain in ('zoom.us','meet.google.com','teams.microsoft.com','teams.live.com','webex.com')):
        raise ValueError('Адаптер поддерживает HTTPS-ссылки Zoom, Google Meet, Teams и Webex. Телемост, МТС Линк и Дион пока не подключены.')
def request(cfg,method,path,body=None):
    try:
        response=httpx.request(method,endpoint(cfg)+path,headers={'Authorization':cfg['api_key']},json=body,timeout=35)
        response.raise_for_status()
        return response.json() if response.content else {}
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code>=500 and method!='GET': raise DeliveryUnknown('Провайдер видеовстреч: неизвестен результат операции') from exc
        raise NotConfigured(f'Recall.ai вернул HTTP {exc.response.status_code}. Проверьте настройки, лимиты и доступ.') from exc
    except httpx.TransportError as exc:
        if method!='GET': raise DeliveryUnknown('Провайдер видеовстреч: проверьте результат перед повтором') from exc
        raise NotConfigured('Провайдер видеовстреч временно недоступен') from exc

def dispatch(db,action):
    p=action.payload;cfg=config_for(db,action.profile_id,'meetings');session=scoped(db,MeetingSession,action.profile_id,p['session_id'])
    if p.get('provider','recall')!=cfg.get('provider'): raise NotConfigured('Провайдер изменился после подготовки действия. Подготовьте новое подтверждение.')
    if cfg.get('provider')=='attendee':
        from .meetings_attendee import dispatch as attendee_dispatch
        return attendee_dispatch(db,action,session,cfg)
    if cfg.get('provider')!='recall': raise NotConfigured('Настройте провайдер recall для живого участия')
    if action.tool=='join_meeting':
        valid_meeting_url(session.meeting_url)
        base=settings().public_base_url.rstrip('/')
        if not base.startswith('https://'): raise NotConfigured('Нужен PUBLIC_BASE_URL с публичным HTTPS для страницы аватара')
        body={'meeting_url':session.meeting_url,'bot_name':'Executive — ИИ-помощник','metadata':{'executive_action_id':action.id},'recording_config':{'transcript':{'provider':{'recallai_streaming':{}}}},'output_media':{'camera':{'kind':'webpage','config':{'url':base+'/api/avatar'}}},'chat':{'on_bot_join':{'send_to':'everyone','message':'Я ИИ-помощник Executive. Встреча записывается и транскрибируется для подготовки протокола с согласия организатора.'+'\nВопросы по прошлым поручениям:\n'+'\n'.join(p.get('questions',[]))}}}
        result=request(cfg,'POST','/bot/',body)
        session.bot_id=result['id'];session.status='joining';session.detail='Запрос принят провайдером. Вход во встречу ещё не подтверждён.'
        db.add(Usage(profile_id=action.profile_id,model='recall.ai',purpose='avatar',duration_ms=0,cost=None))
        return {'bot_id':result['id'],'status':'joining','message':'Ожидается фактический статус подключения'}
    if not session.bot_id: raise NotConfigured('У сессии пока нет бота')
    if action.tool=='meeting_message':
        request(cfg,'POST',f'/bot/{session.bot_id}/send_chat_message/',{'to':'everyone','message':p['text']+'\n— ИИ-помощник Executive'})
        return {'status':'accepted','message':'Сообщение принято видеопровайдером'}
    request(cfg,'POST',f'/bot/{session.bot_id}/leave_call/')
    session.status='leaving';return {'status':'leaving'}

def refresh_session(db,pid,session):
    cfg=config_for(db,pid,'meetings')
    if not session.bot_id: raise NotConfigured('Сначала подтвердите подключение')
    if cfg.get('provider')=='attendee':
        from .meetings_attendee import refresh
        return refresh(db,pid,session,cfg)
    result=request(cfg,'GET',f'/bot/{session.bot_id}/')
    changes=result.get('status_changes',[])
    if changes:
        last=changes[-1];session.status=last.get('code','unknown');session.detail=last.get('sub_code') or last.get('message') or ''
    if not session.meeting_id:
        for recording in result.get('recordings',[]):
            transcript=recording.get('media_shortcuts',{}).get('transcript',{}) or {}
            url=(transcript.get('data') or {}).get('download_url')
            if transcript.get('status',{}).get('code')!='done' or not url: continue
            validate_endpoint(url)
            host=urlparse(url).hostname or ''
            if not (host.endswith('.amazonaws.com') or host.endswith('.recall.ai') or host.endswith('.cloudfront.net')): raise ValueError('Неожиданный домен транскрипта; требуется проверка')
            with httpx.stream('GET',url,timeout=30) as response:
                response.raise_for_status();raw=bytearray()
                for chunk in response.iter_bytes():
                    raw.extend(chunk)
                    if len(raw)>12*1024*1024: raise ValueError('Транскрипт превышает 12 МБ')
            import json
            entries=json.loads(raw);lines=[]
            for entry in entries:
                speaker=(entry.get('participant') or {}).get('name') or 'Участник не определён'
                words=entry.get('words',[])
                stamp=((words[0].get('start_timestamp') or {}).get('relative',0)) if words else 0
                lines.append(f'[{stamp:.1f}] {speaker}: '+ ' '.join(w.get('text','') for w in words))
            text='\n'.join(lines)
            if not text.strip(): raise ValueError('Транскрипт пуст')
            started=time.monotonic()
            meeting=Meeting(profile_id=pid,title=session.title,transcript=text,protocol=agent.protocol(db,pid,session.title,text));db.add(meeting);db.flush();session.meeting_id=meeting.id
            db.add(Usage(profile_id=pid,model='protocol_pipeline',purpose='protocol_pipeline',duration_ms=int((time.monotonic()-started)*1000),cost=0))
            notify_local(db,pid,'protocol-'+meeting.id,'Протокол готов: '+meeting.title,'Получена запись видеовстречи. Проверьте и утвердите поручения.','meetings')
            audit(db,pid,'live_protocol','completed','Получен реальный транскрипт; протокол ожидает утверждения')
            break
    return session
