"""Read-only preflight; does not contact providers or expose credentials."""
from sqlalchemy import select
from .models import Integration
from .config import settings

def report(db,profile):
    cfg=settings();rows={r.kind:r for r in db.scalars(select(Integration).where(Integration.profile_id==profile.id))}
    checks=[]
    for kind,title in [('llm','Модель'),('telegram','Telegram'),('email','Почта'),('calendar','Календарь'),('meetings','Живые встречи'),('speech','Речь')]:
        row=rows.get(kind)
        if kind=='email' and row and row.config.get('provider')=='outlook_stub':
            checks.append({'title':title,'status':'optional','detail':'Заглушка Outlook: только локальные тестовые письма. Реальная почта не подключена.'});continue
        checks.append({'title':title,'status':'ready' if row and row.status=='connected' else 'required','detail':'Подключение проверено: '+str(row.checked_at) if row and row.status=='connected' else 'Сохраните настройки и нажмите «Проверить»'})
    checks.extend([{'title':'Внешние действия','status':'ready' if cfg.external_actions_enabled else 'required','detail':'Разрешены' if cfg.external_actions_enabled else 'Выключены в конфигурации сервера'},
                   {'title':'HTTPS / secure cookie','status':'ready' if cfg.public_base_url.startswith('https://') and cfg.secure_cookies else 'required','detail':'Для серверного LIVE нужны PUBLIC_BASE_URL=https://… и SECURE_COOKIES=true'},
                   {'title':'STT','status':'ready' if cfg.stt_model else 'optional','detail':'Локальная модель задана' if cfg.stt_model else 'Выберите локальный STT или подключение через настройки речи'}])
    return {'mode':cfg.mode,'checks':checks,'note':'Проверка конфигурации, не доказательство доставки. После подключения выполните сквозной сценарий в тестовых аккаунтах.'}
