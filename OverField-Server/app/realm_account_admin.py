"""Owner-only account inspection, profile/inventory management, session kick, and full deletion."""
from contextlib import closing, contextmanager
import json
from pathlib import Path
import secrets
import sqlite3
import sys

UPSTREAM = Path(__file__).resolve().parent / "upstream"
if str(UPSTREAM) not in sys.path:
    sys.path.insert(0, str(UPSTREAM))

from config_revision import ConfigChanged
from local_identity import LocalIdentity, SLOT, chosen_name
from realm_accounts import (
    N,
    P,
    R,
    SALT_SIZE,
    derive,
    initialize,
    name_taken,
    password_bytes,
    username_spelling,
)
import realm_codes
import realm_gm
import realm_mail
from realm_reward_catalog import GROUPS, display_names
from state_lock import exclusive_state

CORE_CURRENCIES = (101, 102, 103, 104, 105, 106, 107, 127, 128)
INSTANCE_TAGS = frozenset({2, 3, 5, 53, 56})
GROUP_BY_TAG = {tag: group_name for group_name, tags in GROUPS.items() for tag in tags}


def _table_set(conn: sqlite3.Connection, schema: str = "main") -> set[str]:
    rows = conn.execute(f"SELECT name FROM {schema}.sqlite_schema WHERE type='table'").fetchall()
    return {r[0] for r in rows}


def _table_columns(conn: sqlite3.Connection, table: str, schema: str = "main") -> set[str]:
    rows = conn.execute(f"PRAGMA {schema}.table_info({table})").fetchall()
    return {r[1] for r in rows}


@contextmanager
def _game_writer(state: Path, live_game=None):
    """Acquire an atomic write context spanning game.sqlite (main) and identity.sqlite3 (authority)."""
    if live_game is not None:
        with live_game.lock:
            from utils import db

            with db.conn:
                yield db.conn, True
        return

    with exclusive_state(state, purpose="profiles") as root:
        auth_path = root / "identity.sqlite3"
        game_path = root / "game.sqlite"
        if not auth_path.is_file():
            raise FileNotFoundError("区服尚未初始化账号数据库。")
        if not game_path.is_file():
            raise ValueError("该账号尚未创建游戏内角色；请先让玩家进图一次，或使用邮件预投递奖励。")
        from player_name_index import setup as setup_names
        from utils import db, inventory_index, res_loader

        resources_dir = Path(__file__).resolve().parents[1] / "resources"
        if not res_loader.res:
            res_loader.init(resources_dir)
        old_conn = getattr(db, "conn", None)
        conn = sqlite3.connect(game_path, timeout=10)
        try:
            conn.execute("PRAGMA foreign_keys = ON")
            conn.execute("ATTACH DATABASE ? AS authority", (str(auth_path),))
            realm_gm.setup(conn)
            setup_names(conn)
            inventory_index.setup(conn)
            db.conn = conn
            with conn:
                yield conn, False
        finally:
            db.conn = old_conn
            conn.close()


def find(state, field, value, *, live_game=None):
    if not isinstance(value, str) or not 1 <= len(value) <= 80:
        raise ValueError("请输入账号、游戏名或公开 UID。")
    auth = Path(state) / "identity.sqlite3"
    if not auth.is_file():
        return {"accounts": []}
    online = live_game.online_slots() if live_game is not None else frozenset()
    with closing(sqlite3.connect(auth.as_uri() + "?mode=ro", uri=True)) as db:
        if not db.execute("SELECT 1 FROM sqlite_schema WHERE name='realm_accounts'").fetchone():
            return {"accounts": []}
        game = Path(state) / "game.sqlite"
        tables = set()
        if game.is_file():
            db.execute("ATTACH DATABASE ? AS game", (game.as_uri() + "?mode=ro",))
            tables = {r[0] for r in db.execute("SELECT name FROM game.sqlite_schema WHERE type='table'")}
        played = {"players", "private_slots"} <= tables
        labels = "realm_public_uids" in tables and played
        joins = " LEFT JOIN game.private_slots s USING(slot) LEFT JOIN game.players g USING(player_id)" if played else ""
        if labels:
            joins += " LEFT JOIN game.realm_public_uids u ON u.player_id=g.player_id"
        uid = "coalesce(u.uid,g.player_id)" if labels else "g.player_id" if played else "NULL"
        nickname = "coalesce(g.player_name,p.nickname)" if played else "p.nickname"
        if field == "username":
            condition = "a.username=? COLLATE NOCASE"
            args = (username_spelling(value),)
        elif field == "uid":
            if not value.isascii() or not value.isdecimal() or not 1 <= int(value) < 2**32:
                raise ValueError("公开 UID 须为正整数。")
            if not played:
                return {"accounts": []}
            num = int(value)
            condition = (
                "s.player_id IN (SELECT player_id FROM game.realm_public_uids WHERE uid=? "
                "UNION ALL SELECT ? WHERE NOT EXISTS (SELECT 1 FROM game.realm_public_uids WHERE player_id=?))"
                if labels
                else "s.player_id=?"
            )
            args = (num, num, num) if labels else (num,)
        elif field == "nickname":
            from player_name_index import functions, signup

            key = signup(value)
            functions(db)
            if "private_player_names" in tables and played:
                condition = """(s.player_id IN (SELECT uid FROM game.private_player_names WHERE signup=?
                    UNION ALL SELECT uid FROM game.private_player_names WHERE digest IS NULL AND of_nick_signup(raw)=?)
                    OR (g.player_name IS NULL AND p.name_key=?))"""
                args = (key, key, key)
            else:
                condition = "of_nick_signup(" + nickname + ")=?"
                args = (key,)
        else:
            raise ValueError("请选择账号、游戏名或公开 UID。")
        has_epochs = db.execute("SELECT 1 FROM main.sqlite_schema WHERE name='realm_password_epochs'").fetchone()
        epoch = "coalesce(e.epoch,0)" if has_epochs else "0"
        authority = " FROM realm_accounts a JOIN profiles p USING(slot)"
        if has_epochs:
            authority += " LEFT JOIN realm_password_epochs e ON e.slot=a.slot"
        rows = db.execute(
            "SELECT a.username,a.slot," + nickname + "," + uid + "," + epoch + authority + joins + " WHERE " + condition + " ORDER BY a.username LIMIT 25",
            args,
        )
        return {
            "accounts": [
                dict(
                    username=name,
                    account_ref=slot,
                    nickname=nick,
                    uid=ident,
                    password_version=version,
                    is_online=(slot in online),
                )
                for name, slot, nick, ident, version in rows
            ]
        }


