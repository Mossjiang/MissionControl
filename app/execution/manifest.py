from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

REQUIRED_ARTIFACTS: dict[str, list[str]] = {
    "plan": ["plan.md"],
    "dev": ["diff_summary.md"],
    "test": ["test_report.md"],
    "retrospect": ["knowledge.json"],
}


class ManifestError(RuntimeError):
    """Raised when an artifact manifest is malformed."""


@dataclass(frozen=True)
class ArtifactManifest:
    run_id: str
    attempt_id: str
    stage: str
    base_commit: str | None = None
    result_commit: str | None = None
    agent: str | None = None
    artifacts: dict[str, str] = field(default_factory=dict)
    created_at: str = field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def write(self, path: str | Path) -> Path:
        manifest_path = Path(path)
        manifest_path.parent.mkdir(parents=True, exist_ok=True)
        manifest_path.write_text(
            json.dumps(self.to_dict(), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        return manifest_path

    @classmethod
    def read(cls, path: str | Path) -> ArtifactManifest:
        manifest_path = Path(path)
        try:
            raw = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ManifestError(f"cannot read manifest {manifest_path}: {exc}") from exc
        if not isinstance(raw, dict):
            raise ManifestError(f"manifest {manifest_path} must be a JSON object")
        artifacts = raw.get("artifacts", {})
        if not isinstance(artifacts, dict) or not all(
            isinstance(key, str) and isinstance(value, str)
            for key, value in artifacts.items()
        ):
            raise ManifestError("manifest artifacts must be a string-to-string mapping")
        try:
            return cls(
                run_id=raw["run_id"],
                attempt_id=raw["attempt_id"],
                stage=raw["stage"],
                base_commit=raw.get("base_commit"),
                result_commit=raw.get("result_commit"),
                agent=raw.get("agent"),
                artifacts=artifacts,
                created_at=raw.get("created_at") or datetime.now(timezone.utc).isoformat(),
            )
        except KeyError as exc:
            raise ManifestError(f"manifest missing field: {exc}") from exc


def validate_artifacts(
    manifest: ArtifactManifest,
    artifact_dir: str | Path,
    required: list[str] | None = None,
) -> list[str]:
    root = Path(artifact_dir).resolve()
    errors: list[str] = []
    for name in required if required is not None else list(manifest.artifacts):
        relative = manifest.artifacts.get(name)
        if not relative:
            errors.append(f"missing manifest entry: {name}")
            continue
        target = (root / relative).resolve()
        try:
            target.relative_to(root)
        except ValueError:
            errors.append(f"artifact path escapes artifact directory: {name}")
            continue
        if not target.exists() or target.stat().st_size == 0:
            errors.append(f"missing artifact: {name}")
    return errors
