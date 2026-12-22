"""The in-chat map: the Gateway plugin `map` returns stops and routes, the Pipe turns the result
into one srcdoc embed that survives a reload."""
import asyncio
import hashlib
import json
import re
import types
import unittest
from pathlib import Path
from unittest import mock

import conftest  # noqa: F401  (imports real pydantic before the stubs can shadow it)

from _test_stubs import install_stubs  # noqa: E402

install_stubs()

import openclaw_pipe as ocp  # noqa: E402
import test_pipe_unit as T  # noqa: E402

MAP_ID = "0123456789abcdef"
# The chat's session: `map.get` serves a map only to the session whose run made it (ELI-616).
SESSION = "agent:main:openwebui-u1-c1"
STOPS = [
    {"n": 1, "label": "Fushimi Inari", "lat": 34.9671, "lon": 135.7727, "group": "Day 1", "place": "Fushimi Inari Taisha, Kyoto"},
    {"n": 2, "label": "Kiyomizu-dera", "lat": 34.9949, "lon": 135.785, "group": "Day 1", "note": "Go early"},
]


def geometry(**over):
    base = {"ok": True, "title": "Kyoto day 1", "stops": STOPS, "unresolved": [],
            "routes": [{"group": "Day 1", "mode": "walk", "distanceM": 5860.4, "durationS": 4689.9,
                        "polyline": ocp._encode_polyline([[34.9671, 135.7727], [34.98, 135.78], [34.9949, 135.785]])}]}
    return {**base, **over}


def card(name, call_id, text):
    # As the renderer builds it: the call id is the card's `id` (`_tool_call_started_event`).
    return [{"type": "function_call", "name": name, "id": call_id, "arguments": "{}", "status": "completed"},
            {"type": "function_call_output", "call_id": call_id, "output": [{"type": "output_text", "text": text}]}]


def result_text(map_id=MAP_ID):
    return json.dumps({"mapId": map_id, "stops": STOPS, "routes": [], "unresolved": [], "note": "n"})


class MapIdsTests(unittest.TestCase):
    def test_the_id_of_a_map_tool_result_is_found(self):
        self.assertEqual(ocp._map_ids(card("map", "c1", result_text())), [MAP_ID])

    def test_a_stored_card_with_call_id_counts_too(self):
        out = card("map", "c1", result_text())
        out[0] = {"type": "function_call", "name": "map", "call_id": "c1", "arguments": "{}"}
        self.assertEqual(ocp._map_ids(out), [MAP_ID])

    def test_other_tools_and_failed_calls_have_no_map(self):
        self.assertEqual(ocp._map_ids(card("exec", "c1", result_text())), [])
        self.assertEqual(ocp._map_ids(card("map", "c1", "A map needs at least one stop.")), [])

    def test_a_card_cut_at_the_limit_still_names_its_map(self):
        self.assertEqual(ocp._map_ids(card("map", "c1", result_text()[:60])), [MAP_ID])

    def test_the_mcp_prefixed_name_counts_and_a_repeat_is_one_map(self):
        out = card("mcp__openclaw__map", "c1", result_text()) + card("map", "c2", result_text())
        self.assertEqual(ocp._map_ids(out), [MAP_ID])

    def test_two_maps_keep_their_order(self):
        other = "fedcba9876543210"
        out = card("map", "c1", result_text()) + card("map", "c2", result_text(other))
        self.assertEqual(ocp._map_ids(out), [MAP_ID, other])


class MapScriptTests(unittest.TestCase):
    """The page script cannot run here (no browser): what it must do is pinned in its text, and
    the browser tests in e2e/test_browser_flows.py run it."""

    def js(self):
        h = ocp._map_html(geometry())
        return h[h.rindex("<script>"):]

    def test_a_map_that_does_not_load_in_time_is_disposed_and_the_drawing_stays(self):
        js = self.js()
        self.assertIn("map.remove()", js)
        self.assertNotIn("fb.style.display = 'none'", js[:js.index("'idle'")])

    def test_the_drawing_is_hidden_only_when_the_first_tiles_are_in(self):
        js = self.js()
        self.assertIn("map.once('idle'", js)
        self.assertIn("areTilesLoaded()", js)
        self.assertIn("tileErrors", js)

    def test_the_library_adds_no_link_so_the_attribution_is_text_in_the_page(self):
        # MapLibre's own attribution control is a row of links: no link may leave the page.
        h = ocp._map_html(geometry())
        self.assertIn("attributionControl: false", h)
        self.assertIn("OpenStreetMap contributors", h)
        self.assertIn("OpenMapTiles", h)


