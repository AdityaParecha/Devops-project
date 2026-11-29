"""Verify service recovery after a human-approved action."""
import time
from typing import Any, Callable
import paramiko
from app.config import settings
from .catalog import CHECKS as CATALOG_CHECKS, SHOP_CHECK


class Verifier:
    CHECKS = {
        "restart_nginx": ("frontend", f"systemctl is-active {settings.nginx_service}"),
        "restart_backend": ("backend", "docker inspect -f '{{.State.Status}}' " + settings.app_container),
        "restart_database": ("database", "docker inspect -f '{{.State.Status}}' " + settings.db_container),
    }

    def __init__(self, overview_collector: Callable[[], dict], loki_client: Any, timeout: int = 12):
        self.overview_collector = overview_collector
        self.loki = loki_client
        self.timeout = timeout

    def _ssh(self, server_key: str, command: str) -> dict:
        server = settings.servers[server_key]
        client = paramiko.SSHClient()
        client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        try:
            client.connect(
                hostname=server["ssh_host"], port=server["ssh_port"],
                username=settings.ssh_user,
                password=settings.ssh_password or None,
                key_filename=settings.ssh_key_file or None,
                timeout=self.timeout, banner_timeout=self.timeout,
                auth_timeout=self.timeout, look_for_keys=False, allow_agent=False,
            )
            _, stdout, stderr = client.exec_command(command, timeout=self.timeout)
            out = stdout.read().decode("utf-8", errors="replace").strip()
            err = stderr.read().decode("utf-8", errors="replace").strip()
            code = stdout.channel.recv_exit_status()
            return {"connected": True, "output": out, "error": err, "exit_code": code}
        except Exception as exc:
            return {"connected": False, "error": f"{type(exc).__name__}: {exc}"}
        finally:
            client.close()

    def verify(self, action_id: str, attempts: int = 6, delay: float = 5.0) -> dict:
        """Services need a few seconds after a restart, so re-check before giving up."""
        result: dict = {}
        for attempt in range(1, attempts + 1):
            result = self._verify_once(action_id)
            result["attempts"] = attempt
            if result["verified"] or result.get("status") == "UNKNOWN_ACTION":
                break
            if attempt < attempts:
                time.sleep(delay)
        return result

    def _verify_once(self, action_id: str) -> dict:
        checks = {}
        if action_id in CATALOG_CHECKS:
            spec = CATALOG_CHECKS[action_id]
            for name, c in (("condition_cleared", spec), ("shop_health", SHOP_CHECK)):
                res = self._ssh(c["server_key"], c["command"])
                res["ok"] = bool(res.get("connected")) and c["ok"](str(res.get("output", "")))
                checks[name] = res
            ok = all(v["ok"] for v in checks.values())
            return {"verified": ok, "status": "RECOVERED" if ok else "NOT_VERIFIED", "checks": checks}
        if action_id not in self.CHECKS:
            return {"verified": False, "status": "UNKNOWN_ACTION", "checks": {"reason": "Unknown action"}}
        server_key, command = self.CHECKS[action_id]
        service = self._ssh(server_key, command)
        checks["service_or_container"] = service
        expected = "active" if action_id == "restart_nginx" else "running"
        service_ok = service.get("connected") is True and service.get("exit_code") == 0 and service.get("output", "").strip().lower() == expected
        checks["service_or_container_healthy"] = service_ok

        if action_id == "restart_nginx":
            http = self._ssh("frontend", "curl -sS -o /dev/null -w '%{http_code}' --max-time 5 http://127.0.0.1/")
            code = http.get("output", "").strip()
            http_ok = http.get("connected") is True and http.get("exit_code") == 0 and len(code) == 3 and code.startswith("2")
            checks["frontend_http"] = http
            checks["frontend_http_healthy"] = http_ok
            service_ok = service_ok and http_ok
        elif action_id == "restart_backend":
            http = self._ssh("backend", "curl -sS -o /dev/null -w '%{http_code}' --max-time 5 " + settings.app_health_url)
            code = http.get("output", "").strip()
            http_ok = http.get("connected") is True and http.get("exit_code") == 0 and len(code) == 3 and code.startswith("2")
            checks["backend_http"] = http
            checks["backend_http_healthy"] = http_ok
            service_ok = service_ok and http_ok

        try:
            overview = self.overview_collector()
            checks["zabbix_fresh_collection"] = {"success": True, "servers": overview.get("servers", {})}
        except Exception as exc:
            checks["zabbix_fresh_collection"] = {"success": False, "error": str(exc)}
        try:
            checks["recent_logs"] = self.loki.recent_logs(minutes=5, limit=50, host=settings.servers[server_key]["name"])
        except Exception as exc:
            checks["recent_logs"] = {"error": str(exc)}
        return {"verified": bool(service_ok), "status": "RECOVERED" if service_ok else "NOT_VERIFIED", "checks": checks}
