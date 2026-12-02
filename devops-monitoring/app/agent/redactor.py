"""Strip secrets, emails and IP addresses from text before it is sent to a cloud LLM (Groq)."""
import re

# More specific patterns first.
_PATTERNS = [
    (re.compile(r"(?i)(postgres(?:ql)?|mysql|redis|https?)://([^:\s/@]+):([^@\s/]+)@"), r"\1://\2:[SECRET]@"),
    (re.compile(r"\beyJ[\w-]{8,}\.[\w-]{8,}\.[\w-]{8,}\b"), "[JWT]"),
    (re.compile(r"(?i)(authorization\s*[:=]\s*bearer\s+)[^\s\"',;]+"), r"\1[TOKEN]"),
    (re.compile(r"\b(?:gsk_|sk-|ghp_|github_pat_|xox[baprs]-)[\w-]{12,}\b"), "[API_KEY]"),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "[AWS_KEY]"),
    (re.compile(r"(?i)\b(password|passwd|pwd|secret|api_key|apikey|access_token|token|private_key)\b(\s*[:=]\s*)([^\s,;\"']+)"),
     r"\1\2[SECRET]"),
    (re.compile(r"\b[\w.%+-]+@[\w.-]+\.[A-Za-z]{2,}\b"), "[EMAIL]"),
    (re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b"), "[IP]"),
]


def redact_text(text: str) -> tuple[str, int]:
    """Return (redacted_text, number_of_replacements)."""
    total = 0
    for pattern, repl in _PATTERNS:
        text, n = pattern.subn(repl, text or "")
        total += n
    return text, total
