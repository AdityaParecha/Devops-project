"""Tier 0: Deterministic rule evaluation for infrastructure and application faults.

Evaluates evidence without invoking LLMs. Produces findings and MANUAL_REVIEW plans
for degradation faults (CPU, disk, latency, error spikes) and deterministic restart
plans for stopped services.
"""
from __future__ import annotations

import re
from typing import Any
from app.config import settings
from .models import AgentFinding
from . import catalog

# Threshold values come from config (overridable in .env); text is kept human-readable.
RULE_THRESHOLDS = {
    "cpu_util_percent": {
        "value": settings.cpu_threshold,
        "unit": "%",
        "description": "Host CPU utilization threshold",
        "reason": f"Host CPU utilization above {settings.cpu_threshold:g}% indicates severe resource contention or runaway processes.",
    },
    "disk_used_percent": {
        "value": settings.disk_threshold,
        "unit": "%",
        "description": "Root partition disk space utilization threshold",
        "reason": f"Root partition capacity above {settings.disk_threshold:g}% risks write failures, log truncation, and container crashes.",
    },
    "latency_p95_seconds": {
        "value": settings.latency_p95_threshold,
        "unit": "s",
        "description": "Prometheus p95 HTTP request latency threshold",
        "reason": f"95th percentile request latency exceeding {settings.latency_p95_threshold:g}s severely degrades user experience and indicates bottlenecks.",
    },
    "error_ratio_5xx": {
        "value": settings.error_5xx_threshold,
        "unit": "ratio",
        "description": "HTTP 5xx server error ratio threshold",
        "reason": f"5xx error ratio exceeding {settings.error_5xx_threshold * 100:g}% indicates active service degradation or backend connection failures.",
    },
}


def _parse_cpu_processes(output: str) -> tuple[float | None, str | None, str | None]:
    """Parse output of `ps -eo pid,comm,%cpu,%mem --sort=-%cpu | head -10`.
    Returns (top_cpu_pct, top_comm, top_pid).
    """
    lines = [line.strip() for line in output.splitlines() if line.strip()]
    if len(lines) < 2:
        return None, None, None
    # Skip header
    for line in lines[1:]:
        parts = line.split()
        if len(parts) >= 3:
            pid = parts[0]
            comm = parts[1]
            try:
                cpu = float(parts[2])
                return cpu, comm, pid
            except ValueError:
                continue
    return None, None, None


def _parse_df_root(output: str) -> tuple[float | None, str | None, str | None]:
    """Parse output of `df -h`.
    Returns (used_pct, avail_str, mount_point).
    """
    lines = [line.strip() for line in output.splitlines() if line.strip()]
    for line in lines[1:]:
        parts = line.split()
        # Filesystem Size Used Avail Use% Mounted on
        if len(parts) >= 6:
            mount = parts[5]
            use_str = parts[4].rstrip("%")
            avail = parts[3]
            if mount in ("/", "/var") or parts[0].startswith("/dev/"):
                try:
                    pct = float(use_str)
                    if mount == "/":
                        return pct, avail, mount
                except ValueError:
                    continue
    # Fallback to any filesystem with high usage if / not explicitly matched
    for line in lines[1:]:
        parts = line.split()
        if len(parts) >= 6:
            use_str = parts[4].rstrip("%")
            try:
                pct = float(use_str)
                if pct >= RULE_THRESHOLDS["disk_used_percent"]["value"]:
                    return pct, parts[3], parts[5]
            except ValueError:
                continue
    return None, None, None


