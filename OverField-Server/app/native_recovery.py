"""Bounded replay for one authenticated private gameplay connection."""
from collections import deque
from threading import Lock

from network.msg_id import MsgId
from proto import net_pb2 as pb
from local_game_wire import encode, receive


class NativeRecovery:
    # Unity retains at most 100 requests. Do not span a counter wrap or an unknown mutation.
    LIMIT = 100
    HISTORY_BYTES = 2 * 1024 * 1024

    def __init__(self):
        self.lock = Lock()
        self.pending = deque()
        self.frames = deque()
        self.frame_bytes = 0
        self.last_client = 0
        self.last_server = 0
        self.scene = None
        self.valid = True

    def restart(self):
        with self.lock:
            self.frames.clear()
            self.pending.clear()
            self.frame_bytes = self.last_client = self.last_server = 0
            self.valid = True
            self.scene = None

    def received(self, head):
        with self.lock:
            if head.seq_id:
                if self.last_client and head.seq_id <= self.last_client:
                    self.valid = False
                self.last_client = head.seq_id

    def forwarding(self, head, expect):
        with self.lock:
            if len(self.pending) >= self.LIMIT:
                self.valid = False
                self.pending.clear()
            self.pending.append((head.packet_id, expect, head.msg_id != MsgId.PlayerPingReq))

    def confirmed(self, head):
        with self.lock:
            for index, (packet, expect, _) in enumerate(self.pending):
                if head.msg_id == expect and head.packet_id == packet:
                    # Realm gameplay dispatches each request and commits before reading the next.
                    for _ in range(index + 1):
                        self.pending.popleft()
                    break

    def remember(self, seq, frame):
        if not seq:
            return
        with self.lock:
            if self.last_server and self.last_server + 1 != seq:
                self.valid = False
            self.last_server = seq
            self.frames.append((seq, frame))
            self.frame_bytes += len(frame)
            while len(self.frames) > self.LIMIT or self.frame_bytes > self.HISTORY_BYTES:
                self.frame_bytes -= len(self.frames.popleft()[1])

    def entered(self, scene):
        with self.lock:
            self.scene = (scene.scene_id, scene.channel_id)

    def resume(self, request, scene_id, channel_id):
        with self.lock:
            current = request.server_seq_id
            if not (self.scene == (scene_id, channel_id) and self.valid and not any(row[2] for row in self.pending)
                    and self.last_client <= request.client_seq_id <= self.last_client + self.LIMIT
                    and 0 <= current <= self.last_server < 0xffffffff):
                return None
            if current < self.last_server and (not self.frames or self.frames[0][0] > current + 1):
                return None
            self.pending.clear()
            return self.last_client, self.last_server, tuple(frame for seq, frame in self.frames if seq > current)


def load_scene(stream, player_id, scene_id, channel_id):
    """Complete a normal realm join before Unity is told it can resume."""
    stream.sendall(encode(MsgId.PlayerMainDataReq, b"", 1))
    buffered = []
    total = 0
    main = None
    for _ in range(512):
        head, body = receive(stream)
        total += len(body)
        if total > 8 * 1024 * 1024:
            break
        if head.msg_id == MsgId.PlayerMainDataRsp:
            main = pb.PlayerMainDataRsp.FromString(body)
            if (head.packet_id != 1 or main.status != pb.StatusCode_OK
                    or (main.player_id, main.scene_id, main.channel_id) != (player_id, scene_id, channel_id)):
                break
            head.packet_id = 0  # The snapshot originates at the realm, without a Unity request.
        buffered.append((head, body))
        if head.msg_id == MsgId.SceneDataNotice:
            scene = pb.SceneDataNotice.FromString(body)
            if main and (scene.data.scene_id, scene.data.channel_id) == (scene_id, channel_id):
                return main, buffered
            break
    raise ValueError("Could not restore the saved private scene")
