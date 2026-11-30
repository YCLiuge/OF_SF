"""Replay a public plaza heartbeat while a separate operator connection changes mail and events."""
import argparse
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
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
