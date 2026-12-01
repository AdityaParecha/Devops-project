"""Alert Correlation & Noise Suppression (Keep / PagerDuty AIOps style).

Groups cascading downstream symptoms under a single root-cause incident:
  - Database down / locked -> suppresses downstream Backend 5xx / latency / container crash alerts
  - Backend down -> suppresses downstream Frontend / 5xx / latency noise
"""
from __future__ import annotations

from typing import Any
from .models import AgentFinding


def correlate_findings(findings: list[AgentFinding], evidence: dict[str, Any] | None = None) -> tuple[list[AgentFinding], dict[str, Any]]:
    """Collapse cascading downstream symptoms into primary root-cause incidents."""
    if len(findings) <= 1:
        return findings, {
            "raw_count": len(findings),
            "correlated_count": len(findings),
            "suppressed_count": 0,
            "suppressed_titles": [],
        }

    titles_lower = [f.title.lower() for f in findings]
    hosts_list = [set(f.affected_hosts or []) for f in findings]

    db_down = any(
        ("database" in t or "postgres" in t) and ("not running" in t or "stopped" in t or "down" in t)
        for t in titles_lower
    )
    db_locked = any("long-running" in t or "blocking database" in t for t in titles_lower)
    backend_down = any(
        ("demo application" in t or "backend" in t) and ("not running" in t or "stopped" in t or "down" in t)
        for t in titles_lower
    )

    kept: list[AgentFinding] = []
    suppressed: list[str] = []

    for f in findings:
        t = f.title.lower()
        is_db_root = ("database" in t or "postgres" in t or "blocking database" in t or "long-running" in t)
        is_backend_crash = ("demo application" in t) and ("not running" in t or "stopped" in t)
        is_downstream_symptom = any(kw in t for kw in ("5xx", "latency", "high error", "unreachable", "nginx"))

        if (db_down or db_locked) and not is_db_root and (is_backend_crash or is_downstream_symptom):
            suppressed.append(f.title)
            continue
        if backend_down and not is_backend_crash and not is_db_root and is_downstream_symptom:
            suppressed.append(f.title)
            continue
        kept.append(f)

    # Attach suppressed symptoms onto the primary root-cause finding for transparency
    if suppressed and kept:
        kept[0].evidence = list(kept[0].evidence) + [
            f"Correlated & suppressed {len(suppressed)} cascading symptom(s): {', '.join(suppressed)}"
        ]

    return kept, {
        "raw_count": len(findings),
        "correlated_count": len(kept),
        "suppressed_count": len(suppressed),
        "suppressed_titles": suppressed,
    }
