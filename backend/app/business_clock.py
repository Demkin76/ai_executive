"""Business-time simulation only. Never use for authentication, audit or approval TTL."""
from datetime import datetime, timezone
from .config import settings

def business_now():
    cfg = settings()
    # Defense in depth if configuration is changed after validation in tests/tools.
    if cfg.mode == 'DEMO' and not cfg.external_actions_enabled and cfg.demo_now:
        return cfg.demo_now
    return datetime.now(timezone.utc)

def clock_state():
    cfg = settings()
    return {'now': business_now().isoformat(),
            'simulated': bool(cfg.mode == 'DEMO' and not cfg.external_actions_enabled and cfg.demo_now)}
