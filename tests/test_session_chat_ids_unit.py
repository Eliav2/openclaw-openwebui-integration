"""Which chats a socket shows. Open WebUI up to 0.14.1 keeps them in SESSION_POOL[sid]["chat_ids"]; 0.14.2 dropped that key
and records the socket's rooms instead (SESSION_POOL[sid]["rooms"], "chat:<id>" for a chat, socket/main.py track_room). Read
only "chat_ids", a 0.14.3 socket looked like it showed no chat: an ask_user card was never shown again after a reload or on a
reopened chat, and the page's Stop / Send now intent was never asked (CI run 50409134516)."""
import unittest

import conftest  # noqa: F401  (real pydantic before the stubs)
from _test_stubs import install_stubs  # noqa: E402

install_stubs()

import openclaw_pipe  # noqa: E402
from openclaw_pipe import _live_session_id_for_user, _session_chat_ids, _views_chat  # noqa: E402

OLD = {"id": "u1", "chat_ids": ["c1"]}                                 # 0.14.1
NEW = {"id": "u1", "rooms": ["user:u1", "chat:c1", "channel:x"]}       # 0.14.3
NEW_OTHER = {"id": "u1", "rooms": ["user:u1", "chat:c2"]}


class SessionChatIdsTests(unittest.TestCase):
    def test_both_shapes_name_the_chats_a_socket_shows(self):
        self.assertEqual(_session_chat_ids(OLD), ["c1"])
        self.assertEqual(_session_chat_ids(NEW), ["c1"])

    def test_an_owui_that_records_neither_is_unknown(self):
        self.assertIsNone(_session_chat_ids({"id": "u1"}))

    def test_a_0143_socket_on_another_chat_does_not_view_this_one(self):
        self.assertTrue(_views_chat({"s": NEW}, "s", "u1", "c1"))
        self.assertFalse(_views_chat({"s": NEW_OTHER}, "s", "u1", "c1"))

    def test_the_card_goes_to_the_0143_socket_that_shows_the_chat(self):
        pool = {"other": NEW_OTHER, "this": NEW}
        self.assertEqual(_live_session_id_for_user("u1", pool, "c1"), "this")
        self.assertIsNone(_live_session_id_for_user("u1", {"other": NEW_OTHER}, "c1"))

    def test_every_reader_of_the_pool_goes_through_the_helper(self):
        src = open(openclaw_pipe.__file__).read()
        self.assertNotIn('.get("chat_ids")', src.replace("return list(session.get(\"chat_ids\") or [])", ""), "a direct chat_ids read is left")


if __name__ == "__main__":
    unittest.main()
