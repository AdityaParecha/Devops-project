"""Offline unit tests (no servers, no LLM): the agent's safety rules and decision logic."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import scenarios  # noqa: E402
from app.agent import catalog  # noqa: E402
from app.agent.executor import ExecutionRejected, Executor  # noqa: E402
from app.agent.models import AgentDiagnosis, AgentFinding  # noqa: E402
from app.agent.planner import Planner  # noqa: E402
from app.agent.reasoner import OllamaReasoner, ReasonerError, _GroqLimiter  # noqa: E402
from app.agent.redactor import redact_text  # noqa: E402
from app.agent.rules import evaluate_tier0_rules  # noqa: E402


def evidence(**host_outputs) -> dict:
    """Build fake evidence: evidence(backend={"app_container_state": "exited"}, ...)."""
    ssh = {key: {"connected": True, "host": name, "diagnostics": {}} for key, name in catalog.HOSTS.items()}
    healthy = {"frontend": {"nginx_status": "active"}, "backend": {"app_container_state": "running"},
               "database": {"postgres_container_state": "running", "db_long_queries": "0"}}
    for key in ssh:
        outputs = {"monitoring_agents": catalog.MON_OK, **healthy[key], **host_outputs.get(key, {})}
        ssh[key]["diagnostics"] = {k: {"output": v, "exit_code": 0} for k, v in outputs.items()}
    return {"ssh": ssh, "monitoring": {}, "app_metrics": {}, "logs": {}}


# ---------------------------------------------------------------- executor safety
def test_executor_requires_approval_and_allowlist():
    ex = Executor()
    with pytest.raises(ExecutionRejected):
        ex.execute("restart_backend", approved=False)
    with pytest.raises(ExecutionRejected):
        ex.execute("rm -rf /", approved=True)
    with pytest.raises(ExecutionRejected):
        ex.execute("restart_backend", approved=True, target_host="Database")  # wrong host


def test_every_action_has_a_check():
    assert set(catalog.ACTIONS) == set(catalog.CHECKS)


def test_every_demo_scenario_has_an_allowlisted_fix():
    for sid, s in scenarios.SCENARIOS.items():
        assert s["fix"] in catalog.ACTIONS, sid


# ---------------------------------------------------------------- detection + planning
def test_healthy_system_has_no_findings_and_no_plans():
    ev = evidence()
    assert catalog.detect(ev) == []
    assert evaluate_tier0_rules(ev) == []
    assert Planner().create_plans(AgentDiagnosis("ANALYZED", "", [], "rules"), ev) == []


@pytest.mark.parametrize("outputs, action", [
    ({"backend": {"app_container_state": "exited"}}, "restart_backend"),
    ({"frontend": {"nginx_status": "inactive"}}, "restart_nginx"),
    ({"backend": {"runaway_processes": "4242 sh 99.0 0.1"}}, "kill_runaway_backend"),
    ({"backend": {"large_tmp_files": "/var/tmp/aiops-fill"}}, "clean_tmp_backend"),
    ({"database": {"db_long_queries": "2"}}, "kill_long_db_queries"),
    ({"backend": {"monitoring_agents": "inactive inactive"}}, "restart_monitoring_backend"),
])
def test_each_fault_maps_to_exactly_its_fix(outputs, action):
    plans = Planner().create_plans(AgentDiagnosis("ANALYZED", "", [], "rules"), evidence(**outputs))
    assert [p.action_id for p in plans if p.approval_required] == [action]


def test_database_down_restarts_only_the_database():
    ev = evidence(database={"postgres_container_state": "exited"}, backend={"app_container_state": "exited"})
    assert [c["action"] for c in catalog.detect(ev)] == ["restart_database"]


def test_stopped_service_suppresses_side_effect_findings():
    ev = evidence(backend={"app_container_state": "exited", "large_tmp_files": "/var/tmp/x"})
    assert [c["action"] for c in catalog.detect(ev)] == ["restart_backend"]


def test_model_findings_never_become_executable_plans():
    model_finding = AgentFinding("Backend looks bad", "HIGH", ["Backend"], "a model said so", confidence=0.99)
    plans = Planner().create_plans(AgentDiagnosis("ANALYZED", "", [model_finding], "mistral"), evidence())
    assert len(plans) == 1 and not plans[0].approval_required and plans[0].action_id == "manual_investigation"


# ---------------------------------------------------------------- reasoner tiers (LLMs mocked)
def test_tiered_rules_decide_and_mistral_explains(monkeypatch):
    r = OllamaReasoner()
    monkeypatch.setattr(r, "_ollama", lambda *a, **k: ("The shop container stopped.", {"eval_count": 9}))
    d = r.analyze(evidence(backend={"app_container_state": "exited"}))
    assert d.tier == "T1" and d.summary == "The shop container stopped."
    assert d.findings[0].title == "Demo application container is not running"


def test_tiered_falls_back_to_groq_then_rule_text(monkeypatch):
    r = OllamaReasoner()

    def down(*a, **k):
        raise ReasonerError("down")
    monkeypatch.setattr(r, "_ollama", down)
    monkeypatch.setattr(r, "_groq", lambda *a, **k: ("Groq says: container stopped.", {}))
    assert r.analyze(evidence(backend={"app_container_state": "exited"})).tier == "T2"
    monkeypatch.setattr(r, "_groq", down)
    d = r.analyze(evidence(backend={"app_container_state": "exited"}))
    assert d.tier == "T0" and "not running" in d.summary


def test_groq_limiter_spaces_calls_and_skips_during_backoff():
    lim = _GroqLimiter(min_interval=0.05)
    assert lim.acquire() and lim.acquire()  # second call waits ~50 ms, then goes
    lim.back_off(60)
    assert lim.acquire() is False


# ---------------------------------------------------------------- redaction before cloud calls
def test_redactor_scrubs_secrets_and_ips():
    raw = ("db=postgresql://devops:SuperSecret99@10.0.1.25:5432/app Authorization: Bearer tok_123 "
           "key=gsk_1234567890abcdef mail admin@company.com ip 192.168.1.42")
    out, n = redact_text(raw)
    for secret in ("SuperSecret99", "tok_123", "gsk_1234567890abcdef", "admin@company.com", "192.168.1.42", "10.0.1.25"):
        assert secret not in out
    assert n >= 5


def test_ungrounded_model_findings_are_discarded(monkeypatch):
    """Healthy evidence + a model claiming 'Frontend high CPU' -> discarded, system reported healthy."""
    r = OllamaReasoner()
    fake = '{"summary":"x","findings":[{"title":"Frontend high CPU","severity":"HIGH","affected_hosts":["Frontend"],"confidence":0.9}]}'
    monkeypatch.setattr(r, "_ollama", lambda *a, **k: (fake, {}))
    monkeypatch.setattr(r, "_groq", lambda *a, **k: (_ for _ in ()).throw(ReasonerError("off")))
    d = r.analyze(evidence())
    assert d.findings == [] and "normal" in d.summary.lower()
    assert any("discarded" in w for w in d.warnings)


# ---------------------------------------------------------------- SLO, post-mortem, audit trail
def test_slo_budget_and_burn_rate(monkeypatch):
    from app import slo
    # 1 hour of probes (240) with 6 failures (90 s down); last hour and 5 min fully bad -> fast burn
    values = {"count_over_time": 240, "[30d]": 1 - 6 / 240, "[5m]": 0.0, "[30m]": 0.5, "[1h]": 0.0, "[6h]": 0.99}
    def fake_q(query):
        if query.startswith("count_over_time"):
            return values["count_over_time"]
        return next(v for k, v in values.items() if k.startswith("[") and k in query)
    monkeypatch.setattr(slo, "_q", fake_q)
    s = slo.slo_status()
    assert s["downtime_seconds"] == 90 and s["budget_seconds"] == 2592
    assert s["budget_remaining_percent"] == round((1 - 90 / 2592) * 100, 1)
    assert s["burn_rate"]["1h"] == 1000.0 and s["alert"] == "PAGE"


def test_postmortem_uses_only_recorded_facts():
    from app import postmortem
    inc = {
        "plan": {"title": "Demo application container is not running", "status": "RECOVERED", "affected_host": "Backend",
                 "risk": "HIGH", "action_id": "restart_backend", "action_label": "Restart the shop container"},
        "diagnosis": {"summary": "The shop container stopped.", "model": "mistral", "tier": "T1",
                      "findings": [{"title": "Demo application container is not running", "severity": "HIGH",
                                    "summary": "Container state is 'exited'."}]},
        "execution": {"command": "docker restart devops-demo-app", "exit_code": 0},
        "verification": {"status": "RECOVERED", "attempts": 1, "checks": {"shop_health": {"ok": True}}},
        "fault": {"title": "Backend container stopped", "at": "2026-12-02T10:00:00+00:00"},
        "detect_started_at": "2026-12-02T10:00:05+00:00", "detect_finished_at": "2026-12-02T10:00:12+00:00",
        "approved_at": "2026-12-02T10:00:20+00:00", "resolved_at": "2026-12-02T10:00:26+00:00", "approved_by": "Aditya",
    }
    md = postmortem.build(inc)
    assert "MTTR):** 26 s" in md and "Time to detect:** 12 s" in md
    assert "approved by Aditya" in md and "docker restart devops-demo-app" in md
    assert "health check and restart policy" in md  # follow-up for restart_backend


def test_audit_trail_records_and_returns_newest_first(tmp_path, monkeypatch):
    from app import audit
    monkeypatch.setattr(audit, "DB_PATH", tmp_path / "a.db")
    audit.record("Aditya", "dashboard", "inject fault: Backend container stopped", "backend", "OK")
    audit.record("Aditya", "dashboard", "approve restart_backend", "Backend", "RECOVERED")
    rows = audit.recent()
    assert [r["action"] for r in rows] == ["approve restart_backend", "inject fault: Backend container stopped"]
    assert rows[0]["operator"] == "Aditya" and rows[0]["result"] == "RECOVERED"


def test_load_simulator_is_bounded_and_stoppable(monkeypatch):
    from app import load
    calls = []
    monkeypatch.setattr(load.requests.Session, "get", lambda self, url, timeout: calls.append(url) or type("R", (), {"status_code": 200})())
    monkeypatch.setattr(load.requests.Session, "post", lambda self, url, json, timeout: calls.append(url) or type("R", (), {"status_code": 200})())
    s = load.set_users(999)  # capped
    assert s["users"] == load.MAX_USERS and 0 < s["seconds_left"] <= load.MAX_MINUTES * 60
    assert load.set_users(0)["users"] == 0
    assert all(u.startswith(load.settings.shop_url) for u in calls)  # only ever the shop, through nginx
