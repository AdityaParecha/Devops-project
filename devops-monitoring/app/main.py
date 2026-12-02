"""AIOps control center API + the single-page dashboard."""
import hmac
import re
import threading
from datetime import datetime, timezone
from pathlib import Path

import requests
from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from app import audit, load, scenarios
from app.slo import slo_status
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


# ---------------------------------------------------------------- who is acting (for the audit trail)
class Actor(BaseModel):
    name: str
    source: str


def actor(request: Request, x_operator: str = Header(default="")) -> Actor:
    name = re.sub(r"[^\w .@-]", "", x_operator).strip()[:40] or "unknown"
    host = request.client.host if request.client else "?"
    return Actor(name=name, source="dashboard" if host in {"127.0.0.1", "::1"} else f"remote {host}")


# The demo scenario injected most recently; it becomes the fault start in the next post-mortem.
last_fault: dict | None = None
FAULT_MAX_AGE_S = 20 * 60


# ---------------------------------------------------------------- agent
class Approval(BaseModel):
    approved: bool


@app.post("/api/agent/investigate", dependencies=ACTION)
def investigate(mode: str | None = None, context: str | None = None, who: Actor = Depends(actor)):
    try:
        result = agent.investigate(mode=mode, context=context)
    except AgentBusy as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    except Exception as exc:
        audit.record(who.name, who.source, "investigate", result="FAILED", detail=str(exc))
        raise HTTPException(status_code=500, detail=f"Investigation failed: {exc}")
    proposed = [p["action_id"] for p in result["plans"] if p["approval_required"]]
    audit.record(who.name, who.source, "investigate", result=result["tier"],
                 detail=f"findings: {[f['title'] for f in result['diagnosis']['findings']]}; proposed: {proposed}")
    return result


@app.get("/api/agent/plans/{plan_id}")
def get_plan(plan_id: str):
    record = agent.get_plan(plan_id)
    if not record:
        raise HTTPException(status_code=404, detail="Plan not found.")
    return record


@app.post("/api/agent/plans/{plan_id}/approve", dependencies=ACTION)
def approve(plan_id: str, body: Approval, who: Actor = Depends(actor)):
    global last_fault
    if body.approved is not True:
        raise HTTPException(status_code=400, detail="Set approved=true to authorize this plan.")
    fault = last_fault
    if fault and (datetime.now(timezone.utc) - datetime.fromisoformat(fault["at"])).total_seconds() > FAULT_MAX_AGE_S:
        fault = None
    try:
        result = agent.execute_approved_plan(plan_id, approved=True, operator=who.name, fault=fault)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    ex = result["execution"]
    audit.record(who.name, who.source, f"approve {ex.get('action_id', '?')}", target=ex.get("host", ""),
                 result=result["status"], detail=f"exit {ex.get('exit_code')}; post-mortem {result['postmortem_url']}")
    if result["status"] == "RECOVERED":
        last_fault = None
    return result


# ---------------------------------------------------------------- SLO, post-mortems, audit trail
@app.get("/api/slo")
def slo():
    return slo_status()


@app.get("/api/postmortems")
def list_postmortems():
    return {"postmortems": agent.postmortems()}


@app.get("/api/postmortems/{plan_id}")
def get_postmortem(plan_id: str):
    record = agent.get_plan(plan_id)
    if not record or not record.get("postmortem"):
        raise HTTPException(status_code=404, detail="No post-mortem for this incident.")
    return PlainTextResponse(record["postmortem"], media_type="text/markdown",
                             headers={"Content-Disposition": f'attachment; filename="postmortem-{plan_id[:8]}.md"'})


@app.get("/api/audit")
def audit_log(limit: int = Query(30, ge=1, le=500)):
    return {"entries": audit.recent(limit)}


# ---------------------------------------------------------------- user load simulator
@app.get("/api/load")
def load_status():
    return load.status()


@app.post("/api/load", dependencies=ACTION)
def set_load(users: int = Query(..., ge=0, le=load.MAX_USERS), who: Actor = Depends(actor)):
    result = load.set_users(users)
    audit.record(who.name, who.source, f"set user load to {users}", target="shop (via nginx)",
                 result="OK", detail=f"auto-stops after {load.MAX_MINUTES} min" if users else "load stopped")
    return result


# ---------------------------------------------------------------- demo scenarios
def _scenario(scenario_id: str) -> str:
    if scenario_id not in scenarios.SCENARIOS:
        raise HTTPException(status_code=404, detail="Unknown scenario.")
    return scenario_id


@app.post("/api/scenarios/restore-all", dependencies=ACTION)
def restore_all(who: Actor = Depends(actor)):
    global last_fault
    result = scenarios.restore_all()
    last_fault = None
    audit.record(who.name, who.source, "restore everything", target="all servers",
                 result="shop healthy" if result["shop_healthy"] else "shop not healthy yet")
    return result


@app.post("/api/scenarios/{scenario_id}/inject", dependencies=ACTION)
def inject(scenario_id: str, who: Actor = Depends(actor)):
    global last_fault
    s = scenarios.SCENARIOS[_scenario(scenario_id)]
    result = scenarios.inject(scenario_id)
    if result["ok"]:
        last_fault = {"scenario": scenario_id, "title": s["title"],
                      "at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    audit.record(who.name, who.source, f"inject fault: {s['title']}", target=s["server"],
                 result="OK" if result["ok"] else "FAILED", detail="" if result["ok"] else result.get("error", ""))
    return result


@app.post("/api/scenarios/{scenario_id}/restore", dependencies=ACTION)
def restore(scenario_id: str, who: Actor = Depends(actor)):
    global last_fault
    s = scenarios.SCENARIOS[_scenario(scenario_id)]
    result = scenarios.restore(scenario_id)
    last_fault = None
    audit.record(who.name, who.source, f"undo fault: {s['title']}", target=s["server"],
                 result="OK" if result["ok"] else "FAILED")
    return result
