#!/usr/bin/env python3
"""Pin Telegram to the existing isolated LIVE database; no secrets are printed.
Run from the deployed repository with its venv. Does not create accounts or data.
"""
import argparse,os,shutil,subprocess
from datetime import datetime,timezone
from pathlib import Path
from dotenv import dotenv_values,set_key

parser=argparse.ArgumentParser()
parser.add_argument('--env',default='data/private/live-trial.env')
args=parser.parse_args()
root=Path.cwd().resolve();live_env=(root/args.env).resolve();demo_env=root/'.env'
live=dotenv_values(live_env);demo=dotenv_values(demo_env)
if live.get('MODE')!='LIVE' or live.get('EXTERNAL_ACTIONS_ENABLED','').lower()!='true':
    raise SystemExit('LIVE environment must explicitly enable LIVE and external actions.')
if demo.get('MODE')!='DEMO' or not live.get('DATABASE_URL') or live['DATABASE_URL']==demo.get('DATABASE_URL'):
    raise SystemExit('LIVE and DEMO must use separate databases.')
if live.get('DEMO_NOW') or live.get('PUBLIC_DEMO','').lower()=='true':
    raise SystemExit('LIVE cannot use demo clocks or a public demo profile.')
if any(c in str(root)+str(live_env) for c in '\n\r%"') or ' ' in str(root):
    raise SystemExit('Deploy to a simple absolute path without spaces.')
if not (root/'frontend/dist/index.html').is_file(): raise SystemExit('Build frontend first.')
unit_dir=Path.home()/'.config/systemd/user';unit_dir.mkdir(parents=True,exist_ok=True)
(root/'logs').mkdir(exist_ok=True)
commands={'api':f'{root}/.venv/bin/uvicorn app.web:app --host 127.0.0.1 --port 18120 --workers 1',
          'worker':f'{root}/.venv/bin/python -m app.worker'}
for name,command in commands.items():
    unit=unit_dir/f'executive-live-{name}.service'
    unit.write_text(f'''[Unit]
Description=Executive LIVE {name}
After=network-online.target

[Service]
Type=simple
WorkingDirectory={root}
Environment=PYTHONPATH={root}/backend
EnvironmentFile={live_env}
ExecStart={command}
Restart=on-failure
RestartSec=5
UMask=0077
NoNewPrivileges=true
StandardOutput=append:{root}/logs/live-{name}.log
StandardError=append:{root}/logs/live-{name}.log

[Install]
WantedBy=default.target
''')
    unit.chmod(0o600)
# Keep a private backup before changing the DEMO outbound gate.
backup=root/'data/private'/('demo-env-before-live-'+datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ'))
shutil.copyfile(demo_env,backup);backup.chmod(0o600)
set_key(str(demo_env),'EXTERNAL_ACTIONS_ENABLED','false');demo_env.chmod(0o600);live_env.chmod(0o600)
def ctl(*args,check=True): return subprocess.run(['systemctl','--user',*args],check=check)
# Stop the former owner before starting the permanent LIVE poller.
ctl('restart','executive-worker.service')
ctl('stop','executive-live-trial-api.service',check=False)
ctl('daemon-reload')
ctl('enable','executive-live-api.service','executive-live-worker.service')
ctl('restart','executive-live-api.service','executive-live-worker.service')
ctl('restart','executive-api.service')
ctl('is-active','executive-live-api.service','executive-live-worker.service','executive-worker.service')
print('LIVE: loopback 18120; permanent Telegram worker. DEMO: external actions disabled.')