def reset(state, data):
    user = username_spelling(data["username"])
    slot = data["account_ref"]
    version = data["password_version"]
    if not SLOT.fullmatch(slot):
        raise ValueError("请先查找并选择账号。")
    value = password_bytes(data["new_password"])
    path = Path(state) / "identity.sqlite3"
    if not path.is_file():
        raise FileNotFoundError("账号不存在。")
    # Derive outside the write transaction; require the exact selection/version at commit.
    salt = secrets.token_bytes(SALT_SIZE)
    verifier = derive(value, salt)
    identity = LocalIdentity(path)
    initialize(identity)
    with identity._write() as db:
        updated = db.execute(
            """UPDATE realm_accounts SET salt=?,verifier=?,n=?,r=?,p=?
            WHERE slot=? AND username=? COLLATE NOCASE AND coalesce(
                (SELECT epoch FROM realm_password_epochs WHERE slot=?),0)=?""",
            (salt, verifier, N, R, P, slot, user, slot, version),
        )
        if updated.rowcount != 1:
            raise ConfigChanged("账号或密码已变更，请重新查询。")
    return {"changed": True, "reauthenticate": True}


def _instance_preview(conn, player, counts, indexed):
    from google.protobuf.message import DecodeError
    from proto.net_pb2 import ItemDetail

    # The index is maintained by database triggers. Dirty rows from restores or
    # direct writes must be decoded from the blob within the same read snapshot.
    groups = conn.execute("""SELECT kind, COUNT(*) FROM private_inventory_index
        WHERE player_id=? AND kind IS NOT NULL GROUP BY kind""", (player,)).fetchall() if indexed else []
    if groups:
        for kind, count in groups:
            counts[kind if kind in counts else "other"] += count
        rows = conn.execute("""SELECT i.item_detail_blob FROM private_inventory_index p
            JOIN items_s i USING(player_id, instance_id) WHERE p.player_id=? AND p.kind IS NULL""", (player,))
        for (blob,) in rows:
            try:
                kind = ItemDetail.FromString(blob).main_item.WhichOneof("item")
            except (DecodeError, TypeError):
                continue
            counts[kind if kind in counts else "other"] += 1

    recent = []
    for instance, blob in conn.execute("""SELECT instance_id, item_detail_blob FROM items_s
            WHERE player_id=? ORDER BY instance_id DESC""", (player,)):
        try:
            info = ItemDetail.FromString(blob).main_item
        except (DecodeError, TypeError):
            continue
        kind = info.WhichOneof("item") or "other"
        if not groups:
            counts[kind if kind in counts else "other"] += 1
        if len(recent) < 300:
            recent.append((instance, info, kind))
            if groups and len(recent) == 300:
                break
    return recent


