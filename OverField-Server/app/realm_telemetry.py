"""Read-only operational telemetry and player directory for the owner console."""
from contextlib import closing
import os
from pathlib import Path
import platform
import sqlite3
import sys
import time

import realm_events
import realm_gacha
import realm_plaza
import realm_rules
from realm_maintenance import admin_feed

BOOT_MONOTONIC = time.monotonic()


def _file_size(path: Path) -> int:
    try:
        return path.stat().st_size if path.is_file() else 0
    except OSError:
        return 0


def _table_set(conn: sqlite3.Connection, schema: str = "main") -> set[str]:
    rows = conn.execute(f"SELECT name FROM {schema}.sqlite_schema WHERE type='table'").fetchall()
    return {r[0] for r in rows}


def _safe_scalar(conn: sqlite3.Connection, sql: str, args=(), default=0):
    try:
        row = conn.execute(sql, args).fetchone()
        return row[0] if row and row[0] is not None else default
    except sqlite3.OperationalError:
        return default


UNRECORDED_LOGIN = 1700000000


def latest_activity(*stamps):
    return max((stamp for stamp in stamps if type(stamp) is int and stamp > UNRECORDED_LOGIN), default=None)


def list_accounts(state: Path, data: dict, *, online_activity=None) -> dict:
    query_raw = (data.get("query") or "").strip()
    limit = int(data.get("limit", 40))
    offset = int(data.get("offset", 0))
    auth = Path(state) / "identity.sqlite3"
    if not auth.is_file():
        return {"total": 0, "accounts": []}
    with closing(sqlite3.connect(auth.as_uri() + "?mode=ro", uri=True, timeout=2)) as db:
        main_tables = _table_set(db, "main")
        if "realm_accounts" not in main_tables or "profiles" not in main_tables:
            return {"total": 0, "accounts": []}
        game = Path(state) / "game.sqlite"
        game_tables = set()
        if game.is_file():
            try:
                db.execute("ATTACH DATABASE ? AS game", (game.as_uri() + "?mode=ro",))
                game_tables = _table_set(db, "game")
            except sqlite3.OperationalError:
                game_tables = set()

        played = {"players", "private_slots"} <= game_tables
        has_uids = played and "realm_public_uids" in game_tables
        has_gm = "gm_grants" in game_tables
        has_epochs = "realm_password_epochs" in main_tables
        has_presence = played and "referral_presence" in game_tables

        joins = " FROM realm_accounts a JOIN profiles p USING(slot)"
        if has_epochs:
            joins += " LEFT JOIN realm_password_epochs e ON e.slot=a.slot"
        if played:
            joins += " LEFT JOIN game.private_slots s USING(slot) LEFT JOIN game.players g USING(player_id)"
        if has_uids:
            joins += " LEFT JOIN game.realm_public_uids u ON u.player_id=g.player_id"
        if has_gm:
            joins += " LEFT JOIN game.gm_grants gm ON gm.slot=a.slot"
        if has_presence:
            joins += " LEFT JOIN game.referral_presence presence ON presence.player=g.player_id"

        uid_expr = "coalesce(u.uid, g.player_id)" if has_uids else ("g.player_id" if played else "NULL")
        nick_expr = "coalesce(g.player_name, p.nickname)" if played else "p.nickname"
        epoch_expr = "coalesce(e.epoch, 0)" if has_epochs else "0"
        level_expr = "g.level" if played else "NULL"
        wlevel_expr = "g.world_level" if played else "NULL"
        online_expr = "coalesce(g.is_online, 0)" if played else "0"
        likes_expr = "coalesce(g.garden_like_num, 0)" if played else "0"
        created_expr = "g.create_time" if played else "p.created"
        login_expr = "g.last_login_time" if played else "NULL"
        seen_expr = "presence.last_seen" if has_presence else "NULL"
        gm_expr = "CASE WHEN gm.slot IS NOT NULL THEN 1 ELSE 0 END" if has_gm else "0"

        where = ""
        params = []
        if query_raw:
            needle = f"%{query_raw.lower()}%"
            where = f" WHERE (lower(a.username) LIKE ? OR lower(coalesce({nick_expr}, '')) LIKE ? OR CAST(coalesce({uid_expr}, '') AS TEXT) LIKE ?)"
            params = [needle, needle, f"%{query_raw}%"]

        total = db.execute("SELECT COUNT(*)" + joins + where, params).fetchone()[0]
        live_expr = "NULL"
        if online_activity is not None:
            db.create_function("active_time", 1, online_activity.get, deterministic=True)
            live_expr = "active_time(a.slot)"
            online_expr = f"{live_expr} IS NOT NULL"
        order = (f" ORDER BY {online_expr} DESC,"
                 f" max(coalesce({login_expr},0), coalesce({seen_expr},0), coalesce({live_expr},0)) DESC,"
                 " a.username COLLATE NOCASE ASC LIMIT ? OFFSET ?")
        select_cols = ", ".join([
            "a.username", "a.slot", epoch_expr, nick_expr, uid_expr,
            level_expr, wlevel_expr, online_expr, likes_expr, created_expr, login_expr, gm_expr, seen_expr, live_expr,
        ])
        rows = db.execute("SELECT " + select_cols + joins + where + order, [*params, limit, offset]).fetchall()
        accounts = [
            {
                "username": r[0],
                "account_ref": r[1],
                "password_version": int(r[2] or 0),
                "nickname": r[3],
                "uid": r[4],
                "level": r[5],
                "world_level": r[6],
                "is_online": bool(r[7]),
                "garden_likes": int(r[8] or 0),
                "create_time": r[9],
                "last_login_time": r[10],
                "last_active_time": latest_activity(r[10], r[12], r[13]),
                "is_gm": bool(r[11]),
            }
            for r in rows
        ]
        return {"total": total, "accounts": accounts}


