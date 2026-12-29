"""Offline adapter checks. Also run directly with the wheel interpreter and -I."""

import asyncio
import os
import sys
import unittest
from contextlib import chdir
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

if __name__ == "__main__":
    if not sys.flags.isolated:
        raise RuntimeError("Use -I with the dedicated wheel interpreter")
    sys.path.append(str(Path(__file__).resolve().parents[2]))


class EngineTurnTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        env = {k: os.environ[k] for k in ("PATH", "SYSTEMROOT", "WINDIR") if k in os.environ}
        for key in ("USERPROFILE", "HOME", "APPDATA", "LOCALAPPDATA", "COLLIE_HOME"):
            env[key] = str(self.root)
        self.enterContext(patch.dict(os.environ, env, clear=True))
        self.enterContext(chdir(self.root))
        self.enterContext(patch("socket.socket.connect", side_effect=AssertionError("offline")))

    async def test_legacy_callbacks_and_reported_usage(self):
        from collie_core.engine.providers import chat_text
        from collie_core.engine.turns import process_direct
        from collie_core.telemetry.hook import ChatUsage

        direct = AsyncMock(return_value=SimpleNamespace(content="done"))
        callback = AsyncMock()
        result = await process_direct(
            SimpleNamespace(process_direct=direct), "question", on_superseded_response=callback
        )
        self.assertEqual(result.content, "done")
        direct.assert_awaited_once_with("question", on_superseded_response=callback)
        usage = ChatUsage()
        await usage.after_run(
            SimpleNamespace(usage={"provider_tokens": 4, "estimated_tokens": 1}, error=None)
        )
        self.assertEqual(usage.tokens, 4)
        self.assertTrue(usage.incomplete)
        response = SimpleNamespace(finish_reason="error", content="diagnostic")
        provider = SimpleNamespace(chat=AsyncMock(return_value=response))
        self.assertEqual(
            await chat_text(SimpleNamespace(provider=provider, model="fixture"), []), ""
        )
        provider.chat.assert_awaited_once_with(messages=[], model="fixture")

    def test_desktop_oauth_config(self):
        from collie_core.engine.providers import provider_override
        from collie_core.settings import build_config

        settings = {
            "provider.name": "openai_codex",
            "provider.api_base": "https://unused.invalid",
        }
        db = SimpleNamespace(all_settings=lambda: settings, get_setting=settings.get)
        with self.assertRaises(ValueError):
            provider_override(db)
        settings["provider.auth"] = "chatgpt-oauth"
        with patch("collie_core.settings._api_key_for", side_effect=AssertionError("API key")):
            config = build_config(db)
        self.assertEqual(config.agents.defaults.provider, "openai_codex")
        self.assertFalse(config.providers.openai_codex.api_base)
        self.assertFalse(config.providers.openai_codex.api_key)

    async def test_resumed_drafts(self):
        from collie_core.engine.turns import _DesktopResponse

        callback = AsyncMock()
        hook = _DesktopResponse(callback)
        for reason, tools, merge, resume in [
            ("stop", [], True, True),
            ("stop", [1], False, True),
            ("length", [], False, True),
            ("error", [], False, True),
            ("stop", [], False, False),
            ("stop", [], False, True),
        ]:
            response = SimpleNamespace(content="draft", finish_reason=reason, tool_calls=tools)
            await hook.on_stream_end(
                SimpleNamespace(response=response, stream_continues_current_message=merge),
                resuming=resume,
            )
        callback.assert_awaited_once_with("draft")

    async def test_wheel_providers(self):
        from nanobot.providers import openai_codex_provider as codex
        from nanobot.providers.base import LLMResponse

        if not hasattr(codex, "ResponsesBackend"):
            self.skipTest("requires candidate wheel")
        from collie_core.engine.providers import codex_provider
        from collie_core.providers.managed import managed_provider

        os.environ.update(COLLIE_KEYCHAIN_TOKEN="synthetic", COLLIE_KEYCHAIN_PORT="12345")
        managed = managed_provider()
        self.assertEqual(managed.provider_name, "collie-managed")
        body = managed._build_kwargs(
            [], None, "other", 4096, 0.7, "high", None, extra_headers={"unexpected": "value"}
        )
        self.assertEqual(body["model"], "collie-auto")
        self.assertEqual(body.get("max_tokens", body.get("max_completion_tokens")), 1024)
        self.assertFalse(managed._handle_error(TimeoutError()).error_should_retry)
        self.assertNotIn("unexpected", str(body))
        self.assertFalse(
            managed.is_transient_response(
                LLMResponse(content="timeout", finish_reason="error", error_kind="timeout")
            )
        )
        tokens = iter(["first", "second"])
        provider = codex_provider(
            "openai-codex/fixture", lambda: SimpleNamespace(account_id="test", access=next(tokens))
        )
        messages = [{"role": "user", "content": "synthetic"}]
        with (
            patch.object(codex, "get_codex_token", side_effect=AssertionError("CLI credential")),
            patch.object(codex, "_request_codex", return_value=LLMResponse(content="ok")) as send,
        ):
            self.assertEqual((await provider.chat(messages=messages)).content, "ok")
            callback = AsyncMock()
            await provider.chat_stream(messages=messages, on_content_delta=callback)
            self.assertIs(send.await_args.kwargs["on_content_delta"], callback)
            self.assertEqual(
                [call.args[1]["Authorization"] for call in send.await_args_list],
                ["Bearer first", "Bearer second"],
            )
            self.assertEqual(send.await_args.args[2]["model"], "fixture")
            missing = codex_provider("fixture", lambda: None)
            self.assertEqual((await missing.chat(messages=messages)).finish_reason, "error")
            self.assertEqual(send.await_count, 2)
            await missing.aclose()
        await provider.aclose()
        await managed.aclose()

    async def test_wheel_stream_and_private_session(self):
        from nanobot.agent.loop import AgentLoop
        from nanobot.agent.tools.context import current_request_context
        from nanobot.agent.tools.registry import ToolRegistry
        from nanobot.providers.base import LLMProvider, LLMResponse

        from collie_core.engine.turns import CollieContextBuilder, process_direct
        from collie_core.settings import build_config
        from collie_core.telemetry.hook import ChatUsage

        if not hasattr(LLMProvider, "chat_with_context"):
            self.skipTest("requires candidate wheel")
        from nanobot.llm_usage.types import LLMUsage

        from collie_core.engine.lifecycle import desktop_turn
        from collie_core.engine.sessions import DesktopSessionManager

        class NoTools(ToolRegistry):
            def register(self, tool):
                pass

        prompts = []

        class Offline(LLMProvider):
            def get_default_model(self):
                return "fixture"

            async def chat(self, messages, tools=None, **kwargs):
                prompts.append(str(messages))
                return LLMResponse(
                    content="synthetic answer",
                    usage=LLMUsage.reported(input_tokens=5, output_tokens=2),
                )

        config = build_config(SimpleNamespace(all_settings=lambda: {"provider.model": "fixture"}))
        self.assertEqual(config.runtime_data_dir, self.root)
        loop = AgentLoop.from_config(
            config,
            context_builder=CollieContextBuilder(config.workspace_path),
            provider=Offline(provider_name="fixture"),
            tool_registry=NoTools(),
            session_manager=DesktopSessionManager(config.workspace_path),
        )
        try:
            chunks = []
            usage = ChatUsage()

            async def stream(delta):
                chunks.append(delta)
                self.assertEqual(current_request_context().attributes["permission_context"], grant)

            grant = {"origin": "chat", "execution_mode": "plan"}
            result = await asyncio.wait_for(
                process_direct(
                    loop,
                    "synthetic question",
                    session_key="collie:fixture",
                    channel="collie",
                    hooks=[usage],
                    on_stream=stream,
                    permission_context=grant,
                    message_metadata={"permission_context": {"execution_mode": "execute"}},
                ),
                30,
            )
            self.assertEqual(result.content, "synthetic answer")
            self.assertEqual(chunks, [result.content])
            self.assertEqual(usage.tokens, 7)
            self.assertFalse(usage.incomplete)
            await process_direct(
                loop,
                "private fixture",
                session_key="ghost:fixture",
                channel="ghost",
                ephemeral=True,
                persist_user_message=False,
                tools=NoTools(),
            )
            self.assertIsNone(await loop.sessions.state.read_replay("ghost:fixture"))
            (config.workspace_path / "AGENTS.md").write_text("private-marker", encoding="utf-8")
            loop.collie_children = SimpleNamespace(cancel_by_session=AsyncMock())
            for mode in ("shared", "private_result"):
                key = f"shared-private:{mode}"
                await desktop_turn(
                    loop,
                    "",
                    session_key=key,
                    channel="shared-private",
                    tools=NoTools(),
                    permission_context={"origin": "shared", "audience_mode": mode},
                    message_metadata={
                        "audience_mode": mode,
                        "published_history": [
                            {"role": "user", "content": "deleted", "deleted": True},
                            {"role": "user", "content": "public-marker", "author_id": "guest"},
                        ],
                    },
                )
                self.assertEqual(prompts[-1].count("public-marker"), 1)
                self.assertIn("[Author: guest]", prompts[-1])
                self.assertNotIn("deleted", prompts[-1])
                if mode == "shared":
                    self.assertNotIn("private-marker", prompts[-1])
                self.assertIsNone(await loop.sessions.state.read_replay(key))
                self.assertNotIn(key, loop.sessions.temporary)
            for path in self.root.rglob("sessions.sqlite3*"):
                self.assertNotIn(b"public-marker", path.read_bytes())
                self.assertNotIn(b"private fixture", path.read_bytes())
        finally:
            await loop.aclose()


if __name__ == "__main__":
    unittest.main()
