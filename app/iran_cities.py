"""Iranian city names, shared with the registration form."""
from __future__ import annotations

import re
from pathlib import Path

_SOURCE = Path(__file__).resolve().parents[2] / "frontend" / "src" / "lib" / "iranCities.js"
_CHUNK = _SOURCE.read_text(encoding="utf-8").split("function normCity", 1)[0]
CITIES = re.findall(r'"([^"]+)"', _CHUNK)


def _norm(value: str) -> str:
    text = (value or "").replace("\u200c", " ").replace("ي", "ی").replace("ك", "ک")
    return " ".join(text.split()).casefold()


def is_iran_city(value: str) -> bool:
    needle = _norm(value)
    if not needle:
        return False
    return any(_norm(city) == needle for city in CITIES)
