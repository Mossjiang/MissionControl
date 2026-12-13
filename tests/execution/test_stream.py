import json
from pathlib import Path

from app.execution.stream import StreamCounter

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "claude_stream.jsonl"


def assistant_line(message_id: str, tool_id: str, name: str = "Bash") -> str:
    return json.dumps(
        {
            "type": "assistant",
            "message": {
                "id": message_id,
                "content": [
                    {
                        "type": "tool_use",
                        "id": tool_id,
                        "name": name,
                        "input": {},
                    }
                ],
            },
        }
    )


def test_counts_claude_stream_fixture() -> None:
    counter = StreamCounter()

    for line in FIXTURE.read_text(encoding="utf-8").splitlines():
        counter.feed_line(line)

    stats = counter.stats
    assert stats.turns == 1
    assert stats.tool_calls == 1
    assert stats.terminal_reason == "success"
    assert stats.result_turns == 2
    assert stats.cost_usd == 0.01
    assert stats.input_tokens == 100
    assert stats.cache_read_input_tokens == 900
    assert stats.output_tokens == 20
    assert stats.duration_ms == 1234
    assert stats.tool_names == {"Read": 1}


def test_counts_dsh_final_usage() -> None:
    counter = StreamCounter()
    fixture = (
        Path(__file__).resolve().parents[1] / "fixtures" / "dsh_events.jsonl"
    )

    for line in fixture.read_text(encoding="utf-8").splitlines():
        counter.feed_line(line)

    stats = counter.stats
    assert stats.input_tokens == 10
    assert stats.output_tokens == 2
    assert stats.cache_read_input_tokens == 0
    assert stats.cost_usd is None


def test_duplicate_assistant_snapshots_count_once() -> None:
    line = assistant_line("m1", "t1", "Read")
    counter = StreamCounter()

    counter.feed_line(line)
    counter.feed_line(line)

    assert counter.turns == 1
    assert counter.tool_calls == 1


def test_tool_call_cap_is_reported() -> None:
    counter = StreamCounter(max_tool_calls=2)

    assert counter.feed_line(assistant_line("m1", "t1")) is None
    assert counter.feed_line(assistant_line("m2", "t2")) == "max_tool_calls"
    assert counter.exceeded == "max_tool_calls"
    assert counter.tool_calls == 2


def test_zero_tool_call_cap_means_unlimited() -> None:
    counter = StreamCounter(max_tool_calls=0)

    assert counter.feed_line(assistant_line("m1", "t1")) is None
    assert counter.feed_line(assistant_line("m2", "t2")) is None
    assert counter.tool_calls == 2
    assert counter.exceeded is None


def test_turn_cap_is_reported() -> None:
    counter = StreamCounter(max_turns=1)

    assert counter.feed_line(assistant_line("m1", "t1")) == "max_turns"


def test_zero_turn_cap_means_unlimited() -> None:
    counter = StreamCounter(max_turns=0)

    assert counter.feed_line(assistant_line("m1", "t1")) is None
    assert counter.feed_line(assistant_line("m2", "t2")) is None
    assert counter.exceeded is None


def test_dsh_tool_events_are_counted() -> None:
    counter = StreamCounter(max_tool_calls=2)
    counter.feed_line(json.dumps({"type": "tool", "id": "t1", "name": "Read"}))
    counter.feed_line(json.dumps({"type": "tool_call", "id": "t2", "name": "Edit"}))

    assert counter.tool_calls == 2
    assert counter.stats.tool_names == {"Read": 1, "Edit": 1}
    assert counter.exceeded == "max_tool_calls"


def test_captures_claude_session_id_and_last_output() -> None:
    counter = StreamCounter()
    counter.feed_line(
        json.dumps({"type": "system", "subtype": "init", "session_id": "s1"})
    )
    counter.feed_line(
        json.dumps(
            {
                "type": "assistant",
                "session_id": "s1",
                "message": {
                    "id": "m1",
                    "content": [
                        {"type": "text", "text": "Plan draft"},
                        {
                            "type": "tool_use",
                            "id": "w1",
                            "name": "Write",
                            "input": {
                                "file_path": "plan.md",
                                "content": "full plan",
                            },
                        },
                    ],
                },
            }
        )
    )

    stats = counter.stats
    assert stats.session_id == "s1"
    assert stats.last_agent_text == "Plan draft"
    assert stats.last_write_content == "full plan"


def test_captures_dsh_session_id() -> None:
    counter = StreamCounter()
    counter.feed_line(
        json.dumps(
            {"type": "session", "session_id": "dsh-1", "model": "test-model"}
        )
    )

    assert counter.stats.session_id == "dsh-1"


def test_non_json_lines_are_ignored() -> None:
    counter = StreamCounter(max_tool_calls=1)

    assert counter.feed_line("not json") is None
    assert counter.tool_calls == 0
    assert counter.exceeded is None
