"""Explicit reset with a private backup; refuses LIVE."""
import argparse,json,os
from pathlib import Path
from datetime import datetime,timezone
from app.config import settings
from app.db import SessionLocal,Base
from app.models import *
from app.seed import seed
from sqlalchemy import select,delete
parser=argparse.ArgumentParser();parser.add_argument('--confirm-reset',action='store_true');args=parser.parse_args()
if settings().mode!='DEMO': raise SystemExit('Сброс запрещён вне DEMO')
if not args.confirm_reset: raise SystemExit('Для сброса DEMO с резервной копией добавьте --confirm-reset. Остановите API и worker перед запуском.')
with SessionLocal() as db:
    tables=Base.metadata.sorted_tables
    backup={t.name:[dict(row._mapping) for row in db.execute(select(t))] for t in tables}
    path=Path('data/private')/('backup-'+datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S')+'.json')
    path.write_text(json.dumps(backup,ensure_ascii=False,indent=2));path.chmod(0o600)
    for t in reversed(tables): db.execute(delete(t))
    db.commit();seed(db)
    print('DEMO восстановлен. Резервная копия:',path)
