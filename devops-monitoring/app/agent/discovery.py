"""Dynamic Service Discovery across Podman/Docker, Kubernetes, and Prometheus targets."""
from __future__ import annotations

import json
import re
import subprocess
from typing import Any
import requests
from app.config import settings

# Monitoring stack containers are observed, not treated as user workload targets to auto-restart.
_MONITORING_NAMES = {
    "loki", "prometheus", "grafana", "zabbix-mysql", "zabbix-server", "zabbix-web",
}
_SAFE_NAME = re.compile(r"^[a-zA-Z0-9_.-]+$")


def _discover_containers() -> list[dict[str, Any]]:
    if settings.container_runtime == "k8s":
        try:
            proc = subprocess.run(
                ["kubectl", "--request-timeout=1s", "-n", settings.k8s_namespace, "get", "pods", "-o", "json"],
                capture_output=True, text=True, timeout=3,
            )
            if proc.returncode == 0 and proc.stdout:
                out = []
                for item in json.loads(proc.stdout).get("items", []):
                    name = item.get("metadata", {}).get("name", "")
                    phase = item.get("status", {}).get("phase", "Unknown").lower()
                    out.append({
                        "name": name,
                        "runtime": "k8s",
                        "state": "running" if phase == "running" else "exited",
                        "status": phase,
                        "role": "workload",
                    })
                return out
        except Exception:
            return []

    try:
        proc = subprocess.run(
            [settings.container_runtime, "ps", "-a", "--format", "{{.Names}}|{{.State}}|{{.Status}}|{{.Ports}}"],
            capture_output=True, text=True, timeout=4,
        )
        if proc.returncode != 0:
            return []
        services = []
        for line in (proc.stdout or "").splitlines():
            parts = line.split("|", 3)
            if len(parts) < 3:
                continue
            name, state, status = parts[0].strip(), parts[1].strip().lower(), parts[2].strip()
            ports = parts[3].strip() if len(parts) > 3 else ""
            if not _SAFE_NAME.match(name):
                continue
            # Ignore stopped legacy/assignment containers from unrelated projects
            if name.startswith("aidevops-assignment-"):
                continue
            role = "monitoring" if name in _MONITORING_NAMES else "workload"
            services.append({
                "name": name,
                "runtime": settings.container_runtime,
                "state": state,
                "status": status,
                "ports": ports,
                "role": role,
            })
        return services
    except Exception:
        return []


def _discover_prometheus_targets() -> list[dict[str, Any]]:
    try:
        r = requests.get(f"{settings.prometheus_url}/api/v1/targets", timeout=3)
        r.raise_for_status()
        active = r.json().get("data", {}).get("activeTargets", [])
        return [
            {
                "job": t.get("labels", {}).get("job"),
                "instance": t.get("labels", {}).get("instance"),
                "health": t.get("health"),
                "last_error": t.get("lastError") or None,
            }
            for t in active
        ]
    except Exception:
        return []


def discover_services() -> dict[str, Any]:
    """Return all dynamically discovered containers and Prometheus scrape targets."""
    containers = _discover_containers()
    targets = _discover_prometheus_targets()
    workloads = [c for c in containers if c.get("role") == "workload"]
    down_workloads = [c for c in workloads if c.get("state") in {"exited", "dead", "stopped"}]
    return {
        "runtime": settings.container_runtime,
        "containers": containers,
        "workloads_count": len(workloads),
        "down_workloads": down_workloads,
        "prometheus_targets": targets,
    }
