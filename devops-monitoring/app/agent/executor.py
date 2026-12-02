"""Runs one allowlisted action after explicit human approval. No free-form commands, ever."""
from typing import Any

from app.config import settings
from . import ssh
from .catalog import ACTIONS


class ExecutionRejected(RuntimeError):
    pass


class Executor:
    ACTIONS = ACTIONS

    def execute(self, action_id: str, approved: bool, target_host: str | None = None) -> dict[str, Any]:
        if approved is not True:
            raise ExecutionRejected("Explicit human approval is required.")
        if action_id not in ACTIONS:
            raise ExecutionRejected("Action is not in the fixed allowlist.")
        action = ACTIONS[action_id]
        host = settings.servers[action["server_key"]]["name"]
        if target_host and target_host != host:
            raise ExecutionRejected("Requested host does not match the allowlisted target.")
        res = ssh.run(action["server_key"], action["command"], timeout=25)
        return {"executed": res["connected"], "action_id": action_id, "host": host,
                "description": action["description"], "command": action["command"],
                "exit_code": res["exit_code"], "output": res["output"][:2000], "error": res["error"][:1200],
                "success": res["connected"] and res["exit_code"] == 0}
