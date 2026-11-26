from functools import lru_cache
from typing import Literal
from pydantic_settings import BaseSettings, SettingsConfigDict

class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file='.env', extra='ignore')
    database_url: str = 'sqlite:///./data/private/executive.db'
    admin_username: str = 'admin'
    admin_password: str = ''
    encryption_key: str = ''
    mode: Literal['DEMO','LIVE'] = 'DEMO'
    seed_demo_data: bool = True
    external_actions_enabled: bool = False
    allowed_recipients: str = ''
    secure_cookies: bool = False
    llm_external_data_consent: bool = False
    meeting_external_data_consent: bool = False
    paid_meetings_enabled: bool = False
    public_base_url: str = ""
    stt_model: str = ''
    speech_external_data_consent: bool = False
    session_hours: int = 12

@lru_cache
def settings():
    return Settings()
