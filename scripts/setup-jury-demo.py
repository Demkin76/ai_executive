#!/usr/bin/env python3
"""Create an isolated native-server jury instance from an organizer profile.

Run once from the existing deployment root. No source DB changes. Credentials
are generated privately; only an explicit table/field allowlist is copied.
"""
import argparse, json, os, secrets, shutil, sys, subprocess
from pathlib import Path
from datetime import datetime
import psycopg
from psycopg import sql
from cryptography.fernet import Fernet
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session as DBSession
from sqlalchemy.engine import make_url

root=Path.cwd().resolve()
sys.path.insert(0,str(root/'backend'))
from app.db import SessionLocal
from app.models import User,Profile,Employee,Email,Task,TaskSource,CalendarEvent,Meeting,KnowledgeSource,Memory,Usage
from app.security import hash_password
from app.services import serialize,scan_risks
from app.config import settings

p=argparse.ArgumentParser();p.add_argument('--domain',required=True);args=p.parse_args()
if not all(c.isalnum() or c in '.-' for c in args.domain): raise SystemExit('Invalid hostname')
target=root/'jury'
if target.exists(): raise SystemExit('jury already exists; refusing to overwrite data or credentials')
cfg=settings();source_url=make_url(cfg.database_url)
if source_url.drivername!='postgresql+psycopg': raise SystemExit('Native PostgreSQL deployment required')
with SessionLocal() as db:
    candidates=[p for p in db.scalars(select(Profile)) if p.preferences.get('dataset_sha256')]
    if len(candidates)!=1: raise SystemExit('Expected exactly one organizer profile')
    profile=candidates[0];pid=profile.id
    tables={model:[serialize(r) for r in db.scalars(select(model).where(model.profile_id==pid))] for model in (Employee,Email,Meeting,Task,TaskSource,CalendarEvent,KnowledgeSource,Memory,Usage)}
    profile_data={k:getattr(profile,k) for k in ('id','name','role','department','timezone')}
    profile_data['preferences']={k:v for k,v in profile.preferences.items() if k in ('dataset_label','dataset_sha256')}
for e in tables[Employee]: e.update(telegram_id=None,invite_hash=None,invite_expires=None)
for t in tables[Task]: t['created_by']='Руководитель · материалы задачи'

db_password=secrets.token_urlsafe(32);login_password=secrets.token_urlsafe(24)
target_url=source_url.set(username='executive_jury',password=db_password,database='executive_jury')
admin_url=source_url.set(drivername='postgresql',database='postgres').render_as_string(hide_password=False)
with psycopg.connect(admin_url,autocommit=True) as pg:
    if pg.execute("SELECT 1 FROM pg_roles WHERE rolname='executive_jury'").fetchone() or pg.execute("SELECT 1 FROM pg_database WHERE datname='executive_jury'").fetchone():
        raise SystemExit('Jury database/role exists; refusing to overwrite')
    pg.execute(sql.SQL('CREATE ROLE executive_jury LOGIN PASSWORD {}').format(sql.Literal(db_password)))
    pg.execute('CREATE DATABASE executive_jury OWNER executive_jury')
