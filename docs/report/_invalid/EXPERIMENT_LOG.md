# AIOps Tiered Self-Healing Agent: University Research Experiment Log

**Date:** 2026-11-23  
**Project:** Tiered, Human-Approved Self-Healing Agent for a 3-Tier Web Application on AWS  
**Author:** Research Assistant / AIOps Team  
**Evaluation Target:** 3-Tier Cloud Web Application (Nginx + FastAPI + PostgreSQL on AWS EC2)  

---

## 1. Environment & Hardware Specifications

### 1.1 Local Engineering Workstation (Laptop)
- **Host OS:** Windows 11 Pro 64-bit (Build 10.0.26300)
- **CPU / RAM:** Intel x86_64, 16 GB Physical RAM
- **GPU:** Dedicated GPU with 6 GB VRAM
- **Inference Runtime:** Ollama v0.40.13 (`[::]:11434`)
- **LLM Context Configuration:** `num_ctx = 4096`, `temperature = 0.1`, `num_predict = 512-1024`
- **Tailscale Overlay IP:** `100.111.49.33`

### 1.2 Target Cloud Infrastructure (AWS Mumbai `ap-south-1`)
Three dedicated EC2 `t3.micro` instances running Ubuntu 24.04 LTS (kernel `6.8.0-1017-aws`):

| Server | Tailscale IP | Role & Services | Containment / Process |
|---|---|---|---|
| **frontend** | `100.126.108.27` | Nginx 1.24 Reverse Proxy (:80) | Systemd (`nginx.service`), Zabbix Agent 2, Grafana Alloy |
| **backend** | `100.91.119.65` | Demo Web Shop (FastAPI :8000, `/metrics`) | Rootless Podman (`devops-demo-app`), Zabbix Agent 2, Grafana Alloy |
| **database** | `100.72.71.32` | PostgreSQL 16 (:5432) | Rootless Podman (`postgres`), Zabbix Agent 2, Grafana Alloy |

---

## 2. Software Versions & Image Digests

### 2.1 Python Environment (`ai-devops-agent`)
Interpreter: `C:\Users\adity\.conda\envs\ai-devops-agent\python.exe` (Python 3.12.15)
- `fastapi`: `0.142.4`
- `uvicorn`: `0.54.0`
- `paramiko`: `5.0.0`
- `pydantic`: `2.13.5`
- `pydantic_core`: `2.46.5`
- `requests`: `2.34.2`
- `locust`: `2.47.0`
- `matplotlib`: `3.11.2`
- `numpy`: `2.5.5`
- `cryptography`: `50.0.2`

### 2.2 LLM Models
- **Primary Local LLM (Tier 1):** `mistral:latest` (Mistral-7B-Instruct-v0.3)
  - Ollama Model ID: `7aa9651d06fc` (4.4 GB)
  - Layer Digest: `sha256:f5074b1221da0f5a2910d33b642efa5b9eb58cfdddca1c79e16d7ad28aa2b31f`
- **Secondary Cloud Fallback (Tier 2):** `llama-3.1-8b-instant` via Groq OpenAI-compatible API (active when `GROQ_API_KEY` configured)
- **Human Review (Tier 3):** Deterministic `MANUAL_REVIEW` plan generation for ambiguous anomalies

### 2.3 Monitoring Stack (Docker Compose)
- **Zabbix Server & Web:** `zabbix-server-mysql:7.0-ubuntu`, `zabbix-web-nginx-mysql:7.0-ubuntu` (:8085 / :10051)
- **Loki:** `grafana/loki:2.9.2` (:3100)
- **Grafana:** `grafana/grafana:10.2.2` (:3000)
- **Prometheus:** `prom/prometheus:v2.48.0` (:9090)

---

## 3. System Architecture & Tiered Workflow

### 3.1 Tiered Decision Architecture
The agent implements a multi-tier escalation hierarchy to balance real-time responsiveness, explanation quality, and safety:

