"""Permanent world completion is additive, transactional, personal and visible to stock queries."""
import argparse
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from local_game_service import LocalGameService, pb
from local_identity import LocalIdentity
from private_completion_world import complete_world
from private_gameplay_transaction import GameplayWrite
from private_map_progress import catalog
from test_game_realm import join, login
from test_native_gacha import call
from utils import db
from utils.achievement_dates import NAMESPACE, OBSERVED
from utils.res_loader import res


def run(root, resources):
    ident = LocalIdentity(root/"identity.sqlite3")
    profiles = [ident.create_profile(x) for x in ("永久解锁","保留原档")]
    game = LocalGameService(ident, root, resources, port=0)

    def connect(profile):
        sock, _, player = login(game.port, ident.issue_ticket(*profile))
        join(sock)
        return sock, player

    def apply(player):
        pending = GameplayWrite(player)
        complete_world(SimpleNamespace(player_id=player), pending)
        return pending

    def get(sock, name, **fields):
        return call(sock, name, 31, **fields)

    game.start()
    try:
        a, player = connect(profiles[0])
        b, other = connect(profiles[1])
        with a, b, game.lock, db.conn:
            key, stamp = 60010021, 1760976000
            old_count = 100000
            raw = pb.Achieve(achieve_id=key,count=old_count).SerializeToString()
            db.set_achieve(player, key, raw, record_finish=False)
            db.conn.execute("INSERT INTO player_kv VALUES(?,?,?,?)", (player, OBSERVED, str(key), stamp))
            db.conn.execute("INSERT OR REPLACE INTO claimed_rewards VALUES(?,'achieve_one',?,?)", (player,str(key),stamp))
            score = pb.ChallengeData(challenge_id=100001, state=pb.Finish, use_time=19001, star=3)
            db.set_challenge(player,1,100001,score.SerializeToString())
            db.conn.execute("SAVEPOINT preview")
            assert apply(player).notices
            db.conn.execute("ROLLBACK TO preview")
            db.conn.execute("RELEASE preview")
            assert not db.get_challenge(player,1,100002)
            assert apply(player).notices
            assert not apply(player).notices
            assert db.get_achieve(player,key) == raw
            assert db.get_challenge(player,1,100001) == score.SerializeToString()
            assert db.conn.execute("SELECT claim_time FROM claimed_rewards WHERE player_id=? AND system='achieve_one' AND key=?",
                                   (player,str(key))).fetchone() == (stamp,)
            assert db.conn.execute("SELECT v FROM player_kv WHERE player_id=? AND ns IN (?,?) AND k=?",
                                   (player,NAMESPACE,OBSERVED,str(key))).fetchall() == [(stamp,)]
            assert not db.conn.execute("SELECT 1 FROM realm_riddle_daily WHERE player IN (?,?)",(other,player)).fetchone()
            assert not db.conn.execute("SELECT 1 FROM pc_abyss_scores WHERE player=?",(player,)).fetchone()
        game.stop()
        game.start()
        a, _ = connect(profiles[0])
        b, _ = connect(profiles[1])
        with a,b:
            scenes = get(a,"SceneProcessList").scene_process_list
            assert {s.scene_id:s.process for s in scenes} == {s:sum(groups.values()) for s,groups in catalog()[0].items()
                                                              if sum(groups.values())}
            assert 11001001 in get(a,"GetCollectMoonInfo",scene_id=1).collected_moon_ids
            assert 11001001 not in get(b,"GetCollectMoonInfo",scene_id=1).collected_moon_ids
            assert get(a,"ChangeSceneChannel",scene_id=1).status == pb.StatusCode_OK
            assert not get(a,"CollectMoon",moon_id=11001001).rewards
            assert get(a,"Collecting",item_id=10801001).status == pb.StatusCode_ALREADY_COLLECTED
            assert get(a,"AreaLevelUp",area_id=1001).status == pb.StatusCode_AREA_LEVEL_LIMIT
            cleared = get(a,"DungeonView",dungeon_id=11101)
            assert cleared.dungeon_data.finish_times and cleared.dungeon_data.all_task_finished and cleared.task_data_lst
            assert get(a,"DungeonTaskFinishReward",dungeon_id=11101).status == pb.StatusCode_REPEAT_GET_REWARD
            assert not get(b,"DungeonView",dungeon_id=11101).dungeon_data.finish_times
            ranked = get(a,"ChallengeFriendRank").self_challenge.challenge_infos
            assert [(row.challenge_id,row.use_time) for row in ranked] == [(100001,19001)]
            group = get(a,"GetAchieveOneGroup",group_id=60010000)
            assert group.is_reward and key in group.current_group_achieve_info.rewarded_achieve_id_lst
            records = get(a,"GetCharacterAchievementList",character_id=101001)
            assert records.status == pb.StatusCode_OK and records.rewarded_id_lst
            assert set(records.rewarded_id_lst) == {r.achieve_id for r in records.character_achievement_lst}
            assert not records.is_unlocked_payment
            cfg = res.index("Character","character")[101001]
            tiers = res.index("Character","character_achieve_reward")[cfg["achieve_reward_i_d"]]["achieve_reward_info"]
            assert set(records.has_rewarded_ids) == {r["num"] for r in tiers if r.get("reward_item_i_d")
                                                    and not r.get("new_reward_price_type")}
    finally:
        game.stop()
    print("PASS world completion, rollback and replay, dated achievements, character medals, personal map records and real scores.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--resources", type=Path, required=True)
    with TemporaryDirectory() as root:
        run(Path(root), parser.parse_args().resources)
