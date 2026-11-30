"""Replay a public plaza heartbeat while a separate operator connection changes mail and events."""
import argparse
from datetime import datetime
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from local_game_service import LocalGameService, MsgId, pb
from local_identity import LocalIdentity
from private_shop import CN
from realm_events import configure
from realm_mail import send
from test_game_realm import join_after_intro, login
from test_native_events import rpc
from utils import db


def check_fireworks_schedule(session, instant):
    import private_fireworks
    # Guests in different public channels share the schedule, but each receives
    # an independent protobuf. Clock, operator and resource changes take effect immediately.
    peer = SimpleNamespace(scene_id=session.scene_id, dungeon=session.dungeon,
                           realm_rules=session.realm_rules, channel_id=session.realm_rules.public_min)
    end = instant.replace(hour=20, minute=2, second=0, microsecond=0)
    def settings(close):
        return json.dumps({"events": [dict(id=5082, enabled=True, opens_at="2026-11-24 00:00:00",
                                          closes_at=close)]})
    raw = settings("2026-11-24 20:02:00")
    longer = settings("2026-11-24 20:05:00")
    with patch.object(private_fireworks, "schedule", wraps=private_fireworks.schedule) as calculate:
        original = private_fireworks.show(session, end, raw)
        assert original.fireworks_duration_time == 121
        original.fireworks_duration_time = 1
        assert private_fireworks.show(peer, end.replace(microsecond=999999), raw).fireworks_duration_time == 121
        assert calculate.call_count == 1
        assert private_fireworks.show(peer, end, longer).fireworks_duration_time == 301
        assert calculate.call_count == 2
        # A new immutable catalog can use the very same persisted settings.
        tables = private_fireworks.res._tables
        with patch.dict(tables, Activity=dict(tables["Activity"])):
            assert private_fireworks.show(peer, end, longer).fireworks_duration_time == 301
        assert calculate.call_count == 3
        assert private_fireworks.show(peer, end.replace(second=1), raw) is None
        assert private_fireworks.show(peer, end.replace(second=1, microsecond=500000), raw) is None
        assert calculate.call_count == 4
        assert private_fireworks.show(peer, end, raw).fireworks_duration_time == 121


def run(root, resources):
    identity = LocalIdentity(root / "identity.sqlite3")
    account = identity.create_profile("心跳测试")
    realm = LocalGameService(identity, root, resources, port=0)
    clock = [datetime(2026, 11, 24, 19, 59, tzinfo=CN)]

    def submit(title):
        return send(root, dict(scope="ongoing", title=title, body=title, request_id=str(uuid4())))["id"]

    with patch("private_shop.now", new=lambda: clock[0]):
        realm.start()
        try:
            sock, _, pid = login(realm.port, identity.issue_ticket(*account))
            with sock:
                join_after_intro(sock)
                with realm.lock:
                    check_fireworks_schedule(realm.active[account[0]], clock[0])
                handler = realm.handlers[MsgId.PlayerPingReq]
                original = handler.handle
                frames, queries = [], []

                def trace(session, body, packet):
                    db.conn.set_trace_callback(queries.append)
                    try:
                        with patch.object(session, "send", wraps=session.send) as sent:
                            original(session, body, packet)
                            frames.extend((c.args[0], c.args[1]) for c in sent.call_args_list)
                    finally:
                        db.conn.set_trace_callback(None)

                def pulse(seq, due):
                    with realm.lock:
                        realm.active[account[0]].mail_poll_at = 0 if due else float("inf")
                    frames.clear()
                    queries.clear()
                    reply, _ = rpc(sock, "PlayerPing", seq, client_time_ms=seq)
                    assert reply.client_time_ms == seq and frames[0][0] == MsgId.PlayerPingRsp
                    return [kind for kind, _ in frames]

                def check_reads(due):
                    config = [q for q in queries if "authority.private_event_config" in q]
                    bounds = [q for q in queries if "max(id) FROM authority.realm_mail_batches" in q]
                    assert len(config) == 1
                    assert bounds == (config if due else [])

                with patch.object(handler, "handle", new=trace):
                    # No settings row is a valid snapshot. Holding it must not trigger another query.
                    pulse(10, True)
                    check_reads(True)
                    pulse(11, False)
                    check_reads(False)

                    sakura = dict(id=5082, enabled=True, opens_at="2026-11-24 00:00:00",
                                  closes_at="2026-11-24 20:02:00")
                    configure(root, {"events": [sakura]})
                    expired = submit("过期心跳邮件")
                    active = submit("本次心跳邮件")
                    with identity._write() as writer:
                        writer.execute("UPDATE realm_mail_batches SET issued=0 WHERE id=?", (expired,))
                    clock[0] = clock[0].replace(hour=20, minute=2)
                    kinds = pulse(12, True)
                    assert kinds.index(MsgId.FireworksStartNotice) < kinds.index(MsgId.ReceiveMailNotice)
                    assert kinds.index(MsgId.ReceiveMailNotice) < kinds.index(MsgId.ActivityChangeNotice)
                    fire = next(msg for kind, msg in frames if kind == MsgId.FireworksStartNotice)
                    assert fire.fireworks_info.fireworks_duration_time == 121
                    assert [msg.mail.title for kind, msg in frames if kind == MsgId.ReceiveMailNotice] == ["本次心跳邮件"]
                    assert any(msg.is_open and 5082 in msg.activity_id for kind, msg in frames
                               if kind == MsgId.ActivityChangeNotice)
                    pulse(13, True)
                    check_reads(True)
                    assert len(frames) == 1

                    clock[0] = clock[0].replace(second=1)
                    kinds = pulse(14, False)
                    assert MsgId.ServerSceneSyncDataNotice in kinds and MsgId.FireworksStartNotice not in kinds
                    assert any(not msg.is_open and 5082 in msg.activity_id for kind, msg in frames
                               if kind == MsgId.ActivityChangeNotice)
                    with realm.lock:
                        cursor, = db.conn.execute("SELECT last_batch FROM realm_mail_cursor WHERE player_id=?",
                                                  (pid,)).fetchone()
                        assert cursor == active
                        titles = [pb.MailBriefData.FromString(blob).title for blob in db.get_mail(pid)]
                        assert "过期心跳邮件" not in titles and titles.count("本次心跳邮件") == 1
        finally:
            realm.stop()
    print("PASS fresh ping configuration, due mailbox, expired letter, fireworks boundary and ordered native notices.")


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("--resources", type=Path, required=True)
    with TemporaryDirectory() as tmp:
        run(Path(tmp), cli.parse_args().resources)