class GeneratedTypesTests(unittest.TestCase):
    def test_the_types_load_on_python_3_10(self):
        text = (Path(__file__).resolve().parent.parent / "src" / "openclaw_pipe_pkg" / "mapspec.py").read_text()
        self.assertNotIn("from typing import Literal, NotRequired", text)
        self.assertIn("from typing_extensions import", text)

    def test_the_types_are_generated_from_the_schema_copy_in_the_repo(self):
        root = Path(__file__).resolve().parent.parent
        digest = hashlib.sha256((root / "schemas" / "map-spec.schema.json").read_bytes()).hexdigest()
        self.assertIn(f"# schema-sha256: {digest}\n", (root / "src" / "openclaw_pipe_pkg" / "mapspec.py").read_text())

    def test_the_artifact_has_the_types(self):
        self.assertTrue(hasattr(ocp, "MapGeometry"))


class PolylineTests(unittest.TestCase):
    def test_the_reference_vector(self):
        pts = [[38.5, -120.2], [40.7, -120.95], [43.252, -126.453]]
        self.assertEqual(ocp._decode_polyline("_p~iF~ps|U_ulLnnqC_mqNvxq`@"), pts)
        self.assertEqual(ocp._encode_polyline(pts), "_p~iF~ps|U_ulLnnqC_mqNvxq`@")


class MapHtmlTests(unittest.TestCase):
    def html(self, **over):
        return ocp._map_html(geometry(**over))

    def test_every_stop_is_listed_in_order_with_its_number_and_label(self):
        h = self.html()
        self.assertLess(h.index("Fushimi Inari"), h.index("Kiyomizu-dera"))
        self.assertEqual(len(re.findall(r'class="stop"', h)), 2)

    def test_each_stop_has_a_copy_button_with_its_coordinates_and_no_outbound_link(self):
        h = self.html()
        self.assertIn('data-coords="34.9671,135.7727"', h)
        self.assertNotIn("<a ", h)
        self.assertNotIn("window.open", h)
        self.assertNotIn("target=", h)

    def test_the_route_summary_reads_in_words(self):
        h = self.html()
        self.assertIn("5.9 km", h)
        self.assertIn("1 h 18 min", h)
        self.assertIn("walk", h)

    def test_the_library_is_pinned_with_an_integrity_hash(self):
        h = self.html()
        self.assertRegex(h, r'maplibre-gl/\d+\.\d+\.\d+/maplibre-gl\.js"[^>]*integrity="sha512-')
        self.assertIn("tiles.openfreemap.org", h)

    def test_two_finger_gestures_on_a_phone(self):
        self.assertIn("cooperativeGestures", self.html())

    def test_a_static_fallback_is_in_the_page_before_any_script_runs(self):
        h = self.html()
        svg = h[h.index('<svg id="fallback"'):h.index("</svg>")]
        self.assertEqual(len(re.findall(r"<circle", svg)), 2)
        self.assertIn("<polyline", svg)

    def test_the_fallback_shows_stops_alone_without_a_route(self):
        h = self.html(routes=[])
        self.assertNotIn("<polyline", h[h.index('<svg id="fallback"'):h.index("</svg>")])
        self.assertEqual(len(re.findall(r'class="stop"', h)), 2)

    def test_markup_in_a_label_is_inert(self):
        evil = [{**STOPS[0], "label": "</script><img src=x onerror=alert(1)>", "note": "<b>x</b>"}]
        h = self.html(stops=evil, title="<i>t</i>")
        self.assertNotIn("<img", h)
        self.assertNotIn("<b>x", h)
        self.assertNotIn("<i>t", h)
        self.assertEqual(h.count("</script>"), h.count("<script"))

    def test_unresolved_stops_are_said(self):
        h = self.html(unresolved=[{"n": 3, "label": "Atlantis", "reason": "not found"}])
        self.assertIn("Atlantis", h)
        self.assertIn("not found", h)

    def test_unresolved_stops_are_one_sentence(self):
        h = self.html(unresolved=[{"n": 3, "label": "Atlantis", "reason": "not found"},
                                  {"n": 4, "label": "El Dorado", "reason": "not found"}])
        self.assertIn('<p class="missing">Not placed: Atlantis (not found); El Dorado (not found).</p>', h)

    def test_the_page_tells_its_height_to_the_chat(self):
        self.assertIn("iframe:height", self.html())

    def test_one_stop_is_a_map_too(self):
        h = self.html(stops=STOPS[:1], routes=[])
        self.assertEqual(len(re.findall(r'class="stop"', h)), 1)

    def test_a_group_has_a_legend_colour(self):
        two = [STOPS[0], {**STOPS[1], "group": "Day 2"}]
        h = self.html(stops=two, routes=[])
        self.assertIn("Day 1", h)
        self.assertIn("Day 2", h)

    def test_no_script_tag_inside_the_data_can_close_the_page(self):
        h = self.html(title="a </script> b")
        self.assertNotIn("a </script>", h)


