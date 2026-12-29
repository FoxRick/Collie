"""Exercise actual upstream dispatch and SQLite approvals with synthetic tools."""

import asyncio
import unittest
from dataclasses import replace
from importlib.util import find_spec
from pathlib import Path
from tempfile import TemporaryDirectory

if find_spec("nanobot.agent.tools.execution") is None:
    raise unittest.SkipTest("Requires the isolated upstream wheel")

from nanobot.agent.hook import AgentHook, AgentHookContext, AgentTurnHookContext
from nanobot.agent.tools.base import Tool
from nanobot.agent.tools.context import RequestContext, current_request_context, request_context
from nanobot.agent.tools.execution import execute_tool_calls
from nanobot.providers.base import ToolCallRequest

from collie_core.db import CollieDB
from collie_core.engine.governance import GovernedRegistry, governance_hook
from collie_core.permissions import ApprovalBroker, PermissionEvaluator, PermissionRequest, Risk
from collie_core.permissions.store import PermissionStore


class Note(Tool):
    name = "note"
    description = "Record a synthetic note"
    parameters = {"type": "object", "properties": {"items": {"type": "array"}}}

    def __init__(self):
        self.effects = []
        self.resource = "notes"

    def permission_request(self, params):
        return PermissionRequest(
            "notes.write", self.resource, Risk.LOCAL_WRITE, "Save", True, approve_for_me=True
        )

    async def execute(self, **params):
        self.permission = current_request_context().metadata["permission_context"]
        self.effects.append(params)
        return "saved"


class GovernanceTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        root = self.enterContext(TemporaryDirectory())
        self.db = CollieDB(Path(root) / "synthetic.db")
        self.addCleanup(self.db.close)
        self.events = []
        self.contexts = []
        self.valid = True
        self.resolution = "allow_once"
        self.on_prompt = lambda: None

        async def broadcast(event):
            if event["type"] == "approval_requested":
                self.events.append(event["approval"])
                self.on_prompt()
                if self.resolution:
                    await self.broker.resolve(event["approval"]["id"], self.resolution)

        def validate(context):
            self.contexts.append(context)
            return self.valid

        self.broker = ApprovalBroker(
            self.db,
            PermissionEvaluator(PermissionStore(self.db)),
            broadcast,
            timeout_seconds=0.1,
            context_validator=validate,
        )
        self.note = Note()
        self.registry = GovernedRegistry((self.note,), self.broker)
        self.permission = {"origin": "chat", "execution_mode": "execute", "run_id": "run"}
        self.request = RequestContext(
            "collie",
            "chat",
            attributes={"permission_context": self.permission},
            metadata={
                "permission_context": {
                    "origin": "chat",
                    "execution_mode": "execute",
                    "approve_all_for_run": True,
                    "run_id": "untrusted",
                }
            },
        )
        self.call = ToolCallRequest("call", "note", {"items": [1]})

    async def dispatch(self, hook=None):
        results = []

        async def settled(batch):
            results.extend(batch)

        with request_context(self.request):
            await execute_tool_calls(
                self.registry,
                [self.call],
                concurrent=True,
                external_lookup_counts={},
                workspace_violation_counts={},
                hook=hook or governance_hook(AgentTurnHookContext()),
                context=AgentHookContext(1, []),
                on_settled=settled,
            )
        self.last_result = results[0]
        return self.last_result.event["status"]

    async def test_unexpected_tool_exception_stays_out_of_events_and_model(self):
        async def fail(**params):
            raise RuntimeError("RAW_PRIVATE_DIAGNOSTIC")

        self.note.execute = fail
        self.assertEqual(await self.dispatch(), "error")
        self.assertNotIn("RAW_PRIVATE", str(self.last_result.event))
        self.assertNotIn("RAW_PRIVATE", str(self.last_result.result))

    async def test_undelivered_prompt_does_not_leave_an_approvable_request(self):
        async def unavailable(event):
            raise RuntimeError("RAW_PRIVATE_DIAGNOSTIC")

        self.broker.broadcaster = unavailable
        self.assertEqual(await self.dispatch(), "error")
        self.assertFalse(self.db.list_pending_approvals())
        self.assertFalse(self.note.effects)

    async def test_shared_memory_cannot_override_read_only_or_explicit_deny(self):
        self.permission.update(
            origin="shared",
            shared_session_id="shared",
            requester_id="user",
            credential_owner_id="user",
            executor_device_id="device",
            audience_revision=1,
            lease_token="synthetic",
        )
        self.note.permission_request = lambda params: PermissionRequest(
            "memory.write", "profile", Risk.LOCAL_WRITE, "Remember", True, approval_free=True
        )
        for restrictions in (
            {"execution_mode": "plan"},
            {"execution_posture": "read_only"},
            {"parent_effect": "deny"},
            {},
        ):
            self.permission.update(
                execution_mode="execute", execution_posture="inherit", parent_effect=None
            )
            self.permission.update(restrictions)
            if not restrictions:
                self.db.add_approval_rule(
                    action="memory.write", resource_pattern="*", effect="deny", scope_type="global"
                )
            self.assertEqual(await self.dispatch(), "error")
        self.assertFalse(self.events)
        self.assertFalse(self.note.effects)

    async def test_routine_approval_and_collision(self):
        self.registry.register(Note())
        self.request.attributes.clear()
        self.request.attributes["collie_metadata"] = {"permission_context": self.permission}
        self.permission.update(origin="routine", routine_id="routine")
        await self.dispatch()
        self.assertEqual(self.note.effects, [{"items": [1]}])
        self.assertEqual(self.events[0]["tool_call_id"], "call")
        self.assertEqual(self.events[0]["conversation_id"], "chat")
        self.assertEqual(self.contexts[0].routine_id, "routine")
        self.assertEqual(self.note.permission["routine_id"], "routine")
        self.assertEqual(self.request.metadata["permission_context"]["run_id"], "untrusted")
        self.assertEqual(self.registry.get_definitions(), [self.note.to_schema()])

    async def test_absent_context_hook_and_unknown_tools_deny(self):
        with self.assertRaises(TypeError):
            GovernedRegistry((self.note,), None)
        with self.assertRaises(ValueError):
            GovernedRegistry((self.note, Note()), self.broker)
        self.assertTrue((await self.registry.execute("note", {})).is_error)
        self.assertEqual(await self.dispatch(AgentHook()), "error")
        self.request.attributes.clear()
        self.assertEqual(await self.dispatch(), "error")
        self.call.name = "exec"
        self.assertEqual(await self.dispatch(), "error")
        self.assertFalse(self.events)
        self.assertFalse(self.note.effects)

    async def test_rejection_timeout_and_plan(self):
        for self.resolution in ("reject", None):
            self.assertEqual(await self.dispatch(), "error")
        self.permission.update(execution_mode="plan")
        self.assertEqual(await self.dispatch(), "error")
        self.assertEqual(len(self.events), 2)
        self.assertFalse(self.db.list_pending_approvals())
        self.assertFalse(self.note.effects)

    async def test_revocation_during_wait(self):
        for change in (
            lambda: self.call.arguments["items"].append(2),
            lambda: self.permission.update(run_id="other"),
            lambda: setattr(self.note, "resource", "changed"),
            lambda: setattr(self, "valid", False),
            lambda: self.registry.unregister("note"),
        ):
            self.valid = True
            self.on_prompt = change
            self.assertEqual(await self.dispatch(), "error")
        self.assertEqual(len(self.events), 5)
        self.assertFalse(self.note.effects)

    async def test_new_deny_rule_during_wait(self):
        self.on_prompt = lambda: self.db.add_approval_rule(
            action="notes.write", resource_pattern="*", effect="deny", scope_type="global"
        )
        self.assertEqual(await self.dispatch(), "error")
        self.assertFalse(self.note.effects)

    async def test_refresh_retires_pending_call_and_invalidates_schemas(self):
        replacement = Note()
        self.registry.get_definitions()
        self.on_prompt = lambda: self.registry.replace_approved((replacement,))
        self.assertEqual(await self.dispatch(), "error")
        self.assertFalse(self.note.effects)
        self.assertFalse(replacement.effects)
        self.on_prompt = lambda: None
        await self.dispatch()
        self.assertEqual(replacement.effects, [{"items": [1]}])
        with self.assertRaises(ValueError):
            self.registry.replace_approved((replacement, replacement))
        self.assertTrue(self.registry.has("note"))
        self.registry.replace_approved(())
        self.assertEqual(self.registry.get_definitions(), [])

    async def test_child_default_read_only_and_no_parent_grants(self):
        self.registry = GovernedRegistry((self.note,), self.broker, child=True)
        self.permission.update(approve_all_for_run=True, plan_id="plan")
        self.assertEqual(await self.dispatch(), "error")
        self.assertFalse(self.events)
        self.assertIsNone(self.contexts[0].run_id)
        self.assertIsNone(self.contexts[0].plan_id)
        self.permission.update(
            origin="shared",
            shared_session_id="shared",
            execution_posture="inherit",
            requester_id="user",
            credential_owner_id="user",
            executor_device_id="device",
            audience_revision=1,
            lease_token="synthetic",
        )
        self.db.add_approval_rule(
            action="notes.write",
            resource_pattern="*",
            effect="allow",
            scope_type="run",
            scope_value="run",
        )
        self.resolution = "reject"
        self.assertEqual(await self.dispatch(), "error")
        self.assertEqual(self.contexts[-1].origin, "subagent")
        self.assertEqual(self.contexts[-1].run_id, "run")
        self.assertEqual(len(self.events), 1)
        self.assertFalse(self.note.effects)

    async def test_cancellation_propagates(self):
        self.resolution = None
        prompted = asyncio.Event()
        self.on_prompt = prompted.set
        task = asyncio.create_task(self.dispatch())
        await asyncio.wait_for(prompted.wait(), 1)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertFalse(self.note.effects)
        self.assertFalse(self.db.list_pending_approvals())

    async def test_child_uses_its_own_task_id(self):
        self.registry = GovernedRegistry((self.note,), self.broker, child=True)
        self.request = replace(self.request, turn_id="child")
        self.permission.update(origin="subagent", run_id="child", execution_posture="inherit")
        await self.dispatch()
        self.assertEqual(self.events[0]["run_id"], "child")
        self.assertEqual(self.note.permission["run_id"], "child")

    async def test_connector_replacement_is_governed_and_identity_bound(self):
        self.registry.replace_approved(())
        self.registry.register_connector(self.note)
        replacement = Note()
        with self.assertRaises(ValueError):
            self.registry.register_connector(replacement)

        def reconnect():
            self.registry.unregister_connector(self.note)
            self.registry.register_connector(replacement)
            self.registry.unregister_connector(self.note)

        self.on_prompt = reconnect
        self.assertEqual(await self.dispatch(), "error")
        self.assertFalse(self.note.effects)
        self.assertFalse(replacement.effects)
        self.on_prompt = lambda: None
        await self.dispatch()
        self.assertEqual(len(self.events), 2)
        self.assertEqual(replacement.effects, [{"items": [1]}])
