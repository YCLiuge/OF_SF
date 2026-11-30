"""Mixed traffic for benchmark_crowded_movement.py --chat-channel-size N.

Every round rotates players between movement, nearby, world and direct text. A synthetic
chat clock advances four seconds per attempt so the retail send intervals remain enforced.
"""
import asyncio
from collections import defaultdict
import json
from math import ceil
from time import perf_counter_ns


def channels(i, players, size):
    return 1 + i // size, 1 + i % ((players + size - 1) // size)


def place(sock, i, players, size, *, join_world=True):
    from proto import net_pb2 as pb
    from test_observed_initialization import call

    near, world = channels(i, players, size)
    if near != 1:
        reply = call(sock, "ChangeSceneChannel", scene_id=9999, channel_label=near)
        if reply.status != pb.StatusCode_OK or reply.channel_id != near:
            raise RuntimeError("Nearby channel entry failed")
    if join_world and world != 1:
        reply = call(sock, "ChangeChatChannel", channel_id=world)
        if reply.status != pb.StatusCode_OK or reply.channel_id != world:
            raise RuntimeError("World channel entry failed")


async def play_chat(peers, pids, rounds, size, read, fence):
    from local_game_wire import encode
    from network.msg_id import MsgId
    from proto import net_pb2 as pb

    players = len(peers)
    near, world = zip(*(channels(i, players, size) for i in range(players)))
    last_sequence = [None] * players
    latencies = {"chat": [], "move": []}
    positions, views = {}, defaultdict(list)
    prepared = []
    for step in range(rounds):
        requests = []
        expected = [{} for _ in peers]
        for i, pid in enumerate(pids):
            task = (i + step) % 4
            index = step * players + i
            room = [j for j in range(players) if near[j] == near[i]]
            if task == 0:
                message = pb.PlayerSceneRecordReq()
                positions[pid] = index + 1
                message.data.char_recorder_data_lst.add(char_id=101001).pos.x = positions[pid]
                kind = MsgId.PlayerSceneRecordReq
                notice = pb.PlayerSceneSyncDataNotice(status=pb.StatusCode_OK)
                notice.data.add(player_id=pid).data.add().CopyFrom(message.data)
                for j in room:
                    expected[j][(MsgId.PlayerSceneSyncDataNotice, notice.SerializeToString())] = (i, None)
            else:
                ch = (pb.ChatChannel_Default, pb.ChatChannel_ChatRoom, pb.ChatChannel_Private)[task - 1]
                target = (i + 1) % players
                if task == 2:
                    room = [j for j in range(players) if world[j] == world[i]]
                elif task == 3:
                    room = [i, target]
                if task == 3:
                    key = (ch, *sorted((pid, pids[target])))
                else:
                    key = (ch, near[i] if task == 1 else world[i], 0)
                text = f"message-{index}"
                message = pb.SendChatMsgReq(type=ch, text=text, player_id=pids[target] if task == 3 else 0)
                kind = MsgId.SendChatMsgReq
                for j in room:
                    tag = MsgId.SendChatMsgRsp if j == i else MsgId.ChatMsgNotice
                    expected[j][(tag, text)] = (i, key)
            requests.append(encode(kind, message.SerializeToString(), 16 + step))
        prepared.append((requests, expected))

    async def collect(j, expected, sent, step):
        while expected:
            head, body = await read(peers[j][0])
            if head.seq_id:
                previous = last_sequence[j]
                if previous is not None and head.seq_id != (1 if previous == 0xffffffff else previous + 1):
                    raise ValueError("Missing or out-of-order native sequence")
                last_sequence[j] = head.seq_id
            cmd = head.msg_id
            if cmd == MsgId.ChatMsgNotice:
                note = pb.ChatMsgNotice.FromString(body)
                marker = note.msg.text
            elif cmd == MsgId.SendChatMsgRsp:
                response = pb.SendChatMsgRsp.FromString(body)
                if head.packet_id != 16 + step or response.status != pb.StatusCode_OK:
                    raise ValueError("Failed chat receipt")
                marker = response.text
            elif cmd == MsgId.PlayerSceneSyncDataNotice:
                marker = body
            else:
                continue
            origin, key = expected.pop((cmd, marker))
            if cmd != MsgId.SendChatMsgRsp and head.packet_id:
                raise ValueError("Notification unexpectedly echoes a request")
            if cmd == MsgId.ChatMsgNotice and (note.type != key[0] or note.msg.player_id != pids[origin]):
                raise ValueError("Unexpected message channel or author")
            if key:
                views[(j, key)].append(marker)
            if j == origin:
                tag = "move" if cmd == MsgId.PlayerSceneSyncDataNotice else "chat"
                latencies[tag].append(perf_counter_ns() - sent[j])

    await asyncio.gather(*(fence(*peer) for peer in peers))
    start = perf_counter_ns()
    for step, (requests, expected) in enumerate(prepared):
        sent = [0] * players
        for turn in range(players):
            i = (turn + step) % players
            sent[i] = perf_counter_ns()
            peers[i][1].write(requests[i])
        await asyncio.gather(*(collect(j, messages, sent, step) for j, messages in enumerate(expected)))
    elapsed = (perf_counter_ns() - start) / 1e9
    await asyncio.gather(*(fence(*peer) for peer in peers))
    result = dict(players=players, rounds=rounds, chat_channel_size=size, requests=players * rounds,
                  requests_per_s=round(players * rounds / elapsed), elapsed_s=round(elapsed, 4))
    for tag, values in latencies.items():
        result[tag + "_p95_ms"] = round(sorted(values)[ceil(len(values) * .95) - 1] / 1e6, 3)
    return result, (positions, views)


def verify_history(database, views, assets):
    from proto import net_pb2 as pb

    config = json.loads((assets / "resources/data/GlobalConfig.json").read_bytes())
    limit = int(next(r["values"][0] for r in config["config"]["datas"] if r["key"] == "ChatMsgRecordLimit"))
    saved = defaultdict(list)
    for kind, room, subroom, raw in database.execute(
            "SELECT kind,room,subroom,body FROM private_chat_messages ORDER BY seq"):
        saved[(kind, room, subroom)].append(pb.ChatMsgData.FromString(raw).text)
    if set(saved) != {key for player, key in views}:
        raise ValueError("Persisted chat channels differ")
    for (_, key), messages in views.items():
        if saved[key] != (messages[-limit:] if limit else []):
            raise ValueError("Stored chat history differs from live delivery order")
    return sum(map(len, saved.values()))
