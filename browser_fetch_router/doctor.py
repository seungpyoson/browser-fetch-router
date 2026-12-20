from __future__ import annotations

import json
import os
import shlex
import shutil
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any

from browser_fetch_router.env_allowlist import provider_credential_state
from browser_fetch_router.install_agent import AGENTS, INSTALL_CONTRACTS
from browser_fetch_router.paths import (
    StoragePermissionError,
    cache_dir,
    config_dir,
    ensure_all_dirs,
    is_storage_permission_oserror,
    state_dir,
    storage_permission_error_payload,
)
from browser_fetch_router.schema import envelope, schema_payload

SAFE_GLOBAL_ENV_KEYS = {
    "HOME",
    "PATH",
    "LANG",
    "LC_ALL",
    "LC_CTYPE",
    "TZ",
    "USER",
    "LOGNAME",
}


def _global_install_reinstall_instruction() -> str:
    package_root = Path(__file__).resolve().parents[1]
    if (package_root / "pyproject.toml").is_file():
        install_target = shlex.quote(str(package_root))
    else:
        install_target = '"$reviewed_checkout_root"'
    return (
        "Reinstall the reviewed checkout into the global environment with "
        f"`pipx install --force {install_target}`, then rerun "
        "doctor --global-install with the captured absolute --global-shim "
        "path."
    )


def _provider_evidence() -> dict[str, dict[str, object]]:
    jina_state = provider_credential_state("JINA_API_KEY")
    return {
        "jina-reader": {
            "credential_state": jina_state,
            "authenticated_opt_in_required": True,
        }
    }


def _agent_adapter_evidence() -> dict[str, dict[str, object]]:
    adapters: dict[str, dict[str, object]] = {}
    for agent in AGENTS:
        contract = INSTALL_CONTRACTS[agent]
        root = contract.root()
        dest = root / "skills" / "browser-fetch-router" / "SKILL.md"
        root_exists = False
        adapter_exists = False
        permission_denied = False
        try:
            root_exists = stat.S_ISDIR(root.stat().st_mode)
        except FileNotFoundError:
            root_exists = False
        except OSError as exc:
            if is_storage_permission_oserror(exc, root):
                permission_denied = True
        try:
            adapter_exists = stat.S_ISREG(dest.stat().st_mode)
        except FileNotFoundError:
            adapter_exists = False
        except OSError as exc:
            if is_storage_permission_oserror(exc, dest):
                permission_denied = True
        entry: dict[str, object] = {
            "root": str(root),
            "root_exists": root_exists,
            "adapter_path": str(dest),
            "adapter_installed": adapter_exists,
        }
        if permission_denied:
            entry["permission_denied"] = True
        adapters[agent] = entry
    return adapters


def _too_permissive(path: Path) -> bool:
    try:
        mode = stat.S_IMODE(path.stat().st_mode)
    except FileNotFoundError:
        return False
    except OSError as exc:
        if is_storage_permission_oserror(exc, path):
            target = Path(exc.filename) if exc.filename else path
            raise StoragePermissionError(target, err_no=exc.errno) from exc
        raise
    return bool(mode & 0o077)


def _scan_cache_permissions(root: Path) -> list[str]:
    cache_warn: list[str] = []
    try:
        root_stat = root.stat()
    except FileNotFoundError:
        return cache_warn
    except OSError as exc:
        if is_storage_permission_oserror(exc, root):
            target = Path(exc.filename) if exc.filename else root
            raise StoragePermissionError(target, err_no=exc.errno) from exc
        raise
    if not stat.S_ISDIR(root_stat.st_mode):
        return cache_warn
    try:
        for dirpath, _dirnames, filenames in os.walk(root, onerror=_raise_walk_error):
            for name in filenames:
                entry = Path(dirpath) / name
                try:
                    st = entry.stat()
                except FileNotFoundError:
                    continue
                except OSError as exc:
                    if is_storage_permission_oserror(exc, entry):
                        target = Path(exc.filename) if exc.filename else entry
                        raise StoragePermissionError(target, err_no=exc.errno) from exc
                    raise
                if stat.S_ISREG(st.st_mode) and (stat.S_IMODE(st.st_mode) & 0o033):
                    cache_warn.append(str(entry))
    except OSError as exc:
        if is_storage_permission_oserror(exc, root):
            target = Path(exc.filename) if exc.filename else root
            raise StoragePermissionError(target, err_no=exc.errno) from exc
        raise
    return cache_warn


def _raise_walk_error(exc: OSError) -> None:
    raise exc


def _candidate_identity() -> dict[str, str]:
    main_module = sys.modules.get("__main__")
    invoked_file = getattr(main_module, "__file__", None) or sys.argv[0]
    return {
        "executable": str(Path(invoked_file).resolve()),
        "module_file": str(Path(__file__).resolve()),
        "package_root": str(Path(__file__).resolve().parents[1]),
    }


