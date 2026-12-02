"""After an approved action: re-run its check and the shop health check until both pass."""
import time

from . import ssh
from .catalog import CHECKS, SHOP_CHECK


class Verifier:
    def verify(self, action_id: str, attempts: int = 6, delay: float = 5.0) -> dict:
        """Services need a few seconds after a restart, so re-check before giving up."""
        if action_id not in CHECKS:
            return {"verified": False, "status": "UNKNOWN_ACTION", "attempts": 0, "checks": {}}
        result: dict = {}
        for attempt in range(1, attempts + 1):
            checks = {}
            for name, spec in (("condition_cleared", CHECKS[action_id]), ("shop_health", SHOP_CHECK)):
                res = ssh.run(spec["server_key"], ssh.bounded(spec["command"]))
                res["ok"] = res["connected"] and bool(spec["ok"](res["output"]))
                checks[name] = res
            ok = all(c["ok"] for c in checks.values())
            result = {"verified": ok, "status": "RECOVERED" if ok else "NOT_VERIFIED",
                      "attempts": attempt, "checks": checks}
            if ok:
                break
            if attempt < attempts:
                time.sleep(delay)
        return result
