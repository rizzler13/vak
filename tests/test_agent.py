"""
Agent loop rules, with a scripted fake LLM (no network).
"""

import asyncio
import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "backend"))

import app.llm.agent as agent_mod
from app.config import settings
from app.integrations import google_oauth
from app.storage.commitment_store import CommitmentStore
from app.storage.db import Database


def call(name, **args):
    return {"id": f"call_{name}", "name": name, "arguments": json.dumps(args)}


class FakeLLM:
    """Returns scripted replies; each reply is a list of tool calls or a final string."""

    def __init__(self, script):
        self.script = list(script)
        self.offered_tools = []
        self.tool_results = []

    async def complete_with_tools(self, messages, tools):
        self.offered_tools.append([t["function"]["name"] for t in tools])
        self.tool_results += [json.loads(m["content"]) for m in messages if m.get("role") == "tool"][len(self.tool_results):]
        step = self.script.pop(0)
        if isinstance(step, str):
            return {"content": step, "tool_calls": []}
        return {"content": "", "tool_calls": step}


class AgentTestBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.store = CommitmentStore(db_path=str(Path(self.tmp) / "c.db"))
        self.state = {}
        self.messages = [{"role": "system", "content": "You are Vāk."}, {"role": "user", "content": "hi"}]

    def run_turn(self, script, user_text="hi"):
        llm = FakeLLM(script)
        reply = asyncio.run(agent_mod.Agent(llm, store=self.store).run(
            self.messages, "u1", self.state, user_text=user_text))
        return reply, llm


class TestCommitmentRules(AgentTestBase):
    def test_propose_then_confirm_in_later_turn(self):
        _, llm = self.run_turn([
            [call("propose_commitments", items=[{"text": "Gym", "when": "tomorrow 7am", "duration_min": 45}])],
            "Gym tomorrow at 7, shall I lock it in?",
        ], user_text="I'll go to the gym tomorrow at 7am")
        proposed = llm.tool_results[0]["proposed"][0]
        c = self.store.list_commitments("u1")[0]
        self.assertEqual(c.state, "PROPOSED")
        expected_day = (datetime.now(agent_mod.ZoneInfo(settings.user_timezone)) + timedelta(days=1)).strftime("%Y-%m-%d")
        self.assertTrue(c.due_at.startswith(expected_day + "T07:00"), c.due_at)

        _, llm = self.run_turn([[call("confirm_commitments", ids=[proposed["id"]])], "Locked in."], user_text="yes")
        self.assertEqual(self.store.get_commitment(c.id).state, "CONFIRMED")
        self.assertFalse(llm.tool_results[0]["confirmed"][0]["scheduled"])

    def test_same_turn_confirm_is_refused(self):
        llm = FakeLLM([])
        ag = agent_mod.Agent(llm, store=self.store)

        async def turn():
            self.state["turn"] = 0
            ctx = agent_mod._Ctx(user_id="u1", state=self.state, now=datetime.now(agent_mod.ZoneInfo("Asia/Kolkata")),
                                 tz=agent_mod.ZoneInfo("Asia/Kolkata"), user_text="", google_token=None,
                                 store=self.store, turn_started=datetime.now().isoformat())
            proposed = await agent_mod.propose_commitments(ctx, items=[{"text": "Write report"}])
            return await agent_mod.confirm_commitments(ctx, ids=[proposed["proposed"][0]["id"]])

        result = asyncio.run(turn())
        self.assertEqual(result["confirmed"], [])
        self.assertEqual(len(result["not_confirmed"]), 1)
        self.assertEqual(self.store.list_commitments("u1")[0].state, "PROPOSED")

    def test_done_walks_valid_transitions(self):
        self.run_turn([[call("propose_commitments", items=[{"text": "Run"}])], "ok"])
        cid = self.store.list_commitments("u1")[0].id
        self.run_turn([[call("confirm_commitments", ids=[cid[:8]])], "ok"])
        self.run_turn([[call("set_commitment_status", id=cid[:8], status="done")], "Nice."])
        self.assertEqual(self.store.get_commitment(cid).state, "DONE")
        states = [e.payload.get("to") or e.type for e in self.store.get_events(cid)]
        self.assertGreaterEqual(len(states), 4)  # created, confirmed, scheduled, done

    def test_bad_tool_args_return_error_not_crash(self):
        reply, llm = self.run_turn([[call("set_commitment_status", nope=1)], "Sorry, which one?"])
        self.assertEqual(reply, "Sorry, which one?")
        self.assertIn("error", llm.tool_results[0])


class TestGoogleGating(AgentTestBase):
    def test_google_tools_hidden_when_not_connected(self):
        _, llm = self.run_turn(["Connect Google first."])
        self.assertNotIn("gmail_draft", llm.offered_tools[0])
        self.assertIn("propose_commitments", llm.offered_tools[0])

    def test_no_send_tool_exists(self):
        names = {t["function"]["name"] for t in agent_mod.COMMITMENT_TOOLS + agent_mod.GOOGLE_TOOLS}
        self.assertFalse(any("send" in n for n in names))

    def test_confirm_schedules_on_vak_calendar_when_connected(self):
        token_store = google_oauth.GoogleTokenStore(Database(str(Path(self.tmp) / "g.db")))
        created = []

        async def fake_create_calendar(token, tz):
            return "vak_cal"

        async def fake_create_event(token, cal_id, title, start, end, description=""):
            created.append((cal_id, title, start, end))
            return {"id": "ev1", "link": ""}

        async def fake_access_token(uid):
            return "tok"

        with mock.patch.object(settings, "app_secret", "s"), \
             mock.patch.object(google_oauth, "is_configured", return_value=True), \
             mock.patch.object(google_oauth, "access_token", fake_access_token), \
             mock.patch.object(google_oauth, "get_token_store", return_value=token_store), \
             mock.patch.object(agent_mod.google_api, "create_vak_calendar", fake_create_calendar), \
             mock.patch.object(agent_mod.google_api, "create_event", fake_create_event):
            token_store.save("u1", {"access_token": "tok"})
            _, llm = self.run_turn([
                [call("propose_commitments", items=[{"text": "Gym", "when": "tomorrow 7am", "duration_min": 45}])],
                "Shall I lock it in?",
            ], user_text="gym tomorrow 7am")
            self.assertIn("gmail_draft", llm.offered_tools[0])
            cid = self.store.list_commitments("u1")[0].id
            self.run_turn([[call("confirm_commitments", ids=[cid[:8]])], "Locked in."])
            self.assertEqual(token_store.load("u1")["extra"]["vak_calendar_id"], "vak_cal")

        self.assertEqual(self.store.get_commitment(cid).state, "SCHEDULED")
        cal_id, title, start, end = created[0]
        self.assertEqual((cal_id, title), ("vak_cal", "Gym"))
        self.assertEqual(end - start, timedelta(minutes=45))


if __name__ == "__main__":
    unittest.main()
