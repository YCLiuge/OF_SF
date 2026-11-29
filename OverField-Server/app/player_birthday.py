"""Dates sent by the original PC profile editor and the personal backup."""
from datetime import date
import re


def normalize(value):
    match = re.fullmatch(r"([0-9]{4})-([0-9]{1,2})-([0-9]{1,2})", value) if isinstance(value, str) else None
    if not match:
        raise ValueError("invalid birthday")
    return date(*map(int, match.groups())).isoformat()
