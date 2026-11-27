"""Network adapters. No caller may bypass the policy / outbox executor."""
import imaplib, smtplib, ssl, email, re
from email.message import EmailMessage
from email.header import decode_header, make_header
from email.utils import parseaddr,parsedate_to_datetime
from datetime import datetime, timezone
from urllib.parse import urlparse
import httpx
from bs4 import BeautifulSoup
from sqlalchemy import select
from .models import Integration
from .security import decrypt
from .config import settings

class NotConfigured(Exception): pass
class DeliveryUnknown(Exception): pass

def calendar_delivery(db,pid):
    row=db.scalar(select(Integration).where(Integration.profile_id==pid,Integration.kind=='calendar'))
    return 'local' if row and row.config.get('provider')=='local' else 'external'

def mail_delivery(db,pid):
    row=db.scalar(select(Integration).where(Integration.profile_id==pid,Integration.kind=='email'))
    return 'outlook_stub' if row and row.config.get('provider')=='outlook_stub' else 'external'

def config_for(db,pid,kind):
    row=db.scalar(select(Integration).where(Integration.profile_id==pid,Integration.kind==kind))
    if not row: raise NotConfigured(f'{kind}: подключение не настроено')
    if kind=='outlook' or (kind in ('email','calendar') and row.config.get('provider')=='outlook'):
        from .outlook import credentials
        return credentials(pid)
    return {**row.config,**decrypt(row.encrypted_secrets)}
def validate_endpoint(url, local=False):
    p=urlparse(url)
    if p.username or p.password or not p.hostname or p.scheme not in ('https','http'):
        raise ValueError('Некорректный адрес сервера')
    if p.scheme!='https' and not (local and p.hostname in ('localhost','127.0.0.1','host.docker.internal','ollama')):
        raise ValueError('Требуется HTTPS; HTTP разрешён только для локального Ollama')
    if p.hostname in ('169.254.169.254','metadata.google.internal'):
        raise ValueError('Адрес запрещён')

def parse_message(raw):
    msg=email.message_from_bytes(raw)
    text=[]
    for part in msg.walk():
        if part.get_content_disposition()=='attachment': continue
        if part.get_content_type() in ('text/plain','text/html'):
            body=(part.get_payload(decode=True) or b'').decode(part.get_content_charset() or 'utf-8',errors='replace')
            text.append(BeautifulSoup(body,'html.parser').get_text(' ',strip=True) if part.get_content_type()=='text/html' else body)
    try:
        received=parsedate_to_datetime(msg.get('Date',''))
        if not received.tzinfo: received=received.replace(tzinfo=timezone.utc)
    except (TypeError,ValueError,IndexError): received=datetime.now(timezone.utc)
    references=str(msg.get('References','')).split()
    plain=[p for p in msg.walk() if p.get_content_type()=='text/plain' and p.get_content_disposition()!='attachment']
    if plain:
        text=[(part.get_payload(decode=True) or b'').decode(part.get_content_charset() or 'utf-8',errors='replace') for part in plain]
    return {'message_id':str(msg.get('Message-ID') or __import__('hashlib').sha256(raw).hexdigest()),'thread_id':references[0] if references else str(msg.get('In-Reply-To') or msg.get('Message-ID') or ''),'sender':parseaddr(str(msg.get('From','')))[1], 'subject':str(make_header(decode_header(msg.get('Subject','Без темы')))), 'body':'\n'.join(text)[:100000],'received_at':received.isoformat()}


def fetch_mail(cfg):
    if cfg.get("provider")=="outlook_stub": raise NotConfigured("Заглушка Outlook не читает входящие; используйте импорт материалов")
    if cfg.get('provider')=='outlook':
        from . import outlook
        return outlook.fetch_mail(cfg)
    with imaplib.IMAP4_SSL(cfg['imap_host'],int(cfg.get('imap_port',993)),timeout=30) as conn:
        conn.login(cfg['email'],cfg['password']); conn.select('INBOX',readonly=True)
        typ,data=conn.uid('search',None,'ALL')
        if typ!='OK': raise RuntimeError('IMAP search failed')
        result=[]
        for msg_id in data[0].split()[-100:]:
            typ,parts=conn.uid('fetch',msg_id,'(BODY.PEEK[])')
            if typ=='OK':
                for part in parts:
                    if isinstance(part,tuple): result.append(parse_message(part[1]))
        return result

