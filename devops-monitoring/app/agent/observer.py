"""Collect read-only evidence: Zabbix host metrics, Prometheus shop metrics, Loki logs, SSH diagnostics."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from typing import Any, Callable

import requests

from app.config import settings
from . import ssh
from .catalog import DIAGNOSTICS

# Shop request metrics over the last 2 minutes (/metrics and the shop's /api/fault endpoints excluded).
_SEL = 'path!~"/metrics|/api/fault.*"'
_RATE = f"rate(app_http_requests_total{{{_SEL}}}[2m])"
PROM_QUERIES = {
    "scrape_up": f'max(up{{job="{settings.prometheus_job}"}})',
    "requests_per_second": f"sum({_RATE})",
    "error_ratio_5xx": f'(sum(rate(app_http_requests_total{{{_SEL},status=~"5.."}}[2m])) or vector(0)) / sum({_RATE})',
    "latency_p95_seconds": f"histogram_quantile(0.95, sum by (le) (rate(app_http_request_duration_seconds_bucket{{{_SEL}}}[2m])))",
}


def prometheus_metrics() -> dict:
    """Current shop metrics. A value is None when there is no traffic."""
    out: dict = {}
    try:
        for name, query in PROM_QUERIES.items():
            r = requests.get(f"{settings.prometheus_url}/api/v1/query", params={"query": query}, timeout=4)
            r.raise_for_status()
            result = r.json()["data"]["result"]
            value = float(result[0]["value"][1]) if result else None
            out[name] = None if value is None or value != value else round(value, 4)  # NaN -> None
    except Exception as exc:
        return {"error": f"{type(exc).__name__}: {exc}"}
    return out


class Observer:
    def __init__(self, loki_client: Any, overview_collector: Callable[[], dict]):
        self.loki = loki_client
        self.overview_collector = overview_collector

    def collect(self) -> dict:
        evidence: dict = {"collected_at": datetime.now(timezone.utc).isoformat(),
                          "monitoring": {}, "logs": {}, "ssh": {}, "collection_warnings": []}
        warn = evidence["collection_warnings"].append
        hosts = {key: s["name"] for key, s in settings.servers.items()}

        with ThreadPoolExecutor(max_workers=8) as pool:
            zbx = pool.submit(self.overview_collector)
            prom = pool.submit(prometheus_metrics)
            logs = {name: pool.submit(self.loki.recent_logs, minutes=30, limit=100, host=name)
                    for name in hosts.values()}
            diags = {key: pool.submit(ssh.run_many, key, DIAGNOSTICS[key]) for key in hosts}

            try:
                overview = zbx.result()
                evidence["monitoring"] = {"connected": True, "servers": overview.get("servers", {}),
                                          "problems": overview.get("problems", [])}
            except Exception as exc:
                evidence["monitoring"] = {"connected": False, "error": str(exc)}
                warn(f"Zabbix collection failed: {exc}")

            evidence["app_metrics"] = prom.result()
            if "error" in evidence["app_metrics"]:
                warn(f"Prometheus collection failed: {evidence['app_metrics']['error']}")

            for name, fut in logs.items():
                try:
                    evidence["logs"][name] = fut.result()
                except Exception as exc:
                    evidence["logs"][name] = {"error": str(exc)}
                    warn(f"Loki collection failed for {name}: {exc}")

            for key, fut in diags.items():
                evidence["ssh"][key] = fut.result()
                if not evidence["ssh"][key]["connected"]:
                    warn(f"SSH unavailable for {hosts[key]}: {evidence['ssh'][key]['error']}")
        return evidence
