"""Gemini API English-to-JSON rule compiler (Phase 7 implements full compiler)."""

from __future__ import annotations

import os
from typing import Any


class CompilationError(Exception):
    """Raised when a ruleset cannot be compiled into valid rule ASTs."""


class RuleCompiler:
    """Compiles spoken English rules via Gemini API configured from env vars."""

    def __init__(self) -> None:
        self.api_key = os.getenv("GEMINI_API_KEY", "")
        self.model = os.getenv("GEMINI_MODEL", "gemini-2.5-flash")
        self.fallback_api_key = os.getenv("GEMINI_FALLBACK_API_KEY", "")
        self.fallback_model = os.getenv("GEMINI_FALLBACK_MODEL", "")

    async def compile_ruleset(self, ruleset: dict[str, Any]) -> dict[str, Any]:
        """Phase 1 stub returning empty compiled rules."""
        return {
            "version": ruleset.get("version", ""),
            "default": ruleset.get("default", {"decision": "APPROVE", "reason": "NONE"}),
            "rules": [],
        }
