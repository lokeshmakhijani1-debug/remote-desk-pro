import logging
import threading
import time
from typing import Any

from .config import settings, build_ice_servers

logger = logging.getLogger("remote-desk.ice")
TWILIO_ICE_CACHE_TTL_SECONDS = 600
_CACHE_LOCK = threading.Lock()
_cached_ice_servers: list[dict[str, Any]] = []
_cache_expires_at = 0.0
_cache_account_sid: str | None = None


class TwilioNTSConfigurationError(RuntimeError):
    """Raised when Twilio NTS is requested without both credentials."""


def fallback_ice_servers(config=settings) -> list[dict[str, Any]]:
    """Reuse existing STUN/TURN fallback, including coturn REST credentials."""
    servers = build_ice_servers(config)
    return servers or [{"urls": "stun:stun.l.google.com:19302"}]


def get_twilio_ice_servers(config=settings, client_factory=None, now: float | None = None) -> list[dict[str, Any]]:
    """Fetch and briefly cache Twilio NTS ICE credentials. Missing credentials are explicit errors."""
    global _cached_ice_servers, _cache_expires_at, _cache_account_sid
    sid = str(config.twilio_account_sid or "").strip()
    auth_token = str(config.twilio_auth_token or "").strip()
    if not sid or not auth_token:
        raise TwilioNTSConfigurationError("Twilio NTS requires both TWILIO_ACCOUNT_SID and TWILIO_AUTH_TOKEN.")
    current = time.monotonic() if now is None else now
    with _CACHE_LOCK:
        if _cache_account_sid == sid and _cached_ice_servers and current < _cache_expires_at:
            return [dict(server) for server in _cached_ice_servers]
        if client_factory is None:
            try:
                from twilio.rest import Client
            except ImportError as exc:
                raise RuntimeError("Twilio SDK is not installed; install the twilio package to use Network Traversal Service.") from exc
            client_factory = Client
        # Serialize token creation so concurrent session requests share one cached token.
        token = client_factory(sid, auth_token).tokens.create()
        raw_servers = getattr(token, "ice_servers", None)
        if not isinstance(raw_servers, (list, tuple)) or not raw_servers:
            raise RuntimeError("Twilio NTS returned no ICE servers.")
        normalized: list[dict[str, Any]] = []
        for item in raw_servers:
            if not isinstance(item, dict):
                continue
            urls = item.get("urls") or item.get("url")
            if isinstance(urls, str) and urls.strip():
                server: dict[str, Any] = {"urls": urls.strip()}
                if item.get("username"):
                    server["username"] = item["username"]
                if item.get("credential"):
                    server["credential"] = item["credential"]
                normalized.append(server)
        if not normalized:
            raise RuntimeError("Twilio NTS returned an unsupported ICE server payload.")
        _cached_ice_servers = normalized
        _cache_account_sid = sid
        _cache_expires_at = current + TWILIO_ICE_CACHE_TTL_SECONDS
        return [dict(server) for server in normalized]


def resolve_ice_servers(config=settings) -> list[dict[str, Any]]:
    """Prefer Twilio NTS; fall back to configured STUN+TURN on any NTS failure."""
    try:
        return get_twilio_ice_servers(config)
    except Exception as exc:
        # Never include credential values or SDK request objects in logs.
        logger.warning("Twilio NTS unavailable (%s); using configured STUN+TURN fallback.", type(exc).__name__)
        return fallback_ice_servers(config)
