"""Real load trend: run Locust against the frontend at several user counts and record what it measures.

    <python> tests/load_trend.py --users 5 15 30 --minutes 3
Writes tests/results/load_trend_<timestamp>.csv (Locust client-side numbers + Prometheus server-side p95).
"""
from __future__ import annotations

import argparse
import csv
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from app.config import settings  # noqa: E402

FRONTEND = f"http://{settings.servers['frontend']['ssh_host']}"
PROM = "http://localhost:9090/api/v1/query"
P95 = ('histogram_quantile(0.95, sum by (le) (rate(app_http_request_duration_seconds_bucket'
       '{path!~"/metrics|/api/fault.*"}[2m])))')


def prom(query: str) -> float | None:
    try:
        r = requests.get(PROM, params={"query": query}, timeout=5).json()["data"]["result"]
        return round(float(r[0]["value"][1]), 4) if r else None
    except Exception:
        return None


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--users", type=int, nargs="+", default=[5, 15, 30])
    ap.add_argument("--minutes", type=float, default=3)
    args = ap.parse_args()
    rows = []
    for u in args.users:
        prefix = Path(tempfile.mkdtemp()) / "locust"
        print(f"Load: {u} users for {args.minutes} min ...", flush=True)
        started = datetime.now(timezone.utc).isoformat()
        subprocess.run([sys.executable, "-m", "locust", "-f", str(ROOT / "tests/load/locustfile.py"),
                        "--host", FRONTEND, "--headless", "-u", str(u), "-r", str(max(1, u // 5)),
                        "-t", f"{int(args.minutes * 60)}s", "--csv", str(prefix), "--only-summary"],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
        server_p95 = prom(P95)
        with open(f"{prefix}_stats.csv", newline="") as f:
            agg = next(r for r in csv.DictReader(f) if r["Name"] == "Aggregated")
        reqs, fails = int(agg["Request Count"]), int(agg["Failure Count"])
        row = dict(users=u, duration_seconds=int(args.minutes * 60), requests=reqs,
                   requests_per_second=round(float(agg["Requests/s"]), 2),
                   latency_p50_ms=float(agg["50%"]), latency_p95_ms=float(agg["95%"]),
                   latency_p99_ms=float(agg["99%"]), error_rate=round(fails / reqs, 4) if reqs else None,
                   server_p95_ms=round(server_p95 * 1000, 1) if server_p95 is not None else None,
                   started_at=started, finished_at=datetime.now(timezone.utc).isoformat())
        print("   ", row, flush=True)
        rows.append(row)
        time.sleep(20)  # let the shop settle between levels
    out = ROOT / "tests" / "results" / f"load_trend_{datetime.now():%Y%m%d-%H%M%S}.csv"
    with out.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    print(f"Saved {out}")


if __name__ == "__main__":
    main()
