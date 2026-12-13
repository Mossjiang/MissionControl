import sys
import time
from pathlib import Path

from app.execution.attempt import AgentRunSpec, SubprocessAgentExecutor


def test_executor_stops_at_tool_call_cap(tmp_path: Path) -> None:
    """A live stream is cut off at the cap instead of running to completion."""
    script = tmp_path / "agent.py"
    script.write_text(
        "import json, time\n"
        "for i in range(50):\n"
        "    print(json.dumps({'type': 'assistant', 'message': {'id': f'm{i}', "
        "'content': [{'type': 'tool_use', 'id': f't{i}', 'name': 'Bash', "
        "'input': {}}]}}), flush=True)\n"
        "time.sleep(30)\n",
        encoding="utf-8",
    )

    started = time.monotonic()
    result = SubprocessAgentExecutor().run(
        AgentRunSpec(
            command=[sys.executable, str(script)],
            timeout_sec=20,
            max_tool_calls=3,
        ),
        cwd=tmp_path,
        log_path=tmp_path / "agent.log",
    )

    assert result.status == "tool_budget_exceeded"
    assert result.cap_hit == "max_tool_calls"
    assert result.tool_calls >= 3
    assert time.monotonic() - started < 10
    log = (tmp_path / "agent.log").read_text(encoding="utf-8")
    assert "tool_use" in log


def test_executor_records_cost_and_turns_from_result(tmp_path: Path) -> None:
    script = tmp_path / "agent.py"
    script.write_text(
        "import json\n"
        "print(json.dumps({'type': 'assistant', 'message': {'id': 'm1', "
        "'content': [{'type': 'text', 'text': 'done'}]}}), flush=True)\n"
        "print(json.dumps({'type': 'result', 'subtype': 'success', "
        "'total_cost_usd': 0.25, 'num_turns': 4, 'duration_ms': 1000, "
        "'usage': {'input_tokens': 50, 'cache_read_input_tokens': 500, "
        "'output_tokens': 10}}), flush=True)\n",
        encoding="utf-8",
    )

    result = SubprocessAgentExecutor().run(
        AgentRunSpec(command=[sys.executable, str(script)], timeout_sec=20),
        cwd=tmp_path,
        log_path=tmp_path / "agent.log",
    )

    assert result.status == "success"
    assert result.turns == 1
    assert result.cost_usd == 0.25
    assert result.input_tokens == 50
    assert result.cache_read_input_tokens == 500
    assert result.output_tokens == 10
    assert result.terminal_reason == "success"