class EmbedListTests(unittest.IsolatedAsyncioTestCase):
    def test_saved_embeds_stay_and_new_pages_follow_without_a_repeat(self):
        self.assertEqual(ocp._merge_embeds(["https://live", "<old>"], ["<old>", "<new>"]),
                         ["https://live", "<old>", "<new>"])
        self.assertEqual(ocp._merge_embeds(None, ["<new>"]), ["<new>"])

    async def test_fields_for_a_rebuilt_reply_carry_its_map_and_what_was_saved(self):
        conn = FakeConn({MAP_ID: geometry()})
        fields = await ocp._embed_fields(conn, SESSION, card("map", "c1", result_text()), ["https://live"])
        self.assertEqual(fields["embeds"][0], "https://live")
        self.assertEqual(len(fields["embeds"]), 2)

    async def test_no_map_no_fields(self):
        self.assertEqual(await ocp._embed_fields(FakeConn({}), SESSION, card("exec", "c1", "x"), ["https://live"]), {})


class FakeConn:
    def __init__(self, replies):
        self.replies, self.calls = replies, []

    async def send_request(self, method, params, timeout=10):
        self.calls.append((method, params))
        reply = self.replies[params["mapId"]]
        if isinstance(reply, Exception):
            raise reply
        return reply


class MapEmbedsTests(unittest.TestCase):
    def run_embeds(self, conn, output, seen=None):
        return asyncio.run(ocp._map_embeds(conn, SESSION, output, seen if seen is not None else {}))

    def test_a_map_is_fetched_once_and_built_once(self):
        conn = FakeConn({MAP_ID: geometry()})
        seen = {}
        out = card("map", "c1", result_text())
        first = self.run_embeds(conn, out, seen)
        again = self.run_embeds(conn, out, seen)
        self.assertEqual(len(first), 1)
        self.assertEqual(first, again)
        self.assertEqual(conn.calls, [("map.get", {"mapId": MAP_ID, "sessionKey": SESSION})])

    def test_an_expired_map_gives_no_embed(self):
        conn = FakeConn({MAP_ID: {"ok": False, "error": "unknown or expired map id"}})
        self.assertEqual(self.run_embeds(conn, card("map", "c1", result_text())), [])

    def test_a_failed_request_is_tried_again_on_the_next_call(self):
        conn = FakeConn({MAP_ID: RuntimeError("not ready")})
        seen = {}
        self.assertEqual(self.run_embeds(conn, card("map", "c1", result_text()), seen), [])
        conn.replies[MAP_ID] = geometry()
        self.assertEqual(len(self.run_embeds(conn, card("map", "c1", result_text()), seen)), 1)

    def test_no_map_no_request(self):
        conn = FakeConn({})
        self.assertEqual(self.run_embeds(conn, card("exec", "c1", "hi")), [])
        self.assertEqual(conn.calls, [])


