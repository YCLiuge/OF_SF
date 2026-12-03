"""Restore the unfinished national character rows while keeping their retail IDs and story data."""
from datetime import datetime, timedelta
import re

# Character models and UI portrait numbers use different numbering systems.
# Six bodies match the character's own authored outfit and face prefabs.
# Panen has no outfit or battle body, so also uses his same-weapon skill donor's rig.
ROLES = {
    102003: (102001, 29), 102004: (102002, None), 103001: (103002, 30),
    202003: (202001, 13), 302001: (302003, 32), 402001: (402002, 28), 403003: (403001, 16),
}
PORTRAITS = tuple(ROLES)
PORTRAIT_SLOTS = ("full", "bar", "face", "vertical", "detail_face", "detail_art")
# Unna and Ning have original faces, clothes, portraits and skills, but no base
# character prefab in either PC manifest. Supply a same-weapon base skeleton.
BODY_DONORS = {202004: 202001, 403004: 403001}
REQUIRES_RESOURCES = ROLES.keys() | BODY_DONORS.keys()


def package_version(digest, edition=None):
    # A private release through r13.19 used 2100 + 36 digest bits in seconds
    # (at most year 4277). Keep the new namespace within the retail date format
    # and within the four-digit range accepted by older local mounting tools.
    from client_build_catalog import PATCH, private_package_version
    return private_package_version(digest, edition or PATCH)


def supports_roster(version):
    from client_build_catalog import PRIVATE_RESOURCE_YEARS
    return bool(re.fullmatch(r"[0-9]{4}(?:-[0-9]{2}){5}",version)
                and any(y <= int(version[:4]) <= y+136 for y in PRIVATE_RESOURCE_YEARS.values()))


def compatible_team(slots):
    if not any(key in REQUIRES_RESOURCES for key in slots):
        return slots
    public = [key for key in slots if key and key not in REQUIRES_RESOURCES] or [101001]
    return (*public, *([0] * (3-len(public))))
CONFIG_FIELDS = {
    "spell_i_ds": 13, "hand_spell_i_d": 14, "passive_spell_i_ds": 15, "ex_spell_i_ds": 16,
    "hat_i_d": 21, "hair_i_d": 22, "cloth_i_d": 23, "orn_i_d": 24, "face_path": 25,
    "is_show": 26, "default_weapon_i_d": 27, "asset_full_name": 33, "new_character_utrla_spell_timing_type": 36,
    "new_element_type": 39,
}


def overrides(rows):
    result = {}
    for key, (donor_id, body) in ROLES.items():
        role, donor = rows[key], rows[donor_id]
        fields = {"is_show": True}
        for name in ("spell_i_ds", "ex_spell_i_ds", "hand_spell_i_d", "passive_spell_i_ds",
                     "default_weapon_i_d", "new_character_utrla_spell_timing_type", "new_element_type"):
            if not role.get(name) and donor.get(name):
                fields[name] = donor[name]
        if body is None:
            fields.update({k: donor[k] for k in ("asset_full_name", "face_path", "hat_i_d", "hair_i_d", "cloth_i_d", "orn_i_d")
                           if k in donor})
        else:
            fields["asset_full_name"] = f"Model/Character/Character_{body:02}/Character_{body:02}"
            fields["face_path"] = f"Model/Fashion/Character_{body:02}/Character_{body:02}@face_avatar"
        result[key] = fields
    for key, donor in BODY_DONORS.items():
        result[key] = {"asset_full_name": rows[donor]["asset_full_name"], "is_show": True}
    return result


def artwork(key, group):
    main, bar, face, vertical, detail_face, detail_art = (f"Texture/Role/{key}/{s}" for s in PORTRAIT_SLOTS)
    if group == 1:
        stock_item = {202003: "02", 302001: "23", 403003: "18"}.get(key)
        folder = "Texture/Item/Character/"
        return (folder + "item_character_" + stock_item if stock_item else face, folder, folder)
    background = {402001: "12", 403003: "09"}.get(key, "06")
    # These actors have no authored logo, English nameplate, decorative strip
    # or chibi. The two 140px close-up slots take their own illustration crops.
    return (main, bar, face, face, "", detail_face, detail_art,
            "Texture/Background/UI_background_" + background, vertical, "", "", "")