def detail(state, account_ref: str, *, live_game=None) -> dict:
    from realm_telemetry import latest_activity

    if not isinstance(account_ref, str) or not SLOT.fullmatch(account_ref):
        raise ValueError("无效的账号标识。")
    auth = Path(state) / "identity.sqlite3"
    if not auth.is_file():
        raise FileNotFoundError("账号不存在。")

    activity = live_game.online_activity() if live_game is not None else None
    names = display_names()
    item_tags = realm_codes.tags()

    with closing(sqlite3.connect(auth.as_uri() + "?mode=ro", uri=True, timeout=2)) as idb:
        itables = _table_set(idb, "main")
        if "realm_accounts" not in itables or "profiles" not in itables:
            raise FileNotFoundError("账号不存在。")
        epoch_sql = (
            "coalesce((SELECT epoch FROM realm_password_epochs WHERE slot=a.slot), 0)"
            if "realm_password_epochs" in itables
            else "0"
        )
        arow = idb.execute(
            f"SELECT a.username, a.slot, p.nickname, {epoch_sql} FROM realm_accounts a JOIN profiles p USING(slot) WHERE a.slot=?",
            (account_ref,),
        ).fetchone()
        if not arow:
            raise FileNotFoundError("未找到该账号，可能已被删除。")
        username, slot, profile_nick, password_version = arow

    account_info = {
        "username": username,
        "account_ref": slot,
        "password_version": int(password_version or 0),
        "nickname": profile_nick,
        "uid": None,
        "player_id": None,
        "has_character": False,
        "level": None,
        "exp": None,
        "world_level": None,
        "sex": None,
        "birthday": "",
        "sign": "",
        "garden_likes": 0,
        "create_time": None,
        "last_login_time": None,
        "last_active_time": None,
        "is_online": activity is not None and slot in activity,
        "is_gm": False,
        "import_state": None,
    }
    bag_items = []
    bag_map = {}
    instance_items = []
    instance_counts = {"weapon": 0, "armor": 0, "poster": 0, "pet": 0, "treasure": 0, "other": 0}
    characters = []

    game = Path(state) / "game.sqlite"
    if game.is_file():
        from proto import net_pb2 as pb

        with closing(sqlite3.connect(game.as_uri() + "?mode=ro", uri=True, timeout=2)) as gdb:
            gdb.execute("BEGIN")
            gtables = _table_set(gdb, "main")
            if "gm_grants" in gtables:
                account_info["is_gm"] = bool(
                    gdb.execute("SELECT 1 FROM gm_grants WHERE slot=?", (slot,)).fetchone()
                )
            if "private_import_receipt" in gtables:
                imp = gdb.execute("SELECT state FROM private_import_receipt WHERE slot=?", (slot,)).fetchone()
                if imp:
                    account_info["import_state"] = imp[0]

            pid = None
            if "private_slots" in gtables:
                srow = gdb.execute("SELECT player_id FROM private_slots WHERE slot=?", (slot,)).fetchone()
                if srow:
                    pid = int(srow[0])

            if pid is not None:
                account_info["player_id"] = pid
                uid_val = pid
                if "realm_public_uids" in gtables:
                    urow = gdb.execute("SELECT uid FROM realm_public_uids WHERE player_id=?", (pid,)).fetchone()
                    if urow:
                        uid_val = int(urow[0])
                account_info["uid"] = uid_val

                if "players" in gtables:
                    prow = gdb.execute(
                        "SELECT player_name, level, exp, sex, world_level, birthday, sign, "
                        "garden_like_num, create_time, last_login_time, is_online "
                        "FROM players WHERE player_id=?",
                        (pid,),
                    ).fetchone()
                    if prow:
                        account_info["has_character"] = True
                        account_info["nickname"] = prow[0] or profile_nick
                        account_info["level"] = prow[1]
                        account_info["exp"] = prow[2]
                        account_info["sex"] = prow[3]
                        account_info["world_level"] = prow[4]
                        account_info["birthday"] = prow[5] or ""
                        account_info["sign"] = prow[6] or ""
                        account_info["garden_likes"] = int(prow[7] or 0)
                        account_info["create_time"] = prow[8]
                        account_info["last_login_time"] = prow[9]
                        presence = None
                        if "referral_presence" in gtables:
                            presence = gdb.execute("SELECT last_seen FROM referral_presence WHERE player=?", (pid,)).fetchone()
                        account_info["last_active_time"] = latest_activity(
                            prow[9], presence[0] if presence else None, activity.get(slot) if activity is not None else None)
                        if activity is None:
                            account_info["is_online"] = bool(prow[10])

                if account_info["has_character"] and "items" in gtables:
                    for item_id, blob in gdb.execute(
                        "SELECT item_id, item_detail_blob FROM items WHERE player_id=? ORDER BY item_id",
                        (pid,),
                    ).fetchall():
                        try:
                            parsed = pb.ItemDetail.FromString(blob)
                            info = parsed.main_item
                            kind = info.WhichOneof("item") or ""
                            count = int(info.base_item.num) if kind == "base_item" else 1
                        except Exception:
                            continue
                        if kind == "base_item" and count <= 0:
                            continue
                        iid = int(item_id)
                        tag = item_tags.get(iid)
                        limit = realm_mail.reward_limit(iid, tag)
                        bag_map[iid] = count
                        bag_items.append(
                            {
                                "item_id": iid,
                                "name": names.get(str(iid), f"物品 #{iid}"),
                                "group": GROUP_BY_TAG.get(tag, "其他"),
                                "kind": kind,
                                "count": count,
                                "editable": kind == "base_item" and iid != 1,
                                "maximum": limit or 1000000000,
                            }
                        )

                if account_info["has_character"] and "items_s" in gtables:
                    for inst_id, info, kind in _instance_preview(gdb, pid, instance_counts, "private_inventory_index" in gtables):
                        iid = int(info.item_id)
                        sub = getattr(info, kind, None) if kind != "other" else None
                        tag = item_tags.get(iid)
                        instance_items.append(
                            {
                                "instance_id": int(inst_id),
                                "item_id": iid,
                                "name": names.get(str(iid), f"实例模板 #{iid}"),
                                "group": GROUP_BY_TAG.get(tag, "其他"),
                                "kind": kind,
                                "level": int(getattr(sub, "level", 0) or 0) if sub else 0,
                                "strength_level": int(getattr(sub, "strength_level", 0) or 0) if sub else 0,
                                "star": int(getattr(sub, "star", 0) or 0) if sub else 0,
                                "wearer_id": int(getattr(sub, "wearer_id", 0) or 0) if sub else 0,
                                "is_lock": bool(getattr(sub, "is_lock", False)) if sub else False,
                            }
                        )

                if account_info["has_character"] and "characters" in gtables:
                    for char_id, blob in gdb.execute(
                        "SELECT character_id, character_blob FROM characters WHERE player_id=? ORDER BY character_id",
                        (pid,),
                    ).fetchall():
                        try:
                            ch = pb.Character.FromString(blob)
                            cid = int(char_id)
                            characters.append(
                                {
                                    "character_id": cid,
                                    "name": names.get(str(cid), f"探索员 #{cid}"),
                                    "level": int(ch.level),
                                    "star": int(ch.star),
                                    "max_level": int(ch.max_level),
                                }
                            )
                        except Exception:
                            continue

    currencies = [
        {
            "item_id": cid,
            "name": names.get(str(cid), f"货币 #{cid}"),
            "count": int(bag_map.get(cid, 0)),
        }
        for cid in CORE_CURRENCIES
    ]

    return {
        "account": account_info,
        "currencies": currencies,
        "bag_items": bag_items,
        "instance_items": instance_items,
        "instance_counts": instance_counts,
        "characters": characters,
    }


