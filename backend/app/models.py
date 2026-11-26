import uuid
from datetime import datetime, timezone
from sqlalchemy import String, Text, ForeignKey, JSON, UniqueConstraint, Float, Integer, Boolean
from sqlalchemy.orm import Mapped, mapped_column
from .db import Base

def uid(): return str(uuid.uuid4())
def now(): return datetime.now(timezone.utc).isoformat()
class Identity:
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
class Scoped(Identity):
    profile_id: Mapped[str] = mapped_column(ForeignKey('profiles.id'), index=True)
class User(Identity, Base):
    __tablename__='users'
    username: Mapped[str] = mapped_column(String(120), unique=True)
    password_hash: Mapped[str] = mapped_column(Text)
class Session(Identity, Base):
    __tablename__='sessions'
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    user_id: Mapped[str] = mapped_column(ForeignKey('users.id'))
    expires_at: Mapped[str] = mapped_column(String(40))
class Profile(Identity, Base):
    __tablename__='profiles'
    owner_id: Mapped[str] = mapped_column(ForeignKey('users.id'), index=True)
    name: Mapped[str] = mapped_column(String(120))
    role: Mapped[str] = mapped_column(String(200), default='Руководитель')
    department: Mapped[str] = mapped_column(String(200), default='')
    timezone: Mapped[str] = mapped_column(String(60), default='Europe/Moscow')
    preferences: Mapped[dict] = mapped_column(JSON, default=dict)
class Employee(Scoped, Base):
    __tablename__='employees'
    name: Mapped[str] = mapped_column(String(120))
    email: Mapped[str] = mapped_column(String(200), default='')
    telegram_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    invite_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    invite_expires: Mapped[str | None] = mapped_column(String(40), nullable=True)
class Email(Scoped, Base):
    __tablename__='emails'
    __table_args__=(UniqueConstraint('profile_id','message_id'),)
    message_id: Mapped[str] = mapped_column(String(250))
    thread_id: Mapped[str] = mapped_column(String(250), default='')
    sender: Mapped[str] = mapped_column(String(250))
    subject: Mapped[str] = mapped_column(String(500))
    body: Mapped[str] = mapped_column(Text)
    received_at: Mapped[str] = mapped_column(String(40), default=now)
    category: Mapped[str] = mapped_column(String(40), default='decision')
    priority: Mapped[str] = mapped_column(String(20), default='normal')
    summary: Mapped[str] = mapped_column(Text, default='')
    explanation: Mapped[str] = mapped_column(Text, default='')
    draft: Mapped[str] = mapped_column(Text, default='')
    status: Mapped[str] = mapped_column(String(40), default='new')
    confidence: Mapped[float] = mapped_column(Float, default=0)
class Meeting(Scoped, Base):
    __tablename__='meetings'
    title: Mapped[str] = mapped_column(String(300))
    transcript: Mapped[str] = mapped_column(Text)
    protocol: Mapped[dict] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(String(40), default='draft')
    created_at: Mapped[str] = mapped_column(String(40), default=now)
class Task(Scoped, Base):
    __tablename__='tasks'
    __table_args__=(UniqueConstraint('profile_id','dedupe_key'),)
    title: Mapped[str] = mapped_column(String(500))
    description: Mapped[str] = mapped_column(Text, default='')
    employee_id: Mapped[str | None] = mapped_column(ForeignKey('employees.id'), nullable=True)
    source_id: Mapped[str] = mapped_column(String(100), default='manual')
    created_by: Mapped[str] = mapped_column(String(100), default='Руководитель')
    due_at: Mapped[str | None] = mapped_column(String(40), nullable=True)
    priority: Mapped[str] = mapped_column(String(20), default='normal')
    status: Mapped[str] = mapped_column(String(40), default='planned')
    dedupe_key: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[str] = mapped_column(String(40), default=now)
class TaskUpdate(Scoped, Base):
    __tablename__='task_updates'
    task_id: Mapped[str] = mapped_column(ForeignKey('tasks.id'), index=True)
    text: Mapped[str] = mapped_column(Text)
    actor: Mapped[str] = mapped_column(String(120))
    created_at: Mapped[str] = mapped_column(String(40), default=now)
class Memory(Scoped, Base):
    __tablename__='memory'
    text: Mapped[str] = mapped_column(Text)
    kind: Mapped[str] = mapped_column(String(40), default='preference')
    source: Mapped[str] = mapped_column(String(250), default='Руководитель')
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[str] = mapped_column(String(40), default=now)
class Action(Scoped, Base):
    __tablename__='actions'
    __table_args__=(UniqueConstraint('profile_id','idempotency_key'),)
    tool: Mapped[str] = mapped_column(String(60))
    payload: Mapped[dict] = mapped_column(JSON)
    content_hash: Mapped[str] = mapped_column(String(64))
    idempotency_key: Mapped[str] = mapped_column(String(100))
    status: Mapped[str] = mapped_column(String(40), default='pending')
    reason: Mapped[str] = mapped_column(Text, default='Требуется подтверждение руководителя')
    result: Mapped[dict] = mapped_column(JSON, default=dict)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    duration_ms: Mapped[int] = mapped_column(Integer,default=0,server_default='0')
    created_at: Mapped[str] = mapped_column(String(40), default=now)
    updated_at: Mapped[str] = mapped_column(String(40), default=now)
