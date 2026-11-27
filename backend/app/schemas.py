from typing import Literal
from datetime import datetime
from pydantic import BaseModel, Field, field_validator, ConfigDict

class Strict(BaseModel): model_config=ConfigDict(extra='forbid')
class Login(Strict):
    username:str=Field(max_length=120)
    password:str=Field(max_length=1024)
class ProfileInput(Strict):
    name:str=Field(min_length=1,max_length=120)
    role:str='Руководитель'
    department:str=''
    timezone:str='Europe/Moscow'
    preferences:dict=Field(default_factory=dict)
    @field_validator('preferences')
    @classmethod
    def valid_preferences(cls,v):
        for key in ('brief_hour','work_start','work_end'):
            if key in v and (not isinstance(v[key],int) or not 0<=v[key]<=(24 if key=='work_end' else 23)): raise ValueError('Час должен быть в диапазоне 0–24')
        if 'brief_minute' in v and (type(v['brief_minute']) is not int or not 0<=v['brief_minute']<=59): raise ValueError('Минуты должны быть в диапазоне 0–59')
        if v.get('work_end',18)<=v.get('work_start',9): raise ValueError('Конец дня должен быть позже начала')
        for key in ('morning_brief','brief_weekends','auto_reminders','mail_sync','risk_notifications','protocol_notifications','learn_corrections'):
            if key in v and not isinstance(v[key],bool): raise ValueError('Ожидается логический флаг')
        if 'protocol_recipients' in v:
            if not isinstance(v['protocol_recipients'],list) or len(v['protocol_recipients'])>30: raise ValueError('Не более 30 адресов рассылки')
            v['protocol_recipients']=EventInput.valid_emails(v['protocol_recipients'])
        return v
    @field_validator('timezone')
    @classmethod
    def valid_tz(cls,v):
        from zoneinfo import ZoneInfo
        try: ZoneInfo(v)
        except (KeyError,ValueError) as exc: raise ValueError('Неизвестный часовой пояс') from exc
        return v
class TaskInput(Strict):
    title:str=Field(min_length=1,max_length=500)
    description:str=Field(default='',max_length=10000)
    employee_id:str | None=None
    due_at:str | None=None
    priority:Literal['low','normal','high','critical']='normal'
    source_id:str='manual'
    duplicate_of:str | None=None
    create_separate:bool=False
    @field_validator('due_at')
    @classmethod
    def valid_due(cls,v):
        if v:
            dt=datetime.fromisoformat(v)
            if dt.tzinfo is None: raise ValueError('Дата должна включать часовой пояс')
        return v
class TaskPatch(Strict):
    description:str | None=Field(default=None,max_length=10000)
    title:str | None=Field(default=None,min_length=1,max_length=500)
    employee_id:str | None=None
    due_at:str | None=None
    status:Literal['clarification','awaiting','planned','in_progress','at_risk','overdue','done','cancelled'] | None=None
    priority:Literal['low','normal','high','critical'] | None=None
    comment:str=Field(default='',max_length=5000)
    _date=field_validator('due_at')(classmethod(lambda cls,v:TaskInput.valid_due(v)))
class MeetingInput(Strict):
    title:str=Field(min_length=1,max_length=300)
    transcript:str=Field(min_length=1,max_length=200000)
class MemoryInput(Strict):
    text:str=Field(min_length=1,max_length=2000)
    kind:Literal['preference','mail_rule','delegation','knowledge','correction']='preference'
    source:str=Field(default='Руководитель',max_length=250)
    enabled:bool=True
class MailInput(Strict):
    message_id:str=Field(min_length=1,max_length=250)
    sender:str=Field(max_length=250)
    subject:str=Field(max_length=500)
    body:str=Field(max_length=100000)
    thread_id:str=''
    received_at:str | None=None
    _received=field_validator('received_at')(classmethod(lambda cls,v:TaskInput.valid_due(v)))
class EmployeeInput(Strict):
    name:str=Field(min_length=1,max_length=120)
    email:str=Field(default='',max_length=200)
class IntegrationInput(Strict):
    config:dict
    secrets:dict=Field(default_factory=dict)
class ChatInput(Strict):
    message:str=Field(min_length=1,max_length=6000)
class Decision(Strict):
    content_hash:str
class Reply(Strict):
    draft:str=Field(min_length=1,max_length=20000)
class RiskChoice(Strict):
    choice:Literal['meeting','status','observe']
class RuleInput(Strict):
    name:str=Field(min_length=1,max_length=200)
    sender:str=Field(min_length=3,max_length=250)
    subject_contains:str=Field(min_length=4,max_length=200)
    reply_template:str=Field(min_length=1,max_length=2000)
    enabled:bool=False
class MailPatch(Strict):
    priority:Literal['low','normal','high','critical']
class LiveMeetingInput(Strict):
    title:str=Field(min_length=1,max_length=300)
    meeting_url:str=Field(max_length=2000)
    consent_to_record:bool
    live_avatar:bool=False
class AvatarSpeechInput(Strict):
    text:str=Field(min_length=1,max_length=500)
class MeetingMessage(Strict):
    text:str=Field(min_length=1,max_length=3000)

class EventInput(Strict):
    title:str=Field(min_length=1,max_length=500)
    start:str
    end:str
    attendees:list[str]=Field(default_factory=list,max_length=30)
    @field_validator('start','end')
    @classmethod
    def valid_time(cls,v): return TaskInput.valid_due(v)
    @field_validator('attendees')
    @classmethod
    def valid_emails(cls,v):
        import re
        if any(not re.fullmatch(r"[^\s@<>]+@[^\s@<>]+\.[^\s@<>]+",a) or '\n' in a or '\r' in a for a in v): raise ValueError('Некорректный email участника')
        return list(dict.fromkeys(a.casefold() for a in v))
