"""ELI-652: Status > Thinking shows exactly what the Gateway advertises for the chat's effective model.

The dialog's levels are `models.list` `thinkingLevels` ids of the effective model, in the Gateway's order, plus
the distinct "inherit" choice (UNSET: send no level). No local list, no union over models, no aliases (ultra is
sent as ultra), no rank clamp. A saved level the model does not offer is kept and shown as unsupported; a save
re-reads the Gateway and refuses a level it does not offer. Reading and switching never write.
"""

import asyncio
import json
from _status_browser import render
import os
import tempfile
import unittest
from unittest import mock

import test_status_action_unit  # noqa: F401  (installs the module stubs)
from _test_helpers import RecordingEmitter, action_gateway
import test_pipe_unit
from test_thinking_pref_unit import KEY, USER, Owui

import openclaw_status_action as action

OPUS = "anthropic/claude-opus-5-5"
ASTRA = "openai/gpt-6.3-astra"
KIMI = "deepinfra/moonshotai/Kimi-K3"


def _row(key, ids):
    provider, model = key.split("/", 1)
    row = {"provider": provider, "id": model, "name": model}
    if ids is not None:
        row["thinkingLevels"] = [{"id": lv, "label": lv} for lv in ids]
    return row


# Shaped like the live 2026.12 models.list rows (read-only, 2026-12-19).
LIVE_LADDERS = {
    OPUS: ["low", "medium", "high", "xhigh", "max", "ultra"],
    ASTRA: ["low", "medium", "high", "xhigh", "max", "ultra"],
    KIMI: ["off", "minimal", "low", "medium", "high", "ultra"],
}


class Gateway:
    """A fake Gateway connection: `sessions.describe` names the session's model, `models.list` the catalog.
    Both can change between calls; every call is recorded; writes fail the test."""

    def __init__(self, model=OPUS, ladders=None, list_error=None, describe_error=None):
        self.model = model
        self.ladders = dict(LIVE_LADDERS if ladders is None else ladders)
        self.list_error = list_error
        self.describe_error = describe_error
        self.calls = []

    async def send_request(self, method, params, timeout=10):
        self.calls.append((method, dict(params or {})))
        if method == "sessions.describe":
            if self.describe_error:
                raise self.describe_error
            provider, model = self.model.split("/", 1) if self.model else ("", "")
            return {"session": {"key": params.get("key"), "modelProvider": provider, "model": model}}
        if method == "models.list":
            if self.list_error:
                raise self.list_error
            return {"models": [_row(k, v) for k, v in self.ladders.items()]}
        raise AssertionError(f"unexpected Gateway call {method}: reading the dialog must not write")

    def has_reply(self, _key):
        return False


