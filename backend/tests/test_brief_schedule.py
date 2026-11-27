from datetime import datetime as RealDatetime
from sqlalchemy import select
from app.db import SessionLocal
from app.models import Profile,Integration,Action
from app import worker


def test_schedule_uses_profile_minute_weekends_and_never_retries_unknown(ctx,monkeypatch):
    c,b,_,profiles=ctx;pid=profiles[0]['id']
    class Clock(RealDatetime):
        minute=11
        @classmethod
        def now(cls,tz=None):
            # Saturday in the leader's timezone, not the machine timezone.
            return RealDatetime(2026,11,28,9,cls.minute,tzinfo=tz)
    monkeypatch.setattr(worker,'datetime',Clock)
    monkeypatch.setattr(worker,'drain',lambda *a:None)
    with SessionLocal() as db:
        p=db.get(Profile,pid);p.preferences={**p.preferences,'morning_brief':True,'brief_hour':9,'brief_minute':12,'brief_weekends':False}
        db.add(Integration(profile_id=pid,kind='telegram',config={'manager_id':'123'}));db.commit()
    worker.tick()
    def briefs(db):return db.scalars(select(Action).where(Action.profile_id==pid,Action.reason=='Сводка по включённому расписанию')).all()
    with SessionLocal() as db:
        assert not briefs(db)
        p=db.get(Profile,pid);p.preferences={**p.preferences,'brief_weekends':True};db.commit()
    worker.tick()
    with SessionLocal() as db: assert not briefs(db)
    Clock.minute=12;worker.tick()
    with SessionLocal() as db:
        rows=briefs(db);assert len(rows)==1 and rows[0].status=='queued';rows[0].status='unknown';db.commit()
    Clock.minute=13;worker.tick()
    with SessionLocal() as db: assert len(briefs(db))==1 and briefs(db)[0].status=='unknown'


def test_schedule_rejects_invalid_minute(ctx):
    c,b,_,_=ctx
    for value in (-1,60,'12',True):
        assert c.patch(b+'/profile',json={'name':'Test','preferences':{'brief_minute':value}}).status_code==422
