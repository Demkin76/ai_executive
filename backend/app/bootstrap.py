"""Optional environment-based integration configuration; never overwrites UI settings."""
import os
from dotenv import dotenv_values
from sqlalchemy import select
from .models import Integration,Profile
from .security import encrypt

def bootstrap(db):
    env={**dotenv_values('.env'),**os.environ};name=env.get('BOOTSTRAP_PROFILE_NAME')
    if not name: return
    profile=db.scalar(select(Profile).where(Profile.name==name))
    if not profile: return
    mapping={
        'speech':('SPEECH_PROVIDER',{'provider':'SPEECH_PROVIDER','base_url':'SPEECH_BASE_URL','stt_model':'STT_MODEL','tts_model':'TTS_MODEL','voice':'TTS_VOICE'},{'api_key':'SPEECH_API_KEY'}),
        'llm':('LLM_MODEL',{'provider':'LLM_PROVIDER','base_url':'LLM_BASE_URL','model':'LLM_MODEL','complex_model':'LLM_COMPLEX_MODEL','fallback_model':'LLM_FALLBACK_MODEL','fallback_base_url':'LLM_FALLBACK_BASE_URL'},{'api_key':'LLM_API_KEY'}),
        'telegram':('TELEGRAM_BOT_TOKEN',{'manager_id':'TELEGRAM_MANAGER_ID'},{'token':'TELEGRAM_BOT_TOKEN'}),
        'email':('EMAIL_ADDRESS',{'email':'EMAIL_ADDRESS','imap_host':'IMAP_HOST','imap_port':'IMAP_PORT','smtp_host':'SMTP_HOST','smtp_port':'SMTP_PORT'},{'password':'EMAIL_PASSWORD'}),
        'calendar':('CALDAV_URL',{'url':'CALDAV_URL','username':'CALDAV_USERNAME','calendar':'CALDAV_CALENDAR'},{'password':'CALDAV_PASSWORD'}),
        'meetings':('RECALL_API_KEY',{'region':'RECALL_REGION'},{'api_key':'RECALL_API_KEY'})}
    for kind,(trigger,public,private) in mapping.items():
        if not env.get(trigger) or db.scalar(select(Integration).where(Integration.profile_id==profile.id,Integration.kind==kind)): continue
        config={k:env[v] for k,v in public.items() if env.get(v)}
        if kind=='meetings': config['provider']='recall'
        secrets={k:env[v] for k,v in private.items() if env.get(v)}
        db.add(Integration(profile_id=profile.id,kind=kind,config=config,encrypted_secrets=encrypt(secrets),status='not_checked'))
    db.commit()
