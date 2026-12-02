"""The agent loop: observe -> reason -> plan -> (human approval) -> execute -> verify.

Nothing runs in the background and nothing is executed without an explicit approval.
"""
from datetime import datetime, timezone
from threading import Lock, RLock
from typing import Any, Callable

from .executor import Executor
from .observer import Observer
from .planner import Planner
from .reasoner import OllamaReasoner
from .verifier import Verifier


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
        try:
            evidence = self.observer.collect()
            diagnosis = self.reasoner.analyze(evidence, mode=mode, context=context)
            plans = self.planner.create_plans(diagnosis, evidence)
        finally:
            self._investigating.release()
        with self._lock:
            for plan in plans:
                self._plans[plan.plan_id] = {"plan": plan.to_dict(), "diagnosis": diagnosis.to_dict(),
                                             "execution": None, "verification": None}
        return {
            "generated_at": datetime.now(timezone.utc).isoformat(),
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

    def execute_approved_plan(self, plan_id: str, approved: bool) -> dict:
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
            record["execution"], record["verification"] = execution, verification
        return {"plan_id": plan_id, "status": status, "execution": execution, "verification": verification}
