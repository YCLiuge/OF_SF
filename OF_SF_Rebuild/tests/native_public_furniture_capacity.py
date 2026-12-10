"""Room-wide furniture points, independent scene/channel budgets and committed refunds."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from itertools import count
from threading import Barrier


def exercise(serving, character, query, stock, free_count, pb, msg, write_rules):
    from test_game_realm import next_msg
    from test_native_gacha import call

    plaza, stage = 9999, 1000
    chair, board = 5043910, 5044010
    sequences = count(40000)

    def rpc(sock, name, **fields):
        return call(sock, name, next(sequences), **fields)

    def go(sock, scene, channel):
        result = rpc(sock, "ChangeSceneChannel", scene_id=scene, channel_label=channel)
        assert result.status == 1 and result.channel_label == channel
        return next_msg(sock, msg.SceneDataNotice, pb.SceneDataNotice).data.scene_garden_data

    def points(sock):
        info = rpc(sock, "GetGardenInfo").garden_info
        return info.furniture_num, info.furniture_limit_num

    def place(sock, item, fid, x=15):
        return rpc(sock, "PlaceFurniture", furniture_id=fid, furniture_item_id=item,
                   pos=pb.Vector3(x=x), rot=pb.Vector3(y=75)).status

    def remove(sock, fid):
        assert rpc(sock, "TakeOutFurniture", furniture_id=fid, is_put_in_package=True).status == 1

    def simultaneous(*operations):
        begin = Barrier(len(operations))
        def run(op):
            begin.wait(timeout=10)
            return op()
        with ThreadPoolExecutor(len(operations)) as pool:
            return list(pool.map(run, operations))

    # Bootstrap the schema normally, then simulate an already persisted rules row
    # from an earlier version. Its next startup keeps the old public count view.
    with serving():
        pass
    old_rules = write_rules({"public_furniture_limit": 2, "public_furniture_scope": "realm"})
    assert old_rules["public_furniture_point_limit"] == 0
    assert old_rules["public_furniture_point_overrides"] == {}
    query("""UPDATE of_native_rules SET settings =
        (settings::jsonb - 'public_furniture_point_limit' - 'public_furniture_point_overrides')::text""")
    with serving(), ExitStack() as clients:
        a, owner, _, _ = character(0, True)
        clients.enter_context(a)
        stock(query, owner, chair, 3)
        go(a, plaza, 1)
        assert points(a) == (0, 2)
        assert place(a, chair, 920001) == 1
        assert place(a, chair, 920002) == 1
        assert points(a) == (2, 2)
        assert go(a, plaza, 1).furniture_current_point_num == 9600
        assert place(a, chair, 920003) == pb.StatusCode_CANT_REPEATED_PLACED_IN_OTHER_CHANNEL
        for i in (1, 2):
            peer, uid, _, _ = character(i, True)
            clients.enter_context(peer)
            stock(query, uid, chair, 3)
            stock(query, uid, board, 2)
        stock(query, owner, board, 2)

    write_rules({"public_furniture_point_overrides": {"9999": {"1000001": 5000}}}, False)
    write_rules({"public_furniture_point_limit": 2147483648}, False)
    overrides = {str(plaza): {"1": 4800, "3": 0}, str(stage): {"1": 2595}}
    settings = write_rules({"public_furniture_point_limit": 9600,
                            "public_furniture_point_overrides": overrides})
    assert settings["public_furniture_point_overrides"] == overrides
    full = pb.StatusCode_FurnitureNumLimit
    with serving(), ExitStack() as clients:
        entries = [character(i, False) for i in range(3)]
        (a, ua, _, _), (b, ub, _, _), (c, uc, _, _) = entries
        for socket, _, _, _ in entries:
            clients.enter_context(socket)
            go(socket, plaza, 1)
            assert points(socket) == (0, 4800)
        statuses = simultaneous(lambda: place(a, chair, 920011), lambda: place(b, chair, 920012))
        assert sorted(statuses) == [1, full]
        choices = ((a, ua, 920011), (b, ub, 920012))
        winner, winning_uid, won = choices[statuses.index(1)]
        other, other_uid, replacement = choices[statuses.index(full)]
        assert points(other) == points(c) == (4800, 4800)
        assert free_count(query, winning_uid, chair) == 2
        assert free_count(query, other_uid, chair) == 3
        assert place(winner, chair, won, x=88) == 1  # Moving an already placed chair uses no new points.
        assert go(c, plaza, 1).garden_furniture_info_map[won].pos.x == 88
        remove(winner, won)
        assert points(c) == (0, 4800)
        assert free_count(query, winning_uid, chair) == 3
        assert place(other, chair, replacement) == 1

        _, assigned = simultaneous(lambda: go(other, plaza, 2), lambda: place(c, chair, 920013))
        assert assigned in (1, full)
        rpc(other, "PlayerPing")  # Fence the old room's cleanup on the transfer owner's request lane.
        if assigned == full:
            assert place(c, chair, 920013) == 1  # The first attempt overlapped the departure commit.
        assert points(c) == (4800, 4800)
        assert free_count(query, other_uid, chair) == 3
        assert points(other) == (0, 9600)
        assert place(other, chair, 920014) == 1
        assert place(other, chair, 920015) == 1
        assert points(other) == (9600, 9600)
        go(winner, plaza, 2)
        assert place(winner, chair, 920016) == full
        assert free_count(query, winning_uid, chair) == 3

        stage_layout = go(winner, stage, 1)
        assert not stage_layout.garden_furniture_info_map
        assert points(winner) == (0, 2595)
        assert place(winner, chair, 920017) == full
        assert place(winner, board, 920018) == 1
        assert points(winner) == (2595, 2595)
        assert points(c) == (4800, 4800)

        go(winner, plaza, 3)
        go(c, plaza, 3)
        assert points(winner) == (0, 2)
        assert place(winner, chair, 920019) == 1
        assert place(winner, chair, 920020) == 1
        assert place(c, chair, 920021) == 1
        assert points(winner) == (2, 2)
        assert go(winner, plaza, 3).furniture_current_point_num == 14400
        go(c, plaza, uc)
        assert points(c) == (0, 200000)
    print("PASS public furniture limits: persisted old rules, independent plaza/stage rooms, "
          "two concurrent owners, in-place movement, pickup, transfer/refund, unlimited override "
          "and native capacity replies")
