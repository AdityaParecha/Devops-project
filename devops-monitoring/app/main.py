
import re
from datetime import datetime, timezone
from pathlib import Path

import hmac
import os
from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from app.config import settings
from app.clients.zabbix import ZabbixClient, ZabbixError
from app.clients.loki import LokiClient, LokiError
from app.engine.incident_engine import IncidentEngine
from app.agent import DevOpsAgent
from app.agent.reasoner import ReasonerError
from app import demo


BASE_DIR = Path(__file__).resolve().parent.parent
FRONTEND_DIR = BASE_DIR / "frontend"

app = FastAPI(
    title="AI DevOps Control Center",
    description="Central monitoring with Zabbix, Loki and Grafana",
    version="1.0.0",
)

app.add_middleware(
    CORSMiddleware,
    # Dashboard is served from this same app; only local origins may call it cross-site.
    allow_origins=["http://localhost:8001", "http://127.0.0.1:8001"],
    allow_credentials=False,
    allow_methods=["GET", "POST"],
    allow_headers=["Content-Type", "X-Agent-Token"],
)

if FRONTEND_DIR.exists():
    app.mount(
        "/static",
        StaticFiles(directory=str(FRONTEND_DIR)),
        name="static",
    )

zabbix = ZabbixClient(
    url=settings.zabbix_url,
    username=settings.zabbix_user,
    password=settings.zabbix_password,
    timeout=settings.request_timeout,
)

loki = LokiClient(
    base_url=settings.loki_url,
    timeout=settings.request_timeout,
)

incident_engine = IncidentEngine()


def now_iso():
    return datetime.now(timezone.utc).isoformat()


def find_metric(items, include_patterns, exclude_patterns=None):
    exclude_patterns = exclude_patterns or []

    for item in items:
        name = item.get("name", "")
        key = item.get("key_", "")
        combined = f"{name} {key}".lower()

        if any(
            re.search(pattern, combined, re.IGNORECASE)
            for pattern in exclude_patterns
        ):
            continue

        if any(
            re.search(pattern, combined, re.IGNORECASE)
            for pattern in include_patterns
        ):
            try:
                value = float(item.get("lastvalue", ""))
            except (TypeError, ValueError):
                continue

            return {
                "value": value,
                "unit": item.get("units", ""),
                "item_name": name,
                "lastclock": item.get("lastclock"),
            }

    return None


def normalize_host(host_name, host_data):
    host = host_data["host"]
    items = host_data.get("items", [])

    cpu_idle = find_metric(
        items,
        [r"cpu.*idle", r"system\.cpu\.util.*idle"],
    )

    cpu_utilization = find_metric(
        items,
        [
            r"^cpu utilization$",
            r"total cpu utilization",
            r"system\.cpu\.util\[.*total",
        ],
        [
            r"guest", r"nice", r"idle", r"interrupt",
            r"iowait", r"user time", r"system time",
        ],
    )

    # Prefer idle-derived total CPU utilization when available.
    if cpu_idle is not None:
        idle = max(0.0, min(100.0, cpu_idle["value"]))
        cpu_utilization = {
            "value": round(100.0 - idle, 2),
            "unit": "%",
            "item_name": "Derived from CPU idle time",
            "lastclock": cpu_idle["lastclock"],
        }

    memory_utilization = find_metric(
        items, [r"memory utilization"]
    )

    memory_available = find_metric(
        items, [r"available memory", r"memory available"]
    )

    load_5m = find_metric(
        items,
        [
            r"avg5\b",
            r"avg5\]",
            r"5 minute load",
            r"load average.*\b5m\b",
        ],
        [r"15m", r"avg15", r"15 minute"],
    )

    load_15m = find_metric(
        items,
        [
            r"avg15\b",
            r"avg15\]",
            r"15 minute load",
            r"load average.*\b15m\b",
        ],
    )

    disk_utilization = find_metric(
        items, [r"disk utilization"]
    )

    metrics = {
        "cpu_utilization": cpu_utilization,
        "cpu_idle": cpu_idle,
        "memory_utilization": memory_utilization,
        "memory_available": memory_available,
        "load_5m": load_5m,
        "load_15m": load_15m,
        "disk_utilization": disk_utilization,
    }

    timestamps = []

    for item in items:
        clock = item.get("lastclock")
        if str(clock).isdigit() and int(clock) > 0:
            timestamps.append(int(clock))

    latest_timestamp = max(timestamps) if timestamps else None
    age_seconds = None

    if latest_timestamp:
        age_seconds = max(
            0,
            int(datetime.now(timezone.utc).timestamp()) - latest_timestamp,
        )

    interfaces = host.get("interfaces", [])

    agent_availability = [
        interface.get("available")
        for interface in interfaces
        if interface.get("type") == "1"
    ]

    if str(host.get("status")) != "0":
        status = "DISABLED"
    elif latest_timestamp and age_seconds <= 600:
        status = "HEALTHY"
    elif any(value == "2" for value in agent_availability):
        status = "DOWN"
    else:
        status = "UNKNOWN"

    primary_ip = next(
        (
            interface.get("ip")
            for interface in interfaces
            if interface.get("main") == "1"
        ),
        None,
    )

    return {
        "name": host_name,
        "hostid": host.get("hostid"),
        "technical_name": host.get("host"),
        "ip": primary_ip,
        "status": status,
        "agent_available": agent_availability,
        "item_count": len(items),
        "last_data_timestamp": latest_timestamp,
        "data_age_seconds": age_seconds,
        "metrics": metrics,
    }


