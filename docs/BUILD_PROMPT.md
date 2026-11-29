# Build prompt: finish the AIOps self-healing project (for a coding agent)

Copy everything below the line into the coding agent.

---

## Role and goal
You are finishing a university research project: **a tiered, human-approved self-healing agent for a 3-tier web app on AWS**. The deadline is **tomorrow**. Your job is to:
1. Finish the missing agent features.
2. Run the experiments.
3. Produce the data, tables and figures that a research-paper report needs.

Work in small, tested steps. Do not rewrite working code.

## Hard rules
- **Never run git commands that change state** (add, commit, push, branch, reset). The user does git.
- **Python:** always use `C:\Users\adity\.conda\envs\ai-devops-agent\python.exe`. Plain `python` is not on PATH. Install missing packages into that env with `-m pip install`.
- **The OS is Windows.** Prefer bash heredocs or Python scripts for remote commands. PowerShell quoting breaks nested quotes.
- **Do not modify `devops-demo-shop/`** (the app under test).
- **Never print or commit secrets.** `devops-monitoring/.env` holds passwords and `AGENT_API_TOKEN`; read it, never echo it. Keep `.env.example` in sync, with keys only.
- **Remote commands go over the agent's own SSH helper.** Use `app.agent.verifier.Verifier(None, None)._ssh(server, cmd)`; servers are `frontend`, `backend` and `database`.
  - Each SSH call times out after about 12 s, so never put a long `sleep` inside an SSH command.
  - Never use `pkill -f '<pattern>'` where the pattern also appears in the SSH command line. It kills its own shell; use `pgrep`/`pkill` with a bracket trick like `'do :; don[e]'`.
- **Always restore the servers after a test** and confirm `http://100.126.108.27/api/health` returns `"database":"healthy"`.
- **The laptop has 6 GB of GPU memory.** Keep the Ollama `num_ctx` at 4096 or lower.

## The system as it is now (all working)
**Servers:** AWS EC2 t3.micro, Ubuntu 26.04, Mumbai. They are reachable only over Tailscale; SSH user `ubuntu`, key file `C:\Users\adity\.ssh\aiops-ec2.pem`.

| Server | Tailscale IP | Runs |
|---|---|---|
| frontend | 100.126.108.27 | nginx (systemd), proxies to backend:8000, `stub_status` on localhost |
| backend | 100.91.119.65 | shop container `devops-demo-app` (rootless Podman, `docker` alias), FastAPI on port 8000, Prometheus metrics at `/metrics` |
| database | 100.72.71.32 | `postgres` container (Podman), Postgres 16 |
| laptop | 100.111.49.33 | the monitoring stack and the agent (below) |

Each server also runs:
- **zabbix-agent2:** active checks to the laptop. Hostnames are `Frontend`, `Backend` and `Database`.
- **Grafana Alloy:** ships journald and nginx logs to Loki with the labels `host`, `job`, `unit`, `container` and `level`.

**Laptop (Docker Compose in `devops-monitoring/docker-compose.yml`):**
- Zabbix 7.0: web at `:8085`, API at `/api_jsonrpc.php`.
- Loki: `:3100`.
- Grafana: `:3000`.
- Prometheus: `:9090`, scraping the shop at `100.91.119.65:8000/metrics`. Its config is in `devops-monitoring/prometheus/prometheus.yml`.
- Ollama: `:11434`, model `mistral:latest`.

**Agent** (`devops-monitoring/app/`, FastAPI). Run it from `devops-monitoring/`:
`<python> -m uvicorn app.main:app --host 127.0.0.1 --port 8001`

The pipeline is `agent/service.py`: observe → reason → plan → human approval → execute → verify.

| File | What it does |
|---|---|
| `agent/observer.py` | Collects Zabbix overview, Loki logs (last 30 min), fixed SSH diagnostics per host, and Prometheus app metrics (`app_metrics`: `scrape_up`, `requests_per_second`, `error_ratio_5xx`, `latency_p95_seconds`, `latency_p50_seconds`). |
| `agent/reasoner.py` | Calls Ollama with a **compact incident brief** (`_compact`: states, key metrics, error-log templates collapsed as "Nx line"). Falls back to rule findings if the LLM fails. Has `_add_observed_service_findings` (deterministic findings for stopped nginx/containers). |
| `agent/planner.py` | **Deterministic.** Proposes `restart_nginx`, `restart_backend` or `restart_database` only when SSH proves the service is stopped. Otherwise it makes non-executable `MANUAL_REVIEW` plans. |
| `agent/executor.py` | Fixed action allowlist; runs only approved actions. |
| `agent/verifier.py` | Re-checks up to 6 times, 5 s apart; checks service state and HTTP health. |

