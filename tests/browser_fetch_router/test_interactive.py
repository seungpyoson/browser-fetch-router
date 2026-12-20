from __future__ import annotations


import builtins
import json
import os
import sys
import types

import pytest


def test_local_interactive_browser_is_not_a_daily_provider(monkeypatch):
    from browser_fetch_router import interactive

    result = interactive.run_interactive_browser("read the current page", provider="local")

    assert result["status"] == "usage_error"
    assert result["error"]["code"] == "provider_not_advertised"
    assert result["error"]["provider"] == "local"


def test_default_provider_selects_browserbase_when_only_browserbase_creds_present(tmp_path, monkeypatch):
    from browser_fetch_router import interactive

    calls = []

    def fake_run_task(**kwargs):
        calls.append(kwargs)
        return {
            "status": "ok",
            "provider": "browserbase",
            "content_markdown": "Page title: Example Domain",
            "evidence": {"provider": "browserbase", "session_id": "bb-1"},
        }

    fake_module = types.SimpleNamespace(run_task=fake_run_task)
    monkeypatch.setitem(
        sys.modules,
        "browser_fetch_router.providers.browserbase_stagehand",
        fake_module,
    )
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("BFR_SESSION_ID", "bfr-browserbase-default")
    monkeypatch.setenv("BROWSERBASE_API_KEY", "bb_secret")
    monkeypatch.delenv("BROWSER_USE_API_KEY", raising=False)

    result = interactive.run_interactive_browser(
        "Open https://example.com and report the page title",
        allow_hosted_browser=True,
        max_steps=4,
        max_duration_sec=30,
        max_cost_usd=0.25,
    )

    assert result["status"] == "ok"
    assert result["provider"] == "browserbase"
    assert calls == [{
        "task": "Open https://example.com and report the page title",
        "api_key": "bb_secret",
        "project_id": None,
        "model_name": "google/gemini-2.5-flash",
        "max_steps": 4,
        "max_duration_sec": 30,
    }]


def test_default_provider_selects_cloud_before_browserbase_when_cloud_creds_present(tmp_path, monkeypatch):
    from browser_fetch_router import interactive
    from browser_fetch_router.providers import browser_use_cloud

    calls = []

    def fake_run_task(**kwargs):
        calls.append(kwargs)
        return {
            "status": "ok",
            "provider": "browser-use-cloud",
            "content_markdown": "Page title: Example Domain",
            "evidence": {
                "provider": "browser-use-cloud",
                "session_id": "bu-1",
                "total_cost_usd": "0.01",
            },
        }

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("BFR_SESSION_ID", "bfr-cloud-default")
    monkeypatch.setenv("BROWSERBASE_API_KEY", "bb_secret")
    monkeypatch.setenv("BROWSER_USE_API_KEY", "bu_secret")
    monkeypatch.setattr(browser_use_cloud, "run_task", fake_run_task)

    result = interactive.run_interactive_browser(
        "Open https://example.com and report the page title",
        allow_hosted_browser=True,
    )

    assert result["status"] == "ok"
    assert result["provider"] == "browser-use-cloud"
    assert calls[0]["api_key"] == "bu_secret"


def test_browserbase_after_opt_in_dispatches_stagehand_with_cost_guard(tmp_path, monkeypatch):
    from browser_fetch_router import interactive
    from browser_fetch_router.cost import CostLedger

    calls = []

    def fake_run_task(**kwargs):
        calls.append(kwargs)
        return {
            "status": "ok",
            "provider": "browserbase",
            "content_markdown": "Page title: Example Domain",
            "evidence": {"provider": "browserbase", "session_id": "bb-explicit"},
        }

    fake_module = types.SimpleNamespace(run_task=fake_run_task)
    monkeypatch.setitem(
        sys.modules,
        "browser_fetch_router.providers.browserbase_stagehand",
        fake_module,
    )
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("BFR_SESSION_ID", "bfr-browserbase-ok")
    monkeypatch.setenv("BROWSERBASE_API_KEY", "bb_secret")
    monkeypatch.setenv("BROWSERBASE_PROJECT_ID", "bb_project")

    result = interactive.run_interactive_browser(
        "Open https://example.com and report the page title",
        provider="browserbase",
        allow_hosted_browser=True,
        max_steps=3,
        max_duration_sec=30,
        max_cost_usd=0.25,
    )

    assert result["status"] == "ok"
    assert result["provider"] == "browserbase"
    assert result["content_markdown"] == "Page title: Example Domain"
    assert calls == [{
        "task": "Open https://example.com and report the page title",
        "api_key": "bb_secret",
        "project_id": "bb_project",
        "model_name": "google/gemini-2.5-flash",
        "max_steps": 3,
        "max_duration_sec": 30,
    }]

    ledger = CostLedger(tmp_path / ".local" / "state" / "browser-fetch-router" / "cost.db")
    assert ledger.session_total("bfr-browserbase-ok") == pytest.approx(0.25)


def test_browserbase_default_daily_cap_allows_fresh_session_after_prior_cost(
    tmp_path, monkeypatch
):
    from browser_fetch_router import interactive
    from browser_fetch_router.cost import CostLedger

    calls = []

    def fake_run_task(**kwargs):
        calls.append(kwargs)
        return {
            "status": "ok",
            "provider": "browserbase",
            "content_markdown": "Page title: Example Domain",
            "evidence": {
                "provider": "browserbase",
                "session_id": f"bb-{len(calls)}",
            },
        }

    fake_module = types.SimpleNamespace(run_task=fake_run_task)
    monkeypatch.setitem(
        sys.modules,
        "browser_fetch_router.providers.browserbase_stagehand",
        fake_module,
    )
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("BROWSERBASE_API_KEY", "bb_secret")

    monkeypatch.setenv("BFR_SESSION_ID", "bfr-browserbase-day-a")
    first = interactive.run_interactive_browser(
        "Open https://example.com and report the page title",
        provider="browserbase",
        allow_hosted_browser=True,
        max_cost_usd=0.25,
    )

    monkeypatch.setenv("BFR_SESSION_ID", "bfr-browserbase-day-b")
    second = interactive.run_interactive_browser(
        "Open https://example.com and report the page title",
        provider="browserbase",
        allow_hosted_browser=True,
        max_cost_usd=0.25,
    )

    assert first["status"] == "ok"
    assert second["status"] == "ok"
    assert len(calls) == 2

    ledger = CostLedger(tmp_path / ".local" / "state" / "browser-fetch-router" / "cost.db")
    assert ledger.session_total("bfr-browserbase-day-a") == pytest.approx(0.25)
    assert ledger.session_total("bfr-browserbase-day-b") == pytest.approx(0.25)


def test_browserbase_unreported_cost_counts_against_daily_cap(tmp_path, monkeypatch):
    from browser_fetch_router import interactive
    from browser_fetch_router.cost import CostLedger

    calls = []

    def fake_run_task(**kwargs):
        calls.append(kwargs)
        return {
            "status": "ok",
            "provider": "browserbase",
            "content_markdown": "Page title: Example Domain",
            "evidence": {
                "provider": "browserbase",
                "session_id": f"bb-{len(calls)}",
                "usage": {"input_tokens": 10, "output_tokens": 3},
            },
        }

    fake_module = types.SimpleNamespace(run_task=fake_run_task)
    monkeypatch.setitem(
        sys.modules,
        "browser_fetch_router.providers.browserbase_stagehand",
        fake_module,
    )
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("BROWSERBASE_API_KEY", "bb_secret")
    monkeypatch.setenv("BFR_HOSTED_BROWSER_DAILY_COST_CAP_USD", "0.30")

    monkeypatch.setenv("BFR_SESSION_ID", "bfr-browserbase-capped-a")
    first = interactive.run_interactive_browser(
        "Open https://example.com and report the page title",
        provider="browserbase",
        allow_hosted_browser=True,
        max_cost_usd=0.25,
    )

    monkeypatch.setenv("BFR_SESSION_ID", "bfr-browserbase-capped-b")
    second = interactive.run_interactive_browser(
        "Open https://example.com and report the page title",
        provider="browserbase",
        allow_hosted_browser=True,
        max_cost_usd=0.25,
    )

    assert first["status"] == "ok"
    assert second["status"] == "cost_cap_exceeded"
    assert second["evidence"]["reason"] == "paid_session_disabled_or_cap_exceeded"
    assert len(calls) == 1

    ledger = CostLedger(tmp_path / ".local" / "state" / "browser-fetch-router" / "cost.db")
    assert ledger.session_total("bfr-browserbase-capped-a") == pytest.approx(0.25)
    assert ledger.session_total("bfr-browserbase-capped-b") == pytest.approx(0.0)
    assert ledger.daily_total() == pytest.approx(0.25)