def _local_podman_overview():
    """Fallback host/container CPU metrics when Zabbix is unavailable in local Podman mode."""
    import subprocess
    cpu_map = {}
    try:
        proc = subprocess.run(
            [settings.container_runtime, "stats", "--no-stream", "--format", "{{.Name}}|{{.CPUPerc}}"],
            capture_output=True, text=True, timeout=4,
        )
        if proc.returncode == 0:
            for line in (proc.stdout or "").splitlines():
                if "|" in line:
                    name, pct = line.split("|", 1)
                    try:
                        cpu_map[name.strip()] = round(float(pct.strip().rstrip("%")), 2)
                    except ValueError:
                        pass
    except Exception:
        pass

    backend_cpu = cpu_map.get(settings.app_container, 0.0)
    db_cpu = cpu_map.get(settings.db_container, 0.0)
    frontend_cpu = cpu_map.get("prometheus", 0.0)
    val_map = {"frontend": frontend_cpu, "backend": backend_cpu, "database": db_cpu}
    servers = {}
    for key, server in settings.servers.items():
        servers[key] = {
            "name": server["name"],
            "hostid": f"local-{key}",
            "ip": "127.0.0.1",
            "status": "LOCAL_PODMAN",
            "item_count": 1,
            "data_age_seconds": 0,
            "metrics": {
                "cpu_utilization": {
                    "value": val_map.get(key, 0.0),
                    "units": "%",
                    "name": f"{settings.container_runtime} container CPU",
                }
            },
        }
    return {"servers": servers, "problems": []}


def collect_overview():
    host_names = [
        server["zabbix_host"]
        for server in settings.servers.values()
    ]

    try:
        snapshot = zabbix.snapshot(host_names)
        problems = zabbix.problems(limit=30)
    except ZabbixError as exc:
        if settings.local_mode:
            return _local_podman_overview()
        raise HTTPException(
            status_code=502,
            detail=f"Zabbix error: {exc}",
        )

    servers = {}

    for key, server in settings.servers.items():
        host_data = next(
            (
                value
                for name, value in snapshot.items()
                if name.lower() == server["zabbix_host"].lower()
            ),
            None,
        )

        if host_data:
            servers[key] = normalize_host(
                server["name"],
                host_data,
            )
        else:
            servers[key] = {
                "name": server["name"],
                "hostid": None,
                "ip": None,
                "status": "NOT_FOUND",
                "item_count": 0,
                "data_age_seconds": None,
                "metrics": {},
            }

    return {"servers": servers, "problems": problems}


def check_zabbix():
    try:
        return {
            "status": "CONNECTED",
            **zabbix.test_connection(),
        }
    except ZabbixError as exc:
        return {
            "status": "DISCONNECTED",
            "connected": False,
            "error": str(exc),
        }


def check_loki():
    try:
        return {
            "status": "CONNECTED",
            **loki.test_connection(),
        }
    except LokiError as exc:
        return {
            "status": "DISCONNECTED",
            "connected": False,
            "error": str(exc),
        }


def grafana_dashboard_url():
    if settings.grafana_dashboard_uid:
        return (
            f"{settings.grafana_url}/d/"
            f"{settings.grafana_dashboard_uid}"
        )
    return settings.grafana_url


def build_incident_report():
    data = collect_overview()

    try:
        logs_data = loki.recent_logs(
            minutes=30,
            limit=500,
        )
    except LokiError:
        logs_data = []

    return incident_engine.analyze(
        servers=data["servers"],
        problems=data["problems"],
        logs=logs_data,
    )


@app.get("/")
def home():
    index_file = FRONTEND_DIR / "index.html"

    if index_file.exists():
        return FileResponse(str(index_file))

    return {
        "application": settings.app_name,
        "status": "RUNNING",
        "documentation": "/docs",
    }


