"""Personal Outlook via delegated Microsoft Graph; never retry a submitted write."""
import time
from datetime import datetime, timezone, timedelta
from urllib.parse import quote, urlparse
import httpx
from sqlalchemy import select
from .models import Integration, CalendarEvent
from .security import encrypt, decrypt
from .integrations import NotConfigured, DeliveryUnknown

AUTH='https://login.microsoftonline.com/consumers/oauth2/v2.0/'
GRAPH='https://graph.microsoft.com/v1.0'
SCOPES='offline_access User.Read Mail.Read Mail.Send Calendars.ReadWrite'


def row_for(db,pid):
    row=db.scalar(select(Integration).where(Integration.profile_id==pid,Integration.kind=='outlook'))
    if not row or not row.config.get('client_id'): raise NotConfigured('Сохраните Client ID собственного приложения Microsoft для личных аккаунтов')
    return row


def oauth_request(path,data):
    response=httpx.post(AUTH+path,data=data,timeout=25)
    # Never include provider descriptions, tokens or request URLs in user-visible errors.
    try: body=response.json()
    except ValueError: raise NotConfigured('Microsoft вернул некорректный ответ') from None
    return response.status_code,body


def start_login(db,pid):
    row=row_for(db,pid);secrets=decrypt(row.encrypted_secrets)
    if secrets.get('pending',{}).get('expires_at',0)>time.time():
        raise ValueError('Предыдущий код ещё действует. Завершите вход или дождитесь его истечения.')
    status,body=oauth_request('devicecode',{'client_id':row.config['client_id'],'scope':SCOPES})
    if status!=200: raise NotConfigured('Microsoft не разрешил вход. Проверьте Client ID и public client flows приложения.')
    verification=body['verification_uri']
    parsed=urlparse(verification)
    if parsed.scheme!='https' or parsed.hostname not in ('microsoft.com','www.microsoft.com','login.microsoftonline.com'):
        raise NotConfigured('Неожиданный адрес входа Microsoft')
    interval=max(5,int(body.get('interval',5)))
    secrets['pending']={'device_code':body['device_code'],'expires_at':time.time()+int(body['expires_in']),'interval':interval,'next_poll':time.time()+interval}
    row.encrypted_secrets=encrypt(secrets);db.commit()
    return {'user_code':body['user_code'],'verification_uri':verification,'expires_in':body['expires_in'],'interval':interval}


def token_values(body,old):
    required={'user.read','mail.read','mail.send','calendars.readwrite'}
    granted={v.casefold().removeprefix('https://graph.microsoft.com/') for v in body.get('scope','').split()}
    if not required<=granted or not body.get('access_token') or not (body.get('refresh_token') or old.get('refresh_token')):
        raise NotConfigured('Microsoft не выдал все необходимые разрешения; подключение не завершено')
    return {'access_token':body['access_token'],'refresh_token':body.get('refresh_token') or old['refresh_token'],'expires_at':time.time()+int(body['expires_in'])}


def poll_login(db,pid):
    row=row_for(db,pid);secrets=decrypt(row.encrypted_secrets);pending=secrets.get('pending',{})
    if pending.get('expires_at',0)<=time.time():
        secrets.pop('pending',None);row.encrypted_secrets=encrypt(secrets);db.commit()
        return {'status':'expired'}
    if pending['next_poll']>time.time(): return {'status':'pending','interval':pending['interval']}
    pending['next_poll']=time.time()+pending['interval'];row.encrypted_secrets=encrypt(secrets);db.commit()
    status,body=oauth_request('token',{'client_id':row.config['client_id'],'grant_type':'urn:ietf:params:oauth:grant-type:device_code','device_code':pending['device_code']})
    if status==200:
        tokens=token_values(body,{})
        identity=request(tokens,'GET','/me',params={'$select':'mail,userPrincipalName'})
        row.config={**row.config,'email':identity.get('mail') or identity.get('userPrincipalName','')}
        row.encrypted_secrets=encrypt(tokens);row.status='connected';db.commit()
        return {'status':'connected','email':row.config['email']}
    error=body.get('error')
    if error in ('authorization_pending','slow_down'):
        if error=='slow_down':
            pending['interval']+=5;pending['next_poll']=time.time()+pending['interval']
            row.encrypted_secrets=encrypt(secrets);db.commit()
        return {'status':'pending','interval':pending['interval']}
    secrets.pop('pending',None);row.encrypted_secrets=encrypt(secrets);db.commit()
    return {'status':'denied' if error=='authorization_declined' else 'expired'}