class _Case(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        env = mock.patch.dict(os.environ, {"OPENCLAW_BRIDGE_STATE_DIR": td.name})
        env.start()
        self.addCleanup(env.stop)

    def owui(self, saved=None):
        o = Owui(settings={KEY: {"thinking_default": saved}} if saved is not None else None)
        o.patch.start()
        self.addCleanup(o.patch.stop)
        return o

    def gateway(self, gw):
        patch = action_gateway(gw)
        patch.start()
        self.addCleanup(patch.stop)
        return gw

    async def fill(self, o, model="openclaw_gateway.default"):
        emitted = RecordingEmitter()
        await action.Action()._fill_thinking({"model": model, "chat_id": "c1"}, o.user(),
                                             lambda code: emitted({"code": code}))
        code = emitted.events[-1]["code"]
        return json.JSONDecoder().raw_decode(code.split("session?.fill('thinking',", 1)[1])[0]

    async def save(self, level, model="openclaw_gateway.default"):
        return await action.Action().action(
            {"mode": "thinking-default", "level": level, "model": model, "chat_id": "c1"},
            __user__={"id": USER}, __event_emitter__=RecordingEmitter())


class ShowsTheGatewaysLadder(_Case):
    async def test_the_levels_are_the_effective_models_advertised_ids_in_order_plus_inherit(self):
        o = self.owui(saved="xhigh")
        gw = self.gateway(Gateway(model=OPUS))
        data = await self.fill(o)
        self.assertEqual(data["levels"], ["default", "low", "medium", "high", "xhigh", "max", "ultra"])
        self.assertEqual(data["current"], "xhigh")
        self.assertEqual(data["model"], OPUS)
        self.assertFalse(data["unsupported"])
        for absent in ("off", "minimal", "adaptive"):
            self.assertNotIn(absent, data["levels"])
        self.assertIn(("models.list", {"sessionKey": "agent:main:openwebui-" + USER + "-c1", "view": "configured"}),
                      gw.calls)
        self.assertEqual(o.writes, [])

    async def test_another_model_shows_its_own_ladder_not_a_union(self):
        o = self.owui()
        self.gateway(Gateway(model=KIMI))
        data = await self.fill(o)
        self.assertEqual(data["levels"], ["default", "off", "minimal", "low", "medium", "high", "ultra"])
        self.assertNotIn("xhigh", data["levels"])

    async def test_a_changed_catalog_is_read_again_on_the_next_open(self):
        o = self.owui()
        gw = self.gateway(Gateway(model=ASTRA))
        first = await self.fill(o)
        gw.ladders[ASTRA] = ["low", "high"]
        second = await self.fill(o)
        self.assertEqual(first["levels"][-1], "ultra")
        self.assertEqual(second["levels"], ["default", "low", "high"])

    async def test_switching_the_sessions_model_switches_the_ladder(self):
        o = self.owui()
        gw = self.gateway(Gateway(model=OPUS))
        self.assertNotIn("off", (await self.fill(o))["levels"])
        gw.model = KIMI
        self.assertIn("off", (await self.fill(o))["levels"])
        self.assertEqual(o.writes, [])

    async def test_the_chats_own_preset_model_is_the_effective_one(self):
        o = self.owui()
        self.gateway(Gateway(model=OPUS))
        data = await self.fill(o, model="openclaw_gateway." + KIMI)
        self.assertEqual(data["model"], KIMI)
        self.assertIn("minimal", data["levels"])

    async def test_a_model_with_no_thinkingLevels_field_offers_only_inherit(self):
        o = self.owui(saved="high")
        self.gateway(Gateway(model=OPUS, ladders={OPUS: None}))
        data = await self.fill(o)
        self.assertEqual(data["levels"], ["default"])
        self.assertEqual(data["state"], "unknown")
        self.assertEqual(data["current"], "high")
        self.assertEqual(o.writes, [])

    async def test_an_empty_ladder_offers_only_inherit(self):
        o = self.owui()
        self.gateway(Gateway(model=OPUS, ladders={OPUS: []}))
        data = await self.fill(o)
        self.assertEqual(data["levels"], ["default"])
        self.assertEqual(data["state"], "empty")

    async def test_an_unreachable_gateway_offers_only_inherit_and_says_so(self):
        o = self.owui(saved="xhigh")
        self.gateway(Gateway(list_error=RuntimeError("down")))
        data = await self.fill(o)
        self.assertEqual(data["levels"], ["default"])
        self.assertEqual(data["state"], "unavailable")
        self.assertEqual(data["current"], "xhigh")
        self.assertEqual(o.writes, [])


class Renderer(unittest.TestCase):
    """The section's text: "not offered" only when the Gateway's ladder says so."""

    def test_unsupported_wording_follows_the_state(self):
        known = action._render_thinking_fill_js({"levels": ["default", "off"], "current": "xhigh", "model": KIMI,
                                                 "state": "advertised", "unsupported": True})
        def wording(fill):
            return render("return text(el('openclaw-thinking-default').selectedOptions[0]);",
                          {"open": action._render_modal_open_js({"chatId": "c1"}), "fills": [fill]})

        self.assertIn("not offered by", wording(known))
        for state in ("unknown", "unavailable"):
            code = action._render_thinking_fill_js({"levels": ["default"], "current": "high", "model": None,
                                                    "state": state, "unsupported": True})
            self.assertIn("saved, not checked", wording(code))


class SavedValues(_Case):
    async def test_an_unsupported_saved_level_is_kept_and_marked_not_converted(self):
        o = self.owui(saved="xhigh")
        self.gateway(Gateway(model=KIMI))
        data = await self.fill(o)
        self.assertEqual(data["current"], "xhigh")
        self.assertTrue(data["unsupported"])
        self.assertNotIn("xhigh", data["levels"])
        self.assertEqual(o.writes, [])

    async def test_inherit_and_off_are_distinct(self):
        o = self.owui()
        self.gateway(Gateway(model=KIMI))
        self.assertEqual(await self.save("off"), {"status": "ok", "level": "off"})
        self.assertEqual(await self.save("default"), {"status": "ok", "level": "default"})
        self.assertEqual(o.writes, [{KEY: {"thinking_default": "off"}}, {KEY: {"thinking_default": "default"}}])

    async def test_a_level_the_model_does_not_offer_is_refused_on_save(self):
        o = self.owui()
        self.gateway(Gateway(model=OPUS))
        for level in ("off", "minimal", "adaptive", "bogus"):
            res = await self.save(level)
            self.assertEqual(res["status"], "error", level)
        self.assertEqual(o.writes, [])

    async def test_a_save_reads_the_gateway_again(self):
        o = self.owui()
        gw = self.gateway(Gateway(model=OPUS))
        self.assertEqual((await self.save("max"))["status"], "ok")
        gw.ladders[OPUS] = ["low", "high"]
        self.assertEqual((await self.save("max"))["status"], "error")
        self.assertEqual(o.writes, [{KEY: {"thinking_default": "max"}}])

    async def test_ultra_is_saved_as_ultra(self):
        o = self.owui()
        self.gateway(Gateway(model=ASTRA))
        self.assertEqual(await self.save("ultra"), {"status": "ok", "level": "ultra"})
        self.assertEqual(o.writes, [{KEY: {"thinking_default": "ultra"}}])

    async def test_without_the_gateway_only_inherit_can_be_saved(self):
        o = self.owui()
        self.gateway(Gateway(list_error=RuntimeError("down")))
        self.assertEqual((await self.save("high"))["status"], "error")
        self.assertEqual((await self.save("default"))["status"], "ok")
        self.assertEqual(o.writes, [{KEY: {"thinking_default": "default"}}])


class OutboundIds(test_pipe_unit.ClaudeCliThinkingOffTests):
    """The send carries the exact id: ultra goes out as ultra; a level the model does not offer is not
    replaced by a guessed one."""

    async def test_ultra_is_sent_as_ultra(self):
        thinking, shown = await self.send_at("ultra", runtime="pi", model="claude-opus-5-5",
                                             ladder=LIVE_LADDERS[OPUS])
        self.assertEqual(thinking, "ultra")

    async def test_an_unoffered_level_is_not_replaced_by_another(self):
        thinking, shown = await self.send_at("xhigh", runtime="pi", model="claude-opus-5-5",
                                             ladder=LIVE_LADDERS[KIMI])
        self.assertIsNone(thinking)
        self.assertIn("xhigh", shown)
        self.assertNotIn("using 'high'", shown)

    async def test_the_users_saved_default_goes_out_unchanged(self):
        thinking, _ = await self.send_at(None, runtime="pi", model="claude-opus-5-5",
                                         user_default="ultra", ladder=LIVE_LADDERS[OPUS])
        self.assertEqual(thinking, "ultra")


class SendLadder(unittest.TestCase):
    """CodeRabbit on #515: which ladder a send fits against."""

    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.dir = td.name
        self.ocp = test_pipe_unit.openclaw_pipe

    def catalog(self, levels, at):
        row = {"key": OPUS, "name": "Opus", "tags": []}
        if levels is not None:
            row["thinkingLevels"] = levels
        with open(os.path.join(self.dir, self.ocp.MODELS_CACHE_NAME), "w") as fh:
            json.dump({"models": [row], "cachedAt": at}, fh)

    def rejection(self, levels, at):
        with mock.patch.object(self.ocp.time, "time", return_value=at):
            self.ocp._record_thinking_ladder(levels, model_key=OPUS, authoritative=True, state_dir=self.dir)

    def ladder(self, session=None):
        return self.ocp._send_thinking_ladder((OPUS,), session, self.dir)

    def test_a_catalog_newer_than_a_rejection_wins(self):
        self.rejection(["low"], at=100)
        self.catalog(["low", "ultra"], at=200)
        self.assertEqual(self.ladder(), ["low", "ultra"])
        self.assertEqual(self.ocp.fit_to_ladder("ultra", self.ladder()), ("ultra", None))

    def test_a_rejection_newer_than_the_catalog_wins(self):
        self.catalog(["low", "ultra"], at=100)
        self.rejection(["low"], at=200)
        self.assertEqual(self.ladder(), ["low"])

    def test_a_repeated_rejection_refreshes_its_time_and_wins_again(self):
        """CodeRabbit on #515: [low] at 100, catalog [low, high] at 200, the same [low] rejection at 300."""
        self.rejection(["low"], at=100)
        self.catalog(["low", "high"], at=200)
        self.assertEqual(self.ladder(), ["low", "high"])
        self.rejection(["low"], at=300)
        self.assertEqual(self.ladder(), ["low"])

    def test_a_describe_never_refreshes_or_replaces_a_rejection(self):
        self.rejection(["low"], at=100)
        with mock.patch.object(self.ocp.time, "time", return_value=300):
            self.ocp._record_thinking_ladder(["low", "high"], model_key=OPUS, state_dir=self.dir)
        self.assertEqual(self.ocp._model_thinking_entry(OPUS, self.dir), (["low"], "gateway", 100))

    def test_the_catalog_beats_a_describe_observation_and_the_session(self):
        self.ocp._record_thinking_ladder(["low", "high", "max"], model_key=OPUS, state_dir=self.dir)
        self.catalog(["low", "high"], at=1)
        self.assertEqual(self.ladder(session=["off"]), ["low", "high"])

    def test_an_empty_ladder_is_known_and_sends_no_level(self):
        self.catalog([], at=1)
        self.assertEqual(self.ladder(), [])
        got, note = self.ocp.fit_to_ladder("high", self.ladder())
        self.assertIsNone(got)
        self.assertIn("offers: none", note)

    def test_with_nothing_known_the_session_ladder_or_none(self):
        self.catalog(None, at=1)
        self.assertEqual(self.ladder(session=["low"]), ["low"])
        self.assertIsNone(self.ladder())

    def test_the_models_cache_keeps_the_catalogs_levels(self):
        entry = self.ocp._normalize_model_entry(_row(ASTRA, LIVE_LADDERS[ASTRA]))
        self.assertEqual(entry["thinkingLevels"], LIVE_LADDERS[ASTRA])
        self.assertNotIn("thinkingLevels", self.ocp._normalize_model_entry(_row(ASTRA, None)))


class SharedDescribe(unittest.IsolatedAsyncioTestCase):
    """CodeRabbit on #515: the open's describe, shared with the Thinking section."""

    async def test_a_failure_nobody_awaits_is_still_marked_seen(self):
        loop = asyncio.get_running_loop()
        seen = []
        loop.set_exception_handler(lambda _loop, ctx: seen.append(ctx.get("message")))
        target = action._shared_describe_future()
        source = loop.create_future()
        source.set_exception(RuntimeError("describe failed"))
        action._relay_outcome(source, target)
        source.exception()
        del source, target
        import gc
        gc.collect()
        await asyncio.sleep(0)
        self.assertEqual([m for m in seen if m and "never retrieved" in m], [])

    async def test_a_cancelled_open_cancels_the_shared_describe(self):
        hang = asyncio.Event()

        async def connect(_getter):
            await hang.wait()
        o = Owui()
        o.patch.start()
        self.addCleanup(o.patch.stop)
        seen = {}
        real = action._shared_describe_future

        def capture():
            seen["f"] = real()
            return seen["f"]
        with mock.patch.object(action, "_get_action_connection", connect), \
                mock.patch.object(action, "_shared_describe_future", capture):
            task = asyncio.ensure_future(action.Action().action(
                {"chat_id": "c1", "id": "m1", "model": "openclaw_gateway.default"},
                __user__={"id": USER}, __event_emitter__=RecordingEmitter()))
            for _ in range(20):
                if "f" in seen:
                    break
                await asyncio.sleep(0)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        self.assertTrue(seen["f"].cancelled())


# The inherited claude-cli off cases belong to their own module; here only the ELI-652 ones run.
for _name in [n for n in vars(test_pipe_unit.ClaudeCliThinkingOffTests) if n.startswith("test_")]:
    setattr(OutboundIds, _name, None)


if __name__ == "__main__":
    asyncio.run(unittest.main())
