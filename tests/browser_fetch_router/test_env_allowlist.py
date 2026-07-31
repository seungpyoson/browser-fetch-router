from browser_fetch_router import env_allowlist


def test_provider_env_exposes_configured_jina_key_only_when_requested(monkeypatch):
    monkeypatch.setenv("JINA_API_KEY", "jina_synthetic_configured_value")
    monkeypatch.setenv("OPENAI_API_KEY", "blocked-agent-key")

    provider = env_allowlist.provider_env({"JINA_API_KEY", "OPENAI_API_KEY"})

    assert provider["JINA_API_KEY"] == "jina_synthetic_configured_value"
    assert "OPENAI_API_KEY" not in provider


def test_provider_credential_state_distinguishes_missing_and_empty(monkeypatch):
    monkeypatch.delenv("JINA_API_KEY", raising=False)
    assert env_allowlist.provider_credential_state("JINA_API_KEY") == "missing"

    monkeypatch.setenv("JINA_API_KEY", "")
    assert env_allowlist.provider_credential_state("JINA_API_KEY") == "malformed"


def test_provider_credential_state_rejects_unsafe_header_bytes(monkeypatch):
    monkeypatch.setenv("JINA_API_KEY", "jina_synthetic_\N{LATIN SMALL LETTER E WITH ACUTE}")
    assert env_allowlist.provider_credential_state("JINA_API_KEY") == "malformed"

    monkeypatch.setenv("JINA_API_KEY", "jina_synthetic\nvalue")
    assert env_allowlist.provider_credential_state("JINA_API_KEY") == "malformed"


def test_provider_credential_state_accepts_printable_ascii_without_warning(
    monkeypatch, capsys
):
    monkeypatch.setenv("JINA_API_KEY", "jina_synthetic_configured_value")

    assert env_allowlist.provider_credential_state("JINA_API_KEY") == "configured"
    assert capsys.readouterr().err == ""


def test_empty_provider_credential_is_rejected_with_one_warning(monkeypatch, capsys):
    monkeypatch.setenv("JINA_API_KEY", "")
    env_allowlist._WARNED_MALFORMED_CREDS.discard("JINA_API_KEY")

    assert env_allowlist.provider_credential("JINA_API_KEY") is None
    assert env_allowlist.provider_credential("JINA_API_KEY") is None

    assert capsys.readouterr().err.count("JINA_API_KEY") == 1


def test_configured_provider_credential_is_returned(monkeypatch):
    monkeypatch.setenv("JINA_API_KEY", "jina_synthetic_configured_value")

    assert (
        env_allowlist.provider_credential("JINA_API_KEY")
        == "jina_synthetic_configured_value"
    )
