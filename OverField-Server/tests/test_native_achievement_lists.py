"""Two native clients query authored area/character achievement IDs and independent saved progress."""
import argparse
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from local_game_service import LocalGameService, pb
from local_identity import LocalIdentity
from network.msg_id import MsgId
from private_dungeons import _table, report
from private_map_progress import catalog as maps
from save_import_data import project
from save_import_gameplay import restore, validate
from save_import_service import restore_prior, snapshot
from test_game_realm import join, login
from test_native_gacha import call
from utils import db
from utils.pb_create import make_item


def test_migrated_history(game, a, player, b, peer):
    blue = 401003
    goals = {key: _table("Achieve", "achieve")[key]["count_param"] for key in range(44010030, 44010038)}
    source_stamp = 1760976000
    observed = source_stamp + 86400
    book_goal, level_goal, date_unknown = 60010021, 60010012, 60010031

    def character(sock):
        return call(sock, "GetCharacterAchievementList", 33, character_id=blue)

    def book(sock):
        return call(sock, "GetAchieveOneGroup", 34, group_id=60010000).current_group_achieve_info

    def frame(name, **data):
        return {"name": name, "frames": [{"ok": True, "decoded": {"status": 1, **data}}]}

    crystals = sorted(key for key, locations in maps()[1].items() if locations == {1: 3})[:100]
    assert len(crystals) == 100
    source = {"format": "overfield-snapshot/1", "decoded": {
        "login": frame("PlayerLoginRsp", server_time_ms=observed * 1000),
        "map": frame("SceneProcessListRsp", scene_process_list=[{"scene_id": 1, "process": 439}]),
        "discoveries": frame("GetCollectItemIdsRsp", item_ids=[*crystals, crystals[0], 123]),
        "main": frame("PlayerMainDataRsp", level=1, player_id=9100, characters=[{
            "character_id": blue, "level": 1, "max_level": 20, "reward_index_lst": list(range(1, 9)),
            "rewarded_achievement_id_lst": [44010030, 41010010]}]),
        "blue": frame("GetCharacterAchievementListRsp", character_id=blue, has_rewarded_ids=[9, 10, 999],
                      character_achievement_lst=[{"achieve_id": 44010037, "count": 2}]),
        "book": frame("GetAchieveOneGroupRsp", current_group_achieve_info={"group_id": 60010000,
            "rewarded_achieve_id_lst": [book_goal], "finish_achieve_lst": [
                {"achieve_id": book_goal, "finish_time": source_stamp},
                {"achieve_id": level_goal, "finish_time": 0},
                {"achieve_id": date_unknown, "finish_time": 2**62}]}),
        "notice": frame("AchieveFinishNotice", finish_info={"achieve_id": book_goal, "finish_time": source_stamp + 3600}),
        "partial_book": frame("GetAchieveOneGroupRsp", current_group_achieve_info={"group_id": 60020000,
           "achieve_lst": [{"achieve_id": 60020041, "count": 34000}]}),
        "groups": frame("GetAchieveGroupListRsp", rewarded_group_id_lst=[60080000])}}
    with game.lock, db.conn:
        plan, counts = validate(project(source))
        assert counts["纪念日进度"] == counts["成就获得日期"] == 1
        assert counts["地图探索进度"] == 1 and counts["地图已发现点位"] == 100
        assert plan["character_achievements"] == [[blue, [44010030], list(range(1, 11)), [(44010037, 2)]]]
        baseline = snapshot(db.conn, player)
        restore(player, plan)
        applied = snapshot(db.conn, player)
        assert applied["achieve_finish", book_goal] == source_stamp
        assert applied["achieve_one", book_goal] == applied["achieve_group", 60080000] == 0
        assert applied["achieve_first_observed", 60030011] == observed
        for kind, key in applied.keys() | baseline.keys():
            if applied.get((kind, key)) != baseline.get((kind, key)):
                restore_prior(db.conn, player, kind, key, baseline.get((kind, key)))
        assert snapshot(db.conn, player) == baseline
        restore(player, plan)
        assert snapshot(db.conn, player) == applied
    current_map = call(a, "GetAchieveOneGroup", 34, group_id=60030000).current_group_achieve_info
    map_counts = {row.achieve_id: row.count for row in current_map.achieve_lst}
    assert map_counts == {60030011: 5000, 60030012: 8000, 60030013: 9627,
                          60030031: 100, 60030032: 100, 60030033: 100,
                          60030101: 1, 60030102: 1}, map_counts
    assert {row.achieve_id: row.finish_time for row in current_map.finish_achieve_lst} == dict.fromkeys(
        (60030011, 60030012, 60030031), observed)
    assert call(a, "GetOneAchieveAward", 39, achieve_id=60030012).status == pb.StatusCode_OK
    assert call(a, "GetOneAchieveAward", 39, achieve_id=60030012).status == pb.StatusCode_REPEAT_GET_REWARD
    second = call(a, "GetAchieveOneGroup", 34, group_id=60020000).current_group_achieve_info
    assert {row.achieve_id: row.count for row in second.achieve_lst}[60020041] == 34000
    assert not call(b, "GetAchieveOneGroup", 34, group_id=60030000).current_group_achieve_info.achieve_lst
    restored = character(a)
    assert {row.achieve_id: row.count for row in restored.character_achievement_lst} == goals
    assert list(restored.rewarded_id_lst) == list(goals) and list(restored.has_rewarded_ids) == list(range(1, 11))
    assert not restored.is_unlocked_payment
    retry = call(a, "GetCharacterAchievementBadgeAward", 36, character_id=blue, achievement_id=44010037)
    assert retry.status == pb.StatusCode_OK and not retry.update_items
    assert list(retry.rewarded_achievement_id_lst) == list(goals)
    assert {row.achieve_id: row.count for row in retry.achieves} == goals
    retry = call(a, "GetCharacterAchievementAward", 37, character_id=blue, reward_index=8)
    assert retry.status == pb.StatusCode_OK and not retry.items

    with game.lock, db.conn:
        db.add_character(peer, blue)
        medals = make_item(54103, 11, peer)
        db.set_item_detail(peer, medals.SerializeToString(), 54103)
    assert not character(b).rewarded_id_lst
    with game.lock, db.conn:
        slot, = db.conn.execute("SELECT slot FROM private_slots WHERE player_id=?", (peer,)).fetchone()
        db.conn.execute("INSERT INTO private_import_receipt VALUES (?,?,?,?,?,?)", (slot, peer, "legacy", "{}", "applied", 1))
    legacy = character(b)
    assert {row.achieve_id: row.count for row in legacy.character_achievement_lst} == goals
    assert list(legacy.rewarded_id_lst) == list(goals) and not legacy.has_rewarded_ids
    assert call(b, "GetCharacterAchievementAward", 37, character_id=blue, reward_index=8).status == pb.StatusCode_OK
    retry = call(b, "GetCharacterAchievementAward", 37, character_id=blue, reward_index=8)
    assert retry.status == pb.StatusCode_OK and not retry.items

    messages = []
    session = SimpleNamespace(player_id=player, send=lambda message, data, _seq: messages.append((message, data)))
    new_stamp = 1761580800
    with game.lock, db.conn:
        db.set_achieve(player, date_unknown, pb.Achieve(achieve_id=date_unknown, count=1).SerializeToString(), record_finish=False)
        with patch("utils.achievement_dates.time", return_value=new_stamp):
            report(session, [(level_goal, 14)])
            report(session, [(level_goal, 15)])
        with patch("utils.achievement_dates.time", return_value=new_stamp + 7200):
            report(session, [(level_goal, 17)])
    finishes = [data.finish_info for message, data in messages if message == MsgId.AchieveFinishNotice]
    assert [(notice.achieve_id, notice.finish_time) for notice in finishes] == [(level_goal, new_stamp)]
    info = book(a)
    dates = {entry.achieve_id: entry.finish_time for entry in info.finish_achieve_lst}
    assert dates[book_goal] == source_stamp and dates[level_goal] == new_stamp and dates[date_unknown] > 0
    assert book_goal in info.rewarded_achieve_id_lst
    assert all(row.achieve_id not in (book_goal, date_unknown, level_goal) for row in book(b).finish_achieve_lst)
    assert call(a, "GetOneAchieveAward", 39, achieve_id=book_goal).status == pb.StatusCode_REPEAT_GET_REWARD
    with game.lock, db.conn:
        db.conn.execute("UPDATE players SET level=50 WHERE player_id=?", (peer,))
    legacy_book = call(b, "GetAchieveOneGroup", 34, group_id=60020000).current_group_achieve_info
    assert {row.achieve_id: row.count for row in legacy_book.achieve_lst} == {60020011:25,60020012:30,60020013:35}
    assert {row.achieve_id for row in legacy_book.finish_achieve_lst} == {60020011,60020012,60020013}
    return info