def smtp_connection(cfg):
    port=int(cfg.get('smtp_port',465))
    if port==465: return smtplib.SMTP_SSL(cfg['smtp_host'],port,timeout=30)
    conn=smtplib.SMTP(cfg['smtp_host'],port,timeout=30);conn.ehlo();conn.starttls(context=ssl.create_default_context());conn.ehlo();return conn

def send_mail(cfg,payload,op_id):
    if cfg.get("provider")=="outlook_stub": raise NotConfigured("Заглушка не отправляет почту")
    if cfg.get('provider')=='outlook':
        from . import outlook
        return outlook.send_mail(cfg,payload,op_id)
    msg=EmailMessage(); msg['From']=cfg['email']; msg['To']=payload['to']; msg['Subject']=payload['subject']
    if payload.get('in_reply_to'): msg['In-Reply-To']=payload['in_reply_to'];msg['References']=payload.get('references') or payload['in_reply_to']
    msg['Message-ID']=f'<executive-{op_id}@{cfg["email"].split("@")[-1]}>'
    msg.set_content(payload['body']+'\n\n— Подготовлено ИИ-помощником Executive, утверждено руководителем.')
    # Once DATA is attempted, all transport failures are ambiguous; never auto-retry.
    with smtp_connection(cfg) as conn:
        conn.login(cfg['email'],cfg['password'])
        try: conn.send_message(msg)
        except Exception as exc: raise DeliveryUnknown('SMTP: требуется ручная проверка доставки') from exc
    return {'message_id':msg['Message-ID'],'delivery':'accepted_by_smtp'}

def telegram_send(cfg,payload):
    import telebot
    from .telegram_text import message_chunks
    bot=telebot.TeleBot(cfg['token'],threaded=False)
    try:
        text=payload['text'];ids=[]
        for chunk in message_chunks(text):
            result=bot.send_message(payload['chat_id'],chunk+'\n\n🤖 ИИ-помощник Executive')
            ids.append(result.message_id)
        return {'message_id':ids[-1],'message_ids':ids}
    except Exception as exc: raise DeliveryUnknown('Telegram: требуется проверка доставки') from exc

def calendar_client(cfg):
    import caldav
    validate_endpoint(cfg['url'])
    client=caldav.DAVClient(url=cfg['url'],username=cfg['username'],password=cfg['password'],timeout=25)
    calendars=client.principal().calendars()
    chosen=next((c for c in calendars if str(c.url)==cfg.get('calendar_url') or c.name==cfg.get('calendar')),None)
    if chosen is None and len(calendars)==1: chosen=calendars[0]
    if chosen is None: raise NotConfigured('Выберите календарь из списка: '+', '.join(str(c.name) for c in calendars))
    return chosen

def calendar_write(cfg,payload,op_id):
    if cfg.get('provider')=='outlook':
        from . import outlook
        return outlook.calendar_write(cfg,payload,op_id)
    from icalendar import Calendar, Event
    cal=calendar_client(cfg)
    uid=payload.get('uid') or 'executive-'+op_id
    existing=None
    try:
        existing=cal.event_by_uid(uid)
        if existing and not payload.get('event_id'): return {'uid':uid,'delivery':'already_exists'}
    except __import__('caldav').lib.error.NotFoundError: pass
    doc=Calendar(); doc.add('prodid','-//Executive//RU'); doc.add('version','2.0')
    ev=Event(); ev.add('uid',uid); ev.add('summary',payload['title']); ev.add('dtstamp',datetime.now(timezone.utc))
    ev.add('dtstart',datetime.fromisoformat(payload['start'])); ev.add('dtend',datetime.fromisoformat(payload['end']))
    ev.add('description','Создано ИИ-помощником Executive после утверждения.'); doc.add_component(ev)
    try:
        if existing and payload.get('event_id'):
            component=existing.icalendar_component
            component['SUMMARY']=payload['title']
            component.pop('DTSTART',None);component.pop('DTEND',None)
            component.add('dtstart',datetime.fromisoformat(payload['start']));component.add('dtend',datetime.fromisoformat(payload['end']))
            existing.save()
        else: cal.save_event(doc.to_ical())
    except Exception as exc: raise DeliveryUnknown('CalDAV: проверьте событие по UID перед повтором') from exc
    return {'uid':uid,'delivery':'saved'}