def run_doctor(
    *,
    global_install: bool = False,
    global_shim: str | None = None,
) -> dict[str, object]:
    try:
        paths = ensure_all_dirs()
        checked = [
            state_dir(),
            config_dir(),
            state_dir() / "audit.jsonl",
            config_dir() / "approvals.json",
        ]
        bad = [str(path) for path in checked if _too_permissive(path)]
        cache_warn = _scan_cache_permissions(cache_dir())
    except StoragePermissionError as exc:
        return envelope(
            command="doctor",
            status="tool_setup_failed",
            error=storage_permission_error_payload(
                exc,
                remediation=(
                    "Re-run outside the restricted sandbox (e.g., request escalated "
                    "permissions) or grant write access to the router config/state/cache directories."
                ),
            ),
            evidence={"installation": _candidate_identity()},
        )
    if bad:
        return envelope(
            command="doctor",
            status="tool_setup_failed",
            error={"code": "insecure_permissions", "paths": bad},
            evidence={"paths": paths},
        )
    evidence: dict[str, Any] = {
        "paths": paths,
        "providers": _provider_evidence(),
        "installation": _candidate_identity(),
        "agent_adapters": _agent_adapter_evidence(),
    }
    if global_install:
        global_result = verify_global_install(global_shim=global_shim)
        evidence["global_install"] = global_result["evidence"]
        if not global_result["ok"]:
            error_code = global_result.get(
                "error_code",
                "stale_global_install",
            )
            error: dict[str, Any] = {"code": error_code}
            if error_code == "stale_global_install":
                error["reinstall_instruction"] = (
                    _global_install_reinstall_instruction()
                )
            return envelope(
                command="doctor",
                status="tool_setup_failed",
                error=error,
                evidence=evidence,
            )
    payload = envelope(command="doctor", status="ok", evidence=evidence)
    if cache_warn:
        payload.setdefault("warnings", []).append(
            {"code": "cache_too_permissive", "paths": cache_warn}
        )
    return payload


def verify_global_install(
    command: str = "browser-fetch-router",
    *,
    global_shim: str | None = None,
) -> dict[str, Any]:
    candidate = _candidate_identity()
    if global_shim is not None:
        requested_path = Path(global_shim)
        shim = str(requested_path) if requested_path.is_absolute() else None
    else:
        shim = shutil.which(command)
    evidence: dict[str, Any] = {
        "command": command,
        "shim_path": shim,
        "symlink_target": None,
        "candidate": candidate,
        "target": {
            "requested": global_shim or command,
            "executable": shim,
            "resolved_executable": (
                str(Path(shim).resolve()) if shim is not None else None
            ),
            "package_root": None,
        },
        "schema_version": None,
        "schema_defaults": {},
        "schema_mismatches": [],
        "command_mismatches": [],
        "doctor_status": None,
        "read_web_help_has_allow_jina_auth": False,
    }
    if not shim:
        evidence["command_mismatches"].append({
            "path": "command",
            "expected": command,
            "actual": None,
        })
        return {"ok": False, "evidence": evidence}
    shim_path = Path(shim)
    if shim_path.is_symlink():
        evidence["symlink_target"] = str(shim_path.resolve())

    if Path(shim).resolve() == Path(candidate["executable"]).resolve():
        return {
            "ok": False,
            "error_code": "global_install_self_verification",
            "evidence": evidence,
        }

    expected = _expected_global_schema_contract()
    help_result = _run_global_command([shim, "--help"])
    if help_result["returncode"] != 0:
        evidence["command_mismatches"].append({
            "path": "--help",
            "expected": 0,
            "actual": help_result["returncode"],
        })
    else:
        help_text = help_result["stdout"]
        missing = [command for command in expected["commands"] if command not in help_text]
        if missing:
            evidence["command_mismatches"].append({
                "path": "--help.commands",
                "expected": expected["commands"],
                "actual_missing": missing,
            })

    read_web_help_result = _run_global_command(
        [shim, "read-web", "--help"]
    )
    if read_web_help_result["returncode"] != 0:
        evidence["command_mismatches"].append({
            "path": "read-web.--help",
            "expected": 0,
            "actual": read_web_help_result["returncode"],
        })
    else:
        has_auth_flag = (
            "--allow-jina-auth" in read_web_help_result["stdout"]
        )
        evidence["read_web_help_has_allow_jina_auth"] = has_auth_flag
        if not has_auth_flag:
            evidence["command_mismatches"].append({
                "path": "read-web.--help.--allow-jina-auth",
                "expected": True,
                "actual": False,
            })

    schema_result = _run_global_command([shim, "schema", "--json"])
    if schema_result["returncode"] != 0:
        evidence["schema_mismatches"].append({
            "path": "schema",
            "expected": 0,
            "actual": schema_result["returncode"],
        })
    else:
        actual_schema = _load_json(schema_result["stdout"])
        if not actual_schema:
            evidence["schema_mismatches"].append({
                "path": "schema",
                "expected": "json",
                "actual": "non_json",
            })
        else:
            actual_contract = _global_schema_contract(actual_schema)
            evidence["schema_version"] = actual_contract["schema_version"]
            evidence["schema_defaults"] = actual_contract["schema_defaults"]
            evidence["schema_mismatches"].extend(
                _schema_mismatches(expected, actual_contract)
            )

    doctor_result = _run_global_command([shim, "doctor", "--json"])
    if doctor_result["returncode"] != 0:
        evidence["command_mismatches"].append({
            "path": "doctor",
            "expected": 0,
            "actual": doctor_result["returncode"],
        })
    doctor_payload = _load_json(doctor_result["stdout"])
    if doctor_payload:
        evidence["doctor_status"] = doctor_payload.get("status")
        doctor_evidence = doctor_payload.get("evidence")
        if isinstance(doctor_evidence, dict):
            installation = doctor_evidence.get("installation")
            if isinstance(installation, dict):
                package_root = installation.get("package_root")
                if isinstance(package_root, str):
                    evidence["target"]["package_root"] = package_root
    if evidence["doctor_status"] != "ok":
        evidence["command_mismatches"].append({
            "path": "doctor.status",
            "expected": "ok",
            "actual": evidence["doctor_status"],
        })

    target_package_root = evidence["target"]["package_root"]
    if not isinstance(target_package_root, str) or not target_package_root:
        evidence["command_mismatches"].append({
            "path": "doctor.evidence.installation.package_root",
            "expected": "reported",
            "actual": target_package_root,
        })
    if (
        isinstance(target_package_root, str)
        and Path(target_package_root).resolve()
        == Path(candidate["package_root"]).resolve()
    ):
        return {
            "ok": False,
            "error_code": "global_install_self_verification",
            "evidence": evidence,
        }

    ok = not evidence["schema_mismatches"] and not evidence["command_mismatches"]
    return {"ok": ok, "evidence": evidence}


