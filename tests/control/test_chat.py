import json
from pathlib import Path

import pytest

from app.control.chat import DshChatService
from app.execution.runtime import CommandResult


class FakeExecutor:
    def __init__(self) -> None:
        self.specs = []

    def run(self, spec, *, cwd: Path, log_path: Path, cancel_event=None):
        self.specs.append(spec)
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_path.write_text("fake\n", encoding="utf-8")
        return CommandResult(
            runtime="fake",
            command=" ".join(spec.command),
            cwd=str(cwd),
            status="success",
            exit_code=0,
            stdout=json.dumps({"type": "final", "text": "测试通过。"}),
            stderr="",
            duration_ms=5,
        )


@pytest.mark.asyncio
async def test_chat_uses_read_only_internal_dsh(tmp_path: Path) -> None:
    executor = FakeExecutor()
    service = DshChatService(
        patch_root=tmp_path / "patches",
        sandbox=tmp_path / "sandbox",
        executor=executor,
    )

    result = await service.reply(
        "DEMO-1",
        "测试通过了吗？",
        {
            "summary": {"status": "done", "stage": "test"},
            "events": [{"type": "test_finished", "payload": {"accepted": True}}],
            "history": [],
        },
    )

    assert result["reply"] == "测试通过。"
    assert result["status"] == "success"
    command = executor.specs[0].command
    assert command[command.index("--permission-mode") + 1] == "read-only"
    assert "AUTOMODEL_API_KEY" in executor.specs[0].env_from_dsh
    assert (tmp_path / "sandbox").is_dir()
