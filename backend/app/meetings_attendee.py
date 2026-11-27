"""Attendee cloud adapter; real statuses only, no automatic write retries."""
import html
import json
import time
from urllib.parse import urlparse
import httpx
from .config import settings
from .integrations import NotConfigured, DeliveryUnknown
from .models import Meeting, Usage
from .services import audit, notify_local
from . import agent

API='https://app.attendee.dev/api/v1'

def request(cfg,method,path,body=None):
    if not cfg.get('api_key'): raise NotConfigured('Укажите API-ключ Attendee')
    try:
        with httpx.stream(method,API+path,headers={'Authorization':'Token '+cfg['api_key'],'Content-Type':'application/json'},json=body,timeout=35) as response:
            response.raise_for_status();raw=bytearray()
            for chunk in response.iter_bytes():
                raw.extend(chunk)
                if len(raw)>12*1024*1024: raise ValueError('Ответ Attendee превышает 12 МБ')
            return json.loads(raw) if raw else {}
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code>=500 and method!='GET': raise DeliveryUnknown('Attendee: результат операции неизвестен; автоматический повтор запрещён') from exc
        raise NotConfigured(f'Attendee вернул HTTP {exc.response.status_code}. Проверьте доступ и лимиты.') from exc
    except (httpx.TransportError,ValueError) as exc:
        if method!='GET': raise DeliveryUnknown('Attendee: проверьте результат перед повтором операции') from exc
        raise NotConfigured('Не удалось получить корректный ответ Attendee') from exc

def dispatch(db,action,session,cfg):
    from .meetings_live import valid_meeting_url
    p=action.payload
    if action.tool=='join_meeting':
        valid_meeting_url(session.meeting_url)
        base=settings().public_base_url.rstrip('/')
        if not base.startswith('https://'): raise NotConfigured('Нужен PUBLIC_BASE_URL с публичным HTTPS для страницы аватара')
        message='Я ИИ-помощник Executive. Встреча записывается и транскрибируется для подготовки протокола с согласия организатора.'
        if p.get('questions'): message+='\nВопросы по прошлым поручениям:\n'+'\n'.join(p['questions'])
        body={'meeting_url':session.meeting_url,'bot_name':'Executive — ИИ-помощник',
              'deduplication_key':action.id,'metadata':{'executive_action_id':action.id},
              'bot_chat_message':{'to':'everyone','message':html.escape(message)},
              'transcription_settings':{'meeting_closed_captions':{}},
              'voice_agent_settings':{'screenshare_url':base+'/api/avatar'}}
        # Attendee's native Zoom SDK rejects voice agents and closed captions.
        host=urlparse(session.meeting_url).hostname or ''
        if host=='zoom.us' or host.endswith('.zoom.us'):
            body['zoom_settings']={'sdk':'web'}
        result=request(cfg,'POST','/bots',body)
        if not isinstance(result,dict) or not isinstance(result.get('id'),str) or not result['id'].startswith('bot_'):
            raise DeliveryUnknown('Attendee не вернул идентификатор бота; проверьте кабинет перед повтором')
        session.bot_id=result['id'];session.status='joining'
        session.detail='Attendee принял запрос. Вход во встречу ещё не подтверждён.'
        db.add(Usage(profile_id=action.profile_id,model='attendee',purpose='avatar',duration_ms=0,cost=None))
        return {'bot_id':session.bot_id,'status':'joining','message':session.detail}
    if not session.bot_id: raise NotConfigured('У сессии пока нет бота')
    if action.tool=='meeting_message':
        request(cfg,'POST',f'/bots/{session.bot_id}/send_chat_message',{'to':'everyone','message':html.escape(p['text']+'\n— ИИ-помощник Executive')})
        return {'status':'accepted','message':'Сообщение принято Attendee'}
    request(cfg,'POST',f'/bots/{session.bot_id}/leave')
    session.status='leaving';return {'status':'leaving'}

def refresh(db,pid,session,cfg):
    result=request(cfg,'GET',f'/bots/{session.bot_id}')
    session.status=result.get('state','unknown')
    session.detail='Attendee: '+session.status+'; транскрипция: '+result.get('transcription_state','unknown')
    # Partial transcripts never freeze an unfinished meeting as a final protocol.
    if session.meeting_id or result.get('state')!='ended' or result.get('transcription_state')!='complete': return session
    entries=request(cfg,'GET',f'/bots/{session.bot_id}/transcript')
    if not isinstance(entries,list): raise NotConfigured('Неожиданный формат транскрипта Attendee')
    lines=[]
    for entry in entries:
        text=entry.get('transcription')
        if not isinstance(text,str): raise NotConfigured('Транскрипт Attendee содержит неподдерживаемый текст')
        if text.strip(): lines.append(f'[{max(0,float(entry.get("timestamp_ms",0)))/1000:.1f}] {entry.get("speaker_name") or "Участник не определён"}: '+text)
    transcript='\n'.join(lines)
    if not transcript.strip(): raise NotConfigured('Транскрипт Attendee пуст; протокол не создан')
    started=time.monotonic()
    meeting=Meeting(profile_id=pid,title=session.title,transcript=transcript,protocol=agent.protocol(db,pid,session.title,transcript))
    db.add(meeting);db.flush();session.meeting_id=meeting.id
    db.add(Usage(profile_id=pid,model='protocol_pipeline',purpose='protocol_pipeline',duration_ms=int((time.monotonic()-started)*1000),cost=0))
    notify_local(db,pid,'protocol-'+meeting.id,'Протокол готов: '+meeting.title,'Получен транскрипт Attendee. Проверьте и утвердите поручения.','meetings')
    audit(db,pid,'live_protocol','completed','Получен транскрипт Attendee; протокол ожидает утверждения')
    return session
