"""Tier 0: deterministic rules. No LLM is called here.

Two kinds of findings:
  1. catalogue conditions (stopped service, runaway process, disk fill, ...) - each has a fix;
  2. metric thresholds (host CPU, disk, p95 latency, 5xx rate) - flagged for a human, no fix.
"""
from __future__ import annotations

from typing import Any

from app.config import settings
from . import catalog
from .models import AgentFinding


def _finding(title, severity, host, summary, evidence, next_step, confidence=0.95) -> AgentFinding:
    hosts = host if isinstance(host, list) else [host]
    return AgentFinding(title=title, severity=severity, affected_hosts=hosts, summary=summary,
                        evidence=evidence, likely_causes=[], confidence=confidence,
                        recommended_next_step=next_step, requires_human_review=True)


def _top_process(ps_output: str) -> tuple[float | None, str | None]:
    """First data row of `ps -eo pid,comm,%cpu,%mem --sort=-%cpu` -> (cpu, comm)."""
    for line in ps_output.splitlines()[1:]:
        parts = line.split()
        if len(parts) >= 3:
            try:
                return float(parts[2]), parts[1]
            except ValueError:
                continue
    return None, None


def _root_disk_used(df_output: str) -> float | None:
    for line in df_output.splitlines()[1:]:
        parts = line.split()
        if len(parts) >= 6 and parts[-1] == "/":
            try:
                return float(parts[4].rstrip("%"))
            except ValueError:
                return None
    return None


def evaluate_tier0_rules(evidence: dict[str, Any]) -> list[AgentFinding]:
    findings = [
        _finding(c["title"], c["severity"], c["host"], c["reason"], [c["reason"]],
                 f"Approve the allowlisted action '{c['action']}'.", confidence=0.99)
        for c in catalog.detect(evidence)
    ]

    ssh = evidence.get("ssh", {})
    zabbix_servers = evidence.get("monitoring", {}).get("servers", {})
    for key, host in catalog.HOSTS.items():
        diag = ssh.get(key, {}).get("diagnostics", {})

        cpu, comm = _top_process(str(diag.get("cpu_processes", {}).get("output", "")))
        zbx_cpu = (zabbix_servers.get(key) or {}).get("metrics", {}).get("cpu_utilization") or {}
        zbx_cpu = zbx_cpu.get("value")
        if (cpu or 0) >= settings.cpu_threshold or (zbx_cpu or 0) >= settings.cpu_threshold:
            shown = cpu if cpu is not None else zbx_cpu
            findings.append(_finding(
                f"High CPU on {host}", "HIGH", host,
                f"CPU at {shown:.1f}% (threshold {settings.cpu_threshold:g}%), top process '{comm}'.",
                [f"top process {comm}: {cpu}% cpu", f"Zabbix CPU: {zbx_cpu}"],
                f"Check what '{comm}' is doing on {host}."))

        used = _root_disk_used(str(diag.get("disk", {}).get("output", "")))
        if used is not None and used >= settings.disk_threshold:
            findings.append(_finding(
                f"High disk space utilization on {host}", "HIGH", host,
                f"Root partition is {used:.0f}% full (threshold {settings.disk_threshold:g}%).",
                [f"df -h /: {used:.0f}% used"], f"Free disk space on {host}."))

    metrics = evidence.get("app_metrics", {})
    p95 = metrics.get("latency_p95_seconds")
    if metrics.get("scrape_up") == 1 and p95 is not None and p95 > settings.latency_p95_threshold:
        findings.append(_finding(
            "High latency on Backend", "HIGH", "Backend",
            f"Shop p95 latency is {p95:.2f}s (threshold {settings.latency_p95_threshold:g}s).",
            [f"Prometheus p95: {p95:.2f}s"], "Check the Backend and the database path.", confidence=0.9))

    err = metrics.get("error_ratio_5xx")
    if err is not None and err > settings.error_5xx_threshold:
        findings.append(_finding(
            "Elevated 5xx error rate on Backend", "HIGH", "Backend",
            f"{err * 100:.1f}% of shop requests fail with 5xx (threshold {settings.error_5xx_threshold * 100:g}%).",
            [f"Prometheus 5xx ratio: {err:.3f}"], "Check the application logs.", confidence=0.9))
    return findings