def test_browserbase_invalid_daily_cap_rejects_before_provider(tmp_path, monkeypatch):
    from browser_fetch_router import interactive

    calls = []

    def fake_run_task(**kwargs):
        calls.append(kwargs)
        return {
            "status": "ok",
            "provider": "browserbase",
            "content_markdown": "Page title: Example Domain",
            "evidence": {"provider": "browserbase", "session_id": "bb-invalid"},
        }

    fake_module = types.SimpleNamespace(run_task=fake_run_task)
    monkeypatch.setitem(
        sys.modules,
        "browser_fetch_router.providers.browserbase_stagehand",
        fake_module,
    )
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("BFR_SESSION_ID", "bfr-browserbase-invalid-daily")
    monkeypatch.setenv("BROWSERBASE_API_KEY", "bb_secret")

    for value in ("abc", "-1", "nan", "inf"):
        monkeypatch.setenv("BFR_HOSTED_BROWSER_DAILY_COST_CAP_USD", value)
        result = interactive.run_interactive_browser(
            "Open https://example.com and report the page title",
            provider="browserbase",
            allow_hosted_browser=True,
            max_cost_usd=0.25,
        )

        assert result["status"] == "usage_error"
        assert result["error"] == {
            "code": "invalid_daily_cost_cap",
            "env": "BFR_HOSTED_BROWSER_DAILY_COST_CAP_USD",
        }

    assert calls == []


def test_browserbase_daily_cap_below_call_cap_blocks_before_provider(tmp_path, monkeypatch):
    from browser_fetch_router import interactive
    from browser_fetch_router.cost import CostLedger

    calls = []

    def fake_run_task(**kwargs):
        calls.append(kwargs)
        return {
            "status": "ok",
            "provider": "browserbase",
            "content_markdown": "Page title: Example Domain",
            "evidence": {"provider": "browserbase", "session_id": "bb-low-cap"},
        }

    fake_module = types.SimpleNamespace(run_task=fake_run_task)
    monkeypatch.setitem(
        sys.modules,
        "browser_fetch_router.providers.browserbase_stagehand",
        fake_module,
    )
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("BFR_SESSION_ID", "bfr-browserbase-daily-below-call")
    monkeypatch.setenv("BROWSERBASE_API_KEY", "bb_secret")
    monkeypatch.setenv("BFR_HOSTED_BROWSER_DAILY_COST_CAP_USD", "0.10")

    result = interactive.run_interactive_browser(
        "Open https://example.com and report the page title",
        provider="browserbase",
        allow_hosted_browser=True,
        max_cost_usd=0.25,
    )

    assert result["status"] == "cost_cap_exceeded"
    assert result["evidence"]["reason"] == "paid_session_disabled_or_cap_exceeded"
    assert calls == []

    ledger = CostLedger(tmp_path / ".local" / "state" / "browser-fetch-router" / "cost.db")
    assert ledger.session_total("bfr-browserbase-daily-below-call") == pytest.approx(0.0)


def test_interactive_provider_capabilities_mark_cloud_and_browserbase_live_without_local():
    from browser_fetch_router import interactive

    capabilities = interactive.provider_capabilities()
    by_id = {item["id"]: item for item in capabilities}

    assert by_id["cloud"]["status"] == "live"
    assert by_id["cloud"]["requires_hosted_opt_in"] is True
    assert by_id["browserbase"]["status"] == "live"
    assert by_id["browserbase"]["requires_hosted_opt_in"] is True
    assert by_id["browserbase"]["requires"] == ["BROWSERBASE_API_KEY"]
    assert "local" not in by_id


def test_bare_open_url_is_tier_a():
    from browser_fetch_router.interactive import classify_action

    assert classify_action("Open https://example.com and report the page title") == "A"


def test_cloud_after_opt_in_missing_key_reports_quota_or_key_missing(monkeypatch):
    from browser_fetch_router import interactive

    monkeypatch.delenv("BROWSER_USE_API_KEY", raising=False)

    result = interactive.run_interactive_browser(
        "read the current page",
        provider="cloud",
        allow_hosted_browser=True,
    )

    assert result["status"] == "quota_or_key_missing"
    assert result["error"]["code"] == "browser_use_cloud_key_missing"


def test_cloud_after_opt_in_dispatches_browser_use_cloud_with_cost_guard(tmp_path, monkeypatch):
    from browser_fetch_router import interactive
    from browser_fetch_router.cost import CostLedger
    from browser_fetch_router.providers import browser_use_cloud

    calls = []

    def fake_run_task(**kwargs):
        calls.append(kwargs)
        return {
            "status": "ok",
            "provider": "browser-use-cloud",
            "content_markdown": "Page title: Example Domain",
            "evidence": {
                "provider": "browser-use-cloud",
                "session_id": "remote-1",
                "remote_status": "stopped",
                "step_count": 1,
                "total_cost_usd": "0.18",
            },
        }

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("BFR_SESSION_ID", "bfr-cloud-ok")
    monkeypatch.setenv("BROWSER_USE_API_KEY", "bu_secret")
    monkeypatch.setattr(browser_use_cloud, "run_task", fake_run_task)

    result = interactive.run_interactive_browser(
        "Open https://example.com and report the page title",
        provider="cloud",
        allow_hosted_browser=True,
        max_steps=3,
        max_duration_sec=30,
        max_cost_usd=0.25,
    )

    assert result["status"] == "ok"
    assert result["command"] == "interactive-browser"
    assert result["provider"] == "browser-use-cloud"
    assert result["content_markdown"] == "Page title: Example Domain"
    assert calls == [{
        "task": "Open https://example.com and report the page title",
        "api_key": "bu_secret",
        "max_steps": 3,
        "max_duration_sec": 30,
        "max_cost_usd": 0.25,
    }]

    ledger = CostLedger(tmp_path / ".local" / "state" / "browser-fetch-router" / "cost.db")
    assert ledger.session_total("bfr-cloud-ok") == pytest.approx(0.18)


def test_cloud_reported_cost_settles_reservation_without_release_gap(
    tmp_path, monkeypatch
):
    from browser_fetch_router import interactive
    from browser_fetch_router.cost import CostLedger
    from browser_fetch_router.providers import browser_use_cloud

    def fake_run_task(**_kwargs):
        return {
            "status": "ok",
            "provider": "browser-use-cloud",
            "content_markdown": "Page title: Example Domain",
            "evidence": {
                "provider": "browser-use-cloud",
                "session_id": "remote-race",
                "remote_status": "stopped",
                "step_count": 1,
                "total_cost_usd": "0.18",
            },
        }

    original_release = CostLedger.release
    release_calls = []

    def racing_release(self, handle):
        released = original_release(self, handle)
        release_calls.append(handle)
        self.reserve(
            "bfr-cloud-race-other",
            "browser-use-cloud",
            0.20,
            request_cap=0.25,
            session_cap=0.25,
            daily_cap=0.30,
        )
        return released

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("BFR_SESSION_ID", "bfr-cloud-race")
    monkeypatch.setenv("BFR_HOSTED_BROWSER_DAILY_COST_CAP_USD", "0.30")
    monkeypatch.setenv("BROWSER_USE_API_KEY", "bu_secret")
    monkeypatch.setattr(browser_use_cloud, "run_task", fake_run_task)
    monkeypatch.setattr(CostLedger, "release", racing_release)

    result = interactive.run_interactive_browser(
        "Open https://example.com and report the page title",
        provider="cloud",
        allow_hosted_browser=True,
        max_cost_usd=0.25,
    )

    assert result["status"] == "ok"
    assert result["content_markdown"] == "Page title: Example Domain"
    assert release_calls == []
    ledger = CostLedger(tmp_path / ".local" / "state" / "browser-fetch-router" / "cost.db")
    assert ledger.session_total("bfr-cloud-race") == pytest.approx(0.18)
    assert ledger.session_total("bfr-cloud-race-other") == pytest.approx(0.0)


