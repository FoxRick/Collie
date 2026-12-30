"""Bind Collie credentials to one engine provider without global OAuth overrides."""

from __future__ import annotations

import asyncio
from inspect import signature
from typing import Any

from nanobot.config import schema
from nanobot.providers.openai_compat_provider import OpenAICompatProvider


def engine_config(data, root):
    # Legacy imports can cycle before the tool models have been defined.
    if not schema.Config.__pydantic_complete__ and hasattr(schema, "_resolve_tool_config_refs"):
        schema._resolve_tool_config_refs()
    config = schema.Config.model_validate(data)
    if hasattr(config, "bind_source_path"):
        config.bind_source_path(root / "config.json")
    return config


async def chat_text(runtime, messages: list[dict[str, Any]]) -> str:
    """A single auxiliary request. Never use provider diagnostics as generated text."""
    response = await runtime.provider.chat(messages=messages, model=runtime.model)
    if getattr(response, "finish_reason", None) == "error":
        return ""
    content = getattr(response, "content", None)
    return content.strip() if isinstance(content, str) else ""


def provider_override(db):
    from nanobot.providers.registry import find_by_name

    auth = str(db.get_setting("provider.auth", "") or "").lower()
    if auth == "collie-managed":
        from collie_core.providers.managed import managed_provider

        return managed_provider()
    if auth == "claude-oauth":
        raise ValueError("Connect Claude with an API key from Claude Console.")
    if auth == "chatgpt-oauth":
        from collie_core.providers.auth import CODEX_DEFAULT_MODEL, get_chatgpt_token

        model = db.get_setting("provider.model") or CODEX_DEFAULT_MODEL
        return codex_provider(str(model), get_chatgpt_token)
    name = str(db.get_setting("provider.name") or "openai").lower()
    spec = find_by_name(name)
    if name == "auto" or (spec and spec.is_oauth):
        raise ValueError("Choose a provider connected through Collie.")
    return None


def codex_provider(model, token_loader):
    from nanobot.providers import openai_codex_provider as codex

    if "token_loader" in signature(codex.OpenAICodexProvider).parameters:
        return codex.OpenAICodexProvider(default_model=model, token_loader=token_loader)

    class DesktopCodexProvider(codex.OpenAICodexProvider):
        """Use the wheel's stateless SSE transport with a per-instance token source.

        The 0.5.1 high-level request always loads CLI credentials. Keep full
        history until upstream accepts a loader and account-scoped state.
        """

        def supports_native_compaction(self, model=None):
            return False

        def can_resume_conversation_state(self, state, model=None):
            return False

        async def _call_codex(
            self,
            messages,
            tools,
            model,
            max_tokens,
            reasoning_effort,
            tool_choice,
            on_content_delta=None,
            on_thinking_delta=None,
            on_tool_call_delta=None,
            provider_context=None,
        ):
            try:
                token = await asyncio.to_thread(token_loader)
                if not token or not token.access or not token.account_id:
                    raise ValueError("Missing desktop authorization")
            except Exception:
                return codex.LLMResponse(
                    content="Please sign in to ChatGPT again.",
                    finish_reason="error",
                    error_kind="oauth_auth_required",
                    error_should_retry=False,
                )
            prepared = self._responses.prepare(
                self._sanitize_empty_content(messages),
                state=None,
                provider=self._responses_state_provider(),
                model=codex._strip_model_prefix(model or self.default_model),
                tools=tools,
                tool_choice=tool_choice,
            )
            body = prepared.body
            options = getattr(provider_context, "model_options", None)
            effort = getattr(options, "reasoning_effort", None) or reasoning_effort
            body.update(
                stream=True,
                instructions=body.get("instructions") or "",
                text={"verbosity": "medium"},
                tool_choice=tool_choice or "auto",
                parallel_tool_calls=True,
                include=["reasoning.encrypted_content"],
                reasoning=codex._build_reasoning_options(effort),
            )
            try:
                result = await codex._request_codex(
                    codex.DEFAULT_CODEX_URL,
                    codex._build_headers(token.account_id, token.access),
                    await codex.prepare_inline_images(codex.without_response_item_ids(body)),
                    verify=self._ssl_context(),
                    on_content_delta=on_content_delta,
                    on_thinking_delta=on_thinking_delta,
                    on_tool_call_delta=on_tool_call_delta,
                )
            except Exception as exc:
                result = codex._codex_error_response(exc)
                result.content = "I couldn't reach ChatGPT. Please try again."
            result.provider_state = None
            return result

    return DesktopCodexProvider(default_model=model, provider_name="openai_codex")


class ManagedProvider(OpenAICompatProvider):
    """Fixed hosted model with no automatic retries after uncertain delivery."""

    def __init__(self, *, api_key, api_base, default_model):
        identity = {}
        if "provider_name" in signature(OpenAICompatProvider).parameters:
            identity["provider_name"] = "collie-managed"
        super().__init__(
            api_key=api_key, api_base=api_base, default_model=default_model, **identity
        )

    def _build_kwargs(
        self,
        messages,
        tools,
        model,
        max_tokens,
        temperature,
        reasoning_effort,
        tool_choice,
        extra_headers=None,
    ):
        # Do not forward provider-specific affinity headers to the desktop bridge.
        return super()._build_kwargs(
            messages,
            tools,
            self.default_model,
            min(max_tokens, 1024),
            temperature,
            None,
            tool_choice,
        )

    @staticmethod
    def is_transient_response(response):
        # Stream timeouts can bypass _handle_error entirely.
        return False

    _is_transient_response = is_transient_response

    def _should_use_responses_api(self, model, reasoning_effort):
        return False

    @staticmethod
    def _handle_error(e, *, spec=None, api_base=None):
        response = OpenAICompatProvider._handle_error(e, spec=spec, api_base=api_base)
        response.error_should_retry = False
        return response
