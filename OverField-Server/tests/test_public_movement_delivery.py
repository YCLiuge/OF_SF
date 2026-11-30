"""Verify public movement ordering, all-or-nothing frame preparation and slow-reader isolation."""
import socket
from unittest import TestCase, main
from unittest.mock import patch

from handlers.PlayerSceneRecord import Handler
from local_game_service import LocalGameService, MsgId, Session, pb
from local_game_wire import encode
import realm_uids


class PublicMovementDelivery(TestCase):
    def setUp(self):
        self.host = LocalGameService.__new__(LocalGameService)
        self.host.handlers = {MsgId.PlayerSceneRecordReq: Handler()}
        self.host.pending_publish = set()
        self.host.pending_poses = {}
        self.peers = []
        for i, sequence in enumerate((0xffffffff, 127, 127, 16384)):
            sock = socket.socket()
            self.addCleanup(sock.close)
            peer = Session(sock, str(i), i + 1, str(i))
            peer.sequence = sequence
            peer.pending_publish = self.host.pending_publish
            peer.scene_player.team.char1.char_id = 101001
            self.peers.append(peer)
        self.host.scene_members = {(9999, 1): set(self.peers)}
        self.request = pb.PlayerSceneRecordReq()
        self.request.data.char_recorder_data_lst.add(char_id=101001).pos.x = 27

    def move(self):
        self.host._public_movement(self.peers[0], self.request.SerializeToString(), 17)

    def frame(self, uid, sequence):
        notice = pb.PlayerSceneSyncDataNotice(status=pb.StatusCode_OK)
        notice.data.add(player_id=uid).data.add().CopyFrom(self.request.data)
        return encode(MsgId.PlayerSceneSyncDataNotice, notice.SerializeToString(), 0, sequence)

    def test_shared_frames_and_slow_receiver(self):
        slow = self.peers[-1]
        for _ in range(slow.outbox.maxsize):
            self.assertTrue(slow.outbox.offer(b"x"))
        with patch.object(realm_uids, "_legacy", {1: 1000001}):
            self.move()
        first, second, third = [p.outbox.get_nowait() for p in self.peers[:-1]]
        self.assertEqual(first, self.frame(1000001, 0xffffffff))
        self.assertEqual(second, self.frame(1000001, 127))
        self.assertIs(second, third)
        self.assertEqual([p.sequence for p in self.peers], [1, 128, 128, 16385])
        self.assertEqual(self.host.pending_poses[1].position.x, 27)
        self.assertFalse(slow.running)
        self.assertEqual(slow.outstanding, slow.outbox.maxsize)

    def test_late_failure_publishes_nothing(self):
        original = [p.sequence for p in self.peers]
        with patch.object(self.host, "_movement", side_effect=ValueError("invalid pose")):
            with self.assertRaisesRegex(ValueError, "invalid pose"):
                self.move()
        self.assertTrue(all(p.outbox.empty() for p in self.peers))
        self.assertEqual([p.sequence for p in self.peers], original)
        self.assertFalse(self.host.pending_publish)

    def test_pending_response_precedes_movement(self):
        peer = self.peers[1]
        peer.send(MsgId.PlayerPingRsp, pb.PlayerPingRsp(), 13)
        pending = peer.responses[0]
        sequence = peer.sequence
        self.move()
        self.assertEqual(peer.outbox.get_nowait(), pending)
        self.assertEqual(peer.outbox.get_nowait(), self.frame(1, sequence))
        self.assertFalse(self.host.pending_publish)


if __name__ == "__main__":
    main()
