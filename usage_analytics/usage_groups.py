"""The groups every report splits usage into."""
from __future__ import annotations

from enum import Enum

from usage_analytics.model_names import is_gateway_model


class UsageGroup(str, Enum):
    CLAUDE_MAIN = "Claude main sessions"
    CLAUDE_SUB = "Claude subagents"
    GATEWAY_SUB = "Gateway subagents"
    GATEWAY_MAIN = "Gateway main sessions"


def usage_group(is_subagent: bool, model: str) -> UsageGroup:
    if is_gateway_model(model):
        return UsageGroup.GATEWAY_SUB if is_subagent else UsageGroup.GATEWAY_MAIN
    return UsageGroup.CLAUDE_SUB if is_subagent else UsageGroup.CLAUDE_MAIN
