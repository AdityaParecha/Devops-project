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
