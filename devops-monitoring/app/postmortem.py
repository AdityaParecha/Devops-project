"""Blameless post-mortem, written automatically from what the agent actually recorded.

Every field comes from the incident record (timestamps, rule findings, the model's explanation, the
executed command, the verification checks). Nothing is invented; unknown values are shown as unknown.
"""
from __future__ import annotations

from datetime import datetime
from pathlib import Path

OUT_DIR = Path(__file__).resolve().parent.parent / "postmortems"

# Follow-up actions per fault type (by action id prefix). Fixed text, reviewed by humans.
PREVENTION = {
    "restart_backend": ["Add a container health check and restart policy so a crash recovers without a page.",
                        "Alert on the app container leaving the 'running' state."],
    "restart_database": ["Run PostgreSQL with a restart policy and monitor connection errors in the app.",
                         "Consider a standby database for failover."],
    "restart_nginx": ["Enable nginx as a systemd service with Restart=on-failure.",
                      "Run `nginx -t` in CI before deploying config changes."],
    "kill_runaway": ["Find who started the process and why; add CPU/memory limits (systemd or cgroups).",
                     "Alert on a single process above the runaway threshold for more than 1 minute."],
    "clean_tmp": ["Add a scheduled cleanup (systemd-tmpfiles) for /tmp and /var/tmp.",
                  "Alert at 80 % disk, before the 90 % rule fires."],
    "kill_long_db_queries": ["Set `statement_timeout` and `idle_in_transaction_session_timeout` in PostgreSQL.",
                             "Log lock waits (`log_lock_waits = on`) to find the blocking query."],
    "restart_monitoring": ["Enable the agents with Restart=always so monitoring heals itself.",
                           "Alert when a host stops sending data (Zabbix 'no data' trigger)."],
}


def _t(iso: str | None) -> datetime | None:
    return datetime.fromisoformat(iso) if iso else None


def _fmt(iso: str | None) -> str:
    return _t(iso).strftime("%Y-%m-%d %H:%M:%S UTC") if iso else "unknown"


def _dur(a: str | None, b: str | None) -> str:
    if not a or not b:
        return "unknown"
    s = int((_t(b) - _t(a)).total_seconds())
    return f"{s // 60} min {s % 60} s" if s >= 60 else f"{s} s"


def build(inc: dict) -> str:
    plan, diag, ex, ver = inc["plan"], inc["diagnosis"], inc.get("execution") or {}, inc.get("verification") or {}
    fault = inc.get("fault") or {}
    start = fault.get("at") or inc["detect_started_at"]
    prevention = next((v for k, v in PREVENTION.items() if plan["action_id"].startswith(k)), [])
    checks = ver.get("checks", {})

    lines = [
        f"# Post-mortem: {plan['title']}",
        "",
        f"*Generated automatically by the AIOps agent on {_fmt(inc['resolved_at'])}. Blameless format.*",
        "",
        "## Summary",
        f"- **Status:** {plan['status']}",
        f"- **Affected host:** {plan['affected_host']}",
        f"- **Severity:** {plan['risk']}",
        f"- **Time to recover (MTTR):** {_dur(start, inc['resolved_at'])}"
        + ("" if fault else " (measured from detection; fault start unknown)"),
        f"- **Time to detect:** {_dur(start, inc['detect_finished_at'])}" if fault else "",
        f"- **Approved by:** {inc.get('approved_by') or 'unknown'}",
        "",
        "## What happened",
        diag.get("summary", ""),
        "",
        f"*Explanation by: {diag.get('model', 'unknown')} (tier {diag.get('tier', '?')}). "
        "The decision itself came from deterministic rules, not the model.*",
        "",
        "## Root cause (rule findings)",
        *[f"- **{f['title']}** ({f['severity']}): {f['summary']}" for f in diag.get("findings", [])],
        "",
        "## Timeline (UTC)",
        "| Time | Event |",
        "|---|---|",
        *([f"| {_fmt(fault['at'])} | Fault injected: {fault.get('title', fault.get('scenario'))} |"] if fault else []),
        f"| {_fmt(inc['detect_started_at'])} | Agent started collecting evidence |",
        f"| {_fmt(inc['detect_finished_at'])} | Diagnosis ready, fix proposed: `{plan['action_id']}` |",
        f"| {_fmt(inc['approved_at'])} | Fix approved by {inc.get('approved_by') or 'unknown'} |",
        f"| {_fmt(inc['resolved_at'])} | Verification finished: {ver.get('status', 'NOT_RUN')} "
        f"after {ver.get('attempts', 0)} check(s) |",
        "",
        "## Remediation",
        f"- **Action:** {plan['action_label']} (`{plan['action_id']}`, from the fixed allowlist)",
        f"- **Command:** `{ex.get('command', 'not run')}`",
        f"- **Exit code:** {ex.get('exit_code', 'n/a')}",
        "",
        "## Verification",
        *[f"- {name.replace('_', ' ')}: {'passed' if c.get('ok') else 'failed'}" for name, c in checks.items()],
        "",
        "## Follow-up actions",
        *[f"- [ ] {p}" for p in prevention],
        "",
    ]
    return "\n".join(line for line in lines if line is not None)


def save(incident_id: str, markdown: str) -> Path:
    OUT_DIR.mkdir(exist_ok=True)
    path = OUT_DIR / f"{incident_id}.md"
    path.write_text(markdown, encoding="utf-8")
    return path
