"""Count the retail minimap's permanent collection and area markers by scene."""
from collections import defaultdict

from google.protobuf.message import DecodeError
from proto import net_pb2 as pb
from utils import db
from utils.res_loader import res

_sources = ()
_index = None
_goals = None
COLLECTION_TYPES = {1:2, 3:8, 5:6, 6:1, 7:3, 8:4, 9:5}
AREA = 12


def catalog():
    global _sources, _index
    sources = (res["StoryMapPoints"], res["Scene"])
    if _sources and all(a is b for a,b in zip(sources,_sources)):
        return _index
    capacities = {}
    for row in sources[1]["scene_progress"]["datas"]:
        capacities[row["i_d"]] = {r.get("new_progress_type",0):r.get("total",0)
                                  for r in row["scene_progress_info"]}
    collectibles = defaultdict(dict)
    devices = set()
    for scene, groups in sources[0].items():
        sid = int(scene)
        for group, markers in groups.items():
            kind = int(group)
            for point in markers:
                if kind == AREA:
                    devices.add((sid,point))
                else:
                    collectibles[point][sid] = kind
    _sources, _index = sources, (capacities, collectibles, devices)
    return _index


def _get(pid, ns, key):
    row = db.conn.execute("SELECT v FROM player_kv WHERE player_id=? AND ns=? AND k=?", (pid,ns,key)).fetchone()
    return int(row[0]) if row else 0


def _put(pid, ns, key, value):
    db.conn.execute("INSERT OR REPLACE INTO player_kv(player_id,ns,k,v) VALUES(?,?,?,?)",
                    (pid,ns,key,str(value)))


def _mark(pid, scene, kind, point):
    return db.conn.execute("INSERT OR IGNORE INTO player_kv(player_id,ns,k,v) VALUES(?,?,?,?)",
                           (pid,f"map_points:{scene}",f"{kind}:{point}", "1")).rowcount


def _refresh_points(pid, scene, floor=0, *, discovered_group=None):
    caps = catalog()[0][scene]
    rows = db.conn.execute("""SELECT CAST(k AS INTEGER),COUNT(*) FROM player_kv
                             WHERE player_id=? AND ns=? GROUP BY CAST(k AS INTEGER)""",
                           (pid, f"map_points:{scene}"))
    counts = dict(rows)
    distinct = sum(min(count, caps.get(group, 0)) for group, count in counts.items())
    current = _get(pid,"ach",f"exp:{scene}")
    # An imported total can contain discoveries for which the old save has no
    # marker IDs. Only a *new live* marker advances that total. Re-importing or
    # indexing historical records supplies evidence for the existing floor.
    gained = int(0 < counts.get(discovered_group, 0) <= caps.get(discovered_group, 0))
    total = min(sum(caps.values()), max(floor, current + gained, distinct))
    if total != current:
        _put(pid,"ach",f"exp:{scene}",total)
    return total


def inherit(pid, floors, markers):
    for scene, group, item in markers:
        _mark(pid, scene, group, item)
    for scene in floors.keys() | {scene for scene, _, _ in markers}:
        _refresh_points(pid, scene, floors.get(scene, 0))


def proven_discoveries(pid):
    """Known map markers keyed by collection ID and native collection type."""
    for ns, key in db.conn.execute("SELECT ns,k FROM player_kv WHERE player_id=? AND ns LIKE 'map_points:%'", (pid,)):
        group, _, item = key.partition(":")
        if group.isascii() and group.isdecimal() and item.isascii() and item.isdecimal():
            if kind := COLLECTION_TYPES.get(int(group)):
                yield int(item), kind, int(ns.removeprefix("map_points:"))


def rebuild(pid):
    # The historical collections table has no scene column. Only an unambiguous indexed ID
    # of the correct native collection type and status constitutes recoverable evidence.
    if _get(pid,"map_points","indexed_v1"):
        return
    _, markers, devices = catalog()
    updated = set()
    for cid, kind, blob in db.conn.execute(
            "SELECT item_id,collection_type,item_blob FROM collections WHERE player_id=?", (pid,)):
        locations = markers.get(cid,{})
        if len(locations) != 1:
            continue
        (scene,group), = locations.items()
        if COLLECTION_TYPES.get(group) != kind:
            continue
        try:
            item = pb.PBCollectionRewardData.FromString(blob)
        except DecodeError:
            continue
        if item.item_id == cid and (item.status == pb.Reward or kind not in (8, 9)):
            if _mark(pid,scene,group,cid):
                updated.add(scene)
    for scene, device, blob in db.conn.execute("SELECT scene_id,area_id,area_blob FROM areas WHERE player_id=?", (pid,)):
        if (scene,device) not in devices:
            continue
        try:
            area = pb.AreaData.FromString(blob)
        except DecodeError:
            continue
        historical_reward = db.conn.execute(
            "SELECT 1 FROM claimed_rewards WHERE player_id=? AND system='area_first_unlock' AND key=?",
            (pid,str(device))).fetchone()
        if area.area_id == device and (area.area_state == pb.AreaData.Unlock or historical_reward):
            if _mark(pid,scene,AREA,device):
                updated.add(scene)
    for scene in updated:
        _refresh_points(pid, scene)
    _put(pid,"map_points","indexed_v1",1)


def points(pid, scene):
    rebuild(pid)
    return _get(pid,"ach",f"exp:{scene}")


def percent(pid, scene):
    total = sum(catalog()[0].get(scene, {}).values())
    return min(10000, 10000 * points(pid, scene) // total) if total else 0


def _scene_goals(scene):
    from utils.achievement_dates import definitions
    global _goals
    targets, _ = definitions()
    if _goals is None or _goals[0] is not targets:
        indexed = defaultdict(list)
        for key, row in res.index("Achieve", "achieve").items():
            params = row.get("param", ())
            if key in targets and row.get("new_achieve_condition") == 113 and len(params) == 1:
                indexed[params[0]].append((key, targets[key]))
        _goals = targets, indexed
    return _goals[1].get(scene, ())


def _record(session, scene, kind, point):
    pid = session.player_id
    if not _mark(pid,scene,kind,point):
        return
    before = _get(pid,"ach",f"exp:{scene}")
    total = _refresh_points(pid, scene, discovered_group=kind)
    if total > before and (goals := _scene_goals(scene)):
        from private_dungeons import report
        capacity = sum(catalog()[0][scene].values())
        previous, value = 10000 * before // capacity, 10000 * total // capacity
        # Historical floor may already qualify. Stamp only the thresholds crossed here.
        report(session, ((key, target) for key, target in goals if previous < target <= value))


def collectible(item):
    return catalog()[1].get(item,{})


def collected(session, item, collection_type):
    if session.dungeon[0]:
        return
    scene = session.scene_id
    group = collectible(item).get(scene)
    if group is not None and COLLECTION_TYPES[group] == collection_type:
        _record(session,scene,group,item)
        from private_story_objectives import explored
        explored(session,scene)


def device_opened(session, device):
    scene = session.scene_id
    if not session.dungeon[0] and (scene,device) in catalog()[2]:
        _record(session,scene,AREA,device)
        from private_story_objectives import explored
        explored(session,scene)