@app.get("/api/health")
def health():
    return {
        "status": "RUNNING",
        "application": settings.app_name,
        "timestamp": now_iso(),
    }


@app.get("/api/integrations")
def integrations():
    return {
        "zabbix": check_zabbix(),
        "loki": check_loki(),
        "grafana": {
            "status": "CONFIGURED",
            "url": settings.grafana_url,
            "dashboard_url": grafana_dashboard_url(),
        },
        "timestamp": now_iso(),
    }


@app.get("/api/overview")
@app.get("/api/status")
def overview():
    data = collect_overview()

    try:
        loki_status = "CONNECTED" if loki.ready() else "DISCONNECTED"
    except LokiError:
        loki_status = "DISCONNECTED"

    return {
        "status": "RUNNING",
        "timestamp": now_iso(),
        "sources": {
            "zabbix": "CONNECTED",
            "loki": loki_status,
        },
        "servers": data["servers"],
        "problems": data["problems"],
        "grafana_url": settings.grafana_url,
        "grafana_dashboard_url": grafana_dashboard_url(),
    }


@app.get("/api/hosts")
def hosts():
    return collect_overview()["servers"]


@app.get("/api/problems")
def problems(limit: int = Query(default=30, ge=1, le=100)):
    try:
        result = zabbix.problems(limit=limit)
        return {"count": len(result), "problems": result}
    except ZabbixError as exc:
        raise HTTPException(status_code=502, detail=str(exc))


@app.get("/api/logs")
def logs(
    minutes: int = Query(default=30, ge=1, le=1440),
    limit: int = Query(default=100, ge=1, le=1000),
    host: str | None = None,
    errors_only: bool = False,
):
    try:
        if errors_only:
            results = loki.recent_errors(
                minutes=minutes,
                limit=limit,
            )
            if host:
                results = [
                    entry for entry in results
                    if entry.get("host", "").lower() == host.lower()
                ]
        else:
            results = loki.recent_logs(
                minutes=minutes,
                limit=limit,
                host=host,
            )

        return {
            "count": len(results),
            "minutes": minutes,
            "host": host,
            "errors_only": errors_only,
            "logs": results,
        }
    except LokiError as exc:
        raise HTTPException(status_code=502, detail=str(exc))


@app.get("/api/hosts/{host_name}/logs")
def host_logs(
    host_name: str,
    minutes: int = Query(default=30, ge=1, le=1440),
    limit: int = Query(default=100, ge=1, le=1000),
):
    allowed_hosts = {
        server["name"].lower()
        for server in settings.servers.values()
    }

    if host_name.lower() not in allowed_hosts:
        raise HTTPException(status_code=404, detail="Unknown monitoring host.")

    try:
        results = loki.recent_logs(
            minutes=minutes,
            limit=limit,
            host=host_name,
        )
        return {
            "host": host_name,
            "count": len(results),
            "logs": results,
        }
    except LokiError as exc:
        raise HTTPException(status_code=502, detail=str(exc))


@app.get("/api/grafana")
def grafana():
    return {
        "status": "CONFIGURED",
        "grafana_url": settings.grafana_url,
        "dashboard_url": grafana_dashboard_url(),
    }


@app.get("/api/incidents")
def get_incidents():
    return build_incident_report()


@app.get("/api/incidents/{incident_id}")
def get_incident(incident_id: str):
    report = build_incident_report()

    for incident in report["incidents"]:
        if incident["id"] == incident_id:
            return incident

    raise HTTPException(
        status_code=404,
        detail="Incident not found.",
    )


# ---------------------------------------------------------------------------
# AI DevOps Agent API
# ---------------------------------------------------------------------------

# The agent reuses the existing Zabbix, Loki and overview integrations.
# Its executor has a strict action allowlist and requires explicit approval.
devops_agent = DevOpsAgent(
    zabbix_client=zabbix,
    loki_client=loki,
    overview_collector=collect_overview,
)


AGENT_API_TOKEN = os.getenv("AGENT_API_TOKEN", "")


def require_agent_token(request: Request, x_agent_token: str = Header(default="")):
    """Actions that change servers need the token. Without a configured token, only localhost may call them."""
    if AGENT_API_TOKEN:
        if not hmac.compare_digest(x_agent_token, AGENT_API_TOKEN):
            raise HTTPException(status_code=401, detail="Missing or wrong X-Agent-Token.")
    elif (request.client.host if request.client else "") not in {"127.0.0.1", "::1", "localhost"}:
        raise HTTPException(status_code=401, detail="Set AGENT_API_TOKEN to allow non-local agent actions.")


