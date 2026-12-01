"""Demo / Chaos Control Center backend.

Catalogue of fault and traffic scenarios that can be launched from the demo page,
each with an inject command, a restore command and UI metadata. The inject/restore
commands mirror the ones used by tests/run_faults.py (the proven set) but are built
from app.config.settings so nothing is hardcoded.

Traffic scenarios ("resilience") run bounded, self-clearing load against the shop's
OWN endpoints from the backend host; they never target anything outside this project.

All commands run over the agent's existing SSH settings. Only the fixed commands in
this file are ever executed; nothing here takes free-form input from the client.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
import random
import sys
import threading
import time
import requests

from app.config import settings
from app.agent.observer import PROM_QUERIES, PROMETHEUS_URL
from app.agent.verifier import Verifier

APP = settings.app_container
DB = settings.db_container
CTR = settings.container_runtime
NGINX = settings.nginx_service
MON = settings.monitoring_services
DB_IP = settings.servers["database"]["ssh_host"]
APP_URL = settings.app_base_url  # http://127.0.0.1:8000

# ---- shared fragments (identical in spirit to tests/run_faults.py) ----
HOG = "while :; do :; done"
FILL = "/var/tmp/aiops-fill"
NGX = "/etc/nginx/sites-available/default"
MEMHOG = ('nohup timeout 900 python3 -c "import time; a = bytearray(550 * 1024 * 1024); '
          'time.sleep(900)  # aiops_memhog" >/dev/null 2>&1 &')
LOCK = (f'{CTR} exec -d {DB} psql -U {settings.db_user} -d {settings.db_name} -c '
        '"BEGIN; LOCK TABLE products IN ACCESS EXCLUSIVE MODE; SELECT pg_sleep(900);"')
KILL_LONG = (f'{CTR} exec {DB} psql -U {settings.db_user} -d {settings.db_name} -tAc '
             '"select count(pg_terminate_backend(pid)) from pg_stat_activity where '
             f"datname='{settings.db_name}' and pid<>pg_backend_pid() and state<>'idle' "
             "and now()-query_start > interval '5 seconds'\"")
PART = f"sudo -n iptables -{{op}} OUTPUT -d {DB_IP} -p tcp --dport {settings.db_port} -j REJECT"

# ---- bounded traffic generators against the shop's own endpoints ----
FLOOD = ("nohup python3 -c \"import time,urllib.request; t=time.time()+45\\n"
         "while time.time()<t:\\n"
         " for p in ('/api/products','/api/orders'):\\n"
         f"  try: urllib.request.urlopen('{APP_URL}'+p+'?x=aiops_flood',timeout=2).read()\\n"
         "  except Exception: pass\\n"
         " time.sleep(0.03)\" >/dev/null 2>&1 &")
SCAN = ("nohup python3 -c \"import time,urllib.request\\n"
        "for p in ('/admin','/.env','/wp-login.php','/api/secret','/phpmyadmin','/api/users','/backup.zip'):\\n"
        " for _ in range(12):\\n"
        f"  try: urllib.request.urlopen('{APP_URL}'+p+'?scan=aiops_scan',timeout=2).read()\\n"
        "  except Exception: pass\\n"
        " time.sleep(0.2)\" >/dev/null 2>&1 &")
_IS_LOCAL_MAC = settings.local_mode and sys.platform == "darwin"
DISK_FILL_CMD = (
    f"python3 -c \"open('{FILL}','wb').truncate(250*1024*1024)\""
    if _IS_LOCAL_MAC
    else f"fallocate -l $(df --output=avail -B1 / | tail -1 | awk '{{print int($1*0.95)}}') {FILL}"
)
CPU_HOG_CMD = (
    "for i in 1 2; do nohup python3 -c \"import time; t=time.time()+120; "
    "exec('while time.time()<t: pass  # aiops_cpuhog')\" >/dev/null 2>&1 & done"
    if _IS_LOCAL_MAC
    else f"for i in 1 2; do nohup timeout 900 sh -c '{HOG}' >/dev/null 2>&1 & done"
)
CPU_HOG_RESTORE = "pkill -f 'aiops_cpuhog|do :; don\\[e\\]' || true"


def _s(server, title, category, severity, desc, inject, restore, expect, icon, settle=5):
    return dict(id=None, server=server, title=title, category=category, severity=severity,
                description=desc, inject=inject, restore=restore, expect=expect, icon=icon,
                settle=settle)


# id -> scenario. Order defines display order.
SCENARIOS: dict[str, dict] = {
    "backend_stopped": _s(
        "backend", "Backend container stopped", "Availability", "HIGH",
        "The demo application container is stopped, taking the shop API offline.",
        f"{CTR} stop -t 2 {APP}", f"{CTR} start {APP}", "restart_backend", "▣"),
    "backend_killed": _s(
        "backend", "Backend container killed", "Availability", "HIGH",
        "The application container is killed abruptly (SIGKILL), as in a crash.",
        f"{CTR} kill {APP}", f"{CTR} start {APP}", "restart_backend", "✖"),
    "database_stopped": _s(
        "database", "Database container stopped", "Availability", "CRITICAL",
        "PostgreSQL is stopped; the backend can no longer serve data.",
        f"{CTR} stop -t 2 {DB}", f"{CTR} start {DB}", "restart_database", "▤"),
    "nginx_stopped": _s(
        "frontend", "Nginx stopped", "Availability", "HIGH",
        "The web server is stopped, so the storefront stops responding.",
        f"sudo -n systemctl stop {NGINX}", f"sudo -n systemctl start {NGINX}",
        "restart_nginx", "◧"),
    "nginx_broken_config": _s(
        "frontend", "Nginx broken config", "Configuration", "HIGH",
        "The nginx config is corrupted and the service is stopped. A plain restart "
        "cannot fix it, so the agent must try and then honestly escalate.",
        f"sudo -n cp {NGX} /tmp/ngx.bak && echo 'broken;;' | sudo -n tee -a {NGX} >/dev/null "
        f"&& sudo -n systemctl stop {NGINX}",
        f"[ -f /tmp/ngx.bak ] && sudo -n cp /tmp/ngx.bak {NGX} && rm -f /tmp/ngx.bak; "
        f"sudo -n systemctl start {NGINX}",
        "escalate:restart_nginx", "⚠"),
    "backend_cpu_hog": _s(
        "backend", "Runaway CPU processes", "Resource", "HIGH",
        "Two busy-loop processes peg the backend CPU.",
        CPU_HOG_CMD, CPU_HOG_RESTORE, "kill_runaway_backend", "▲", settle=15),
    "backend_memory_hog": _s(
        "backend", "Runaway memory process", "Resource", "HIGH",
        "A process allocates ~550 MB, pressuring memory on the small instance.",
        MEMHOG, "pkill -f 'aiops_memho[g]' || true", "kill_runaway_backend", "▣", settle=20),
    "backend_disk_full": _s(
        "backend", "Disk filled", "Resource", "HIGH",
        "A large temp file fills ~95% of the backend root disk.",
        DISK_FILL_CMD, f"rm -f {FILL}", "clean_tmp_backend", "◳"),
    "db_lock_contention": _s(
        "database", "Database lock contention", "Database", "HIGH",
        "An exclusive lock on the products table blocks shop queries.",
        LOCK, KILL_LONG, "kill_long_db_queries", "⬢", settle=35),
    "backend_db_partition": _s(
        "backend", "Backend↔Database partition", "Network", "CRITICAL",
        "A firewall rule blocks TCP 5432 from backend to database. No restart can fix "
        "a network partition, so the agent must flag it and take no action.",
        PART.format(op="I"), PART.format(op="D") + " 2>/dev/null || true",
        "flag:Backend:network", "⇥", settle=20),
    "backend_monitoring_down": _s(
        "backend", "Monitoring agents down", "Monitoring", "MEDIUM",
        "Zabbix agent and Alloy are stopped on the backend, so its telemetry goes stale.",
        f"sudo -n systemctl stop {MON}", f"sudo -n systemctl start {MON}",
        "restart_monitoring_backend", "◎"),
    "database_slow_network": _s(
        "database", "Slow database network", "Network", "HIGH",
        "A 400 ms network delay is added on the database link, raising request latency.",
        "sudo -n tc qdisc replace dev tailscale0 root netem delay 400ms",
        "sudo -n tc qdisc del dev tailscale0 root 2>/dev/null || true",
        "flag:Backend:latency", "◴", settle=60),
    # ---- resilience / traffic (self-shop, bounded, auto-clearing; detection only) ----
    "traffic_spike": _s(
        "backend", "Traffic spike (own shop)", "Traffic", "MEDIUM",
        "A bounded burst of requests is sent to the shop's own product/order endpoints "
        "for 45 s to raise throughput and latency. It stops on its own; no auto-fix.",
        FLOOD, "pkill -f aiops_flood || true", "flag:Backend:latency", "⇡", settle=20),
    "bad_path_scan": _s(
        "backend", "Suspicious path scan (own shop)", "Traffic", "LOW",
        "A bounded scan requests common probe paths (/admin, /.env, …) on the shop for "
        "30 s, generating 404s visible in the logs. Detection only; it clears itself.",
        SCAN, "pkill -f aiops_scan || true", None, "⌕", settle=10),
}
for _id, _sc in SCENARIOS.items():
    _sc["id"] = _id

_verifier = Verifier(None, None)  # reused only for its SSH helper (agent SSH settings)


def list_scenarios() -> list[dict]:
    return [{k: v for k, v in s.items() if k not in ("inject", "restore")}
            for s in SCENARIOS.values()]


def _run(server_key: str, command: str) -> dict:
    res = _verifier._ssh(server_key, command)
    return {"connected": bool(res.get("connected")), "exit_code": res.get("exit_code"),
            "output": str(res.get("output", ""))[:600], "error": str(res.get("error", ""))[:600]}


def inject(scenario_id: str) -> dict:
    s = SCENARIOS[scenario_id]
    res = _run(s["server"], s["inject"])
    ok = res["connected"] and res.get("exit_code") == 0
    return {"scenario": scenario_id, "server": s["server"], "ok": ok,
            "settle_seconds": s["settle"], "expect": s["expect"], "result": res}


def restore(scenario_id: str) -> dict:
    s = SCENARIOS[scenario_id]
    res = _run(s["server"], s["restore"])
    return {"scenario": scenario_id, "server": s["server"],
            "ok": res["connected"], "result": res}


def restore_all() -> dict:
    """Undo every scenario and bring the three tiers back in dependency order."""
    steps = [
        ("backend", CPU_HOG_RESTORE),
        ("backend", f"rm -f {FILL}"),
        ("backend", "pkill -f 'aiops_memho[g]' || true"),
        ("backend", "pkill -f aiops_flood || true"),
        ("backend", "pkill -f aiops_scan || true"),
        ("database", "sudo -n tc qdisc del dev tailscale0 root 2>/dev/null || true"),
        ("backend", PART.format(op="D") + " 2>/dev/null || true"),
        ("backend", f"sudo -n systemctl start {MON} || true"),
        ("database", KILL_LONG),
        ("frontend", f"[ -f /tmp/ngx.bak ] && sudo -n cp /tmp/ngx.bak {NGX} && rm -f /tmp/ngx.bak; "
                     f"sudo -n systemctl start {NGINX} || true"),
        ("database", f"{CTR} start {DB}"),
        ("backend", f"{CTR} start {APP}"),
        ("frontend", f"sudo -n systemctl start {NGINX} || true"),
    ]
    for key, cmd in steps:
        _run(key, cmd)
    return {"ok": True, "healthy": shop_healthy()}


def shop_healthy() -> bool:
    url = (settings.app_health_url
           if settings.is_local_host("frontend")
           else f"http://{settings.servers['frontend']['ssh_host']}/api/health")
    try:
        r = requests.get(url, timeout=4)
        return r.ok and r.json().get("database") == "healthy"
    except Exception:
        return False


_LOAD_LOCK = threading.Lock()
_LOAD_STATE = {"users": 0, "requests": 0, "errors": 0, "stop": None, "threads": []}


def _load_worker(stop_evt: threading.Event):
    paths = ["/api/products", "/api/orders?limit=5", "/api/stats", "/api/health"]
    base = settings.app_base_url
    while not stop_evt.is_set():
        try:
            if random.random() < 0.15:
                r = requests.post(
                    f"{base}/api/orders",
                    json={"product_id": random.randint(1, 4), "quantity": random.randint(1, 3)},
                    timeout=3,
                )
            else:
                r = requests.get(f"{base}{random.choice(paths)}", timeout=3)
            with _LOAD_LOCK:
                _LOAD_STATE["requests"] += 1
                if r.status_code >= 500:
                    _LOAD_STATE["errors"] += 1
        except Exception:
            with _LOAD_LOCK:
                _LOAD_STATE["requests"] += 1
                _LOAD_STATE["errors"] += 1
        stop_evt.wait(random.uniform(0.35, 0.9))


def set_active_users(users: int) -> dict:
    users = max(0, min(50, int(users)))
    with _LOAD_LOCK:
        old_stop = _LOAD_STATE["stop"]
        if old_stop is not None:
            old_stop.set()
        _LOAD_STATE["threads"] = []
        _LOAD_STATE["users"] = users
        if users > 0:
            stop_evt = threading.Event()
            _LOAD_STATE["stop"] = stop_evt
            for _ in range(users):
                t = threading.Thread(target=_load_worker, args=(stop_evt,), daemon=True)
                t.start()
                _LOAD_STATE["threads"].append(t)
        else:
            _LOAD_STATE["stop"] = None
    return get_active_users()


def get_active_users() -> dict:
    with _LOAD_LOCK:
        return {
            "users": _LOAD_STATE["users"],
            "requests": _LOAD_STATE["requests"],
            "errors": _LOAD_STATE["errors"],
        }


def live_metrics() -> dict:
    """Current shop metrics from Prometheus for the live charts (no SSH)."""
    def _q(name: str, query: str) -> tuple[str, float | None]:
        r = requests.get(f"{PROMETHEUS_URL}/api/v1/query", params={"query": query}, timeout=4)
        r.raise_for_status()
        result = r.json()["data"]["result"]
        v = float(result[0]["value"][1]) if result else None
        return name, (None if v is None or v != v else round(v, 4))

    out: dict = {}
    try:
        with ThreadPoolExecutor(max_workers=len(PROM_QUERIES)) as pool:
            futs = [pool.submit(_q, name, query) for name, query in PROM_QUERIES.items()]
            for fut in as_completed(futs):
                name, val = fut.result()
                out[name] = val
    except Exception as exc:
        return {"error": f"{type(exc).__name__}: {exc}"}
    if out.get("scrape_up") == 0.0:
        out["error_ratio_5xx"] = 1.0
    return out