class WriterTests(unittest.IsolatedAsyncioTestCase):
    """The turn writer owns the message's DB writes (update_db=False), so Open WebUI never saves
    an `embeds` event it emits: the embed has to ride in the writer's own writes to survive a reload."""

    def writer(self, output, seen=None):
        conn = ocp._GatewayConnection(lambda: types.SimpleNamespace(AGENT_ID="main"))
        w = ocp._TurnWriter(conn, session_key="agent:main:owui-u-c", chat_id="c1", user_id="u1",
                            run_id="run-1", message_id="m1")
        w.renderer.output = output
        w._map_seen = {MAP_ID: "<html>map</html>"} if seen is None else seen
        w._saved_embeds = mock.AsyncMock(return_value=[])
        return w

    async def test_every_write_of_the_message_carries_the_embed(self):
        saved = []

        async def upsert(chat_id, message_id, fields):
            saved.append(fields)
            return {"id": message_id}
        w = self.writer(card("map", "c1", result_text()))
        with mock.patch.object(ocp, "_owui_upsert_message", upsert):
            await w._persist(done=False)
            await w._persist(done=True)
        self.assertEqual([f["embeds"] for f in saved], [["<html>map</html>"]] * 2)

    async def test_a_reply_without_a_map_writes_no_embeds_field(self):
        saved = []

        async def upsert(chat_id, message_id, fields):
            saved.append(fields)
            return {"id": message_id}
        w = self.writer(card("exec", "c1", "hi"))
        with mock.patch.object(ocp, "_owui_upsert_message", upsert):
            await w._persist(done=True)
        self.assertNotIn("embeds", saved[0])

    async def test_the_final_push_to_open_tabs_keeps_the_embed(self):
        pushed = []

        async def introduce(chat_id, user_id, patch, *rest):
            pushed.append(patch)
        w = self.writer(card("map", "c1", result_text()))
        w._claim = {"messages": {"m1": {"id": "m1"}}, "parent": "p1", "how": "new"}
        with mock.patch.object(ocp, "_introduce_turn_message", introduce):
            await w._push_final("text", w.renderer.output, [])
        self.assertIn("<html>map</html>", json.dumps(pushed))

    @mock.patch.object(ocp, "_owui_upsert_message", mock.AsyncMock(return_value={"id": "m1"}))
    async def test_a_map_is_fetched_before_the_final_write_and_shown_to_the_open_tab(self):
        w = self.writer(card("map", "c1", result_text()), seen={})
        w.conn.send_request = mock.AsyncMock(return_value=geometry())
        emitted = []

        async def emit(event):
            emitted.append(event)
        w._emit = emit
        await w._show_maps()
        await w._show_maps()
        self.assertEqual([e["type"] for e in emitted], ["embeds"])
        self.assertEqual(len(emitted[0]["data"]["embeds"]), 1)
        self.assertEqual(w.conn.send_request.await_count, 1)

    async def test_saved_embeds_are_kept_when_the_writer_writes_the_list(self):
        saved = []

        async def upsert(chat_id, message_id, fields):
            saved.append(fields)
            return {"id": message_id}
        w = self.writer(card("map", "c1", result_text()))
        w._saved_embeds = mock.AsyncMock(return_value=["https://live", "<old map>"])
        with mock.patch.object(ocp, "_owui_upsert_message", upsert):
            await w._persist(done=True)
        self.assertEqual(saved[0]["embeds"], ["https://live", "<old map>", "<html>map</html>"])

    async def test_a_failed_embed_emission_is_logged_and_tried_again_not_raised(self):
        w = self.writer(card("map", "c1", result_text()), seen={})
        w.conn.send_request = mock.AsyncMock(return_value=geometry())
        w._saved_embeds = mock.AsyncMock(return_value=[])
        calls = []

        async def emit(event):
            calls.append(event)
            if len(calls) == 1:
                raise RuntimeError("socket gone")
        w._emit = emit
        with mock.patch.object(ocp, "_owui_upsert_message", mock.AsyncMock(return_value={"id": "m1"})):
            await w._show_maps()
            await w._show_maps()
        self.assertEqual(len(calls), 2)

    async def test_a_map_in_a_running_reply_is_saved_at_once_so_a_reload_shows_it(self):
        w = self.writer(card("map", "c1", result_text()), seen={})
        w.conn.send_request = mock.AsyncMock(return_value=geometry())
        w._saved_embeds = mock.AsyncMock(return_value=[])
        w._emit = mock.AsyncMock()
        upsert = mock.AsyncMock(return_value={"id": "m1"})
        with mock.patch.object(ocp, "_owui_upsert_message", upsert):
            await w._show_maps()
        (chat_id, message_id, fields), _ = upsert.call_args
        self.assertEqual((chat_id, message_id, list(fields)), ("c1", "m1", ["embeds"]))
        self.assertEqual(len(fields["embeds"]), 1)

    @mock.patch.object(ocp, "_owui_upsert_message", mock.AsyncMock(return_value={"id": "m1"}))
    async def test_a_second_map_sends_the_whole_list_because_a_tab_replaces_its_embeds(self):
        other = "fedcba9876543210"
        w = self.writer(card("map", "c1", result_text()), seen={})
        w.conn.send_request = mock.AsyncMock(side_effect=lambda m, p, timeout=0: geometry(title=p["mapId"]))
        emitted = []

        async def emit(event):
            emitted.append(event)
        w._emit = emit
        await w._show_maps()
        w.renderer.output += card("map", "c2", result_text(other))
        await w._show_maps()
        self.assertEqual([len(e["data"]["embeds"]) for e in emitted], [1, 2])
        self.assertTrue(all(e["data"]["replace"] for e in emitted))


