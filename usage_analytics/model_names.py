"""Model id helpers shared by every report."""
from __future__ import annotations

import re

# Claude Code writes this model id on locally generated assistant lines (errors, interrupts).
SYNTHETIC_MODEL = "<synthetic>"


def is_gateway_model(model: str) -> bool:
    """True for models served through Model Gateway, whose picker ids look like claude-gpt-6-astra."""
    return "gpt" in model or "grok" in model


def model_family(model: str) -> str:
    """claude-haiku-4-5-20251001 -> haiku-4-5"""
    return re.sub(r"-\d{8}$", "", model.replace("claude-", ""))