def gm_overview(state: Path, limit: int = 40) -> dict:
    auth = Path(state) / "identity.sqlite3"
    game = Path(state) / "game.sqlite"
    if not auth.is_file() or not game.is_file():
        return {"administrators": [], "records": [], "denied": []}
    with closing(sqlite3.connect(game.as_uri() + "?mode=ro", uri=True, timeout=2)) as gdb, \
         closing(sqlite3.connect(auth.as_uri() + "?mode=ro", uri=True, timeout=2)) as idb:
        gtables = _table_set(gdb, "main")
        itables = _table_set(idb, "main")
        admins = []
        if "gm_grants" in gtables:
            has_acc = "realm_accounts" in itables
            has_profiles = "profiles" in itables
            has_slots = "private_slots" in gtables
            has_players = "players" in gtables
            has_uids = "realm_public_uids" in gtables
            for (slot,) in gdb.execute("SELECT slot FROM gm_grants ORDER BY generation").fetchall():
                acc = idb.execute("SELECT username FROM realm_accounts WHERE slot=?", (slot,)).fetchone() if has_acc else None
                prof = idb.execute("SELECT nickname FROM profiles WHERE slot=?", (slot,)).fetchone() if has_profiles else None
                uid = None
                nick = prof[0] if prof else None
                if has_slots:
                    if has_players and has_uids:
                        prow = gdb.execute(
                            "SELECT coalesce(u.uid, s.player_id), p.player_name FROM private_slots s "
                            "LEFT JOIN players p ON p.player_id=s.player_id "
                            "LEFT JOIN realm_public_uids u ON u.player_id=s.player_id WHERE s.slot=?",
                            (slot,),
                        ).fetchone()
                        if prow:
                            uid, pnick = prow
                            nick = pnick or nick
                    else:
                        prow = gdb.execute("SELECT player_id FROM private_slots WHERE slot=?", (slot,)).fetchone()
                        if prow:
                            uid = prow[0]
                admins.append({"account": acc[0] if acc else None, "uid": uid, "nickname": nick})
        records = []
        if "gm_audit" in gtables:
            records = [
                dict(zip(("seq", "time", "uid", "source", "command", "outcome", "detail"), row))
                for row in gdb.execute("SELECT seq, stamp, actor, via, verb, outcome, detail FROM gm_audit ORDER BY seq DESC LIMIT ?", (limit,)).fetchall()
            ]
        denied = []
        if "gm_denials" in gtables:
            denied = [
                dict(zip(("utc_day", "uid", "source", "attempts"), row))
                for row in gdb.execute("SELECT day, player, via, attempts FROM gm_denials ORDER BY day DESC, player, via LIMIT ?", (limit,)).fetchall()
            ]
        return {"administrators": admins, "records": records, "denied": denied}


