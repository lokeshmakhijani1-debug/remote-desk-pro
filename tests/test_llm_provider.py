import json

from agent import llm_provider


def test_ollama_defaults_to_moondream(monkeypatch):
    monkeypatch.delenv("RDP_VISION_MODEL", raising=False)
    monkeypatch.setenv("RDP_VISION_PROVIDER", "ollama")

    assert llm_provider.VisionProvider().model == "moondream"


def test_gemini_api_key_is_sent_in_header_not_url(monkeypatch):
    monkeypatch.setenv("RDP_VISION_PROVIDER", "gemini")
    monkeypatch.setenv("RDP_VISION_MODEL", "gemini-2.0-flash")
    monkeypatch.setenv("GEMINI_API_KEY", "test-secret-key")
    captured = {}

    class FakeResponse:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def read(self, _size):
            return json.dumps({
                "candidates": [{
                    "content": {
                        "parts": [{"text": json.dumps({"ok": True})}]
                    }
                }]
            }).encode()

    def fake_urlopen(request, timeout):
        captured["url"] = request.full_url
        captured["key"] = request.get_header("X-goog-api-key")
        captured["timeout"] = timeout
        return FakeResponse()

    monkeypatch.setattr(llm_provider, "urlopen", fake_urlopen)
    result = llm_provider.VisionProvider().analyze("aW1hZ2U=", "describe")

    assert result == {"ok": True}
    assert "test-secret-key" not in captured["url"]
    assert captured["key"] == "test-secret-key"
    assert captured["timeout"] <= 60
