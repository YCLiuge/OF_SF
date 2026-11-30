"""Close ordinary and resumable native TCP sessions together and check the identity database."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from unittest.mock import patch

from local_game_service import LocalGameService
from local_identity import LocalIdentity, InvalidTicket, _digest, consume_game_ticket
import realm_accounts as accounts
from realm_rules import configure
from test_game_realm import login


def run(root, resources, clients):
    configure(root, {"game_connections": clients})
    clock = lambda: 1800000000
    identity = LocalIdentity(root / "identity.sqlite3", clock=clock)
    other = LocalIdentity(identity.path, clock=clock)
    host = LocalGameService(identity, root, resources, port=0)
    host.start()
    try:
        # A backend override remains responsible for ticket verification.
        with patch.object(LocalIdentity, "resolve_ticket", autospec=True, return_value="custom") as verify:
            assert consume_game_ticket(identity, "custom-ticket") == ("custom", _digest("custom-ticket"))
            verify.assert_called_once_with(identity, "custom-ticket")
        grants, tickets = {}, []
        for i in range(clients):
            slot, key = identity.create_profile(f"End{i}")
            ticket = identity.issue_ticket(slot, key)
            if i % 2 == 0:
                # Fixture accounts never authenticate by password. Use the real reservation path.
                with identity._write() as db:
                    db.execute("INSERT INTO realm_accounts VALUES(?,?,x'00',x'00',32768,8,1)", (f"End{i}", slot))
                grant = accounts.reserve_native(identity, {"slot": slot, "ticket": ticket})
                plain = identity.issue_ticket(slot, key)
                assert consume_game_ticket(identity, plain) == (slot, None)
                grants[slot] = grant
                ticket = grant["ticket"]
            tickets.append(ticket)

        with ExitStack() as clients_open:
            for ticket in tickets:
                sock, _, _ = login(host.port, ticket)
                clients_open.enter_context(sock)
            with patch.object(accounts, "end_native_session", wraps=accounts.end_native_session) as endings:
                clients_open.close()
                with host.connections_lock:
                    assert host.connections_lock.wait_for(lambda: not host.connections, timeout=60)
                assert {entry.args[1] for entry in endings.call_args_list} == grants.keys()
                assert endings.call_count == len(grants)

        with closing(sqlite3.connect(identity.path)) as db:
            rows = dict(db.execute("SELECT slot,reconnect_until FROM realm_native_resume"))
            assert rows == dict.fromkeys(grants, clock() + accounts.RESUME_GRACE)
        def rotate(entry):
            slot, old = entry
            current = accounts.reserve_native(other, {"slot":slot, "resume":old["resume"]})
            _, digest = consume_game_ticket(identity, current["ticket"])
            assert digest == _digest(current["ticket"])
            # A late close from an earlier game session cannot revoke its replacement.
            accounts.end_native_session(other, slot, _digest(old["ticket"]), logout=True)
            with closing(sqlite3.connect(other.path)) as db:
                assert db.execute("SELECT game_digest,reconnect_until FROM realm_native_resume WHERE slot=?",
                                  (slot,)).fetchone() == (digest, 0)
            accounts.end_native_session(identity, slot, digest, logout=True)
            try:
                identity.resolve_ticket(current["ticket"])
            except InvalidTicket:
                return
            raise AssertionError("Consumed game ticket was reusable")
        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(rotate, grants.items()))
        with closing(sqlite3.connect(identity.path)) as db:
            assert db.execute("SELECT count(*) FROM realm_native_resume").fetchone() == (0,)
            assert db.execute("SELECT count(*) FROM tickets").fetchone() == (0,)
    finally:
        host.stop()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--resources", required=True, type=Path)
    parser.add_argument("--clients", type=int, default=12)
    args = parser.parse_args()
    if not 2 <= args.clients <= 4096:
        parser.error("choose 2 to 4096 clients")
    with TemporaryDirectory(prefix="of-disconnect-") as temp:
        run(Path(temp), args.resources, args.clients)
    print(f"PASS {args.clients} native disconnects, ordinary tickets skip writes and resumable grants rotate and revoke.")
