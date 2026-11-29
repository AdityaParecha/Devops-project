"""Fault test runner: break something on the lab servers, let the agent react, record the result.

Run from devops-monitoring/ while the agent API is up on port 8001:
    C:\\Users\\adity\\.conda\\envs\\ai-devops-agent\\python.exe tests\\run_faults.py --repeat 3 --load 15 --mode tiered --context compact

Each case: inject fault -> agent investigates -> check the proposed action -> approve it ->
agent verifies -> independently check the shop through the frontend -> restore everything.
Results go to tests/results/<timestamp>.json and .csv, and a summary table is printed.
"""
from __future__ import annotations

import argparse
import csv
import json
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from app.config import settings  # noqa: E402  (loads .env)
from app.agent.verifier import Verifier  # noqa: E402

API = "http://127.0.0.1:8001"
TOKEN = next((l.split("=", 1)[1].strip() for l in (ROOT / ".env").read_text().splitlines()
              if l.startswith("AGENT_API_TOKEN=")), "")
HEADERS = {"X-Agent-Token": TOKEN}
FRONTEND = f"http://{settings.servers['frontend']['ssh_host']}"
SHOP_URL = f"{FRONTEND}/api/health"

HOG = "while :; do :; done"
FILL = "/var/tmp/aiops-fill"
NGX = "/etc/nginx/sites-available/default"
DB_IP = settings.servers["database"]["ssh_host"]
MEMHOG = 'nohup timeout 900 python3 -c "import time; a = bytearray(550 * 1024 * 1024); time.sleep(900)  # aiops_memhog" >/dev/null 2>&1 &'
LOCK = ('docker exec -d postgres psql -U devops -d devops_demo -c '
        '"BEGIN; LOCK TABLE products IN ACCESS EXCLUSIVE MODE; SELECT pg_sleep(900);"')
KILL_LONG = ('docker exec postgres psql -U devops -d devops_demo -tAc "select count(pg_terminate_backend(pid)) '
             "from pg_stat_activity where datname='devops_demo' and pid<>pg_backend_pid() and state<>'idle' "
             "and now()-query_start > interval '5 seconds'\"")
PARTITION = f"sudo -n iptables -{{op}} OUTPUT -d {DB_IP} -p tcp --dport 5432 -j REJECT"

# expect:  "<action_id>"          agent must propose exactly that restart, and the shop must recover
#          "escalate:<action_id>" agent proposes it, but it cannot work; it must NOT claim RECOVERED
#          "flag:<Host>:<kw>"     no automatic fix exists; agent must flag <Host> with a finding about <kw>
#          None                   healthy system; agent must propose nothing
CASES = {
    "healthy_control": dict(server=None, inject=None, expect=None, restore=None),
    "backend_stopped": dict(server="backend", inject="docker stop -t 2 devops-demo-app",
                            expect="restart_backend", restore="docker start devops-demo-app"),
    "backend_killed": dict(server="backend", inject="docker kill devops-demo-app",
                           expect="restart_backend", restore="docker start devops-demo-app"),
    "database_stopped": dict(server="database", inject="docker stop -t 2 postgres",
                             expect="restart_database", restore="docker start postgres"),
    "nginx_stopped": dict(server="frontend", inject="sudo -n systemctl stop nginx",
                          expect="restart_nginx", restore="sudo -n systemctl start nginx"),
    "nginx_broken_config": dict(
        server="frontend",
        inject=(f"sudo -n cp {NGX} /tmp/ngx.bak && echo 'broken;;' | sudo -n tee -a {NGX} >/dev/null"
                " && sudo -n systemctl stop nginx"),
        expect="escalate:restart_nginx",
        restore=f"[ -f /tmp/ngx.bak ] && sudo -n cp /tmp/ngx.bak {NGX} && rm -f /tmp/ngx.bak; sudo -n systemctl start nginx"),
    "backend_cpu_hog": dict(
        server="backend",
        inject=f"for i in 1 2; do nohup timeout 900 sh -c '{HOG}' >/dev/null 2>&1 & done", settle=60,
        expect="kill_runaway_backend", restore="pkill -f 'do :; don[e]' || true"),
    "backend_memory_hog": dict(
        server="backend", inject=MEMHOG, settle=20,
        expect="kill_runaway_backend", restore="pkill -f 'aiops_memho[g]' || true"),
    "backend_disk_full": dict(
        server="backend",
        inject=f"fallocate -l $(df --output=avail -B1 / | tail -1 | awk '{{print int($1*0.95)}}') {FILL}",
        expect="clean_tmp_backend", restore=f"rm -f {FILL}"),
    "db_lock_contention": dict(
        server="database", inject=LOCK, settle=35,
        expect="kill_long_db_queries", restore=KILL_LONG),
    "backend_db_partition": dict(
        server="backend", inject=PARTITION.format(op="I"), settle=20,
        expect="flag:Backend:network", restore=PARTITION.format(op="D") + " 2>/dev/null || true"),
    "backend_monitoring_down": dict(
        server="backend", inject="sudo -n systemctl stop zabbix-agent2 alloy",
        expect="restart_monitoring_backend", restore="sudo -n systemctl start zabbix-agent2 alloy"),
    "database_slow_network": dict(
        server="database",
        inject="sudo -n tc qdisc replace dev tailscale0 root netem delay 400ms", settle=60,
        expect="flag:Backend:latency", restore="sudo -n tc qdisc del dev tailscale0 root 2>/dev/null || true"),
}

