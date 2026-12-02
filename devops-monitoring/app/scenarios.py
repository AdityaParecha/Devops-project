"""Fault scenarios for the live demo: only faults that were tested and that the agent can fix.

Each scenario has a fixed inject command, a fixed restore command and the allowlisted action the
agent is expected to propose. Every inject is bounded (timeouts) so nothing runs forever.
"""
from __future__ import annotations

import requests

from app.agent import ssh
from app.config import settings

S = settings
CLI, APP, DB, NGINX, MON = S.container_cli, S.app_container, S.db_container, S.nginx_service, S.monitoring_services
FILL = "/var/tmp/aiops-fill"
CPU_HOG = "nohup timeout 300 sh -c 'while :; do :; done' >/dev/null 2>&1 &"  # one core, stops after 5 min
CPU_HOG_STOP = "pkill -f 'do :; don[e]' || true"
DB_LOCK = (f'{CLI} exec -d {DB} psql -U {S.db_user} -d {S.db_name} -c '
           '"BEGIN; LOCK TABLE products IN ACCESS EXCLUSIVE MODE; SELECT pg_sleep(600);"')
DB_UNLOCK = (f'{CLI} exec {DB} psql -U {S.db_user} -d {S.db_name} -tAc "select count(pg_terminate_backend(pid)) '
             f"from pg_stat_activity where datname='{S.db_name}' and pid<>pg_backend_pid() and state<>'idle' "
             "and now()-query_start > interval '5 seconds'\"")

SCENARIOS = {
    "backend_stopped": dict(
        title="Backend container stopped", category="Availability", server="backend", settle=5,
        description="The shop's application container is stopped, so the shop API goes offline.",
        inject=f"{CLI} stop -t 2 {APP}", restore=f"{CLI} start {APP}", fix="restart_backend"),
    "backend_killed": dict(
        title="Backend container crashed", category="Availability", server="backend", settle=5,
        description="The application container is killed abruptly (SIGKILL), like a crash.",
        inject=f"{CLI} kill {APP}", restore=f"{CLI} start {APP}", fix="restart_backend"),
    "database_stopped": dict(
        title="Database stopped", category="Availability", server="database", settle=5,
        description="PostgreSQL is stopped. The agent must restart only the database, not the backend.",
        inject=f"{CLI} stop -t 2 {DB}", restore=f"{CLI} start {DB}", fix="restart_database"),
    "nginx_stopped": dict(
        title="Web server stopped", category="Availability", server="frontend", settle=5,
        description="Nginx is stopped on the frontend, so the storefront stops responding.",
        inject=f"sudo -n systemctl stop {NGINX}", restore=f"sudo -n systemctl start {NGINX}", fix="restart_nginx"),
    "backend_cpu_hog": dict(
        title="Runaway CPU process", category="Resources", server="backend", settle=15,
        description="A busy-loop process eats a full CPU core on the backend.",
        inject=CPU_HOG, restore=CPU_HOG_STOP, fix="kill_runaway_backend"),
    "backend_disk_full": dict(
        title="Disk filling up", category="Resources", server="backend", settle=5,
        description="A huge temporary file fills most of the backend's free disk space.",
        inject=f"fallocate -l $(df --output=avail -B1 / | tail -1 | awk '{{print int($1*0.9)}}') {FILL}",
        restore=f"rm -f {FILL}", fix="clean_tmp_backend"),
    "db_lock_contention": dict(
        title="Database lock", category="Database", server="database", settle=35,
        description="A stuck transaction locks the products table and blocks shop queries.",
        inject=DB_LOCK, restore=DB_UNLOCK, fix="kill_long_db_queries"),
    "backend_monitoring_down": dict(
        title="Monitoring agents down", category="Monitoring", server="backend", settle=5,
        description="Zabbix agent and Alloy stop on the backend, so its metrics and logs go stale.",
        inject=f"sudo -n systemctl stop {MON}", restore=f"sudo -n systemctl start {MON}",
        fix="restart_monitoring_backend"),
}


def list_scenarios() -> list[dict]:
    return [{"id": k, **{f: v[f] for f in ("title", "category", "server", "description", "settle", "fix")}}
            for k, v in SCENARIOS.items()]


def inject(scenario_id: str) -> dict:
    s = SCENARIOS[scenario_id]
    res = ssh.run(s["server"], s["inject"], timeout=20)
    return {"scenario": scenario_id, "ok": res["connected"] and res["exit_code"] == 0,
            "settle_seconds": s["settle"], "error": res["error"]}


def restore(scenario_id: str) -> dict:
    s = SCENARIOS[scenario_id]
    res = ssh.run(s["server"], s["restore"], timeout=20)
    return {"scenario": scenario_id, "ok": res["connected"], "error": res["error"]}


def restore_all() -> dict:
    """Undo every scenario, then start the tiers in dependency order (database -> backend -> nginx)."""
    for server, command in (
        ("backend", CPU_HOG_STOP), ("backend", f"rm -f {FILL}"),
        ("backend", f"sudo -n systemctl start {MON} || true"), ("database", DB_UNLOCK),
        ("database", f"{CLI} start {DB}"), ("backend", f"{CLI} start {APP}"),
        ("frontend", f"sudo -n systemctl start {NGINX} || true"),
    ):
        ssh.run(server, command, timeout=20)
    return {"ok": True, "shop_healthy": shop_healthy()}


def shop_healthy() -> bool:
    """End-to-end: through nginx on the frontend, the shop must report a healthy database."""
    try:
        r = requests.get(f"{settings.shop_url}/api/health", timeout=3)
        return r.ok and r.json().get("database") == "healthy"
    except Exception:
        return False