def kick(state, data: dict, *, live_game=None) -> dict:
    slot = data["account_ref"]
    if not isinstance(slot, str) or not SLOT.fullmatch(slot):
        raise ValueError("无效的账号标识。")
    auth = Path(state) / "identity.sqlite3"
    if not auth.is_file():
        raise FileNotFoundError("账号不存在。")
    with closing(sqlite3.connect(auth.as_uri() + "?mode=ro", uri=True, timeout=2)) as idb:
        if not idb.execute("SELECT 1 FROM sqlite_schema WHERE name='realm_accounts'").fetchone():
            raise FileNotFoundError("账号不存在。")
        row = idb.execute("SELECT username FROM realm_accounts WHERE slot=?", (slot,)).fetchone()
        if not row:
            raise FileNotFoundError("未找到该账号。")
        username = row[0]

    kicked = bool(live_game.kick_slot(slot, purge=False)) if live_game is not None else False
    game = Path(state) / "game.sqlite"
    if game.is_file():
        try:
            with _game_writer(state, live_game) as (conn, _):
                realm_gm.setup(conn)
                conn.execute("UPDATE players SET is_online=0 WHERE player_id IN (SELECT player_id FROM private_slots WHERE slot=?)", (slot,))
                realm_gm.audit(
                    conn,
                    0,
                    "admin",
                    "account.kick",
                    "kicked" if kicked else "offline",
                    json.dumps({"account": username, "slot": slot}, ensure_ascii=False),
                )
        except (ValueError, FileNotFoundError):
            pass
    return {"kicked": kicked, "username": username, "account_ref": slot}


