from types import SimpleNamespace

import pytest

from backend import ice
from backend.config import Settings


@pytest.fixture(autouse=True)
def reset_twilio_ice_cache():
    ice._cached_ice_servers = []
    ice._cache_expires_at = 0.0
    ice._cache_account_sid = None
    yield
    ice._cached_ice_servers = []
    ice._cache_expires_at = 0.0
    ice._cache_account_sid = None


def test_twilio_credentials_are_optional_settings(monkeypatch):
    config = Settings(_env_file=None)
    assert config.twilio_account_sid is None
    assert config.twilio_auth_token is None
    monkeypatch.setenv("TWILIO_ACCOUNT_SID", "AC-env-test")
    monkeypatch.setenv("TWILIO_AUTH_TOKEN", "env-token-test")
    mapped = Settings(_env_file=None)
    assert mapped.twilio_account_sid == "AC-env-test"
    assert mapped.twilio_auth_token == "env-token-test"


def test_twilio_credentials_must_be_configured_as_a_pair():
    with pytest.raises(ValueError, match='must be configured together'):
        Settings(_env_file=None, twilio_account_sid="AC-only")

def test_twilio_nts_requires_both_credentials():
    with pytest.raises(ice.TwilioNTSConfigurationError, match="TWILIO_ACCOUNT_SID and TWILIO_AUTH_TOKEN"):
        ice.get_twilio_ice_servers(Settings(_env_file=None))


def test_twilio_ice_servers_are_fetched_and_cached_for_ttl():
    config = Settings(_env_file=None, twilio_account_sid="AC-test", twilio_auth_token="secret-test")
    calls = []

    class FakeClient:
        def __init__(self, sid, token):
            assert sid == "AC-test"
            assert token == "secret-test"
            self.tokens = self

        def create(self):
            calls.append("create")
            return SimpleNamespace(ice_servers=[
                {"url": "turn:global.turn.twilio.com:3478?transport=udp", "username": "temporary-user", "credential": "temporary-secret"},
                {"urls": "stun:global.stun.twilio.com:3478"},
            ])

    first = ice.get_twilio_ice_servers(config, client_factory=FakeClient, now=100.0)
    second = ice.get_twilio_ice_servers(config, client_factory=FakeClient, now=101.0)

    assert first == second
    assert len(calls) == 1
    assert first[0]["username"] == "temporary-user"
    assert first[0]["credential"] == "temporary-secret"
    assert first[1] == {"urls": "stun:global.stun.twilio.com:3478"}


def test_twilio_cache_refreshes_after_ttl():
    config = Settings(_env_file=None, twilio_account_sid="AC-test", twilio_auth_token="secret-test")
    calls = []

    class FakeClient:
        def __init__(self, sid, token):
            self.tokens = self

        def create(self):
            calls.append(len(calls) + 1)
            return SimpleNamespace(ice_servers=[{"url": f"turn:relay-{len(calls)}.example:3478", "username": "u", "credential": "c"}])

    ice.get_twilio_ice_servers(config, client_factory=FakeClient, now=10.0)
    refreshed = ice.get_twilio_ice_servers(config, client_factory=FakeClient, now=10.0 + ice.TWILIO_ICE_CACHE_TTL_SECONDS + 1)

    assert len(calls) == 2
    assert "relay-2" in refreshed[0]["urls"]


def test_twilio_missing_or_failed_uses_existing_stun_turn_fallback():
    config = Settings(
        _env_file=None,
        stun_url="stun:stun.example.test:3478",
        turn_url="turn:turn.example.test:3478",
        turn_username="fallback-user",
        turn_credential="fallback-secret",
    )

    servers = ice.resolve_ice_servers(config)

    assert servers == [
        {"urls": "stun:stun.example.test:3478"},
        {"urls": "turn:turn.example.test:3478", "username": "fallback-user", "credential": "fallback-secret"},
    ]


def test_twilio_api_failure_falls_back_without_logging_secret(caplog):
    config = Settings(_env_file=None, twilio_account_sid="AC-test", twilio_auth_token="never-log-this")

    # Inject a deterministic failure without making a network request.
    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setattr(ice, "get_twilio_ice_servers", lambda config: (_ for _ in ()).throw(RuntimeError("Twilio unavailable")))
    try:
        servers = ice.resolve_ice_servers(config)
    finally:
        monkeypatch.undo()

    assert servers == [{"urls": "stun:stun.l.google.com:19302"}]
    assert "never-log-this" not in caplog.text
