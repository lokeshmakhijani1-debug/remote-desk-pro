import base64
import hashlib
import hmac
import logging
import time
from typing import Optional
from pydantic import model_validator
from pydantic_settings import BaseSettings,SettingsConfigDict

logger = logging.getLogger('remote-desk.ice')

class Settings(BaseSettings):
    app_env:str="development"
    app_secret_key:str="development-only-change-me-use-32-bytes-minimum"
    database_url:str="sqlite:///./remote_desk.db"
    cors_origins:str="http://localhost:5173"
    public_base_url:str="https://remote-desk-pro-production.up.railway.app"
    stun_url:str="stun:stun.l.google.com:19302"
    turn_url:str=""
    turn_username:str=""
    turn_credential:str=""
    twilio_account_sid: Optional[str] = None
    twilio_auth_token: Optional[str] = None
    turn_shared_secret:str=""
    turn_credential_ttl_seconds:int=3600
    features_unlocked:bool=True
    max_concurrent_sessions:int=50
    session_ttl_seconds:int=2592000
    device_password_ttl_seconds:int=86400
    model_config=SettingsConfigDict(env_file=".env",extra="ignore")
    @model_validator(mode="after")
    def validate_production_secrets(self):
        if self.app_env.lower() in {"production","prod"} and (self.app_secret_key.startswith("development-only-") or len(self.app_secret_key)<32):
            raise ValueError("APP_SECRET_KEY must be a unique random value of at least 32 characters in production.")
        if self.turn_credential_ttl_seconds < 60 or self.turn_credential_ttl_seconds > 86400:
            raise ValueError("TURN_CREDENTIAL_TTL_SECONDS must be between 60 and 86400.")
        if bool(self.twilio_account_sid and self.twilio_account_sid.strip()) != bool(self.twilio_auth_token and self.twilio_auth_token.strip()):
            raise ValueError('TWILIO_ACCOUNT_SID and TWILIO_AUTH_TOKEN must be configured together.')
        return self
    @property
    def cors_list(self)->list[str]:
        return [v.strip() for v in self.cors_origins.split(",") if v.strip()]
settings=Settings()


def build_ice_servers(config=None, now=None):
    """Build per-session ICE servers and expiring coturn REST credentials."""
    config = config or settings
    servers = []
    stun_urls = [v.strip() for v in str(config.stun_url or "").replace(";", ",").split(",") if v.strip()]
    for url in stun_urls:
        if url.startswith(("stun:", "stuns:")):
            servers.append({"urls": url})
    turn_urls = [v.strip() for v in str(config.turn_url or "").replace(";", ",").split(",") if v.strip()]
    if turn_urls:
        username = str(config.turn_username or "")
        credential = str(config.turn_credential or "")
        shared_secret = str(getattr(config, "turn_shared_secret", "") or "")
        if shared_secret:
            expiry = int(now if now is not None else time.time()) + int(config.turn_credential_ttl_seconds)
            username = f"{expiry}:remote-desk-pro"
            digest = hmac.new(shared_secret.encode("utf-8"), username.encode("utf-8"), hashlib.sha1).digest()
            credential = base64.b64encode(digest).decode("ascii")
        if username and credential:
            for url in turn_urls:
                if url.startswith(("turn:", "turns:")):
                    servers.append({"urls": url, "username": username, "credential": credential})
        else:
            logger.warning("TURN_URL is set but TURN credentials are missing; using STUN only.")
    return servers
