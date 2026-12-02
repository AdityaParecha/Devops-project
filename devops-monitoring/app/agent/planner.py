"""Deterministic planner. Plans come only from catalogue conditions, never from model output."""
import uuid
from typing import Any

from . import catalog
from .models import AgentDiagnosis, RemediationPlan


class Planner:
    def create_plans(self, diagnosis: AgentDiagnosis, evidence: dict[str, Any]) -> list[RemediationPlan]:
        plans = []
        for cond in catalog.detect(evidence):
            plans.append(RemediationPlan(
                plan_id=str(uuid.uuid4()), status="AWAITING_APPROVAL", title=cond["title"],
                explanation=cond["reason"] + " This is a predefined action and needs your approval.",
                affected_host=cond["host"], action_id=cond["action"],
                action_label=catalog.ACTIONS[cond["action"]]["description"],
                approval_required=True, risk=cond["severity"],
                verification=["Re-run the detecting check; it must be clear.",
                              "The shop health endpoint must report a healthy database."],
            ))

        # Findings with no proven fix (e.g. high latency) go to a human: read-only, nothing is executed.
        covered = {p.affected_host for p in plans}
        for finding in diagnosis.findings:
            host = (finding.affected_hosts or [None])[0]
            if host in covered:
                continue
            covered.add(host)
            plans.append(RemediationPlan(
                plan_id=str(uuid.uuid4()), status="MANUAL_REVIEW", title=f"Investigate: {finding.title}",
                explanation=finding.recommended_next_step, affected_host=host,
                action_id="manual_investigation", action_label="Read-only; no command will be run",
                approval_required=False, risk="LOW", verification=[],
            ))
        return plans