def test_cloud_respects_explicit_cost_cap_below_default(tmp_path, monkeypatch):
    from browser_fetch_router import interactive
    from browser_fetch_router.cost import CostLedger
    from browser_fetch_router.providers import browser_use_cloud

    calls = []

    def fake_run_task(**kwargs):
        calls.append(kwargs)
        return {
            "status": "ok",
            "provider": "browser-use-cloud",
            "content_markdown": "Page title: Example Domain",
            "evidence": {
                "provider": "browser-use-cloud",
                "session_id": "remote-low-cap",
                "remote_status": "stopped",
                "step_count": 1,
                "total_cost_usd": "0.04",
            },
        }

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("BFR_SESSION_ID", "bfr-cloud-low-cap")
    monkeypatch.setenv("BROWSER_USE_API_KEY", "bu_secret")
    monkeypatch.setattr(browser_use_cloud, "run_task", fake_run_task)

    result = interactive.run_interactive_browser(
        "Open https://example.com and report the page title",
        provider="cloud",
        allow_hosted_browser=True,
        max_steps=3,
        max_duration_sec=30,
        max_cost_usd=0.05,
    )

    assert result["status"] == "ok"
    assert calls[0]["max_cost_usd"] == pytest.approx(0.05)

    ledger = CostLedger(tmp_path / ".local" / "state" / "browser-fetch-router" / "cost.db")
    assert ledger.session_total("bfr-cloud-low-cap") == pytest.approx(0.04)


def test_cloud_success_without_reported_cost_releases_reservation(tmp_path, monkeypatch):
    from browser_fetch_router import interactive
    from browser_fetch_router.cost import CostLedger
    from browser_fetch_router.providers import browser_use_cloud

    def fake_run_task(**_kwargs):
        return {
            "status": "ok",
            "provider": "browser-use-cloud",
            "content_markdown": "Page title: Example Domain",
            "evidence": {
                "provider": "browser-use-cloud",
                "session_id": "remote-no-cost",
                "remote_status": "stopped",
                "step_count": 1,
            },
        }

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("BFR_SESSION_ID", "bfr-cloud-no-cost")
    monkeypatch.setenv("BROWSER_USE_API_KEY", "bu_secret")
    monkeypatch.setattr(browser_use_cloud, "run_task", fake_run_task)

    result = interactive.run_interactive_browser(
        "Open https://example.com and report the page title",
        provider="cloud",
        allow_hosted_browser=True,
        max_cost_usd=0.25,
    )

    assert result["status"] == "ok"
    ledger = CostLedger(tmp_path / ".local" / "state" / "browser-fetch-router" / "cost.db")
    assert ledger.session_total("bfr-cloud-no-cost") == pytest.approx(0.0)


def test_cloud_failed_provider_without_reported_cost_releases_reservation(tmp_path, monkeypatch):
    from browser_fetch_router import interactive
    from browser_fetch_router.cost import CostLedger
    from browser_fetch_router.providers import browser_use_cloud

    def fake_run_task(**_kwargs):
        return {
            "status": "provider_unavailable",
            "provider": "browser-use-cloud",
            "error": {"code": "browser_use_cloud_poll_failed"},
            "evidence": {
                "provider": "browser-use-cloud",
                "session_id": "remote-no-cost-failure",
                "remote_status": "running",
                "step_count": 1,
            },
        }

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("BFR_SESSION_ID", "bfr-cloud-no-cost-failure")
    monkeypatch.setenv("BROWSER_USE_API_KEY", "bu_secret")
    monkeypatch.setattr(browser_use_cloud, "run_task", fake_run_task)

    result = interactive.run_interactive_browser(
        "Open https://example.com and report the page title",
        provider="cloud",
        allow_hosted_browser=True,
        max_cost_usd=0.25,
    )

    assert result["status"] == "provider_unavailable"
    ledger = CostLedger(tmp_path / ".local" / "state" / "browser-fetch-router" / "cost.db")
    assert ledger.session_total("bfr-cloud-no-cost-failure") == pytest.approx(0.0)


def test_cloud_failed_provider_with_reported_cost_records_actual_cost(tmp_path, monkeypatch):
    from browser_fetch_router import interactive
    from browser_fetch_router.cost import CostLedger
    from browser_fetch_router.providers import browser_use_cloud

    def fake_run_task(**_kwargs):
        return {
            "status": "provider_unavailable",
            "provider": "browser-use-cloud",
            "error": {"code": "browser_use_cloud_max_steps_exceeded"},
            "evidence": {
                "provider": "browser-use-cloud",
                "session_id": "remote-step-cap",
                "remote_status": "stopped",
                "step_count": 3,
                "total_cost_usd": "0.07",
                "max_steps": 3,
            },
        }

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("BFR_SESSION_ID", "bfr-cloud-step-cap")
    monkeypatch.setenv("BROWSER_USE_API_KEY", "bu_secret")
    monkeypatch.setattr(browser_use_cloud, "run_task", fake_run_task)

    result = interactive.run_interactive_browser(
        "Open https://example.com and report the page title",
        provider="cloud",
        allow_hosted_browser=True,
        max_cost_usd=0.25,
    )

    assert result["status"] == "provider_unavailable"
    ledger = CostLedger(tmp_path / ".local" / "state" / "browser-fetch-router" / "cost.db")
    assert ledger.session_total("bfr-cloud-step-cap") == pytest.approx(0.07)


def test_cloud_provider_exception_releases_reservation(tmp_path, monkeypatch):
    from browser_fetch_router import interactive
    from browser_fetch_router.cost import CostLedger
    from browser_fetch_router.providers import browser_use_cloud

    def fake_run_task(**_kwargs):
        raise RuntimeError("provider transport crashed")

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("BFR_SESSION_ID", "bfr-cloud-exception")
    monkeypatch.setenv("BROWSER_USE_API_KEY", "bu_secret")
    monkeypatch.setattr(browser_use_cloud, "run_task", fake_run_task)

    result = interactive.run_interactive_browser(
        "Open https://example.com and report the page title",
        provider="cloud",
        allow_hosted_browser=True,
        max_cost_usd=0.25,
    )

    assert result["status"] == "provider_unavailable"
    assert result["error"]["code"] == "browser_use_cloud_exception"
    ledger = CostLedger(tmp_path / ".local" / "state" / "browser-fetch-router" / "cost.db")
    assert ledger.session_total("bfr-cloud-exception") == pytest.approx(0.0)


def test_cloud_provider_import_error_releases_reservation(tmp_path, monkeypatch):
    from browser_fetch_router import interactive
    from browser_fetch_router.cost import CostLedger

    real_import = builtins.__import__

    def fake_import(name, globals=None, locals=None, fromlist=(), level=0):
        if name == "browser_fetch_router.providers" and "browser_use_cloud" in fromlist:
            raise ImportError("browser use provider missing")
        return real_import(name, globals, locals, fromlist, level)

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("BFR_SESSION_ID", "bfr-cloud-import-error")
    monkeypatch.setenv("BROWSER_USE_API_KEY", "bu_secret")
    monkeypatch.setattr(builtins, "__import__", fake_import)

    result = interactive.run_interactive_browser(
        "Open https://example.com and report the page title",
        provider="cloud",
        allow_hosted_browser=True,
        max_cost_usd=0.25,
    )

    assert result["status"] == "provider_unavailable"
    assert result["error"]["code"] == "browser_use_cloud_exception"
    ledger = CostLedger(tmp_path / ".local" / "state" / "browser-fetch-router" / "cost.db")
    assert ledger.session_total("bfr-cloud-import-error") == pytest.approx(0.0)


