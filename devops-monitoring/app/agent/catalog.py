"""Single source of truth for what the agent can see and do.

  DIAGNOSTICS  read-only commands the Observer runs on each host
  detect()     turns their output into conditions, each with the one allowlisted action that fixes it
  ACTIONS      the fixed remediation allowlist (the only commands the Executor will ever run)
  CHECKS       what the Verifier re-runs after an action; SHOP_CHECK must also pass

Models never see or produce these commands.
"""
from __future__ import annotations

from app.config import settings

HOSTS = {"frontend": "Frontend", "backend": "Backend", "database": "Database"}

S = settings
CLI, APP, DB, NGINX, MON, USER = (S.container_cli, S.app_container, S.db_container,
                                  S.nginx_service, S.monitoring_services, S.ssh_user)
PSQL = f"{CLI} exec {DB} psql -U {S.db_user} -d {S.db_name} -tAc"
LONG_QUERIES = (f"from pg_stat_activity where datname='{S.db_name}' and pid<>pg_backend_pid() "
                f"and state<>'idle' and now()-query_start > interval '{S.long_query_seconds} seconds'")

# A runaway process: owned by the login user, not inside a container, not a system/agent process,
# and above the CPU or memory threshold. Prints "pid comm %cpu %mem".
_SAFE = ("systemd|sd-pam|sshd|sshd-session|bash|sh-login|podman|conmon|catatonit|pasta|pasta.avx2|"
         "slirp4netns|rootlessport|ps|awk|sort|head|grep|sudo")
RUNAWAY_FIND = (f"ps -u {USER} -o pid=,pcpu=,pmem=,comm=,cgroup= --sort=-pcpu | "
                f"awk '$5 !~ /libpod/ && $4 !~ /^({_SAFE})$/ && ($2 > {S.runaway_cpu_threshold} || "
                f"$3 > {S.runaway_mem_threshold}) {{print $1, $4, $2, $3}}' | head -3")
LARGE_TMP_FIND = f"find /var/tmp /tmp -xdev -type f -user {USER} -size +{S.large_tmp_mb}M 2>/dev/null | head -5"
MON_STATE = f"systemctl is-active {MON} | paste -sd' '"
MON_OK = " ".join(["active"] * len(MON.split()))  # one "active" per service
STATE = CLI + " inspect -f '{{.State.Status}}' "

# ------------------------------------------------------------------ diagnostics (read-only)
_COMMON = {
    "system": "hostname && uptime",
    "memory": "free -m",
    "disk": "df -h",
    "cpu_processes": "ps -eo pid,comm,%cpu,%mem --sort=-%cpu | head -10",
    "monitoring_agents": MON_STATE,
    "runaway_processes": RUNAWAY_FIND,
    "large_tmp_files": LARGE_TMP_FIND,
}
# Logs come from Loki, not from `docker logs` over SSH: on rootless Podman that command is slow and
# memory-hungry, and repeated calls piled up and froze the 1 GB backend.
DIAGNOSTICS = {
    "frontend": {**_COMMON,
                 "nginx_status": f"systemctl is-active {NGINX}"},
    "backend": {**_COMMON,
                "app_container_state": STATE + APP,
                "app_health": f"curl -s -m 5 {S.app_health_url} || echo unreachable"},
    "database": {**_COMMON,
                 "postgres_container_state": STATE + DB,
                 "db_long_queries": f'{PSQL} "select count(*) {LONG_QUERIES}"'},
}


# ------------------------------------------------------------------ detection
def _out(evidence: dict, key: str, name: str) -> str | None:
    host = evidence.get("ssh", {}).get(key, {})
    if not host.get("connected"):
        return None
    return str(host.get("diagnostics", {}).get(name, {}).get("output", "")).strip()


def _cond(kind, key, action, title, reason, severity):
    return dict(kind=kind, key=key, host=HOSTS[key], action=action, title=title, reason=reason, severity=severity)


