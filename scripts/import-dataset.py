#!/usr/bin/env python3
"""Import privately downloaded organizer material into a separate profile, atomically."""
import argparse,json,sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'backend'))
from sqlalchemy import select
from app.db import SessionLocal
from app.models import User
from app.config import settings
from app.dataset import import_dataset
from app.seed import seed
p=argparse.ArgumentParser();p.add_argument('directory');p.add_argument('--meetings');p.add_argument('--profile-id',help='Import into an existing owned profile, preserving integrations and permissions');p.add_argument('--report',required=True);args=p.parse_args()
with SessionLocal() as db:
    seed(db)
    user=db.scalar(select(User).where(User.username==settings().admin_username))
    profile,report=import_dataset(db,user.id,args.directory,args.meetings,profile_id=args.profile_id)
    db.commit()
path=Path(args.report);path.parent.mkdir(parents=True,exist_ok=True);path.write_text(json.dumps(report,ensure_ascii=False,indent=2));path.chmod(0o600)
print(json.dumps(report,ensure_ascii=False))
