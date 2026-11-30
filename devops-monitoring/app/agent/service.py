"""Orchestrates observe -> reason -> plan -> human approval -> execute -> verify."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from threading import RLock
import time
from typing import Any, Callable
from app.config import settings
from .executor import Executor
from .observer import Observer
from .planner import Planner
from .reasoner import OllamaReasoner
from .verifier import Verifier


class DevOpsAgent:
    def __init__(self, zabbix_client: Any, loki_client: Any,
                 overview_collector: Callable[[], dict],
                 reasoner: OllamaReasoner | None = None,
                 observer: Observer | None = None,
                 planner: Planner | None = None,
                 executor: Executor | None = None,
                 verifier: Verifier | None = None):
        self.observer = observer or Observer(zabbix_client, loki_client, overview_collector)
        self.reasoner = reasoner or OllamaReasoner()
        self.planner = planner or Planner()
        self.executor = executor or Executor()
        self.verifier = verifier or Verifier(overview_collector, loki_client)
        self._plans: dict[str, dict] = {}
        self._history: list[dict] = []
        self._lock = RLock()

    def investigate(self, mode: str | None = None, context: str | None = None) -> dict:
        evidence = self.observer.collect()
        diagnosis = self.reasoner.analyze(evidence, mode=mode, context=context)
        plans = self.planner.create_plans(diagnosis, evidence)
        with self._lock:
            for plan in plans:
                self._plans[plan.plan_id] = {
                    "plan": plan.to_dict(), "evidence": evidence,
                    "diagnosis": diagnosis.to_dict(), "execution": None, "verification": None,
                }
        return {
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "agent_status": diagnosis.status,
            "summary": diagnosis.summary,
            "tier": diagnosis.tier,
            "tokens": diagnosis.tokens,
            "prompt_eval_count": diagnosis.tokens.get("prompt_eval_count"),
            "eval_count": diagnosis.tokens.get("eval_count"),
            "total_duration": diagnosis.tokens.get("total_duration"),
            "duration_seconds": diagnosis.tokens.get("duration_seconds"),
            "diagnosis": diagnosis.to_dict(),
            "plans": [p.to_dict() for p in plans],
            "evidence_summary": {
                "zabbix_connected": evidence.get("monitoring", {}).get("connected", False),
                "ssh_hosts_connected": [k for k, v in evidence.get("ssh", {}).items() if v.get("connected")],
                "log_hosts_collected": [k for k, v in evidence.get("logs", {}).items() if isinstance(v, list)],
                "collection_warnings": evidence.get("collection_warnings", []),
            },
        }

    def get_plan(self, plan_id: str) -> dict | None:
        with self._lock:
            item = self._plans.get(plan_id)
            if not item:
                return None
            return {
                "plan": dict(item["plan"]),
                "diagnosis": item["diagnosis"],
                "execution": item["execution"],
                "verification": item["verification"],
            }

    def execute_approved_plan(self, plan_id: str, approved: bool) -> dict:
        if approved is not True:
            raise ValueError("Explicit human approval is required.")
        with self._lock:
            record = self._plans.get(plan_id)
            if not record:
                raise KeyError("Plan not found or expired. Run investigation again.")
            plan = record["plan"]
            if plan["status"] != "AWAITING_APPROVAL":
                raise ValueError("Plan is not awaiting approval or was already processed.")
            if not plan["approval_required"] or plan["action_id"] == "manual_investigation":
                raise ValueError("This plan has no executable action.")
            plan["status"] = "EXECUTING"

        try:
            execution = self.executor.execute(plan["action_id"], approved=True, target_host=plan["affected_host"])
            verification = self.verifier.verify(plan["action_id"]) if execution.get("success") else {"verified": False, "status": "NOT_RUN"}

            # Cascade resolution: if database was restarted successfully, check if backend container also needs restart
            if plan["action_id"] == "restart_database" and execution.get("success") and verification.get("verified"):
                backend_check = self.verifier._ssh("backend", f"{settings.container_runtime} inspect -f '{{{{.State.Status}}}}' {settings.app_container}")
                if backend_check.get("connected") and backend_check.get("output", "").strip().lower() in {"exited", "dead"}:
                    self.executor.execute("restart_backend", approved=True, target_host="Backend")
                    self.verifier.verify("restart_backend")

            final_status = "RECOVERED" if execution.get("success") and verification.get("verified") else "EXECUTED_NOT_VERIFIED"
        except Exception as exc:
            execution = {"executed": False, "success": False, "error": f"{type(exc).__name__}: {exc}"}
            verification = {"verified": False, "status": "NOT_RUN"}
            final_status = "EXECUTION_FAILED"

        with self._lock:
            record["plan"]["status"] = final_status
            record["execution"] = execution
            record["verification"] = verification
        return {"plan_id": plan_id, "status": final_status, "execution": execution, "verification": verification}

    def compare(self, modes: list[str] | None = None, context: str | None = None) -> dict:
        """Collect evidence once and compare multiple reasoning modes side-by-side live."""
        target_modes = modes or ["rules", "llm"]
        t0 = time.perf_counter()
        evidence = self.observer.collect()
        collect_ms = round((time.perf_counter() - t0) * 1000, 1)

        def _run_mode(m: str) -> tuple[str, dict]:
            start = time.perf_counter()
            diag = self.reasoner.analyze(evidence, mode=m, context=context)
            plans = self.planner.create_plans(diag, evidence)
            dur_ms = round((time.perf_counter() - start) * 1000, 1)
            with self._lock:
                for plan in plans:
                    self._plans[plan.plan_id] = {
                        "plan": plan.to_dict(), "evidence": evidence,
                        "diagnosis": diag.to_dict(), "execution": None, "verification": None,
                    }
            return m, {
                "mode": m,
                "tier": diag.tier,
                "model": diag.model,
                "duration_ms": dur_ms,
                "tokens": diag.tokens,
                "summary": diag.summary,
                "findings": [f.to_dict() for f in diag.findings],
                "plans": [p.to_dict() for p in plans],
                "warnings": diag.warnings,
            }

        results: dict[str, dict] = {}
        with ThreadPoolExecutor(max_workers=len(target_modes)) as pool:
            for mode_name, res in pool.map(_run_mode, target_modes):
                results[mode_name] = res

        entry = {
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "collect_ms": collect_ms,
            "app_metrics": evidence.get("app_metrics", {}),
            "results": results,
        }
        with self._lock:
            self._history.insert(0, entry)
            self._history = self._history[:20]
        return entry

    def get_history(self) -> list[dict]:
        with self._lock:
            return list(self._history)