def test_cloud_session_cap_blocks_second_call_before_provider(tmp_path, monkeypatch):
    from browser_fetch_router import interactive
    from browser_fetch_router.cost import CostLedger
    from browser_fetch_router.providers import browser_use_cloud

    calls = []

    def fake_run_task(**kwargs):
        calls.append(kwargs)
        return {
            "status": "ok",
            "provider": "browser-use-cloud",
            "content_markdown": "Page title: Example Domain",
            "evidence": {
                "provider": "browser-use-cloud",
                "session_id": f"remote-{len(calls)}",
                "remote_status": "stopped",
                "step_count": 1,
                "total_cost_usd": "0.18",
            },
        }

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("BFR_SESSION_ID", "bfr-cloud-cumulative")
    monkeypatch.setenv("BROWSER_USE_API_KEY", "bu_secret")
    monkeypatch.setattr(browser_use_cloud, "run_task", fake_run_task)

    first = interactive.run_interactive_browser(
        "Open https://example.com and report the page title",
        provider="cloud",
        allow_hosted_browser=True,
        max_cost_usd=0.25,
    )
    second = interactive.run_interactive_browser(
        "Open https://example.com and report the page title",
        provider="cloud",
        allow_hosted_browser=True,
        max_cost_usd=0.25,
    )

    assert first["status"] == "ok"
    assert second["status"] == "cost_cap_exceeded"
    assert second["evidence"]["reason"] == "paid_session_disabled_or_cap_exceeded"
    assert len(calls) == 1

    ledger = CostLedger(tmp_path / ".local" / "state" / "browser-fetch-router" / "cost.db")
    assert ledger.session_total("bfr-cloud-cumulative") == pytest.approx(0.18)
    assert ledger.is_paid_disabled("bfr-cloud-cumulative")


def test_cloud_default_daily_cap_allows_fresh_session_after_prior_cost(tmp_path, monkeypatch):
    from browser_fetch_router import interactive
    from browser_fetch_router.cost import CostLedger
    from browser_fetch_router.providers import browser_use_cloud

    calls = []

    def fake_run_task(**kwargs):
        calls.append(kwargs)
        return {
            "status": "ok",
            "provider": "browser-use-cloud",
            "content_markdown": "Page title: Example Domain",
            "evidence": {
                "provider": "browser-use-cloud",
                "session_id": f"remote-{len(calls)}",
                "remote_status": "stopped",
                "step_count": 1,
                "total_cost_usd": "0.18",
            },
        }

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("BROWSER_USE_API_KEY", "bu_secret")
    monkeypatch.setattr(browser_use_cloud, "run_task", fake_run_task)

    monkeypatch.setenv("BFR_SESSION_ID", "bfr-cloud-day-a")
    first = interactive.run_interactive_browser(
        "Open https://example.com and report the page title",
        provider="cloud",
        allow_hosted_browser=True,
        max_cost_usd=0.25,
    )

    monkeypatch.setenv("BFR_SESSION_ID", "bfr-cloud-day-b")
    second = interactive.run_interactive_browser(
        "Open https://example.com and report the page title",
        provider="cloud",
        allow_hosted_browser=True,
        max_cost_usd=0.25,
    )

    assert first["status"] == "ok"
    assert second["status"] == "ok"
    assert len(calls) == 2

    ledger = CostLedger(tmp_path / ".local" / "state" / "browser-fetch-router" / "cost.db")
    assert ledger.session_total("bfr-cloud-day-a") == pytest.approx(0.18)
    assert ledger.session_total("bfr-cloud-day-b") == pytest.approx(0.18)


def test_cloud_cost_guard_ignores_parallel_spend_in_same_session(tmp_path, monkeypatch):
    """A read-web Parallel row in the same BFR_SESSION_ID must not push the
    hosted reservation over its session cap or lock the session out."""
    from browser_fetch_router import interactive
    from browser_fetch_router.cost import CostLedger
    from browser_fetch_router.providers import browser_use_cloud

    calls = []

    def fake_run_task(**kwargs):
        calls.append(kwargs)
        return {
            "status": "ok",
            "provider": "browser-use-cloud",
            "content_markdown": "Page title: Example Domain",
            "evidence": {
                "provider": "browser-use-cloud",
                "session_id": "remote-1",
                "remote_status": "stopped",
                "step_count": 1,
                "total_cost_usd": "0.18",
            },
        }

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("BFR_SESSION_ID", "bfr-shared-task")
    monkeypatch.setenv("BROWSER_USE_API_KEY", "bu_secret")
    monkeypatch.setattr(browser_use_cloud, "run_task", fake_run_task)

    ledger = CostLedger(tmp_path / ".local" / "state" / "browser-fetch-router" / "cost.db")
    assert ledger.reserve(
        "bfr-shared-task",
        "parallel",
        0.001,
        request_cap=0.001,
        session_cap=0.05,
        daily_cap=0.5,
        pool=frozenset({"parallel"}),
        session_lockout=False,
    )

    result = interactive.run_interactive_browser(
        "Open https://example.com and report the page title",
        provider="cloud",
        allow_hosted_browser=True,
        max_cost_usd=0.25,
    )

    assert result["status"] == "ok"
    assert len(calls) == 1
    assert not ledger.is_paid_disabled("bfr-shared-task")
    assert ledger.session_total("bfr-shared-task") == pytest.approx(0.181)


def test_cloud_configured_daily_cap_blocks_cross_session_call_before_provider(tmp_path, monkeypatch):
    from browser_fetch_router import interactive
    from browser_fetch_router.cost import CostLedger
    from browser_fetch_router.providers import browser_use_cloud

    calls = []

    def fake_run_task(**kwargs):
        calls.append(kwargs)
        return {
            "status": "ok",
            "provider": "browser-use-cloud",
            "content_markdown": "Page title: Example Domain",
            "evidence": {
                "provider": "browser-use-cloud",
                "session_id": f"remote-{len(calls)}",
                "remote_status": "stopped",
                "step_count": 1,
                "total_cost_usd": "0.18",
            },
        }

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("BROWSER_USE_API_KEY", "bu_secret")
    monkeypatch.setenv("BFR_HOSTED_BROWSER_DAILY_COST_CAP_USD", "0.25")
    monkeypatch.setattr(browser_use_cloud, "run_task", fake_run_task)

    monkeypatch.setenv("BFR_SESSION_ID", "bfr-cloud-day-capped-a")
    first = interactive.run_interactive_browser(
        "Open https://example.com and report the page title",
        provider="cloud",
        allow_hosted_browser=True,
        max_cost_usd=0.25,
    )

    monkeypatch.setenv("BFR_SESSION_ID", "bfr-cloud-day-capped-b")
    second = interactive.run_interactive_browser(
        "Open https://example.com and report the page title",
        provider="cloud",
        allow_hosted_browser=True,
        max_cost_usd=0.25,
    )

    assert first["status"] == "ok"
    assert second["status"] == "cost_cap_exceeded"
    assert second["evidence"]["reason"] == "paid_session_disabled_or_cap_exceeded"
    assert len(calls) == 1

    ledger = CostLedger(tmp_path / ".local" / "state" / "browser-fetch-router" / "cost.db")
    assert ledger.session_total("bfr-cloud-day-capped-a") == pytest.approx(0.18)
    assert ledger.session_total("bfr-cloud-day-capped-b") == pytest.approx(0.0)


