"""Attendee cloud adapter; real statuses only, no automatic write retries."""
import html
import json
import time
import math
from urllib.parse import urlparse,parse_qs,urlencode
from datetime import datetime,timezone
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
            body['voice_agent_settings']={'url':base+'/api/avatar'}
        if p.get('live_avatar'):
            from .avatar_live import prepare_player
            body['voice_agent_settings']={'url':prepare_player(action)}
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

def transcript_text(entries):
    """Both legacy text and the hosted Zoom caption envelope are supported."""
    if not isinstance(entries,list): raise NotConfigured('Неожиданный формат транскрипта Attendee')
    rows=[]
    for entry in entries:
        if not isinstance(entry,dict): raise NotConfigured('Неожиданный фрагмент транскрипта Attendee')
        text=entry.get('transcription')
        if isinstance(text,dict): text=text.get('transcript')
        if not isinstance(text,str): raise NotConfigured('Транскрипт Attendee содержит неподдерживаемый текст')
        if not text.strip(): continue
        stamp=entry.get('timestamp_ms')
        if isinstance(stamp,bool) or not isinstance(stamp,(int,float)) or not math.isfinite(stamp) or stamp<0:
            raise NotConfigured('Транскрипт Attendee содержит некорректную временную метку')
        speaker=entry.get('speaker_name') or 'Участник не определён'
        if not isinstance(speaker,str): raise NotConfigured('Некорректное имя участника Attendee')
        rows.append((stamp,speaker.replace('\n',' ').replace('\r',' '),text))
    if not rows: raise NotConfigured('Транскрипт Attendee пуст; протокол не создан')
    absolute=[stamp>=1_000_000_000_000 for stamp,_,_ in rows]
    if any(absolute) and not all(absolute): raise NotConfigured('Attendee смешал абсолютные и относительные временные метки')
    rows.sort(key=lambda row:row[0])
    origin=rows[0][0] if all(absolute) else 0
    note='Таймкоды отсчитываются от первой распознанной реплики, а не от начала видеозаписи.' if all(absolute) else ''
    lines=[f'[{(stamp-origin)/1000:.1f}] {speaker}: {text}' for stamp,speaker,text in rows]
    return '\n'.join(([note] if note else [])+lines),note


def chat_text(cfg,bot_id):
    """Read all pages without forwarding credentials to a provider-supplied URL."""
    path=f'/bots/{bot_id}/chat_messages';cursor=None;seen=set();messages={};size=0
    for _ in range(50):
        result=request(cfg,'GET',path+('?' + urlencode({'cursor':cursor}) if cursor else ''))
        if not isinstance(result,dict) or not isinstance(result.get('results'),list):
            raise NotConfigured('Некорректный список сообщений чата Attendee')
        for item in result['results']:
            if not isinstance(item,dict) or not isinstance(item.get('id'),str) or not isinstance(item.get('text'),str):
                raise NotConfigured('Некорректное сообщение чата Attendee')
            raw=item.get('timestamp_ms')
            try:
                if isinstance(raw,bool): raise ValueError()
                stamp=float(raw) / 1000 if raw is not None else float(item['timestamp'])
                if not math.isfinite(stamp) or stamp<1_000_000_000: raise ValueError()
                when=datetime.fromtimestamp(stamp,timezone.utc).isoformat()
            except (ValueError,TypeError,KeyError,OverflowError,OSError) as exc:
                raise NotConfigured('Чат Attendee: нет корректного времени сообщения') from exc
            author=item.get('sender_name') or 'Автор не определён'
            if not isinstance(author,str): raise NotConfigured('Некорректный автор сообщения')
            text=html.unescape(item['text']).strip()
            if text and item['id'] not in messages:
                size+=len(text)
                if size>180000: raise NotConfigured('Чат превышает лимит; частичный протокол не создаётся')
                messages[item['id']]=(stamp,f'[чат UTC {when}] {author.replace(chr(10)," ").replace(chr(13)," ")}: {text}')
        next_page=result.get('next')
        if not next_page: break
        if not isinstance(next_page,str): raise NotConfigured('Некорректная пагинация чата')
        parsed=urlparse(next_page)
        if parsed.scheme!='https' or parsed.netloc!='app.attendee.dev' or parsed.path.rstrip('/')!='/api/v1'+path:
            raise NotConfigured('Неожиданный адрес страницы чата')
        cursors=parse_qs(parsed.query).get('cursor',[])
        if len(cursors)!=1 or not cursors[0] or cursors[0] in seen: raise NotConfigured('Повтор страницы чата')
        cursor=cursors[0];seen.add(cursor)
    else: raise NotConfigured('Слишком много страниц чата; частичный протокол не создаётся')
    return '\n'.join(line for _,line in sorted(messages.values()))


def refresh(db,pid,session,cfg):
    result=request(cfg,'GET',f'/bots/{session.bot_id}')
    session.status=result.get('state','unknown')
    session.detail='Attendee: '+session.status+'; транскрипция: '+result.get('transcription_state','unknown')
    # Partial transcripts never freeze an unfinished meeting as a final protocol.
    if session.meeting_id or result.get('state')!='ended' or result.get('transcription_state')!='complete': return session
    entries=request(cfg,'GET',f'/bots/{session.bot_id}/transcript')
    chat=chat_text(cfg,session.bot_id)
    if entries:
        transcript,timing_note=transcript_text(entries)
    elif chat:
        transcript='';timing_note='Звуковая транскрипция пуста. Протокол основан на сообщениях чата.'
    else:
        raise NotConfigured('Транскрипт и чат пусты; протокол не создан')
    if chat:
        transcript+='\n\nСообщения чата встречи (UTC; не таймкоды видеозаписи):\n'+chat
        timing_note=(timing_note+' Сообщения чата имеют абсолютное время UTC; это не таймкоды видеозаписи.').strip()
    if len(transcript)>200000: raise NotConfigured('Источник превышает лимит; частичный протокол не создаётся')
    started=time.monotonic()
    protocol=agent.protocol(db,pid,session.title,transcript)
    if timing_note: protocol={**protocol,'timing_note':timing_note}
    meeting=Meeting(profile_id=pid,title=session.title,transcript=transcript,protocol=protocol)
    db.add(meeting);db.flush();session.meeting_id=meeting.id
    db.add(Usage(profile_id=pid,model='protocol_pipeline',purpose='protocol_pipeline',duration_ms=int((time.monotonic()-started)*1000),cost=0))
    notify_local(db,pid,'protocol-'+meeting.id,'Протокол готов: '+meeting.title,'Получены материалы Attendee (субтитры и доступный чат). Проверьте и утвердите поручения.','meetings')
    audit(db,pid,'live_protocol','completed','Получен транскрипт Attendee; протокол ожидает утверждения')
    return session