class AgentApprovalRequest(BaseModel):
    approved: bool


@app.get("/api/agent/status")
def agent_status():
    return {
        "status": "READY",
        "model": devops_agent.reasoner.model,
        "workflow": [
            "OBSERVE",
            "REASON",
            "PLAN",
            "HUMAN_APPROVAL",
            "EXECUTE",
            "VERIFY",
        ],
        "automatic_remediation": False,
        "approval_mode": "HUMAN_APPROVAL_REQUIRED",
        "demo_fault_injection": "BACKEND_CONTAINER_STOP",
        "allowed_actions": ["restart_nginx", "restart_backend", "restart_database"],
    }


@app.post("/api/agent/investigate", dependencies=[Depends(require_agent_token)])
def agent_investigate(
    mode: str | None = Query(default=None),
    context: str | None = Query(default=None),
):
    try:
        return devops_agent.investigate(mode=mode, context=context)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Agent investigation failed: {exc}")


@app.post("/api/agent/compare", dependencies=[Depends(require_agent_token)])
def agent_compare(
    modes: str = Query(default="rules,llm"),
    context: str | None = Query(default=None),
):
    try:
        mode_list = [m.strip() for m in modes.split(",") if m.strip()]
        return devops_agent.compare(modes=mode_list or ["rules", "llm"], context=context)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Agent comparison failed: {exc}")


@app.get("/api/agent/history")
def agent_history():
    return {"history": devops_agent.get_history()}


@app.on_event("startup")
def start_background_watcher():
    if settings.watcher_enabled:
        devops_agent.start_watcher(settings.watcher_interval_seconds)


@app.on_event("shutdown")
def stop_background_watcher():
    devops_agent.stop_watcher()


@app.get("/api/agent/watcher")
def agent_watcher_status():
    return devops_agent.get_watcher_state()


class WatcherToggleRequest(BaseModel):
    enabled: bool
    interval_seconds: int | None = None


@app.post("/api/agent/watcher/toggle", dependencies=[Depends(require_agent_token)])
def agent_watcher_toggle(request: WatcherToggleRequest):
    if request.enabled:
        return devops_agent.start_watcher(request.interval_seconds)
    return devops_agent.stop_watcher()


@app.post("/api/agent/watcher/auto-heal", dependencies=[Depends(require_agent_token)])
def agent_watcher_auto_heal(request: WatcherToggleRequest):
    return devops_agent.set_auto_heal(request.enabled)


@app.get("/api/agent/discovery")
def agent_discovery():
    from app.agent.discovery import discover_services
    return discover_services()


@app.get("/api/agent/memory")
def agent_memory(limit: int = Query(default=20, ge=1, le=100)):
    return devops_agent.memory.analytics(limit=limit)


@app.get("/api/agent/changes")
def agent_changes(window_minutes: int = Query(default=30, ge=5, le=240)):
    from app.agent.changes import collect_recent_changes
    return collect_recent_changes(window_minutes=window_minutes)


@app.get("/api/agent/k8s/status")
def agent_k8s_status():
    from app.agent.k8s import get_k8s_status
    load = demo.get_active_users()
    metrics = demo.live_metrics()
    return get_k8s_status(active_users=load.get("users", 0), rps=metrics.get("requests_per_second"))


class ScaleRequest(BaseModel):
    replicas: int


@app.post("/api/agent/k8s/scale", dependencies=[Depends(require_agent_token)])
def agent_k8s_scale(request: ScaleRequest):
    from app.agent.k8s import scale_deployment
    return scale_deployment(request.replicas)


@app.get("/api/agent/notify/status")
def agent_notify_status():
    return devops_agent.notifier.status()


class RedactPreviewRequest(BaseModel):
    text: str


@app.post("/api/agent/redact/preview")
def agent_redact_preview(request: RedactPreviewRequest):
    from app.agent.redactor import redact_text
    redacted, count = redact_text(request.text)
    return {"redacted_text": redacted, "redacted_count": count}


@app.post("/api/agent/notify/test", dependencies=[Depends(require_agent_token)])
def agent_notify_test():
    return devops_agent.notifier.notify_incident(
        incident_key="test-webhook-preview",
        title="Test AIOps Alert (Webhook Check)",
        summary="This is a test alert from AI DevOps Control Center confirming webhook formatting & One-Click Approve links.",
        severity="MEDIUM",
        host="Backend",
        action_id="restart_backend",
        plan_id="test-plan",
        suppressed_count=2,
        recall={"seen_before": 3, "success_rate_pct": 100.0, "avg_mttr_seconds": 4.2},
        force=True,
    )


