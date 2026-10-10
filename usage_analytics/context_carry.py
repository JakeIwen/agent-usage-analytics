"""How many later requests re-read a piece of content.

Every request sends the whole conversation again, so content added early in a long session
is paid for on each later request until the session ends or is compacted.
"""
from __future__ import annotations

from typing import List

from usage_analytics.request_turns import Session
from usage_analytics.token_rates import chars_per_token


class CarryIndex:
    def __init__(self, session: Session):
        turns = session.turns
        count = len(turns)
        self._requests: List[int] = [0] * (count + 1)
        self._token_factor: List[float] = [0.0] * (count + 1)
        for index in range(count - 1, -1, -1):
            turn = turns[index]
            self._requests[index] = self._requests[index + 1] + (1 if turn.counted else 0)
            self._token_factor[index] = self._token_factor[index + 1] + (
                1.0 / chars_per_token(turn.model) if turn.counted else 0.0
            )
        bounds = sorted({point for point in session.compaction_points if 0 < point < count}) + [count]
        self._end: List[int] = []
        bound = 0
        for index in range(count):
            while bounds[bound] <= index:
                bound += 1
            self._end.append(bounds[bound])

    def item_requests(self, turn_index: int) -> int:
        """Counted requests that include content added just before this turn."""
        return self._requests[turn_index] - self._requests[self._end[turn_index]]

    def item_tokens(self, turn_index: int, chars: int) -> float:
        """Estimated tokens summed over every request that includes `chars` added before this turn."""
        return chars * (self._token_factor[turn_index] - self._token_factor[self._end[turn_index]])

    def output_requests(self, turn_index: int) -> int:
        """Counted requests that re-read this turn's own output."""
        return self._requests[turn_index + 1] - self._requests[self._end[turn_index]]
