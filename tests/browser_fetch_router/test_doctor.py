import json

import pytest

from browser_fetch_router.doctor import run_doctor


def _jina_credential_state(payload):
    return payload["evidence"]["providers"]["jina-reader"]["credential_state"]


def test_doctor_reports_anonymous_jina_when_key_is_absent(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("JINA_API_KEY", raising=False)

    payload = run_doctor()

    assert payload["status"] == "ok"
    assert _jina_credential_state(payload) == "anonymous"


def test_doctor_reports_authenticated_jina_without_exposing_key(
    tmp_path, monkeypatch
):
    synthetic_key = "jina_synthetic_configured_value"
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("JINA_API_KEY", synthetic_key)

    payload = run_doctor()

    assert payload["status"] == "ok"
    assert _jina_credential_state(payload) == "authenticated"
    assert synthetic_key not in json.dumps(payload)


@pytest.mark.parametrize(
    "value",
    [
        "",
        "jina_synthetic\ninvalid",
        "jina_synthetic_\N{LATIN SMALL LETTER E WITH ACUTE}",
    ],
)
def test_doctor_reports_malformed_jina_without_warning_or_value(
    value, tmp_path, monkeypatch, capsys
):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("JINA_API_KEY", value)

    payload = run_doctor()

    assert payload["status"] == "ok"
    assert _jina_credential_state(payload) == "malformed"
    if value:
        assert value not in json.dumps(payload)
    assert capsys.readouterr().err == ""
