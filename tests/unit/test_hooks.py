"""hooks.py: `complete` without a reply is discarded once per turn."""

import asyncio

import pytest
from rasa.mantle.hooks import ModelRequestPayload, ModelResponsePayload, RetryModel, TurnFinishedPayload
from rasa.mantle.orchestration.hooks.model_response import LLMToolCall, _tool_call_to_dict

import hooks

QUESTION = {"role": "user", "content": "Is Eliquis covered?"}
TOOL_CALL = {"role": "assistant", "content": None, "tool_calls": [{"id": "1"}]}
TOOL_RESULT = {"role": "tool", "content": "tier 3"}


def _call(name):
    # The engine's own converter, so that a changed key name fails here.
    return [_tool_call_to_dict(LLMToolCall(id="1", tool_name=name, tool_args={}))]


COMPLETE = _call("complete")


@pytest.fixture(autouse=True)
def _clean():
    hooks._may_close_silently.clear()


def _request(*messages):
    payload = ModelRequestPayload(sender_id="a", messages=list(messages), tool_names=["complete"])
    asyncio.run(hooks.before_model_request(payload))


def _respond(text=None, tool_calls=COMPLETE, sender_id="a"):
    payload = ModelResponsePayload(sender_id=sender_id, text=text, tool_calls=tool_calls)
    return asyncio.run(hooks.answer_before_complete(payload))


def test_complete_after_a_tool_result_is_discarded_once_per_turn():
    _request({"role": "assistant", "content": "Hi Alex"}, QUESTION, TOOL_CALL, TOOL_RESULT)
    with pytest.raises(RetryModel):
        _respond()
    _respond()  # the second time it passes, so the turn always ends
    with pytest.raises(RetryModel):
        _respond(sender_id="b")
    asyncio.run(hooks.forget_turn(TurnFinishedPayload(sender_id="a", status="completed")))
    with pytest.raises(RetryModel):
        _respond()


def test_complete_with_text_passes():
    _request(QUESTION, TOOL_CALL, TOOL_RESULT)
    assert _respond(text="Yes, tier 3.").text == "Yes, tier 3."


def test_complete_after_an_authored_reply_in_this_turn_passes():
    _request(QUESTION, {"role": "assistant", "content": "Your card is on its way."})
    _respond()


def test_other_tool_calls_pass():
    _respond(tool_calls=_call("check_drug"))
