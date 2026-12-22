"""eval/export_model_calls.py reads the model calls from the Inspector's spans."""

import json

from eval.export_model_calls import calls_from_spans, format_output


def _chat(start, text):
    return {
        "name": "chat some-model",
        "start_time_ms": start,
        "attributes": {
            "gen_ai.operation.name": "chat",
            "gen_ai.request.model": "some-model",
            "rasa.llm.tool_names": ["check_drug"],
            "gen_ai.input.messages": json.dumps([{"role": "user", "content": text}]),
            "gen_ai.output.messages": json.dumps([{"role": "assistant", "content": f"answer to {text}"}]),
        },
    }


def test_only_model_calls_in_the_order_they_started():
    other = {"name": "rasa.turn", "start_time_ms": 0, "attributes": {}}
    calls = calls_from_spans([_chat(2, "second"), other, _chat(1, "first")])
    assert [c["prompt_messages"][0]["content"] for c in calls] == ["first", "second"]


def test_output_shows_the_prompt_the_tools_and_the_response():
    text = format_output(calls_from_spans([_chat(1, "Is Eliquis covered?")])[0])
    for part in ("check_drug", "(none, text reply)", "Is Eliquis covered?", "answer to Is Eliquis covered?"):
        assert part in text
