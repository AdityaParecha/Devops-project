"""Kubernetes & HPA integration helper for the AI DevOps agent."""
from __future__ import annotations

import json
import subprocess
from typing import Any
from app.config import settings


def _kubectl(args: list[str], timeout: int = 2) -> tuple[bool, str, str]:
    try:
        proc = subprocess.run(
            ["kubectl", "--request-timeout=1s", "-n", settings.k8s_namespace, *args],
            capture_output=True, text=True, timeout=timeout,
        )
        return proc.returncode == 0, (proc.stdout or "").strip(), (proc.stderr or "").strip()
    except Exception as exc:
        return False, "", f"{type(exc).__name__}: {exc}"


def get_k8s_status(active_users: int = 0, rps: float | None = None) -> dict[str, Any]:
    """Return live Kubernetes pods & HPA status if a cluster is reachable, plus HPA scaling model."""
    ok_pods, pods_out, pods_err = _kubectl(["get", "pods", "-o", "json"])
    pods: list[dict[str, Any]] = []
    hpas: list[dict[str, Any]] = []
    if ok_pods and pods_out:
        try:
            for item in json.loads(pods_out).get("items", []):
                meta = item.get("metadata", {})
                st = item.get("status", {})
                cs = st.get("containerStatuses", [])
                ready = all(c.get("ready") for c in cs) if cs else False
                restarts = sum(int(c.get("restartCount", 0)) for c in cs)
                pods.append({
                    "name": meta.get("name"),
                    "phase": st.get("phase"),
                    "ready": ready,
                    "restarts": restarts,
                })
        except Exception:
            pass

        ok_hpa, hpa_out, _ = _kubectl(["get", "hpa", "-o", "json"])
        if ok_hpa and hpa_out:
            try:
                for item in json.loads(hpa_out).get("items", []):
                    spec = item.get("spec", {})
                    st = item.get("status", {})
                    hpas.append({
                        "name": item.get("metadata", {}).get("name"),
                        "min_replicas": spec.get("minReplicas", 1),
                        "max_replicas": spec.get("maxReplicas", 5),
                        "current_replicas": st.get("currentReplicas", 1),
                        "desired_replicas": st.get("desiredReplicas", 1),
                    })
            except Exception:
                pass

    # Compute HPA desired replicas based on live load (matches infra/k8s/helm/aiops-shop/values.yaml)
    load_rps = float(rps or 0.0)
    if active_users >= 25 or load_rps >= 20:
        recommended = 3
    elif active_users >= 12 or load_rps >= 10:
        recommended = 2
    else:
        recommended = 1

    return {
        "cluster_connected": ok_pods,
        "namespace": settings.k8s_namespace,
        "runtime_mode": settings.container_runtime,
        "cluster_error": None if ok_pods else (pods_err or "No Kubernetes cluster connected"),
        "pods": pods,
        "hpas": hpas,
        "hpa_policy": {
            "deployment": settings.app_container,
            "min_replicas": 1,
            "max_replicas": 5,
            "target_cpu_pct": 50,
            "target_memory_pct": 75,
            "recommended_replicas": recommended,
        },
        "helm_chart": "infra/k8s/helm/aiops-shop",
        "manifests": "infra/k8s/manifests/all-in-one.yaml",
    }


def scale_deployment(replicas: int) -> dict[str, Any]:
    replicas = max(1, min(5, int(replicas)))
    ok, out, err = _kubectl(["scale", f"deployment/{settings.app_container}", f"--replicas={replicas}"], timeout=8)
    return {"ok": ok, "replicas": replicas, "output": out, "error": err}