def update_profile(state, data: dict, *, live_game=None) -> dict:
    slot = data["account_ref"]
    if not isinstance(slot, str) or not SLOT.fullmatch(slot):
        raise ValueError("无效的账号标识。")
    new_nick_raw = data.get("nickname")
    new_level = data.get("level")
    new_wlevel = data.get("world_level")
    if new_nick_raw is None and new_level is None and new_wlevel is None:
        raise ValueError("请至少填写一项要修改的角色属性。")

    chosen = None
    if new_nick_raw is not None:
        try:
            chosen = chosen_name(new_nick_raw)
        except ValueError:
            raise ValueError("角色名须为 1–16 个可见字符，且不含控制字符。") from None

    kicked = bool(live_game.kick_slot(slot, purge=False)) if live_game is not None else False
    auth_path = Path(state) / "identity.sqlite3"
    game_path = Path(state) / "game.sqlite"
    if not auth_path.is_file():
        raise FileNotFoundError("账号不存在。")

    # Account without a game.sqlite yet (only nickname update possible)
    if not game_path.is_file() and live_game is None:
        if new_level is not None or new_wlevel is not None:
            raise ValueError("该账号尚未进图创建角色，暂不可修改等级。")
        identity = LocalIdentity(auth_path)
        initialize(identity)
        with identity._write() as idb:
            row = idb.execute("SELECT username FROM realm_accounts WHERE slot=?", (slot,)).fetchone()
            if not row:
                raise FileNotFoundError("账号不存在。")
            display, key = chosen
            if name_taken(identity, idb, slot, key):
                raise ValueError("该角色名已被其他玩家占用。")
            idb.execute("UPDATE profiles SET nickname=?, name_key=? WHERE slot=?", (display, key, slot))
            idb.execute("INSERT OR IGNORE INTO realm_named_profiles(slot) VALUES(?)", (slot,))
        result = detail(state, slot, live_game=live_game)
        result["kicked_online"] = kicked
        return result

    from player_name_index import blocks_rename, functions

    with _game_writer(state, live_game) as (conn, _):
        # Touch authority first to match identity -> game lock order.
        conn.execute("UPDATE authority.profiles SET nickname=nickname WHERE 0")
        arow = conn.execute(
            "SELECT a.username, p.nickname FROM authority.realm_accounts a JOIN authority.profiles p USING(slot) WHERE a.slot=?",
            (slot,),
        ).fetchone()
        if not arow:
            raise FileNotFoundError("账号不存在。")
        username, current_nick = arow
        srow = conn.execute("SELECT player_id FROM private_slots WHERE slot=?", (slot,)).fetchone()
        pid = int(srow[0]) if srow else None
        has_char = bool(pid is not None and conn.execute("SELECT 1 FROM players WHERE player_id=?", (pid,)).fetchone())

        if (new_level is not None or new_wlevel is not None) and not has_char:
            raise ValueError("该账号尚未进图创建角色，无法修改等级或世界等级。")

        changes = {}
        if chosen is not None:
            display, key = chosen
            functions(conn)
            taken_auth = conn.execute(
                """SELECT 1 FROM authority.profiles WHERE name_key=? AND slot!=?
                   UNION ALL SELECT 1 FROM authority.realm_import_name_reservations WHERE name_key=? AND slot!=? LIMIT 1""",
                (key, slot, key, slot),
            ).fetchone()
            if taken_auth or blocks_rename(conn, pid, display):
                raise ValueError("该角色名已被其他玩家使用，请换一个名称。")
            conn.execute("UPDATE authority.profiles SET nickname=?, name_key=? WHERE slot=?", (display, key, slot))
            if "realm_named_profiles" in _table_set(conn, "authority"):
                conn.execute("INSERT OR IGNORE INTO authority.realm_named_profiles(slot) VALUES(?)", (slot,))
            if has_char:
                conn.execute("UPDATE players SET player_name=? WHERE player_id=?", (display, pid))
            changes["nickname"] = display

        if new_level is not None:
            conn.execute("UPDATE players SET level=? WHERE player_id=?", (int(new_level), pid))
            changes["level"] = int(new_level)
        if new_wlevel is not None:
            from private_world_levels import select_level, tiers
            if type(new_wlevel) is not int or new_wlevel not in tiers():
                raise ValueError("世界等级须为 0–5。")
            select_level(conn, pid, new_wlevel)
            changes["world_level"] = new_wlevel

        realm_gm.setup(conn)
        realm_gm.audit(
            conn,
            0,
            "admin",
            "account.profile",
            "ok",
            json.dumps({"account": username, "pid": pid, "changes": changes}, ensure_ascii=False, sort_keys=True),
        )

    result = detail(state, slot, live_game=live_game)
    result["kicked_online"] = kicked
    return result


def _unequip_instance(conn: sqlite3.Connection, pid: int, instance_id: int) -> None:
    from proto import net_pb2 as pb

    rows = conn.execute("SELECT character_id, character_blob FROM characters WHERE player_id=?", (pid,)).fetchall()
    for cid, blob in rows:
        ch = pb.Character.FromString(blob)
        changed = False
        for preset in ch.equipment_presets:
            if preset.weapon == instance_id:
                preset.weapon = 0
                changed = True
            for arm in preset.armors:
                if arm.armor_id == instance_id:
                    arm.armor_id = 0
                    changed = True
            for pos in preset.posters:
                if pos.poster_id == instance_id:
                    pos.poster_id = 0
                    changed = True
        if ch.gather_weapon == instance_id:
            ch.gather_weapon = 0
            changed = True
        if changed:
            conn.execute(
                "UPDATE characters SET character_blob=? WHERE player_id=? AND character_id=?",
                (ch.SerializeToString(), pid, cid),
            )


