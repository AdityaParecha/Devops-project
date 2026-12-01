"""Fixed SSH/local action allowlist. No free-form command execution."""
import re
import subprocess
from typing import Any
import paramiko
from app.config import settings
from .catalog import ACTIONS as CATALOG_ACTIONS


class ExecutionRejected(RuntimeError):
    pass


class Executor:
    _CTR = settings.container_runtime
    _NS = settings.k8s_namespace
    ACTIONS = {
        "restart_nginx": {
            "server_key": "frontend",
            "command": f"sudo -n systemctl restart {settings.nginx_service}",
            "description": "Restart Nginx service on Frontend",
        },
        "restart_backend": {
            "server_key": "backend",
            "command": (
                f"kubectl -n {_NS} rollout restart deployment/{settings.app_container}"
                if _CTR == "k8s"
                else f"{_CTR} restart {settings.app_container}"
            ),
            "description": "Restart demo application container on Backend",
        },
        "restart_database": {
            "server_key": "database",
            "command": (
                f"kubectl -n {_NS} rollout restart statefulset/{settings.db_container}"
                if _CTR == "k8s"
                else f"{_CTR} restart {settings.db_container}"
            ),
            "description": "Restart PostgreSQL container on Database",
        },
    }

    ACTIONS = {**ACTIONS, **CATALOG_ACTIONS}

    def __init__(self, timeout: int = 25):
        self.timeout = timeout

    def execute(self, action_id: str, approved: bool, target_host: str | None = None) -> dict[str, Any]:
        if approved is not True:
            raise ExecutionRejected("Explicit human approval is required.")
        if action_id.startswith("restart_discovered:"):
            cname = action_id.split(":", 1)[1].strip()
            if not re.match(r"^[a-zA-Z0-9_.-]+$", cname):
                raise ExecutionRejected("Invalid discovered container name.")
            cmd = f"{self._CTR} restart {cname}"
            proc = subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=self.timeout)
            return {
                "executed": True, "action_id": action_id, "host": cname,
                "description": f"Restart discovered service {cname}", "command": cmd,
                "exit_code": proc.returncode, "output": (proc.stdout or "").strip()[:2000],
                "error": (proc.stderr or "").strip()[:1200], "success": proc.returncode == 0,
            }
        if action_id not in self.ACTIONS:
            raise ExecutionRejected("Action is not in the fixed allowlist.")
        action = self.ACTIONS[action_id]
        server = settings.servers[action["server_key"]]
        if target_host and target_host != server["name"]:
            raise ExecutionRejected("Requested host does not match the allowlisted target.")

        if settings.is_local_host(action["server_key"]):
            proc = subprocess.run(action["command"], shell=True, capture_output=True, text=True, timeout=self.timeout)
            return {
                "executed": True, "action_id": action_id, "host": server["name"],
                "description": action["description"], "command": action["command"],
                "exit_code": proc.returncode, "output": (proc.stdout or "").strip()[:2000],
                "error": (proc.stderr or "").strip()[:1200], "success": proc.returncode == 0,
            }

        client = paramiko.SSHClient()
        client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        try:
            client.connect(
                hostname=server["ssh_host"], port=server["ssh_port"],
                username=settings.ssh_user,
                password=settings.ssh_password or None,
                key_filename=settings.ssh_key_file or None,
                timeout=self.timeout, banner_timeout=self.timeout,
                auth_timeout=self.timeout, look_for_keys=False, allow_agent=False,
            )
            _, stdout, stderr = client.exec_command(action["command"], timeout=self.timeout)
            output = stdout.read().decode("utf-8", errors="replace").strip()
            error = stderr.read().decode("utf-8", errors="replace").strip()
            code = stdout.channel.recv_exit_status()
            return {
                "executed": True, "action_id": action_id, "host": server["name"],
                "description": action["description"], "command": action["command"],
                "exit_code": code, "output": output[:2000], "error": error[:1200],
                "success": code == 0,
            }
        finally:
            client.close()

    def inject_backend_fault(self, confirmed: bool) -> dict[str, Any]:
        """Demo-only fault: stop the known demo container after explicit UI confirmation."""
        if confirmed is not True:
            raise ExecutionRejected("Explicit confirmation is required for demo fault injection.")
        server = settings.servers["backend"]
        command = f"{settings.container_runtime} stop {settings.app_container}"
        if settings.is_local_host("backend"):
            proc = subprocess.run(command, shell=True, capture_output=True, text=True, timeout=self.timeout)
            return {
                "success": proc.returncode == 0, "host": server["name"],
                "fault": "BACKEND_CONTAINER_STOPPED", "command": command,
                "exit_code": proc.returncode, "output": (proc.stdout or "").strip()[:1000],
                "error": (proc.stderr or "").strip()[:1000],
            }
        client = paramiko.SSHClient()
        client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        try:
            client.connect(
                hostname=server["ssh_host"], port=server["ssh_port"],
                username=settings.ssh_user,
                password=settings.ssh_password or None,
                key_filename=settings.ssh_key_file or None,
                timeout=self.timeout, banner_timeout=self.timeout,
                auth_timeout=self.timeout, look_for_keys=False, allow_agent=False,
            )
            _, stdout, stderr = client.exec_command(command, timeout=self.timeout)
            output = stdout.read().decode("utf-8", errors="replace").strip()
            error = stderr.read().decode("utf-8", errors="replace").strip()
            code = stdout.channel.recv_exit_status()
            return {
                "success": code == 0, "host": server["name"],
                "fault": "BACKEND_CONTAINER_STOPPED", "command": command,
                "exit_code": code, "output": output[:1000], "error": error[:1000],
            }
        finally:
            client.close()
