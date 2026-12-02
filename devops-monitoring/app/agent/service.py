"""The agent loop: observe -> reason -> plan -> (human approval) -> execute -> verify.

Nothing runs in the background and nothing is executed without an explicit approval.
"""
from datetime import datetime, timezone
from threading import Lock, RLock
from typing import Any, Callable

from app import postmortem
from .executor import Executor
from .observer import Observer
from .planner import Planner
from .reasoner import OllamaReasoner
from .verifier import Verifier


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class AgentBusy(RuntimeError):
    pass


class DevOpsAgent:
    def __init__(self, loki_client: Any, overview_collector: Callable[[], dict]):
        self.observer = Observer(loki_client, overview_collector)
        self.reasoner = OllamaReasoner()
        self.planner = Planner()
        self.executor = Executor()
        self.verifier = Verifier()
        self._plans: dict[str, dict] = {}
        self._lock = RLock()
        self._investigating = Lock()  # one SSH sweep at a time; the servers are small

    def investigate(self, mode: str | None = None, context: str | None = None) -> dict:
        if not self._investigating.acquire(blocking=False):
            raise AgentBusy("An investigation is already running; wait for it to finish.")
        started = _now()
        try:
            evidence = self.observer.collect()
            diagnosis = self.reasoner.analyze(evidence, mode=mode, context=context)
            plans = self.planner.create_plans(diagnosis, evidence)
        finally:
            self._investigating.release()
        finished = _now()
        with self._lock:
            for plan in plans:
                self._plans[plan.plan_id] = {"plan": plan.to_dict(), "diagnosis": diagnosis.to_dict(),
                                             "execution": None, "verification": None,
                                             "detect_started_at": started, "detect_finished_at": finished}
        return {
            "generated_at": finished,
            "agent_status": diagnosis.status,
            "summary": diagnosis.summary,
            "tier": diagnosis.tier,
            "model": diagnosis.model,
            "prompt_eval_count": diagnosis.tokens.get("prompt_eval_count"),
            "eval_count": diagnosis.tokens.get("eval_count"),
            "duration_seconds": diagnosis.tokens.get("duration_seconds"),
            "diagnosis": diagnosis.to_dict(),
            "plans": [p.to_dict() for p in plans],
            "warnings": diagnosis.warnings,
        }

    def get_plan(self, plan_id: str) -> dict | None:
        with self._lock:
            item = self._plans.get(plan_id)
            return dict(item) if item else None

    def execute_approved_plan(self, plan_id: str, approved: bool, operator: str = "unknown",
                              fault: dict | None = None) -> dict:
        """Run the approved action, verify it, and write a post-mortem. `fault` is the demo scenario that was
        injected before this incident (if any), used only for the timeline."""
        if approved is not True:
            raise ValueError("Explicit human approval is required.")
        with self._lock:
            record = self._plans.get(plan_id)
            if not record:
                raise KeyError("Plan not found. Run the investigation again.")
            plan = record["plan"]
            if plan["status"] != "AWAITING_APPROVAL" or not plan["approval_required"]:
                raise ValueError("This plan is not awaiting approval.")
            plan["status"] = "EXECUTING"
            record.update(approved_at=_now(), approved_by=operator, fault=fault)

        try:
            execution = self.executor.execute(plan["action_id"], approved=True, target_host=plan["affected_host"])
            verification = (self.verifier.verify(plan["action_id"]) if execution["success"]
                            else {"verified": False, "status": "NOT_RUN"})
            status = "RECOVERED" if verification.get("verified") else "EXECUTED_NOT_VERIFIED"
        except Exception as exc:
            execution = {"executed": False, "success": False, "error": f"{type(exc).__name__}: {exc}"}
            verification = {"verified": False, "status": "NOT_RUN"}
            status = "EXECUTION_FAILED"

        with self._lock:
            plan["status"] = status
            record.update(execution=execution, verification=verification, resolved_at=_now())
            record["postmortem"] = postmortem.build(record)
        postmortem.save(plan_id, record["postmortem"])
        return {"plan_id": plan_id, "status": status, "execution": execution, "verification": verification,
                "postmortem_url": f"/api/postmortems/{plan_id}"}

    def postmortems(self) -> list[dict]:
        with self._lock:
            done = [r for r in self._plans.values() if r.get("postmortem")]
        return [{"id": r["plan"]["plan_id"], "title": r["plan"]["title"], "status": r["plan"]["status"],
                 "resolved_at": r["resolved_at"], "approved_by": r.get("approved_by")}
                for r in sorted(done, key=lambda r: r["resolved_at"], reverse=True)]