def test_cloud_reported_cost_equal_to_cap_is_recorded(tmp_path, monkeypatch):
    from browser_fetch_router import interactive
    from browser_fetch_router.cost import CostLedger
    from browser_fetch_router.providers import browser_use_cloud

    def fake_run_task(**_kwargs):
        return {
            "status": "ok",
            "provider": "browser-use-cloud",
            "content_markdown": "Page title: Example Domain",
            "evidence": {
                "provider": "browser-use-cloud",
                "session_id": "remote-boundary",
                "remote_status": "stopped",
                "step_count": 1,
                "total_cost_usd": "0.25",
            },
        }

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("BFR_SESSION_ID", "bfr-cloud-boundary")
    monkeypatch.setenv("BROWSER_USE_API_KEY", "bu_secret")
    monkeypatch.setattr(browser_use_cloud, "run_task", fake_run_task)

    result = interactive.run_interactive_browser(
        "Open https://example.com and report the page title",
        provider="cloud",
        allow_hosted_browser=True,
        max_cost_usd=0.25,
    )

    assert result["status"] == "ok"
    ledger = CostLedger(tmp_path / ".local" / "state" / "browser-fetch-router" / "cost.db")
    assert ledger.session_total("bfr-cloud-boundary") == pytest.approx(0.25)


def test_cloud_provider_overrun_returns_cost_cap_and_disables_session(tmp_path, monkeypatch):
    from browser_fetch_router import interactive
    from browser_fetch_router.cost import CostLedger
    from browser_fetch_router.providers import browser_use_cloud

    calls = []

    def fake_run_task(**kwargs):
        calls.append(kwargs)
        return {
            "status": "ok",
            "provider": "browser-use-cloud",
            "content_markdown": "over budget output",
            "evidence": {
                "provider": "browser-use-cloud",
                "session_id": "remote-overrun",
                "remote_status": "stopped",
                "step_count": 1,
                "total_cost_usd": "0.30",
            },
        }

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("BFR_SESSION_ID", "bfr-cloud-overrun")
    monkeypatch.setenv("BROWSER_USE_API_KEY", "bu_secret")
    monkeypatch.setattr(browser_use_cloud, "run_task", fake_run_task)

    result = interactive.run_interactive_browser(
        "open page https://example.com and report the title",
        provider="cloud",
        allow_hosted_browser=True,
        max_cost_usd=0.25,
    )

    assert result["status"] == "cost_cap_exceeded"
    assert result["error"]["code"] == "cost_cap_exceeded"
    assert result["evidence"]["reported_total_cost_usd"] == "0.30"
    assert result["evidence"]["max_cost_usd"] == pytest.approx(0.25)
    assert len(calls) == 1

    result = interactive.run_interactive_browser(
        "open page https://example.com and report the title",
        provider="cloud",
        allow_hosted_browser=True,
        max_cost_usd=0.25,
    )

    assert result["status"] == "cost_cap_exceeded"
    assert len(calls) == 1
    ledger = CostLedger(tmp_path / ".local" / "state" / "browser-fetch-router" / "cost.db")
    assert ledger.is_paid_disabled("bfr-cloud-overrun")


def test_cloud_failed_provider_result_still_enforces_reported_overrun(tmp_path, monkeypatch):
    from browser_fetch_router import interactive
    from browser_fetch_router.cost import CostLedger
    from browser_fetch_router.providers import browser_use_cloud

    def fake_run_task(**_kwargs):
        return {
            "status": "provider_unavailable",
            "provider": "browser-use-cloud",
            "error": {"code": "browser_use_cloud_timed_out"},
            "evidence": {
                "provider": "browser-use-cloud",
                "session_id": "remote-timeout",
                "remote_status": "timed_out",
                "step_count": 2,
                "total_cost_usd": "0.31",
            },
        }

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("BFR_SESSION_ID", "bfr-cloud-failed-overrun")
    monkeypatch.setenv("BROWSER_USE_API_KEY", "bu_secret")
    monkeypatch.setattr(browser_use_cloud, "run_task", fake_run_task)

    result = interactive.run_interactive_browser(
        "open page https://example.com and report the title",
        provider="cloud",
        allow_hosted_browser=True,
        max_cost_usd=0.25,
    )

    assert result["status"] == "cost_cap_exceeded"
    assert result["evidence"]["reported_total_cost_usd"] == "0.31"
    ledger = CostLedger(tmp_path / ".local" / "state" / "browser-fetch-router" / "cost.db")
    assert ledger.is_paid_disabled("bfr-cloud-failed-overrun")


@pytest.mark.parametrize(
    ("broken", "reason"),
    [
        ("mirror_locked", "mirror_lock_timeout"),
        ("ledger_locked", "ledger_busy"),
        ("init_locked", "ledger_busy"),
        ("mirror", "mirror_io_error"),
        ("mirror_fifo", "mirror_io_error"),
        ("ledger", "ledger_unavailable"),
    ],
)
@pytest.mark.parametrize("provider", ["browserbase", "cloud"])
def test_hosted_cost_controls_unavailable_blocks_dispatch(
    tmp_path,
    monkeypatch,
    fail_if_blocked,
    provider,
    broken,
    reason,
):
    import fcntl
    import os
    import sqlite3
    from contextlib import closing

    from browser_fetch_router import cost, interactive
    from browser_fetch_router.paths import state_dir
    from browser_fetch_router.providers import browser_use_cloud

    calls = []

    def fake_run_task(**kwargs):
        calls.append(kwargs)
        return {"status": "ok", "provider": provider, "evidence": {}}

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("BFR_SESSION_ID", "bfr-hosted-broken")
    monkeypatch.setenv("BROWSERBASE_API_KEY", "bb_secret")
    monkeypatch.setenv("BROWSER_USE_API_KEY", "bu_secret")
    monkeypatch.setitem(
        sys.modules,
        "browser_fetch_router.providers.browserbase_stagehand",
        types.SimpleNamespace(run_task=fake_run_task),
    )
    monkeypatch.setattr(browser_use_cloud, "run_task", fake_run_task)

    mirror = state_dir() / "cost.jsonl"
    holder = None
    db_holder = None
    init_holder = None
    if broken == "ledger_locked":
        # Another writer holds the cost.db write lock past the busy timeout,
        # shortened here from the 10 s default for the reservation only.
        real_connect = cost._connect

        def short_busy_connect(path, *, timeout_seconds=0.05, deadline_monotonic=None):
            return real_connect(
                path,
                timeout_seconds=timeout_seconds,
                deadline_monotonic=deadline_monotonic,
            )

        cost.CostLedger(state_dir() / "cost.db")
        db_holder = sqlite3.connect(state_dir() / "cost.db", isolation_level=None)
        db_holder.execute("BEGIN IMMEDIATE")
        monkeypatch.setattr(cost, "_connect", short_busy_connect)
    elif broken == "init_locked":
        # Another process holds the store's init lock past the deadline,
        # shortened here from the 10 s default.
        from browser_fetch_router.paths import SentinelLock

        real_init = cost._initialize_cost_store
        monkeypatch.setattr(
            cost,
            "_initialize_cost_store",
            lambda path: real_init(path, timeout_seconds=0.05),
        )
        init_holder = SentinelLock(state_dir() / ".cost.db.init.lock")
        init_holder.__enter__()
    elif broken == "mirror_locked":
        # Another writer holds the cost.jsonl flock past the bounded wait.
        # flock conflicts between separate open file descriptions, so a
        # second fd in this process stands in for it.
        mirror.parent.mkdir(parents=True, exist_ok=True)
        mirror.write_bytes(b"")
        monkeypatch.setattr(cost, "MIRROR_LOCK_TIMEOUT_SECONDS", 0.05)
        holder = os.open(mirror, os.O_RDWR)
        fcntl.flock(holder, fcntl.LOCK_EX)
    elif broken == "mirror":
        # A directory where the audit mirror belongs makes the durable
        # append fail with a real OSError after the row is inserted.
        mirror.mkdir(parents=True)
    elif broken == "mirror_fifo":
        # A FIFO with no reader: a blocking open for writing would wait
        # forever while the cost.db write lock is held.
        mirror.parent.mkdir(parents=True, exist_ok=True)
        os.mkfifo(mirror, 0o600)
    else:
        def unavailable(*_args, **_kwargs):
            raise cost.CostStoreUnavailable("ledger_unavailable")

        monkeypatch.setattr(interactive, "CostLedger", unavailable)

    try:
        with fail_if_blocked():
            result = interactive.run_interactive_browser(
                "Open https://example.com and report the page title",
                provider=provider,
                allow_hosted_browser=True,
                max_cost_usd=0.25,
            )
    finally:
        if holder is not None:
            os.close(holder)
        if init_holder is not None:
            init_holder.__exit__(None, None, None)
        if db_holder is not None:
            db_holder.execute("ROLLBACK")
            db_holder.close()

    expected_provider = "browserbase" if provider == "browserbase" else "browser-use-cloud"
    assert result["status"] == "tool_setup_failed"
    assert result["error"]["code"] == "hosted_cost_controls_unavailable"
    assert result["evidence"] == {
        "provider": expected_provider,
        "session_id": "bfr-hosted-broken",
        "reason": reason,
    }
    assert calls == []
    db_path = state_dir() / "cost.db"
    if db_path.exists():
        with closing(sqlite3.connect(db_path)) as conn:
            assert conn.execute("SELECT COUNT(*) FROM costs").fetchone()[0] == 0
    else:
        # The store was never opened: replaced, or its init lock held.
        assert broken in {"ledger", "init_locked"}


