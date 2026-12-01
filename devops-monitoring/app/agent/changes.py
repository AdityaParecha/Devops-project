"""Recent Change / Git & Container Config Diff Correlation (Cleric / Bits AI style)."""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
import subprocess
from typing import Any
from app.config import settings


REPO_ROOT = Path(__file__).resolve().parent.parent.parent.parent


def _run_quick(cmd: list[str], cwd: Path | None = None, timeout: int = 4) -> str:
    try:
        proc = subprocess.run(cmd, cwd=str(cwd or REPO_ROOT), capture_output=True, text=True, timeout=timeout)
        return (proc.stdout or "").strip() if proc.returncode == 0 else ""
    except Exception:
        return ""


def collect_recent_changes(window_minutes: int = 30) -> dict[str, Any]:
    """Collect recent Git commits, uncommitted changes, container restarts, and config edits."""
    commits_raw = _run_quick(
        ["git", "log", f"--since={window_minutes} minutes ago", "--oneline", "-n", "5"]
    )
    dirty_raw = _run_quick(["git", "status", "-s"])

    # Container statuses & recent start times via configured runtime (podman/docker)
    ctr_raw = _run_quick(
        [settings.container_runtime, "ps", "-a", "--format", "{{.Names}}|{{.Status}}|{{.CreatedAt}}"],
        timeout=5,
    )
    containers = []
    for line in ctr_raw.splitlines():
        parts = line.split("|", 2)
        if len(parts) == 3:
            containers.append({"name": parts[0], "status": parts[1], "created_at": parts[2]})

    # Config file recent modifications within window_minutes
    watch_files = [
        REPO_ROOT / "devops-monitoring" / ".env",
        REPO_ROOT / "devops-monitoring" / "docker-compose.yml",
        REPO_ROOT / "devops-monitoring" / "prometheus" / "prometheus.yml",
        REPO_ROOT / "devops-demo-shop" / "docker-compose.yml",
        REPO_ROOT / "devops-demo-shop" / "app.py",
    ]
    now_ts = datetime.now(timezone.utc).timestamp()
    recent_files = []
    for f in watch_files:
        try:
            if f.exists():
                age_min = (now_ts - f.stat().st_mtime) / 60.0
                if age_min <= window_minutes:
                    recent_files.append({
                        "file": str(f.relative_to(REPO_ROOT)),
                        "modified_minutes_ago": round(age_min, 1),
                    })
        except Exception:
            continue

    return {
        "window_minutes": window_minutes,
        "git_recent_commits": [c for c in commits_raw.splitlines() if c][:5],
        "git_uncommitted_files": [d for d in dirty_raw.splitlines() if d][:12],
        "containers": containers[:12],
        "recent_config_edits": recent_files,
    }