def run(root, resources):
    accounts = LocalIdentity(root / "identity.sqlite3")
    profiles = [accounts.create_profile(label) for label in ("成就甲","成就乙")]
    game = LocalGameService(accounts,root,resources,port=0)
    hero = 101001

    def connect(profile):
        sock, _, pid = login(game.port, accounts.issue_ticket(*profile))
        main, _ = join(sock)
        return sock, pid, main

    def character(sock,char=hero):
        return call(sock,"GetCharacterAchievementList",20,character_id=char)

    def area(sock,device):
        return call(sock,"AreaAchieveList",21,area_id=device)

    def values(rows):
        return {v.achieve_id:v.count for v in rows}

    game.start()
    try:
        a, pid, _ = connect(profiles[0])
        b, peer, _ = connect(profiles[1])
        with a, b:
            first = character(a)
            initial = values(first.character_achievement_lst)
            assert first.status == pb.StatusCode_OK and len(initial) == 8
            assert initial[41010014] == 1 and initial[41010016] == initial[41010010] == 0
            assert character(a,0).status == character(b,987654321).status == pb.StatusCode_CharNotExist
            assert not area(a,101).achieves and area(a,101).status == pb.StatusCode_OK
            assert area(a,987654321).status == pb.StatusCode_BAD_REQ
            default = area(a,1001)
            assert default.status==pb.StatusCode_OK and values(default.achieves)=={10111:0,10112:0,10113:0}
            # Historical facts for a single role, including old-community payout receipts.
            with game.lock, db.conn:
                char = pb.Character.FromString(db.get_characters(pid,hero)[0])
                char.level, char.max_level, char.star = 47, 60, 2
                char.reward_index_lst.append(1)
                char.rewarded_achievement_id_lst.append(41010014)
                char.is_unlock_payment=True
                db.set_character(pid,hero,char.SerializeToString())
                for ns, key in (("chr_achieve",f"{hero}:2"),("chr_badge",f"{hero}:41010010")):
                    db.conn.execute("INSERT INTO claimed_rewards(player_id,system,key) VALUES(?,?,?)",(pid,ns,key))
                for aid,n in ((41010016,7),(41010017,3),(10121,15)):
                    db.set_achieve(pid,aid,pb.Achieve(achieve_id=aid,count=n).SerializeToString())
                # One real document belongs to this area. An older scene-wide total of
                # fifteen cannot stand in for the two other documents at this device.
                doc = pb.PBCollectionRewardData(item_id=10101015, status=pb.NotReward)
                db.set_collection(pid,doc.item_id,1,doc.SerializeToString())
                for scene,device,tier in ((1,1001,2),(3,3001,2),(6,3001,1)):
                    db.set_area(pid,scene,device,pb.AreaData(area_id=device,level=tier).SerializeToString())
            got=character(a)
            progress=values(got.character_achievement_lst)
            assert progress=={41010010:5,41010011:2,41010012:47,41010013:2,
                              41010014:20,41010015:40,41010016:7,41010017:3}
            assert list(got.has_rewarded_ids)==[1,2] and list(got.rewarded_id_lst)==[41010010,41010014]
            assert got.is_unlocked_payment and not first.is_unlocked_payment
            assert values(character(b).character_achievement_lst)==initial
            assert not character(b).has_rewarded_ids and not character(b).rewarded_id_lst
            stage2=values(area(a,1001).achieves)
            assert stage2=={10121:1,10122:0,10123:0}
            assert area(b,1001)==default
            assert area(a,3001).status==pb.StatusCode_BAD_REQ
            assert call(a,"ChangeSceneChannel",22,scene_id=3).status==pb.StatusCode_OK
            assert area(a,3001).status==pb.StatusCode_OK and area(a,3001).achieves
            assert area(b,3001).status==pb.StatusCode_OK
            with game.lock:
                unchanged=db.get_characters(pid,hero)[0]
            for _ in range(2):
                assert character(a)==got
            with game.lock:
                assert unchanged==db.get_characters(pid,hero)[0]
            book = test_migrated_history(game, a, pid, b, peer)
    finally:
        game.stop()
    game.start()
    try:
        a, _, roster=connect(profiles[0])
        b, _, peer_roster=connect(profiles[1])
        with a,b:
            assert character(a)==got and values(area(a,1001).achieves)==stage2
            heroes = {actor.character_id: actor for actor in roster.characters}
            assert list(heroes[hero].reward_index_lst) == [1,2]
            assert list(heroes[hero].rewarded_achievement_id_lst) == list(got.rewarded_id_lst)
            assert heroes[401003].rewarded_achievement_id_lst == character(a,401003).rewarded_id_lst
            assert next(c for c in peer_roster.characters if c.character_id==401003).rewarded_achievement_id_lst == character(b,401003).rewarded_id_lst
            assert values(character(b).character_achievement_lst)==initial and area(b,1001)==default
            assert call(a, "GetAchieveOneGroup", 34, group_id=60010000).current_group_achieve_info == book
    finally:
        game.stop()
    print("PASS area tiers, character facts and inherited medals, imported and live achievement dates, undo, role isolation and restart.")


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--resources",type=Path,required=True)
    with TemporaryDirectory() as state:
        run(Path(state),parser.parse_args().resources)