def credentials(pid):
    # Independent transaction keeps rotated credentials durable even if a business
    # operation subsequently fails and rolls back. Tokens never enter API responses.
    from .db import SessionLocal
    with SessionLocal() as db:
        row=row_for(db,pid);secrets=decrypt(row.encrypted_secrets)
        if not secrets.get('refresh_token'): raise NotConfigured('Завершите вход в Microsoft в настройках Outlook')
        if secrets.get('expires_at',0)<time.time()+90:
            status,body=oauth_request('token',{'client_id':row.config['client_id'],'grant_type':'refresh_token','refresh_token':secrets['refresh_token'],'scope':SCOPES})
            if status!=200: raise NotConfigured('Вход Microsoft истёк или отозван. Подключите Outlook заново.')
            secrets={**secrets,**token_values(body,secrets)};row.encrypted_secrets=encrypt(secrets);db.commit()
        return {'provider':'outlook','email':row.config.get('email',''),'access_token':secrets['access_token']}


def request(cfg,method,path,**kwargs):
    if not path.startswith('/me') or path.startswith('//') or '://' in path: raise ValueError('Недопустимый путь Graph')
    write=method not in ('GET','HEAD')
    headers={'Authorization':'Bearer '+cfg['access_token'],'Prefer':'outlook.timezone="UTC", IdType="ImmutableId", outlook.body-content-type="text"'}
    if kwargs.pop('mime',False): headers['Content-Type']='text/plain'
    try:
        response=httpx.request(method,GRAPH+path,headers=headers,timeout=30,follow_redirects=False,**kwargs)
    except httpx.TransportError:
        if write: raise DeliveryUnknown('Outlook: запрос мог быть принят. Проверьте отправленные письма или календарь; автоматического повтора нет.') from None
        raise NotConfigured('Outlook временно недоступен') from None
    if response.status_code>=500 or response.status_code==408:
        if write: raise DeliveryUnknown('Outlook: результат операции неизвестен. Требуется ручная проверка.')
    if not 200<=response.status_code<300: raise NotConfigured(f'Outlook отклонил запрос (HTTP {response.status_code}); проверьте подключение и разрешения')
    if not response.content: return {}
    try: return response.json()
    except ValueError:
        if write: raise DeliveryUnknown('Outlook принял запрос, но ответ не удалось прочитать') from None
        raise NotConfigured('Outlook вернул некорректный ответ') from None


def fetch_mail(cfg):
    from bs4 import BeautifulSoup
    data=request(cfg,'GET','/me/mailFolders/inbox/messages',params={'$top':100,'$orderby':'receivedDateTime desc','$select':'id,internetMessageId,conversationId,from,subject,body,receivedDateTime'})
    result=[]
    for item in data.get('value',[]):
        body=item.get('body',{});text=body.get('content','')
        if body.get('contentType','').lower()=='html': text=BeautifulSoup(text,'html.parser').get_text(' ',strip=True)
        result.append({'message_id':item.get('internetMessageId') or item['id'],'thread_id':item.get('conversationId',''),'sender':item.get('from',{}).get('emailAddress',{}).get('address',''),'subject':item.get('subject',''),'body':text[:100000],'received_at':item['receivedDateTime']})
    return result


