"""Check core-authorized update warnings through HTTP and the native game connection."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
import http.client
from itertools import count
import json
from pathlib import Path
from secrets import token_urlsafe
from tempfile import TemporaryDirectory
from time import monotonic
from uuid import uuid4

from local_game_service import LocalGameService, MsgId, pb
from local_identity import LocalIdentity
from realm_admin import OPERATIONS
from realm_admin_accounts import Operators
from realm_admin_http import PREFIX, listener
from test_game_realm import join, login
from test_native_events import rpc
from test_realm_admin_http import ports
from utils import db


def run(root, resources):
    identity = LocalIdentity(root / "identity.sqlite3")
    game = LocalGameService(identity, root, resources, port=0)
    operator_port = ports()[0]
    owner = token_urlsafe(32)
    helper_password = token_urlsafe(16)
    warning_id = uuid4().hex
    other_id = uuid4().hex
    sequences = count(30)
    notices = {MsgId.GmNotice: pb.GmNotice}

    def request(path, body, *, token=None, cookie=None, method="POST"):
        headers = {"Content-Type": "application/json"}
        if token:
            headers["Authorization"] = "Bearer " + token
        if cookie:
            headers["Cookie"] = cookie
        conn = http.client.HTTPConnection("127.0.0.1", operator_port, timeout=3)
        try:
            conn.request(method, PREFIX + path, None if body is None else json.dumps(body), headers)
            reply = conn.getresponse()
            return reply.status, json.loads(reply.read()), reply.getheader("Set-Cookie")
        finally:
            conn.close()

    def warn(operation_id, **authorization):
        return request("/operations/update-warning", {"operation_id": operation_id}, **authorization)

    def player(stack, name):
        account = identity.create_profile(name)
        sock, _, _ = login(game.port, identity.issue_ticket(*account))
        stack.enter_context(sock)
        join(sock)
        return sock

    def received(sock):
        _, frames = rpc(sock, "PlayerPing", next(sequences), notices=notices, client_time_ms=123)
        assert all(frame.status == pb.StatusCode_OK for frame in frames)
        return [line for frame in frames for line in frame.notice]

    game.start()
    try:
        with listener((operator_port, ("Bearer " + owner).encode("ascii")), root,
                      lambda _: None, live_game=game), ExitStack() as stack:
            a = player(stack, "更新测试甲")
            b = player(stack, "更新测试乙")
            helper = Operators(root, OPERATIONS).create("helper", helper_password, "operator", ["realm.status"])
            assert request("/operators/permissions", {
                "username": "helper", "operations": ["update-warning"], "revision": helper["revision"],
            }, token=owner)[0] == 400
            status, _, cookie = request("/auth/login", {"username": "helper", "password": helper_password})
            assert status == 200
            cookie = cookie.split(";", 1)[0]
            assert warn(warning_id)[0] == 401
            assert warn(warning_id, cookie=cookie)[0] == 403
            assert warn("invalid", token=owner)[0] == 400
            assert request("/operations/update-warning", None, token=owner, method="GET")[0] == 405
            assert not received(a) and not received(b)

            with ThreadPoolExecutor(2) as callers:
                replies = list(callers.map(lambda _: warn(warning_id, token=owner), range(2)))
            assert all(status == 200 and 0 < body["result"]["remaining_seconds"] <= 120
                       and body["result"]["recipients"] == 2 for status, body, _ in replies)
            assert max(body["result"]["remaining_seconds"] for _, body, _ in replies) == 120
            for sock in (a, b):
                lines = received(sock)
                assert len(lines) == 1 and "2 分钟" in lines[0] and "重启" in lines[0]

            status, body, _ = warn(warning_id, token=owner)
            assert status == 200 and 0 < body["result"]["remaining_seconds"] <= 120
            assert body["result"]["recipients"] == 2
            assert warn(other_id, token=owner)[0] == 409
            assert not received(a) and not received(b)

            late = player(stack, "更新测试丙")
            lines = received(late)
            assert len(lines) == 1 and "更新" in lines[0]
            assert not received(late)

            with game.scene_lock:
                game._update_warning = (warning_id, monotonic() - 1, 2)
            after = player(stack, "更新测试丁")
            assert not received(after)
            status, body, _ = warn(warning_id, token=owner)
            assert status == 200 and body["result"] == {"remaining_seconds": 0, "recipients": 2}
            assert not received(a) and not received(b) and not received(late)
            with game.lock:
                assert db.conn.execute("SELECT count(*) FROM private_chat_messages").fetchone() == (0,)
    finally:
        game.stop()
    print("PASS core-only update warning, native marquee, retry, late joins and expiry.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--resources", type=Path, required=True)
    args = parser.parse_args()
    with TemporaryDirectory() as directory:
        run(Path(directory), args.resources)
