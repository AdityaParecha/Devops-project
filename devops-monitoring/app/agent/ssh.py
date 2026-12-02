"""The one place that opens SSH connections to the three servers."""
from __future__ import annotations

import shlex

import paramiko

from app.config import settings


def bounded(command: str, seconds: int = 10) -> str:
    """Kill the command on the server after `seconds`. Without this, a command whose SSH call timed out
    keeps running remotely, and repeated calls pile up on the small servers."""
    return f"timeout -k 2 {seconds} sh -c {shlex.quote(command)}"


def _connect(server_key: str, timeout: int) -> paramiko.SSHClient:
    server = settings.servers[server_key]
    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    client.connect(
        hostname=server["ssh_host"], port=server["ssh_port"], username=settings.ssh_user,
        password=settings.ssh_password or None, key_filename=settings.ssh_key_file or None,
        timeout=timeout, banner_timeout=timeout, auth_timeout=timeout,
        look_for_keys=False, allow_agent=False,
    )
    return client


def _exec(client: paramiko.SSHClient, command: str, timeout: int) -> dict:
    _, stdout, stderr = client.exec_command(command, timeout=timeout)
    out = stdout.read().decode("utf-8", errors="replace").strip()
    err = stderr.read().decode("utf-8", errors="replace").strip()
    return {"output": out[:5000], "error": err[:1500], "exit_code": stdout.channel.recv_exit_status()}


def run(server_key: str, command: str, timeout: int = 12) -> dict:
    """Run one command. Never raises: returns connected=False with the error instead."""
    try:
        client = _connect(server_key, timeout)
    except Exception as exc:
        return {"connected": False, "output": "", "error": f"{type(exc).__name__}: {exc}", "exit_code": None}
    try:
        return {"connected": True, **_exec(client, command, timeout)}
    except Exception as exc:
        return {"connected": True, "output": "", "error": f"{type(exc).__name__}: {exc}", "exit_code": None}
    finally:
        client.close()


def run_many(server_key: str, commands: dict[str, str], timeout: int = 12) -> dict:
    """Run several named read-only commands over a single connection, each bounded on the server."""
    result = {"connected": False, "host": settings.servers[server_key]["name"], "diagnostics": {}, "error": None}
    try:
        client = _connect(server_key, timeout)
    except Exception as exc:
        result["error"] = f"{type(exc).__name__}: {exc}"
        return result
    result["connected"] = True
    try:
        for name, command in commands.items():
            try:
                result["diagnostics"][name] = {"command": command,
                                               **_exec(client, bounded(command, timeout - 2), timeout)}
            except Exception as exc:
                result["diagnostics"][name] = {"command": command, "output": "",
                                               "error": f"{type(exc).__name__}: {exc}", "exit_code": None}
    finally:
        client.close()
    return result
