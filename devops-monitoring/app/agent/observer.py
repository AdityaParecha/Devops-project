"""Collect read-only evidence from Zabbix, Loki and the three SSH hosts."""
from __future__ import annotations
from datetime import datetime, timezone
from typing import Any, Callable
import paramiko
import requests
from app.config import settings
from .catalog import EXTRA_DIAGNOSTICS

PROMETHEUS_URL = settings.prometheus_url
# Shop request metrics over the last 2 minutes (fault endpoints and /metrics excluded).
_SEL = 'path!~"/metrics|/api/fault.*"'
PROM_QUERIES = {
    "scrape_up": f'max(up{{job="{settings.prometheus_job}"}})',
    "requests_per_second": f'sum(rate(app_http_requests_total{{{_SEL}}}[2m]))',
    "error_ratio_5xx": f'(sum(rate(app_http_requests_total{{{_SEL},status=~"5.."}}[2m])) or vector(0)) / sum(rate(app_http_requests_total{{{_SEL}}}[2m]))',
    "latency_p95_seconds": f'histogram_quantile(0.95, sum by (le) (rate(app_http_request_duration_seconds_bucket{{{_SEL}}}[2m])))',
    "latency_p50_seconds": f'histogram_quantile(0.50, sum by (le) (rate(app_http_request_duration_seconds_bucket{{{_SEL}}}[2m])))',
}


class Observer:
    # Fixed diagnostic commands only. No model-generated shell commands are run.
    COMMON_COMMANDS = {
        "system": "hostname && uptime",
        "memory": "free -m",
        "disk": "df -h",
        "cpu_processes": "ps -eo pid,comm,%cpu,%mem --sort=-%cpu | head -10",
        "memory_processes": "ps -eo pid,comm,%cpu,%mem --sort=-%mem | head -10",
    }
    _APP, _DB, _NGINX = settings.app_container, settings.db_container, settings.nginx_service
    HOST_COMMANDS = {
        "frontend": {
            "nginx_status": f"systemctl is-active {_NGINX}",
            "nginx_config_test": f"{_NGINX} -t",
            "nginx_recent_logs": f"journalctl -u {_NGINX} -n 60 --no-pager",
        },
        "backend": {
            "app_container_state": "docker inspect -f '{{.State.Status}}' " + _APP,
            "app_container_health": "docker inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{else}}no-healthcheck{{end}}' " + _APP,
            "app_recent_logs": f"docker logs --tail 60 {_APP}",
        },
        "database": {
            "postgres_container_state": "docker inspect -f '{{.State.Status}}' " + _DB,
            "postgres_recent_logs": f"docker logs --tail 60 {_DB}",
        },
    }

    def __init__(self, zabbix_client: Any, loki_client: Any,
                 overview_collector: Callable[[], dict],
                 ssh_timeout: int = 8, command_timeout: int = 12):
        self.zabbix = zabbix_client
        self.loki = loki_client
        self.overview_collector = overview_collector
        self.ssh_timeout = ssh_timeout
        self.command_timeout = command_timeout

    def _run_ssh_command(self, client: paramiko.SSHClient, command: str) -> dict:
        _, stdout, stderr = client.exec_command(command, timeout=self.command_timeout)
        output = stdout.read().decode("utf-8", errors="replace").strip()
        error = stderr.read().decode("utf-8", errors="replace").strip()
        return {
            "command": command,
            "output": output[:5000],
            "error": error[:1500],
            "exit_code": stdout.channel.recv_exit_status(),
        }

    def _ssh_diagnostics(self, server_key: str) -> dict:
        server = settings.servers[server_key]
        result = {"connected": False, "host": server["name"], "diagnostics": {}, "error": None}
        client = paramiko.SSHClient()
        client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        try:
            client.connect(
                hostname=server["ssh_host"], port=server["ssh_port"],
                username=settings.ssh_user,
                password=settings.ssh_password or None,
                key_filename=settings.ssh_key_file or None,
                timeout=self.ssh_timeout, banner_timeout=self.ssh_timeout,
                auth_timeout=self.ssh_timeout, look_for_keys=False, allow_agent=False,
            )
            result["connected"] = True
            commands = dict(self.COMMON_COMMANDS)
            commands.update(self.HOST_COMMANDS.get(server_key, {}))
            commands.update(EXTRA_DIAGNOSTICS.get(server_key, {}))
            for name, command in commands.items():
                try:
                    result["diagnostics"][name] = self._run_ssh_command(client, command)
                except Exception as exc:
                    result["diagnostics"][name] = {
                        "command": command, "output": "",
                        "error": f"{type(exc).__name__}: {exc}", "exit_code": None,
                    }
        except Exception as exc:
            result["error"] = f"{type(exc).__name__}: {exc}"
        finally:
            client.close()
        return result

    def _prometheus(self) -> dict:
        """Latency / error-rate / traffic for the shop. Values are None when there is no traffic."""
        out: dict = {}
        try:
            for name, query in PROM_QUERIES.items():
                r = requests.get(f"{PROMETHEUS_URL}/api/v1/query", params={"query": query}, timeout=5)
                r.raise_for_status()
                result = r.json()["data"]["result"]
                value = float(result[0]["value"][1]) if result else None
                out[name] = None if value is None or value != value else round(value, 4)  # NaN -> None
        except Exception as exc:
            return {"error": f"{type(exc).__name__}: {exc}"}
        return out

    def collect(self) -> dict:
        evidence = {
            "collected_at": datetime.now(timezone.utc).isoformat(),
            "monitoring": {}, "logs": {}, "ssh": {}, "collection_warnings": [],
        }
        try:
            overview = self.overview_collector()
            evidence["monitoring"] = {
                "connected": True,
                "servers": overview.get("servers", {}),
                "problems": overview.get("problems", []),
            }
        except Exception as exc:
            evidence["monitoring"] = {"connected": False, "error": str(exc)}
            evidence["collection_warnings"].append(f"Zabbix collection failed: {exc}")

        evidence["app_metrics"] = self._prometheus()
        if "error" in evidence["app_metrics"]:
            evidence["collection_warnings"].append(f"Prometheus collection failed: {evidence['app_metrics']['error']}")

        for server in settings.servers.values():
            host = server["name"]
            try:
                evidence["logs"][host] = self.loki.recent_logs(minutes=30, limit=100, host=host)
            except Exception as exc:
                evidence["logs"][host] = {"error": str(exc)}
                evidence["collection_warnings"].append(f"Loki collection failed for {host}: {exc}")

        for key in settings.servers:
            evidence["ssh"][key] = self._ssh_diagnostics(key)
            if not evidence["ssh"][key]["connected"]:
                evidence["collection_warnings"].append(
                    f"SSH unavailable for {settings.servers[key]['name']}"
                )
        return evidence