class Approval(Scoped, Base):
    __tablename__='approvals'
    action_id: Mapped[str] = mapped_column(ForeignKey('actions.id'), unique=True)
    content_hash: Mapped[str] = mapped_column(String(64))
    approved_by: Mapped[str] = mapped_column(String(100))
    expires_at: Mapped[str] = mapped_column(String(40))
    created_at: Mapped[str] = mapped_column(String(40), default=now)
class CalendarEvent(Scoped, Base):
    __tablename__='calendar_events'
    __table_args__=(UniqueConstraint('profile_id','uid'),)
    uid: Mapped[str] = mapped_column(String(500))
    recurrence_id: Mapped[str | None] = mapped_column(String(100),nullable=True)
    title: Mapped[str] = mapped_column(String(500))
    start: Mapped[str] = mapped_column(String(40))
    end: Mapped[str] = mapped_column(String(40))
    task_id: Mapped[str | None] = mapped_column(ForeignKey('tasks.id'), nullable=True)
    status: Mapped[str] = mapped_column(String(30), default='local')
    attendees: Mapped[list] = mapped_column(JSON,default=list,server_default='[]')
class Risk(Scoped, Base):
    __tablename__='risks'
    task_id: Mapped[str] = mapped_column(ForeignKey('tasks.id'), unique=True)
    title: Mapped[str] = mapped_column(String(500))
    evidence: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(40), default='open')
    choice: Mapped[str | None] = mapped_column(String(30), nullable=True)
class Integration(Scoped, Base):
    __tablename__='integrations'
    __table_args__=(UniqueConstraint('profile_id','kind'),)
    kind: Mapped[str] = mapped_column(String(40))
    config: Mapped[dict] = mapped_column(JSON, default=dict)
    encrypted_secrets: Mapped[str] = mapped_column(Text, default='')
    status: Mapped[str] = mapped_column(String(40), default='not_configured')
    checked_at: Mapped[str | None] = mapped_column(String(40), nullable=True)
class Audit(Scoped, Base):
    __tablename__='audit'
    action_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    actor: Mapped[str] = mapped_column(String(120), default='system')
    tool: Mapped[str] = mapped_column(String(60))
    status: Mapped[str] = mapped_column(String(40))
    detail: Mapped[str] = mapped_column(Text)
    created_at: Mapped[str] = mapped_column(String(40), default=now)
class Usage(Scoped, Base):
    __tablename__='usage'
    model: Mapped[str] = mapped_column(String(120))
    input_tokens: Mapped[int] = mapped_column(Integer, default=0)
    output_tokens: Mapped[int] = mapped_column(Integer, default=0)
    cost: Mapped[float | None] = mapped_column(Float, nullable=True)
    duration_ms: Mapped[int] = mapped_column(Integer)
    purpose: Mapped[str] = mapped_column(String(40))
    created_at: Mapped[str] = mapped_column(String(40), default=now)
class PolicyRule(Scoped, Base):
    __tablename__='policy_rules'
    name: Mapped[str] = mapped_column(String(200))
    sender: Mapped[str] = mapped_column(String(250))
    subject_contains: Mapped[str] = mapped_column(String(200))
    reply_template: Mapped[str] = mapped_column(Text)
    enabled: Mapped[bool] = mapped_column(Boolean,default=False)
    created_at: Mapped[str] = mapped_column(String(40),default=now)
class KnowledgeSource(Scoped, Base):
    __tablename__='knowledge_sources'
    title: Mapped[str] = mapped_column(String(300))
    text: Mapped[str] = mapped_column(Text)
    content_hash: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[str] = mapped_column(String(40),default=now)
    __table_args__=(UniqueConstraint('profile_id','content_hash'),)
class MeetingSession(Scoped, Base):
    __tablename__='meeting_sessions'
    title: Mapped[str] = mapped_column(String(300))
    meeting_url: Mapped[str] = mapped_column(Text)
    bot_id: Mapped[str | None] = mapped_column(String(100),nullable=True)
    status: Mapped[str] = mapped_column(String(50),default='pending')
    meeting_id: Mapped[str | None] = mapped_column(ForeignKey('meetings.id'),nullable=True)
    detail: Mapped[str] = mapped_column(Text,default='')
    created_at: Mapped[str] = mapped_column(String(40),default=now)

class TaskSource(Scoped, Base):
    __tablename__='task_sources'
    __table_args__=(UniqueConstraint('task_id','source_id'),)
    task_id: Mapped[str] = mapped_column(ForeignKey('tasks.id'),index=True)
    source_id: Mapped[str] = mapped_column(String(100))
    evidence: Mapped[str] = mapped_column(Text,default='')
    created_at: Mapped[str] = mapped_column(String(40),default=now)
class Notification(Scoped, Base):
    __tablename__='notifications'
    key: Mapped[str] = mapped_column(String(200),unique=True)
    title: Mapped[str] = mapped_column(String(500))
    body: Mapped[str] = mapped_column(Text,default='')
    target: Mapped[str] = mapped_column(String(40),default='overview')
    read: Mapped[bool] = mapped_column(Boolean,default=False)
    created_at: Mapped[str] = mapped_column(String(40),default=now)
