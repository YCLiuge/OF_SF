"""Verify permanent national capsule and recruit pools in calendar mode."""
import argparse
from datetime import datetime
from pathlib import Path
import struct
from tempfile import TemporaryDirectory
from unittest.mock import patch

from client_build_catalog import EVENING_PATCH, NOVEMBER_PATCH, PATCH
from local_game_service import LocalGameService, MsgId, pb
from local_identity import LocalIdentity
from realm_event_cycles import CN, POOL_WINDOW, client_dates, permanent_wheels
from realm_events import available
from test_game_realm import login
from test_native_events import NOTICES, rpc, toggled
from test_native_gacha_atomicity import balance, set_balance
from utils import db


WHEEL = 7001
NOTICE = {**NOTICES, MsgId.ActivityTurntableDataNotice: pb.ActivityTurntableDataNotice}
VERSIONS = ((PATCH, 51), (NOVEMBER_PATCH, 67), (EVENING_PATCH, 115))
OK = pb.StatusCode_OK


def run(root, resources):
    identity = LocalIdentity(root / "identity.sqlite3")
    profiles = [identity.create_profile(f"卡池常驻{index}") for index in range(len(VERSIONS))]
    game = LocalGameService(identity, root, resources, port=0)
    clock = [datetime(2026, 12, 3, 12, tzinfo=CN)]
    wheels = {row["id"] for row in available() if row["kind"] == "turntable"}
    assert len(wheels) == 50 and set(permanent_wheels()) == wheels
    expected_times = tuple(int(datetime.fromisoformat(value).replace(tzinfo=CN).timestamp() * 1000)
                           for value in POOL_WINDOW)

    def connect(index):
        version, count = VERSIONS[index]
        client, _, pid = login(game.port, identity.issue_ticket(*profiles[index]), resource_version=version)
        _, first = rpc(client, "PlayerMainData", 3, notices=NOTICE)
        _, later = rpc(client, "PlayerPing", 4, notices=NOTICE)
        initial = first + later
        cards = {wheel.activity_id: wheel for frame in initial if isinstance(frame, pb.ActivityTurntableDataNotice)
                 for wheel in frame.activities}
        assert cards.keys() == wheels, sorted(wheels - cards.keys())
        assert wheels <= toggled(initial, True)
        assert all((card.open_time, card.close_time) == expected_times for card in cards.values())
        recruitment, _ = rpc(client, "GachaList", 5)
        assert recruitment.status == OK and len({row.gacha_id for row in recruitment.gachas}) == count, version
        if count < 115:
            unavailable, _ = rpc(client, "Gacha", 33, gacha_id=905005, is_single=True)
            assert unavailable.status == pb.StatusCode_BAD_REQ
        return client, pid, cards[WHEEL]

    with patch("private_shop.now", side_effect=lambda: clock[0]):
        game.start()
        try:
            for index in range(len(VERSIONS) - 1):
                client, _, _ = connect(index)
                client.close()
            client, pid, before = connect(2)
            with client:
                with game.lock, db.conn:
                    set_balance(pid, 108, 6)
                    coins = balance(pid, 101)
                assert before.single_discount and before.items[13].item_id == 101
                with patch("private_turntable.random.choices",
                           side_effect=lambda choices, **_: [next(slot for slot in choices if slot["index"] == 13)]):
                    draw, _ = rpc(client, "ActivityTurntableDraw", 6, activity_id=WHEEL, draw_times=1)
                assert draw.status == OK and list(draw.reward_indexes) == [13]
                assert [(reward.main_item.item_id, reward.main_item.base_item.num)
                        for reward in draw.rewards] == [(101, before.items[13].item_num)]
                history, _ = rpc(client, "ActivityTurntableRecord", 7, activity_id=WHEEL, page=1)
                assert history.status == OK and history.total_page == 1
                assert [(row.index, row.item_id, row.item_num) for row in history.records] == [
                    (13, 101, before.items[13].item_num)]
                with game.lock:
                    assert balance(pid, 108) == 0 and balance(pid, 101) == coins + before.items[13].item_num
            game.stop()
            clock[0] = datetime(2027, 9, 19, 12, tzinfo=CN)
            game.start()
            for index in range(len(VERSIONS)):
                client, same, wheel = connect(index)
                with client:
                    if index < len(VERSIONS) - 1:
                        assert wheel.single_discount
                        continue
                    assert same == pid and not wheel.single_discount
                    assert wheel.items[13].remain_count == before.items[13].remain_count - 1
                    after, _ = rpc(client, "ActivityTurntableRecord", 8, activity_id=WHEEL, page=1)
                    assert after == history
        finally:
            game.stop()
    print("PASS default calendar: 50 permanent capsule editions, 51/67/115 recruit pools, native draw, history and restart")


def check_assets(root):
    import plaza_assets as assets
    from test_native_blessing_calendar import inspect_bundle

    def table(node, name):
        marker = struct.pack("<I", len(name)) + name.encode() + bytes((-len(name)) % 4)
        start = node.index(marker) + len(marker)
        length, = struct.unpack_from("<I", node, start)
        low, high = next((low, high) for field, low, high in assets._fields(node, start + 4, start + 4 + length)
                         if field == 1)
        result = {}
        for _, begin, end in assets._fields(node, low, high):
            values = {field: node[a:b] if b else a for field, a, b in assets._fields(node, begin, end)}
            result[values[1]] = values
        return result

    expected = tuple(value.encode() for value in POOL_WINDOW)
    wheels = permanent_wheels()
    # Include a real future date rotation to verify that it cannot overwrite the permanent pools.
    instant = datetime(2027, 9, 19, 12, tzinfo=CN)
    rotations, _, _ = client_dates(instant)
    config = {"permanent_recruit": True, "permanent_wheels": wheels, "rotation_activities": rotations}
    for bundle, count in ((assets.STOCK_BUNDLE, 51), (assets.NOVEMBER_BUNDLE, 67), (assets.EVENING_BUNDLE, 115)):
        patched, _ = assets.updated_bundle((root / (bundle + ".bundle")).read_bytes(), config)
        node = inspect_bundle(patched)
        recruit, events = table(node, "Gacha"), table(node, "Activity")
        assert len(recruit) == count
        assert any(3 in row for row in recruit.values())
        assert all((row.get(3), row.get(4)) == expected for row in recruit.values() if 3 in row or 4 in row)
        available_wheels = wheels.keys() & events.keys()
        assert len(available_wheels) == 50, (bundle, len(available_wheels))
        assert all((events[key].get(3), events[key].get(4)) == expected for key in available_wheels)
    print("PASS all 3 original national PC bundles contain native permanent pool dates")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--resources", type=Path, required=True)
    parser.add_argument("--asset-dir", type=Path)
    args = parser.parse_args()
    with TemporaryDirectory() as directory:
        run(Path(directory), args.resources)
    if args.asset_dir:
        check_assets(args.asset_dir)
