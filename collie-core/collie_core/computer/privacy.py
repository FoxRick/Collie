"""Exclude raw desktop tool traffic from durable engine checkpoints/history."""

from copy import deepcopy

OMITTED = "[Computer observation omitted; obtain fresh state before acting.]"


def compact_computer_context(messages):
    """Keep only the latest native result in the model copy, preserving call pairs."""
    ids = {
        call.get("id")
        for message in messages
        for call in (message.get("tool_calls") or [])
        if isinstance(call, dict)
        and isinstance(call.get("function"), dict)
        and call["function"].get("name") == "computer"
    }
    results = [
        i
        for i, message in enumerate(messages)
        if message.get("role") == "tool" and message.get("tool_call_id") in ids
    ]
    if len(results) < 2:
        return messages
    updated = list(messages)
    for index in results[:-1]:
        updated[index] = {
            **messages[index],
            "content": "[Stale computer observation omitted; use the latest observation.]",
        }
    return updated


def _computer_call(item):
    function = item.get("function")
    return isinstance(function, dict) and function.get("name") == "computer"


def _objects(value):
    if isinstance(value, dict):
        yield value
        for child in value.values():
            yield from _objects(child)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _objects(item)


def has_computer(value):
    return any(
        _computer_call(item)
        or (
            item.get("name") == "computer"
            and (item.get("role") == "tool" or item.get("type") == "function_call")
        )
        for item in _objects(value)
    )


def redact_computer_history(value):
    """Handle both paired messages and standalone checkpoint copies of pending calls."""
    safe = deepcopy(value)
    ids = set()
    for item in _objects(safe):
        if item.get("type") == "function_call" and item.get("name") == "computer":
            ids.add(item.get("call_id"))
            item["arguments"] = '{"operation":"status"}'
        if _computer_call(item):
            call_id = item.get("id")
            ids.add(call_id)
            # Drop provider-specific copies of the original tool input as well.
            item.clear()
            item.update(
                id=call_id,
                type="function",
                function={"name": "computer", "arguments": '{"operation":"status"}'},
            )
    for item in _objects(safe):
        if item.get("type") == "function_call_output" and item.get("call_id") in ids:
            item["output"] = OMITTED
        if item.get("role") == "tool" and (
            item.get("name") == "computer" or item.get("tool_call_id") in ids
        ):
            item["content"] = (
                "Computer action interrupted. Check its effects before retrying."
                if item.get("_recovery_interrupted")
                else OMITTED
            )
    return safe
