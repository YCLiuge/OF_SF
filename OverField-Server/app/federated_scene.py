"""Authenticated, expiring player snapshots for public scenes owned by this node."""
from dataclasses import dataclass, field
from heapq import merge
from threading import Lock
from time import monotonic
from uuid import uuid4

from federation_topology import channel_routes, owns_room


LEASE = 6.0
MAX_PLAYERS = 512
MAX_COUNTER = (1 << 63) - 1


def integer(value, low, high):
    return type(value) is int and low <= value <= high


def vector(value):
    return (isinstance(value, list) and len(value) == 4
            and all(integer(n, -(1 << 31), (1 << 31) - 1) for n in value[:3])
            and integer(value[3], 0, 9))


@dataclass(frozen=True)
class Actor:
    uid: int
    scene: int
    channel: int
    name: str
    character: int
    level: int
    weapon: int
    position: tuple
    rotation: tuple

    @property
    def room(self):
        return self.scene, self.channel

    def wire(self):
        return [self.uid, self.scene, self.channel, self.name, self.character, self.level,
                self.weapon, list(self.position), list(self.rotation)]


def actors_from(rows, uid_range, scenes, public_channels):
    if not isinstance(rows, list) or len(rows) > MAX_PLAYERS:
        raise ValueError("Invalid number of scene actors")
    actors = {}
    for row in rows:
        if not isinstance(row, list) or len(row) != 9:
            raise ValueError("Invalid scene actor")
        uid, scene, channel, name, character, level, weapon, pos, rot = row
        if (not integer(uid, *uid_range) or uid in actors or not integer(scene, 1, 0xffffffff)
                or not integer(channel, *public_channels) or not owns_room(scenes, scene, channel)
                or not isinstance(name, str) or not name or len(name) > 64
                or any(ord(c) < 32 or 0xd800 <= ord(c) <= 0xdfff for c in name)
                or not integer(character, 1, 0xffffffff) or not integer(level, 0, 0xffffffff)
                or not integer(weapon, 0, 0xffffffff) or not vector(pos) or not vector(rot)):
            raise ValueError("Actor is outside the public scene or its home node range")
        actors[uid] = Actor(uid, scene, channel, name, character, level, weapon, tuple(pos), tuple(rot))
    return actors


@dataclass
class Publication:
    stamp: tuple
    expires: float
    actors: dict = field(default_factory=dict)
    rooms: dict = field(default_factory=dict)
    sources: dict = field(default_factory=dict)

    def replace(self, actors):
        changed = {self.actors[uid].room for uid in self.actors.keys() - actors.keys()}
        rooms = {}
        for rank, actor in enumerate(actors.values()):
            rooms.setdefault(actor.room, []).append((rank, actor))
            before = self.actors.get(actor.uid)
            if before != actor:
                changed.add(actor.room)
                if before is not None:
                    changed.add(before.room)
        subscriptions_changed = self.rooms.keys() ^ rooms.keys()
        self.actors, self.rooms = actors, rooms
        return changed, subscriptions_changed

    def visible_to(self, reader):
        common = self.rooms.keys() & reader.rooms.keys()
        if len(common) == len(self.rooms):
            return [actor.wire() for actor in self.actors.values()]
        groups = [self.rooms[room] for room in common]
        # Ranks preserve the source's wire order when several shared rooms interleave.
        selected = groups[0] if len(groups) == 1 else merge(*groups)
        return [actor.wire() for _, actor in selected]


class SceneOwner:
    """Only the certificate-bound source may replace its own presence in this shard."""
    def __init__(self, world, public_channels, clock=monotonic):
        self.world = world
        self.scenes = channel_routes(world.owners).get(world.node_id, {})
        self.channels = public_channels
        self.clock = clock
        self.by_node = {}
        self.lock = Lock()
        self.version = 0
        self.boot = uuid4().hex

    def exchange(self, node, request):
        with self.lock:
            return self._exchange(node, request)

    def _exchange(self, node, request):
        now = self.clock()
        for expired, state in self.by_node.items():
            if state.rooms and state.expires <= now:
                for peer in state.sources:
                    del self.by_node[peer].sources[expired]
                state.sources.clear()
                state.actors.clear()
                state.rooms.clear()
        if node not in self.world.uid_ranges or not isinstance(request, dict):
            raise ValueError("Unknown scene source")
        if request.get("op") == "scene.read" and set(request) == {"op", "source"}:
            source = request["source"]
            if not isinstance(source, str) or source not in self.world.uid_ranges or source == node:
                raise ValueError("Unknown remote scene source")
            reader = self.by_node.get(node)
            target = self.by_node.get(source)
            revision = reader.sources.get(source, 0) if reader else 0
            if not revision:
                return {"actors": [], "revision": 0}
            return {"actors": target.visible_to(reader), "revision": revision}
        operation = request.get("op")
        extra = "boot" if operation == "scene.renew" else "actors"
        if operation not in {"scene.publish", "scene.renew"} or set(request) != {"op", "epoch", "sequence", extra}:
            raise ValueError("Unknown scene operation")
        if not all(integer(request[key], 1, MAX_COUNTER) for key in ("epoch", "sequence")):
            raise ValueError("Invalid publisher generation")
        stamp = request["epoch"], request["sequence"]
        old = self.by_node.get(node)
        if old and stamp <= old.stamp:
            raise ValueError("Stale scene snapshot")
        if operation == "scene.renew":
            if request["boot"] != self.boot or not old or old.expires <= now or old.stamp[0] != stamp[0]:
                raise ValueError("Resubmit a full scene snapshot")
            old.stamp, old.expires = stamp, now + LEASE
        else:
            actors = actors_from(request["actors"], self.world.uid_ranges[node], self.scenes, self.channels)
            if old is None:
                old = self.by_node[node] = Publication(stamp, now + LEASE)
            changed, subscriptions_changed = old.replace(actors)
            old.stamp, old.expires = stamp, now + LEASE
            if changed:
                self.version += 1
                for peer, other in self.by_node.items():
                    if peer == node or changed.isdisjoint(other.rooms):
                        continue
                    if old.rooms.keys().isdisjoint(other.rooms):
                        other.sources.pop(node, None)
                        old.sources.pop(peer, None)
                    else:
                        # Each direction has its own revision. Moving within a
                        # room changes others' view of this node, never its view of them.
                        other.sources[node] = self.version
                        if not subscriptions_changed.isdisjoint(other.rooms):
                            old.sources[peer] = self.version
        return {"boot": self.boot, "sources": old.sources.copy()}