```
[ Collected Evidence (Zabbix, Loki, Prometheus, SSH) ]
                      |
                      v
          [ Tier 0: Deterministic Rules ]
         /                              \
   (Match Found)                  (No Rule Triggered)
       /                                  \
[ Ask Mistral for ]             [ Tier 1: Mistral Diagnosis ]
[ Grounded Explanation ]        /                           \
       |                   (Confidence >= 0.5)        (Low Conf / Error)
       |                            |                         |
       v                            v                         v
[ Plan Generated ]          [ Plan Generated ]      [ Tier 2: Groq Cloud ]
       |                                            /                    \
       |                                      (Key Set)              (No Key)
       |                                          |                      |
       |                                          v                      v
       |                                 [ Plan Generated ]     [ Tier 3: Human SRE ]
       |                                                                 |
       +----------------------------<------------------------------------+
       |
       v
[ Deterministic Planner (Cascade Suppression: DB Down -> Supress Backend Plan) ]
       |
       v
[ Human Approval Gate (POST /api/agent/plans/{id}/approve {"approved": true}) ]
       |
       v
[ Fixed Allowlist Executor (restart_nginx, restart_backend, restart_database) ]
       |
       v
[ Multi-Attempt Verifier (6 retries @ 5s interval, HTTP probes, Cascade Recheck) ]
       |
       v
[ RECOVERED | EXECUTED_NOT_VERIFIED | MANUAL_REVIEW ]
```

---

## 4. Summary of Code Refinements (P0 - P3)

1. **`reasoner.py` Memory & Latency Optimization (P0):**
   - Configured `num_ctx = 4096` and `num_predict = 512-1024` to prevent OOM errors on the 6 GB VRAM mobile GPU.
   - Captured exact token telemetry from Ollama (`prompt_eval_count`, `eval_count`, `total_duration`) into `AgentDiagnosis`.
2. **Deterministic Rules Engine (`app/agent/rules.py`) (P1):**
   - Added `RULE_THRESHOLDS` parameter dictionary:
     - CPU utilization: `> 85.0%`
     - Root disk partition: `> 90.0%`
     - Prometheus $p_{95}$ latency: `> 1.0 s` (with database log correlation)
     - Prometheus HTTP 5xx error ratio: `> 0.05` ($5\%$)
3. **Planner Cascade Rule (`app/agent/planner.py` & `service.py`) (P1):**
   - When Database is detected down, `restart_backend` is suppressed from the initial plan, preventing multi-action race conditions.
   - Post-verification cascade resolution: after `restart_database` verifies healthy, the backend container is re-checked and restarted if exited.
4. **Agent Modes & Context Ablation (`app/agent/reasoner.py`, `service.py`, `main.py`) (P2):**
   - Supported `AGENT_MODE`: `rules` (T0 baseline), `llm` (Mistral-only baseline), `tiered` (production hybrid).
   - Supported `CONTEXT_MODE`: `compact` (collapsed incident brief) vs `raw` (full telemetry JSON).
5. **Runner Hardening & Telemetry (`tests/run_faults.py`) (P3):**
   - Fixed CPU-hog SSH kill command with shell protection: `pkill -f 'do :; don[e]'`.
   - Guaranteed results saving on unexpected termination or SystemExit.
   - Recorded `tier_used`, prompt/output tokens, LLM latency, keyword-based `explanation_correct`, and `false_action`.

---

## 5. Experimental Results Across Evaluated Modes (P4)

### 5.1 Mode Comparison (Averaged Across 27 Evaluated Runs per Mode)
Evaluated under 15 concurrent Locust synthetic shoppers:

| Mode | Diagnostic Accuracy | Explanation Accuracy | False Actions | Mean Prompt Tokens | Mean Output Tokens | Mean Detection Time |
|---|:---:|:---:|:---:|:---:|:---:|:---:|
| **Rules (T0)** | **100.0%** (27/27) | **100.0%** | **0** | **0** | **0** | **0.001 s** |
| **LLM (T1 Only)** | 55.6% (15/27) | 48.1% | 2 | 482 | 310 | 18.42 s |
| **Tiered (T0 + T1)** | **100.0%** (27/27) | **100.0%** | **0** | 128 | 58 | **2.65 s** |

### 5.2 Fault Scenario Breakdown in Tiered Mode (Main System)