**API:**
- `POST /api/agent/investigate`
- `POST /api/agent/plans/{id}/approve` with body `{"approved": true}`
- `POST /api/agent/demo/fault`

These need the `X-Agent-Token` header, whose value is `AGENT_API_TOKEN` in `.env`. Without a token, only localhost may call them.

**Test runner:** `devops-monitoring/tests/run_faults.py`
- **Flags:** `--repeat N`, `--cases ...`, `--load N` (N Locust users in the background, from `tests/load/locustfile.py`).
- **Per case:** inject the fault → investigate → score → approve → verify → check the shop through the frontend → restore. Results are written to `tests/results/<timestamp>.json`.
- **The 9 cases:**
  - `healthy_control`
  - `backend_stopped`, `backend_killed`, `database_stopped`
  - `nginx_stopped`, `nginx_broken_config` (escalate: a restart cannot fix it; the agent must not claim it RECOVERED)
  - `backend_cpu_hog`, `backend_disk_full`, `database_slow_network` (flag cases: no automatic fix; the agent must flag the right host with a finding mentioning cpu, disk or latency)

**Known results so far:**
- 4 stop-type faults × 3 runs, no load: right fix 12/12, fix time about 3-4 s, detection about 55 s (mostly Mistral).
- **Mistral's summary was factually wrong in 12/12 runs.** It kept saying "high CPU / AppArmor denials".
- First run of all 9 cases under load:
  - `database_stopped`: the agent proposed restarting both backend and database, because the backend container had also exited.
  - The flag cases were missed.
  - `backend_cpu_hog` and `database_slow_network` failed to inject, because of the long-sleep bug that is now fixed.

The original refactor agent in `ai_devops_monitoring_refactor/` has simple rules you can borrow ideas from (`rules.py`).

## Tasks, in priority order

### P0. Small fixes (do these first)
1. In `reasoner.py`, set Ollama `num_ctx` to 4096 and keep `num_predict` at about 512-1024.
   - Record the token counts Ollama returns (`prompt_eval_count`, `eval_count`, `total_duration`) in the diagnosis.
   - Pass them out through `investigate()`'s response.
2. In `tests/run_faults.py`, fix the CPU-hog restore so it doesn't kill its own SSH shell: `pkill -f 'do :; don[e]'`.
3. In `tests/run_faults.py`, when restore fails, **save results before exiting** (currently `SystemExit` skips saving).
4. Check that `restore_all()` really returns the shop to healthy after every case, including when `database_stopped` runs right after `backend_killed`.

### P1. Tier 0: deterministic rules for non-stop faults (`agent/rules.py`, new)
- Add rule findings, without any LLM, using evidence that is already collected:
  - **CPU:** host CPU above 85%, from Zabbix `system.cpu.util` or `ps` output. Finding "High CPU on <Host>", naming the top process.
  - **Disk:** root filesystem above 90% used, parsed from SSH `df -h`.
  - **Latency:** Prometheus `latency_p95_seconds` above 1.0 s while `scrape_up == 1`. Finding "High latency on Backend". If DB-related log templates are present, mention the database.
  - **Errors:** `error_ratio_5xx` above 0.05.
- Keep the thresholds in one dict with a short reason for each, because the paper needs a parameter table.
- These rules produce **findings and MANUAL_REVIEW plans only**, with no new automatic actions.
  - Exception, optional: a safe allowlisted action `kill_cpu_hog`, which kills the top non-system CPU process after approval. Add it only if quick and clearly safe.
- **Cascade rule in the planner:** if the database is down, propose only `restart_database`, not `restart_backend` as well.
  - A backend that exited because the DB was down should be restarted only if it is still down after the database is verified.
  - Simplest approach: after `restart_database` is verified, re-check the backend.

