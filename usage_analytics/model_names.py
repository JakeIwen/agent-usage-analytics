"""Model id helpers shared by every report."""
from __future__ import annotations

import re

# Claude Code writes this model id on locally generated assistant lines (errors, interrupts).
SYNTHETIC_MODEL = "<synthetic>"


def is_gateway_model(model: str) -> bool:
    """Identify models served through a gateway from the model names in these logs."""
    return "gpt" in model or "grok" in model


def model_family(model: str) -> str:
    """claude-haiku-4-5-20251001 -> haiku-4-5"""
    return re.sub(r"-\d{8}$", "", model.replace("claude-", ""))