def _install_fake_hosted_providers(monkeypatch, calls):
    from browser_fetch_router.providers import browser_use_cloud

    def fake_run_task(**kwargs):
        calls.append(kwargs)
        return {"status": "ok", "provider": "fake", "evidence": {}}

    monkeypatch.setenv("BROWSERBASE_API_KEY", "bb_secret")
    monkeypatch.setenv("BROWSER_USE_API_KEY", "bu_secret")
    monkeypatch.setitem(
        sys.modules,
        "browser_fetch_router.providers.browserbase_stagehand",
        types.SimpleNamespace(run_task=fake_run_task),
    )
    monkeypatch.setattr(browser_use_cloud, "run_task", fake_run_task)


@pytest.mark.parametrize("session", ["unset", "generated"])
@pytest.mark.parametrize("provider", ["browserbase", "cloud"])
def test_hosted_browser_requires_callers_session_id(
    tmp_path, monkeypatch, provider, session
):
    """Hosted spend is capped per session. Without the caller's
    BFR_SESSION_ID (unset, or an id generated earlier in this process,
    which names one CLI call) the hosted call is refused with a usage error
    naming BFR_SESSION_ID before the ledger is touched."""
    import os

    from browser_fetch_router import interactive
    from browser_fetch_router.paths import state_dir
    from browser_fetch_router.session import current_session_id

    calls = []
    monkeypatch.setenv("HOME", str(tmp_path))
    _install_fake_hosted_providers(monkeypatch, calls)
    if session == "generated":
        generated = current_session_id()
        assert os.environ["BFR_SESSION_ID"] == generated

    result = interactive.run_interactive_browser(
        "Open https://example.com and report the page title",
        provider=provider,
        allow_hosted_browser=True,
        max_steps=3,
        max_duration_sec=30,
        max_cost_usd=0.25,
    )

    assert result["status"] == "usage_error"
    assert result["error"]["code"] == "hosted_session_id_missing"
    assert result["error"]["env"] == "BFR_SESSION_ID"
    assert calls == []
    assert not (state_dir() / "cost.db").exists()
    assert not (state_dir() / "cost.jsonl").exists()


def test_cli_hosted_browser_without_session_id_is_usage_error(
    tmp_path, monkeypatch, capsys
):
    import json

    from browser_fetch_router import cli
    from browser_fetch_router.paths import state_dir
    from browser_fetch_router.status import STATUS_EXIT_CODES

    calls = []
    monkeypatch.setenv("HOME", str(tmp_path))
    _install_fake_hosted_providers(monkeypatch, calls)

    rc = cli.main([
        "interactive-browser",
        "Open https://example.com and report the page title",
        "--provider", "browserbase",
        "--allow-hosted-browser",
        "--max-cost-usd", "0.25",
        "--json",
    ])

    payload = json.loads(capsys.readouterr().out)
    assert rc == STATUS_EXIT_CODES["usage_error"]
    assert payload["status"] == "usage_error"
    assert payload["error"]["code"] == "hosted_session_id_missing"
    assert payload["error"]["env"] == "BFR_SESSION_ID"
    assert calls == []
    assert not (state_dir() / "cost.db").exists()



# --------- Ledger failures after a hosted call was dispatched ---------------
#
# Each test breaks the ledger only once the provider is running, so the
# reservation succeeds and the fault hits the release / settle /
# disable_session that follows the paid call.


def _hosted_provider_id(provider: str) -> str:
    return "browserbase" if provider == "browserbase" else "browser-use-cloud"


def _install_hosted_provider(monkeypatch, tmp_path, session_id, run_task):
    from browser_fetch_router.providers import browser_use_cloud

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("BFR_SESSION_ID", session_id)
    monkeypatch.setenv("BROWSERBASE_API_KEY", "bb_secret")
    monkeypatch.setenv("BROWSER_USE_API_KEY", "bu_secret")
    monkeypatch.setitem(
        sys.modules,
        "browser_fetch_router.providers.browserbase_stagehand",
        types.SimpleNamespace(run_task=run_task),
    )
    monkeypatch.setattr(browser_use_cloud, "run_task", run_task)


def _run_hosted(provider):
    from browser_fetch_router import interactive

    return interactive.run_interactive_browser(
        "Open https://example.com and report the page title",
        provider=provider,
        allow_hosted_browser=True,
        max_cost_usd=0.25,
    )


def _break_cost_mirror():
    """Replace cost.jsonl with a directory: every later mirror append then
    fails with a real OSError after its cost.db COMMIT."""
    from browser_fetch_router.paths import state_dir

    mirror = state_dir() / "cost.jsonl"
    mirror.unlink()
    mirror.mkdir()


def _repair_cost_mirror():
    from browser_fetch_router.paths import state_dir

    (state_dir() / "cost.jsonl").rmdir()


def _raise_sqlite_busy(*_args, **_kwargs):
    """A lock held past the timeout: cost_controls_failure_reason says
    "ledger_busy"."""
    import sqlite3

    exc = sqlite3.OperationalError("database is locked")
    exc.sqlite_errorcode = sqlite3.SQLITE_BUSY
    raise exc


def _raise_sqlite_unavailable(*_args, **_kwargs):
    """A store that needs repair: "ledger_unavailable"."""
    import sqlite3

    raise sqlite3.DatabaseError("database disk image is malformed")


def _ledger():
    from browser_fetch_router.cost import CostLedger
    from browser_fetch_router.paths import state_dir

    return CostLedger(state_dir() / "cost.db")


def test_overrun_disables_session_before_release_when_mirror_fails(tmp_path, monkeypatch):
    calls = []

    def run_task(**kwargs):
        calls.append(kwargs)
        _break_cost_mirror()
        return {
            "status": "ok",
            "provider": "browser-use-cloud",
            "content_markdown": "over budget output",
            "evidence": {"provider": "browser-use-cloud", "total_cost_usd": "0.30"},
        }

    _install_hosted_provider(monkeypatch, tmp_path, "bfr-overrun-mirror", run_task)

    result = _run_hosted("cloud")

    assert result["status"] == "cost_cap_exceeded"
    assert result["evidence"]["reason"] == "provider_reported_overrun"
    assert result["evidence"]["reported_total_cost_usd"] == "0.30"
    # release COMMITs its DELETE, then its mirror append fails.
    assert result["evidence"]["reservation_release_failed"] is True
    assert result["evidence"]["ledger_failure_reason"] == "mirror_io_error"
    assert result.get("content_markdown") is None
    ledger = _ledger()
    assert ledger.is_paid_disabled("bfr-overrun-mirror")
    assert ledger.session_total("bfr-overrun-mirror") == pytest.approx(0.0)

    # With the mirror repaired, the disabled session refuses before dispatch.
    _repair_cost_mirror()
    second = _run_hosted("cloud")
    assert second["status"] == "cost_cap_exceeded"
    assert len(calls) == 1


