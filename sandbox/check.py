#!/usr/bin/env python3
"""Free preflight for the local sandbox. No model calls, no Jira writes."""

from __future__ import annotations

import asyncio
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import httpx
from dotenv import dotenv_values

from app.config.loader import load_registry
from app.jira.client import JiraMCPClient
from app.routing.resolver import load_policy, load_templates

SANDBOX = ROOT / "sandbox"
STATE = SANDBOX / ".state"
ENV_FILE = ROOT / ".env.sandbox"
PROJECTS_FILE = ROOT / "projects.sandbox.yaml"
DEMO_REPO = STATE / "demo-repo"
JMC_SELF = STATE / "jmc-self"
COPY_IGNORES = shutil.ignore_patterns(
    ".git", "__pycache__", ".pytest_cache", "*.pyc", ".venv"
)

PASSED: list[str] = []
FAILED: list[str] = []
NOTES: list[str] = []


def passed(message: str) -> None:
    PASSED.append(message)
    print(f"PASS  {message}")


def failed(message: str) -> None:
    FAILED.append(message)
    print(f"FAIL  {message}")


def note(message: str) -> None:
    NOTES.append(message)
    print(f"NOTE  {message}")


def check(condition: bool, message: str) -> bool:
    if condition:
        passed(message)
    else:
        failed(message)
    return condition


