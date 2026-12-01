"""Slack & Discord Webhook Notifications with One-Click Approve links (Robusta style)."""
from __future__ import annotations

from datetime import datetime, timezone
from threading import RLock
from typing import Any
from urllib.parse import quote
import requests
from app.config import settings
from .redactor import redact_text


class WebhookNotifier:
    """Sends deduplicated incident & recovery alerts to Slack and/or Discord webhooks."""

    def __init__(self):
        self._lock = RLock()
        self._sent_keys: dict[str, float] = {}
        self._recent_notifications: list[dict] = []

    def _build_approve_url(self, plan_id: str | None) -> str | None:
        if not plan_id:
            return None
        base = settings.public_base_url.rstrip("/")
        tok = quote(settings.agent_api_token or "", safe="")
        suffix = f"?token={tok}" if tok else ""
        return f"{base}/api/agent/plans/{quote(plan_id, safe='')}/quick-approve{suffix}"

    def notify_incident(
        self,
        *,
        incident_key: str,
        title: str,
        summary: str,
        severity: str,
        host: str | None,
        action_id: str | None,
        plan_id: str | None,
        suppressed_count: int = 0,
        recall: dict | None = None,
        force: bool = False,
    ) -> dict[str, Any]:
        now = datetime.now(timezone.utc)
        with self._lock:
            last = self._sent_keys.get(incident_key)
            if not force and last and (now.timestamp() - last) < 120:
                return {"sent": False, "reason": "deduplicated"}
            self._sent_keys[incident_key] = now.timestamp()

        approve_url = self._build_approve_url(plan_id)
        safe_title, n1 = redact_text(title)
        safe_summary, n2 = redact_text(summary)
        redacted_count = n1 + n2
        recall_line = ""
        if recall and recall.get("seen_before"):
            mttr_txt = f", avg MTTR {recall['avg_mttr_seconds']}s" if recall.get("avg_mttr_seconds") is not None else ""
            recall_line = f"\nHivemind Recall: Seen {recall['seen_before']}x ({recall['success_rate_pct']}% recovered{mttr_txt})"
        noise_line = f"\nNoise Suppressed: {suppressed_count} cascading alert(s)" if suppressed_count else ""
        redact_line = f"\nPII/Secrets Redacted: {redacted_count} item(s)" if redacted_count else ""
        action_line = f"\nProposed Action: `{action_id}` on *{host or 'n/a'}*" if action_id else "\nAction: Manual investigation"
        approve_line = f"\nOne-Click Approve: {approve_url}" if approve_url else ""

        text = (
            f"[{severity}] *AIOps Incident: {safe_title}*\n"
            f"{safe_summary}"
            f"{action_line}{noise_line}{redact_line}{recall_line}{approve_line}"
        )

        delivered = []
        errors = []
        if settings.slack_webhook_url:
            try:
                r = requests.post(settings.slack_webhook_url, json={"text": text}, timeout=5)
                r.raise_for_status()
                delivered.append("slack")
            except Exception as exc:
                errors.append(f"slack: {exc}")

        if settings.discord_webhook_url:
            try:
                embed = {
                    "title": f"[{severity}] {title}",
                    "description": f"{summary}{action_line}{noise_line}{recall_line}",
                    "color": 15158332 if severity in {"CRITICAL", "HIGH"} else 15105570,
                    **({"url": approve_url} if approve_url else {}),
                }
                r = requests.post(
                    settings.discord_webhook_url,
                    json={"content": f"One-Click Approve: {approve_url}" if approve_url else None, "embeds": [embed]},
                    timeout=5,
                )
                r.raise_for_status()
                delivered.append("discord")
            except Exception as exc:
                errors.append(f"discord: {exc}")

        record = {
            "timestamp": now.isoformat(),
            "type": "incident",
            "title": title,
            "delivered": delivered,
            "errors": errors,
            "approve_url": approve_url,
            "preview": text,
        }
        with self._lock:
            self._recent_notifications.insert(0, record)
            self._recent_notifications = self._recent_notifications[:20]
        return record

    def notify_recovery(self, title: str, action_id: str, mttr_seconds: float | None = None) -> dict[str, Any]:
        mttr_txt = f" in {mttr_seconds}s" if mttr_seconds is not None else ""
        text = f"[RECOVERED] *{title}* — `{action_id}` verified healthy{mttr_txt}."
        delivered = []
        for name, url, payload in (
            ("slack", settings.slack_webhook_url, {"text": text}),
            ("discord", settings.discord_webhook_url, {"content": text}),
        ):
            if url:
                try:
                    requests.post(url, json=payload, timeout=5).raise_for_status()
                    delivered.append(name)
                except Exception:
                    pass
        record = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "type": "recovery",
            "title": title,
            "delivered": delivered,
            "preview": text,
        }
        with self._lock:
            self._recent_notifications.insert(0, record)
            self._recent_notifications = self._recent_notifications[:20]
        return record

    def status(self) -> dict[str, Any]:
        with self._lock:
            return {
                "slack_configured": bool(settings.slack_webhook_url),
                "discord_configured": bool(settings.discord_webhook_url),
                "recent": list(self._recent_notifications),
            }
