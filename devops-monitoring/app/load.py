"""Realistic user-load simulator for the demo: N virtual shoppers browsing the shop through nginx.

Each virtual user behaves like the Locust shopper used in the experiments: it waits 1-5 s between
actions and browses products / recent orders / stats, sometimes placing an order (weights 10:4:2:1).
Safety limits: at most MAX_USERS users, and the load stops by itself after MAX_MINUTES.
It runs on the laptop; nothing is started on the servers.
"""
from __future__ import annotations

import random
import threading
import time

import requests

from app.config import settings

MAX_USERS = 50
MAX_MINUTES = 10
_ACTIONS = [("GET", "/api/products", 10), ("GET", "/api/orders?limit=10", 4),
            ("GET", "/api/stats", 2), ("POST", "/api/orders", 1)]
_WEIGHTS = [a[2] for a in _ACTIONS]

_lock = threading.Lock()
_state = {"users": 0, "requests": 0, "errors": 0, "started_at": None, "stop_at": None, "stop": None}
_recent: list[float] = []  # timestamps of recent requests, for a live requests/s figure


def _shopper(stop: threading.Event):
    session = requests.Session()
    base = settings.shop_url
    while not stop.is_set():
        method, path, _ = random.choices(_ACTIONS, weights=_WEIGHTS)[0]
        ok = False
        try:
            if method == "POST":
                r = session.post(base + path, json={"product_id": random.randint(1, 4), "quantity": 1}, timeout=10)
            else:
                r = session.get(base + path, timeout=10)
            ok = r.status_code < 500
        except requests.RequestException:
            pass
        with _lock:
            _state["requests"] += 1
            _state["errors"] += 0 if ok else 1
            _recent.append(time.time())
        stop.wait(random.uniform(1, 5))  # think time, like a real visitor


def _watchdog(stop: threading.Event, stop_at: float):
    stop.wait(max(0, stop_at - time.time()))
    with _lock:
        if _state["stop"] is stop:  # still the active run: time limit reached
            _stop_locked()


def _stop_locked():
    if _state["stop"]:
        _state["stop"].set()
    _state.update(users=0, stop=None, started_at=None, stop_at=None)


def set_users(users: int) -> dict:
    users = max(0, min(MAX_USERS, int(users)))
    stop = threading.Event()
    with _lock:
        _stop_locked()
        if not users:
            return {**_status_locked()}
        now = time.time()
        _state.update(users=users, stop=stop, started_at=now, stop_at=now + MAX_MINUTES * 60, requests=0, errors=0)
        stop_at = _state["stop_at"]
    threading.Thread(target=_watchdog, args=(stop, stop_at), daemon=True).start()
    for _ in range(users):
        if stop.is_set():  # replaced by a newer call while ramping up
            break
        threading.Thread(target=_shopper, args=(stop,), daemon=True).start()
        time.sleep(0.05)  # ramp up gently
    return status()


def _status_locked() -> dict:
    now = time.time()
    _recent[:] = [t for t in _recent if now - t <= 10]
    return {"users": _state["users"], "max_users": MAX_USERS, "requests": _state["requests"],
            "errors": _state["errors"], "rps": round(len(_recent) / 10, 1),
            "seconds_left": int(_state["stop_at"] - now) if _state["stop_at"] else 0}


def status() -> dict:
    with _lock:
        return _status_locked()
