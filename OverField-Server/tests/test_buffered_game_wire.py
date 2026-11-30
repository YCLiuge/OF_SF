"""Verify the persistent native frame reader, including fragmented and queued input."""
import io
import socket
import struct
import unittest

from local_game_wire import MAX_BODY, MAX_HEADER, PacketHead, buffered_input, encode, receive_buffered


class Fragmented(io.BytesIO):
    def readinto(self, target):
        return super().readinto(memoryview(target)[:3])


def frame(header, body=b""):
    blob = header.SerializeToString()
    return struct.pack(">H", len(blob)) + blob + body


class BufferedGameWireTest(unittest.TestCase):
    def test_fragmented_and_consecutive_frames(self):
        compressed = b"\x0a\x04ab\x1e\x02\x00"
        frames = (encode(5, b"", 1), encode(6, b"hello", 2),
                  frame(PacketHead(msg_id=7, flag=1, body_len=len(compressed)), compressed))
        with io.BufferedReader(Fragmented(b"".join(frames)), buffer_size=8) as stream:
            for expected in ((5, 1, b""), (6, 2, b"hello"), (7, 0, b"ababababab")):
                head, body = receive_buffered(stream)
                self.assertEqual((head.msg_id, head.packet_id, body), expected)
            with self.assertRaises(EOFError):
                receive_buffered(stream)

    def test_truncated_prefix_header_and_body(self):
        packet = encode(12, b"truncated")
        for end in range(len(packet)):
            with self.subTest(end=end), self.assertRaises(EOFError):
                receive_buffered(io.BytesIO(packet[:end]))

    def test_size_limits(self):
        body = b"x" * MAX_BODY
        self.assertEqual(receive_buffered(io.BytesIO(encode(42, body)))[1], body)
        # An unknown length-delimited field may legally fill the rest of the header.
        header = PacketHead(msg_id=42).SerializeToString()
        padding = MAX_HEADER - len(header) - 2
        header += b"\x3a" + bytes([padding]) + bytes(padding)
        head, empty = receive_buffered(io.BytesIO(struct.pack(">H", len(header)) + header))
        self.assertEqual((head.msg_id, empty), (42, b""))
        for size in (0, MAX_HEADER + 1):
            with self.assertRaisesRegex(ValueError, "invalid header size"):
                receive_buffered(io.BytesIO(struct.pack(">H", size)))
        for extra in ({"body_len": MAX_BODY + 1}, {"flag": 2}, {"total_pack_count": 2}):
            with self.assertRaisesRegex(ValueError, "unsupported frame"):
                receive_buffered(io.BytesIO(frame(PacketHead(msg_id=42, **extra))))

    def test_single_frame_completes_while_socket_remains_open(self):
        receiver, sender = socket.socketpair()
        with receiver, sender, buffered_input(receiver) as stream:
            receiver.settimeout(0.1)
            sender.sendall(encode(3, b"one"))
            self.assertEqual(receive_buffered(stream)[1], b"one")
            with self.assertRaises(TimeoutError):
                receive_buffered(stream)

    def test_reader_allows_immediate_socket_close(self):
        receiver, sender = socket.socketpair()
        with receiver, sender, buffered_input(receiver):
            receiver.close()
            self.assertEqual(receiver.fileno(), -1)


if __name__ == "__main__":
    unittest.main()
