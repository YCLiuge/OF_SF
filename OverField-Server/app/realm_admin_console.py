"""Optional, same-origin mount for the standalone OF_SF_Manager frontend."""
from pathlib import Path

from realm_gacha_catalog import pack


WEB = Path(__file__).resolve().parents[1] / "OF_SF_Manager" / "web"
TYPES = {".js": "text/javascript", ".css": "text/css", ".html": "text/html", ".svg": "image/svg+xml"}


def asset_for(route):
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
