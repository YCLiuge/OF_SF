"""Complete the first native world-level trial and keep unlocked tiers across difficulty changes."""
import argparse
import sqlite3
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from local_game_service import LocalGameService, pb
from local_identity import LocalIdentity
from test_native_gacha import call
from test_game_realm import join, login
from utils import db


def run(root, resources):
    identity = LocalIdentity(root / "identity.sqlite3")
    first, second = (identity.create_profile(name) for name in ("世界试炼甲", "世界试炼乙"))
    game = LocalGameService(identity, root, resources, port=0)
    game.start()
    try:
        sock, _, pid = login(game.port, identity.issue_ticket(*first))
        peer, _, other = login(game.port, identity.issue_ticket(*second))
        with sock, peer:
            assert join(sock)[0].world_level == 0
            assert join(peer)[0].world_level == 0
            with game.lock, db.conn:
                db.set_players_info(pid, "level", 24)
            listed = call(sock, "WorldLevelAchieveList", 10)
            assert list(listed.unlock_world_levels) == [0]
            assert {a.achieve_id: a.count for a in listed.achieves}[16000201] == 24
            assert call(sock, "ChangeWorldLevel", 11, world_level=1).status == pb.StatusCode_WORLD_LEVEL_LOCKED
            assert call(sock, "UnlockWorldLevel", 12, world_level=0).status == pb.StatusCode_OK
            assert call(sock, "ChangeWorldLevel", 40, world_level=6).status == pb.StatusCode_BAD_REQ
            assert call(sock, "UnlockWorldLevel", 41, world_level=6).status == pb.StatusCode_BAD_REQ
            assert call(sock, "UnlockWorldLevel", 13, world_level=3).status == pb.StatusCode_WORLD_LEVEL_LOCKED
            assert call(sock, "DungeonEnter", 14, dungeon_id=950001, char1=101001).status == pb.StatusCode_OK
            assert call(sock, "DungeonFinish", 15).dungeon_data.finish_times == 1
            call(sock, "DungeonExit", 16)
            assert call(sock, "UnlockWorldLevel", 17, world_level=1).status == pb.StatusCode_WORLD_LEVEL_ACHIEVE_NOT_FINISH
            with game.lock, db.conn:
                db.set_players_info(pid, "level", 25)
            first_unlock = call(sock, "UnlockWorldLevel", 18, world_level=1)
            assert first_unlock.status == pb.StatusCode_OK and first_unlock.world_level == 1
            assert call(sock, "UnlockWorldLevel", 19, world_level=1).status == pb.StatusCode_OK
            selected = call(sock, "ChangeWorldLevel", 20, world_level=0)
            assert selected.status == pb.StatusCode_OK and selected.world_level == 0
            assert call(sock, "ChangeWorldLevel", 20, world_level=0) == selected
            assert call(sock, "ChangeWorldLevel", 21, world_level=0).status == pb.StatusCode_WORLD_LEVEL_NOW_IN
            assert list(call(sock, "WorldLevelAchieveList", 22).unlock_world_levels) == [0, 1]
            assert list(call(peer, "WorldLevelAchieveList", 23).unlock_world_levels) == [0]
            # An older database can already have a high selected tier, without an unlock ledger.
            with game.lock, db.conn:
                db.set_players_info(other, "world_level", 4)
            assert call(peer, "ChangeWorldLevel", 24, world_level=1).status == pb.StatusCode_OK
            assert list(call(peer, "WorldLevelAchieveList", 25).unlock_world_levels) == [0, 1, 2, 3, 4]
            with game.lock, db.conn:
                db.set_players_info(other, "world_level", 6)
                db.conn.execute("UPDATE player_kv SET v=6 WHERE player_id=? AND ns='world_level' AND k='highest'", (other,))
        game.stop()
        # Exercise player creation on databases that still declare DEFAULT 1.
        with closing(sqlite3.connect(root / "game.sqlite")) as previous, previous:
            previous.execute("ALTER TABLE players RENAME COLUMN world_level TO previous_world_level")
            previous.execute("ALTER TABLE players ADD COLUMN world_level INTEGER DEFAULT 1")
            previous.execute("UPDATE players SET world_level=previous_world_level")
        game.start()
        new_player = identity.create_profile("旧库新队长")
        fresh, _, _ = login(game.port, identity.issue_ticket(*new_player))
        with fresh:
            assert join(fresh)[0].world_level == 0
        sock, _, _ = login(game.port, identity.issue_ticket(*first))
        with sock:
            main, _ = join(sock)
            assert main.world_level == 0
            assert list(call(sock, "WorldLevelAchieveList", 26).unlock_world_levels) == [0, 1]
            assert call(sock, "ChangeWorldLevel", 27, world_level=1).world_level == 1
        peer, _, _ = login(game.port, identity.issue_ticket(*second))
        with peer:
            assert join(peer)[0].world_level == 5
            assert list(call(peer, "WorldLevelAchieveList", 28).unlock_world_levels) == list(range(6))
            lower = call(peer, "ChangeWorldLevel", 29, world_level=0)
            higher = call(peer, "ChangeWorldLevel", 30, world_level=5)
            assert lower.status == higher.status == pb.StatusCode_OK
            assert (lower.world_level, higher.world_level) == (0, 5)
        for profile, selected in ((first, 1), (second, 5)):
            reconnected, _, _ = login(game.port, identity.issue_ticket(*profile), reconnect=True)
            with reconnected:
                assert join(reconnected)[0].world_level == selected
    finally:
        game.stop()
    print("PASS native world-level trial, captain gates, tier switch, replay, old saves, player isolation and restart.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--resources", type=Path, required=True)
    args = parser.parse_args()
    with TemporaryDirectory() as temp:
        run(Path(temp), args.resources)
