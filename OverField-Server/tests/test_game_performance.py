"""Verify sampled native timings and connection admission during durable maintenance."""
import argparse
import json
from pathlib import Path
import socket
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic, sleep
from unittest.mock import patch

from local_game_service import LocalGameService, MsgId, pb
from local_identity import LocalIdentity
from test_game_realm import join_after_intro, login
from test_observed_initialization import call


def verify(root, resources):
    identity = LocalIdentity(root / "identity.sqlite3")
    slot, password = identity.create_profile("Timing")
    host = LocalGameService(identity, root, resources, port=0)
    with patch.dict("os.environ", {"OF_GAME_PERF_SAMPLE_EVERY": "1"}):
        with patch("game_performance._log.info") as startup:
            host.start()
            configuration = startup.call_args.args[1]
            assert '"journal_mode": "wal"' in configuration
            assert '"synchronous": 2' in configuration
            assert '"sample_every": 1' in configuration
    started, release = Event(), Event()
    original = host._flush_poses

    def stall(*args):
        if not args and not started.is_set():
            started.set()
            assert release.wait(10), "Maintenance was not released"
        return original(*args)

    try:
        sock, _, _ = login(host.port, identity.issue_ticket(slot, password))
        with sock:
            join_after_intro(sock)
            assert call(sock, "PlayerPing", client_time_ms=19).client_time_ms == 19
            assert call(sock, "ChangeSign", sign="timed configuration").status == pb.StatusCode_OK
            deadline = monotonic() + 1
            while True:
                with host.performance.lock:
                    samples = host.performance.stats
                    ping = set(samples.get(MsgId.PlayerPingReq, {}))
                    profile = set(samples.get(MsgId.ChangeSignReq, {}))
                if ping and profile:
                    break
                assert monotonic() < deadline, "Sampled requests did not reach the statistics window"
                sleep(0.005)
            assert ping >= {"request", "storage_wait", "scene_wait", "database_scope"}
            assert profile >= {"request", "storage_wait", "transaction_exit", "publish_scene_wait"}
            host.performance.request("other", lambda: None)
            with patch("game_performance._log.info") as logged:
                host.performance.report(final=True)
                output = json.loads(logged.call_args.args[1])
                assert set(output["requests_by_message_id"]) >= {str(MsgId.PlayerPingReq), "other"}
            with patch.object(host, "_flush_poses", side_effect=stall):
                with host.lock:
                    host.pending_poses[host.active[slot].player_id] = None
                    host.next_pose_flush = 0
                try:
                    assert started.wait(5), "Idle interval did not start maintenance"
                    # The native admission set changes after the listener accepts
                    # the socket. A TCP handshake alone would pass with a blocked acceptor.
                    with socket.create_connection(("127.0.0.1", host.port), timeout=3):
                        deadline = monotonic() + 1
                        while True:
                            with host.connections_lock:
                                if len(host.connections) == 2:
                                    break
                            assert monotonic() < deadline, "Maintenance blocked TCP admission"
                            sleep(0.005)
                finally:
                    with host.scene_lock:
                        host.pending_poses.clear()
                    release.set()
    finally:
        thread = host.maintenance_thread
        host.stop()
        assert not thread.is_alive()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--resources", type=Path, required=True)
    with TemporaryDirectory() as directory:
        verify(Path(directory), parser.parse_args().resources)
    print("PASS sampled native timings and TCP admission during blocked maintenance.")