class InlineReplyTests(unittest.IsolatedAsyncioTestCase):
    """The inline reply shows the map as the tool result arrives, to the whole list a tab replaces."""

    asyncTearDown = T.InlineOwnerRuleTests.asyncTearDown
    _queue = T.InlineOwnerRuleTests._queue
    _delta = T.InlineOwnerRuleTests._delta
    _final = T.NoDroppedMessagesTests._final
    _until_registered = T.InlineOwnerRuleTests._until_registered
    _event = T.InlineOwnerRuleTests._event
    _turn = T.InlineOwnerRuleTests._turn
    USER, CHAT = T.InlineOwnerRuleTests.USER, T.InlineOwnerRuleTests.CHAT

    async def asyncSetUp(self):
        self.events = []
        await T.InlineOwnerRuleTests.asyncSetUp(self)
        self.requests = []

        harness_request = self.harness_request = self.conn.send_request

        async def send_request(method, params, timeout=10):
            if method != "map.get":
                return await harness_request(method, params, timeout)
            self.requests.append((method, params))
            return geometry()
        self.conn.send_request = send_request

    def _reply(self, text, msg_id):
        async def emitter(event):
            self.events.append(event)
        body = {"model": "openclaw_gateway.default", "messages": [{"role": "user", "content": text}]}
        meta = {"chat_id": self.CHAT, "user_id": self.USER, "message_id": msg_id}
        return self.pipe._pipe_impl(body, emitter, __user__={"id": self.USER}, __metadata__=meta)

    def _tool(self, phase, name, tcid, text=""):
        data = {"phase": phase, "name": name, "toolCallId": tcid, "args": {}}
        if phase == "result":
            data["result"] = {"content": [{"type": "text", "text": text}]}
        return self._event("agent", stream="tool", data=data)

    def embeds(self):
        return [e["data"] for e in self.events if e.get("type") == "embeds"]

    async def test_a_map_result_adds_the_page_as_the_whole_list(self):
        await self._turn(self._tool("start", "map", "t1"), self._tool("result", "map", "t1", result_text()),
                         self._final("run-1"))
        (data,) = self.embeds()
        self.assertTrue(data["replace"])
        self.assertEqual(len(data["embeds"]), 1)
        self.assertIn("Fushimi Inari", data["embeds"][0])
        self.assertEqual(self.requests, [("map.get", {"mapId": MAP_ID,
                                                      "sessionKey": ocp._owui_session_key("main", self.USER, self.CHAT)})])

    async def test_a_map_the_gateway_could_not_give_at_first_is_added_when_the_reply_ends(self):
        answers = [RuntimeError("busy"), geometry()]

        async def flaky(method, params, timeout=10):
            if method != "map.get":
                return await self.harness_request(method, params, timeout)
            reply = answers.pop(0)
            if isinstance(reply, Exception):
                raise reply
            return reply
        self.conn.send_request = flaky
        await self._turn(self._tool("start", "map", "t1"), self._tool("result", "map", "t1", result_text()),
                         self._final("run-1"))
        (data,) = self.embeds()
        self.assertEqual(len(data["embeds"]), 1)

    async def test_the_live_view_stays_in_the_list_when_a_map_follows(self):
        self.pipe.valves.LIVE_VIEW_URL = "https://replay.example/embed?chat={chat_id}&message={message_id}"
        await self._turn(self._tool("start", "browser", "t1"), self._tool("result", "browser", "t1"),
                         self._tool("start", "map", "t2"), self._tool("result", "map", "t2", result_text()),
                         self._final("run-1"))
        last = self.embeds()[-1]["embeds"]
        self.assertTrue(last[0].startswith("https://replay.example/embed"))
        self.assertEqual(len(last), 2)
        self.assertTrue(self.embeds()[0]["replace"])

    async def test_other_tools_add_no_embed_and_make_no_request(self):
        await self._turn(self._tool("start", "exec", "t1"), self._tool("result", "exec", "t1", "ok"),
                         self._final("run-1"))
        self.assertEqual(self.embeds(), [])
        self.assertEqual(self.requests, [])


if __name__ == "__main__":
    unittest.main()


# ---------------------------------------------------------------------------
# CodeRabbit on #390 and W8's nits (2026-12-09)
# ---------------------------------------------------------------------------
import itertools  # noqa: E402


