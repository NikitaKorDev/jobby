"""Short callback tokens.

Telegram limits ``callback_data`` to 64 bytes, while a Jobby job id is a whole
URL. Buttons therefore carry a short random token; the real payload stays in
this in-memory map, scoped to the Telegram user who saw the button.
"""

from __future__ import annotations

import secrets
from collections import OrderedDict
from typing import Any


class TokenMap:
    def __init__(self, per_user: int = 200) -> None:
        self.per_user = per_user
        self._data: dict[int, OrderedDict[str, Any]] = {}

    def put(self, user_id: int, payload: Any) -> str:
        bucket = self._data.setdefault(int(user_id), OrderedDict())
        token = secrets.token_hex(5)
        while token in bucket:
            token = secrets.token_hex(5)
        bucket[token] = payload
        while len(bucket) > self.per_user:
            bucket.popitem(last=False)
        return token

    def get(self, user_id: int, token: str) -> Any | None:
        bucket = self._data.get(int(user_id))
        return bucket.get(token) if bucket else None

    def drop(self, user_id: int, token: str) -> None:
        bucket = self._data.get(int(user_id))
        if bucket:
            bucket.pop(token, None)

    def clear(self, user_id: int) -> None:
        self._data.pop(int(user_id), None)
