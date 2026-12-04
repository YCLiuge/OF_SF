"""Furniture availability in the pinned TapTap and Bilibili 1.1.12 PC packages."""

# These nine zodiac groups have four icons and item rows each, but no matching
# HomeItem prefab address in either manifest. Leo, Virgo and Libra are playable.
MISSING_FURNITURE_MODELS = frozenset(
    5046000 + group * 10 + rank for group in range(3, 12) for rank in range(1, 5)
)
