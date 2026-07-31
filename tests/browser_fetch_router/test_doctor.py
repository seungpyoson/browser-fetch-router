import json

import pytest

from browser_fetch_router.doctor import run_doctor


def _jina_evidence(payload):
    return payload["evidence"]["providers"]["jina-reader"]


def test_doctor_reports_missing_jina_when_key_is_absent(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("JINA_API_KEY", raising=False)

    payload = run_doctor()

    assert payload["status"] == "ok"
    assert _jina_evidence(payload) == {
        "credential_state": "missing",
        "authenticated_opt_in_required": True,
    }


def test_doctor_reports_configured_jina_without_exposing_or_using_key(
    tmp_path, monkeypatch
):
    synthetic_key = "jina_" + "Synthetic9._~+/" * 2
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("JINA_API_KEY", synthetic_key)
    monkeypatch.setattr(
        "browser_fetch_router.doctor.subprocess.run",
        lambda *args, **kwargs: pytest.fail("doctor performed a network probe"),
    )

    payload = run_doctor()
    serialized = json.dumps(payload)

    assert payload["status"] == "ok"
    assert _jina_evidence(payload) == {
        "credential_state": "configured",
        "authenticated_opt_in_required": True,
    }
    assert synthetic_key not in serialized
    assert "authenticated" not in _jina_evidence(payload)["credential_state"]
    assert "JINA_API_KEY" not in serialized
    assert "length" not in serialized
    assert "hash" not in serialized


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
    assert _jina_evidence(payload) == {
        "credential_state": "malformed",
        "authenticated_opt_in_required": True,
    }
    if value:
        assert value not in json.dumps(payload)
    assert capsys.readouterr().err == ""
