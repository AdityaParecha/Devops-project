# AIOps Self-Healing Agent

A three-tier web shop on three AWS EC2 servers, monitored from a laptop, with an agent that detects faults,
explains them with a local LLM, and fixes them from a fixed allowlist after a human approves.

| Folder | What it is |
|---|---|
| `devops-demo-shop/` | The shop (FastAPI + PostgreSQL), deployed on the Backend/Database servers behind nginx on Frontend |
| `devops-monitoring/` | Monitoring stack (Zabbix, Loki, Prometheus, Grafana in Docker) and the agent + dashboard (`app/`, `frontend/`) |
| `infra/aws/` | `setup.sh` that prepares each EC2 server (frontend / backend / database role) |
| `docs/` | Project report and diagrams |

## How the agent works
1. **Observe**: fixed read-only SSH commands, Zabbix host metrics, Prometheus shop metrics, Loki logs.
2. **Reason**: deterministic rules (T0) decide; local Mistral (T1) explains; Groq (T2, optional) is the fallback; a human (T3) gets anything nobody is confident about.
3. **Plan**: one allowlisted action per detected fault (`app/agent/catalog.py` is the only place actions are defined).
4. **Approve**: nothing runs without a human click.
5. **Execute + Verify**: run the action, then re-check the fault and the shop's health.

## Run it (laptop)
```powershell
cd devops-monitoring
copy .env.example .env     # then fill in passwords, the SSH key path and the server IPs
docker compose up -d       # Zabbix, Loki, Prometheus, Grafana
C:\Users\<you>\.conda\envs\ai-devops-agent\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8001
```
Open http://127.0.0.1:8001 for the control center. Ollama must be running with `mistral:latest` pulled.

## Deploying the shop (CD)
`.github/workflows/cd.yml` deploys `devops-demo-shop` to the Backend server whenever it changes on `main`
(or from the **Run workflow** button):

1. **Test**: compile the shop, run the agent unit tests, build the image.
2. **Approve**: the `production` environment waits for a required reviewer to click *Approve*.
3. **Deploy**: the runner joins Tailscale for this job only, copies the code over SSH and runs
   `infra/aws/deploy_shop.sh` on the server: build, swap the container, health-check, **auto-rollback** if unhealthy.
4. **Verify**: request `/api/health` through nginx on the Frontend, like a real visitor.

Manual deploy without GitHub (same script):
```powershell
scp -i C:\Users\<you>\.ssh\aiops-ec2.pem -r devops-demo-shop infra\aws\deploy_shop.sh ubuntu@<BACKEND_TS_IP>:~/
ssh -i C:\Users\<you>\.ssh\aiops-ec2.pem ubuntu@<BACKEND_TS_IP> "bash ~/deploy_shop.sh ~/devops-demo-shop"
```

One-time setup for the pipeline:
- **Tailscale** → Access controls: add `"tagOwners": {"tag:ci": ["autogroup:admin"]}`.
  Then Settings → OAuth clients → generate one with **Auth Keys: write** and tag `tag:ci`.
- **GitHub** → Settings → Secrets and variables → Actions: add `TS_OAUTH_CLIENT_ID`, `TS_OAUTH_SECRET`
  and `EC2_SSH_KEY` (the full text of the `.pem` file).
- **GitHub** → Settings → Environments → New environment `production` → tick *Required reviewers* and add yourself.

## Tests
- `pytest devops-monitoring/tests/test_agent_unit.py` - offline safety and logic tests
- `tests/run_faults.py` - live fault-injection experiments against the real servers (used for the report)
