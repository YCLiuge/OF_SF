"""Add rendered phone-case sprites to the selected, verified YooAsset manifest."""
from functools import lru_cache
import hashlib
from pathlib import Path

from sprite_manifest import ART_ROOT

CASE_IDS = tuple(key for key in range(7000, 7020) if key not in (7006, 7012))
BUNDLE_NAME = b"of_phone_case_previews.bundle"
BUNDLE_SHA = "9508ac9fbe1ff05185bc44112b7da48a2ef537a911033e6f62d6913e039bbe88"
UNITY_CRC = 0x11b827b3
def icon_path(key):
    return f"Texture/Case/{key}".encode("ascii")


@lru_cache(maxsize=1)
def preview_bundle():
    data = (Path(__file__).resolve().parents[1] / "resources/operator/phone-case-previews.bundle").read_bytes()
    if hashlib.sha256(data).hexdigest() != BUNDLE_SHA:
        raise ValueError("Unexpected phone case preview resource")
    return data


def sprite_bundle():
    return BUNDLE_NAME, UNITY_CRC, preview_bundle(), (icon_path(key) for key in CASE_IDS)
