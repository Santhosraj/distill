"""Secret scrubbing at ingest.

Raw material routinely contains credentials pasted into chat or committed by mistake. They
must never reach a knowledge unit, a prompt, or an answer, so they are redacted before the
text is chunked. The patterns are deliberately specific -- a false positive destroys real
knowledge, so a generic high-entropy rule applies only next to a secret-like key name.
"""

from __future__ import annotations

import math
import re
from collections import Counter

_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("private-key", re.compile(
        r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", re.S)),
    ("aws-access-key", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("github-token",
     re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{60,})\b")),
    ("slack-token", re.compile(r"\bxox[abposr]-[A-Za-z0-9-]{10,}\b")),
    ("slack-webhook", re.compile(r"https://hooks\.slack\.com/services/[A-Za-z0-9/]+")),
    ("google-api-key", re.compile(r"\bAIza[0-9A-Za-z_\-]{35}\b")),
    ("openai-style-key", re.compile(r"\bsk-(?:proj-|ant-)?[A-Za-z0-9_\-]{20,}\b")),
    ("stripe-key", re.compile(r"\b(?:sk|rk)_(?:live|test)_[A-Za-z0-9]{16,}\b")),
    ("jwt", re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b")),
    ("url-credentials", re.compile(r"(?<=://)[^/\s:@]+:[^/\s@]+(?=@)")),
]

_ASSIGNMENT = re.compile(
    r"(?i)\b(password|passwd|pwd|secret|api[_-]?key|access[_-]?token|auth[_-]?token|token)"
    r"(\s*[:=]\s*)(['\"]?)([^\s'\"]{8,})\3"
)


def _entropy(s: str) -> float:
    counts = Counter(s)
    n = len(s)
    return -sum(c / n * math.log2(c / n) for c in counts.values())


def scrub(text: str) -> tuple[str, int]:
    """Return the text with secrets replaced by ``[REDACTED:<type>]`` and the count."""
    total = 0
    for name, pattern in _PATTERNS:
        text, n = pattern.subn(f"[REDACTED:{name}]", text)
        total += n

    def _assign(m: re.Match[str]) -> str:
        nonlocal total
        value = m.group(4)
        if value.startswith("[REDACTED") or _entropy(value) < 3.0:
            return m.group(0)
        total += 1
        return f"{m.group(1)}{m.group(2)}[REDACTED:secret]"

    text = _ASSIGNMENT.sub(_assign, text)
    return text, total
