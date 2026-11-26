#!/usr/bin/env python3
"""Generate isolated loopback-only services; never replace existing secrets."""
import argparse,os,secrets,time
from pathlib import Path
from cryptography.fernet import Fernet
from dotenv import dotenv_values
p=argparse.ArgumentParser();p.add_argument('--database',action='store_true');args=p.parse_args()
root=Path.cwd().resolve();env=root/'.env'
if not env.exists():
    password=secrets.token_urlsafe(24);pg=secrets.token_urlsafe(32)
    env.write_text(f'ADMIN_USERNAME=admin\nADMIN_PASSWORD={password}\nENCRYPTION_KEY={Fernet.generate_key().decode()}\nMODE=DEMO\nSEED_DEMO_DATA=false\nDATABASE_URL=postgresql+psycopg://executive:{pg}@127.0.0.1:55432/executive\nEXTERNAL_ACTIONS_ENABLED=false\nSECURE_COOKIES=false\nLLM_EXTERNAL_DATA_CONSENT=false\n')
    env.chmod(0o600)
    (root/'data/private/pg-password').write_text(pg);(root/'data/private/pg-password').chmod(0o600)
    (root/'.local-access.txt').write_text(f'URL: http://127.0.0.1:8180\nЛогин: admin\nПароль: {password}\n');(root/'.local-access.txt').chmod(0o600)
if args.database:
    import psycopg
    cfg=dotenv_values(env)
    url=cfg['DATABASE_URL'].replace('postgresql+psycopg:','postgresql:').rsplit('/',1)[0]+'/postgres'
    for attempt in range(20):
        try:
            connection=psycopg.connect(url,autocommit=True)
            break
        except psycopg.OperationalError:
            if attempt==19: raise
            time.sleep(0.5)
    with connection as db:
        if not db.execute("SELECT 1 FROM pg_database WHERE datname='executive'").fetchone(): db.execute('CREATE DATABASE executive')
    print('Dedicated PostgreSQL database ready.');raise SystemExit
runtime=root/'runtime'
nginx=(root/'frontend/nginx.conf').read_text().replace('listen 80;','listen 127.0.0.1:8180;').replace('/usr/share/nginx/html',str(root/'frontend/dist')).replace('http://api:8000','http://127.0.0.1:18100')
(runtime/'nginx.conf').write_text(f'pid {runtime}/nginx.pid;\nerror_log {root}/logs/nginx-error.log;\nworker_processes 1;\nevents {{ worker_connections 256; }}\nhttp {{ include /etc/nginx/mime.types; default_type application/octet-stream; access_log {root}/logs/nginx-access.log; client_body_temp_path {runtime}/client; proxy_temp_path {runtime}/proxy; fastcgi_temp_path {runtime}/fastcgi; uwsgi_temp_path {runtime}/uwsgi; scgi_temp_path {runtime}/scgi;\n'+nginx+'\n}\n')
commands={
 'db':f'/usr/lib/postgresql/16/bin/postgres -D {root}/data/private/postgres -k {runtime} -h 127.0.0.1 -p 55432 -c shared_buffers=64MB -c max_connections=30',
 'api':f'{root}/.venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 18100 --workers 1',
 'worker':f'{root}/.venv/bin/python -m app.worker',
 'web':f'/usr/sbin/nginx -p {root}/ -c {runtime}/nginx.conf -g "daemon off;"'}
for name,command in commands.items():
    after='After=executive-db.service\nRequires=executive-db.service\n' if name in ('api','worker') else ''
    (root/f'units/executive-{name}.service').write_text(f'[Unit]\nDescription=Executive {name}\n{after}\n[Service]\nType=simple\nWorkingDirectory={root}\nEnvironment=PYTHONPATH={root}/backend\nEnvironment=TMPDIR={root}/tmp\nExecStart={command}\nRestart=on-failure\nRestartSec=5\nUMask=0077\nNoNewPrivileges=true\nStandardOutput=append:{root}/logs/{name}.log\nStandardError=append:{root}/logs/{name}.log\n\n[Install]\nWantedBy=default.target\n')
print('Private configuration and four isolated user services ready.')
