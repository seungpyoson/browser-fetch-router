from __future__ import annotations

import errno
import json
import os
from pathlib import Path

import pytest

from browser_fetch_router import cli
from browser_fetch_router.doctor import _too_permissive, run_doctor
from browser_fetch_router.install_agent import destination_for, install_agent
from browser_fetch_router.paths import (
    SentinelLock,
    StoragePermissionError,
    append_durable_line,
    atomic_write_bytes,
    ensure_private_dir,
    read_json_dict,
)
from browser_fetch_router.read_web import _maybe_paid_fallback, read_web
from browser_fetch_router.status import STATUS_EXIT_CODES

SKIP_AS_ROOT = pytest.mark.skipif(
    os.geteuid() == 0, reason="root bypasses POSIX chmod permission checks"
)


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
    assert exc_info.value.errno == errno.EPERM
    assert str(exc_info.value).count(str(target)) == 1


def test_ensure_private_dir_converts_erofs_to_storage_error(tmp_path, monkeypatch):
    target = tmp_path / "ro-fs"

    def raise_erofs(self, *args, **kwargs):
        raise OSError(errno.EROFS, "Read-only file system", str(self))

    monkeypatch.setattr(Path, "mkdir", raise_erofs)

    with pytest.raises(StoragePermissionError) as exc_info:
        ensure_private_dir(target)
    assert exc_info.value.path == target
    assert exc_info.value.errno == errno.EROFS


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


def test_ensure_private_dir_preserves_file_exists_error_for_dangling_symlink_ancestor(
    tmp_path,
):
    dangling = tmp_path / "dangling"
    dangling.symlink_to(tmp_path / "missing-target")

    with pytest.raises(FileExistsError):
        ensure_private_dir(dangling / "nested")


@SKIP_AS_ROOT
def test_persistence_primitives_convert_permission_error_to_storage_error(tmp_path):
    ro_dir = tmp_path / "readonly"
    ro_dir.mkdir(mode=0o700)
    unreadable = ro_dir / "secret.json"
    unreadable.write_text("{}", encoding="utf-8")
    os.chmod(unreadable, 0o000)
    ro_dir.chmod(0o500)
    try:
        with pytest.raises(StoragePermissionError):
            with SentinelLock(ro_dir / "state.lock"):
                pass
        with pytest.raises(StoragePermissionError):
            append_durable_line(ro_dir / "audit.jsonl", b"{}\n")
        with pytest.raises(StoragePermissionError):
            atomic_write_bytes(ro_dir / "approvals.json", b"{}")
        with pytest.raises(StoragePermissionError):
            read_json_dict(unreadable)
    finally:
        ro_dir.chmod(0o700)
        os.chmod(unreadable, 0o600)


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


@SKIP_AS_ROOT
def test_too_permissive_raises_storage_permission_error_on_unreadable_parent(tmp_path):
    parent = tmp_path / "locked"
    parent.mkdir(mode=0o700)
    target = parent / "audit.jsonl"
    target.write_text("", encoding="utf-8")
    parent.chmod(0o000)
    try:
        with pytest.raises(StoragePermissionError):
            _too_permissive(target)
    finally:
        parent.chmod(0o700)


@SKIP_AS_ROOT
def test_doctor_handles_unreadable_cache_subdir_without_exit_70(
    tmp_path, monkeypatch, capsys
):
    monkeypatch.setenv("HOME", str(tmp_path))
    nested = tmp_path / ".cache" / "browser-fetch-router" / "web" / "ab"
    nested.mkdir(parents=True)
    entry = nested / "entry.json"
    entry.write_text("{}", encoding="utf-8")
    nested.chmod(0o400)
    try:
        rc = cli.main(["doctor", "--json"])
        payload = json.loads(capsys.readouterr().out)
    finally:
        nested.chmod(0o700)

    assert rc == STATUS_EXIT_CODES["tool_setup_failed"]
    assert payload["status"] == "tool_setup_failed"
    assert payload["error"]["code"] == "sandbox_or_permission_denied"
    assert payload["error"]["blocked_path"] == str(entry)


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


