"""Extended fault catalogue: extra read-only diagnostics, safe remediation actions and their checks.

One place defines, for each new fault class:
  - the diagnostic command the Observer runs (read-only),
  - how to read it (a detector returning a short reason, or None when healthy),
  - the allowlisted remediation command the Executor may run after human approval,
  - the command the Verifier re-runs to confirm the fix.
Models never see or produce these commands.
"""
from __future__ import annotations

from app.config import settings

HOSTS = {"frontend": "Frontend", "backend": "Backend", "database": "Database"}
DB_IP = settings.servers["database"]["ssh_host"]
USER = settings.ssh_user
_CPU, _MEM = settings.runaway_cpu_threshold, settings.runaway_mem_threshold
_TMP_MB, _QSEC = settings.large_tmp_mb, settings.long_query_seconds
# "systemctl is-active a b" prints one "active" per service, joined by spaces.
_AGENTS_OK = " ".join(["active"] * len(settings.monitoring_services.split()))

# A "runaway" process: owned by the login user, NOT inside a container (no libpod cgroup),
# not a system/agent process, and using more than the configured CPU or memory share.
# Prints "pid comm %cpu %mem".
_SAFE_COMMS = "systemd|sd-pam|sshd|sshd-session|bash|sh-login|podman|conmon|catatonit|pasta|pasta.avx2|slirp4netns|rootlessport|ps|awk|sort|head|grep|sudo"
RUNAWAY_FIND = (
    f"ps -u {USER} -o pid=,pcpu=,pmem=,comm=,cgroup= --sort=-pcpu | "
    f"awk '$5 !~ /libpod/ && $4 !~ /^({_SAFE_COMMS})$/ && ($2 > {_CPU} || $3 > {_MEM}) {{print $1, $4, $2, $3}}' | head -3"
)
LARGE_TMP_FIND = f"find /var/tmp /tmp -xdev -type f -user {USER} -size +{_TMP_MB}M 2>/dev/null | head -5"
_CTR = settings.container_runtime
PSQL = f"{_CTR} exec {settings.db_container} psql -U {settings.db_user} -d {settings.db_name} -tAc"
LONG_QUERY_SQL = (f"select count(*) from pg_stat_activity where datname='{settings.db_name}' and pid<>pg_backend_pid() "
                  f"and state<>'idle' and now()-query_start > interval '{_QSEC} seconds'")

# ---------------------------------------------------------------- diagnostics (Observer)
EXTRA_DIAGNOSTICS = {
    key: {
        "monitoring_agents": f"systemctl is-active {settings.monitoring_services} | paste -sd' '",
        "runaway_processes": RUNAWAY_FIND,
        "large_tmp_files": LARGE_TMP_FIND,
    } for key in HOSTS
}
EXTRA_DIAGNOSTICS["backend"].update({
    "app_health": f"curl -s -m 5 {settings.app_health_url} || echo unreachable",
    "db_reachability": f"timeout 3 bash -c '</dev/tcp/{DB_IP}/{settings.db_port}' 2>/dev/null && echo reachable || echo unreachable",
})
EXTRA_DIAGNOSTICS["database"].update({
    "db_long_queries": f'{PSQL} "{LONG_QUERY_SQL}"',
})


# ---------------------------------------------------------------- detectors
def _out(evidence: dict, key: str, name: str) -> str | None:
    host = evidence.get("ssh", {}).get(key, {})
    if not host.get("connected"):
        return None
    return str(host.get("diagnostics", {}).get(name, {}).get("output", "")).strip()


