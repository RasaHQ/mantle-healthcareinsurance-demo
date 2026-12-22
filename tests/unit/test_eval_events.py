"""The eval tools read the tracker events of rasa-pro 3.23: fields nested under the type, values as JSON text."""

import json

from eval import chat_probe
from eval.check_invented_figures import invented_figures
from eval.grounding_judge import model_written_messages

EVENTS = [
    {"metadata": "{}", "session_started": {"engine_version": "mantle"}},
    {"metadata": "{}", "user": {"text": "/session_start"}},
    {"metadata": '{"utter_action": "utter_greet_member"}', "bot": {"text": "Hi Alex"}},
    {"metadata": "{}", "user": {"text": "What does Eliquis cost?"}},
    {"metadata": "{}", "memory_set": {"key": "project.plan_type", "value_json": '"hmo"'}},
    {"metadata": "{}", "memory_set": {"key": "project.pending_request", "value_json": None}},
    {
        "metadata": "{}",
        "tool_executed": {"tool_name": "check_drug", "arguments_json": '{"drug_name": "Eliquis"}', "result_json": '{"copay": "$47"}'},
    },
    {"metadata": '{"mantle_response_source": "llm"}', "bot": {"text": "It costs $47, or $999 elsewhere."}},
]


def _conversation(monkeypatch):
    monkeypatch.setattr(chat_probe, "_get", lambda url, timeout=60: json.loads(json.dumps({"events": EVENTS})))
    chat = chat_probe.Conversation.__new__(chat_probe.Conversation)
    chat.url, chat.sender = "http://localhost", "probe-00000000"
    return chat


def test_probe_reads_memory_tools_and_responses(monkeypatch):
    chat = _conversation(monkeypatch)
    assert chat.written_memory() == {"project.plan_type": "hmo", "project.pending_request": None}
    assert chat.tools_called() == ["check_drug"]
    assert chat.responses_sent() == ["utter_greet_member"]


def test_invented_figures_uses_the_tool_result(monkeypatch):
    assert invented_figures(_conversation(monkeypatch).events()) == ["$999"]


def test_grounding_judge_gets_the_model_reply_with_its_sources(monkeypatch):
    (message,) = model_written_messages(_conversation(monkeypatch).events())
    assert message["member"] == ["What does Eliquis cost?"]
    assert message["sources"] == [
        "[authored utter_greet_member] Hi Alex",
        '[memory project.plan_type] "hmo"',
        """[tool check_drug {"drug_name": "Eliquis"}] -> {'copay': '$47'}""",
    ]
