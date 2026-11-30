"""``dir.app_setting`` loader.

* :func:`load_settings` reads every setting once into a plain dict (parsed further by ``ClockParams.from_settings`` and :func:`get_int`).
* :func:`get_int` reads one integer setting with a default.

Run it on the caller's cursor; it uses portable SQL.
"""

from __future__ import annotations

from typing import Any, Mapping


def load_settings(cursor: Any) -> dict[str, str]:
    cursor.execute("SELECT setting_key, setting_value FROM dir.app_setting")
    return {str(k): str(v) for k, v in cursor.fetchall()}


def get_int(settings: Mapping[str, str], key: str, default: int) -> int:
    raw = settings.get(key)
    return default if raw in (None, "") else int(raw)