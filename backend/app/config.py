from functools import lru_cache
from typing import Literal
from datetime import datetime
from pydantic import model_validator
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
    avatar_player_root: str = ''
    avatar_player_assets: str = ''
    avatar_player_base_url: str = ''
    avatar_piper_model: str = ''
    avatar_audio_root: str = 'data/private/avatar-audio'
    stt_model: str = ''
    speech_external_data_consent: bool = False
    session_hours: int = 12
    public_demo: bool = False
    demo_now: datetime | None = None

    @model_validator(mode='after')
    def validate_demo(self):
        if self.demo_now:
            if self.demo_now.tzinfo is None:
                raise ValueError('DEMO_NOW requires a timezone')
            if self.mode != 'DEMO' or self.external_actions_enabled:
                raise ValueError('Demo clock requires DEMO with external actions disabled')
        if self.public_demo and (self.mode != 'DEMO' or self.external_actions_enabled or self.llm_external_data_consent or self.meeting_external_data_consent or self.speech_external_data_consent or self.paid_meetings_enabled):
            raise ValueError('Public demo requires DEMO and all external capabilities disabled')
        return self

@lru_cache
def settings():
    return Settings()
