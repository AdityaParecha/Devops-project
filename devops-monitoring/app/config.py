
import os
from dataclasses import dataclass
from pathlib import Path
from dotenv import load_dotenv

ENV_FILE = Path(__file__).resolve().parent.parent / ".env"
load_dotenv(ENV_FILE if ENV_FILE.exists() else None)


def env_bool(name: str, default: bool = False) -> bool:
    return os.getenv(name, str(default)).strip().lower() in {
        "1", "true", "yes", "on"
    }


@dataclass
class Settings:
    # Application
    app_name: str = "AI DevOps Control Center"
    check_interval: int = int(os.getenv("CHECK_INTERVAL", "15"))
    request_timeout: int = int(os.getenv("REQUEST_TIMEOUT", "10"))
    max_log_lines: int = int(os.getenv("MAX_LOG_LINES", "35"))

    # Zabbix API
    zabbix_url: str = os.getenv(
        "ZABBIX_URL",
        "http://localhost:8085/api_jsonrpc.php"
    )
    zabbix_user: str = os.getenv("ZABBIX_USER", "Admin")
    zabbix_password: str = os.getenv("ZABBIX_PASSWORD", "")

    # Loki API
    loki_url: str = os.getenv(
        "LOKI_URL",
        "http://localhost:3100"
    )

    # Grafana
    grafana_url: str = os.getenv(
        "GRAFANA_URL",
        "http://localhost:3000"
    ).rstrip("/")

    grafana_dashboard_uid: str = os.getenv(
        "GRAFANA_DASHBOARD_UID",
        ""
    )

    # Ollama - kept configured, but AI pipeline is not our
    # current integration priority.
    ollama_url: str = os.getenv(
        "OLLAMA_URL",
        "http://localhost:11434"
    ).rstrip("/")

    laya_model: str = os.getenv("LAYA_MODEL", "laya")
    ministral_model: str = os.getenv(
        "MINISTRAL_MODEL",
        "mistral:latest"
    )

    ollama_timeout: int = int(os.getenv("OLLAMA_TIMEOUT", "90"))
    laya_timeout: int = int(os.getenv("LAYA_TIMEOUT", "300"))
    explain_t0_with_llm: bool = env_bool("EXPLAIN_T0_WITH_LLM", False)
    watcher_enabled: bool = env_bool("WATCHER_ENABLED", True)
    watcher_interval_seconds: int = int(os.getenv("WATCHER_INTERVAL_SECONDS", "12"))
    auto_heal: bool = env_bool("AUTO_HEAL", False)
    slack_webhook_url: str = os.getenv("SLACK_WEBHOOK_URL", "").strip()
    discord_webhook_url: str = os.getenv("DISCORD_WEBHOOK_URL", "").strip()
    public_base_url: str = os.getenv("PUBLIC_BASE_URL", "http://127.0.0.1:8001").rstrip("/")
    agent_api_token: str = os.getenv("AGENT_API_TOKEN", "").strip()

    # SSH / Local execution mode
    local_mode: bool = env_bool("LOCAL_MODE", False)
    ssh_user: str = os.getenv("SSH_USER", "ubuntu")
    ssh_password: str = os.getenv("SSH_PASSWORD", "")
    ssh_key_file: str = os.getenv("SSH_KEY_FILE", "")

    def is_local_host(self, server_key: str) -> bool:
        host = str(self.servers.get(server_key, {}).get("ssh_host", "")).strip()
        return self.local_mode or host in {"127.0.0.1", "localhost", "::1", "100.x.x.x", ""}

    # Prometheus (shop metrics)
    prometheus_url: str = os.getenv(
        "PROMETHEUS_URL", "http://localhost:9090"
    ).rstrip("/")
    prometheus_job: str = os.getenv("PROMETHEUS_JOB", "shop")

    # Infrastructure names used inside diagnostic and remediation commands.
    # Defaults match the current AWS deployment; override per environment in .env.
    container_runtime: str = os.getenv("CONTAINER_RUNTIME", "podman").strip() or "podman"
    k8s_namespace: str = os.getenv("K8S_NAMESPACE", "aiops-shop").strip() or "aiops-shop"
    app_container: str = os.getenv("APP_CONTAINER", "devops-demo-app")
    db_container: str = os.getenv("DB_CONTAINER", "postgres")
    db_user: str = os.getenv("DB_USER", "devops")
    db_name: str = os.getenv("DB_NAME", "devops_demo")
    db_port: int = int(os.getenv("DB_PORT", "5432"))
    app_host: str = os.getenv("APP_HOST", "127.0.0.1")
    app_port: int = int(os.getenv("APP_PORT", "8000"))
    nginx_service: str = os.getenv("NGINX_SERVICE", "nginx")
    monitoring_services: str = os.getenv(
        "MONITORING_SERVICES", "zabbix-agent2 alloy"
    )

    # Tier 0 rule thresholds (overridable so the demo can tighten/loosen them).
    cpu_threshold: float = float(os.getenv("CPU_THRESHOLD", "85"))
    disk_threshold: float = float(os.getenv("DISK_THRESHOLD", "90"))
    latency_p95_threshold: float = float(
        os.getenv("LATENCY_P95_THRESHOLD", "1.0")
    )
    error_5xx_threshold: float = float(
        os.getenv("ERROR_5XX_THRESHOLD", "0.05")
    )
    runaway_cpu_threshold: float = float(
        os.getenv("RUNAWAY_CPU_THRESHOLD", "60")
    )
    runaway_mem_threshold: float = float(
        os.getenv("RUNAWAY_MEM_THRESHOLD", "30")
    )
    long_query_seconds: int = int(os.getenv("LONG_QUERY_SECONDS", "20"))
    large_tmp_mb: int = int(os.getenv("LARGE_TMP_MB", "200"))

    @property
    def app_health_url(self) -> str:
        return f"http://{self.app_host}:{self.app_port}/api/health"

    @property
    def app_base_url(self) -> str:
        return f"http://{self.app_host}:{self.app_port}"

    # Remediation policy
    automatic_remediation: bool = env_bool(
        "AUTOMATIC_REMEDIATION", False
    )
    allow_backend_restart: bool = env_bool(
        "ALLOW_BACKEND_RESTART", False
    )
    min_classifier_confidence: float = float(
        os.getenv("MIN_CLASSIFIER_CONFIDENCE", "0.70")
    )
    incident_cooldown_seconds: int = int(
        os.getenv("INCIDENT_COOLDOWN_SECONDS", "180")
    )

    # Existing VirtualBox SSH forwarded ports
    servers: dict = None

    def __post_init__(self):
        self.servers = {
            "frontend": {
                "name": "Frontend",
                "zabbix_host": os.getenv(
                    "ZABBIX_FRONTEND_HOST", "Frontend"
                ),
                "ssh_host": os.getenv(
                    "FRONTEND_SSH_HOST", "localhost"
                ),
                "ssh_port": int(os.getenv(
                    "FRONTEND_SSH_PORT", "22"
                )),
            },
            "backend": {
                "name": "Backend",
                "zabbix_host": os.getenv(
                    "ZABBIX_BACKEND_HOST", "Backend"
                ),
                "ssh_host": os.getenv(
                    "BACKEND_SSH_HOST", "localhost"
                ),
                "ssh_port": int(os.getenv(
                    "BACKEND_SSH_PORT", "22"
                )),
            },
            "database": {
                "name": "Database",
                "zabbix_host": os.getenv(
                    "ZABBIX_DATABASE_HOST", "Database"
                ),
                "ssh_host": os.getenv(
                    "DATABASE_SSH_HOST", "localhost"
                ),
                "ssh_port": int(os.getenv(
                    "DATABASE_SSH_PORT", "22"
                )),
            },
        }


settings = Settings()