def test_connection(kind,cfg):
    if kind=='calendar' and cfg.get('provider')=='local':
        return {'message':'Встроенный календарь Executive: события сохраняются в профиле. Внешней синхронизации нет.'}
    if kind=='email' and cfg.get('provider')=='outlook_stub':
        return {'delivery':'simulated','message':'Заглушка Outlook готова. Письма сохраняются в Executive; Microsoft не подключён.'}
    if cfg.get('provider')=='outlook':
        from .outlook import request
        identity=request(cfg,'GET','/me',params={'$select':'mail,userPrincipalName'})
        return {'message':'Microsoft Graph: вход подтверждён для '+(identity.get('mail') or identity.get('userPrincipalName',''))+'. Отправки не было.'}
    if kind=='avatar':
        if not cfg.get('api_key'): raise NotConfigured('Укажите API-ключ LiveAvatar')
        response=httpx.get('https://api.liveavatar.com/v1/avatars/public',headers={'X-API-KEY':cfg['api_key']},timeout=20)
        response.raise_for_status()
        body=response.json()
        if body.get('code') not in (100,1000) or not isinstance(body.get('data'),dict) or not isinstance(body['data'].get('results'),list):
            raise NotConfigured('LiveAvatar не подтвердил доступ к API')
        return {'message':'LiveAvatar API доступен. Сессия не запускалась; подключение аватара к конференции ещё не проверено.'}
    if kind=='speech':
        if cfg.get('provider')=='local':
            import os,importlib.util
            if not cfg.get('stt_model') or not os.path.isdir(cfg['stt_model']): raise NotConfigured('Каталог STT-модели не найден')
            if not all(os.path.isfile(os.path.join(cfg['stt_model'],name)) and os.path.getsize(os.path.join(cfg['stt_model'],name))>0 for name in ('model.bin','config.json','tokenizer.json')): raise NotConfigured('Загрузка STT-модели не завершена: нужны model.bin, config.json и tokenizer.json')
            if importlib.util.find_spec('faster_whisper') is None: raise NotConfigured('Не установлен faster-whisper')
            return {'message':'Локальная STT-модель и библиотека доступны; распознавание проверяется загрузкой аудио'}
        validate_endpoint(cfg.get('base_url',''))
        response=httpx.get(cfg['base_url'].rstrip('/')+'/models',headers=({'Authorization':'Bearer '+cfg['api_key']} if cfg.get('api_key') else {}),timeout=20);response.raise_for_status()
        return {'message':'API доступен; проверка STT — через импорт аудио, TTS — кнопкой прослушивания'}
    if kind=='llm':
        base=cfg.get('base_url','').rstrip('/'); validate_endpoint(base,cfg.get('provider')=='ollama')
        response=httpx.get(base+'/models',headers=({'Authorization':'Bearer '+cfg['api_key']} if cfg.get('api_key') else {}),timeout=20)
        response.raise_for_status(); return {'message':'API моделей доступен','models':[m['id'] for m in response.json().get('data',[])][:30]}
    if kind=='email':
        with imaplib.IMAP4_SSL(cfg['imap_host'],int(cfg.get('imap_port',993)),timeout=20) as conn: conn.login(cfg['email'],cfg['password']); conn.noop()
        with smtp_connection(cfg) as conn: conn.login(cfg['email'],cfg['password']); conn.noop()
        return {'message':'IMAP и SMTP: авторизация успешна; письмо не отправлялось'}
    if kind=='telegram':
        import telebot
        me=telebot.TeleBot(cfg['token']).get_me(); return {'message':'Бот @'+me.username+' доступен; сообщения не отправлялись'}
    if kind=='calendar':
        cal=calendar_client(cfg); return {'message':'Календарь доступен: '+str(cal.name)}
    if kind=='meetings':
        if cfg.get('provider')=='attendee':
            from .meetings_attendee import request
            result=request(cfg,'GET','/bots')
            if not isinstance(result,dict) or not isinstance(result.get('results'),list): raise NotConfigured('Attendee не подтвердил доступ к API')
            return {'message':'Attendee API доступен; бот не создавался, участие во встрече ещё не проверено'}
        if cfg.get('provider')=='recall':
            from .meetings_live import request
            request(cfg,'GET','/bot/?limit=1');return {'message':'Recall.ai API доступен; подключение к встрече не выполнялось'}
        from .config import settings
        if not settings().stt_model: raise NotConfigured('Живое подключение не реализовано. STT_MODEL не настроен; доступен импорт текста.')
        import faster_whisper
        return {'message':'Пакет STT установлен; загрузка модели проверяется при транскрибации. Живое подключение не реализовано.'}
    raise ValueError('Неизвестный адаптер')