def test_read_web_strict_side_effects_does_not_fail_on_unwritable_cache(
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

    rc = cli.main(["read-web", "https://example.com", "--strict-side-effects", "--json"])
    captured = capsys.readouterr()
    payload = json.loads(captured.out)

    assert rc == STATUS_EXIT_CODES["ok"]
    assert payload["status"] == "ok"
    assert "cache_disabled_permission_denied" in captured.err


@SKIP_AS_ROOT
def test_read_web_preexisting_readonly_cache_with_paid_fallback_degrades_cleanly(
    tmp_path, monkeypatch, capsys
):
    monkeypatch.setenv("HOME", str(tmp_path))
    cache_root = tmp_path / ".cache" / "browser-fetch-router" / "web"
    cache_root.mkdir(parents=True)
    os.chmod(cache_root, 0o500)

    def block_chmod(self, mode):
        raise PermissionError(errno.EPERM, "Operation not permitted", str(self))

    monkeypatch.setattr(Path, "chmod", block_chmod)
    monkeypatch.setattr(
        "browser_fetch_router.read_web.fetch_jina",
        lambda url, ctx, **kwargs: {
            "status": "insufficient_content",
            "provider": "jina-reader",
            "error": {"code": "insufficient_content", "message": "low quality"},
        },
    )
    monkeypatch.setattr(
        "browser_fetch_router.read_web._capped_parallel_fetch",
        lambda url, ctx, **kwargs: {
            "status": "ok",
            "provider": "parallel",
            "title": "Parallel Fallback",
            "content_markdown": "Recovered content",
            "evidence": {"http_status": 200},
        },
    )

    try:
        payload = read_web(
            "https://example.com",
            session_id="11111111-1111-4111-8111-111111111111",
            allow_paid=True,
        )
        err = capsys.readouterr().err
    finally:
        os.chmod(cache_root, 0o700)

    assert payload["status"] == "ok"
    assert payload["provider"] == "parallel"
    assert "cache_disabled_permission_denied" in err


def test_read_web_regular_file_at_cache_root_not_misclassified_as_permission_error(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("HOME", str(tmp_path))
    cache_parent = tmp_path / ".cache" / "browser-fetch-router"
    cache_parent.mkdir(parents=True)
    (cache_parent / "web").write_text("not a directory", encoding="utf-8")

    with pytest.raises(FileExistsError):
        read_web("https://example.com", session_id="test-session")


def test_kimi_destination_detects_kimi_code_root_when_dot_kimi_absent(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("KIMI_HOME", raising=False)
    (tmp_path / ".kimi-code").mkdir()

    dest = destination_for("kimi")
    assert dest == tmp_path / ".kimi-code" / "skills" / "browser-fetch-router" / "SKILL.md"


def test_kimi_destination_falls_back_to_kimi_code_when_dot_kimi_is_regular_file(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("KIMI_HOME", raising=False)
    (tmp_path / ".kimi").write_text("file", encoding="utf-8")
    (tmp_path / ".kimi-code").mkdir()

    dest = destination_for("kimi")
    assert dest == tmp_path / ".kimi-code" / "skills" / "browser-fetch-router" / "SKILL.md"


def test_install_agent_kimi_writes_into_kimi_code_when_present(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("KIMI_HOME", raising=False)
    (tmp_path / ".kimi-code").mkdir()

    result = install_agent(
        "kimi",
        force=True,
        verification={"success": True, "failures": []},
    )

    expected = tmp_path / ".kimi-code" / "skills" / "browser-fetch-router" / "SKILL.md"
    assert result["status"] == "ok"
    assert expected.is_file()
    assert result["artifacts"] == [{"path": str(expected)}]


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

    payload = run_doctor()

    assert payload["status"] == "ok"
    adapters = payload["evidence"]["agent_adapters"]
    assert adapters["kimi"]["root"].endswith(".kimi-code")
    assert adapters["kimi"]["root_exists"] is True
    assert adapters["kimi"]["adapter_installed"] is True
    assert "shared_read_web_available" not in adapters["kimi"]
    assert adapters["codex"]["adapter_installed"] is False


@SKIP_AS_ROOT
def test_maybe_paid_fallback_degrades_when_shared_lock_permission_denied(
    tmp_path, monkeypatch, capsys
):
    from browser_fetch_router.cache import CacheStore

    cache_root = tmp_path / "web"
    cache = CacheStore(cache_root)
    os.chmod(cache_root, 0o500)

    def block_chmod(self, mode):
        raise PermissionError(errno.EPERM, "Operation not permitted", str(self))

    monkeypatch.setattr(Path, "chmod", block_chmod)
    monkeypatch.setattr(
        "browser_fetch_router.read_web._capped_parallel_fetch",
        lambda url, ctx, **kwargs: {
            "status": "ok",
            "provider": "parallel",
            "title": "Parallel Direct",
            "content_markdown": "Recovered content",
            "evidence": {"http_status": 200},
        },
    )

    try:
        result, already_shaped, fallback_cached = _maybe_paid_fallback(
            {"status": "insufficient_content", "provider": "jina-reader"},
            "https://example.com",
            "jina-reader",
            {"allow_paid": True, "session_id": "11111111-1111-4111-8111-111111111111"},
            primary_client=None,
            http_client=None,
            http_client_factory=None,
            cache=cache,
            cache_root=cache_root,
            shared_key="shared-key",
        )
        err = capsys.readouterr().err
    finally:
        os.chmod(cache_root, 0o700)

    assert result["status"] == "ok"
    assert result["provider"] == "parallel"
    assert already_shaped is False
    assert fallback_cached is False
    assert "cache_disabled_permission_denied" in err


@SKIP_AS_ROOT
def test_install_agent_reports_permission_denied_for_unreadable_agent_root(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("HOME", str(tmp_path))
    codex_dir = tmp_path / ".codex"
    codex_dir.mkdir(mode=0o700)
    monkeypatch.setenv("CODEX_HOME", str(codex_dir))
    codex_dir.chmod(0o000)
    try:
        result = install_agent(
            "codex",
            force=True,
            verification={"success": True, "failures": []},
        )
    finally:
        codex_dir.chmod(0o700)

    assert result["status"] == "tool_setup_failed"
    assert result["error"]["code"] == "sandbox_or_permission_denied"


@SKIP_AS_ROOT
def test_install_agent_adapter_path_inside_unreadable_dir_returns_exit_3_not_70(
    tmp_path, monkeypatch, capsys
):
    monkeypatch.setenv("HOME", str(tmp_path))
    locked = tmp_path / "locked"
    locked.mkdir(mode=0o700)
    locked.chmod(0o000)
    try:
        rc = cli.main(
            [
                "install-agent",
                "codex",
                "--adapter-path",
                str(locked / "SKILL.md"),
                "--json",
            ]
        )
        payload = json.loads(capsys.readouterr().out)
    finally:
        locked.chmod(0o700)

    assert rc == STATUS_EXIT_CODES["tool_setup_failed"]
    assert payload["status"] == "tool_setup_failed"
    assert payload["error"]["code"] == "sandbox_or_permission_denied"


@SKIP_AS_ROOT
def test_doctor_records_permission_denied_for_unreadable_agent_dotdir(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("CODEX_HOME", raising=False)
    codex_dir = tmp_path / ".codex"
    codex_dir.mkdir(mode=0o700)
    (codex_dir / "skills" / "browser-fetch-router").mkdir(parents=True)
    codex_dir.chmod(0o000)
    try:
        payload = run_doctor()
    finally:
        codex_dir.chmod(0o700)

    assert payload["status"] == "ok"
    codex_adapter = payload["evidence"]["agent_adapters"]["codex"]
    assert codex_adapter["permission_denied"] is True
    assert codex_adapter["adapter_installed"] is False
