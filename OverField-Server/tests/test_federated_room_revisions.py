"""Filtered federation snapshots, directional revisions and a 1,280-actor subscription load."""
import json
from types import SimpleNamespace
import unittest

from federated_scene import LEASE, SceneOwner


def actor(uid, channel, scene=10):
    return [uid, scene, channel, "旅人", 101001, 15, 1, [11, 0, 20, 2], [0, 0, 0, 0]]


class Shard:
    def __init__(self, count, owner_type=SceneOwner):
        self.nodes = [str(i) for i in range(count)]
        self.ranges = {node: (1000001+i*1000, 1001000+i*1000) for i, node in enumerate(self.nodes)}
        self.sequences = dict.fromkeys(self.nodes, 0)
        self.clock = 10.0
        self.world = SimpleNamespace(node_id="0", owners={10:"0", 11:"0"}, uid_ranges=self.ranges)
        self.owner = owner_type(self.world, (1, 1000), lambda: self.clock)

    def change(self, node, rows=None):
        self.sequences[node] += 1
        request = {"epoch":1, "sequence":self.sequences[node]}
        if rows is None:
            request.update(op="scene.renew", boot=self.owner.boot)
        else:
            request.update(op="scene.publish", actors=rows)
        return self.owner.exchange(node, request)["sources"]

    def read(self, node, peer):
        return self.owner.exchange(node, {"op":"scene.read", "source":peer})


def subscription_load(owner_type=SceneOwner):
    shard = Shard(16, owner_type)
    rows = {}
    for i, node in enumerate(shard.nodes):
        others = [j for j in range(16) if j != i]
        # Every node pair shares one channel. A source spans 15 different channels.
        channels = [1 + min(i,j) * 16 + max(i,j) for j in others]
        start = shard.ranges[node][0]
        rows[node] = [actor(start+k, channels[k % 15]) for k in range(80)]
        shard.change(node, rows[node])
    revisions, views = {}, {}

    def poll():
        reads = size = 0
        for node in shard.nodes:
            subscribed = {row[2] for row in rows[node]}
            for peer, revision in shard.change(node).items():
                key = node, peer
                if revision != revisions.get(key):
                    reply = shard.read(node, peer)
                    assert reply["revision"] == revision
                    reads += 1
                    size += len(json.dumps(reply, separators=(",",":"), ensure_ascii=False).encode("utf-8"))
                    revisions[key], views[key] = revision, reply["actors"]
                assert views[key] == [row for row in rows[peer] if row[2] in subscribed]
        return reads, size

    assert poll()[0] == 16*15
    reads = size = 0
    for step in range(32):
        node = shard.nodes[step % 16]
        rows[node][step][7][0] += 1
        shard.change(node, rows[node])
        n, b = poll()
        reads += n
        size += b
    return reads, size


class RoomRevisions(unittest.TestCase):
    def test_directions_departures_and_wire_order(self):
        shard = Shard(2)
        a = [actor(1000001, 2), actor(1000002, 1), actor(1000003, 2), actor(1000004, 1, scene=11)]
        b = [actor(1001001, 1), actor(1001002, 2)]
        shard.change("0", a)
        initial = shard.change("1", b)["0"]
        reverse = shard.change("0")["1"]
        self.assertEqual(shard.read("1","0"), {"actors":a[:3], "revision":initial})
        a[-1][3] = "别的地图"
        self.assertEqual(shard.change("0", a)["1"], reverse)
        self.assertEqual(shard.change("1")["0"], initial)
        a[1][3] = "可见改名"
        self.assertEqual(shard.change("0", a)["1"], reverse)
        changed = shard.change("1")["0"]
        self.assertGreater(changed, initial)
        # Subscriber drops channel 2, but both nodes still share channel 1.
        narrowed = shard.change("1", b[:1])["0"]
        self.assertGreater(narrowed, changed)
        self.assertEqual(shard.read("1","0"), {"actors":a[1:2], "revision":narrowed})
        shard.change("0", a[2:])
        self.assertEqual(shard.change("1"), {})
        self.assertEqual(shard.read("1","0"), {"actors":[], "revision":0})

    def test_expiry_and_new_generation(self):
        shard = Shard(2)
        source = [actor(1000001, 1)]
        shard.change("0", source)
        old = shard.change("1", [actor(1001001, 1)])["0"]
        shard.clock += LEASE / 2
        shard.change("1")
        shard.clock += LEASE / 2
        self.assertEqual(shard.change("1"), {})
        self.assertEqual(shard.read("1","0")["actors"], [])
        with self.assertRaises(ValueError):
            shard.change("0")
        shard.change("0", source)
        self.assertGreater(shard.change("1")["0"], old)

    def test_one_read_per_changed_room_at_scale(self):
        reads, size = subscription_load()
        self.assertEqual(reads, 32)
        self.assertGreater(size, 0)


if __name__ == "__main__":
    unittest.main()