def evaluate_tier0_rules(evidence: dict[str, Any]) -> list[AgentFinding]:
    """Evaluate Tier 0 deterministic rules against collected evidence."""
    findings: list[AgentFinding] = []
    ssh = evidence.get("ssh", {})
    monitoring = evidence.get("monitoring", {})
    servers = monitoring.get("servers", {})
    app_metrics = evidence.get("app_metrics", {})
    logs = evidence.get("logs", {})

    host_name_map = {
        "frontend": "Frontend",
        "backend": "Backend",
        "database": "Database",
    }

    # 1. Deterministic stopped service checks
    stopped_checks = [
        ("frontend", "Frontend", "nginx_status", {"inactive", "failed"},
         "Nginx is not active on Frontend", "HIGH"),
        ("backend", "Backend", "app_container_state", {"exited", "dead"},
         "Demo application container is not running", "HIGH"),
        ("database", "Database", "postgres_container_state", {"exited", "dead"},
         "PostgreSQL container is not running", "CRITICAL"),
    ]
    for key, host, diagnostic, bad_states, title, severity in stopped_checks:
        data = ssh.get(key, {})
        detail = data.get("diagnostics", {}).get(diagnostic, {})
        state = str(detail.get("output", "")).strip().lower()
        if data.get("connected") and state in bad_states:
            findings.append(AgentFinding(
                title=title,
                severity=severity,
                affected_hosts=[host],
                summary=f"SSH diagnostic confirms service state is '{state}'.",
                evidence=[f"{diagnostic} output: {state}"],
                likely_causes=["Service or container crashed, was stopped, or failed to start."],
                confidence=0.99,
                recommended_next_step="Review the proposed restart and approve only if appropriate.",
                requires_human_review=True,
            ))

    # 2. CPU checks (host CPU > 85%)
    cpu_thresh = RULE_THRESHOLDS["cpu_util_percent"]["value"]
    for key, host in host_name_map.items():
        data = ssh.get(key, {})
        cpu_diag = data.get("diagnostics", {}).get("cpu_processes", {})
        top_cpu, top_comm, top_pid = _parse_cpu_processes(str(cpu_diag.get("output", "")))

        # Also check Zabbix metric if available
        zabbix_cpu = None
        server_info = servers.get(key) or servers.get(host)
        if isinstance(server_info, dict):
            z_val = server_info.get("metrics", {}).get("cpu_utilization", {}).get("value")
            if z_val is not None:
                try:
                    zabbix_cpu = float(z_val)
                except (ValueError, TypeError):
                    pass

        is_high = False
        evidence_items = []
        if top_cpu is not None and top_cpu >= cpu_thresh:
            is_high = True
            evidence_items.append(f"Top process '{top_comm}' (PID {top_pid}) consuming {top_cpu:.1f}% CPU")
        if zabbix_cpu is not None and zabbix_cpu >= cpu_thresh:
            is_high = True
            evidence_items.append(f"Zabbix CPU utilization: {zabbix_cpu:.1f}%")

        if is_high:
            proc_desc = f"'{top_comm}' (PID {top_pid})" if top_comm else "unknown process"
            pct_desc = f"{top_cpu:.1f}%" if top_cpu is not None else f"{zabbix_cpu:.1f}%"
            findings.append(AgentFinding(
                title=f"High CPU on {host}",
                severity="HIGH",
                affected_hosts=[host],
                summary=f"High CPU utilization detected on {host}. Top process {proc_desc} at {pct_desc} CPU (threshold {cpu_thresh}%).",
                evidence=evidence_items,
                likely_causes=[
                    f"Runaway process {proc_desc} consuming compute capacity.",
                    "CPU hog script or intensive computation running on host.",
                ],
                confidence=0.95,
                recommended_next_step=f"Investigate process {proc_desc} on {host}. Consider terminating runaway task.",
                requires_human_review=True,
            ))

    # 3. Disk checks (root filesystem > 90% used)
    disk_thresh = RULE_THRESHOLDS["disk_used_percent"]["value"]
    for key, host in host_name_map.items():
        data = ssh.get(key, {})
        disk_diag = data.get("diagnostics", {}).get("disk", {})
        used_pct, avail, mount = _parse_df_root(str(disk_diag.get("output", "")))
        if used_pct is not None and used_pct >= disk_thresh:
            findings.append(AgentFinding(
                title=f"High disk space utilization on {host}",
                severity="HIGH",
                affected_hosts=[host],
                summary=f"Root partition on {host} ({mount}) is {used_pct:.1f}% used with only {avail} free (threshold {disk_thresh}%).",
                evidence=[f"df -h partition {mount} usage: {used_pct:.1f}%, available: {avail}"],
                likely_causes=[
                    "Large log files or test fill artifacts filling disk partition.",
                    "Unbounded container storage or tmp directory overflow.",
                ],
                confidence=0.95,
                recommended_next_step=f"Inspect disk usage on {host}. Remove stale temporary files or fill artifacts.",
                requires_human_review=True,
            ))

    # 4. Latency checks (Prometheus latency_p95_seconds > 1.0s while scrape_up == 1)
    scrape_up = app_metrics.get("scrape_up")
    p95_latency = app_metrics.get("latency_p95_seconds")
    latency_thresh = RULE_THRESHOLDS["latency_p95_seconds"]["value"]
    if scrape_up == 1 and p95_latency is not None and p95_latency > latency_thresh:
        # Check logs for database connection / timeout issues
        db_indicators = False
        db_keywords = {"database", "postgres", "timeout", "timed out", "delay", "connection refused", "psycopg2"}
        all_logs_text = ""
        for h_logs in logs.values():
            if isinstance(h_logs, list):
                for row in h_logs[:50]:
                    all_logs_text += " " + str(row.get("line", "")).lower()

        db_diag_logs = ssh.get("backend", {}).get("diagnostics", {}).get("app_recent_logs", {}).get("output", "").lower()
        if any(kw in all_logs_text or kw in db_diag_logs for kw in db_keywords):
            db_indicators = True

        affected = ["Backend", "Database"] if db_indicators else ["Backend"]
        db_mention = " Database network delay or slow query execution observed in log templates." if db_indicators else ""
        findings.append(AgentFinding(
            title="High latency on Backend",
            severity="HIGH",
            affected_hosts=affected,
            summary=f"Prometheus p95 request latency is {p95_latency:.2f}s exceeding threshold {latency_thresh:.1f}s.{db_mention}",
            evidence=[
                f"Prometheus latency_p95_seconds: {p95_latency:.2f}s",
                f"Prometheus requests_per_second: {app_metrics.get('requests_per_second')}",
            ],
            likely_causes=[
                "Network queue delay (e.g. traffic shaping / tc netem delay) between application and database.",
                "Database contention, slow queries, or connection pool starvation.",
            ],
            confidence=0.90,
            recommended_next_step="Inspect network round-trip time and latency between Backend and Database.",
            requires_human_review=True,
        ))

    # 5. Error ratio checks (error_ratio_5xx > 0.05)
    error_ratio = app_metrics.get("error_ratio_5xx")
    error_thresh = RULE_THRESHOLDS["error_ratio_5xx"]["value"]
    if error_ratio is not None and error_ratio > error_thresh:
        findings.append(AgentFinding(
            title="Elevated 5xx error rate on Backend",
            severity="HIGH",
            affected_hosts=["Backend"],
            summary=f"HTTP 5xx server error ratio is {error_ratio * 100:.1f}%, exceeding {error_thresh * 100:.1f}% threshold.",
            evidence=[f"Prometheus error_ratio_5xx: {error_ratio:.4f}"],
            likely_causes=[
                "Backend service returning 500/502/504 errors.",
                "Database connection drops causing unhandled request exceptions.",
            ],
            confidence=0.90,
            recommended_next_step="Check application traceback logs and upstream service dependencies.",
            requires_human_review=True,
        ))

    # 6. Extended catalogue: monitoring agents, runaway processes, temp-file disk fill,
    #    blocking database queries and backend->database network partition.
    for cond in catalog.detect(evidence):
        findings.append(AgentFinding(
            title=cond["title"], severity=cond["severity"], affected_hosts=[cond["host"]],
            summary=cond["reason"], evidence=[cond["reason"]],
            likely_causes=[f"Detected by rule '{cond['kind']}'."],
            confidence=0.95,
            recommended_next_step=(f"Approve allowlisted action '{cond['action']}'." if cond["action"]
                                   else "Escalate to a human: no safe automatic action exists for this fault."),
            requires_human_review=True,
        ))

    return findings
