"""Availability SLO and error budget, from the blackbox probe of the shop (through nginx, every 15 s).

  SLI          share of probes where the shop answered 200 with a healthy database
  SLO          99.9 % over 30 days  ->  error budget = 0.1 % of 30 days = 43.2 minutes of downtime
  burn rate    how fast the budget is being spent: 1.0 = exactly on budget, 14.4 = the 30-day budget
               would be gone in ~2 days. Alerts use the multi-window rule from the Google SRE Workbook.
"""
from __future__ import annotations

import requests

from app.config import settings

TARGET = 0.999
WINDOW_DAYS = 30
PROBE_INTERVAL_S = 15
BUDGET_SECONDS = (1 - TARGET) * WINDOW_DAYS * 86400  # 2592 s = 43.2 min
SEL = 'probe_success{job="shop_probe"}'


def _q(query: str) -> float | None:
    r = requests.get(f"{settings.prometheus_url}/api/v1/query", params={"query": query}, timeout=4)
    r.raise_for_status()
    result = r.json()["data"]["result"]
    return float(result[0]["value"][1]) if result else None


def _burn(window: str) -> float | None:
    ok = _q(f"avg_over_time({SEL}[{window}])")
    return None if ok is None else round((1 - ok) / (1 - TARGET), 2)


def slo_status() -> dict:
    try:
        samples = _q(f"count_over_time({SEL}[{WINDOW_DAYS}d])")
        if not samples:
            return {"error": "No probe data yet - is the blackbox container running?"}
        availability = _q(f"avg_over_time({SEL}[{WINDOW_DAYS}d])")
        burn = {w: _burn(w) for w in ("5m", "30m", "1h", "6h")}
    except Exception as exc:
        return {"error": f"{type(exc).__name__}: {exc}"}

    downtime = (1 - availability) * samples * PROBE_INTERVAL_S
    if (burn["1h"] or 0) > 14.4 and (burn["5m"] or 0) > 14.4:
        alert = "PAGE"      # fast burn: budget gone in ~2 days at this rate
    elif (burn["6h"] or 0) > 6 and (burn["30m"] or 0) > 6:
        alert = "WARN"      # slow burn: budget gone in ~5 days at this rate
    else:
        alert = "OK"
    return {
        "target_percent": TARGET * 100,
        "window_days": WINDOW_DAYS,
        "measured_seconds": int(samples * PROBE_INTERVAL_S),  # how much of the window has data so far
        "availability_percent": round(availability * 100, 3),
        "downtime_seconds": round(downtime),
        "budget_seconds": round(BUDGET_SECONDS),
        "budget_remaining_percent": round((1 - downtime / BUDGET_SECONDS) * 100, 1),
        "burn_rate": burn,
        "alert": alert,
    }