def mutate_items(state, data: dict, *, live_game=None) -> dict:
    slot = data["account_ref"]
    action = data["action"]
    if not isinstance(slot, str) or not SLOT.fullmatch(slot):
        raise ValueError("无效的账号标识。")

    item_tags = realm_codes.tags()
    kicked = False
    delivered_live = False

    # Reductions / overrides kick an online session first so the Unity client reloads cleanly on reconnect.
    if action in ("set_count", "remove_item", "remove_instance") and live_game is not None:
        kicked = bool(live_game.kick_slot(slot, purge=False))

    from network.msg_id import MsgId
    from private_dungeons import credit_player_experience
    from private_mail import templates as award_template
    from private_pets import has_room
    from private_shop import UnsupportedGoods
    from proto import net_pb2 as pb
    from utils import db
    from utils.pb_create import make_item
    from utils.res_loader import res

    with _game_writer(state, live_game) as (conn, is_live):
        arow = conn.execute("SELECT username FROM authority.realm_accounts WHERE slot=?", (slot,)).fetchone()
        if not arow:
            raise FileNotFoundError("未找到该账号。")
        username = arow[0]
        srow = conn.execute("SELECT player_id FROM private_slots WHERE slot=?", (slot,)).fetchone()
        pid = int(srow[0]) if srow else None
        if pid is None or not conn.execute("SELECT 1 FROM players WHERE player_id=?", (pid,)).fetchone():
            raise ValueError("该账号尚未进图创建游戏角色；请先让玩家登录进图一次，或改用「邮件发放」预投递。")

        audit_detail = {"account": username, "pid": pid, "action": action}

        if action == "grant":
            entries = data.get("items") or []
            if not entries:
                raise ValueError("请至少选择 1 项要发放的物品。")
            grants = {}
            pet_total = 0
            pet_table = res.index("Pet", "pet")
            for entry in entries:
                iid, qty = int(entry["item"]), int(entry["quantity"])
                tag = item_tags.get(iid)
                limit = realm_mail.reward_limit(iid, tag)
                if not limit:
                    raise ValueError(f"物品 #{iid} 不支持直接发放到背包。")
                if not 1 <= qty <= limit or iid in grants:
                    raise ValueError(f"物品 #{iid} 数量须在 1 至 {limit} 之间且不可重复。")
                grants[iid] = qty
                if iid in pet_table or tag == pb.EBagItemTag_Pet:
                    pet_total += qty
            if pet_total and not has_room(pid, pet_total):
                raise ValueError("该角色宠物背包格子不足，无法直接发放这么多宠物。")

            receipt = pb.ShopBuyRsp()
            pack = pb.PackNotice(status=pb.StatusCode_OK)
            try:
                for iid, qty in sorted(grants.items()):
                    award_template(pid, iid, qty, receipt, pack)
                exp = sum(r.main_item.base_item.num for r in receipt.items if r.main_item.item_id == 1)
                level_notice = credit_player_experience(pid, exp) if exp else None
            except UnsupportedGoods as exc:
                raise ValueError("所选物品包含不支持直接入包的特殊模板，请改用邮件发放。") from exc

            if is_live and live_game is not None:
                with live_game.scene_lock:
                    session = live_game.active.get(slot)
                    if session is not None and session.logged_in and session.running:
                        if pack.items:
                            session.send(MsgId.PackNotice, pack, 0)
                        if level_notice is not None:
                            session.send(MsgId.PlayerLevelExpNotice, level_notice, 0)
                        live_game._publish_pending()
                        delivered_live = True
            audit_detail["items"] = [{"item": k, "quantity": v} for k, v in sorted(grants.items())]

        elif action in ("set_count", "remove_item"):
            iid = data.get("item_id")
            if type(iid) is not int or iid < 1:
                raise ValueError("请指定有效的物品编号。")
            count = 0 if action == "remove_item" else data.get("count")
            if type(count) is not int or not 0 <= count <= 2000000000:
                raise ValueError("物品数量须为 0 至 2,000,000,000 之间的整数。")
            if iid == 1 and count > 0:
                raise ValueError("角色经验不可作为普通背包物品直接设数量，请在「概览与资料」修改角色等级。")
            tag = item_tags.get(iid)
            if tag in INSTANCE_TAGS and count > 0:
                raise ValueError("武器、护甲、映像与宠物属于独立实例，请使用「发放物品」添加或在「实例装备」中移除。")

            if count == 0:
                conn.execute("DELETE FROM items WHERE player_id=? AND item_id=?", (pid, iid))
                audit_detail.update(item_id=iid, count=0)
            else:
                raw = db.get_item_detail(pid, iid)
                if raw:
                    detail_pb = pb.ItemDetail.FromString(raw)
                    kind = detail_pb.main_item.WhichOneof("item")
                    if kind == "outfit":
                        if count != 1:
                            raise ValueError("时装外观固定持有数量为 1（设为 0 可移除）。")
                    elif kind == "base_item":
                        detail_pb.main_item.base_item.num = count
                    else:
                        raise ValueError("该类型物品不支持直接修改堆叠数量。")
                else:
                    if tag is None:
                        raise ValueError(f"未知的物品编号 #{iid}。")
                    if tag == 21 and count != 1:
                        raise ValueError("时装外观固定持有数量为 1。")
                    detail_pb = make_item(iid, count, pid)
                    if not detail_pb or detail_pb.main_item.WhichOneof("item") not in ("base_item", "outfit"):
                        raise ValueError(f"物品 #{iid} 不支持直接设置背包数量。")
                    detail_pb.pack_type = pb.ItemDetail.PackType_Inventory
                db.set_item_detail(pid, detail_pb.SerializeToString(), iid)
                audit_detail.update(item_id=iid, count=count)

        elif action == "remove_instance":
            inst_id = data.get("instance_id")
            if type(inst_id) is not int or inst_id < 1:
                raise ValueError("请指定有效的实例编号。")
            row = conn.execute(
                "SELECT item_detail_blob FROM items_s WHERE player_id=? AND instance_id=?",
                (pid, inst_id),
            ).fetchone()
            if not row:
                raise FileNotFoundError("该实例物品不存在或已被移除。")
            _unequip_instance(conn, pid, inst_id)
            conn.execute("DELETE FROM items_s WHERE player_id=? AND instance_id=?", (pid, inst_id))
            audit_detail["instance_id"] = inst_id
        else:
            raise ValueError("不支持的物品管理动作。")

        realm_gm.setup(conn)
        realm_gm.audit(
            conn,
            0,
            "admin",
            "account.items",
            "ok",
            json.dumps(audit_detail, ensure_ascii=False, sort_keys=True),
        )

    return {
        "ok": True,
        "action": action,
        "kicked_online": kicked,
        "delivered_live": delivered_live,
    }


