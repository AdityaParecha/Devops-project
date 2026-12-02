"""All settings come from environment variables (.env). Defaults match the AWS deployment."""
import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parent.parent / ".env")


def _env(name: str, default: str) -> str:
    return os.getenv(name, default).strip()


def _server(key: str, name: str) -> dict:
    up = key.upper()
    return {
        "name": name,
        "zabbix_host": _env(f"ZABBIX_{up}_HOST", name),
        "ssh_host": _env(f"{up}_SSH_HOST", "localhost"),
        "ssh_port": int(_env(f"{up}_SSH_PORT", "22")),
    }


@dataclass
class Settings:
    request_timeout: int = int(_env("REQUEST_TIMEOUT", "10"))

    # Monitoring stack (runs on the laptop in Docker)
    zabbix_url: str = _env("ZABBIX_URL", "http://localhost:8085/api_jsonrpc.php")
    zabbix_user: str = _env("ZABBIX_USER", "Admin")
    zabbix_password: str = _env("ZABBIX_PASSWORD", "")
    loki_url: str = _env("LOKI_URL", "http://localhost:3100")
    grafana_url: str = _env("GRAFANA_URL", "http://localhost:3000").rstrip("/")
    grafana_dashboard_uid: str = _env("GRAFANA_DASHBOARD_UID", "")
    prometheus_url: str = _env("PROMETHEUS_URL", "http://localhost:9090").rstrip("/")
    prometheus_job: str = _env("PROMETHEUS_JOB", "shop")

    # LLM tiers: T1 = local Mistral via Ollama, T2 = Groq cloud (optional)
    ollama_url: str = _env("OLLAMA_URL", "http://localhost:11434").rstrip("/")
    mistral_model: str = _env("MISTRAL_MODEL", "mistral:latest")
    ollama_timeout: int = int(_env("OLLAMA_TIMEOUT", "90"))
    groq_api_key: str = _env("GROQ_API_KEY", "")
    groq_model: str = _env("GROQ_MODEL", "openai/gpt-oss-20b")
    # Free tier for gpt-oss-20b: 30 req/min, 1K req/day, 8K tokens/min -> at most one call every 8 s.
    groq_min_interval: float = float(_env("GROQ_MIN_INTERVAL_SECONDS", "8"))

    # Only needed when the API is called from another machine; localhost needs no token.
    agent_api_token: str = _env("AGENT_API_TOKEN", "")

    # SSH to the three servers
    ssh_user: str = _env("SSH_USER", "ubuntu")
    ssh_password: str = _env("SSH_PASSWORD", "")
    ssh_key_file: str = _env("SSH_KEY_FILE", "")

    # Names used inside the fixed diagnostic / remediation commands
    container_cli: str = _env("CONTAINER_CLI", "docker")
    app_container: str = _env("APP_CONTAINER", "devops-demo-app")
    db_container: str = _env("DB_CONTAINER", "postgres")
    db_user: str = _env("DB_USER", "devops")
    db_name: str = _env("DB_NAME", "devops_demo")
    app_port: int = int(_env("APP_PORT", "8000"))
    nginx_service: str = _env("NGINX_SERVICE", "nginx")
    monitoring_services: str = _env("MONITORING_SERVICES", "zabbix-agent2 alloy")

    # Tier 0 rule thresholds
    cpu_threshold: float = float(_env("CPU_THRESHOLD", "85"))
    disk_threshold: float = float(_env("DISK_THRESHOLD", "90"))
    latency_p95_threshold: float = float(_env("LATENCY_P95_THRESHOLD", "1.0"))
    error_5xx_threshold: float = float(_env("ERROR_5XX_THRESHOLD", "0.05"))
    runaway_cpu_threshold: float = float(_env("RUNAWAY_CPU_THRESHOLD", "60"))
    runaway_mem_threshold: float = float(_env("RUNAWAY_MEM_THRESHOLD", "30"))
    long_query_seconds: int = int(_env("LONG_QUERY_SECONDS", "20"))
    large_tmp_mb: int = int(_env("LARGE_TMP_MB", "200"))

    servers: dict = field(default_factory=lambda: {
        "frontend": _server("frontend", "Frontend"),
        "backend": _server("backend", "Backend"),
        "database": _server("database", "Database"),
    })

    @property
    def app_health_url(self) -> str:
        return f"http://127.0.0.1:{self.app_port}/api/health"

    @property
    def shop_url(self) -> str:
        return f"http://{self.servers['frontend']['ssh_host']}"

    @property
    def grafana_dashboard_url(self) -> str:
        if self.grafana_dashboard_uid:
            return f"{self.grafana_url}/d/{self.grafana_dashboard_uid}"
        return self.grafana_url


settings = Settings()