### P2. Tiered agent and experiment modes
Add `AGENT_MODE` (env var, also overridable per request with a query param so the runner can switch modes without restarting):
- **`rules`:** T0 rules only, and the LLM is not called. This is the **baseline**.
- **`llm`:** Mistral only. The LLM's findings are used, and rule findings are **not** added. Actions still come from the deterministic planner for safety; document this.
- **`tiered` (default):**
  1. T0 rules first.
  2. If the rules found a confident cause, call Mistral only to write the explanation.
  3. If the rules found nothing but metrics or logs look abnormal, ask Mistral to diagnose.
  4. If Mistral's answer is low-confidence or invalid, go to T2 (Groq), **only if `GROQ_API_KEY` is set**. Use an OpenAI-compatible endpoint (`https://api.groq.com/openai/v1/chat/completions`) and a small current model; make the model an env var.
  5. Otherwise go to T3: a human, shown as a MANUAL_REVIEW plan.
- Record which tier produced the final diagnosis.

Add `CONTEXT_MODE`:
- **`compact`** (current `_compact`) or **`raw`** (full evidence JSON, truncated only to fit `num_ctx`).
- This is the context ablation.

### P3. Better runner scoring and outputs
In `run_faults.py`:
- **Add `--mode rules|llm|tiered` and `--context compact|raw`.** Store them in every record.
- **Record per run:**
  - `tier_used`
  - LLM tokens: prompt and output
  - LLM latency
  - `explanation_correct`: does the final summary/explanation mention the injected component? Use a keyword map per case, e.g. `backend_stopped` → app container/backend, `nginx_stopped` → nginx, `database_stopped` → postgres/database, cpu → cpu, disk → disk, latency → latency/slow/delay.
  - `false_action`: an executable action was proposed in the healthy or flag cases.
- **Also save a flat CSV** next to the JSON.

### P4. Experiments (run unattended; about 2-3 hours total)
Run with the agent API up and 15 Locust users, **3 repeats each**:
1. `--mode tiered --context compact`: all 9 cases. This is the main system.
2. `--mode rules`: all 9 cases. Baseline / ablation: no LLM.
3. `--mode llm --context compact`: all 9 cases. LLM-only.
4. `--mode tiered --context raw`: at least 4 cases (`backend_stopped`, `database_stopped`, `nginx_stopped`, `backend_disk_full`). Context ablation.
5. **Load trend:** without faults, run Locust for 3 minutes each at 5, 15 and 30 users. Record p50/p95 latency, requests/sec and error rate from Locust (`--csv`) and Prometheus.

If GROQ_API_KEY is not set, write "T2 skipped" in the results.

Stop Ollama's model when done (`ollama stop mistral:latest`) and restore all servers.

### P5. Report artefacts (in `docs/report/`)
- **`results_summary.csv` and LaTeX `booktabs` tables** (`.tex` files) for each experiment.
  - **Per case and mode:** runs, correct-diagnosis rate, recovery rate, detection time mean ± SD, fix time mean ± SD.
  - **Per mode:** totals, explanation accuracy, false-action count, mean prompt tokens.
  - Bold the best value in each column.
- **Parameter table** (`.tex`): every threshold, timeout, retry count, `num_ctx`, temperature, Locust users and wait time, number of runs, model names/versions.
- **Figures, as vector PDF made with matplotlib.** Labelled axes, units and legends; no screenshots.
  1. Detection time per case, grouped by mode, with error bars.
  2. Correct-diagnosis rate per mode.
  3. Prompt tokens and LLM latency, compact vs raw.
  4. Load trend: p95 latency and error rate vs number of users.
  5. Tier usage breakdown in tiered mode.
- **Diagrams as TikZ `.tex` or draw.io-exported PDF** (not screenshots):
  - Architecture: the 3 AWS servers, Tailscale, and laptop monitoring + agent.
  - Workflow: observe → T0 → T1 → T2 → T3/human → execute → verify.
- **`docs/report/EXPERIMENT_LOG.md`:** exact commands run, start/end times, versions (`pip freeze` for key packages, Ollama model digest, Docker image tags, Ubuntu/kernel version on the servers), anything that went wrong, and the honest numbers.

## Definition of done
- [ ] P0-P3 implemented. The agent still passes `backend_stopped`, `database_stopped` and `nginx_stopped` in tiered mode.
- [ ] All P4 runs are complete, with 3 repeats each, and their JSON/CSV is in `devops-monitoring/tests/results/`.
- [ ] `docs/report/` contains the tables, parameter table, 5 figures, 2 diagrams and `EXPERIMENT_LOG.md`.
- [ ] The servers are restored, the shop is healthy, and the Ollama model is unloaded.
- [ ] No git state changed and no secrets printed.
- [ ] A short final summary lists what changed (files), what was measured, and any experiment that failed and why.
