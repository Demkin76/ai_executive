#!/usr/bin/env python3
"""Read-only deployment checks. Run inside the API container or activated venv."""
import json,sys,os
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'backend'))
from app.config import settings
from app.db import engine
from sqlalchemy import text
from cryptography.fernet import Fernet
cfg=settings();checks=[]
def check(name,ok,detail):checks.append({'check':name,'ok':bool(ok),'detail':detail})
check('admin_password',len(cfg.admin_password)>=12,'Минимум 12 символов; значение не выводится')
try:Fernet(cfg.encryption_key.encode());valid=True
except Exception:valid=False
check('encryption_key',valid,'Валидный Fernet-ключ; значение не выводится')
try:
    with engine.connect() as db:
        db.execute(text('select 1'));revision=db.execute(text('select version_num from alembic_version')).scalar()
    check('database',True,'Доступна; миграция '+str(revision));check('schema',revision=='003','Ожидается 003')
except Exception as exc:check('database',False,type(exc).__name__)
check('mode',cfg.mode in ('DEMO','LIVE'),'Режим '+cfg.mode)
if cfg.mode=='LIVE':
    check('tls',cfg.secure_cookies and cfg.public_base_url.startswith('https://'),'Для LIVE нужны HTTPS URL и secure cookie')
    check('postgres',cfg.database_url.startswith('postgresql'),'Серверная рекомендуемая БД — PostgreSQL')
print(json.dumps({'checks':checks,'ready':all(c['ok'] for c in checks)},ensure_ascii=False,indent=2))
sys.exit(0 if all(c['ok'] for c in checks) else 1)