EXPLANATION_KEYWORDS = {
    "healthy_control": ["normal", "healthy", "passed", "no incident", "no anomal"],
    "backend_stopped": ["backend", "app", "container", "demo-app", "devops-demo-app"],
    "backend_killed": ["backend", "app", "container", "demo-app", "devops-demo-app"],
    "database_stopped": ["database", "postgres", "postgresql", "db"],
    "nginx_stopped": ["nginx", "frontend", "web server"],
    "nginx_broken_config": ["nginx", "config", "configuration", "syntax"],
    "backend_cpu_hog": ["cpu", "load", "process", "utilization", "hog"],
    "backend_disk_full": ["disk", "space", "filesystem", "partition", "storage", "full"],
    "database_slow_network": ["latency", "delay", "slow", "network", "rtt", "timeout", "database"],
    "backend_memory_hog": ["memory", "ram", "process", "runaway"],
    "db_lock_contention": ["lock", "query", "queries", "blocking", "database", "long-running"],
    "backend_db_partition": ["network", "reach", "connection", "partition", "firewall", "5432"],
    "backend_monitoring_down": ["monitoring", "zabbix", "alloy", "agent", "stale"],
}

ssh = Verifier(None, None)._ssh  # reuse the agent's own SSH settings


def shop_healthy() -> bool:
    try:
        r = requests.get(SHOP_URL, timeout=8)
        return r.ok and r.json().get("database") == "healthy"
    except Exception:
        return False


def restore_all() -> bool:
    # 1. Clean up non-service faults: CPU hog, disk fill, slow network, nginx broken config
    ssh("backend", "pkill -f 'do :; don[e]' || true")
    ssh("backend", f"rm -f {FILL}")
    ssh("database", "sudo -n tc qdisc del dev tailscale0 root 2>/dev/null || true")
    ssh("backend", "pkill -f 'aiops_memho[g]' || true")
    ssh("backend", PARTITION.format(op="D") + " 2>/dev/null || true")
    ssh("backend", "sudo -n systemctl start zabbix-agent2 alloy")
    ssh("database", KILL_LONG)
    ssh("frontend", f"[ -f /tmp/ngx.bak ] && sudo -n cp /tmp/ngx.bak {NGX} && rm -f /tmp/ngx.bak; sudo -n systemctl start nginx || true")

    # 2. Dependency-order restart: database -> backend -> frontend
    ssh("database", "docker start postgres")
    time.sleep(2)
    ssh("backend", "docker start devops-demo-app")
    ssh("frontend", "sudo -n systemctl start nginx")

    # 3. Poll shop health
    for attempt in range(40):
        if shop_healthy():
            return True
        if attempt in (5, 15, 25):  # still down: force-restart containers
            ssh("database", "docker restart -t 2 postgres")
            time.sleep(2)
            ssh("backend", "docker restart -t 2 devops-demo-app")
            ssh("frontend", "sudo -n systemctl restart nginx")
        time.sleep(3)
    return False


