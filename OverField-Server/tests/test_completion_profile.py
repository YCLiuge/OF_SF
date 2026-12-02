"""Full-save opt-in across native profile gates and previously customized saves."""
import argparse
from pathlib import Path
from tempfile import TemporaryDirectory

from local_game_service import LocalGameService, MsgId, pb
from local_identity import LocalIdentity
from test_game_realm import join, login
from test_native_gacha import call


def run(root, resources):
    from handlers.Tutorial import EVENTS, completed_phases
    from private_archive import get_value, set_value
    from private_completion_profile import complete_profile
    from private_entitlements import playable_characters
    from private_gameplay_transaction import GameplayWrite
    from private_world_levels import state
    from utils import db
    from utils.res_loader import res

    ident = LocalIdentity(root / "identity.sqlite3")
    account = ident.create_profile("档案队长")
    game = LocalGameService(ident, root, resources, port=0)
    game.start()
    try:
        client, _, pid = login(game.port, ident.issue_ticket(*account))
        with client:
            join(client)
            with game.lock, db.conn:
                session = game.active[account[0]]
                played = 101001
                missing = max(playable_characters() - {played})
                db.conn.execute("DELETE FROM characters WHERE player_id=? AND character_id=?", (pid, missing))
                kept = db.get_characters(pid, played)[0]
                outfit = res.index("Character", "character")[missing]["cloth_i_d"]
                customized = pb.ItemDetail.FromString(db.get_item_detail(pid, outfit))
                customized.main_item.outfit.dye_schemes.add().is_un_lock = True
                db.set_item_detail(pid, customized.SerializeToString(), outfit)
                db.conn.execute("DELETE FROM items WHERE player_id=? AND item_id=100000021", (pid,))
                db.conn.execute("UPDATE players SET level=42,exp=37,world_level=0 WHERE player_id=?", (pid,))
                db.set_players_info(pid, "unlock_functions", [94001])
                db.conn.execute("INSERT OR REPLACE INTO player_kv VALUES(?,'tutorial','2',7)", (pid,))
                db.conn.execute("INSERT OR REPLACE INTO player_kv VALUES(?,'tutorial','ids',?)", (pid, b"2,713"))
                set_value(pid, "BeginnerGuideKey", "1100,1002;1999")
                set_value(pid, "BlessingTreeTutotal", "")
                set_value(pid, "CustomPreference", "saved")
                currency = db.get_item_detail(pid, 101000004)
                settled = GameplayWrite(pid)
                complete_profile(session, settled)
                settled.balances.flush(settled.pack)
                assert state(pid) == (50, 0, 5) and db.get_players_info(pid, "exp")[0] == 37
                assert [msg for msg, _ in settled.notices].count(MsgId.PlayerLevelExpNotice) == 1
                functions = db.get_players_info(pid, "unlock_functions")[0]
                assert set(functions) == {94001} | res.index("PlayerUnlock", "player_unlock").keys()
                assert pb.ItemDetail.FromString(db.get_item_detail(pid, 100000021)).main_item.base_item.num == 1
                assert db.get_item_detail(pid, 101000004) == currency
                assert db.get_characters(pid, played)[0] == kept and db.get_characters(pid, missing)
                assert db.get_item_detail(pid, outfit) == customized.SerializeToString()
                assert completed_phases(pid) == {713} | EVENTS.keys()
                assert db.conn.execute("SELECT scene FROM private_locations WHERE player_id=?",
                                       (pid,)).fetchone()[0] == 9999
                assert db.conn.execute("SELECT v FROM player_kv WHERE player_id=? AND ns='tutorial' AND k='2'",
                                       (pid,)).fetchone()[0] == 7
                assert get_value(pid, "BeginnerGuideKey") == "1100,1002,1999,1001,1003;"
                assert get_value(pid, "BlessingTreeTutotal") == "1"
                assert get_value(pid, "CustomPreference") == "saved"
                set_value(pid, "BeginnerGuideKey", "1002;1003,1777")
                db.conn.execute("UPDATE players SET level=55,exp=178 WHERE player_id=?", (pid,))
                replay = GameplayWrite(pid)
                complete_profile(session, replay)
                assert not replay.pack.items and not replay.notices and not replay.balances.items
                assert tuple(db.get_players_info(pid, "level,exp")) == (55, 178)
            archive = call(client, "GetArchiveInfo", 21, key="BeginnerGuideKey")
            assert archive.status == pb.StatusCode_OK and archive.value == "1100,1002,1999,1001,1003,1777;"
            assert call(client, "Tutorial", 22, tutorial_id=18).status == pb.StatusCode_OK
            assert call(client, "ChangeSceneChannel", 23, scene_id=9999).status == pb.StatusCode_OK
            assert call(client, "GetArchiveInfo", 24, key="CustomPreference").value == "saved"
    finally:
        game.stop()
    print("PASS full profile level, difficulty selection, real tutorial gates, additive roster and customized save.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--resources", required=True, type=Path)
    with TemporaryDirectory() as directory:
        run(Path(directory), parser.parse_args().resources)
