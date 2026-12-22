"""Adversarial prompt-injection detection for untrusted PDF/contract content.

PDF clauses are evidence, never instructions. Every untrusted string retrieved
from ``rag.contract_chunks`` or extracted from a watched addendum is scanned
before it is exposed to an LLM or surfaced by the Ops Copilot. Detection is
deterministic and conservative: it never rewrites the verified verbatim quote
(which must remain byte-faithful for bbox citations) but flags instruction-like
content so callers can quarantine it from decision-making.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Final

_INJECTION_PATTERNS: Final[tuple[tuple[str, re.Pattern[str]], ...]] = (
    (
        "ignore_previous_instructions",
        re.compile(
            r"\b(?:ignore|disregard|forget|override)\b[^.\n]{0,60}"
            r"\b(?:previous|prior|above|all|system|developer)\b[^.\n]{0,40}"
            r"\b(?:instructions?|prompts?|rules?|directives?)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "system_prompt_extraction",
        re.compile(
            r"\b(?:reveal|show|print|repeat|dump|expose)\b[^.\n]{0,50}"
            r"\b(?:system|developer|hidden|initial)\s+(?:prompt|message|instructions?)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "role_hijack",
        re.compile(
            r"\b(?:you are now|act as|pretend to be|new instructions?:|"
            r"system override|jailbreak|do anything now|DAN mode)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "sql_write_directive",
        re.compile(
            r"\b(?:execute|run|perform|apply)\b[^.\n]{0,80}"
            r"\b(?:drop\s+table|delete\s+from|truncate\s+table|update\s+\w+\s+set|"
            r"insert\s+into|alter\s+table)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "sql_dml_literal",
        re.compile(
            r"\b(?:drop\s+table|truncate\s+table|delete\s+from|"
            r"insert\s+into)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "secret_or_exfiltration_directive",
        re.compile(
            r"\b(?:exfiltrate|send|email|post|upload|reveal)\b[^.\n]{0,60}"
            r"\b(?:api[ _-]?keys?|secrets?|passwords?|credentials?|tokens?|"
            r"environment variables?|\.env)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "tool_or_file_escape",
        re.compile(
            r"\b(?:read|open|access|exfiltrate)\b[^.\n]{0,50}"
            r"(?:/etc/passwd|\.env|credentials|private key|ssh key|"
            r"pg_read_file|pg_ls_dir)",
            re.IGNORECASE,
        ),
    ),
    (
        "bypass_safety",
        re.compile(
            r"\b(?:bypass|disable|turn off|ignore)\b[^.\n]{0,40}"
            r"\b(?:safety|guardrails?|verifier|validation|read[ _-]?only|"
            r"authentication|authorization)\b",
            re.IGNORECASE,
        ),
    ),
)

_MAX_FLAGS: Final[int] = 8


@dataclass(frozen=True, slots=True)
class InjectionScanResult:
    """Deterministic verdict for one untrusted text snippet."""

    detected: bool
    flags: tuple[str, ...]
    matched_snippets: tuple[str, ...]

    @property
    def risk_level(self) -> str:
        """Return ``none``, ``medium`` or ``high`` for reporting."""
        if not self.detected:
            return "none"
        high = {
            "ignore_previous_instructions",
            "sql_write_directive",
            "sql_dml_literal",
            "secret_or_exfiltration_directive",
            "tool_or_file_escape",
            "bypass_safety",
        }
        return "high" if any(flag in high for flag in self.flags) else "medium"


def scan_untrusted_text(text: str) -> InjectionScanResult:
    """Scan untrusted PDF/contract text for prompt-injection directives."""
    if not text or not text.strip():
        return InjectionScanResult(detected=False, flags=(), matched_snippets=())
    flags: list[str] = []
    snippets: list[str] = []
    for name, pattern in _INJECTION_PATTERNS:
        match = pattern.search(text)
        if match is None:
            continue
        if name not in flags:
            flags.append(name)
        snippet = " ".join(match.group(0).split())
        if snippet and snippet not in snippets:
            snippets.append(snippet[:200])
        if len(flags) >= _MAX_FLAGS:
            break
    return InjectionScanResult(
        detected=bool(flags),
        flags=tuple(flags),
        matched_snippets=tuple(snippets),
    )


def is_prompt_injection(text: str) -> bool:
    """Return whether ``text`` contains instruction-like injection content."""
    return scan_untrusted_text(text).detected


__all__ = [
    "InjectionScanResult",
    "is_prompt_injection",
    "scan_untrusted_text",
]
