"""Star-tree migration, claim history and permanent unlocks over the normal retail wire."""
import argparse
from pathlib import Path
from tempfile import TemporaryDirectory

from local_game_service import LocalGameService, MsgId, pb
from local_game_wire import receive
from local_identity import LocalIdentity
from private_badge_config import ABILITY_BY_ITEM, NODE_REWARDS
from private_badge_tree import RUN_BOX, RUN_PAGE, RUN_UNLOCK, TREE_UNLOCK, repair_run_unlock
from private_dungeons import _table
from private_entitlements import RUN_VERSION, TREE_VERSION
from private_shop import balance
from test_game_realm import login
from test_observed_initialization import call
from utils import db
from utils.pb_create import make_item


def run(state, resources):
    identity = LocalIdentity(state/"identity.sqlite3")
    slots = [identity.create_profile(k) for k in ("星云甲", "星云乙")]
    game = LocalGameService(identity, state, resources, port=0)

    def connect(index):
        sock, _, pid = login(game.port, identity.issue_ticket(*slots[index]))
        main = call(sock, "PlayerMainData")
        assert main.status == pb.StatusCode_OK
        in_bottle = main.scene_id == 100
        assert (TREE_UNLOCK in main.unlock_functions) != in_bottle
        entered = False
        markers = {TREE_UNLOCK: [], RUN_UNLOCK: []}
        while True:
            head, body = receive(sock)
            if head.msg_id == MsgId.SceneDataNotice:
                if not in_bottle:
                    break
                if not entered:
                    assert not markers[TREE_UNLOCK]
                    assert call(sock, "ChangeSceneChannel", scene_id=9999).status == pb.StatusCode_OK
                    entered = True
            if entered and head.msg_id == MsgId.PlayerUnlockFunctionNotice:
                assert TREE_UNLOCK in pb.PlayerUnlockFunctionNotice.FromString(body).unlock_functions
                break
            if head.msg_id == MsgId.PackNotice:
                for item in pb.PackNotice.FromString(body).items:
                    if item.main_item.item_id in markers:
                        markers[item.main_item.item_id].append(item.main_item.base_item.num)
        assert markers == {TREE_UNLOCK: [1], RUN_UNLOCK: [1]}, markers
        return sock, pid

    def amount(pid, item):
        with game.lock:
            held = balance(pid, item)
            return held.main_item.base_item.num if held else 0

    def pages(sock):
        response = call(sock, "AbilityBadgeList")
        assert response.status == pb.StatusCode_OK
        return {page.page: page for page in response.ability_badge_pages}

    achievement = 50101010
    seals = (301, 302, 303, 304, 305, 351, 352, 353)
    example_ability = next(iter(ABILITY_BY_ITEM.values()))
    game.start()
    try:
        a, pid = connect(0)
        b, bid = connect(1)
        with a, b:
            areas = _table("MoonStone", "stone_area_data", "scene_i_d")
            assert set(areas) == {1, 2, 3, 4, 5, 1001, 1002, 1003}
            assert sum(map(len, NODE_REWARDS.values())) == 198
            amounts = {item: amount(pid, item) for item in seals}
            own = pages(a)
            other = pages(b)
            for page, area in areas.items():
                boxes = _table("MoonStone", "stone_unlock_data")[area["unlock_i_d"]]["stone_unlock_data_group_info"]
                valid = {box["box_i_d"] for box in boxes if box.get("item_count")}
                assert valid == set(NODE_REWARDS[page])
                assert set(own[page].active_box_ids) == valid
                assert own[page] == other[page] and not own[page].is_reward
                filtered = call(a, "AbilityBadgeList", scene_id=page)
                assert list(filtered.ability_badge_pages) == [own[page]]
                ticket = amount(pid, 110)
                assert call(a, "AbilityBadgePageReward", page=page).status == pb.StatusCode_OK
                assert amount(pid, 110) == ticket + 10
                assert call(a, "AbilityBadgePageReward", page=page).status == pb.StatusCode_ABILITY_BADGE_PAGE_REWARDED
            assert not call(a, "AbilityBadgeList", scene_id=9999).ability_badge_pages
            for page, box in ((1, 31), (RUN_PAGE, RUN_BOX)):
                replay = call(a, "AbilityBadgePageBoxActive", page=page, box_id=box)
                assert replay.status == pb.StatusCode_OK and not replay.items
            assert amount(pid, RUN_UNLOCK) == 1
            assert call(a, "AbilityBadgePageBoxActive", page=1, box_id=3).status == pb.StatusCode_CFG_NOT_FOUND
            assert {item: amount(pid, item) for item in seals} == amounts
            assert amount(pid, 120000004) == 1
            for sock in (a, b):
                assert {info.ability_id for info in call(sock, "PlayerAbilityList").ability_list} == set(ABILITY_BY_ITEM.values())
            assert call(a, "AbilityBadgeAchieveReward", achieve_ids=[0]).status == pb.StatusCode_CFG_NOT_FOUND
            assert call(b, "AbilityBadgeAchieveReward", achieve_ids=[achievement]).status == pb.StatusCode_ABILITY_BADGE_ACHIEVE_NOT_COMPLETE
            with game.lock, db.conn:
                target = _table("Achieve", "achieve")[achievement]["count_param"]
                done = pb.Achieve(achieve_id=achievement, count=target)
                db.set_achieve(pid, achievement, done.SerializeToString())
            reward = call(a, "AbilityBadgeAchieveReward", achieve_ids=[achievement, achievement, 50101011])
            assert reward.status == pb.StatusCode_OK and list(reward.achieve_ids) == [achievement]
            assert amount(pid, 301) == amounts[301] + 1
            assert call(a, "AbilityBadgeAchieveReward", achieve_ids=[achievement]).status == pb.StatusCode_ABILITY_BADGE_ACHIEVE_REWARDED
            assert not any(page.is_reward for page in pages(b).values())
        with game.lock, db.conn:
            # An affected role had the node active but never got the currency-tagged unlock.
            db.conn.execute("DELETE FROM items WHERE player_id=? AND item_id=?", (pid, RUN_UNLOCK))
            db.conn.execute("DELETE FROM claimed_rewards WHERE player_id=? AND key=?", (pid, RUN_VERSION))
            assert RUN_BOX in db.get_ability_tree(pid, RUN_PAGE)

            # A partial tree must not earn sprint merely by running the repair.
            db.conn.execute("DELETE FROM items WHERE player_id=? AND item_id=?", (bid, RUN_UNLOCK))
            db.conn.execute("DELETE FROM ability_tree WHERE player_id=?", (bid,))
            repair_run_unlock(db.conn, bid)
            assert not db.get_item_detail(bid, RUN_UNLOCK)

            # Model an older account with a banked seal, a recorded claim and a raised ability.
            db.set_ability_tree(bid, 1, [31, 99999])
            db.conn.execute("DELETE FROM claimed_rewards WHERE player_id=? AND key=?", (bid, TREE_VERSION))
            db.conn.execute("INSERT INTO claimed_rewards(player_id,system,key) VALUES(?,'badge_page','1')", (bid,))
            db.conn.execute("UPDATE player_kv SET v=1 WHERE player_id=? AND ns='ability' AND k=?",
                            (bid, str(example_ability)))
            detail = make_item(301, 9, bid)
            db.set_item_detail(bid, detail.SerializeToString(), 301)
    finally:
        game.stop()

    game.start()
    try:
        a, pid = connect(0)
        b, bid = connect(1)
        with a, b:
            assert all(page.is_reward for page in pages(a).values())
            assert achievement in call(a, "AbilityBadgeList").ability_badge_reward_achieve_ids
            old = pages(b)
            assert all(set(view.active_box_ids) == set(NODE_REWARDS[page]) for page, view in old.items())
            assert {page for page, view in old.items() if view.is_reward} == {1}
            assert amount(bid, 301) == 9 and amount(pid, 301) == amounts[301] + 1
            with game.lock, db.conn:
                repair_run_unlock(db.conn, pid)
                repair_run_unlock(db.conn, pid)
            assert amount(pid, RUN_UNLOCK) == 1
            abilities = call(b, "PlayerAbilityList")
            assert len(abilities.ability_list) == 75
            assert {v.ability_id: v.level for v in abilities.ability_list}[example_ability] == 1
            statements = []
            with game.lock:
                db.conn.set_trace_callback(statements.append)
            try:
                assert call(b, "PlayerAbilityList") == abilities
            finally:
                with game.lock:
                    db.conn.set_trace_callback(None)
            assert not any(s.startswith(("INSERT", "UPDATE", "DELETE")) for s in statements)
    finally:
        game.stop()
    print("PASS native star tree: 8 pages, 198 nodes, 75 abilities, independent rewards and legacy migration.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--resources", required=True, type=Path)
    with TemporaryDirectory() as tmp:
        run(Path(tmp), parser.parse_args().resources)
