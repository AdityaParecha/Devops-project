"""Offline unit tests for core AIOps agent safety, correlation, memory, and redaction."""
from __future__ import annotations

import sys
from pathlib import Path
import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.agent.correlator import correlate_findings  # noqa: E402
from app.agent.executor import ExecutionRejected, Executor  # noqa: E402
from app.agent.memory import IncidentMemory  # noqa: E402
from app.agent.models import AgentFinding  # noqa: E402
from app.agent.redactor import redact_payload, redact_text  # noqa: E402
from app.agent.rules import _parse_df_root  # noqa: E402


def test_redactor_scrubs_secrets_jwt_email_and_ip():
    raw = (
        "db=postgresql://devops:SuperSecret99@10.0.1.25:5432/app "
        "Authorization: Bearer tok_12345 "
        "jwt=eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJzdWIiOiIxMjM0NTYifQ.sig123456789 "
        "api_key=gsk_1234567890abcdef email=admin@company.com ip=192.168.1.42"
    )
    redacted, count = redact_text(raw)
    assert "SuperSecret99" not in redacted
    assert "tok_12345" not in redacted
    assert "eyJhbGci" not in redacted
    assert "gsk_1234567890abcdef" not in redacted
    assert "admin@company.com" not in redacted
    assert "192.168.1.42" not in redacted
    assert "10.0.1.25" not in redacted
    assert count >= 6

    nested, n = redact_payload({"user": "alice@example.org", "host": "172.16.0.5", "ok": 42})
    assert nested["user"] == "[REDACTED_EMAIL]"
    assert nested["host"] == "[REDACTED_IP]"
    assert nested["ok"] == 42
    assert n == 2


def test_correlator_suppresses_cascading_symptoms_when_db_down():
    findings = [
        AgentFinding("PostgreSQL container is not running", "CRITICAL", ["Database"], "exited", [], []),
        AgentFinding("Demo application container is not running", "HIGH", ["Backend"], "exited", [], []),
        AgentFinding("Elevated 5xx error rate on Backend", "HIGH", ["Backend"], "5xx spike", [], []),
        AgentFinding("High HTTP latency on Backend", "HIGH", ["Backend"], "p95 > 1s", [], []),
    ]
    kept, meta = correlate_findings(findings)
    assert len(kept) == 1
    assert kept[0].title == "PostgreSQL container is not running"
    assert meta["suppressed_count"] == 3


def test_incident_memory_records_mttr_and_recall(tmp_path):
    mem = IncidentMemory(db_path=tmp_path / "test_mem.db")
    mem.record_detection(
        incident_key="db-down",
        title="PostgreSQL container is not running",
        host="Database",
        severity="CRITICAL",
        source="auto-watcher",
        tier="T0",
        action_id="restart_database",
        plan_id="plan-1",
        suppressed_count=2,
        summary="DB stopped",
    )
    res = mem.record_resolution("plan-1", "RECOVERED", "restart_database")
    assert res is not None and res["mttr_seconds"] >= 0.0

    recall = mem.recall("db-down")
    assert recall is not None
    assert recall["seen_before"] == 1
    assert recall["success_rate_pct"] == 100.0
    assert recall["recommended_action"] == "restart_database"

    stats = mem.analytics()
    assert stats["total_incidents"] == 1
    assert stats["recovered_incidents"] == 1
    assert stats["suppressed_alerts_total"] == 2


def test_parse_df_root_linux_and_macos():
    linux_df = "Filesystem      Size  Used Avail Use% Mounted on\n/dev/sda1        20G   15G  5.0G  75% /\n"
    pct, avail, mount = _parse_df_root(linux_df)
    assert (pct, avail, mount) == (75.0, "5.0G", "/")

    mac_df = (
        "Filesystem        Size   Used  Avail Capacity iused ifree %iused  Mounted on\n"
        "/dev/disk3s1s1   228Gi   11Gi   89Gi    12%    449k  933M    0%   /\n"
    )
    pct2, avail2, mount2 = _parse_df_root(mac_df)
    assert (pct2, avail2, mount2) == (12.0, "89Gi", "/")


def test_executor_enforces_approval_and_allowlist():
    ex = Executor()
    with pytest.raises(ExecutionRejected):
        ex.execute("restart_backend", approved=False, target_host="Backend")
    with pytest.raises(ExecutionRejected):
        ex.execute("rm_rf_root", approved=True, target_host="Backend")
