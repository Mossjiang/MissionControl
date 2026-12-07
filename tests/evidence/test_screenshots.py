import json
from pathlib import Path

import pytest

from app.evidence.screenshots import ScreenshotEvidence


class FakeCapturer:
    def __init__(self) -> None:
        self.calls: list[tuple[str, Path]] = []

    async def capture(self, url: str, path: Path) -> Path:
        self.calls.append((url, path))
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"png")
        return path


class FakeUploader:
    def __init__(self, fail_first: bool = False) -> None:
        self.fail_first = fail_first
        self.calls: list[tuple[str, list[str], str]] = []

    async def attach_screenshots(self, issue_key: str, file_paths, caption=""):
        self.calls.append((issue_key, list(file_paths), caption))
        if self.fail_first:
            self.fail_first = False
            raise RuntimeError("jira down")
        return {"attachments": [str(index + 1) for index in range(len(file_paths))]}


@pytest.mark.asyncio
async def test_captures_and_uploads_once(tmp_path: Path) -> None:
    capturer = FakeCapturer()
    uploader = FakeUploader()
    evidence = ScreenshotEvidence(capturer, uploader)

    manifest = await evidence.capture_and_attach(
        "DEMO-1",
        ["http://localhost:9527/", "http://localhost:9527/workflow"],
        tmp_path,
        caption="before/after",
    )

    assert len(capturer.calls) == 2
    assert len(uploader.calls) == 1
    assert uploader.calls[0][1][0].endswith("page-1.png")
    assert [record["attachment_id"] for record in manifest["records"]] == ["1", "2"]
    saved = json.loads((tmp_path / "screenshots.json").read_text(encoding="utf-8"))
    assert saved == manifest


@pytest.mark.asyncio
async def test_retry_does_not_duplicate_uploads(tmp_path: Path) -> None:
    capturer = FakeCapturer()
    uploader = FakeUploader()
    evidence = ScreenshotEvidence(capturer, uploader)
    pages = ["http://localhost:9527/"]
    await evidence.capture_and_attach("DEMO-1", pages, tmp_path)

    await evidence.capture_and_attach("DEMO-1", pages, tmp_path)

    assert len(capturer.calls) == 1
    assert len(uploader.calls) == 1


@pytest.mark.asyncio
async def test_failed_upload_is_retried(tmp_path: Path) -> None:
    capturer = FakeCapturer()
    uploader = FakeUploader(fail_first=True)
    evidence = ScreenshotEvidence(capturer, uploader)
    pages = ["http://localhost:9527/"]

    with pytest.raises(RuntimeError, match="jira down"):
        await evidence.capture_and_attach("DEMO-1", pages, tmp_path)

    manifest = await evidence.capture_and_attach("DEMO-1", pages, tmp_path)

    assert len(capturer.calls) == 1
    assert len(uploader.calls) == 2
    assert manifest["records"][0]["attachment_id"] == "1"


@pytest.mark.asyncio
async def test_no_pages_does_nothing(tmp_path: Path) -> None:
    capturer = FakeCapturer()
    uploader = FakeUploader()
    evidence = ScreenshotEvidence(capturer, uploader)

    manifest = await evidence.capture_and_attach("DEMO-1", [], tmp_path)

    assert manifest["records"] == []
    assert capturer.calls == []
    assert uploader.calls == []
