"""Opt-in remote watchdog; encrypted backups live in the independent backup module."""

import argparse
from contextlib import closing
import fcntl
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import time
from urllib.parse import quote
from urllib.request import Request, urlopen
from datetime import datetime

# Preserve maintenance's historical import API while removing the dependency of
# backups on the watchdog, remote configuration, or tunnel services.
from backup import *  # noqa: F403
import diagnostics

PUBLIC_MARKER = "授权这台设备"


def http_probe(url, marker=None, timeout=10):
    try:
        request = Request(url, headers={"User-Agent": "FamilyHealthMaintenance/1"})
        with urlopen(request, timeout=timeout) as response:
            body = response.read(262_144).decode("utf-8", errors="replace")
            return {"ok": response.status == 200 and (marker is None or marker in body),
                    "status": response.status}
    except Exception as error:
        return {"ok": False, "error": type(error).__name__}


def managed_service(label):
    result = subprocess.run(["/bin/launchctl", "print", f"gui/{os.getuid()}/{label}"],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=8)
    return result.returncode == 0


def restart_service(label):
    result = subprocess.run(["/bin/launchctl", "kickstart", "-k", f"gui/{os.getuid()}/{label}"],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10)
    return result.returncode == 0


def remote_config(data_dir):
    """Read only explicit, opt-in settings; never discover or adopt host services."""
    path = Path(data_dir) / "family.sqlite3"
    if not path.is_file():
        return {}
    try:
        address = "file:" + quote(str(path.resolve()), safe="/") + "?mode=ro"
        with closing(sqlite3.connect(address, uri=True)) as db:
            row = db.execute("SELECT value FROM settings WHERE key='remote_config'").fetchone()
        config = json.loads(row[0]) if row else {}
        return config if isinstance(config, dict) else {}
    except (OSError, sqlite3.Error, ValueError):
        return {}


def valid_remote_config(config):
    from urllib.parse import urlsplit
    import re
    if not isinstance(config, dict) or config.get("enabled") is not True:
        return False
    try:
        public = urlsplit(config.get("public_url", ""))
        local = urlsplit(config.get("local_url", "http://127.0.0.1:8787/remote-access"))
        return bool(public.scheme == "https" and public.hostname and not public.username and
                    not public.password and not public.query and not public.fragment and
                    local.scheme == "http" and local.hostname == "127.0.0.1" and
                    not local.username and not local.password and not local.query and not local.fragment and
                    all(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", config.get(k, ""))
                        for k in ("tunnel_name", "backend_label", "tunnel_label", "maintenance_label")))
    except (TypeError, ValueError, AttributeError):
        return False


def watchdog(state, stamp=None, probe=http_probe, managed=managed_service, restart=restart_service, config=None):
    """Recover only registered services after three failed public checks."""
    stamp = int(time.time()) if stamp is None else stamp
    config = config or {}
    if not valid_remote_config(config):
        current = {"checked_at": stamp, "status": "disabled", "failures": 0}
        state["watchdog"] = current
        return current
    backend_label, tunnel_label = config["backend_label"], config["tunnel_label"]
    previous = state.get("watchdog", {})
    current = {"checked_at": stamp}
    if not managed(backend_label) or not managed(tunnel_label):
        current.update(status="service_not_managed", failures=0)
        state["watchdog"] = current
        return current
    public = probe(config["public_url"], PUBLIC_MARKER)
    local = probe(config.get("local_url", "http://127.0.0.1:8787/remote-access"), PUBLIC_MARKER, timeout=5)
    current.update(public=public, local=local)
    if public["ok"] and local["ok"]:
        current.update(status="healthy", failures=0, restarts=0)
    else:
        failures = previous.get("failures", 0) + 1
        restarts = previous.get("restarts", 0)
        last_restart = previous.get("last_restart", 0)
        cooldown = min(3600, 300 * (2 ** min(restarts, 4)))
        current.update(status="unreachable", failures=failures, restarts=restarts,
                       last_restart=last_restart)
        if failures >= 3 and stamp - last_restart >= cooldown:
            label = backend_label if not local["ok"] else tunnel_label
            succeeded = restart(label)
            current.update(status="restarted" if succeeded else "restart_failed",
                           service=label, last_restart=stamp, restarts=restarts + 1)
            history = state.get("recovery_history", [])
            history.append({"at": stamp, "service": label, "status": current["status"]})
            state["recovery_history"] = history[-10:]
    state["watchdog"] = current
    return current


def run_maintenance(data_dir=DATA):
    diagnostics.event(data_dir, 'maintenance', status='started', service='maintenance')
    try:
        result = _run_maintenance(data_dir)
    except Exception as error:
        diagnostics.exception(data_dir, 'maintenance', error, status='error', service='maintenance')
        raise
    diagnostics.event(data_dir, 'maintenance', status='success', service='maintenance')
    return result


def _run_maintenance(data_dir=DATA):
    directory = data_dir / "remote-maintenance"
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (directory / "run.lock").open("a+") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return {"status": "already_running"}
        cleanup_workspaces(data_dir)
        path = directory / "status.json"
        state = read_state(path)
        try:
            watchdog(state, config=remote_config(data_dir))
        except Exception as error:
            diagnostics.exception(data_dir, 'remote_watchdog', error, status='error', service='maintenance')
            state["watchdog"] = {"status": "check_failed", "error": type(error).__name__,
                                  "checked_at": int(time.time())}
        day = datetime.now(SHANGHAI).date().isoformat()
        last = state.get("backup", {})
        if last.get("day") != day or not (data_dir / "backups" / last.get("file", "missing")).is_file():
            try:
                state["backup"] = backup_database(data_dir)
                state["backup"]["checked_at"] = int(time.time())
                state.pop("backup_error", None)
            except Exception as error:
                diagnostics.exception(data_dir, 'backup', error, status='error', service='backup')
                state["backup_error"] = {"error": type(error).__name__, "checked_at": int(time.time()),
                                         "message": str(error) if isinstance(error, (RuntimeError, ValueError, FileNotFoundError))
                                         else "备份未完成，请在本机运行验证。"}
        write_json(path, state)
        return state


def main():
    parser = argparse.ArgumentParser(description="家庭档案备份和远程可达性检查")
    parser.add_argument("--data-dir", type=Path, default=DATA)
    parser.add_argument("action", choices=("run", "backup", "verify-backup", "status"))
    parser.add_argument("file", nargs="?", type=Path)
    args = parser.parse_args()
    os.umask(0o077)
    if args.action == "run":
        result = run_maintenance(args.data_dir)
    elif args.action == "backup":
        result = backup_database(args.data_dir)
    elif args.action == "verify-backup":
        path = args.file
        if path is None:
            files = sorted((args.data_dir / "backups").glob("family-v1-*.fhb"))
            if not files:
                parser.error("还没有新的认证加密备份。")
            path = files[-1]
        result = verify_backup(path, data_dir=args.data_dir)
    else:
        result = read_state(args.data_dir / "remote-maintenance/status.json")
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