def _purge_character_tables(conn: sqlite3.Connection, pid: int, slot: str) -> None:
    gtables = _table_set(conn, "main")

    # Multi-column & social relationship cleanups first
    if "friend" in gtables:
        conn.execute("DELETE FROM friend WHERE player_id=? OR friend_id=?", (pid, pid))
    if "private_friend_since" in gtables:
        conn.execute("DELETE FROM private_friend_since WHERE a=? OR b=?", (pid, pid))
    if "private_chat_contacts" in gtables:
        conn.execute("DELETE FROM private_chat_contacts WHERE player=? OR peer=?", (pid, pid))
    if "private_mp_invites" in gtables:
        conn.execute("DELETE FROM private_mp_invites WHERE player=? OR inviter=?", (pid, pid))
    if "private_mp_kicks" in gtables:
        conn.execute("DELETE FROM private_mp_kicks WHERE player=?", (pid,))
    if "private_mp_members" in gtables:
        conn.execute("DELETE FROM private_mp_members WHERE player=?", (pid,))
    if "private_mp_teams" in gtables:
        conn.execute("DELETE FROM private_mp_teams WHERE leader=?", (pid,))
    if "private_interval_members" in gtables:
        conn.execute("DELETE FROM private_interval_members WHERE owner=? OR player=?", (pid, pid))
    if "private_interval_runs" in gtables:
        conn.execute("DELETE FROM private_interval_runs WHERE owner=?", (pid,))
    if "referral_login_days" in gtables:
        conn.execute("DELETE FROM referral_login_days WHERE guest=?", (pid,))
    if "referral_links" in gtables:
        conn.execute("DELETE FROM referral_links WHERE owner=? OR guest=?", (pid, pid))
    if "referral_codes" in gtables:
        conn.execute("DELETE FROM referral_codes WHERE owner=?", (pid,))
    if "garden_residents" in gtables:
        conn.execute("DELETE FROM garden_residents WHERE owner=?", (pid,))
    if "private_moon_spots" in gtables:
        conn.execute("DELETE FROM private_moon_spots WHERE owner=?", (pid,))
    if "realm_photos" in gtables:
        codes = [r[0] for r in conn.execute("SELECT code FROM realm_photos WHERE owner=?", (pid,)).fetchall()]
        for code in codes:
            if "realm_photo_marks" in gtables:
                conn.execute("DELETE FROM realm_photo_marks WHERE code=?", (code,))
            if "realm_photo_media" in gtables:
                conn.execute("DELETE FROM realm_photo_media WHERE code=?", (code,))
        conn.execute("DELETE FROM realm_photos WHERE owner=?", (pid,))
    if "private_wish_orders" in gtables:
        conn.execute("DELETE FROM private_wish_orders WHERE giver=? OR recipient=?", (pid, pid))
    if "gacha_record" in gtables and "private_gacha_rewards" in gtables:
        conn.execute(
            "DELETE FROM private_gacha_rewards WHERE record_id IN (SELECT id FROM gacha_record WHERE player_id=?)",
            (pid,),
        )
    if "private_player_names" in gtables:
        conn.execute("DELETE FROM private_player_names WHERE uid=?", (pid,))

    # Sweep all single-owner player_id / player tables (skip shared audit/report logs)
    skip = {"gm_audit", "gm_denials", "realm_reports", "private_chat_messages", "players", "private_slots"}
    for tbl in sorted(gtables - skip):
        cols = _table_columns(conn, tbl, "main")
        if "player_id" in cols:
            conn.execute(f"DELETE FROM {tbl} WHERE player_id=?", (pid,))
        elif "player" in cols:
            conn.execute(f"DELETE FROM {tbl} WHERE player=?", (pid,))

    if "players" in gtables:
        conn.execute("DELETE FROM players WHERE player_id=?", (pid,))
    if "private_slots" in gtables:
        conn.execute("DELETE FROM private_slots WHERE slot=? OR player_id=?", (slot, pid))


