"""Replay a finished authored calendar while preserving its original timing."""
import json
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path


CN = timezone(timedelta(hours=8))
SECOND = timedelta(seconds=1)
POOL_WINDOW = ("2020-01-01 00:00:00", "2099-12-31 23:59:59")
DATA = Path(__file__).resolve().parents[1] / "resources/data"


def date(value):
    return datetime.fromisoformat(value).replace(tzinfo=CN)


def stamp(value):
    return value.strftime("%Y-%m-%d %H:%M:%S")


class Calendar:
    def __init__(self, rows):
        self.rows = {row["i_d"]: row for row in rows
                     if row.get("opening_time") and row.get("closing_time")}
        self.windows = {key: (date(row["opening_time"]), date(row["closing_time"]))
                        for key, row in self.rows.items()}
        self.start = min(start for start, _ in self.windows.values())
        self.end = max(end for _, end in self.windows.values()) + SECOND
        self.length = self.end - self.start

    def cycle(self, instant):
        return 0 if instant < self.end else (instant - self.start) // self.length

    @lru_cache(maxsize=48)
    def rows_for(self, cycle):
        if not cycle:
            return self.rows
        shift = cycle * self.length
        return {key: {**row, "opening_time": stamp(self.windows[key][0] + shift),
                      "closing_time": stamp(self.windows[key][1] + shift), "_rotation": cycle}
                for key, row in self.rows.items()}

    def project(self, instant):
        cycle = self.cycle(instant)
        return self.rows_for(cycle), self.end + self.length * cycle


def scope(row):
    key = row["i_d"]
    cycle = row.get("_rotation", 0)
    return f"{key}@{cycle}" if cycle else key


def scope_id(value):
    return int(str(value).split("@", 1)[0])


def activity_family(row):
    aid = row["i_d"]
    if aid == 260326131:
        return "anniversary-wish"
    if aid in (4001, 5082):
        return "sakura"
    if aid in (5075, 260815130):
        return "courtyard"
    kind = row.get("new_activity_type")
    if kind in (1, 3, 6, 9):
        return kind
    if kind in (10, 11, 12):
        return "festival"
    return None


def activity_calendars(rows):
    families = {}
    for row in rows:
        group = activity_family(row)
        if group is not None and row.get("opening_time") and row.get("closing_time"):
            families.setdefault(group, []).append(row)
    return {key: Calendar(series) for key, series in families.items()}


@lru_cache(maxsize=1)
def stock_activities():
    return activity_calendars(json.loads((DATA / "Activity.json").read_bytes())["activity"]["datas"])


@lru_cache(maxsize=1)
def permanent_wheels():
    return dict.fromkeys(stock_activities()[6].rows, POOL_WINDOW)


@lru_cache(maxsize=1)
def stock_themes():
    source = json.loads((DATA / "Scene.json").read_bytes())["scene_theme"]["datas"]
    return Calendar(source)


@lru_cache(maxsize=1)
def stock_arcades():
    # SeasonalMiniGames TextAsset in the verified national client bundles.
    dates = (
        (12000, "2025-09-26 05:00:00", "2025-10-27 04:59:59"),
        (12001, "2025-11-13 05:00:00", "2025-12-12 04:59:59"),
        (12002, "2025-12-25 05:00:00", "2026-01-25 04:59:59"),
        (12003, "2026-02-12 05:00:00", "2026-03-19 23:59:59"),
    )
    return Calendar({"i_d": aid, "opening_time": start, "closing_time": end} for aid, start, end in dates)


def replay_intervals(series, instant):
    cycle = series.cycle(instant)
    return {key: (row["opening_time"], row["closing_time"])
            for key, row in series.rows_for(cycle).items()} if cycle else {}


def client_dates(instant):
    activities = {}
    for series in stock_activities().values():
        activities.update(replay_intervals(series, instant))
    return activities, replay_intervals(stock_themes(), instant), replay_intervals(stock_arcades(), instant)