def test_overrun_keeps_reservation_when_session_cannot_be_disabled(tmp_path, monkeypatch):
    from browser_fetch_router.cost import CostLedger

    calls = []
    released = []

    def run_task(**kwargs):
        calls.append(kwargs)
        return {
            "status": "ok",
            "provider": "browser-use-cloud",
            "evidence": {"provider": "browser-use-cloud", "total_cost_usd": "0.30"},
        }

    original_release = CostLedger.release

    def spy_release(self, handle):
        released.append(handle)
        return original_release(self, handle)

    _install_hosted_provider(monkeypatch, tmp_path, "bfr-overrun-no-disable", run_task)
    monkeypatch.setattr(CostLedger, "disable_session", _raise_sqlite_busy)
    monkeypatch.setattr(CostLedger, "release", spy_release)

    result = _run_hosted("cloud")

    assert result["status"] == "tool_setup_failed"
    assert result["error"]["code"] == "hosted_cost_controls_unavailable"
    assert "paid call was dispatched" in result["error"]["message"]
    assert result["evidence"]["paid_call_dispatched"] is True
    assert result["evidence"]["session_disabled"] is False
    # `reason` says why the session could not be disabled.
    assert result["evidence"]["reason"] == "ledger_busy"
    assert result["evidence"]["cost_cap_reason"] == "provider_reported_overrun"
    assert result["evidence"]["reported_total_cost_usd"] == "0.30"
    assert released == []
    ledger = _ledger()
    assert not ledger.is_paid_disabled("bfr-overrun-no-disable")
    # The kept reservation still counts, so the next call is refused
    # before dispatch even though the session was never disabled.
    assert ledger.session_total("bfr-overrun-no-disable") == pytest.approx(0.25)
    second = _run_hosted("cloud")
    assert second["status"] == "cost_cap_exceeded"
    assert len(calls) == 1


@pytest.mark.parametrize("provider_status", ["ok", "provider_unavailable"])
def test_settle_mirror_failure_disables_session(tmp_path, monkeypatch, provider_status):
    calls = []

    def run_task(**kwargs):
        calls.append(kwargs)
        _break_cost_mirror()
        return {
            "status": provider_status,
            "provider": "browser-use-cloud",
            "content_markdown": "Page title: Example Domain",
            "evidence": {"provider": "browser-use-cloud", "total_cost_usd": "0.18"},
        }

    _install_hosted_provider(monkeypatch, tmp_path, "bfr-settle-mirror", run_task)

    result = _run_hosted("cloud")

    assert result["status"] == "cost_cap_exceeded"
    assert result["evidence"]["reason"] == "cost_record_failed"
    assert result["evidence"]["ledger_operation"] == "settle"
    assert result["evidence"]["ledger_failure_reason"] == "mirror_io_error"
    ledger = _ledger()
    assert ledger.is_paid_disabled("bfr-settle-mirror")
    # settle COMMITted before its mirror append failed.
    assert ledger.session_total("bfr-settle-mirror") == pytest.approx(0.18)


def test_settle_and_disable_failure_reports_cost_controls_unavailable(tmp_path, monkeypatch):
    from browser_fetch_router.cost import CostLedger

    def run_task(**_kwargs):
        monkeypatch.setattr(CostLedger, "settle", _raise_sqlite_unavailable)
        monkeypatch.setattr(CostLedger, "disable_session", _raise_sqlite_busy)
        return {
            "status": "ok",
            "provider": "browser-use-cloud",
            "evidence": {"provider": "browser-use-cloud", "total_cost_usd": "0.18"},
        }

    _install_hosted_provider(monkeypatch, tmp_path, "bfr-settle-sqlite", run_task)

    result = _run_hosted("cloud")

    assert result["status"] == "tool_setup_failed"
    assert result["error"]["code"] == "hosted_cost_controls_unavailable"
    assert result["evidence"] == {
        "provider": "browser-use-cloud",
        "session_id": "bfr-settle-sqlite",
        "reason": "ledger_busy",
        "paid_call_dispatched": True,
        "session_disabled": False,
        "cost_cap_reason": "cost_record_failed",
        "ledger_operation": "settle",
        "ledger_failure_reason": "ledger_unavailable",
    }
    # The unsettled reservation still holds the call's full cap.
    assert _ledger().session_total("bfr-settle-sqlite") == pytest.approx(0.25)


def test_settle_without_reservation_row_disables_session(tmp_path, monkeypatch):
    """`settle` returns False, without raising, when the reservation row is
    gone: the reported cost is not recorded, so the session is disabled."""
    import sqlite3
    from contextlib import closing

    from browser_fetch_router.paths import state_dir

    calls = []

    def run_task(**kwargs):
        calls.append(kwargs)
        with closing(sqlite3.connect(state_dir() / "cost.db")) as conn:
            conn.execute("DELETE FROM costs")
            conn.commit()
        return {
            "status": "ok",
            "provider": "browser-use-cloud",
            "content_markdown": "Page title: Example Domain",
            "evidence": {"provider": "browser-use-cloud", "total_cost_usd": "0.18"},
        }

    _install_hosted_provider(monkeypatch, tmp_path, "bfr-settle-missing", run_task)

    result = _run_hosted("cloud")

    assert result["status"] == "cost_cap_exceeded"
    assert result["evidence"]["reason"] == "cost_record_failed"
    assert result["evidence"]["ledger_operation"] == "settle"
    assert result["evidence"]["reservation_missing"] is True
    assert "ledger_failure_reason" not in result["evidence"]
    assert _ledger().is_paid_disabled("bfr-settle-missing")
    second = _run_hosted("cloud")
    assert second["status"] == "cost_cap_exceeded"
    assert len(calls) == 1


# Each case reaches a different `ledger.release` after dispatch:
# cloud success without a reported cost, a failed provider result without
# one, and a provider exception for each provider.
RELEASE_CASES = [
    ("cloud", "ok"),
    ("cloud", "provider_unavailable"),
    ("browserbase", "provider_unavailable"),
    ("cloud", "exception"),
    ("browserbase", "exception"),
]


@pytest.mark.parametrize("fault", ["mirror", "sqlite"])
@pytest.mark.parametrize(("provider", "outcome"), RELEASE_CASES)
def test_release_failure_after_dispatch_disables_session(
    tmp_path, monkeypatch, provider, outcome, fault
):
    from browser_fetch_router.cost import CostLedger

    calls = []
    session_id = f"bfr-release-{provider}-{outcome}-{fault}"

    def run_task(**kwargs):
        calls.append(kwargs)
        if fault == "mirror":
            _break_cost_mirror()
        else:
            monkeypatch.setattr(CostLedger, "release", _raise_sqlite_unavailable)
        if outcome == "exception":
            raise RuntimeError("provider transport crashed")
        return {
            "status": outcome,
            "provider": _hosted_provider_id(provider),
            "content_markdown": "Page title: Example Domain",
            "error": None if outcome == "ok" else {"code": "provider_failed"},
            "evidence": {"provider": _hosted_provider_id(provider)},
        }

    _install_hosted_provider(monkeypatch, tmp_path, session_id, run_task)

    result = _run_hosted(provider)

    assert result["status"] == "cost_cap_exceeded"
    assert result["provider"] == _hosted_provider_id(provider)
    assert result["evidence"]["reason"] == "cost_record_failed"
    assert result["evidence"]["ledger_operation"] == "release"
    assert result["evidence"]["ledger_failure_reason"] == (
        "mirror_io_error" if fault == "mirror" else "ledger_unavailable"
    )
    ledger = _ledger()
    assert ledger.is_paid_disabled(session_id)
    # A mirror failure comes after release COMMITs its DELETE; a sqlite
    # failure leaves the reservation in place.
    expected_total = 0.0 if fault == "mirror" else 0.25
    assert ledger.session_total(session_id) == pytest.approx(expected_total)

    if fault == "mirror":
        _repair_cost_mirror()
    second = _run_hosted(provider)
    assert second["status"] == "cost_cap_exceeded"
    assert len(calls) == 1