def send_invite(cfg,payload,op_id):
    """Explicit SMTP iTIP invitation; separate, content-approved outbox operation."""
    from icalendar import Calendar,Event,vCalAddress
    method='CANCEL' if payload.get('method')=='CANCEL' else 'REQUEST'
    cal=Calendar();cal.add('prodid','-//Executive//RU');cal.add('version','2.0');cal.add('method',method)
    ev=Event();ev.add('uid',payload['uid']);ev.add('summary',payload['title'])
    ev.add('dtstart',datetime.fromisoformat(payload['start']));ev.add('dtend',datetime.fromisoformat(payload['end']))
    ev.add('dtstamp',datetime.now(timezone.utc));ev.add('sequence',int(datetime.now(timezone.utc).timestamp()))
    ev.add('organizer',vCalAddress('mailto:'+('executive@example.invalid' if cfg.get('provider')=='outlook_stub' else cfg['email'])))
    if method=='CANCEL': ev.add('status','CANCELLED')
    attendee=vCalAddress('mailto:'+payload['to']);attendee.params['RSVP']='TRUE';attendee.params['PARTSTAT']='NEEDS-ACTION';ev.add('attendee',attendee)
    ev.add('description','Встреча подготовлена ИИ-помощником Executive и утверждена руководителем.');cal.add_component(ev)
    if cfg.get('provider')=='outlook_stub':
        return {'delivery':'simulated','provider':'outlook_stub','to':payload['to'],'subject':payload['title'],'body':'Тестовое приглашение: '+payload['title'],'ics':cal.to_ical().decode(),'uid':payload['uid'],'message':'Приглашение сохранено локально. Во внешний сервис ничего не отправлено.'}
    msg=EmailMessage();msg['From']=cfg['email'];msg['To']=payload['to'];msg['Subject']=('Отмена приглашения: ' if method=='CANCEL' else 'Приглашение: ')+payload['title'];msg['Message-ID']=f'<executive-{op_id}@{cfg["email"].split("@")[-1]}>'
    msg.set_content(('Ваше приглашение отменено.\n' if method=='CANCEL' else '')+f'{payload["title"]}\n{payload["start"]} — {payload["end"]}\n\nПодготовлено ИИ-помощником Executive, утверждено руководителем.')
    msg.add_alternative(cal.to_ical().decode(),subtype='calendar',params={'method':method})
    if cfg.get('provider')=='outlook':
        import base64
        from .outlook import request
        request(cfg,'POST','/me/sendMail',content=base64.b64encode(msg.as_bytes()),mime=True)
        return {'delivery':'accepted_by_microsoft','uid':payload['uid'],'message_id':msg['Message-ID']}
    with smtp_connection(cfg) as conn:
        conn.login(cfg['email'],cfg['password'])
        try: conn.send_message(msg)
        except Exception as exc: raise DeliveryUnknown('SMTP-приглашение: проверьте доставку вручную') from exc
    return {'delivery':'accepted_by_smtp','uid':payload['uid'],'message_id':msg['Message-ID']}