def run(command: list[str], cwd: Path, timeout: int = 120) -> tuple[int, str]:
    try:
        result = subprocess.run(
            command,
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        return 124, f"timeout after {exc.timeout}s"
    output = ((result.stdout or "") + (result.stderr or "")).strip()
    return result.returncode, output[-4000:]


def copy_demo(destination: Path) -> None:
    shutil.copytree(DEMO_REPO, destination, ignore=COPY_IGNORES)


def check_demo_repo() -> None:
    if not check(DEMO_REPO.is_dir(), "demo repository exists"):
        return
    code, head = run(["git", "rev-parse", "HEAD"], DEMO_REPO, timeout=30)
    if not check(code == 0 and bool(head), "demo repository has a git HEAD"):
        return

    with tempfile.TemporaryDirectory(prefix="jmc-sandbox-check-") as temporary:
        baseline = Path(temporary) / "baseline"
        copy_demo(baseline)
        code, output = run(
            [sys.executable, "-m", "compileall", "-q", "src"], baseline, timeout=60
        )
        check(code == 0, "demo repository compiles")

        code, output = run([sys.executable, "-m", "pytest", "-q"], baseline, timeout=120)
        check(code != 0, "baseline pytest fails as expected")

        fixed = Path(temporary) / "fixed"
        copy_demo(fixed)
        source = fixed / "src" / "app.py"
        text = source.read_text(encoding="utf-8")
        if "RETRY_LIMIT = 0" not in text:
            failed("demo repository contains the seeded RETRY_LIMIT = 0")
            return
        source.write_text(text.replace("RETRY_LIMIT = 0", "RETRY_LIMIT = 3"), encoding="utf-8")
        code, output = run([sys.executable, "-m", "pytest", "-q"], fixed, timeout=120)
        check(code == 0, "pytest passes after the expected retry-limit fix")


def check_jmc_self() -> None:
    if not check(JMC_SELF.is_dir(), "JMC_SELF snapshot exists"):
        return
    code, head = run(["git", "rev-parse", "HEAD"], JMC_SELF, timeout=30)
    if not check(code == 0 and bool(head), "JMC_SELF snapshot has a git HEAD"):
        return
    check((JMC_SELF / "app" / "main.py").is_file(), "JMC_SELF contains app/main.py")
    check(
        (JMC_SELF / "web" / "package.json").is_file(),
        "JMC_SELF contains web/package.json",
    )
    check(
        (ROOT / "web" / "node_modules").is_dir(),
        "the live web/node_modules exists for the JMC_SELF test matrix",
    )
    code, output = run(
        [sys.executable, "-m", "pytest", "--collect-only", "-q"],
        JMC_SELF,
        timeout=180,
    )
    check(code == 0, "JMC_SELF backend tests collect successfully")


async def check_fake_jira(values: dict[str, str]) -> None:
    allowlist_raw = values.get("JIRA_TRANSITION_ALLOWLIST", "")
    try:
        allowlist = json.loads(allowlist_raw)
    except json.JSONDecodeError:
        failed("JIRA_TRANSITION_ALLOWLIST is valid JSON")
        return
    passed("JIRA_TRANSITION_ALLOWLIST is valid JSON")

    required = (
        "JIRA_MCP_PYTHON",
        "JIRA_MCP_SERVER",
        "JIRA_MCP_ENV_FILE",
        "JIRA_MCP_ALLOWED_ROOT",
    )
    missing = [key for key in required if not values.get(key)]
    if missing:
        failed("fake Jira launch settings present: " + ", ".join(missing))
        return
    passed("fake Jira launch settings present")

    seed = json.loads(
        (SANDBOX / "fake_jira" / "issues.json").read_text(encoding="utf-8")
    )
    targets: list[tuple[str, str]] = []
    for prefix in ("DEMO-", "SELF-"):
        key = next(
            (candidate for candidate in seed if candidate.upper().startswith(prefix)),
            None,
        )
        if key:
            targets.append((prefix.rstrip("-"), key))
    if not targets:
        failed("fake Jira seed contains a DEMO-* or SELF-* ticket")
        return
    passed(
        "fake Jira seed contains "
        + ", ".join(key for _, key in targets)
    )

    try:
        client = await JiraMCPClient.from_stdio(
            command=values["JIRA_MCP_PYTHON"],
            args=[
                values["JIRA_MCP_SERVER"],
                "--env-file",
                values["JIRA_MCP_ENV_FILE"],
                "--allowed-root",
                values["JIRA_MCP_ALLOWED_ROOT"],
                "--transition-allowlist",
                json.dumps(allowlist, ensure_ascii=False),
            ],
            writes_enabled=False,
            transition_allowlist=allowlist,
        )
        results: dict[str, tuple[dict, object]] = {}
        for _, key in targets:
            results[key] = (
                await client.get_issue(key),
                await client.get_transitions(key),
            )
    except Exception as exc:  # noqa: BLE001 - surface the real error
        failed(f"fake Jira MCP handshake: {exc}")
        return

    for _, key in targets:
        issue, transitions = results[key]
        check(
            issue.get("key") == key and bool(issue.get("summary")),
            f"fake Jira returns {key} with a summary",
        )
        # MCP tool adapters may unwrap a single-element list; accept both shapes.
        if isinstance(transitions, dict):
            transitions = [transitions]
        names = {
            str(item.get("name"))
            for item in transitions
            if isinstance(item, dict) and item.get("name")
        }
        check(
            "Resolve Issue" in names,
            f"fake Jira allows the Resolve Issue transition for {key}",
        )


def check_internal_credentials(values: dict[str, str]) -> None:
    internal_keys = (
        "INTERNAL_ANTHROPIC_BASE_URL",
        "INTERNAL_ANTHROPIC_AUTH_TOKEN",
        "INTERNAL_ANTHROPIC_MODEL",
    )
    if all(values.get(key) for key in internal_keys):
        passed("internal model credentials present (DEMO-103 can use the security template)")
    else:
        note(
            "INTERNAL_* not set: DEMO-103 will fail closed by design; "
            "set the internal keys in .env and re-run bootstrap to exercise it"
        )


def check_backend() -> None:
    try:
        response = httpx.get("http://127.0.0.1:8788/health", timeout=1.5)
    except Exception:  # noqa: BLE001 - not running is a note, not a failure
        note("sandbox backend is not running (start it with ./dev.sh sandbox)")
        return
    if response.status_code == 200:
        passed("sandbox backend is healthy at http://127.0.0.1:8788")
    else:
        note(f"sandbox backend answered /health with HTTP {response.status_code}")


def main() -> int:
    if not ENV_FILE.exists():
        print(f"FAIL  {ENV_FILE.name} exists (run: .venv/bin/python sandbox/bootstrap.py)")
        return 1
    passed(f"{ENV_FILE.name} exists")
    values = {
        key: value
        for key, value in dotenv_values(ENV_FILE).items()
        if value is not None
    }

    model_keys = ("ANTHROPIC_BASE_URL", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_MODEL")
    missing = [key for key in model_keys if not values.get(key)]
    check(not missing, "model credentials are set in .env.sandbox")

    check(PROJECTS_FILE.exists(), "projects.sandbox.yaml exists")
    if PROJECTS_FILE.exists():
        try:
            load_registry(PROJECTS_FILE)
            passed("projects.sandbox.yaml validates")
        except Exception as exc:  # noqa: BLE001
            failed(f"projects.sandbox.yaml validates: {exc}")

    templates_dir = Path(values.get("TEMPLATES_DIR", ""))
    if templates_dir and templates_dir.exists():
        try:
            templates = load_templates(templates_dir)
            load_policy(templates_dir / "routing-policy.yaml")
            passed(
                "sandbox templates validate ("
                + ", ".join(sorted(templates))
                + ")"
            )
            check(
                "sandbox-self" in templates,
                "sandbox templates include sandbox-self",
            )
        except Exception as exc:  # noqa: BLE001
            failed(f"sandbox templates validate: {exc}")
    else:
        failed("TEMPLATES_DIR points at a directory")

    check_demo_repo()
    check_jmc_self()

    try:
        asyncio.run(check_fake_jira(values))
    except Exception as exc:  # noqa: BLE001
        failed(f"fake Jira check crashed: {exc}")

    check_internal_credentials(values)
    check_backend()

    print("")
    print(f"summary: {len(PASSED)} passed, {len(FAILED)} failed, {len(NOTES)} notes")
    return 0 if not FAILED else 1


if __name__ == "__main__":
    raise SystemExit(main())
