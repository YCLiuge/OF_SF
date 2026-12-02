"""Optional, same-origin mount for the standalone OF_SF_Manager frontend."""
from functools import lru_cache
from pathlib import Path

from realm_gacha_catalog import pack


WEB = Path(__file__).resolve().parents[1] / "OF_SF_Manager" / "web"
LOGIN_COVER = "/admin/morning_e86a1c543e13.webp"
TYPES = {".js": "text/javascript", ".css": "text/css", ".html": "text/html", ".svg": "image/svg+xml"}


@lru_cache(maxsize=1)
def login_cover():
    # The content fingerprint in the filename changes with each artwork revision.
    return (WEB / LOGIN_COVER.rsplit("/", 1)[1]).read_bytes()


def asset_for(route):
    if route == LOGIN_COVER:
        try:
            return "image/webp", login_cover()
        except FileNotFoundError:
            return None
    if route.startswith("/admin/recruit-art/"):
        return pack()[1].get(route)
    if not route.startswith("/admin/"):
        return None
    name = route[len("/admin/"):] or "index.html"
    if not name.isascii() or not name.replace("_", "").replace(".", "").isalnum() or name.count(".") != 1:
        return None
    path = WEB / name
    media = TYPES.get(path.suffix)
    if media is None or path.is_symlink():
        return None
    try:
        return media, path.read_bytes()
    except (FileNotFoundError, IsADirectoryError):
        return None
