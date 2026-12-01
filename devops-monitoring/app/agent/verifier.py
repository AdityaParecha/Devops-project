"""Verify service recovery after a human-approved action."""
from concurrent.futures import ThreadPoolExecutor
import subprocess
import time
from typing import Any, Callable
import paramiko
from app.config import settings
from .catalog import CHECKS as CATALOG_CHECKS, SHOP_CHECK


class Verifier:
    _CTR = settings.container_runtime
    _NS = settings.k8s_namespace
    CHECKS = {
        "restart_nginx": ("frontend", f"systemctl is-active {settings.nginx_service}"),
        "restart_backend": (
            "backend",
            f"kubectl -n {_NS} get pod -l app={settings.app_container} -o jsonpath='{{.items[0].status.phase}}' | tr '[:upper:]' '[:lower:]'"
            if _CTR == "k8s"
            else f"{_CTR} inspect -f '{{{{.State.Status}}}}' " + settings.app_container,
        ),
        "restart_database": (
            "database",
            f"kubectl -n {_NS} get pod -l app={settings.db_container} -o jsonpath='{{.items[0].status.phase}}' | tr '[:upper:]' '[:lower:]'"
            if _CTR == "k8s"
            else f"{_CTR} inspect -f '{{{{.State.Status}}}}' " + settings.db_container,
        ),
    }

    def __init__(self, overview_collector: Callable[[], dict], loki_client: Any, timeout: int = 12):
        self.overview_collector = overview_collector
        self.loki = loki_client
        self.timeout = timeout

    def _ssh(self, server_key: str, command: str) -> dict:
        if settings.is_local_host(server_key):
            try:
                proc = subprocess.run(command, shell=True, capture_output=True, text=True, timeout=self.timeout)
                return {
                    "connected": True,
                    "output": (proc.stdout or "").strip(),
                    "error": (proc.stderr or "").strip(),
                    "exit_code": proc.returncode,
                }
            except Exception as exc:
                return {"connected": False, "error": f"{type(exc).__name__}: {exc}"}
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

    def verify(self, action_id: str, attempts: int = 6, delay: float = 2.0) -> dict:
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
        if action_id.startswith("restart_discovered:"):
            cname = action_id.split(":", 1)[1].strip()
            res = self._ssh("backend", f"{self._CTR} inspect -f '{{{{.State.Status}}}}' {cname}")
            ok = res.get("connected") is True and res.get("exit_code") == 0 and res.get("output", "").strip().lower() == "running"
            return {"verified": ok, "status": "RECOVERED" if ok else "NOT_VERIFIED", "checks": {"container": res}}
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

        def _zbx():
            overview = self.overview_collector()
            return {"success": True, "servers": overview.get("servers", {})}

        def _loki():
            return self.loki.recent_logs(minutes=5, limit=50, host=settings.servers[server_key]["name"])

        with ThreadPoolExecutor(max_workers=2) as pool:
            z_fut = pool.submit(_zbx)
            l_fut = pool.submit(_loki)
            try:
                checks["zabbix_fresh_collection"] = z_fut.result()
            except Exception as exc:
                checks["zabbix_fresh_collection"] = {"success": False, "error": str(exc)}
            try:
                checks["recent_logs"] = l_fut.result()
            except Exception as exc:
                checks["recent_logs"] = {"error": str(exc)}
        return {"verified": bool(service_ok), "status": "RECOVERED" if service_ok else "NOT_VERIFIED", "checks": checks}