def detect(evidence: dict) -> list[dict]:
    """Return remediable / escalation conditions found in the evidence."""
    found = []
    for key, host in HOSTS.items():
        agents = _out(evidence, key, "monitoring_agents")
        if agents and agents != _AGENTS_OK:
            found.append(dict(kind="monitoring_down", key=key, host=host, action=f"restart_monitoring_{key}",
                              title=f"Monitoring agents not running on {host}",
                              reason=f"{settings.monitoring_services} state: '{agents}' (expected '{_AGENTS_OK}'); "
                                     "metrics and logs from this host are going stale.",
                              severity="MEDIUM"))
        runaway = _out(evidence, key, "runaway_processes")
        if runaway:
            pid, comm, cpu, mem = (runaway.splitlines()[0].split() + ["?"] * 4)[:4]
            found.append(dict(kind="runaway_process", key=key, host=host, action=f"kill_runaway_{key}",
                              title=f"Runaway process on {host} (high cpu/memory)",
                              reason=f"Non-container process '{comm}' (PID {pid}) uses {cpu}% cpu and {mem}% memory.",
                              severity="HIGH"))
        tmp = _out(evidence, key, "large_tmp_files")
        if tmp:
            found.append(dict(kind="tmp_disk_fill", key=key, host=host, action=f"clean_tmp_{key}",
                              title=f"Disk filled by large temporary files on {host}",
                              reason=f"Large files in temp directories: {', '.join(tmp.splitlines()[:3])}.",
                              severity="HIGH"))

    long_q = _out(evidence, "database", "db_long_queries")
    if long_q and long_q.isdigit() and int(long_q) > 0:
        found.append(dict(kind="db_long_queries", key="database", host="Database", action="kill_long_db_queries",
                          title="Long-running / blocking database queries on Database",
                          reason=f"{long_q} database session(s) active for more than 20 seconds; "
                                 "they hold locks and block application queries (database latency).",
                          severity="HIGH"))

    reach = _out(evidence, "backend", "db_reachability")
    db_state = _out(evidence, "database", "postgres_container_state")
    if reach == "unreachable" and db_state == "running":
        # Network path problem: restarting services would not help, so no action is offered.
        found.append(dict(kind="db_network_partition", key="backend", host="Backend", action=None,
                          title="Backend cannot reach Database over the network",
                          reason="PostgreSQL is running on Database, but TCP 5432 is unreachable from Backend "
                                 "(network partition / firewall). Restarting services would not fix this.",
                          severity="CRITICAL"))
    return found


# ---------------------------------------------------------------- actions (Executor) and checks (Verifier)
ACTIONS: dict[str, dict] = {}
CHECKS: dict[str, dict] = {}
for _key, _host in HOSTS.items():
    ACTIONS[f"restart_monitoring_{_key}"] = dict(
        server_key=_key, description=f"Restart {settings.monitoring_services} on {_host}",
        command=f"sudo -n systemctl restart {settings.monitoring_services}")
    CHECKS[f"restart_monitoring_{_key}"] = dict(
        server_key=_key, command=EXTRA_DIAGNOSTICS[_key]["monitoring_agents"], ok=lambda o: o.strip() == _AGENTS_OK)
    ACTIONS[f"kill_runaway_{_key}"] = dict(
        server_key=_key, description=f"Terminate the top runaway non-container process on {_host}",
        command=f"p=$({RUNAWAY_FIND} | awk '{{print $1}}' | paste -sd' '); [ -n \"$p\" ] && kill $p; sleep 2; "
                f"for x in $p; do kill -0 $x 2>/dev/null && kill -9 $x; done; echo killed:$p")
    CHECKS[f"kill_runaway_{_key}"] = dict(server_key=_key, command=RUNAWAY_FIND, ok=lambda o: o.strip() == "")
    ACTIONS[f"clean_tmp_{_key}"] = dict(
        server_key=_key, description=f"Delete large (>{_TMP_MB} MB) user temp files on {_host}",
        command=f"find /var/tmp /tmp -xdev -type f -user {USER} -size +{_TMP_MB}M -print -delete 2>/dev/null || true")  # unreadable system dirs make find exit 1; the verifier checks the result
    CHECKS[f"clean_tmp_{_key}"] = dict(server_key=_key, command=LARGE_TMP_FIND, ok=lambda o: o.strip() == "")

ACTIONS["kill_long_db_queries"] = dict(
    server_key="database", description=f"Terminate database sessions running longer than {_QSEC} seconds",
    command=f'{PSQL} "select count(pg_terminate_backend(pid)) from pg_stat_activity where datname=\'{settings.db_name}\' '
            f'and pid<>pg_backend_pid() and state<>\'idle\' and now()-query_start > interval \'{_QSEC} seconds\'"')
CHECKS["kill_long_db_queries"] = dict(server_key="database", command=f'{PSQL} "{LONG_QUERY_SQL}"',
                                      ok=lambda o: o.strip() == "0")

# Extra end-to-end check for every catalogue action: the shop must answer healthily.
SHOP_CHECK = dict(server_key="backend", command=f"curl -s -m 5 {settings.app_health_url}",
                  ok=lambda o: '"database":"healthy"' in o)