class BoundedRetryTests(unittest.IsolatedAsyncioTestCase):
    """A timed-out `map.get` cost 5 s on every streamed event, serially: 200 deltas, ~1000 s."""

    def out(self):
        return card("map", "c1", result_text())

    async def test_a_map_that_keeps_failing_is_asked_a_bounded_number_of_times_while_the_reply_streams(self):
        conn = FakeConn({MAP_ID: asyncio.TimeoutError()})
        seen, failed = {}, {}
        with mock.patch.object(ocp, "_map_now", side_effect=itertools.count(0, 1000)):
            for _ in range(50):
                await ocp._map_embeds(conn, SESSION, self.out(), seen, failed, final=False)
        self.assertEqual(len(conn.calls), ocp.MAP_STREAM_TRIES)

    async def test_the_reply_end_still_makes_one_last_try(self):
        conn = FakeConn({MAP_ID: asyncio.TimeoutError()})
        seen, failed = {}, {}
        with mock.patch.object(ocp, "_map_now", side_effect=itertools.count(0, 1000)):
            for _ in range(10):
                await ocp._map_embeds(conn, SESSION, self.out(), seen, failed, final=False)
            before = len(conn.calls)
            conn.replies[MAP_ID] = geometry()
            pages = await ocp._map_embeds(conn, SESSION, self.out(), seen, failed)
        self.assertEqual(len(conn.calls), before + 1)
        self.assertEqual(len(pages), 1)

    async def test_a_retry_waits_for_its_interval(self):
        conn = FakeConn({MAP_ID: asyncio.TimeoutError()})
        seen, failed = {}, {}
        with mock.patch.object(ocp, "_map_now", return_value=100.0):
            for _ in range(5):
                await ocp._map_embeds(conn, SESSION, self.out(), seen, failed, final=False)
        self.assertEqual(len(conn.calls), 1)

    async def test_the_writer_streaming_a_failing_map_asks_a_bounded_number_of_times(self):
        w = WriterTests.writer(self, card("map", "c1", result_text()), seen={})
        w.conn.send_request = mock.AsyncMock(side_effect=asyncio.TimeoutError())
        w._emit = mock.AsyncMock()
        with mock.patch.object(ocp, "_map_now", side_effect=itertools.count(0, 1000)):
            for _ in range(50):
                await w._show_maps()
        self.assertEqual(w.conn.send_request.await_count, ocp.MAP_STREAM_TRIES)


class WriterEmbedSafetyTests(unittest.IsolatedAsyncioTestCase):
    writer = WriterTests.writer

    async def test_a_failed_embed_read_is_not_an_empty_list(self):
        """Expired map A is in M; the read of M fails; new map B must not replace the list with [B]."""
        w = self.writer(card("map", "c1", result_text()), seen={})
        w.conn.send_request = mock.AsyncMock(return_value=geometry())
        w._saved_embeds = mock.AsyncMock(return_value=None)       # the read failed
        w._emit = mock.AsyncMock()
        upsert = mock.AsyncMock(return_value={"id": "m1"})
        with mock.patch.object(ocp, "_owui_upsert_message", upsert):
            await w._show_maps()
            upsert.assert_not_awaited()
            w._emit.assert_not_awaited()
            w._saved_embeds.return_value = ["<old map A>"]          # the read works next time
            await w._show_maps()
        (_c, _m, fields), _ = upsert.call_args
        self.assertEqual(fields["embeds"][0], "<old map A>")
        self.assertEqual(len(fields["embeds"]), 2)

    async def test_the_saved_embeds_read_says_none_when_it_fails(self):
        w = self.writer(card("map", "c1", result_text()))
        w._saved_embeds = types.MethodType(ocp._TurnWriter._saved_embeds, w)

        class Chats:
            @staticmethod
            async def get_message_by_id_and_message_id(chat_id, message_id):
                raise RuntimeError("db gone")
        mod = types.ModuleType("open_webui.models.chats")
        mod.Chats = Chats
        with mock.patch.dict("sys.modules", {"open_webui.models.chats": mod}):
            self.assertIsNone(await w._saved_embeds())

    async def test_a_write_whose_embed_read_failed_leaves_embeds_out_instead_of_overwriting(self):
        saved = []

        async def upsert(chat_id, message_id, fields):
            saved.append(fields)
            return {"id": message_id}
        w = self.writer(card("map", "c1", result_text()))
        w._saved_embeds = mock.AsyncMock(return_value=None)
        with mock.patch.object(ocp, "_owui_upsert_message", upsert):
            await w._persist(done=True)
        self.assertNotIn("embeds", saved[0])

    async def test_a_save_that_returns_none_leaves_the_map_to_try_again(self):
        w = self.writer(card("map", "c1", result_text()), seen={})
        w.conn.send_request = mock.AsyncMock(return_value=geometry())
        w._saved_embeds = mock.AsyncMock(return_value=[])
        w._emit = mock.AsyncMock()
        upsert = mock.AsyncMock(side_effect=[None, {"id": "m1"}])
        with mock.patch.object(ocp, "_owui_upsert_message", upsert):
            await w._show_maps()
            await w._show_maps()
            await w._show_maps()
        self.assertEqual(upsert.await_count, 2)

    async def test_the_delayed_resend_sends_the_embed_list_the_final_push_built(self):
        pushed = []

        async def introduce(chat_id, user_id, patch, *rest):
            pushed.append(patch)
        w = self.writer(card("map", "c1", result_text()))
        w._claim = {"messages": {"m1": {"id": "m1", "embeds": ["<live view>"]}}, "parent": "p1", "how": "new"}
        w._emit = mock.AsyncMock()
        with mock.patch.object(ocp, "FINAL_RESEND_DELAY_S", 0), \
                mock.patch.object(ocp, "_owui_chat_has_task", mock.AsyncMock(return_value=False)), \
                mock.patch.object(ocp, "_introduce_turn_message", introduce):
            await w._resend_final("text", w.renderer.output, [])
        self.assertEqual(pushed[0]["m1"]["embeds"], ["<live view>", "<html>map</html>"])


class ContinuationEmbedsTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_continuation_keeps_the_maps_of_the_turn_it_continues(self):
        sent = []

        async def emit(event):
            sent.append(event)
        parent = ocp._TurnState()
        parent.embeds = ["<map A>"]
        fake = types.SimpleNamespace(
            renderer=types.SimpleNamespace(output=card("map", "c2", result_text("fedcba9876543210"))),
            map_pages={"fedcba9876543210": "<map B>"}, live_view_embed=None,
            turn=ocp._TurnState(parent=parent), __event_emitter__=emit)
        self.assertTrue(await ocp._PipeTurn.emit_embeds(fake))
        self.assertEqual(sent[0]["data"]["embeds"], ["<map A>", "<map B>"])
        self.assertEqual(fake.turn.embeds, ["<map A>", "<map B>"])

    async def test_a_turn_without_a_parent_sends_its_own_list_only(self):
        sent = []

        async def emit(event):
            sent.append(event)
        fake = types.SimpleNamespace(
            renderer=types.SimpleNamespace(output=card("map", "c1", result_text())),
            map_pages={MAP_ID: "<map A>"}, live_view_embed="https://live",
            turn=ocp._TurnState(), __event_emitter__=emit)
        await ocp._PipeTurn.emit_embeds(fake)
        self.assertEqual(sent[0]["data"]["embeds"], ["https://live", "<map A>"])


class RecoveredStubEmbedTests(unittest.IsolatedAsyncioTestCase):
    OTHER = T.OrphanStubReconcileTests.OTHER
    USER, CHAT, STUB, RUN = (T.OrphanStubReconcileTests.USER, T.OrphanStubReconcileTests.CHAT,
                             T.OrphanStubReconcileTests.STUB, T.OrphanStubReconcileTests.RUN)
    setUp = T.OrphanStubReconcileTests.setUp
    _stub = T.OrphanStubReconcileTests._stub
    _emits = T.OrphanStubReconcileTests._emits
    _spin = T.OrphanStubReconcileTests._spin

    async def test_a_recovered_reply_with_a_map_sends_the_embed_to_the_open_chat_after_saving_it(self):
        history = T._turn_history()
        for m in history["messages"]:
            for block in m.get("content") if isinstance(m.get("content"), list) else []:
                if block.get("name") == "Bash":
                    block["name"] = "map"
                if block.get("type") == "tool_result":
                    block["content"] = [{"type": "text", "text": result_text()}]
        self.history, self.active = history, False
        plain = self.conn.send_request

        asked = []

        async def send_request(method, params, timeout=10):
            if method == "map.get":
                asked.append(params)
                return geometry()
            return await plain(method, params, timeout)
        self.conn.send_request = send_request
        await ocp._reconcile_stub(self.conn, "main", self.CHAT, self.STUB)
        self.assertEqual(len(self._stub()["embeds"]), 1)
        self.assertEqual(asked, [{"mapId": MAP_ID, "sessionKey": ocp._owui_session_key("main", self.USER, self.CHAT)}])
        (event,) = self._emits("embeds")
        self.assertEqual(event["data"]["embeds"], self._stub()["embeds"])
        self.assertTrue(event["data"]["replace"])


