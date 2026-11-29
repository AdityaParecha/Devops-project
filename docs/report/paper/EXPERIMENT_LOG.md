# Experiment log (real runs, 24 Nov 2026)

Every number in `main.tex` comes from these files in `devops-monitoring/tests/results/`:

| Exp | What | Runs | File | Time (IST) |
|---|---|---|---|---|
| E1 | Tiered, compact brief (proposed) | 13 cases × 3 | 20261124-170302.json/.csv | 17:02–17:47 |
| E2 | Rules only (baseline) | 13 × 3 | 20261124-174811.json/.csv | 17:47–18:30 |
| E3 | LLM only (baseline) | 13 × 3 | 20261124-183123.json/.csv | 18:30–19:44 |
| E4 | Tiered, raw context (ablation) | 4 × 3 | 20261124-194512.json/.csv | 19:44–19:58 |
| E5 | Load trend, 5/15/30 users × 3 min | 3 | load_trend_20261124-200823.csv | 19:58–20:08 |

Run order and file mapping: `experiment_manifest.log`. Console output: `console_E*.log`.
All fault runs had 15 Locust users running.

Tables and figures are made by `devops-monitoring/tests/make_report_assets.py`, which writes `tables/*.tex` and `figures/*.pdf`.
It re-scores two fields from the raw records:
- **false_action**: any proposed action that is not the expected one. The runner still treated cpu_hog and disk_full as "no action" cases from an older design.
- **recovered**: only counted for the 10 scenarios that have a fix.

## Environment
- **Servers:** 3 × AWS EC2 t3.micro in Mumbai, Ubuntu 26.04 (kernel 7.0.0-1014-aws), Podman 5.7.0, nginx 1.28.3, PostgreSQL 16.
- **Laptop:** i5-13450HX, about 24 GB RAM, RTX 3050 6 GB. Docker Desktop runs Zabbix 7.0, Loki 3.7.0, Grafana 11.6.0 and Prometheus v3.5.0. Ollama 0.40.13 serves mistral:latest. Python 3.12 (conda env `ai-devops-agent`).
- **Cloud tier T2 (Groq):** not configured, so it was skipped in all runs.

## Known findings
- **backend_memory_hog** was missed 8 of 9 times. The hog's memory goes to swap, so its RSS stays under the 30% threshold.
- **LLM-only:** 29 of 39 runs returned invalid JSON, because the output was cut off at 1024 tokens.
- **Healthy control:** sometimes flagged "high latency". The previous slow-network run was still inside the 5-minute p95 window. No action was taken.

Older files from 12 Nov and the 15:53–16:54 runs on 24 Nov are pilot and smoke tests, not used in the paper. `_invalid/` folders hold quarantined synthetic data and must not be used.