target.mkdir(mode=0o700)
for name in ('runtime','logs','tmp','data/private','frontend/dist'): (target/name).mkdir(parents=True,exist_ok=True)
env=f'''ADMIN_USERNAME=jury
ADMIN_PASSWORD={login_password}
ENCRYPTION_KEY={Fernet.generate_key().decode()}
DATABASE_URL={target_url.render_as_string(hide_password=False)}
MODE=DEMO
PUBLIC_DEMO=true
DEMO_NOW=2026-12-19T12:00:00+03:00
SEED_DEMO_DATA=false
EXTERNAL_ACTIONS_ENABLED=false
SECURE_COOKIES=true
LLM_EXTERNAL_DATA_CONSENT=false
MEETING_EXTERNAL_DATA_CONSENT=false
SPEECH_EXTERNAL_DATA_CONSENT=false
PAID_MEETINGS_ENABLED=false
PUBLIC_BASE_URL=https://{args.domain}
'''
(target/'.env').write_text(env);(target/'.env').chmod(0o600)
(target/'.local-access.txt').write_text(f'URL: https://{args.domain}\nЛогин: jury\nПароль: {login_password}\nИзолированный DEMO, общие данные посетителей; без внешних отправок.\n')
(target/'.local-access.txt').chmod(0o600)
engine=create_engine(target_url)
# New databases must actually apply migrations, never stamp an unverified schema.
subprocess.run([str(root/'.venv/bin/python'),'-c',
    'import sys; from alembic.config import Config; from alembic import command; '
    'c=Config(sys.argv[1]); c.set_main_option("script_location",sys.argv[2]); command.upgrade(c,"head")',
    str(root/'backend/alembic.ini'),str(root/'backend/migrations')],
    cwd=target,env={**os.environ,'PYTHONPATH':str(root/'backend'),
                   'DATABASE_URL':target_url.render_as_string(hide_password=False)},check=True)
cfg.public_demo=True;cfg.external_actions_enabled=False;cfg.demo_now=datetime.fromisoformat('2026-12-19T12:00:00+03:00')
with DBSession(engine) as db:
    user=User(username='jury',password_hash=hash_password(login_password));db.add(user);db.flush()
    db.add(Profile(owner_id=user.id,**profile_data));db.flush()
    for model,rows in tables.items():
        for row in rows: db.add(model(**row))
        db.flush()
    scan_risks(db,pid);db.commit()
shutil.copytree(root/'frontend/dist',target/'frontend/dist',dirs_exist_ok=True)
runtime=target/'runtime'
nginx=(root/'frontend/nginx.conf').read_text().replace('listen 80;','listen 127.0.0.1:8181;').replace('/usr/share/nginx/html',str(target/'frontend/dist')).replace('http://api:8000','http://127.0.0.1:18110').replace('proxy_set_header X-Forwarded-Proto $scheme;','proxy_set_header X-Forwarded-Proto $http_x_forwarded_proto;\n        proxy_set_header X-Forwarded-For $http_x_forwarded_for;')
(runtime/'nginx.conf').write_text(f'pid {runtime}/nginx.pid;\nerror_log {target}/logs/nginx-error.log;\nworker_processes 1;\nevents {{ worker_connections 256; }}\nhttp {{ include /etc/nginx/mime.types; default_type application/octet-stream; access_log {target}/logs/nginx-access.log; client_body_temp_path {runtime}/client; proxy_temp_path {runtime}/proxy; fastcgi_temp_path {runtime}/fastcgi; uwsgi_temp_path {runtime}/uwsgi; scgi_temp_path {runtime}/scgi;\n'+nginx+'\n}\n')
unitdir=Path.home()/'.config/systemd/user';unitdir.mkdir(parents=True,exist_ok=True)
commands={'api':f'{root}/.venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 18110 --workers 1','web':f'/usr/sbin/nginx -p {target}/ -c {runtime}/nginx.conf -g "daemon off;"'}
for name,command in commands.items():
    (unitdir/f'executive-jury-{name}.service').write_text(f'[Unit]\nDescription=Executive jury {name}\nAfter=executive-db.service\nRequires=executive-db.service\n\n[Service]\nType=simple\nWorkingDirectory={target}\nEnvironment=PYTHONPATH={root}/backend\nEnvironment=TMPDIR={target}/tmp\nExecStart={command}\nRestart=on-failure\nRestartSec=5\nUMask=0077\nNoNewPrivileges=true\nMemoryMax=512M\nStandardOutput=append:{target}/logs/{name}.log\nStandardError=append:{target}/logs/{name}.log\n\n[Install]\nWantedBy=default.target\n')
print(json.dumps({'profile_id':pid,'counts':{m.__tablename__:len(rows) for m,rows in tables.items()},'credentials':str(target/'.local-access.txt')},ensure_ascii=False))
