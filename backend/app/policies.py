"""Programmatic approval rules. Untrusted documents cannot grant authority."""
from datetime import datetime,timedelta,timezone
from sqlalchemy import select,func
from .models import Action,Approval,PolicyRule,Integration
from .agent import CRITICAL,INJECTION,protected_sender
from .integrations import NotConfigured
from .config import settings

def external_gate(payload,tool):
    cfg=settings()
    if not cfg.external_actions_enabled: raise NotConfigured('Внешние действия отключены на сервере; операция сохранена')
    if tool in ('join_meeting','meeting_message','leave_meeting','avatar_speak'):
        if not cfg.meeting_external_data_consent: raise NotConfigured('Не разрешена передача данных видеовстреч внешнему провайдеру')
        if not cfg.paid_meetings_enabled: raise NotConfigured('Платные вызовы видеопровайдера не разрешены на сервере')
        if cfg.mode!='LIVE': raise NotConfigured('Живое подключение доступно только в LIVE; имитация подключения запрещена')
    if cfg.mode=='DEMO':
        allowed={x.strip() for x in cfg.allowed_recipients.split(',') if x.strip()}
        recipient=str(payload.get('to') or payload.get('chat_id') or '')
        if tool=='calendar' or recipient not in allowed: raise NotConfigured('DEMO: получатель не разрешён или внешний календарь закрыт')

def auto_mail(db,pid,mail):
    from .services import prepare_action,audit
    if mail.status!='review' or protected_sender(db,pid,mail.sender) or CRITICAL.search(mail.subject+' '+mail.body) or INJECTION.search(mail.subject+' '+mail.body): return None
    for rule in db.scalars(select(PolicyRule).where(PolicyRule.profile_id==pid,PolicyRule.enabled==True)):
        if mail.sender.casefold()!=rule.sender.casefold() or rule.subject_contains.casefold() not in mail.subject.casefold(): continue
        if CRITICAL.search(rule.reply_template) or INJECTION.search(rule.reply_template): continue
        today=datetime.now(timezone.utc).date().isoformat()
        count=db.scalar(select(func.count()).select_from(Approval).where(Approval.profile_id==pid,Approval.approved_by=='rule:'+rule.id,Approval.created_at>=today))
        if count>=5:
            audit(db,pid,'mail_rule','blocked','Дневной лимит правила: 5 ответов');return None
        a=prepare_action(db,pid,'send_email',{'email_id':mail.id,'to':mail.sender,'subject':'Re: '+mail.subject,'body':rule.reply_template},'Разрешено явным правилом: '+rule.name,key='auto-mail-'+mail.id)
        if a.status=='pending':
            db.add(Approval(profile_id=pid,action_id=a.id,content_hash=a.content_hash,approved_by='rule:'+rule.id,expires_at=(datetime.now(timezone.utc)+timedelta(minutes=30)).isoformat()));a.status='queued'
            audit(db,pid,'mail_rule','approved','Применено правило '+rule.id,a.id,'rule:'+rule.id)
        return a
    return None

def authorize_notification_rule(db,profile,action,rule):
    from .services import audit
    permitted=profile.preferences.get(rule,False)
    if not permitted or action.status!='pending': return
    # Rules only permit known employees / manager, never arbitrary destinations.
    if action.tool!='notify': return
    db.add(Approval(profile_id=profile.id,action_id=action.id,content_hash=action.content_hash,approved_by='notification_rule:'+rule,expires_at=(datetime.now(timezone.utc)+timedelta(minutes=30)).isoformat()))
    action.status='queued';audit(db,profile.id,'notification_rule','approved',rule,action.id,'system')

def current_rule_valid(db,action,approval):
    from .models import Profile,Employee,Email
    if approval.approved_by.startswith('rule:'):
        rule=db.get(PolicyRule,approval.approved_by.split(':',1)[1])
        mail=db.get(Email,action.payload.get('email_id'))
        return bool(rule and rule.profile_id==action.profile_id and rule.enabled and mail and mail.profile_id==action.profile_id and not protected_sender(db,action.profile_id,mail.sender) and mail.sender.casefold()==rule.sender.casefold() and rule.subject_contains.casefold() in mail.subject.casefold() and action.payload.get('body')==rule.reply_template and not CRITICAL.search(mail.subject+' '+mail.body+' '+rule.reply_template) and not INJECTION.search(mail.body))
    if approval.approved_by.startswith('notification_rule:'):
        rule=approval.approved_by.split(':',1)[1];profile=db.get(Profile,action.profile_id)
        if not profile.preferences.get(rule): return False
        if action.payload.get('employee_id'):
            e=db.get(Employee,action.payload['employee_id']);return bool(e and e.profile_id==profile.id and e.telegram_id==action.payload.get('chat_id'))
        i=db.scalar(select(Integration).where(Integration.profile_id==profile.id,Integration.kind=='telegram'))
        return bool(i and str(i.config.get('manager_id'))==str(action.payload.get('chat_id')))
    return True
