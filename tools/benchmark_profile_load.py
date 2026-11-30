"""Native profile receipts and movement self-echoes for benchmark_crowded_movement.py."""
import asyncio
from collections import defaultdict
from math import ceil
from statistics import median
from time import perf_counter_ns, sleep


async def play_profiles(peers, players, rounds, size, read, fence, *, rate=0):
    from local_game_wire import encode
    from network.msg_id import MsgId
    from proto import net_pb2 as pb

    operations = ("SetArchiveInfo", "ChangeHead", "ChangeSign") + ("PlayerSceneRecord",) * 4
    move_id = MsgId.PlayerSceneSyncDataNotice
    profile_ids = {getattr(MsgId, name + "Rsp") for name in operations[:3]}
    movement = defaultdict(dict)
    last_seq = [None] * len(players)
    latency = defaultdict(list)
    plans, profiles, positions = [], {}, {}
    for i, pid in enumerate(players):
        room = 1 + i // size
        plan, moves = [], 0
        for step in range(rounds):
            fields = ({"key": "latency", "value": f"{pid}-{step}"}, {"head": (9005, 9404)[step % 2]},
                      {"sign": f"Mixed{i}x{step}"})
            for offset in range(len(operations)):
                entry = (i + offset) % len(operations)
                name = operations[entry]
                packet = 20 + step * len(operations) + offset
                if name == "PlayerSceneRecord":
                    x = 10000 + i * max(rounds * 4, 1000) + moves
                    moves += 1
                    req = pb.PlayerSceneRecordReq()
                    req.data.char_recorder_data_lst.add(char_id=101001).pos.x = positions[pid] = x
                    notice = pb.PlayerSceneSyncDataNotice(status=pb.StatusCode_OK)
                    notice.data.add(player_id=pid).data.add().CopyFrom(req.data)
                    expected = notice.SerializeToString()
                    movement[room][expected] = len(movement[room])
                    reply_id = move_id
                else:
                    req = getattr(pb, name + "Req")(**fields[entry])
                    rsp = getattr(pb, name + "Rsp")(status=pb.StatusCode_OK, **fields[entry])
                    expected, reply_id = rsp.SerializeToString(), getattr(MsgId, name + "Rsp")
                frame = encode(getattr(MsgId, name + "Req"), req.SerializeToString(), packet)
                plan.append((name, frame, packet, reply_id, expected))
            profiles[pid] = (fields[0]["value"], fields[1]["head"], fields[2]["sign"], 9999, room)
        plans.append(plan)
    # A channel owns one canonical wire payload per movement. Every recipient
    # needs only a flag per expected delivery, even when thousands are online.
    deliveries = [bytearray(len(movement[1 + i // size])) for i in range(len(players))]

    async def until(i, packet, reply_id, expected):
        room = 1 + i // size
        while True:
            head, body = await read(peers[i][0])
            if head.seq_id:
                previous = last_seq[i]
                if previous is not None and head.seq_id != (1 if previous == 0xffffffff else previous + 1):
                    raise ValueError("Missing or out-of-order native sequence")
                last_seq[i] = head.seq_id
            if head.msg_id == move_id:
                event = movement[room].get(body)
                if head.packet_id or event is None or deliveries[i][event]:
                    raise ValueError("Unexpected, cross-channel or duplicate movement")
                deliveries[i][event] = 1
                if reply_id == move_id and body == expected:
                    return  # This player's complete recorder echoed on its own connection.
            elif head.msg_id in profile_ids:
                if (head.msg_id, head.packet_id, body) != (reply_id, packet, expected):
                    raise ValueError("Profile reply differs from the outstanding request")
                return
            elif head.msg_id == MsgId.PlayerPingRsp and (head.msg_id, head.packet_id) == (reply_id, packet):
                return

    async def client(i):
        for name, frame, packet, reply_id, expected in plans[i]:
            start = perf_counter_ns()
            peers[i][1].write(frame)
            await until(i, packet, reply_id, expected)
            latency[name].append(perf_counter_ns() - start)

    count = len(players) * rounds * len(operations)
    actual_latency = defaultdict(list)
    if rate:
        # Send every slot independently of any outstanding response. The global
        # round-robin schedule staggers players by exactly one offered interarrival.
        issued = [0] * count
        slots = [slot * 1_000_000_000 // rate for slot in range(count)]

        async def pace():
            for slot, offset in enumerate(slots):
                wait = start + offset - perf_counter_ns()
                if wait > 0:
                    # The native sleep timer also supports sub-millisecond deadlines
                    # on Windows. Leave the asyncio thread available to drain clients.
                    await asyncio.to_thread(sleep, wait / 1e9)
                turn, i = divmod(slot, len(players))
                issued[slot] = perf_counter_ns()
                peers[i][1].write(plans[i][turn][1])

        async def collect(i):
            for turn, (name, _, packet, reply_id, expected) in enumerate(plans[i]):
                await until(i, packet, reply_id, expected)
                received = perf_counter_ns()
                slot = turn * len(players) + i
                latency[name].append(received - start - slots[slot])
                actual_latency[name].append(received - issued[slot])

    await asyncio.gather(*(fence(*peer) for peer in peers))
    start = perf_counter_ns()
    if rate:
        start += 10_000_000  # Let all read tasks register before the first deadline.
        await asyncio.gather(pace(), *(collect(i) for i in range(len(peers))))
    else:
        await asyncio.gather(*(client(i) for i in range(len(peers))))
    elapsed = (perf_counter_ns() - start) / 1e9
    for _, writer in peers:
        writer.write(encode(MsgId.PlayerPingReq, b"", 9999))
    await asyncio.gather(*(until(i, 9999, MsgId.PlayerPingRsp, None) for i in range(len(peers))))
    for seen in deliveries:
        if not all(seen):
            raise ValueError("Final channel movement history differs")

    result = dict(players=len(players), rounds=rounds, profile_channel_size=size, requests=count,
                  requests_per_s=round(count / elapsed), elapsed_s=round(elapsed, 4),
                  deliveries=sum(map(len, deliveries)))
    measurements = {**latency, "profile": sum((latency[op] for op in operations[:3]), [])}
    if rate:
        lag = [sent - start - offset for sent, offset in zip(issued, slots)]
        result.update(target_requests_per_s=rate,
                      issued_requests_per_s=round((count - 1) * 1e9 / (issued[-1] - issued[0]), 1),
                      send_lag_max_ms=round(max(lag) / 1e6, 3))
        measurements["send_lag"] = lag
        actual_latency["profile"] = sum((actual_latency[op] for op in operations[:3]), [])
        measurements.update(("actual_" + name, times) for name, times in actual_latency.items())
    for name, times in measurements.items():
        ordered = sorted(times)
        for percentile in (95, 99):
            result[f"{name}_p{percentile}_ms"] = round(ordered[ceil(len(ordered) * percentile / 100) - 1] / 1e6, 3)
    return result, (positions, profiles)


def verify_profiles(database, expected):
    rows = database.execute("""SELECT p.player_id,a.value,p.head,p.sign,l.scene,l.channel FROM players p
        JOIN private_archive a ON a.player_id=p.player_id AND a.key='latency'
        JOIN private_locations l ON l.player_id=p.player_id""")
    if {pid: tuple(fields) for pid, *fields in rows} != expected:
        raise ValueError("Persisted profile or channel differs from the acknowledged values")
    return len(expected)


async def verify_social(peers, players, size, read, heartbeat_waves=1):
    """Check world, nearby and cross-channel DM recipients after the timed workload."""
    from local_game_wire import encode
    from network.msg_id import MsgId
    from proto import net_pb2 as pb

    # Native cooldowns are keyed by author and chat kind. Each kind is sent once
    # with the real server clock and its configured limits.
    messages = [(pb.ChatChannel_ChatRoom, "World greeting", 0),
                (pb.ChatChannel_Default, "Nearby greeting", 0),
                (pb.ChatChannel_Private, "Private greeting", players[size])]
    sender, writer = peers[0]
    for packet, (kind, text, target) in enumerate(messages, 50100):
        req = pb.SendChatMsgReq(type=kind, text=text, player_id=target)
        writer.write(encode(MsgId.SendChatMsgReq, req.SerializeToString(), packet))
        while True:
            head, raw = await read(sender)
            if head.msg_id == MsgId.ChatMsgNotice:
                raise ValueError("Sender received its own chat notification")
            if head.msg_id == MsgId.SendChatMsgRsp:
                rsp = pb.SendChatMsgRsp.FromString(raw)
                if (head.packet_id, rsp.status, rsp.text) != (packet, pb.StatusCode_OK, text):
                    raise ValueError("Chat receipt differs")
                break

    async def verify_view(index, reader):
        expected = []
        if index:
            expected.append(messages[0][:2])
        if 0 < index < size:
            expected.append(messages[1][:2])
        if index == size:
            expected.append(messages[2][:2])
        seen = []
        while True:
            head, raw = await read(reader)
            if head.msg_id == MsgId.ChatMsgNotice:
                notice = pb.ChatMsgNotice.FromString(raw)
                if head.packet_id or notice.status != pb.StatusCode_OK or notice.msg.player_id != players[0]:
                    raise ValueError("Chat notification has the wrong author, status or packet id")
                seen.append((notice.type, notice.msg.text))
            elif head.msg_id == MsgId.SendChatMsgRsp:
                raise ValueError("Additional chat receipt")
            elif head.msg_id == MsgId.PlayerPingRsp and head.packet_id == 50103:
                if seen != expected:
                    raise ValueError(f"Chat order or audience differs for client {index}")
                return seen

    for _, peer in peers:
        peer.write(encode(MsgId.PlayerPingReq, b"", 50103))
    views = await asyncio.gather(*(verify_view(i, reader) for i, (reader, _) in enumerate(peers)))
    # A fresh wave starts after the social fences. These are native logged-in
    # heartbeats, including all server-side work due for this session.
    async def heartbeat(i, reader, writer, packet_id):
        request = pb.PlayerPingReq(client_time_ms=i + 1)
        frame = encode(MsgId.PlayerPingReq, request.SerializeToString(), packet_id)
        sent = perf_counter_ns()
        writer.write(frame)
        while True:
            head, raw = await read(reader)
            if head.msg_id in (MsgId.ChatMsgNotice, MsgId.SendChatMsgRsp):
                raise ValueError("Chat frame arrived after verified social fence")
            if head.msg_id == MsgId.PlayerPingRsp:
                received = perf_counter_ns()
                rsp = pb.PlayerPingRsp.FromString(raw)
                if (head.packet_id, rsp.status, rsp.client_time_ms) != (packet_id, pb.StatusCode_OK, i + 1) or not rsp.server_time_ms:
                    raise ValueError("Heartbeat response differs from the timed request")
                return sent, received

    wave_p95 = []
    for index in range(heartbeat_waves):
        wave = await asyncio.gather(*(heartbeat(i, *peer, 50104 + index) for i, peer in enumerate(peers)))
        times = sorted(received - sent for sent, received in wave)
        wave_p95.append(times[ceil(len(wave) * .95) - 1])
        if index == 0:
            elapsed = times
            duration = max(received for _, received in wave) - min(sent for sent, _ in wave)
    return {"heartbeat_replies": len(wave) * heartbeat_waves, "heartbeat_wave_ms": round(duration / 1e6, 3),
            "heartbeat_waves": heartbeat_waves, "heartbeat_wave_median_p95_ms": round(median(wave_p95) / 1e6, 3),
            "heartbeat_rtt_p50_ms": round(elapsed[ceil(len(wave) * .5) - 1] / 1e6, 3),
            "heartbeat_rtt_p95_ms": round(elapsed[ceil(len(wave) * .95) - 1] / 1e6, 3),
            "heartbeat_rtt_p99_ms": round(elapsed[ceil(len(wave) * .99) - 1] / 1e6, 3),
            "social_fences": len(views), "social_receipts": len(messages),
            **{key: sum((kind, text) in view for view in views) for (kind, text, _), key in zip(messages,
                ("world_recipients", "nearby_recipients", "private_recipients"))}}