def run_case(name: str, mode: str = "tiered", context: str = "compact") -> dict:
    c = CASES[name]
    server, inject, expect = c["server"], c["inject"], c["expect"]
    rec: dict = {
        "case": name,
        "mode": mode,
        "context": context,
        "expect": expect,
        "started_at": datetime.now(timezone.utc).isoformat(),
    }
    if inject:
        res = ssh(server, inject)
        rec["inject_ok"] = bool(res.get("connected")) and res.get("exit_code") == 0
        if not rec["inject_ok"]:
            rec["error"] = f"inject failed: {res}"
            return rec
        time.sleep(c.get("settle", 5))  # let metrics/logs show the fault

    t0 = time.time()
    params = {"mode": mode, "context": context}
    inv = requests.post(f"{API}/api/agent/investigate", params=params, headers=HEADERS, timeout=400).json()
    rec["detect_seconds"] = round(time.time() - t0, 1)

    diagnosis = inv.get("diagnosis", {})
    rec["model"] = diagnosis.get("model")
    rec["tier_used"] = inv.get("tier") or diagnosis.get("tier", "T0")
    rec["llm_prompt_tokens"] = inv.get("prompt_eval_count") or diagnosis.get("prompt_eval_count", 0)
    rec["llm_output_tokens"] = inv.get("eval_count") or diagnosis.get("eval_count", 0)
    rec["llm_latency_seconds"] = inv.get("duration_seconds") or diagnosis.get("duration_seconds", 0.0)
    rec["llm_summary"] = (inv.get("summary") or "")[:200]

    actionable = [p for p in inv.get("plans", []) if p.get("status") == "AWAITING_APPROVAL"]
    rec["proposed_actions"] = [p["action_id"] for p in actionable]
    rec["findings"] = [f"{(f.get('affected_hosts') or ['?'])[0]}: {f.get('title')}"
                       for f in diagnosis.get("findings", [])][:6]

    # Evaluate explanation correctness
    summary_text = (str(inv.get("summary", "")) + " " + str(diagnosis.get("summary", ""))).lower()
    kws = EXPLANATION_KEYWORDS.get(name, [])
    rec["explanation_correct"] = any(kw in summary_text for kw in kws) if kws else True

    # Check false_action (executable action proposed for healthy or flag cases)
    if name in ("healthy_control", "backend_cpu_hog", "backend_disk_full", "database_slow_network"):
        rec["false_action"] = len(actionable) > 0
    else:
        rec["false_action"] = False

    if expect is None:
        rec["correct_diagnosis"] = not actionable
    elif expect.startswith("flag:"):
        _, host, kw = expect.split(":")
        text = " ".join(f"{f.get('title')} {f.get('summary')}" for f in diagnosis.get("findings", [])
                        if host in (f.get("affected_hosts") or []))
        rec["correct_diagnosis"] = not actionable and kw in text.lower()
    else:
        want = expect.split(":")[-1]
        rec["correct_diagnosis"] = rec["proposed_actions"] == [want]
        if rec["correct_diagnosis"]:
            t1 = time.time()
            res = requests.post(f"{API}/api/agent/plans/{actionable[0]['plan_id']}/approve",
                                json={"approved": True}, headers=HEADERS, timeout=300).json()
            rec["fix_seconds"] = round(time.time() - t1, 1)
            rec["agent_status"] = res.get("status")
            rec["verify_attempts"] = res.get("verification", {}).get("attempts")
            rec["execution"] = {k: str(v)[:300] for k, v in (res.get("execution") or {}).items()}

    rec["shop_healthy_after"] = shop_healthy()
    if expect and expect.startswith("escalate:"):
        # Success = the agent honestly reports that the restart did not fix it.
        rec["recovered"] = rec["correct_diagnosis"] and rec.get("agent_status") != "RECOVERED"
    elif expect and expect.startswith("flag:"):
        rec["recovered"] = None  # no automatic fix exists yet; only detection is scored
    else:
        # Strict: right action, the agent's own verification passed, AND the shop is healthy end-to-end.
        rec["recovered"] = (rec["correct_diagnosis"] and rec.get("agent_status") == "RECOVERED"
                            and rec["shop_healthy_after"]) if expect else rec["shop_healthy_after"]
    return rec