def _purge_slot_tables_in_game(conn: sqlite3.Connection, slot: str) -> None:
    gtables = _table_set(conn, "main")
    for tbl in (
        "gm_grants",
        "private_import_delta",
        "private_import_identity",
        "private_import_preview",
        "private_import_receipt",
        "private_import_tickets",
        "private_gift_tickets",
        "private_slots",
    ):
        if tbl in gtables and "slot" in _table_columns(conn, tbl, "main"):
            conn.execute(f"DELETE FROM {tbl} WHERE slot=?", (slot,))


def _purge_identity_tables(conn: sqlite3.Connection, slot: str, username: str, schema: str = "main") -> None:
    itables = _table_set(conn, schema)
    prefix = f"{schema}." if schema != "main" else ""
    for tbl in (
        "realm_native_resume",
        "realm_password_epochs",
        "realm_first_launches",
        "realm_first_profiles",
        "realm_pending_names",
        "realm_named_profiles",
        "realm_import_name_reservations",
        "realm_mail_recipients",
        "online_bindings",
        "issued_game_keys",
        "tickets",
    ):
        if tbl in itables and "slot" in _table_columns(conn, tbl, schema):
            conn.execute(f"DELETE FROM {prefix}{tbl} WHERE slot=?", (slot,))
    if "remote_local_settings" in itables:
        conn.execute(f"DELETE FROM {prefix}remote_local_settings WHERE local_slot=?", (slot,))
    if "remote_game_owners" in itables:
        conn.execute(f"DELETE FROM {prefix}remote_game_owners WHERE local_slot=?", (slot,))
    if "realm_accounts" in itables:
        conn.execute(f"DELETE FROM {prefix}realm_accounts WHERE slot=? AND username=? COLLATE NOCASE", (slot, username))
    if "profiles" in itables:
        conn.execute(f"DELETE FROM {prefix}profiles WHERE slot=?", (slot,))


def delete_account(state, data: dict, *, live_game=None) -> dict:
    user = username_spelling(data["username"])
    confirm = username_spelling(data["confirm_username"])
    slot = data["account_ref"]
    if not isinstance(slot, str) or not SLOT.fullmatch(slot):
        raise ValueError("无效的账号标识。")
    if user.casefold() != confirm.casefold():
        raise ValueError("二次确认输入的登录账号与目标账号不一致。")

    auth_path = Path(state) / "identity.sqlite3"
    game_path = Path(state) / "game.sqlite"
    if not auth_path.is_file():
        raise FileNotFoundError("账号不存在。")

    kicked = bool(live_game.kick_slot(slot, purge=True)) if live_game is not None else False

    # Case 1: game.sqlite does not exist yet (account-only realm before first game start)
    if not game_path.is_file() and live_game is None:
        identity = LocalIdentity(auth_path)
        initialize(identity)
        with identity._write() as idb:
            idb.execute("PRAGMA foreign_keys = ON")
            arow = idb.execute(
                "SELECT username FROM realm_accounts WHERE slot=? AND username=? COLLATE NOCASE",
                (slot, user),
            ).fetchone()
            if not arow:
                raise FileNotFoundError("未找到匹配的账号，可能已被删除。")
            actual_user = arow[0]
            _purge_identity_tables(idb, slot, actual_user, "main")
        return {
            "deleted": True,
            "username": actual_user,
            "account_ref": slot,
            "uid": None,
            "had_character": False,
            "kicked_online": kicked,
        }

    with _game_writer(state, live_game) as (conn, is_live):
        conn.execute("PRAGMA foreign_keys = ON")
        # Acquire authority write lock first to match LocalIdentity -> game.sqlite lock order.
        conn.execute("UPDATE authority.profiles SET nickname=nickname WHERE 0")
        arow = conn.execute(
            "SELECT username FROM authority.realm_accounts WHERE slot=? AND username=? COLLATE NOCASE",
            (slot, user),
        ).fetchone()
        if not arow:
            raise FileNotFoundError("未找到匹配的账号，可能已被删除。")
        actual_user = arow[0]

        gtables = _table_set(conn, "main")
        pid = None
        uid_val = None
        if "private_slots" in gtables:
            srow = conn.execute("SELECT player_id FROM private_slots WHERE slot=?", (slot,)).fetchone()
            if srow:
                pid = int(srow[0])
                uid_val = pid
                if "realm_public_uids" in gtables:
                    urow = conn.execute("SELECT uid FROM realm_public_uids WHERE player_id=?", (pid,)).fetchone()
                    if urow:
                        uid_val = int(urow[0])

        if pid is not None:
            _purge_character_tables(conn, pid, slot)
        _purge_slot_tables_in_game(conn, slot)
        _purge_identity_tables(conn, slot, actual_user, "authority")

        if is_live and pid is not None:
            import realm_uids

            realm_uids.refresh(conn)

        realm_gm.setup(conn)
        realm_gm.audit(
            conn,
            0,
            "admin",
            "account.delete",
            "ok",
            json.dumps(
                {"account": actual_user, "slot": slot, "uid": uid_val, "kicked": kicked},
                ensure_ascii=False,
                sort_keys=True,
            ),
        )

    return {
        "deleted": True,
        "username": actual_user,
        "account_ref": slot,
        "uid": uid_val,
        "had_character": pid is not None,
        "kicked_online": kicked,
    }