def send_mail(cfg,payload,op_id):
    message={'subject':payload['subject'],'body':{'contentType':'Text','content':payload['body']+'\n\n— Подготовлено ИИ-помощником Executive, утверждено руководителем.'},'toRecipients':[{'emailAddress':{'address':payload['to']}}],'internetMessageHeaders':[{'name':'x-executive-operation','value':op_id}]}
    request(cfg,'POST','/me/sendMail',json={'message':message,'saveToSentItems':True})
    return {'delivery':'accepted_by_microsoft','operation_id':op_id,'message':'Microsoft принял запрос; получение адресатом ещё не подтверждено.'}


def calendar_write(cfg,payload,op_id):
    uid=payload.get('uid','')
    if payload.get('event_id') and not uid.startswith('graph:'): raise NotConfigured('Событие создано другим адаптером. Сначала синхронизируйте Outlook.')
    def utc(value): return datetime.fromisoformat(value.replace('Z','+00:00')).astimezone(timezone.utc).replace(tzinfo=None).isoformat()
    data={'subject':payload['title'],'start':{'dateTime':utc(payload['start']),'timeZone':'UTC'},'end':{'dateTime':utc(payload['end']),'timeZone':'UTC'},'attendees':[{'emailAddress':{'address':x},'type':'required'} for x in payload.get('attendees',[])]}
    if payload.get('event_id'):
        remote=request(cfg,'GET','/me/events/'+quote(uid[6:],safe=''),params={'$select':'attendees'})
        approved={v.casefold() for v in payload.get('attendees',[])+payload.get('cancelled_attendees',[])}
        actual={v.get('emailAddress',{}).get('address','').casefold() for v in remote.get('attendees',[])}
        if not actual<=approved: raise NotConfigured('Участники Outlook изменились после подготовки. Синхронизируйте календарь и утвердите изменение заново.')
        result=request(cfg,'PATCH','/me/events/'+quote(uid[6:],safe=''),json=data)
    else:
        data.update(transactionId=op_id,body={'contentType':'Text','content':'Создано ИИ-помощником Executive после утверждения руководителем.'})
        result=request(cfg,'POST','/me/events',json=data)
    event_id=result.get('id') or (uid[6:] if payload.get('event_id') else None)
    if not event_id: raise DeliveryUnknown('Outlook не вернул ID созданного события; проверьте календарь вручную')
    return {'uid':'graph:'+event_id,'delivery':'saved','invitations_sent':True}


def sync_calendar(db,pid,cfg):
    start=datetime.now(timezone.utc)-timedelta(days=7);end=start+timedelta(days=45)
    path='/me/calendarView';params={'startDateTime':start.isoformat(),'endDateTime':end.isoformat(),'$top':100}
    items=[]
    for _ in range(100):
        data=request(cfg,'GET',path,params=params);items.extend(data.get('value',[]))
        link=data.get('@odata.nextLink')
        if not link: break
        if not link.startswith(GRAPH+'/me/calendarView?'): raise NotConfigured('Неожиданный адрес следующей страницы Outlook')
        path=link[len(GRAPH):];params=None
    else: raise NotConfigured('Календарь слишком большой; синхронизация не завершена')
    seen=set()
    for item in items:
        uid='graph:'+item['id'];seen.add(uid)
        row=db.scalar(select(CalendarEvent).where(CalendarEvent.profile_id==pid,CalendarEvent.uid==uid))
        if not row: row=CalendarEvent(profile_id=pid,uid=uid);db.add(row)
        row.title=item.get('subject','Встреча')
        for field in ('start','end'):
            value=datetime.fromisoformat(item[field]['dateTime'].replace('Z','+00:00'))
            setattr(row,field,(value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value).isoformat())
        row.attendees=[x['emailAddress']['address'] for x in item.get('attendees',[])]
        row.status='removed' if item.get('isCancelled') else 'synced'
    for old in db.scalars(select(CalendarEvent).where(CalendarEvent.profile_id==pid,CalendarEvent.status=='synced')):
        if old.uid.startswith('graph:') and start<=datetime.fromisoformat(old.start)<=end and old.uid not in seen: old.status='removed'
    db.commit();return {'imported':len(items)}
