"""Deterministic planner. Never executes or trusts model-generated commands."""
import uuid
from typing import Any
from .models import AgentDiagnosis, RemediationPlan
from . import catalog


class Planner:
    ACTIONS = {
        "Frontend": ("restart_nginx", "Restart Nginx on Frontend", "MEDIUM"),
        "Backend": ("restart_backend", "Restart demo application container", "HIGH"),
        "Database": ("restart_database", "Restart PostgreSQL container", "CRITICAL"),
    }

    def create_plans(self, diagnosis: AgentDiagnosis, evidence: dict[str, Any]) -> list[RemediationPlan]:
        plans = []
        ssh = evidence.get("ssh", {})
        # Cascade rule: check if database is down
        db_state = str(ssh.get("database", {}).get("diagnostics", {}).get("postgres_container_state", {}).get("output", "")).strip().lower()
        db_is_down = bool(ssh.get("database", {}).get("connected")) and db_state in {"exited", "dead"}

        # One plan per positively observed failed service. A model finding alone is not enough.
        observations = [
            ("frontend", "Frontend", "nginx_status", {"inactive", "failed"}),
            ("backend", "Backend", "app_container_state", {"exited", "dead"}),
            ("database", "Database", "postgres_container_state", {"exited", "dead"}),
        ]
        for key, host, diagnostic, failed_states in observations:
            # Cascade rule: if database is down, propose ONLY restart_database, not restart_backend
            if db_is_down and host == "Backend":
                continue
            host_evidence = ssh.get(key, {})
            item = host_evidence.get("diagnostics", {}).get(diagnostic, {})
            state = str(item.get("output", "")).strip().lower()
            if not host_evidence.get("connected") or state not in failed_states:
                continue
            action_id, label, risk = self.ACTIONS[host]
            plans.append(RemediationPlan(
                plan_id=str(uuid.uuid4()), status="AWAITING_APPROVAL",
                title=f"{label}: {host}",
                explanation=(f"SSH confirms {diagnostic} returned '{state}'. "
                             "This restart is a predefined action and requires explicit approval."),
                affected_host=host, action_id=action_id, action_label=label,
                approval_required=True, risk=risk,
                verification=["Confirm service/container is running.",
                              "Check fresh Zabbix metrics and Loki logs.",
                              "Confirm application/database health where applicable."],
            ))

        # Extended catalogue faults with a proven, allowlisted fix (only when no service is down:
        # a stopped service is the root cause to fix first).
        covered_hosts = set()
        if not plans:
            for cond in catalog.detect(evidence):
                if not cond["action"]:
                    continue
                plans.append(RemediationPlan(
                    plan_id=str(uuid.uuid4()), status="AWAITING_APPROVAL",
                    title=f"{cond['title']}", explanation=cond["reason"] + " Requires explicit approval.",
                    affected_host=cond["host"], action_id=cond["action"],
                    action_label=catalog.ACTIONS[cond["action"]]["description"],
                    approval_required=True, risk="MEDIUM",
                    verification=["Re-run the detecting diagnostic; it must be clear.",
                                  "Confirm the shop health endpoint reports a healthy database."],
                ))
                covered_hosts.add(cond["host"])
            actionable = bool(plans)
        else:
            actionable = True

        # Findings without a proven fix become non-executable manual-review plans (human tier).
        if not actionable or covered_hosts:
            for finding in diagnosis.findings:
                if (finding.affected_hosts or [None])[0] in covered_hosts:
                    continue
                host = finding.affected_hosts[0] if finding.affected_hosts else None
                plans.append(RemediationPlan(
                    plan_id=str(uuid.uuid4()), status="MANUAL_REVIEW",
                    title=f"Investigate: {finding.title}",
                    explanation=finding.recommended_next_step,
                    affected_host=host, action_id="manual_investigation",
                    action_label="Read-only investigation; no command will be executed",
                    approval_required=False, risk="LOW",
                    verification=["Review metrics, logs and SSH diagnostics."],
                ))
        return plans
