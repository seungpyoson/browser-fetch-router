from __future__ import annotations

import errno
import json
from pathlib import Path

import pytest

from browser_fetch_router import cli
from browser_fetch_router.doctor import run_doctor
from browser_fetch_router.install_agent import destination_for
from browser_fetch_router.paths import StoragePermissionError, ensure_private_dir
from browser_fetch_router.read_web import read_web
from browser_fetch_router.status import STATUS_EXIT_CODES


def test_ensure_private_dir_converts_permission_error_to_storage_error(
    tmp_path, monkeypatch
):
    target = tmp_path / "blocked"

    def raise_perm(self, *args, **kwargs):
        raise PermissionError(errno.EPERM, "Operation not permitted", str(self))

    monkeypatch.setattr(Path, "mkdir", raise_perm)

    with pytest.raises(StoragePermissionError) as exc_info:
        ensure_private_dir(target)
    assert exc_info.value.path == target


def test_ensure_private_dir_converts_seatbelt_file_exists_error_to_storage_error(
    tmp_path, monkeypatch
):
    target = tmp_path / "seatbelt-dir"

    def raise_exists(self, *args, **kwargs):
        raise FileExistsError(errno.EEXIST, "File exists", str(self))

    monkeypatch.setattr(Path, "mkdir", raise_exists)

    with pytest.raises(StoragePermissionError) as exc_info:
        ensure_private_dir(target)
    assert exc_info.value.path == target


def test_ensure_private_dir_preserves_file_exists_error_for_regular_file(tmp_path):
    regular_file = tmp_path / "not-a-dir"
    regular_file.write_text("file", encoding="utf-8")

    with pytest.raises(FileExistsError):
        ensure_private_dir(regular_file)


def test_doctor_returns_tool_setup_failed_not_exit_70_under_sandbox_restriction(
    tmp_path, monkeypatch, capsys
):
    monkeypatch.setenv("HOME", str(tmp_path))

    def raise_perm(path: Path) -> Path:
        raise StoragePermissionError(path)

    monkeypatch.setattr(
        "browser_fetch_router.paths.ensure_private_dir",
        raise_perm,
    )

    rc = cli.main(["doctor", "--json"])
    payload = json.loads(capsys.readouterr().out)

    assert rc == STATUS_EXIT_CODES["tool_setup_failed"]
    assert payload["status"] == "tool_setup_failed"
    assert payload["error"]["code"] == "sandbox_or_permission_denied"
    assert "remediation" in payload["error"]
    assert "blocked_path" in payload["error"]


def test_read_web_degrades_cache_when_cache_dir_is_unwritable(
    tmp_path, monkeypatch, capsys
):
    monkeypatch.setenv("HOME", str(tmp_path))

    def fail_cache_init(self, root: Path) -> None:
        raise PermissionError(errno.EPERM, "Operation not permitted", str(root))

    monkeypatch.setattr("browser_fetch_router.read_web.CacheStore.__init__", fail_cache_init)
    monkeypatch.setattr(
        "browser_fetch_router.read_web.fetch_jina",
        lambda url, ctx, **kwargs: {
            "status": "ok",
            "provider": "jina-reader",
            "title": "Example Domain",
            "content_markdown": "# Example Domain\n\nIllustrative examples.",
            "evidence": {"http_status": 200},
        },
    )

    payload = read_web("https://example.com", session_id="test-session")
    err = capsys.readouterr().err

    assert payload["status"] == "ok"
    assert payload["title"] == "Example Domain"
    assert "cache_disabled_permission_denied" in err


def test_read_web_strict_side_effects_returns_tool_setup_failed_when_cache_unwritable(
    tmp_path, monkeypatch, capsys
):
    monkeypatch.setenv("HOME", str(tmp_path))

    def fail_cache_init(self, root: Path) -> None:
        raise PermissionError(errno.EPERM, "Operation not permitted", str(root))

    monkeypatch.setattr("browser_fetch_router.read_web.CacheStore.__init__", fail_cache_init)

    rc = cli.main(["read-web", "https://example.com", "--strict-side-effects", "--json"])
    payload = json.loads(capsys.readouterr().out)

    assert rc == STATUS_EXIT_CODES["tool_setup_failed"]
    assert payload["status"] == "tool_setup_failed"
    assert payload["error"]["code"] == "sandbox_or_permission_denied"


def test_kimi_destination_detects_kimi_code_root_when_dot_kimi_absent(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("KIMI_HOME", raising=False)
    (tmp_path / ".kimi-code").mkdir()

    dest = destination_for("kimi")
    assert dest == tmp_path / ".kimi-code" / "skills" / "browser-fetch-router" / "SKILL.md"


def test_kimi_destination_prefers_dot_kimi_when_present(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("KIMI_HOME", raising=False)
    (tmp_path / ".kimi").mkdir()
    (tmp_path / ".kimi-code").mkdir()

    dest = destination_for("kimi")
    assert dest == tmp_path / ".kimi" / "skills" / "browser-fetch-router" / "SKILL.md"


def test_kimi_destination_respects_explicit_kimi_home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    custom = tmp_path / "custom-kimi"
    monkeypatch.setenv("KIMI_HOME", str(custom))
    (tmp_path / ".kimi-code").mkdir()

    dest = destination_for("kimi")
    assert dest == custom / "skills" / "browser-fetch-router" / "SKILL.md"


def test_doctor_reports_agent_adapter_parity_evidence(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("KIMI_HOME", raising=False)
    monkeypatch.delenv("CODEX_HOME", raising=False)
    monkeypatch.delenv("OPENCODE_HOME", raising=False)
    (tmp_path / ".kimi-code" / "skills" / "browser-fetch-router").mkdir(parents=True)
    (tmp_path / ".kimi-code" / "skills" / "browser-fetch-router" / "SKILL.md").write_text(
        "# kimi adapter\n", encoding="utf-8"
    )
    (tmp_path / ".agents" / "skills" / "read-web").mkdir(parents=True)
    (tmp_path / ".agents" / "skills" / "read-web" / "SKILL.md").write_text(
        "# shared read-web\n", encoding="utf-8"
    )

    payload = run_doctor()

    assert payload["status"] == "ok"
    adapters = payload["evidence"]["agent_adapters"]
    assert adapters["kimi"]["root"].endswith(".kimi-code")
    assert adapters["kimi"]["adapter_installed"] is True
    assert adapters["kimi"]["shared_read_web_available"] is True
    assert adapters["codex"]["adapter_installed"] is False
