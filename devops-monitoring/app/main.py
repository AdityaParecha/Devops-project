"""AIOps control center API + the single-page dashboard."""
import hmac
import re
import threading
from datetime import datetime, timezone
from pathlib import Path

import requests
from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from app import scenarios
from app.agent import DevOpsAgent
from app.agent.service import AgentBusy
from app.agent.observer import prometheus_metrics
from app.clients.loki import LokiClient, LokiError
from app.clients.zabbix import ZabbixClient, ZabbixError
from app.config import settings

FRONTEND_DIR = Path(__file__).resolve().parent.parent / "frontend"

app = FastAPI(title="AIOps Control Center")
app.add_middleware(  # the page is served by this app; no other site may call the API from a browser
    CORSMiddleware, allow_origins=["http://localhost:8001", "http://127.0.0.1:8001"],
    allow_methods=["GET", "POST"], allow_headers=["Content-Type", "X-Agent-Token"],
)
app.mount("/static", StaticFiles(directory=str(FRONTEND_DIR)), name="static")

zabbix = ZabbixClient(url=settings.zabbix_url, username=settings.zabbix_user,
                      password=settings.zabbix_password, timeout=settings.request_timeout)
loki = LokiClient(base_url=settings.loki_url, timeout=settings.request_timeout)


# ---------------------------------------------------------------- Zabbix host metrics
def _metric(items, include, exclude=()):
    for item in items:
        text = f"{item.get('name', '')} {item.get('key_', '')}".lower()
        if any(re.search(p, text) for p in exclude) or not any(re.search(p, text) for p in include):
            continue
        try:
            return {"value": float(item.get("lastvalue", "")), "lastclock": item.get("lastclock")}
        except (TypeError, ValueError):
            continue
    return None


def normalize_host(name: str, data: dict) -> dict:
    items = data.get("items", [])
    idle = _metric(items, [r"cpu.*idle", r"system\.cpu\.util.*idle"])
    cpu = ({"value": round(100.0 - max(0.0, min(100.0, idle["value"])), 2)} if idle
           else _metric(items, [r"^cpu utilization", r"system\.cpu\.util"], [r"guest", r"nice", r"iowait"]))
    clocks = [int(i["lastclock"]) for i in items if str(i.get("lastclock", "")).isdigit() and int(i["lastclock"]) > 0]
    age = int(datetime.now(timezone.utc).timestamp()) - max(clocks) if clocks else None
    return {
        "name": name,
        "status": "HEALTHY" if age is not None and age <= 600 else "STALE",
        "data_age_seconds": age,
        "metrics": {
            "cpu_utilization": cpu,
            "memory_utilization": _metric(items, [r"memory utilization"]),
            "disk_utilization": _metric(items, [r"disk utilization", r"space utilization"]),
        },
    }


def collect_overview() -> dict:
    try:
        snapshot = zabbix.snapshot([s["zabbix_host"] for s in settings.servers.values()])
        problems = zabbix.problems(limit=30)
    except ZabbixError as exc:
        raise HTTPException(status_code=502, detail=f"Zabbix error: {exc}")
    by_name = {k.lower(): v for k, v in snapshot.items()}
    servers = {}
    for key, s in settings.servers.items():
        data = by_name.get(s["zabbix_host"].lower())
        servers[key] = normalize_host(s["name"], data) if data else {"name": s["name"], "status": "NOT_FOUND", "metrics": {}}
    return {"servers": servers, "problems": problems}


agent = DevOpsAgent(loki_client=loki, overview_collector=collect_overview)


# ---------------------------------------------------------------- auth for actions that change servers
def require_local_or_token(request: Request, x_agent_token: str = Header(default="")):
    """The dashboard runs on this laptop, so localhost needs no token. Any other caller must send it."""
    if (request.client.host if request.client else "") in {"127.0.0.1", "::1"}:
        return
    if not settings.agent_api_token or not hmac.compare_digest(x_agent_token, settings.agent_api_token):
        raise HTTPException(status_code=401, detail="Missing or wrong X-Agent-Token.")


ACTION = [Depends(require_local_or_token)]


@app.on_event("startup")
def warm_up_mistral():
    """Load Mistral into memory once at startup so the first explanation during a demo is fast."""
    def _warm():
        try:
            requests.post(f"{settings.ollama_url}/api/generate", timeout=120,
                          json={"model": settings.mistral_model, "prompt": "ok", "keep_alive": "15m",
                                "options": {"num_ctx": 4096, "num_predict": 1}})
        except Exception:
            pass
    threading.Thread(target=_warm, daemon=True).start()


# ---------------------------------------------------------------- read-only endpoints
@app.get("/")
def home():
    return FileResponse(str(FRONTEND_DIR / "index.html"))


@app.get("/api/status")
def status():
    def up(fn) -> bool:
        try:
            return bool(fn())
        except Exception:
            return False

    return {
        "zabbix": up(zabbix.test_connection),
        "loki": up(loki.ready),
        "prometheus": up(lambda: requests.get(f"{settings.prometheus_url}/-/healthy", timeout=3).ok),
        "mistral": up(lambda: settings.mistral_model in requests.get(
            f"{settings.ollama_url}/api/tags", timeout=3).text),
        "groq": bool(settings.groq_api_key),
        "mistral_model": settings.mistral_model,
        "groq_model": settings.groq_model,
        "grafana_url": settings.grafana_dashboard_url,
        "shop_url": settings.shop_url,
    }


@app.get("/api/overview")
def overview():
    return collect_overview()


@app.get("/api/metrics")
def metrics():
    return {"metrics": prometheus_metrics(), "shop_healthy": scenarios.shop_healthy()}


@app.get("/api/logs")
def logs(minutes: int = Query(15, ge=1, le=1440), limit: int = Query(40, ge=1, le=500)):
    try:
        return {"logs": loki.recent_logs(minutes=minutes, limit=limit)}
    except LokiError as exc:
        raise HTTPException(status_code=502, detail=str(exc))


@app.get("/api/scenarios")
def list_scenarios():
    return {"scenarios": scenarios.list_scenarios()}


# ---------------------------------------------------------------- agent
class Approval(BaseModel):
    approved: bool


@app.post("/api/agent/investigate", dependencies=ACTION)
def investigate(mode: str | None = None, context: str | None = None):
    try:
        return agent.investigate(mode=mode, context=context)
    except AgentBusy as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Investigation failed: {exc}")


@app.get("/api/agent/plans/{plan_id}")
def get_plan(plan_id: str):
    record = agent.get_plan(plan_id)
    if not record:
        raise HTTPException(status_code=404, detail="Plan not found.")
    return record


@app.post("/api/agent/plans/{plan_id}/approve", dependencies=ACTION)
def approve(plan_id: str, body: Approval):
    if body.approved is not True:
        raise HTTPException(status_code=400, detail="Set approved=true to authorize this plan.")
    try:
        return agent.execute_approved_plan(plan_id, approved=True)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc))


# ---------------------------------------------------------------- demo scenarios
def _scenario(scenario_id: str) -> str:
    if scenario_id not in scenarios.SCENARIOS:
        raise HTTPException(status_code=404, detail="Unknown scenario.")
    return scenario_id


@app.post("/api/scenarios/restore-all", dependencies=ACTION)
def restore_all():
    return scenarios.restore_all()


@app.post("/api/scenarios/{scenario_id}/inject", dependencies=ACTION)
def inject(scenario_id: str):
    return scenarios.inject(_scenario(scenario_id))


@app.post("/api/scenarios/{scenario_id}/restore", dependencies=ACTION)
def restore(scenario_id: str):
    return scenarios.restore(_scenario(scenario_id))
