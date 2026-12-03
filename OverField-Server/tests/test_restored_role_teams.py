"""Exercise restored actors through native login, formation, expeditions and a saved account."""
import argparse
from contextlib import closing
from itertools import permutations
from pathlib import Path
import sqlite3

from hidden_characters import BODY_DONORS, ROLES
from local_game_service import LocalGameService, pb
from local_identity import LocalIdentity
from test_game_realm import join_after_intro, login, temporary_realm
from test_native_permanent_codes import ITEMS, redeem
from test_observed_initialization import call
from utils.res_loader import res


def team_ids(team):
    return tuple(getattr(team, f"char{i}").char_id for i in (1, 2, 3))


def check_realm(root, resources):
    identity = LocalIdentity(root / "identity.sqlite3")
    profile = identity.create_profile("原画与编队")
    game = LocalGameService(identity, root, resources, port=0)
    version = "4600-01-01-00-00-00"
    keys = tuple(ROLES)
    saved_team = (keys[2], keys[0], keys[-1])
    database = root / "game.sqlite"

    def enter(build=version):
        sock, _, pid = login(game.port, identity.issue_ticket(*profile), resource_version=build)
        main, scene = join_after_intro(sock)
        return sock, pid, main, scene

    game.start()
    try:
        sock, pid, main, _ = enter()
        with sock:
            actors = {r.character_id:r for r in main.characters}
            assert len(actors) == 36 and set(keys) | set(BODY_DONORS) <= actors.keys()
            catalog = res.index("Character", "character")
            for key, (donor, body) in ROLES.items():
                row = catalog[key]
                expected = f"Model/Character/Character_{body:02}/Character_{body:02}" if body else catalog[donor]["asset_full_name"]
                assert row["asset_full_name"] == expected and row["default_weapon_i_d"]
                assert [r.skill_id for r in actors[key].character_skill_list[:3]] == [
                    *row["spell_i_ds"][:2], row["ex_spell_i_ds"][0]]
                assert actors[key].equipment_presets[0].weapon
            for key, donor in BODY_DONORS.items():
                assert catalog[key]["is_show"]
                assert catalog[key]["asset_full_name"] == catalog[donor]["asset_full_name"]

            # All three positions and every ordering of distinct restored members.
            for a, b, c in permutations(keys, 3):
                assert call(sock, "UpdateTeam", char1=a, char2=b, char3=c).status == pb.StatusCode_OK
            for i, leader in enumerate(keys):
                order = (leader, keys[(i+1) % len(keys)], keys[(i+2) % len(keys)])
                result = call(sock, "DungeonEnter", dungeon_id=11101,
                              char1=order[0], char2=order[1], char3=order[2])
                assert result.status == pb.StatusCode_OK and team_ids(result.team) == order
                assert call(sock, "DungeonExit").status == pb.StatusCode_OK
            assert call(sock, "UpdateTeam", char1=saved_team[0], char2=saved_team[1],
                        char3=saved_team[2]).status == pb.StatusCode_OK
        game.stop()
        # r13.19 had no migration receipt. Also emulate a partially authored imported actor.
        with closing(sqlite3.connect(database)) as conn, conn:
            conn.execute("DELETE FROM claimed_rewards WHERE player_id=? AND system='private_entitlements' "
                         "AND key='restored-roster-v1'", (pid,))
            conn.execute("DELETE FROM characters WHERE player_id=? AND character_id=?", (pid, keys[1]))
            old = pb.Character.FromString(conn.execute(
                "SELECT character_blob FROM characters WHERE player_id=? AND character_id=?", (pid, keys[0])).fetchone()[0])
            old.level = 17
            old.character_skill_list[1].ClearField("skill_id")
            old.character_skill_list[1].skill_level = 5
            conn.execute("UPDATE characters SET character_blob=? WHERE player_id=? AND character_id=?",
                         (old.SerializeToString(), pid, keys[0]))
        game.start()
        legacy, _, main, scene = enter("")
        with legacy:
            assert not (set(keys) | set(BODY_DONORS)) & {r.character_id for r in main.characters}
            assert (main.team.char1, main.team.char2, main.team.char3) == (101001, 0, 0)
            assert team_ids(scene.data.players[0].team) == (101001, 0, 0)
            assert call(legacy, "UpdateTeam", char1=saved_team[0]).status == pb.StatusCode_CharNotExist
            assert call(legacy, "DungeonEnter", dungeon_id=11101, char1=saved_team[0]).status == pb.StatusCode_BAD_REQ
        restored, _, main, scene = enter()
        with restored:
            assert team_ids(scene.data.players[0].team) == saved_team
            assert (main.team.char1, main.team.char2, main.team.char3) == saved_team
            actors = {r.character_id:r for r in main.characters}
            assert len(actors) == 36 and actors[keys[0]].level == 17
            assert actors[keys[0]].character_skill_list[1].skill_level == 5
            assert all(s.skill_id for s in actors[keys[0]].character_skill_list[:3])
            # A returning player can still recover a missing actor through the existing one-click code.
            with game.storage_lock, closing(sqlite3.connect(database)) as conn, conn:
                conn.execute("DELETE FROM characters WHERE player_id=? AND character_id=?", (pid, keys[1]))
            assert redeem(restored, ITEMS, 741)[0].status == pb.StatusCode_OK
            assert redeem(restored, ITEMS, 742)[0].status == pb.StatusCode_REDEMPTION_CODE_USED
        sock, _, final, _ = enter()
        with sock:
            assert len(final.characters) == 36 and keys[1] in {r.character_id for r in final.characters}
    finally:
        game.stop()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--resources", type=Path, required=True)
    with temporary_realm() as root:
        check_realm(root, parser.parse_args().resources)
    print("PASS 36 actors, seven donors/actors, 210 ordered formations, seven dungeon leaders, "
          "legacy fallback, saved formation and one-time roster recovery.")
