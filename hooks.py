"""Project hooks.

1. No topic closes without a reply. The model sometimes calls `complete` right after a tool result.
The member then gets only "Is there anything else I can help you with?" and no answer. The hook
discards such a response and asks the model again, at most once per turn.

2. On the first model call of a turn that follows the decline, a hook adds one paragraph to the
system prompt. After a decline, models tend to offer help that no skill gives ("I can check that
for you"). No tool result reaches that turn, so a prompt note is the only lever. It is prose: it
lowers the rate of such offers, it cannot stop them.
"""

from __future__ import annotations

from typing import Any

from rasa.mantle.hooks import (
    ModelRequestPayload,
    ModelResponsePayload,
    RetryModel,
    TurnFinishedPayload,
    modify_model_request,
    modify_model_response,
    on_turn_finished,
)

ANSWER_FIRST_NOTE = (
    "Your last response was discarded: it called `complete`, but the member got no reply to their "
    "latest message. Reply to that message now, from the tool results and the authored responses in "
    "this conversation. If a fact is missing, call the tool that gives it. If the member only said "
    "thanks, send one short closing sentence together with `complete`."
)

# Conversations in which the model may call `complete` without text in the current turn: the
# member already got a reply in this turn, or the model was already asked again.
_may_close_silently: set[str] = set()

# The first words of both decline responses in responses.yml.
DECLINE_START = "I'm not able to help with that one."

AFTER_DECLINE_NOTE = (
    "\n\n## This turn\n"
    "The previous reply was the decline. If a skill or a block covers the member's new message, "
    "start it. Otherwise, if an authored response already in this conversation answers it, repeat "
    "that answer in one sentence. Otherwise decline with cannot_help. Offer nothing further: no "
    "explanation, no check, no question back."
)


def _replied_this_turn(messages: list[dict[str, Any]]) -> bool:
    for message in reversed(messages):
        if message.get("role") == "user":
            return False
        if message.get("role") == "assistant" and message.get("content"):
            return True
    return False


@modify_model_response()
async def answer_before_complete(response: ModelResponsePayload) -> ModelResponsePayload:
    closes = any(call.get("tool_name") == "complete" for call in response.tool_calls)
    if closes and not (response.text or "").strip() and response.sender_id not in _may_close_silently:
        _may_close_silently.add(response.sender_id)
        raise RetryModel(ANSWER_FIRST_NOTE)
    return response


@on_turn_finished()
async def forget_turn(turn: TurnFinishedPayload) -> None:
    _may_close_silently.discard(turn.sender_id)


# The engine allows one modify hook per point, so this one serves both purposes.
@modify_model_request()
async def before_model_request(request: ModelRequestPayload) -> ModelRequestPayload:
    if "complete" in request.tool_names and _replied_this_turn(request.messages):
        _may_close_silently.add(request.sender_id)
    return _note_after_decline(request)


def _note_after_decline(request: ModelRequestPayload) -> ModelRequestPayload:
    messages = request.messages
    if request.iteration != 0 or not messages or messages[-1].get("role") != "user":
        return request
    previous = next(
        (m for m in reversed(messages[:-1]) if m.get("role") == "assistant" and m.get("content")),
        None,
    )
    if previous is None or not str(previous.get("content", "")).startswith(DECLINE_START):
        return request
    edited = [dict(m) for m in messages]
    if edited[0].get("role") == "system":
        edited[0]["content"] = (edited[0].get("content") or "") + AFTER_DECLINE_NOTE
    return request.model_copy(update={"messages": edited})
