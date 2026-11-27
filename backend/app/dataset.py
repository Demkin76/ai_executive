"""Import the organizer's CSV/ICS bundle without exposing evaluation labels to the agent."""
import csv
import hashlib
import json
from datetime import datetime, time, timezone
from pathlib import Path
from zoneinfo import ZoneInfo
from icalendar import Calendar
from sqlalchemy import select
from .models import Profile, Employee, Email, Task, TaskSource, KnowledgeSource, Memory, Audit
from .models import CalendarEvent


def sha(raw): return hashlib.sha256(raw).hexdigest()


def import_dataset(db, owner_id, directory, meetings=None, zone='Europe/Moscow', profile_id=None):
    directory=Path(directory)
    files={name:(directory/name).read_bytes() for name in ('org_structure.csv','inbox.csv','tasks.csv','calendar.ics','leader_profile.md')}
    source_key=sha(b''.join(name.encode()+files[name] for name in sorted(files)))
    target=None
    if profile_id:
        target=db.scalar(select(Profile).where(Profile.id==profile_id,Profile.owner_id==owner_id))
        if not target: raise ValueError('Профиль не принадлежит указанному владельцу')
        previous=target.preferences.get('dataset_sha256')
        if previous==source_key: return target, {'already_imported':True,'profile_id':target.id}
        if previous: raise ValueError('В профиле уже есть другой набор организатора')
    for existing in ([] if target else db.scalars(select(Profile).where(Profile.owner_id==owner_id))):
        if existing.preferences.get('dataset_sha256')==source_key:
            return existing, {'already_imported':True,'profile_id':existing.id}
    def rows(name): return list(csv.DictReader(files[name].decode('utf-8-sig').splitlines(keepends=True)))
    org=rows('org_structure.csv'); inbox=rows('inbox.csv'); tasks=rows('tasks.csv')
    leader=next(p for p in org if p['role_for_leader']=='руководитель')
    tz=ZoneInfo(zone)
    def local(value):
        dt=datetime.fromisoformat(value)
        return (dt if dt.tzinfo else dt.replace(tzinfo=tz)).isoformat()
    # The organization defines identities independently from the evaluation labels.
    address_by_name={p['name']:p['id']+'@company.example' for p in org}
    for mail in inbox:
        if mail['from_name'] in address_by_name: address_by_name[mail['from_name']]=mail['from_email']
    preferences={'dataset_sha256':source_key,'dataset_label':'Данные организатора · письма синтетические',
                 'communication_style':'Кратко, по делу, с конкретным следующим шагом и сроком.',
                 'approval_senders':[address_by_name[p['name']] for p in org if p['role_for_leader']=='руководитель руководителя'],
                 'morning_brief':False,'auto_reminders':False,'mail_sync':False}
    if target:
        # Preserve live opt-ins and identity; import source dates in their original timezone.
        target.preferences={**preferences,**target.preferences,'dataset_sha256':source_key,'dataset_label':preferences['dataset_label'],'approval_senders':list(dict.fromkeys(preferences['approval_senders']+target.preferences.get('approval_senders',[])))}
    profile=target or Profile(owner_id=owner_id,name=leader['name']+' · материалы задачи',role=leader['position'],department='Данные организатора',timezone=zone,preferences=preferences)
    db.add(profile);db.flush();pid=profile.id
    employees={}
    for row in org:
        employee=Employee(profile_id=pid,name=row['name'],email=address_by_name[row['name']]);db.add(employee);db.flush();employees[row['name']]=employee
    def knowledge(title,text):
        db.add(KnowledgeSource(profile_id=pid,title=title,text=text,content_hash=sha(text.encode())))
    knowledge('Оргструктура организатора',files['org_structure.csv'].decode('utf-8-sig'))
    for section in files['leader_profile.md'].decode('utf-8-sig').split('\n## '):
        db.add(Memory(profile_id=pid,text=section.strip(),source='Профиль из материалов организатора',kind='preference'))
    for row in inbox:
        db.add(Email(profile_id=pid,message_id='organizer:'+source_key[:16]+':'+row['id'],sender=row['from_email'],subject=row['subject'],body=row['body'],received_at=local(row['received']),category='decision',status='new',summary='',explanation='Импортировано из набора организатора. Анализ ещё не выполнен.',confidence=0))
    warnings=[]
    for row in tasks:
        due=local(row['due']+'T18:00:00')
        status={'новая':'planned','в работе':'in_progress','просрочена':'overdue'}.get(row['status'],'clarification')
        if status=='overdue' and datetime.fromisoformat(due)>datetime.now(timezone.utc):
            warnings.append({'id':row['id'],'issue':'source_overdue_before_due_date','due':row['due']});status='in_progress'
        source='organizer:'+row['id']
        description='Исходный статус: '+row['status']+'. Источник: '+row['source']+'. Дата сохранена без сдвига.'
        task=Task(profile_id=pid,title=row['task'],employee_id=employees[row['owner']].id if row['owner'] in employees else None,due_at=due,status=status,source_id=source,description=description,dedupe_key=sha((source_key+row['id']).encode()))
        db.add(task);db.flush();db.add(TaskSource(profile_id=pid,task_id=task.id,source_id=source,evidence=json.dumps(row,ensure_ascii=False)))
    events=0
    for event in Calendar.from_ical(files['calendar.ics']).walk('VEVENT'):
        def instant(key):
            value=event.decoded(key)
            if not isinstance(value,datetime): value=datetime.combine(value,time.min)
            return (value if value.tzinfo else value.replace(tzinfo=tz)).isoformat()
        attendees=event.get('ATTENDEE',[])
        if not isinstance(attendees,list): attendees=[attendees]
        db.add(CalendarEvent(profile_id=pid,uid=str(event['UID']),title=str(event['SUMMARY']),start=instant('DTSTART'),end=instant('DTEND'),attendees=[str(a).removeprefix('mailto:') for a in attendees],status='synthetic'));events+=1
    transcript_count=0
    if meetings:
        # Reference summaries and evaluation answers stay outside the model's context.
        for path in sorted(Path(meetings).glob('*-transcript.txt')):
            knowledge(path.name,path.read_text());transcript_count+=1
    report={'profile_id':pid,'source_sha256':source_key,'files':{name:sha(raw) for name,raw in files.items()},'emails':len(inbox),'tasks':len(tasks),'events':events,'people':len(org),'transcripts':transcript_count,'warnings':warnings,'timezone_assumption':zone,'evaluation_labels_in_model_context':False}
    db.add(Audit(profile_id=pid,tool='dataset_import',status='completed',detail=json.dumps(report,ensure_ascii=False)))
    db.flush()
    return profile,report
