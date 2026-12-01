"""Orchestrates observe -> reason -> plan -> human approval -> execute -> verify."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from threading import Event, RLock, Thread
import time
from typing import Any, Callable
from app.config import settings
from .correlator import correlate_findings
from .discovery import discover_services
from .executor import Executor
from .memory import IncidentMemory
from .models import AgentFinding, RemediationPlan
from .notifier import WebhookNotifier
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
        self.memory = IncidentMemory()
        self.notifier = WebhookNotifier()
        self._plans: dict[str, dict] = {}
        self._history: list[dict] = []
        self._lock = RLock()
        self._watch_stop: Event | None = None
        self._watch_thread: Thread | None = None
        self._watcher: dict = {
            "enabled": False,
            "auto_heal": settings.auto_heal,
            "interval_seconds": settings.watcher_interval_seconds,
            "status": "IDLE",
            "last_checked_at": None,
            "checks_count": 0,
            "incidents_detected": 0,
            "auto_healed_count": 0,
            "last_auto_heal": None,
            "incident_key": None,
            "summary": "Watcher not started yet.",
            "findings": [],
            "plans": [],
            "discovered_services": {},
            "last_error": None,
        }

    def investigate(self, mode: str | None = None, context: str | None = None) -> dict:
        evidence = self.observer.collect()
        diagnosis = self.reasoner.analyze(evidence, mode=mode, context=context)
        diagnosis.findings, correlation = correlate_findings(diagnosis.findings, evidence)
        plans = self.planner.create_plans(diagnosis, evidence)

        recall = None
        if diagnosis.findings:
            key = "|".join(sorted(f"{f.title}:{','.join(f.affected_hosts or [])}" for f in diagnosis.findings))
            primary = diagnosis.findings[0]
            recall = self.memory.recall(key, primary.title)
            action_plan = next((p for p in plans if p.approval_required and p.action_id != "manual_investigation"), None)
            self.memory.record_detection(
                incident_key=key,
                title=primary.title,
                host=(primary.affected_hosts or [None])[0],
                severity=primary.severity,
                source=f"investigate:{mode or 'tiered'}",
                tier=diagnosis.tier,
                action_id=action_plan.action_id if action_plan else None,
                plan_id=action_plan.plan_id if action_plan else None,
                suppressed_count=correlation.get("suppressed_count", 0),
                summary=diagnosis.summary,
                details={"recent_changes": evidence.get("recent_changes", {})},
            )
            self.notifier.notify_incident(
                incident_key=key,
                title=primary.title,
                summary=diagnosis.summary,
                severity=primary.severity,
                host=(primary.affected_hosts or [None])[0],
                action_id=action_plan.action_id if action_plan else None,
                plan_id=action_plan.plan_id if action_plan else None,
                suppressed_count=correlation.get("suppressed_count", 0),
                recall=recall,
            )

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
            "correlation": correlation,
            "recall": recall,
            "recent_changes": evidence.get("recent_changes", {}),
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

        res_mem = self.memory.record_resolution(plan_id, final_status, plan["action_id"])
        mttr_sec = res_mem.get("mttr_seconds") if res_mem else None
        if final_status == "RECOVERED":
            self.notifier.notify_recovery(plan.get("title", plan["action_id"]), plan["action_id"], mttr_seconds=mttr_sec)
        return {
            "plan_id": plan_id,
            "status": final_status,
            "mttr_seconds": mttr_sec,
            "execution": execution,
            "verification": verification,
        }

    def compare(self, modes: list[str] | None = None, context: str | None = None) -> dict:
        """Collect evidence once and compare multiple reasoning modes side-by-side live."""
        target_modes = modes or ["rules", "llm"]
        t0 = time.perf_counter()
        evidence = self.observer.collect()
        collect_ms = round((time.perf_counter() - t0) * 1000, 1)

        def _run_mode(m: str) -> tuple[str, dict]:
            start = time.perf_counter()
            diag = self.reasoner.analyze(evidence, mode=m, context=context)
            diag.findings, corr = correlate_findings(diag.findings, evidence)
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
                "correlation": corr,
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

    # ------------------------------------------------------------------ 24/7 Background Auto-Watcher
    def run_watch_tick(self) -> dict:
        """Collect live evidence and run fast Tier 0 + dynamic discovery check."""
        try:
            evidence = self.observer.collect()
            discovered = discover_services()
            diagnosis = self.reasoner.analyze(evidence, mode="rules")

            # Dynamic discovery: catch any non-core workload container that exited
            known_containers = {settings.app_container, settings.db_container}
            extra_plans: list[RemediationPlan] = []
            for svc in discovered.get("down_workloads", []):
                cname = svc.get("name", "")
                if cname and cname not in known_containers:
                    diagnosis.findings.append(AgentFinding(
                        title=f"Discovered service '{cname}' is not running",
                        severity="HIGH",
                        affected_hosts=[cname],
                        summary=f"Dynamic discovery detected {svc.get('runtime')} workload '{cname}' in state '{svc.get('state')}'.",
                        evidence=[f"{svc.get('runtime')} ps: {cname} ({svc.get('status')})"],
                        likely_causes=["Container crashed or was stopped manually."],
                        confidence=0.95,
                        recommended_next_step=f"Restart discovered container {cname}.",
                    ))
                    import uuid
                    extra_plans.append(RemediationPlan(
                        plan_id=str(uuid.uuid4()),
                        status="AWAITING_APPROVAL",
                        title=f"Restart discovered service: {cname}",
                        explanation=f"Dynamic discovery confirmed '{cname}' is {svc.get('state')}.",
                        affected_host=cname,
                        action_id=f"restart_discovered:{cname}",
                        action_label=f"Restart {cname}",
                        approval_required=True,
                        risk="MEDIUM",
                        verification=[f"Confirm {cname} container state is running."],
                    ))

            diagnosis.findings, correlation = correlate_findings(diagnosis.findings, evidence)
            findings = [f.to_dict() for f in diagnosis.findings]
            now = datetime.now(timezone.utc).isoformat()
            changes = evidence.get("recent_changes", {})

            if findings:
                key = "|".join(sorted(f"{f.get('title')}:{','.join(f.get('affected_hosts') or [])}" for f in findings))
                primary = diagnosis.findings[0]
                recall = self.memory.recall(key, primary.title)
                with self._lock:
                    prev_key = self._watcher.get("incident_key")
                    existing_plans = [
                        self._plans[p["plan_id"]]["plan"]
                        for p in self._watcher.get("plans", [])
                        if p["plan_id"] in self._plans
                    ]
                    has_active_plan = any(p["status"] in {"AWAITING_APPROVAL", "EXECUTING"} for p in existing_plans)
                    is_new_plan = key != prev_key or not existing_plans or not has_active_plan
                    if is_new_plan:
                        plans = self.planner.create_plans(diagnosis, evidence)
                        if extra_plans:
                            plans = [p for p in plans if p.action_id != "manual_investigation"] + extra_plans
                        for plan in plans:
                            self._plans[plan.plan_id] = {
                                "plan": plan.to_dict(), "evidence": evidence,
                                "diagnosis": diagnosis.to_dict(), "execution": None, "verification": None,
                            }
                        plan_dicts = [p.to_dict() for p in plans]
                        if key != prev_key:
                            self._watcher["incidents_detected"] += 1
                    else:
                        plan_dicts = existing_plans

                    self._watcher.update({
                        "status": "INCIDENT_DETECTED",
                        "last_checked_at": now,
                        "checks_count": self._watcher["checks_count"] + 1,
                        "incident_key": key,
                        "summary": diagnosis.summary,
                        "findings": findings,
                        "plans": plan_dicts,
                        "correlation": correlation,
                        "recall": recall,
                        "recent_changes": changes,
                        "discovered_services": discovered,
                        "last_error": None,
                    })
                    auto_heal_on = bool(self._watcher.get("auto_heal"))

                if is_new_plan:
                    action_plan = next(
                        (p for p in plan_dicts if p.get("approval_required") and p.get("action_id") != "manual_investigation"),
                        None,
                    )
                    self.memory.record_detection(
                        incident_key=key,
                        title=primary.title,
                        host=(primary.affected_hosts or [None])[0],
                        severity=primary.severity,
                        source="auto-watcher",
                        tier=diagnosis.tier,
                        action_id=action_plan["action_id"] if action_plan else None,
                        plan_id=action_plan["plan_id"] if action_plan else None,
                        suppressed_count=correlation.get("suppressed_count", 0),
                        summary=diagnosis.summary,
                        details={"recent_changes": changes},
                    )
                    self.notifier.notify_incident(
                        incident_key=key,
                        title=primary.title,
                        summary=diagnosis.summary,
                        severity=primary.severity,
                        host=(primary.affected_hosts or [None])[0],
                        action_id=action_plan["action_id"] if action_plan else None,
                        plan_id=action_plan["plan_id"] if action_plan else None,
                        suppressed_count=correlation.get("suppressed_count", 0),
                        recall=recall,
                    )
                    if auto_heal_on and action_plan and action_plan.get("status") == "AWAITING_APPROVAL":
                        heal_res = self.execute_approved_plan(action_plan["plan_id"], approved=True)
                        with self._lock:
                            self._watcher["auto_healed_count"] += 1
                            self._watcher["last_auto_heal"] = {
                                "at": datetime.now(timezone.utc).isoformat(),
                                "action_id": action_plan["action_id"],
                                "host": action_plan.get("affected_host"),
                                "status": heal_res.get("status"),
                                "mttr_seconds": heal_res.get("mttr_seconds"),
                            }
                elif auto_heal_on:
                    pending = next(
                        (p for p in plan_dicts if p.get("status") == "AWAITING_APPROVAL" and p.get("approval_required") and p.get("action_id") != "manual_investigation"),
                        None,
                    )
                    if pending:
                        heal_res = self.execute_approved_plan(pending["plan_id"], approved=True)
                        with self._lock:
                            self._watcher["auto_healed_count"] += 1
                            self._watcher["last_auto_heal"] = {
                                "at": datetime.now(timezone.utc).isoformat(),
                                "action_id": pending["action_id"],
                                "host": pending.get("affected_host"),
                                "status": heal_res.get("status"),
                                "mttr_seconds": heal_res.get("mttr_seconds"),
                            }
            else:
                with self._lock:
                    self._watcher.update({
                        "status": "HEALTHY",
                        "last_checked_at": now,
                        "checks_count": self._watcher["checks_count"] + 1,
                        "incident_key": None,
                        "summary": "All systems healthy.",
                        "findings": [],
                        "plans": [],
                        "correlation": correlation,
                        "recall": None,
                        "recent_changes": changes,
                        "discovered_services": discovered,
                        "last_error": None,
                    })
        except Exception as exc:
            with self._lock:
                self._watcher["last_checked_at"] = datetime.now(timezone.utc).isoformat()
                self._watcher["last_error"] = f"{type(exc).__name__}: {exc}"
        return self.get_watcher_state()

    def _watch_loop(self, stop_evt: Event, interval_seconds: int):
        while not stop_evt.is_set():
            self.run_watch_tick()
            stop_evt.wait(max(5, interval_seconds))

    def start_watcher(self, interval_seconds: int | None = None) -> dict:
        interval = max(5, int(interval_seconds or settings.watcher_interval_seconds))
        with self._lock:
            if self._watch_thread and self._watch_thread.is_alive():
                return self.get_watcher_state()
            stop_evt = Event()
            self._watch_stop = stop_evt
            self._watcher["enabled"] = True
            self._watcher["interval_seconds"] = interval
            t = Thread(target=self._watch_loop, args=(stop_evt, interval), daemon=True)
            self._watch_thread = t
            t.start()
        return self.get_watcher_state()

    def stop_watcher(self) -> dict:
        with self._lock:
            if self._watch_stop is not None:
                self._watch_stop.set()
            self._watch_stop = None
            self._watch_thread = None
            self._watcher["enabled"] = False
            self._watcher["status"] = "PAUSED"
        return self.get_watcher_state()

    def set_auto_heal(self, enabled: bool) -> dict:
        with self._lock:
            self._watcher["auto_heal"] = bool(enabled)
        if enabled:
            Thread(target=self.run_watch_tick, daemon=True).start()
        return self.get_watcher_state()

    def get_watcher_state(self) -> dict:
        with self._lock:
            plans = []
            for p in self._watcher.get("plans", []):
                pid = p.get("plan_id")
                plans.append(dict(self._plans[pid]["plan"]) if pid in self._plans else dict(p))
            state = dict(self._watcher)
            state["plans"] = plans
            return state