def _run_global_command(cmd: list[str]) -> dict[str, Any]:
    try:
        result = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
            env={k: v for k, v in os.environ.items() if k in SAFE_GLOBAL_ENV_KEYS},
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return {"returncode": None, "stdout": "", "stderr": str(exc)}
    return {
        "returncode": result.returncode,
        "stdout": result.stdout,
        "stderr": result.stderr,
    }


def _load_json(text: str) -> dict[str, Any] | None:
    try:
        data = json.loads(text or "{}")
    except json.JSONDecodeError:
        return None
    return data if isinstance(data, dict) else None


def _expected_global_schema_contract() -> dict[str, Any]:
    return _global_schema_contract(schema_payload())


def _global_schema_contract(payload: dict[str, Any]) -> dict[str, Any]:
    output_schema = payload.get("output_schema")
    if not isinstance(output_schema, dict):
        output_schema = {}
    command_flags = output_schema.get("commandFlags")
    if not isinstance(command_flags, dict):
        command_flags = {}
    interactive = command_flags.get("interactive-browser")
    if not isinstance(interactive, dict):
        interactive = {}
    provider_capabilities = interactive.get("providerCapabilities") or []
    provider_statuses = {
        item.get("id"): item.get("status")
        for item in provider_capabilities
        if isinstance(item, dict)
    }

    def default_for(command_name: str, flag: str) -> Any:
        command_schema = command_flags.get(command_name)
        if not isinstance(command_schema, dict):
            return None
        properties = command_schema.get("properties")
        if not isinstance(properties, dict):
            return None
        flag_schema = properties.get(flag)
        return flag_schema.get("default") if isinstance(flag_schema, dict) else None

    return {
        "schema_version": payload.get("schema_version"),
        "commands": payload.get("commands") if isinstance(payload.get("commands"), list) else [],
        "schema_defaults": {
            "read-web.--allow-jina-auth": default_for(
                "read-web",
                "--allow-jina-auth",
            ),
            "interactive-browser.--max-cost-usd": default_for(
                "interactive-browser",
                "--max-cost-usd",
            ),
            "interactive-browser.--max-steps": default_for(
                "interactive-browser",
                "--max-steps",
            ),
            "interactive-browser.provider.cloud.status": provider_statuses.get("cloud"),
            "interactive-browser.provider.browserbase.status": provider_statuses.get(
                "browserbase"
            ),
        },
    }


def _schema_mismatches(
    expected: dict[str, Any],
    actual: dict[str, Any],
) -> list[dict[str, Any]]:
    mismatches = []
    if actual["schema_version"] != expected["schema_version"]:
        mismatches.append({
            "path": "schema_version",
            "expected": expected["schema_version"],
            "actual": actual["schema_version"],
        })
    for path, expected_value in expected["schema_defaults"].items():
        actual_value = actual["schema_defaults"].get(path)
        if actual_value != expected_value:
            mismatches.append({
                "path": path,
                "expected": expected_value,
                "actual": actual_value,
            })
    return mismatches
