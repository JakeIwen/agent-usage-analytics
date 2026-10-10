"""Characters-per-token rates used to turn measured text sizes into token estimates.

Transcripts record exact token counts per request but only character counts per piece of
content, so anything attributed to one piece of content is an estimate. These rates were
measured on this machine's transcripts on 2026-10-09 with `python3 -m usage_analytics
calibration`; rerun it when a new model family appears.

Measured then: opus-5-5 2.42, fable-5-1 2.56, fable-5 2.29, haiku-4-5 3.94,
gpt-6-astra 3.80, gpt-5.6-sol 3.88, gpt-5.6-luna 3.74.
"""
from __future__ import annotations

import re

from usage_analytics.model_names import is_gateway_model, model_family

CLAUDE_5_CHARS_PER_TOKEN = 2.4
CLAUDE_4_CHARS_PER_TOKEN = 4.0
GATEWAY_CHARS_PER_TOKEN = 3.8


def chars_per_token(model: str) -> float:
    if is_gateway_model(model):
        return GATEWAY_CHARS_PER_TOKEN
    if re.search(r"-4(-|$)", model_family(model)):
        return CLAUDE_4_CHARS_PER_TOKEN
    return CLAUDE_5_CHARS_PER_TOKEN
