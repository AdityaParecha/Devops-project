"""PII & Secret Redaction Layer (SOC2 / GDPR compliance) for Cloud LLM & Webhook egress."""
from __future__ import annotations

import re
from typing import Any

# Order matters: more specific secret/JWT/DSN patterns run before generic IP/email patterns.
_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    # Database / URL credentials: postgresql://user:pass@host
    (re.compile(r"(?i)(postgres(?:ql)?|mysql|redis|amqp|mongodb(?:\+srv)?|https?)://([^:\s/@]+):([^@\s/]+)@"), r"\1://\2:[REDACTED_SECRET]@"),
    # JWT tokens
    (re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b"), "[REDACTED_JWT]"),
    # Bearer / Authorization headers
    (re.compile(r"(?i)(authorization\s*[:=]\s*bearer\s+)[^\s\"',;]+"), r"\1[REDACTED_TOKEN]"),
    # Common API key prefixes (Groq gsk_, OpenAI sk-, GitHub ghp_/github_pat_, AWS AKIA)
    (re.compile(r"\b(?:gsk_|sk-|ghp_|github_pat_|xox[baprs]-)[A-Za-z0-9_-]{12,}\b"), "[REDACTED_API_KEY]"),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "[REDACTED_AWS_KEY]"),
    # Key=value secrets (password, passwd, secret, token, api_key, private_key)
    (re.compile(r"(?i)\b(password|passwd|pwd|secret|api_key|apikey|access_token|auth_token|token|private_key)\b(\s*[:=]\s*)([^\s,;\"']+)"), r"\1\2[REDACTED_SECRET]"),
    # Email addresses
    (re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"), "[REDACTED_EMAIL]"),
    # IPv4 addresses
    (re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b"), "[REDACTED_IP]"),
]


def redact_text(text: str) -> tuple[str, int]:
    """Scrub secrets, tokens, JWTs, emails, and IP addresses from text.
    Returns (redacted_text, replacement_count).
    """
    if not text:
        return text, 0
    total = 0
    out = text
    for pattern, repl in _PATTERNS:
        out, n = pattern.subn(repl, out)
        total += n
    return out, total


def redact_payload(data: Any) -> tuple[Any, int]:
    """Recursively redact strings inside dicts/lists without mutating input."""
    if isinstance(data, str):
        return redact_text(data)
    if isinstance(data, list):
        total = 0
        items = []
        for item in data:
            r_item, n = redact_payload(item)
            items.append(r_item)
            total += n
        return items, total
    if isinstance(data, dict):
        total = 0
        out = {}
        for k, v in data.items():
            r_v, n = redact_payload(v)
            out[k] = r_v
            total += n
        return out, total
    return data, 0
