from backend.main import manifest


def test_manifest_reports_railway_deployed_commit(monkeypatch):
    monkeypatch.setenv("RAILWAY_GIT_COMMIT_SHA", "railway-test-commit")
    monkeypatch.delenv("RENDER_GIT_COMMIT", raising=False)
    monkeypatch.delenv("GITHUB_SHA", raising=False)

    result = manifest()

    assert result["git_sha"] == "railway-test-commit"
    assert result["deployment"]["git_sha"] == "railway-test-commit"
