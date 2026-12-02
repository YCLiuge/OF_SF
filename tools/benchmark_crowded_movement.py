"""Measure native TCP movement in one crowded channel with a separate server process.

Pass --server twice to alternate two revisions with a fixed client and asset tree.
Login, channel entry, ping fences and final pose verification are outside the timer.
"""
import argparse
import asyncio
from contextlib import closing, ExitStack
import json
import math
from pathlib import Path
import socket
import sqlite3
from statistics import median
import struct
import sys
from tempfile import TemporaryDirectory
from time import perf_counter_ns


DEFAULT_SERVER = Path(__file__).resolve().parents[1] / "OverField-Server"


def use_tree(tree, assets):
    if not (tree / "app/local_game_service.py").is_file():
        raise ValueError(f"Missing native server source tree at {tree}")
    if not (assets / "resources").is_dir():
        raise ValueError(f"Missing hydrated resource directory at {assets}")
    platform = "win64" if sys.platform == "win32" else "linux-x86_64"
    roots = [tree / "app", tree / "app/upstream", tree / "tests",
             assets / "vendor/common", assets / "vendor" / platform]
    sys.path[:0] = [str(path) for path in roots]


def serve(tree, assets, state, count, chat_size=0, admission_batch=0):
    use_tree(tree, assets)
    from local_game_service import LocalGameService
    from local_identity import LocalIdentity
    from realm_rules import configure

    configure(state, {"game_connections": count})
    identity = LocalIdentity(state / "identity.sqlite3")
    def issue(start, size):
        return [identity.issue_ticket(*identity.create_profile(f"Load{i}")) for i in range(start, start + size)]

    tickets = [] if admission_batch else issue(0, count)
    host = LocalGameService(identity, state, assets / "resources", port=0)
    host.start()
    errors = []
    if admission_batch:
        handle_error = host.listener.handle_error
        def record_error(request, address):
            errors.append(type(sys.exc_info()[1]).__name__)
            handle_error(request, address)
        host.listener.handle_error = record_error
    try:
        if chat_size:
            from itertools import count as counter
            import private_chat
            private_chat.now = counter(1_800_000_000_000, 4_000).__next__
        print(json.dumps([host.port, tickets]), flush=True)
        issued = len(tickets)
        for line in sys.stdin.buffer:  # EOF wakes the child if the driver dies.
            command = line.decode().strip()
            if command == "online":
                with host.lock:
                    print(json.dumps(len(host.active)), flush=True)
            elif command == "process":
                from threading import active_count
                counters = {"online_python_threads": active_count()}
                if sys.platform == "win32":
                    from benchmark_resident_memory import process_memory
                    counters["online_private_mib"] = round(process_memory()[1] / 1024**2, 2)
                print(json.dumps(counters), flush=True)
            elif command == "drained":
                with host.connections_lock:
                    if not host.connections_lock.wait_for(lambda: not host.connections, timeout=max(30, count // 5)):
                        raise RuntimeError("Native workers did not release every connection")
                print(json.dumps(len(errors)), flush=True)
            elif command == "tickets" and issued < count:
                batch = issue(issued, min(admission_batch, count - issued))
                issued += len(batch)
                print(json.dumps(batch), flush=True)
            else:
                raise ValueError("Unknown load-driver command")
    finally:
        host.stop()


def prepare_movements(pids, rounds, mixed_roster=False):
    from local_game_service import MsgId, pb
    from local_game_wire import encode

    packets = []
    positions = {}
    for step in range(rounds):
        expected, legacy_expected, requests = {}, {}, []
        for i, pid in enumerate(pids):
            move = pb.PlayerSceneRecordReq()
            positions[pid] = max(10000, rounds) * i + step + 1
            move.data.char_recorder_data_lst.add(char_id=101001).pos.x = positions[pid]
            if mixed_roster and i % 2 == 0:
                # The lead pose is saved on disconnect; the restored teammate has a retail donor.
                move.data.char_recorder_data_lst.add(char_id=102003).pos.x = positions[pid]
            notice = pb.PlayerSceneSyncDataNotice(status=pb.StatusCode_OK)
            notice.data.add(player_id=pid).data.add().CopyFrom(move.data)
            modern_body = notice.SerializeToString()
            expected[modern_body] = i
            if mixed_roster:
                if i % 2 == 0:
                    notice.data[0].data[0].char_recorder_data_lst[1].char_id = 102001
                legacy_expected[notice.SerializeToString()] = i
            requests.append(encode(MsgId.PlayerSceneRecordReq, move.SerializeToString(), step + 16))
        packets.append((expected, legacy_expected or expected, requests))
    return packets, positions


def native_reader():
    from network.msg_id import MsgId
    from proto import net_pb2 as pb
    from local_game_wire import MAX_BODY, MAX_HEADER, decode_snappy, encode

    async def read(reader):
        size, = struct.unpack(">H", await reader.readexactly(2))
        if not 0 < size <= MAX_HEADER:
            raise ValueError("Invalid native header size")
        head = pb.PacketHead.FromString(await reader.readexactly(size))
        if head.body_len > MAX_BODY or head.flag not in (0, 1) or head.total_pack_count > 1:
            raise ValueError("Invalid native frame")
        body = await reader.readexactly(head.body_len)
        return head, decode_snappy(body) if head.flag else body

    async def fence(reader, writer):
        writer.write(encode(MsgId.PlayerPingReq, b"", 9999))
        while True:
            head, _ = await read(reader)
            if head.msg_id in (MsgId.PlayerSceneSyncDataNotice, MsgId.ChatMsgNotice, MsgId.SendChatMsgRsp):
                raise ValueError("Unexpected additional movement or chat frame before ping reply")
            if head.msg_id == MsgId.PlayerPingRsp and head.packet_id == 9999:
                return
    return read, fence


async def play(peers, packets):
    from local_game_service import MsgId
    read, fence = native_reader()
    latencies, last_deliveries = [], []
    async def collect(reader, expected, sent, latest):
        seen = set()
        while len(seen) < len(peers):
            head, body = await read(reader)
            if head.msg_id != MsgId.PlayerSceneSyncDataNotice:
                continue
            origin = expected.get(body)
            if origin is None or origin in seen or head.packet_id:
                raise ValueError("Unexpected, duplicate or malformed movement notification")
            seen.add(origin)
            elapsed = perf_counter_ns() - sent[origin]
            latest[origin] = max(latest[origin], elapsed)
            latencies.append(elapsed)

    await asyncio.gather(*(fence(*peer) for peer in peers))
    start = perf_counter_ns()
    for step, (expected, legacy_expected, requests) in enumerate(packets):
        sent, latest = [0] * len(peers), [0] * len(peers)
        for turn in range(len(peers)):
            index = (turn + step) % len(peers)
            sent[index] = perf_counter_ns()
            peers[index][1].write(requests[index])
        await asyncio.gather(*(collect(reader, expected if i % 2 == 0 else legacy_expected, sent, latest)
                               for i, (reader, _) in enumerate(peers)))
        last_deliveries.extend(latest)
    duration = (perf_counter_ns() - start) / 1e9
    await asyncio.gather(*(fence(*peer) for peer in peers))

    def percentile(values, fraction):
        return round(sorted(values)[math.ceil(len(values) * fraction) - 1] / 1e6, 3)

    return dict(players=len(peers), rounds=len(packets), requests=len(last_deliveries),
                deliveries=len(latencies), deliveries_per_s=round(len(latencies) / duration),
                elapsed_s=round(duration, 3), delivery_p50_ms=percentile(latencies, .5),
                delivery_p95_ms=percentile(latencies, .95), fanout_p95_ms=percentile(last_deliveries, .95))


async def clients(port, tickets, rounds, chat_size=0, profile_size=0, profile_rate=0, mixed_roster=False):
    from test_game_realm import join_after_intro, login

    with ExitStack() as sockets:
        pids, peers = [], []
        try:
            for i, ticket in enumerate(tickets):
                version = "" if mixed_roster and i % 2 else "5000-01-01-00-00-00"
                sock, _, pid = login(port, ticket, resource_version=version)
                sockets.enter_context(sock)
                sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                _, scene = join_after_intro(sock)
                if (scene.data.scene_id, scene.data.channel_id) != (9999, 1):
                    raise RuntimeError("Players must share plaza channel 1")
                if chat_size or profile_size:
                    from benchmark_chat_load import place
                    place(sock, len(peers), len(tickets), chat_size or profile_size, join_world=bool(chat_size))
                sock.setblocking(False)
                peers.append(await asyncio.open_connection(sock=sock))
                pids.append(pid)
            if chat_size:
                from benchmark_chat_load import play_chat
                return await play_chat(peers, pids, rounds, chat_size, *native_reader())
            if profile_size:
                from benchmark_profile_load import play_profiles
                return await play_profiles(peers, pids, rounds, profile_size, *native_reader(), rate=profile_rate)
            packets, positions = prepare_movements(pids, rounds, mixed_roster)
            return await play(peers, packets), positions
        finally:
            for _, writer in peers:
                writer.close()
            await asyncio.gather(*(writer.wait_closed() for _, writer in peers), return_exceptions=True)


async def admitted_profiles(port, count, rounds, size, rate, control, check_social, heartbeat_waves=1):
    from local_game_service import MsgId, pb
    from local_game_wire import encode
    from test_game_realm import join, login, next_msg
    from benchmark_profile_load import play_profiles, verify_social

    def enroll(index, ticket):
        sock, _, pid = login(port, ticket)
        try:
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            _, scene = join(sock)
            target = 1 + index // size
            if (scene.data.scene_id, scene.data.channel_id) != (9999, target):
                request = pb.ChangeSceneChannelReq(scene_id=9999, channel_label=target)
                sock.sendall(encode(MsgId.ChangeSceneChannelReq, request.SerializeToString(), 9001))
                rsp = next_msg(sock, MsgId.ChangeSceneChannelRsp, pb.ChangeSceneChannelRsp)
                scene = next_msg(sock, MsgId.SceneDataNotice, pb.SceneDataNotice)
                if rsp.status != pb.StatusCode_OK or (scene.data.scene_id, scene.data.channel_id) != (9999, target):
                    raise ValueError("Player did not enter the requested public channel")
            sock.setblocking(False)
            return sock, pid
        except BaseException:
            sock.close()
            raise

    read, fence = native_reader()
    pids, peers = [], []
    started = last_ping = perf_counter_ns()
    try:
        while len(peers) < count:
            tickets = await control("tickets")
            first = len(peers)
            results = await asyncio.gather(*(asyncio.to_thread(enroll, first + i, ticket)
                                             for i, ticket in enumerate(tickets)), return_exceptions=True)
            for result in results:
                if isinstance(result, BaseException):
                    continue
                sock, pid = result
                peers.append(await asyncio.open_connection(sock=sock))
                pids.append(pid)
            for result in results:
                if isinstance(result, BaseException):
                    raise result
            if perf_counter_ns() - last_ping >= 20_000_000_000:
                await asyncio.gather(*(fence(*peer) for peer in peers))
                last_ping = perf_counter_ns()
                print(f"Admitted and pinged {len(peers)}/{count} players", file=sys.stderr, flush=True)
        login_seconds = (perf_counter_ns() - started) / 1e9
        if len(set(pids)) != count or await control("online") != count:
            raise ValueError("Realm does not hold all admitted players simultaneously")
        result, expected = await play_profiles(peers, pids, rounds, size, read, fence, rate=rate)
        if check_social:
            result.update(await verify_social(peers, pids, size, read, heartbeat_waves))
        if await control("online") != count:
            raise ValueError("Player disconnected before final online check")
        result.update(admission_s=round(login_seconds, 3), verified_online=count, **await control("process"))
    finally:
        disconnect_start = perf_counter_ns()
        for _, writer in peers:
            writer.close()
        await asyncio.gather(*(writer.wait_closed() for _, writer in peers), return_exceptions=True)
    result["uncaught_server_errors"] = await control("drained")
    result["disconnect_s"] = round((perf_counter_ns() - disconnect_start) / 1e9, 3)
    return result, expected


async def measure(server, assets, players, rounds, timeout, chat_size=0, profile_size=0, profile_rate=0,
                  admission_batch=0, check_social=False, heartbeat_waves=1, mixed_roster=False):
    from proto.net_pb2 import Vector3

    with TemporaryDirectory(prefix="of-crowded-realm-") as folder:
        # The server places its lock alongside its state directory.
        state = Path(folder) / "realm"
        state.mkdir()
        child = await asyncio.create_subprocess_exec(
            sys.executable, "-B", __file__, "_serve", str(server), str(assets), str(state), str(players), str(chat_size), str(admission_batch),
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, limit=1024 * 1024)
        try:
            response = await asyncio.wait_for(child.stdout.readline(), timeout)
            if not response:
                raise RuntimeError(f"Realm failed to start from {server}")
            port, tickets = json.loads(response)
            async def control(command):
                child.stdin.write((command + "\n").encode())
                await child.stdin.drain()
                return json.loads(await child.stdout.readline())

            workload = (admitted_profiles(port, players, rounds, profile_size, profile_rate, control, check_social, heartbeat_waves) if admission_batch
                        else clients(port, tickets, rounds, chat_size, profile_size, profile_rate, mixed_roster))
            result, expected = await asyncio.wait_for(workload, timeout)
        finally:
            child.stdin.close()
            try:
                await asyncio.wait_for(child.wait(), max(30, players // 5))
            except TimeoutError:
                child.kill()
                await child.wait()
                raise RuntimeError("Realm did not shut down after clients disconnected")
        if child.returncode:
            raise RuntimeError(f"Realm exited with status {child.returncode}")
        with closing(sqlite3.connect(state / "game.sqlite")) as database:
            if chat_size:
                from benchmark_chat_load import verify_history
                expected, views = expected
                result["history_rows"] = verify_history(database, views, assets)
            if profile_size:
                from benchmark_profile_load import verify_profiles
                expected, profiles = expected
                result["checked_profiles"] = verify_profiles(database, profiles)
            saved = {pid: Vector3.FromString(blob).x for pid, blob in database.execute(
                "SELECT player_id,pos FROM private_poses WHERE scene=9999")}
        if saved != expected:
            raise ValueError("Final persisted positions differ from the verified movements")
        return dict(result, checked_positions=len(saved))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--server", type=Path, action="append", help="server tree to measure (repeat to compare)")
    parser.add_argument("--client", type=Path, default=DEFAULT_SERVER, help="fixed source tree with app and tests")
    parser.add_argument("--assets", type=Path, help="hydrated tree with resources and vendor (defaults to --client)")
    parser.add_argument("--players", type=int, default=24)
    parser.add_argument("--rounds", type=int, default=45)
    workloads = parser.add_mutually_exclusive_group()
    workloads.add_argument("--mixed-roster", action="store_true",
                           help="alternate restored and retail clients and check both on-wire actor views")
    workloads.add_argument("--chat-channel-size", type=int, default=0,
                           help="enable mixed nearby/world/private chat and movement; players per channel")
    workloads.add_argument("--profile-channel-size", type=int, default=0,
                           help="enable three profile writes and four movements per player per round; players per channel")
    parser.add_argument("--profile-rate", type=int, default=0,
                        help="offer this many total profile and movement requests per second, independent of replies")
    parser.add_argument("--admission-batch", type=int, default=0,
                        help="issue fresh tickets and log this many profile players into their target channels at a time")
    parser.add_argument("--verify-social", action="store_true",
                        help="verify world, nearby and cross-channel private chat on every connection after timing")
    parser.add_argument("--runs", type=int, default=3, help="runs per server, reversing order each pass")
    parser.add_argument("--heartbeat-waves", type=int, default=1, help="number of verified synchronised heartbeats per player after social checks")
    parser.add_argument("--timeout", type=float, default=180, help="startup and client workload timeout, seconds")
    args = parser.parse_args()
    if min(args.players, args.rounds, args.runs, args.timeout) <= 0:
        parser.error("Specify positive players, rounds, runs and timeout")
    if args.mixed_roster and args.players < 2:
        parser.error("Mixed roster testing needs at least two players")
    if args.chat_channel_size and (args.players < 4 or args.rounds < 4 or not 1 <= args.chat_channel_size <= args.players):
        parser.error("Mixed chat requires at least four players and rounds and a valid channel size")
    if args.profile_channel_size and not 1 <= args.profile_channel_size <= args.players:
        parser.error("Select a profile channel size between one and the number of players")
    if args.profile_rate < 0 or args.profile_rate and not args.profile_channel_size:
        parser.error("--profile-rate requires profile mode and a positive target rate (zero selects saturation)")
    if not 0 <= args.admission_batch <= 32 or args.admission_batch and not args.profile_channel_size:
        parser.error("Batched admission supports 1–32 concurrent native profile logins")
    if args.verify_social and (not args.admission_batch or not 1 < args.profile_channel_size < args.players):
        parser.error("Social verification needs batched admission and at least two occupied channels")
    if args.heartbeat_waves < 1 or (args.heartbeat_waves > 1 and not args.verify_social):
        parser.error("Multiple heartbeat waves require --verify-social and a positive count")
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    servers = [tree.resolve() for tree in args.server or [DEFAULT_SERVER]]
    assets = (args.assets or args.client).resolve()
    use_tree(args.client.resolve(), assets)
    samples = {server: [] for server in servers}
    for run in range(args.runs):
        order = reversed(servers) if run % 2 else servers
        for server in order:
            sample = asyncio.run(measure(server, assets, args.players, args.rounds, args.timeout,
                                         args.chat_channel_size, args.profile_channel_size, args.profile_rate,
                                         args.admission_batch, args.verify_social, args.heartbeat_waves, args.mixed_roster))
            print(json.dumps(dict(server=str(server), run=run + 1, **sample)), flush=True)
            if sample.get("uncaught_server_errors"):
                raise RuntimeError(f"Native server reported {sample['uncaught_server_errors']} uncaught worker errors")
            samples[server].append(sample)
    for server, rows in samples.items():
        print(json.dumps(dict(server=str(server), median={key: median(row[key] for row in rows) for key in rows[0]})))


if __name__ == "__main__":
    if sys.argv[1:2] == ["_serve"]:
        serve(Path(sys.argv[2]), Path(sys.argv[3]), Path(sys.argv[4]), int(sys.argv[5]), int(sys.argv[6]), int(sys.argv[7]))
    else:
        main()