@pytest.mark.parametrize(("provider", "outcome"), RELEASE_CASES)
def test_release_and_disable_failure_reports_cost_controls_unavailable(
    tmp_path, monkeypatch, provider, outcome
):
    from browser_fetch_router.cost import CostLedger

    session_id = f"bfr-release-down-{provider}-{outcome}"

    def run_task(**_kwargs):
        monkeypatch.setattr(CostLedger, "release", _raise_sqlite_unavailable)
        monkeypatch.setattr(CostLedger, "disable_session", _raise_sqlite_busy)
        if outcome == "exception":
            raise RuntimeError("provider transport crashed")
        return {
            "status": outcome,
            "provider": _hosted_provider_id(provider),
            "error": None if outcome == "ok" else {"code": "provider_failed"},
            "evidence": {"provider": _hosted_provider_id(provider)},
        }

    _install_hosted_provider(monkeypatch, tmp_path, session_id, run_task)

    result = _run_hosted(provider)

    assert result["status"] == "tool_setup_failed"
    assert result["error"]["code"] == "hosted_cost_controls_unavailable"
    assert result["evidence"] == {
        "provider": _hosted_provider_id(provider),
        "session_id": session_id,
        "reason": "ledger_busy",
        "paid_call_dispatched": True,
        "session_disabled": False,
        "cost_cap_reason": "cost_record_failed",
        "ledger_operation": "release",
        "ledger_failure_reason": "ledger_unavailable",
    }
    assert _ledger().session_total(session_id) == pytest.approx(0.25)


def test_post_dispatch_mirror_lock_timeout_fails_closed(tmp_path, monkeypatch):
    import fcntl
    from browser_fetch_router import cost as cost_module
    from browser_fetch_router.paths import state_dir

    session_id = "bfr-post-dispatch-mirror-lock"
    monkeypatch.setattr(cost_module, "MIRROR_LOCK_TIMEOUT_SECONDS", 0.05)
    lock_holder = None

    def run_task(**_kwargs):
        nonlocal lock_holder
        mirror = state_dir() / "cost.jsonl"
        lock_holder = open(mirror, "a+b")
        fcntl.flock(lock_holder.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        return {
            "status": "ok",
            "provider": "browser-use-cloud",
            "content_markdown": "ok",
            "evidence": {"provider": "browser-use-cloud", "total_cost_usd": "0.10"},
        }

    _install_hosted_provider(monkeypatch, tmp_path, session_id, run_task)
    try:
        result = _run_hosted("cloud")
    finally:
        if lock_holder is not None:
            fcntl.flock(lock_holder.fileno(), fcntl.LOCK_UN)
            lock_holder.close()

    assert result["status"] == "cost_cap_exceeded"
    assert result["evidence"]["reason"] == "cost_record_failed"
    assert result["evidence"]["ledger_operation"] == "settle"
    assert result["evidence"]["ledger_failure_reason"] == "mirror_lock_timeout"
    assert _ledger().is_paid_disabled(session_id)


@pytest.mark.skipif(os.geteuid() == 0, reason="root bypasses POSIX chmod checks")
def test_post_dispatch_storage_permission_error_fails_closed_via_cli(
    tmp_path, monkeypatch, capsys
):
    from browser_fetch_router import cli
    from browser_fetch_router.paths import state_dir
    from browser_fetch_router.status import STATUS_EXIT_CODES

    session_id = "bfr-post-dispatch-perm"
    mirror = None

    def run_task(**_kwargs):
        nonlocal mirror
        mirror = state_dir() / "cost.jsonl"
        os.chmod(mirror, 0o400)
        return {
            "status": "ok",
            "provider": "browser-use-cloud",
            "content_markdown": "ok",
            "evidence": {"provider": "browser-use-cloud", "total_cost_usd": "0.10"},
        }

    _install_hosted_provider(monkeypatch, tmp_path, session_id, run_task)
    try:
        rc = cli.main(
            [
                "interactive-browser",
                "Open https://example.com and report the page title",
                "--provider",
                "cloud",
                "--allow-hosted-browser",
                "--json",
            ]
        )
        payload = json.loads(capsys.readouterr().out)
    finally:
        if mirror is not None and mirror.exists():
            os.chmod(mirror, 0o600)

    assert rc == STATUS_EXIT_CODES["cost_cap_exceeded"]
    assert payload["status"] == "cost_cap_exceeded"
    assert payload["evidence"]["reason"] == "cost_record_failed"
    assert payload["evidence"]["ledger_operation"] == "settle"
    assert payload["evidence"]["ledger_failure_reason"] == "mirror_io_error"
    assert _ledger().is_paid_disabled(session_id)


def test_overrun_disables_session_and_keeps_reservation_when_release_fails_in_sqlite(
    tmp_path, monkeypatch
):
    from browser_fetch_router.cost import CostLedger

    session_id = "bfr-overrun-release-sqlite"

    def run_task(**_kwargs):
        monkeypatch.setattr(CostLedger, "release", _raise_sqlite_unavailable)
        return {
            "status": "ok",
            "provider": "browser-use-cloud",
            "content_markdown": "over budget output",
            "evidence": {"provider": "browser-use-cloud", "total_cost_usd": "0.30"},
        }

    _install_hosted_provider(monkeypatch, tmp_path, session_id, run_task)

    result = _run_hosted("cloud")

    assert result["status"] == "cost_cap_exceeded"
    assert result["evidence"]["reason"] == "provider_reported_overrun"
    assert result["evidence"]["reservation_release_failed"] is True
    assert result["evidence"]["ledger_failure_reason"] == "ledger_unavailable"
    ledger = _ledger()
    assert ledger.is_paid_disabled(session_id)
    assert ledger.session_total(session_id) == pytest.approx(0.25)


def test_disable_readback_failure_stays_conservative_as_cost_controls_unavailable(
    tmp_path, monkeypatch
):
    from browser_fetch_router.cost import CostLedger

    session_id = "bfr-disable-readback-fail"

    def run_task(**_kwargs):
        monkeypatch.setattr(CostLedger, "settle", _raise_sqlite_unavailable)
        monkeypatch.setattr(CostLedger, "disable_session", _raise_sqlite_busy)
        monkeypatch.setattr(CostLedger, "is_paid_disabled", _raise_sqlite_unavailable)
        return {
            "status": "ok",
            "provider": "browser-use-cloud",
            "content_markdown": "ok",
            "evidence": {"provider": "browser-use-cloud", "total_cost_usd": "0.10"},
        }

    _install_hosted_provider(monkeypatch, tmp_path, session_id, run_task)

    result = _run_hosted("cloud")

    assert result["status"] == "tool_setup_failed"
    assert result["error"]["code"] == "hosted_cost_controls_unavailable"
    assert result["evidence"]["paid_call_dispatched"] is True
    assert result["evidence"]["session_disabled"] is False
    assert result["evidence"]["reason"] == "ledger_busy"
    assert result["evidence"]["cost_cap_reason"] == "cost_record_failed"
    assert result["evidence"]["ledger_operation"] == "settle"
    assert result["evidence"]["ledger_failure_reason"] == "ledger_unavailable"


def test_settle_missing_reservation_and_disable_failure_reports_cost_controls_unavailable(
    tmp_path, monkeypatch
):
    from browser_fetch_router.cost import CostLedger

    session_id = "bfr-settle-missing-disable-fail"

    def run_task(**_kwargs):
        monkeypatch.setattr(CostLedger, "settle", lambda self, handle, amount: False)
        monkeypatch.setattr(CostLedger, "disable_session", _raise_sqlite_busy)
        return {
            "status": "ok",
            "provider": "browser-use-cloud",
            "content_markdown": "ok",
            "evidence": {"provider": "browser-use-cloud", "total_cost_usd": "0.10"},
        }

    _install_hosted_provider(monkeypatch, tmp_path, session_id, run_task)

    result = _run_hosted("cloud")

    assert result["status"] == "tool_setup_failed"
    assert result["error"]["code"] == "hosted_cost_controls_unavailable"
    assert result["evidence"]["paid_call_dispatched"] is True
    assert result["evidence"]["session_disabled"] is False
    assert result["evidence"]["reason"] == "ledger_busy"
    assert result["evidence"]["cost_cap_reason"] == "cost_record_failed"
    assert result["evidence"]["ledger_operation"] == "settle"
    assert result["evidence"]["reservation_missing"] is True