def collect_telemetry(state: Path, realm_status: dict, capacity: dict, *, online_activity=None) -> dict:
    state = Path(state)
    auth_path = state / "identity.sqlite3"
    game_path = state / "game.sqlite"
    wal_path = state / "game.sqlite-wal"

    game_bytes = _file_size(game_path)
    wal_bytes = _file_size(wal_path)
    identity_bytes = _file_size(auth_path)

    counts = {
        "pending_reports": 0,
        "resolved_reports": 0,
        "photos": 0,
        "active_notices": 0,
        "mail_batches": 0,
        "active_codes": 0,
        "total_codes": 0,
        "gm_grants": 0,
        "gacha_draws": 0,
        "online_characters": 0,
    }

    if auth_path.is_file():
        try:
            with closing(sqlite3.connect(auth_path.as_uri() + "?mode=ro", uri=True, timeout=1)) as idb:
                itables = _table_set(idb)
                if "realm_notices" in itables:
                    counts["active_notices"] = _safe_scalar(idb, "SELECT COUNT(*) FROM realm_notices WHERE active=1")
                if "realm_mail_batches" in itables:
                    counts["mail_batches"] = _safe_scalar(idb, "SELECT COUNT(*) FROM realm_mail_batches")
                if "realm_reward_codes" in itables:
                    counts["total_codes"] = _safe_scalar(idb, "SELECT COUNT(*) FROM realm_reward_codes")
                    counts["active_codes"] = _safe_scalar(idb, "SELECT COUNT(*) FROM realm_reward_codes WHERE enabled=1")
        except sqlite3.OperationalError:
            pass

    if game_path.is_file():
        try:
            with closing(sqlite3.connect(game_path.as_uri() + "?mode=ro", uri=True, timeout=1)) as gdb:
                gtables = _table_set(gdb)
                if "realm_reports" in gtables:
                    counts["pending_reports"] = _safe_scalar(gdb, "SELECT COUNT(*) FROM realm_reports WHERE coalesce(resolved, 0)=0")
                    counts["resolved_reports"] = _safe_scalar(gdb, "SELECT COUNT(*) FROM realm_reports WHERE coalesce(resolved, 0)=1")
                if "realm_photos" in gtables:
                    counts["photos"] = _safe_scalar(gdb, "SELECT COUNT(*) FROM realm_photos")
                if "gm_grants" in gtables:
                    counts["gm_grants"] = _safe_scalar(gdb, "SELECT COUNT(*) FROM gm_grants")
                if "gacha_record" in gtables:
                    counts["gacha_draws"] = _safe_scalar(gdb, "SELECT COUNT(*) FROM gacha_record")
                if "players" in gtables:
                    counts["online_characters"] = _safe_scalar(gdb, "SELECT COUNT(*) FROM players WHERE is_online=1")
        except sqlite3.OperationalError:
            pass
    if online_activity is not None:
        counts["online_characters"] = max(counts["online_characters"], len(online_activity))

    # World & schedule summary
    enabled_pools = []
    total_configured_pools = 0
    try:
        gcfg = realm_gacha.configure(state) if auth_path.is_file() else realm_gacha.defaults()
        total_configured_pools = len(gcfg.get("pools", []))
        from realm_gacha_catalog import decorate
        catalog_map = {b["id"]: b for b in decorate(realm_gacha.available())}
        for p in gcfg.get("pools", []):
            if p.get("enabled"):
                meta = catalog_map.get(p["id"], {})
                enabled_pools.append({
                    "id": p["id"],
                    "name": meta.get("name") or f"卡池 {p['id']}",
                    "actor": meta.get("actor") or "",
                    "kind": meta.get("kind") or "",
                    "pity": p.get("pity"),
                })
    except Exception:
        pass

    event_summary = {"total": 0, "enabled": 0, "disabled": 0}
    plaza_summary = None
    blessing_summary = {"total": 0, "enabled": 0}
    if auth_path.is_file():
        try:
            ev = realm_events.configure(state).get("events", [])
            event_summary = {
                "total": len(ev),
                "enabled": sum(1 for r in ev if r.get("enabled")),
                "disabled": sum(1 for r in ev if not r.get("enabled")),
            }
        except Exception:
            pass
        try:
            pz = realm_events.configure(state, plaza=True)
            if pz and "theme" in pz:
                from realm_operator_forms import titled_plaza
                pcat = titled_plaza(realm_plaza.catalog(), realm_events.available())
                tname = next((t["name"] for t in pcat["themes"] if t["id"] == pz["theme"]), f"主题 {pz['theme']}")
                aname = next((a["name"] for a in pcat["arcades"] if a["id"] == pz.get("arcade")), "关闭") if pz.get("arcade") else "关闭"
                plaza_summary = {
                    "theme_id": pz["theme"],
                    "theme_name": tname,
                    "arcade_name": aname,
                    "activities_count": len(pz.get("activities", [])),
                    "opens_at": pz.get("opens_at"),
                    "closes_at": pz.get("closes_at"),
                }
        except Exception:
            pass
        try:
            import realm_blessings
            bl = realm_blessings.manage(state, "blessings.get", {}).get("trees", [])
            blessing_summary = {
                "total": len(bl),
                "enabled": sum(1 for r in bl if r.get("enabled")),
            }
        except Exception:
            pass

    feed = {"notices": [], "release": None}
    try:
        feed = admin_feed(state, limit=3)
    except Exception:
        pass

    rules_snapshot = {}
    try:
        r_obj = realm_rules.configure(state, {}) if auth_path.is_file() else realm_rules.RealmRules()
        rules_snapshot = {
            "uid_start": r_obj.uid_start,
            "public_range": [r_obj.public_min, r_obj.public_max],
            "world_range": [r_obj.world_min, r_obj.world_max],
            "mp_team_members": r_obj.mp_team_members,
            "home_furniture_limit": r_obj.home_furniture_limit,
            "monster_gift_percent": r_obj.monster_gift_percent,
        }
    except Exception:
        pass

    recent = list_accounts(state, {"limit": 8, "offset": 0}, online_activity=online_activity)["accounts"]

    reg_env = os.environ.get("OF_ACCOUNT_REGISTRATION")
    bind_env = os.environ.get("OF_BIND", "127.0.0.1")
    if not reg_env:
        reg_env = "open" if bind_env == "127.0.0.1" else "closed"

    return {
        "status": realm_status,
        "capacity": capacity,
        "runtime": {
            "pid": os.getpid(),
            "uptime_seconds": max(0, int(time.monotonic() - BOOT_MONOTONIC)),
            "python": sys.version.split()[0],
            "sqlite": sqlite3.sqlite_version,
            "platform": f"{platform.system()} {platform.machine()}",
            "registration": reg_env,
            "bind": bind_env,
            "http_port": int(os.environ.get("OF_HTTP_PORT", "18881")),
            "game_port": int(os.environ.get("OF_GAME_PORT", "11033")),
            "admin_port": int(os.environ.get("OF_ADMIN_PORT", "0") or 0),
            "read_workers": int(os.environ.get("OF_INVENTORY_READ_WORKERS", "0") or 0),
            "wal_readers": int(os.environ.get("OF_GAME_WAL_READERS", "4") or 4),
            "send_mode": os.environ.get("OF_GAME_SEND_MODE", "shared"),
            "send_shards": int(os.environ.get("OF_GAME_SEND_SHARDS") or min(4, max(1, (os.cpu_count() or 2) // 2))),
            "db_sync": os.environ.get("OF_GAME_DB_SYNCHRONOUS", "FULL").upper(),
            "db_cache_mib": round(int(os.environ.get("OF_GAME_DB_CACHE_KIB", "32768") or 32768) / 1024),
        },
        "storage": {
            "game_bytes": game_bytes,
            "wal_bytes": wal_bytes,
            "identity_bytes": identity_bytes,
            "total_bytes": game_bytes + wal_bytes + identity_bytes,
        },
        "counts": counts,
        "world": {
            "enabled_pools": enabled_pools,
            "configured_pools": total_configured_pools,
            "events": event_summary,
            "blessings": blessing_summary,
            "plaza": plaza_summary,
            "release": feed.get("release"),
            "recent_notices": [{"id": n["id"], "title": n["title"], "published": n["published"]} for n in feed.get("notices", [])[:3]],
            "rules": rules_snapshot,
        },
        "recent_players": recent,
    }