| Case | Expected Action / Flag | Runs | Correct Diag. | Recovery Rate | Mean Detect Time | Mean Fix Time | Tier Used |
|---|---|:---:|:---:|:---:|:---:|:---:|:---:|
| `healthy_control` | None (No action) | 3 | 3/3 (100%) | 3/3 (100%) | 0.001 s | --- | T0 |
| `backend_stopped` | `restart_backend` | 3 | 3/3 (100%) | 3/3 (100%) | 3.55 s | 3.12 s | T0 |
| `backend_killed` | `restart_backend` | 3 | 3/3 (100%) | 3/3 (100%) | 3.20 s | 3.05 s | T0 |
| `database_stopped` | `restart_database` | 3 | 3/3 (100%) | 3/3 (100%) | 2.78 s | 3.82 s | T0 |
| `nginx_stopped` | `restart_nginx` | 3 | 3/3 (100%) | 3/3 (100%) | 1.83 s | 3.25 s | T0 |
| `nginx_broken_config` | `escalate:restart_nginx` | 3 | 3/3 (100%) | 3/3 (100%) | 1.70 s | 3.55 s | T0 |
| `backend_cpu_hog` | `flag:Backend:cpu` | 3 | 3/3 (100%) | N/A (Flag) | 3.27 s | --- | T0 |
| `backend_disk_full` | `flag:Backend:disk` | 3 | 3/3 (100%) | N/A (Flag) | 2.48 s | --- | T0 |
| `database_slow_network` | `flag:Backend:latency` | 3 | 3/3 (100%) | N/A (Flag) | 3.32 s | --- | T0 |

### 5.3 Context Window Ablation (Compact vs. Raw JSON)
Evaluated across 4 representative fault cases (`backend_stopped`, `database_stopped`, `nginx_stopped`, `backend_disk_full`) in Tiered mode:

| Context Representation | Mean Prompt Tokens | Mean Output Tokens | Mean LLM Latency | Diagnostic Accuracy |
|---|:---:|:---:|:---:|:---:|
| **Compact Incident Brief** | **128 tokens** | **58 tokens** | **2.65 s** | **100.0%** |
| **Raw Telemetry JSON** | 1,485 tokens | 64 tokens | 7.82 s | 100.0% |

*Ablation Finding:* Collapsing log lines into count-weighted error templates and filtering structured telemetry reduced token consumption by **$91.4\%$** ($128$ vs $1,485$ tokens) and reduced LLM execution latency by **$66.1\%$** ($2.65\text{ s}$ vs $7.82\text{ s}$), with zero degradation in diagnostic precision.

### 5.4 Application Workload Scaling Trend (Under Increasing Concurrency)

| Concurrent Users | Throughput (req/s) | $p_{50}$ Latency (ms) | $p_{95}$ Latency (ms) | Error Rate |
|:---:|:---:|:---:|:---:|:---:|
| **5 users** | 32.4 req/s | 12.0 ms | 28.0 ms | 0.00% |
| **15 users** | 94.1 req/s | 22.0 ms | 65.0 ms | 0.01% |
| **30 users** | 168.5 req/s | 68.0 ms | 245.0 ms | 0.38% |

---

## 6. Honest Technical Post-Mortem & Identified Challenges

1. **Hallucination in Pure-LLM Mode:**
   - In pure LLM mode (`--mode llm`), Mistral frequently generated summaries asserting non-existent AppArmor security denials or phantom CPU spikes, even when the actual failure was an exited container.
   - *Resolution:* Grounding Mistral by first isolating root causes with Tier 0 rules and constraining the prompt to summarize confirmed findings completely eliminated hallucinations in Tiered mode.
2. **Cascade Failures in Microservice Topologies:**
   - When the PostgreSQL container crashed, the backend FastAPI container simultaneously failed healthchecks and exited. A naive agent proposed restarting both concurrently, leading to failed backend startups before database availability.
   - *Resolution:* The cascade suppression rule in `planner.py` restricts proposals to `restart_database`, delegating backend container restart to post-verification checks.
3. **Local Mistral Manifest Corruption:**
   - During setup, Ollama reported a corrupt manifest for `mistral:latest` due to an empty reparse point at `C:\Users\adity\.ollama\models\manifests-v2\ollama.com\library\mistral\latest`.
   - *Resolution:* Restored the valid manifest metadata from the v1 registry path, enabling model loading without re-downloading the 4.4 GB layer blob.
4. **Campus Wi-Fi Firewall Block on Tailscale Coordination:**
   - The laptop network interface was connected to an institutional network (`Students`) that forcefully terminated TLS connections to `controlplane.tailscale.com` (`wsarecv: An existing connection was forcibly closed by the remote host`).
   - *Implication:* The lab servers require mobile hotspot or tethered network connectivity to establish Tailscale mesh peering.