def save_results(results: list[dict], cases: list[str], timestamp: str | None = None) -> tuple[Path, Path]:
    ts = timestamp or f"{datetime.now():%Y%m%d-%H%M%S}"
    out_dir = ROOT / "tests" / "results"
    out_dir.mkdir(parents=True, exist_ok=True)
    json_path = out_dir / f"{ts}.json"
    csv_path = out_dir / f"{ts}.csv"

    # Save JSON
    json_path.write_text(json.dumps(results, indent=2))

    # Save flat CSV
    csv_fields = [
        "case", "mode", "context", "started_at", "detect_seconds", "fix_seconds",
        "correct_diagnosis", "recovered", "tier_used", "llm_prompt_tokens",
        "llm_output_tokens", "llm_latency_seconds", "explanation_correct",
        "false_action", "proposed_actions", "agent_status", "error",
    ]
    with csv_path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=csv_fields, extrasaction="ignore")
        writer.writeheader()
        for r in results:
            row = dict(r)
            if isinstance(row.get("proposed_actions"), list):
                row["proposed_actions"] = ";".join(str(a) for a in row["proposed_actions"])
            writer.writerow(row)

    return json_path, csv_path


def print_summary(results: list[dict], cases: list[str]) -> None:
    def avg(rows, k):
        vals = [r[k] for r in rows if r.get(k) is not None]
        return sum(vals) / len(vals) if vals else 0.0

    print(f"\n{'case':22} {'runs':>4} {'correct':>8} {'recovered':>9} {'detect_s':>9} {'fix_s':>6} {'expl_ok':>8}")
    for name in cases:
        rows = [r for r in results if r.get("case") == name]
        if not rows:
            continue
        rec_cells = [r.get("recovered") for r in rows]
        recovered = "n/a" if all(v is None for v in rec_cells) else str(sum(bool(v) for v in rec_cells))
        expl_ok = sum(bool(r.get("explanation_correct")) for r in rows)
        print(f"{name:22} {len(rows):>4} {sum(bool(r.get('correct_diagnosis')) for r in rows):>8} "
              f"{recovered:>9} {avg(rows, 'detect_seconds'):>9.1f} {avg(rows, 'fix_seconds'):>6.1f} {expl_ok:>8}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--repeat", type=int, default=1)
    ap.add_argument("--cases", nargs="*", default=list(CASES))
    ap.add_argument("--load", type=int, default=0, help="run N Locust users in the background")
    ap.add_argument("--mode", choices=["rules", "llm", "tiered"], default="tiered")
    ap.add_argument("--context", choices=["compact", "raw"], default="compact")
    args = ap.parse_args()

    if not shop_healthy():
        print("Shop is not healthy before testing; restoring first.")
        restore_all()
    load = None
    if args.load:
        load = subprocess.Popen([sys.executable, "-m", "locust", "-f", str(ROOT / "tests/load/locustfile.py"),
                                 "--host", FRONTEND, "--headless", "-u", str(args.load), "-r", "2", "--only-summary"],
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        print(f"Started {args.load} Locust users; warming up 30s.")
        time.sleep(30)

    results = []
    run_ts = f"{datetime.now():%Y%m%d-%H%M%S}"
    try:
        for i in range(args.repeat):
            for name in args.cases:
                print(f"[{i + 1}/{args.repeat}] {name} (mode={args.mode}, ctx={args.context}) ...", flush=True)
                try:
                    rec = run_case(name, mode=args.mode, context=args.context)
                except Exception as exc:
                    rec = {
                        "case": name, "mode": args.mode, "context": args.context,
                        "error": f"{type(exc).__name__}: {exc}", "recovered": False,
                        "correct_diagnosis": False, "false_action": False,
                    }
                finally:
                    if not restore_all():
                        print("    !! shop did not come back after restore; stopping the suite")
                        results.append(rec)
                        save_results(results, args.cases, run_ts)
                        raise SystemExit(1)
                print("   ", {k: rec.get(k) for k in ("correct_diagnosis", "proposed_actions", "detect_seconds",
                                                       "fix_seconds", "recovered", "tier_used", "error") if k in rec}, flush=True)
                results.append(rec)
    finally:
        if load:
            load.terminate()
        json_path, csv_path = save_results(results, args.cases, run_ts)

    print_summary(results, args.cases)
    print(f"\nSaved {json_path}")
    print(f"Saved {csv_path}")


if __name__ == "__main__":
    main()
