from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Protocol


class ScreenshotCapturer(Protocol):
    async def capture(self, url: str, path: Path) -> Path: ...


class ScreenshotUploader(Protocol):
    async def attach_screenshots(
        self, issue_key: str, file_paths: list[str], caption: str = ""
    ) -> dict[str, Any]: ...


class PlaywrightCapturer:
    def __init__(self, width: int = 1280, height: int = 800) -> None:
        self.width = width
        self.height = height

    async def capture(self, url: str, path: Path) -> Path:
        from playwright.async_api import async_playwright

        path.parent.mkdir(parents=True, exist_ok=True)
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch()
            try:
                page = await browser.new_page(
                    viewport={"width": self.width, "height": self.height}
                )
                await page.goto(url, wait_until="networkidle")
                await page.screenshot(path=str(path), full_page=True)
            finally:
                await browser.close()
        return path


class ScreenshotEvidence:
    def __init__(self, capturer: ScreenshotCapturer, uploader: ScreenshotUploader) -> None:
        self.capturer = capturer
        self.uploader = uploader

    async def capture_and_attach(
        self,
        issue_key: str,
        pages: list[str],
        artifacts_dir: str | Path,
        *,
        caption: str = "",
    ) -> dict[str, Any]:
        directory = Path(artifacts_dir)
        directory.mkdir(parents=True, exist_ok=True)
        manifest_path = directory / "screenshots.json"
        manifest = self._load_manifest(manifest_path)
        records: list[dict[str, Any]] = manifest.get("records", [])

        by_page = {record["page"]: record for record in records}
        for index, url in enumerate(pages):
            record = by_page.get(url)
            if record is None:
                record = {
                    "page": url,
                    "path": str(directory / f"page-{index + 1}.png"),
                    "attachment_id": None,
                }
                records.append(record)
                by_page[url] = record
            path = Path(record["path"])
            if not path.exists():
                await self.capturer.capture(url, path)

        pending = [
            record
            for record in records
            if not record.get("attachment_id") and Path(record["path"]).exists()
        ]
        if pending:
            result = await self.uploader.attach_screenshots(
                issue_key,
                [record["path"] for record in pending],
                caption=caption,
            )
            attachment_ids = list((result or {}).get("attachments") or [])
            for record, attachment_id in zip(pending, attachment_ids):
                record["attachment_id"] = str(attachment_id)

        manifest = {"records": records}
        manifest_path.write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        return manifest

    @staticmethod
    def _load_manifest(path: Path) -> dict[str, Any]:
        if not path.exists():
            return {"records": []}
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(raw, dict) and isinstance(raw.get("records"), list):
                return raw
        except json.JSONDecodeError:
            pass
        return {"records": []}
