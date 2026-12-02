"""Ordinary chat can be prepared privately, then written without emitting native frames."""
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, RLock
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import private_chat as chat
from private_chat_text import ProtectedChat
from proto import net_pb2 as pb


class ChatTextPreparation(unittest.TestCase):
    def setUp(self):
        self.sender = SimpleNamespace(player_id=11, channel_id=5, chat_channel_id=9,
                                      chat_guard=ProtectedChat("private-test-ticket"), send=Mock())

    def prepare(self, kind=chat.NEAR, **fields):
        req = pb.SendChatMsgReq(type=kind, **fields)
        return chat.prepare_text(self.sender, req.SerializeToString())

    def test_filter_and_target(self):
        for kind in (chat.NEAR, chat.WORLD, chat.DM):
            self.assertEqual(self.prepare(kind, text=" 你\u200b好<b> ", player_id=7),
                             chat.PreparedText(kind, 7, "你好＜b＞"))
            self.assertIsNone(self.prepare(kind, text="private-test-ticket").text)

    def test_existing_command_expression_and_error_handlers(self):
        for text in ("  /gm test", "／ＧＭ help", "/生日 2020-01-01", "/collapse",
                     "/collapse cancel", "/another"):
            self.assertIsNone(self.prepare(text=text))
        self.assertIsNone(self.prepare(expression=101))
        self.assertIsNone(self.prepare(pb.ChatChannel_System, text="test"))
        self.assertIsNone(chat.prepare_text(self.sender, b"\x80"))

    def test_submit_at_caret(self):
        from private_chat_text import message_text
        from social_game_fields import SocialGameFields
        gateway = SocialGameFields()
        for submit in ("\r","\n","\r\n"):
            for source in ("测"+submit+"试", "测\u200b"+submit+"试"):
                request = pb.SendChatMsgReq(type=chat.NEAR,text=source)
                self.assertIsNot(gateway.outgoing(request, lambda msg: msg.ClearField("text"),
                                                  self.sender.chat_guard), False)
                self.assertEqual(request.text, "测试")
                self.assertEqual(self.prepare(text=source).text, "测试")
        self.assertEqual(self.prepare(text="a"*90+"\r\n"+"b"*90).text, "a"*90+"b"*90)
        for source in ("private-\ntest-ticket","登\t录","a"*90+"\n"+"b"*91):
            self.assertIsNone(self.prepare(text=source).text)
        self.assertIsNone(message_text("测\n试"))  # Captions use their existing validation.

    def test_append_rollback_and_publication(self):
        receiver = SimpleNamespace(send=Mock())
        cfg = {"Chat": {"chat": {"datas": [{"new_channel_type": chat.DM}]}}}
        with closing(sqlite3.connect(":memory:")) as conn, ExitStack() as stack:
            stack.enter_context(patch.object(chat.db, "conn", conn))
            stack.enter_context(patch.object(chat.db, "get_players_info", return_value=("sender", 1, 2, 3)))
            stack.enter_context(patch.object(chat, "res", cfg))
            stack.enter_context(patch.object(chat, "global_value", return_value=100))
            stack.enter_context(patch.object(chat, "peer_exists", return_value=True))
            stack.enter_context(patch.object(chat, "state", return_value=0))
            online = stack.enter_context(patch.object(chat, "online_session", return_value=receiver))
            chat.setup()
            text = self.prepare(chat.DM, text="hello", player_id=7)
            with self.assertRaises(ArithmeticError), conn:
                chat.append_text(self.sender, text)
                raise ArithmeticError("rollback")
            self.assertEqual(conn.execute("SELECT count(*) FROM private_chat_messages").fetchone(), (0,))
            self.assertEqual(conn.execute("SELECT count(*) FROM private_chat_contacts").fetchone(), (0,))
            with conn:
                result = chat.append_text(self.sender, text)
            online.assert_called_with(7)
            self.sender.send.assert_not_called()
            receiver.send.assert_not_called()
            self.assertEqual(result.response, pb.SendChatMsgRsp(status=pb.StatusCode_OK, text="hello"))
            chat.stage_text(self.sender, 43, result)
            self.assertEqual(pb.ChatMsgNotice.FromString(result.notice_body).msg.text, "hello")
            receiver.send.assert_called_once_with(chat.MsgId.ChatMsgNotice, result.notice_body, 0,
                                                   is_bin=True, broadcast=None)
            self.sender.send.assert_called_once_with(chat.MsgId.SendChatMsgRsp, result.response, 43)
            with patch.object(chat.db, "get_players_info", return_value=("n" * chat.MAX_BODY, 1, 2, 3)):
                with self.assertRaisesRegex(ValueError, "too large"), conn:
                    chat.append_text(self.sender, text)
            self.assertEqual(conn.execute("SELECT count(*) FROM private_chat_messages").fetchone(), (1,))

    def test_grouped_chat_serializes_game_admin_but_leaves_identity_writable(self):
        from local_game_service import LocalGameService, _QueuedWrite

        host = LocalGameService.__new__(LocalGameService)
        host.scene_lock = RLock()
        host.pending_publish = set()
        jobs = [_QueuedWrite(self.sender, i, self.prepare(text=text))
                for i, text in enumerate(("first", "second"), 1)]
        cfg = {"Chat": {"chat": {"datas": [{"new_channel_type": chat.NEAR}]}}}
        attempted = Event()

        def write_audit(game_path):
            # Capture how many committed messages the external game writer can see
            # once it owns the write lock. Its first attempt happens inside the batch.
            sql = "INSERT INTO admin_audit SELECT count(*) FROM private_chat_messages"
            with closing(sqlite3.connect(game_path, timeout=0)) as admin:
                try:
                    with admin:
                        admin.execute(sql)
                except sqlite3.OperationalError as error:
                    code = error.sqlite_errorcode
                else:
                    code = None
                finally:
                    attempted.set()
                if code == sqlite3.SQLITE_BUSY:
                    admin.execute("PRAGMA busy_timeout=5000")
                    with admin:
                        admin.execute(sql)
                return code

        with TemporaryDirectory() as folder, ExitStack() as stack:
            game_path, identity_path = (Path(folder) / name for name in ("game.sqlite", "identity.sqlite3"))
            conn = stack.enter_context(closing(sqlite3.connect(game_path)))
            identity = stack.enter_context(closing(sqlite3.connect(identity_path, timeout=0)))
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("ATTACH DATABASE ? AS authority", (str(identity_path),))
            conn.execute("CREATE TABLE admin_audit(messages INTEGER)")
            identity.execute("CREATE TABLE profiles(slot INTEGER)")
            worker = stack.enter_context(ThreadPoolExecutor(max_workers=1))
            write = None

            def profile(*unused):
                nonlocal write
                if write is None:
                    # _append has read the cooldown, but has not issued its INSERT yet.
                    with identity:
                        identity.execute("INSERT INTO profiles VALUES(17)")
                    write = worker.submit(write_audit, game_path)
                    self.assertTrue(attempted.wait(5))
                return ("sender", 1, 2, 3)

            stack.enter_context(patch.object(chat.db, "conn", conn))
            stack.enter_context(patch.object(chat.db, "get_players_info", side_effect=profile))
            stack.enter_context(patch.object(chat, "res", cfg))
            stack.enter_context(patch.object(chat, "global_value", return_value=100))
            stack.enter_context(patch.object(chat, "channel_members", return_value=()))
            chat.setup()
            host._commit_chat(jobs)

            self.assertEqual([job.error for job in jobs], [None, None])
            self.assertEqual([job.result.response.status for job in jobs], [pb.StatusCode_OK] * 2)
            self.assertEqual(write.result(timeout=5), sqlite3.SQLITE_BUSY)
            self.assertEqual(conn.execute("SELECT messages FROM admin_audit").fetchall(), [(2,)])
            self.assertEqual(identity.execute("SELECT slot FROM profiles").fetchall(), [(17,)])
            rows = conn.execute("SELECT body FROM private_chat_messages ORDER BY seq")
            self.assertEqual([pb.ChatMsgData.FromString(data).text for (data,) in rows], ["first", "second"])


if __name__ == "__main__":
    unittest.main()