@app.get("/api/agent/plans/{plan_id}/quick-approve")
def agent_quick_approve(plan_id: str, request: Request, token: str = Query(default="")):
    """One-Click Approve link target for Slack / Discord alerts."""
    if AGENT_API_TOKEN:
        if not hmac.compare_digest(token, AGENT_API_TOKEN):
            raise HTTPException(status_code=401, detail="Invalid or missing approval token.")
    elif (request.client.host if request.client else "") not in {"127.0.0.1", "::1", "localhost"}:
        raise HTTPException(status_code=401, detail="Set AGENT_API_TOKEN to allow non-local approvals.")
    try:
        return devops_agent.execute_approved_plan(plan_id=plan_id, approved=True)
    except KeyError:
        raise HTTPException(status_code=404, detail="Plan not found or expired.")
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Quick-approve execution failed: {exc}")


@app.get("/api/agent/plans/{plan_id}")
def agent_get_plan(plan_id: str):
    record = devops_agent.get_plan(plan_id)
    if not record:
        raise HTTPException(status_code=404, detail="Agent plan not found.")

    # Do not expose the full collected SSH/log evidence through this endpoint.
    return {
        "plan": record.get("plan"),
        "diagnosis": record.get("diagnosis"),
        "execution": record.get("execution"),
        "verification": record.get("verification"),
    }


@app.post("/api/agent/plans/{plan_id}/approve", dependencies=[Depends(require_agent_token)])
def agent_approve_plan(plan_id: str, request: AgentApprovalRequest):
    if request.approved is not True:
        raise HTTPException(
            status_code=400,
            detail="Set approved=true to explicitly authorize this plan.",
        )

    try:
        return devops_agent.execute_approved_plan(
            plan_id=plan_id,
            approved=True,
        )
    except KeyError:
        raise HTTPException(status_code=404, detail="Agent plan not found.")
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Plan execution failed: {exc}")


class DemoFaultRequest(BaseModel):
    confirm: bool


@app.post("/api/agent/demo/fault", dependencies=[Depends(require_agent_token)])
def agent_demo_fault(request: DemoFaultRequest):
    """Stop only the demo backend container, then immediately investigate it."""
    if request.confirm is not True:
        raise HTTPException(status_code=400, detail="Explicit demo fault confirmation is required.")
    try:
        injection = devops_agent.executor.inject_backend_fault(confirmed=True)
        if not injection.get("success"):
            raise HTTPException(status_code=502, detail=injection.get("error") or injection.get("stderr") or "Fault injection failed.")
        investigation = devops_agent.investigate()
        return {"fault_injection": injection, "investigation": investigation}
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Demo fault workflow failed: {exc}")


# ----------------------------------------------------------------------------
# Chaos Control Center (demo page): launch scenarios, watch the agent, restore.
# ----------------------------------------------------------------------------
class ScenarioRequest(BaseModel):
    scenario: str


class LoadRequest(BaseModel):
    users: int


@app.get("/demo")
def demo_page():
    page = FRONTEND_DIR / "demo.html"
    if page.exists():
        return FileResponse(str(page))
    raise HTTPException(status_code=404, detail="Demo page not found.")


@app.get("/api/demo/scenarios")
def demo_scenarios():
    return {"scenarios": demo.list_scenarios()}


@app.get("/api/demo/metrics")
def demo_metrics():
    return {
        "metrics": demo.live_metrics(),
        "shop_healthy": demo.shop_healthy(),
        "load": demo.get_active_users(),
    }


@app.get("/api/demo/load")
def demo_get_load():
    return demo.get_active_users()


@app.post("/api/demo/load", dependencies=[Depends(require_agent_token)])
def demo_set_load(request: LoadRequest):
    return demo.set_active_users(request.users)


@app.post("/api/demo/inject", dependencies=[Depends(require_agent_token)])
def demo_inject(request: ScenarioRequest):
    if request.scenario not in demo.SCENARIOS:
        raise HTTPException(status_code=404, detail="Unknown scenario.")
    try:
        return demo.inject(request.scenario)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Injection failed: {exc}")


@app.post("/api/demo/restore", dependencies=[Depends(require_agent_token)])
def demo_restore(request: ScenarioRequest):
    if request.scenario not in demo.SCENARIOS:
        raise HTTPException(status_code=404, detail="Unknown scenario.")
    try:
        return demo.restore(request.scenario)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Restore failed: {exc}")


@app.post("/api/demo/restore-all", dependencies=[Depends(require_agent_token)])
def demo_restore_all():
    try:
        return demo.restore_all()
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Restore-all failed: {exc}")
