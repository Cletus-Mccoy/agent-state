"""Secret scan. Reports rule name and line number, never the matched value."""
from __future__ import annotations

import re
from dataclasses import dataclass

# (name, pattern, skip_placeholders). Provider-format rules are precise, so a hit always counts.
# The generic rules (sk- keys, bearer tokens, key = value) skip a match whose VALUE (group "v") is an
# obvious placeholder: documentation is full of `API_KEY=your-key-here` and `sk-xxxxxxxx`. The key
# name is never consulted, so `MY_API_KEY=<real value>` still counts.
RULES: list[tuple[str, re.Pattern[str], bool]] = [
    ("private-key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"), False),
    ("aws-access-key", re.compile(r"\bAKIA[0-9A-Z]{16}\b"), False),
    ("github-token", re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{30,}\b|\bgithub_pat_[A-Za-z0-9_]{40,}\b"), False),
    ("slack-token", re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}\b"), False),
    ("api-key-sk", re.compile(r"\b(?P<v>sk-[A-Za-z0-9_-]{20,})\b"), True),
    ("jwt", re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b"), False),
    ("bearer-token", re.compile(r"(?i)\bbearer\s+(?P<v>[A-Za-z0-9._~+/=-]{24,})"), True),
    (
        "secret-assignment",
        # The key must END in the secret word: `tokenizer = ...` is not a token.
        re.compile(
            r"(?i)\b[\w.-]*(?:api[_-]?key|secret|token|passw(?:or)?d|credential)(?![A-Za-z])[\w.-]*\s*[:=]\s*['\"]?(?P<v>[A-Za-z0-9_\-/+=]{16,})"
        ),
        True,
    ),
]

# Markers that make a matched value a placeholder rather than a credential. Deliberately narrow:
# words like "test" or "foo" are not here, because a real key can contain them.
PLACEHOLDER = re.compile(
    r"(?i)^(?:your|my)[_-]|x{4,}|placeholder|example|changeme|change[_-]me|replace[_-]?me|redacted|dummy"
    r"|(?:token|key|secret)[_-]?here"
)


def _real(rx: re.Pattern[str], line: str, skip_placeholders: bool) -> bool:
    for m in rx.finditer(line):
        value = m.groupdict().get("v")
        if not (skip_placeholders and value and PLACEHOLDER.search(value)):
            return True
    return False


@dataclass(frozen=True)
class Finding:
    rule: str
    line: int


def scan_text(text: str) -> list[Finding]:
    findings: list[Finding] = []
    for lineno, line in enumerate(text.splitlines(), start=1):
        for name, rx, skip_placeholders in RULES:
            if _real(rx, line, skip_placeholders):
                findings.append(Finding(name, lineno))
                break
    return findings


def is_binary(data: bytes) -> bool:
    return b"\x00" in data[:8192]