def detect(evidence: dict) -> list[dict]:
    """Conditions found in the evidence. A stopped service is the root cause, so when one is
    found only stopped services are returned. If the database is down, the backend is not
    restarted (it recovers by itself once the database is back)."""
    stopped = []
    db_state = (_out(evidence, "database", "postgres_container_state") or "").lower()
    if db_state in {"exited", "dead"}:
        stopped.append(_cond("service_stopped", "database", "restart_database",
                             "PostgreSQL container is not running",
                             f"Container state is '{db_state}'.", "CRITICAL"))
    app_state = (_out(evidence, "backend", "app_container_state") or "").lower()
    if app_state in {"exited", "dead"} and not stopped:
        stopped.append(_cond("service_stopped", "backend", "restart_backend",
                             "Demo application container is not running",
                             f"Container state is '{app_state}'.", "HIGH"))
    nginx_state = (_out(evidence, "frontend", "nginx_status") or "").lower()
    if nginx_state in {"inactive", "failed"}:
        stopped.append(_cond("service_stopped", "frontend", "restart_nginx",
                             "Nginx is not active on Frontend",
                             f"systemctl reports nginx '{nginx_state}'.", "HIGH"))
    if stopped:
        return stopped

    found = []
    for key, host in HOSTS.items():
        agents = _out(evidence, key, "monitoring_agents")
        if agents and agents != MON_OK:
            found.append(_cond("monitoring_down", key, f"restart_monitoring_{key}",
                               f"Monitoring agents not running on {host}",
                               f"{MON} state is '{agents}' (expected '{MON_OK}'); "
                               "metrics and logs from this host are going stale.", "MEDIUM"))
        runaway = _out(evidence, key, "runaway_processes")
        if runaway:
            pid, comm, cpu, mem = (runaway.splitlines()[0].split() + ["?"] * 4)[:4]
            found.append(_cond("runaway_process", key, f"kill_runaway_{key}",
                               f"Runaway process on {host} (high cpu/memory)",
                               f"Non-container process '{comm}' (PID {pid}) uses {cpu}% cpu and {mem}% memory.",
                               "HIGH"))
        tmp = _out(evidence, key, "large_tmp_files")
        if tmp:
            found.append(_cond("tmp_disk_fill", key, f"clean_tmp_{key}",
                               f"Disk filled by large temporary files on {host}",
                               f"Large files in temp directories: {', '.join(tmp.splitlines()[:3])}.", "HIGH"))
    long_q = _out(evidence, "database", "db_long_queries")
    if long_q and long_q.isdigit() and int(long_q) > 0:
        found.append(_cond("db_long_queries", "database", "kill_long_db_queries",
                           "Long-running / blocking database queries on Database",
                           f"{long_q} session(s) active for more than {S.long_query_seconds} s; "
                           "they hold locks and block shop queries.", "HIGH"))
    return found


# ------------------------------------------------------------------ allowlisted actions + checks
def _action(key, description, command, check, ok):
    return (dict(server_key=key, description=description, command=command),
            dict(server_key=key, command=check, ok=ok))


_defs = {
    "restart_nginx": _action(
        "frontend", "Restart Nginx on Frontend", f"sudo -n systemctl restart {NGINX}",
        f"systemctl is-active {NGINX}; curl -s -o /dev/null -w '%{{http_code}}' -m 5 http://127.0.0.1/",
        lambda o: o.split()[:1] == ["active"] and o.split()[-1].startswith("2")),  # "active" + HTTP 2xx
    "restart_backend": _action(
        "backend", "Restart the shop application container on Backend", f"{CLI} restart {APP}",
        STATE + APP, lambda o: o.strip() == "running"),
    "restart_database": _action(
        "database", "Restart the PostgreSQL container on Database", f"{CLI} restart {DB}",
        STATE + DB, lambda o: o.strip() == "running"),
    "kill_long_db_queries": _action(
        "database", f"Terminate database sessions running longer than {S.long_query_seconds} s",
        f'{PSQL} "select count(pg_terminate_backend(pid)) {LONG_QUERIES}"',
        f'{PSQL} "select count(*) {LONG_QUERIES}"', lambda o: o.strip() == "0"),
}
for _key, _host in HOSTS.items():
    _defs[f"restart_monitoring_{_key}"] = _action(
        _key, f"Restart {MON} on {_host}", f"sudo -n systemctl restart {MON}",
        MON_STATE, lambda o: o.strip() == MON_OK)
    _defs[f"kill_runaway_{_key}"] = _action(
        _key, f"Terminate the runaway non-container process(es) on {_host}",
        f"p=$({RUNAWAY_FIND} | awk '{{print $1}}' | paste -sd' '); [ -n \"$p\" ] && kill $p; sleep 2; "
        f"for x in $p; do kill -0 $x 2>/dev/null && kill -9 $x; done; echo killed:$p",
        RUNAWAY_FIND, lambda o: o.strip() == "")
    _defs[f"clean_tmp_{_key}"] = _action(
        _key, f"Delete large (>{S.large_tmp_mb} MB) user temp files on {_host}",
        # unreadable system dirs make find exit 1; the verifier checks the real result
        f"find /var/tmp /tmp -xdev -type f -user {USER} -size +{S.large_tmp_mb}M -print -delete 2>/dev/null || true",
        LARGE_TMP_FIND, lambda o: o.strip() == "")

ACTIONS = {k: v[0] for k, v in _defs.items()}
CHECKS = {k: v[1] for k, v in _defs.items()}

# End-to-end check after every action: the shop must report a healthy database.
SHOP_CHECK = dict(server_key="backend", command=f"curl -s -m 5 {S.app_health_url}",
                  ok=lambda o: '"database":"healthy"' in o)