class MapPageSafetyTests(unittest.TestCase):
    def html(self, **over):
        return ocp._map_html(geometry(**over))

    def test_a_number_from_tool_output_cannot_carry_markup(self):
        stops = [dict(STOPS[0], n="1</text><script>alert(1)</script>"),
                 dict(STOPS[1], lat="1);alert(2);(", lon="2"),
                 dict(STOPS[1], n="3", lat="34.99", lon="135.78", label="Kept")]
        h = self.html(stops=stops, routes=[])
        self.assertNotIn("alert(1)", h)
        self.assertNotIn("alert(2)", h)
        self.assertIn("Kept", h)

    def test_a_stop_without_usable_coordinates_is_left_out_not_fatal(self):
        h = self.html(stops=[dict(STOPS[0], lat=None), dict(STOPS[1], lon="north")], routes=[])
        self.assertEqual(h.count('class="stop"'), 0)

    def test_numeric_strings_are_numbers_in_the_data(self):
        h = self.html(stops=[dict(STOPS[0], n="1", lat="34.9671", lon="135.7727")], routes=[])
        data = json.loads(re.search(r'id="data">(.*?)</script>', h, re.S).group(1))
        self.assertEqual(data["stops"][0]["n"], 1)
        self.assertEqual(data["stops"][0]["lat"], 34.9671)

    def test_a_malformed_route_polyline_does_not_drop_the_map(self):
        for bad in ("x", "\x01\x02", "", 5):
            with self.subTest(bad=bad):
                route = dict(geometry()["routes"][0], polyline=bad)
                h = self.html(routes=[route])
                self.assertIn("Fushimi Inari", h)
                self.assertEqual(h.count('class="stop"'), 2)
                data = json.loads(re.search(r'id="data">(.*?)</script>', h, re.S).group(1))
                self.assertEqual(data["routes"], [])

    def test_route_numbers_from_tool_output_are_numbers(self):
        route = dict(geometry()["routes"][0], distanceM="<b>x</b>", durationS=None)
        h = self.html(routes=[route])
        self.assertNotIn("<b>x</b>", h)


class EmbedIdentityTests(unittest.TestCase):
    def test_a_map_page_names_its_map_id(self):
        self.assertIn(MAP_ID, ocp._map_html(geometry(), MAP_ID))

    def test_an_upgraded_page_of_the_same_map_replaces_the_old_one_instead_of_adding_a_second(self):
        old = ocp._map_html(geometry(title="old"), MAP_ID)
        new = ocp._map_html(geometry(title="new"), MAP_ID)
        self.assertNotEqual(old, new)
        self.assertEqual(ocp._merge_embeds(["https://live", old], [new]), ["https://live", new])

    def test_another_map_is_added(self):
        a = ocp._map_html(geometry(), MAP_ID)
        b = ocp._map_html(geometry(), "fedcba9876543210")
        self.assertEqual(ocp._merge_embeds([a], [b]), [a, b])

    def test_pages_without_an_id_still_dedupe_by_text(self):
        self.assertEqual(ocp._merge_embeds(["<p>"], ["<p>", "<q>"]), ["<p>", "<q>"])

    def test_map_embeds_builds_pages_with_their_ids(self):
        conn = FakeConn({MAP_ID: geometry()})
        pages = asyncio.run(ocp._map_embeds(conn, SESSION, card("map", "c1", result_text()), {}))
        self.assertIn(MAP_ID, pages[0])


class MapGetScopeTests(unittest.TestCase):
    """W8: can a guest's (restricted) connection call `map.get`? The plugin declares `operator.read` for it
    (gateway-plugins/map/index.js); a plugin method defaults to `operator.write`. The restricted connection
    holds both, so it is admitted either way. The Pipe asks on the turn's own connection regardless: the
    reply writer and the inline reply both call `_map_embeds(self.conn, ...)`."""

    def test_the_restricted_connection_holds_the_scope_map_get_declares_and_the_default_one(self):
        self.assertIn("operator.read", ocp.RESTRICTED_SCOPES)
        self.assertIn("operator.write", ocp.RESTRICTED_SCOPES)
        self.assertNotIn("operator.admin", ocp.RESTRICTED_SCOPES)

    async def _asked_on(self, writer):
        writer.conn.send_request = mock.AsyncMock(return_value=geometry())
        writer._emit = mock.AsyncMock()
        with mock.patch.object(ocp, "_owui_upsert_message", mock.AsyncMock(return_value={"id": "m1"})):
            await writer._show_maps()
        return writer.conn.send_request.await_args.args[0]

    def test_the_writer_asks_on_its_own_connection(self):
        w = WriterTests.writer(self, card("map", "c1", result_text()), seen={})
        self.assertEqual(asyncio.run(self._asked_on(w)), "map.get")

    def test_the_writer_names_its_session(self):
        """ELI-616: the plugin serves a map only to the session that made it."""
        w = WriterTests.writer(self, card("map", "c1", result_text()), seen={})
        asyncio.run(self._asked_on(w))
        self.assertEqual(w.conn.send_request.await_args.args[1], {"mapId": MAP_ID, "sessionKey": "agent:main:owui-u-c"})
