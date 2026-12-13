#!/usr/bin/env python3
"""Prepare the isolated Jira Mission Control sandbox.

The sandbox uses a fake Jira MCP server, a tiny demo repository, and the real
Claude Code agent.  It never reads or writes the real Jira instance and keeps
all runtime state under ``sandbox/.state/`` and ``runs-sandbox/``.

Two targets are prepared:

- ``DEMO_SANDBOX``: the tiny Python demo repository (fast pipeline checks).
- ``JMC_SELF``: an independent snapshot of the current working tree, used to
  optimize Jira Mission Control itself with its real backend/frontend tests.

Usage:
    .venv/bin/python sandbox/bootstrap.py
    .venv/bin/python sandbox/bootstrap.py --force   # regenerate configs/snapshots
    .venv/bin/python sandbox/bootstrap.py --reset   # wipe and rebuild state
"""

from __future__ import annotations

import argparse
import json
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SANDBOX = ROOT / "sandbox"
STATE = SANDBOX / ".state"
DEMO_REPO = STATE / "demo-repo"
WORKSPACES = STATE / "workspaces"
JMC_SELF = STATE / "jmc-self"
JMC_WORKSPACES = STATE / "workspaces-jmc"
TEMPLATES = STATE / "templates"
FAKE_JIRA = STATE / "fake_jira"
RUNS = ROOT / "runs-sandbox"
ENV_FILE = ROOT / ".env.sandbox"
PROJECTS_FILE = ROOT / "projects.sandbox.yaml"
WEB_ENV = ROOT / "web" / ".env.sandbox"

sys.path.insert(0, str(ROOT))

MODEL_KEYS = (
    "ANTHROPIC_BASE_URL",
    "ANTHROPIC_AUTH_TOKEN",
    "ANTHROPIC_MODEL",
)
INTERNAL_KEYS = (
    "INTERNAL_ANTHROPIC_BASE_URL",
    "INTERNAL_ANTHROPIC_AUTH_TOKEN",
    "INTERNAL_ANTHROPIC_MODEL",
)
DEMO_IGNORES = shutil.ignore_patterns(
    ".git", "__pycache__", ".pytest_cache", "*.pyc", ".venv"
)
# Snapshot only the product code and its tests.  Local runtime state, generated
# artifacts, secrets, and the sandbox itself must not be copied into JMC_SELF.
JMC_SELF_IGNORE_PATTERNS = shutil.ignore_patterns(
    ".git",
    ".venv",
    ".semble-venv",
    ".phoenix-venv",
    "node_modules",
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    "*.pyc",
    ".dev",
    ".ua",
    ".understand-anything",
    ".claude",
    "runs",
    "runs-sandbox",
    "sandbox",
    "spikes",
    "docs",
    "scripts",
    "spec",
    "tasks",
    "todo",
    "pilots",
    "web copy",
    "feature-*",
    "dist",
    "coverage",
    "htmlcov",
    ".coverage",
    "coverage.xml",
    ".env",
    ".env.sandbox",
    ".env.local",
    "*.sqlite",
    "*.db",
    "*.log",
    "*.ndjson",
    "*.patch",
)
ROOT_ONLY_IGNORES = {
    "projects.yaml",
    "projects.pilot.yaml",
    "projects.sandbox.yaml",
    ".env",
    ".env.sandbox",
}


def jmc_self_ignore(directory: str, names: list[str]) -> set[str]:
    """Ignore local root config without hiding tracked test fixtures."""
    ignored = set(JMC_SELF_IGNORE_PATTERNS(directory, names))
    if Path(directory) == ROOT:
        ignored.update(name for name in names if name in ROOT_ONLY_IGNORES)
    return ignored


def say(message: str) -> None:
    print(f"[sandbox] {message}")


def fail(message: str) -> None:
    raise SystemExit(f"[sandbox] error: {message}")


def q(value: object) -> str:
    """Return a YAML-safe quoted scalar."""
    return json.dumps(str(value), ensure_ascii=False)


def read_env(path: Path) -> dict[str, str]:
    if not path.exists():
        return {}
    from dotenv import dotenv_values

    return {
        key: value
        for key, value in dotenv_values(path).items()
        if value is not None
    }


def dotenv_value(value: str) -> str:
    """Quote a dotenv value when it contains whitespace, quotes, or ``#``."""
    if not value or not any(character in value for character in " \t#\"'"):
        return value
    escaped = value.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def run_git(repo: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", *args],
        cwd=repo,
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        fail(
            "git "
            + " ".join(args)
            + f" in {repo} failed: "
            + (result.stderr or result.stdout).strip()
        )
    return result.stdout


def init_baseline(repo: Path, message: str) -> str:
    if not (repo / ".git").exists():
        run_git(repo, "init", "-q")
        run_git(repo, "config", "user.email", "sandbox@example.invalid")
        run_git(repo, "config", "user.name", "JMC Sandbox")
        run_git(repo, "add", "-A")
        run_git(repo, "commit", "-q", "-m", message)
    return run_git(repo, "rev-parse", "HEAD").strip()


def prepare_demo_repo(force: bool) -> None:
    if DEMO_REPO.exists() and force:
        shutil.rmtree(DEMO_REPO)
    if not DEMO_REPO.exists():
        shutil.copytree(SANDBOX / "demo_repo", DEMO_REPO, ignore=DEMO_IGNORES)
    head = init_baseline(DEMO_REPO, "sandbox baseline")
    say(f"demo repo ready: {DEMO_REPO} (HEAD {head[:8]})")


def prepare_jmc_self(force: bool) -> None:
    if JMC_SELF.exists() and force:
        shutil.rmtree(JMC_SELF)
    if not JMC_SELF.exists():
        say("snapshotting the current working tree into JMC_SELF")
        shutil.copytree(ROOT, JMC_SELF, ignore=jmc_self_ignore)
    head = init_baseline(JMC_SELF, "sandbox JMC_SELF baseline")
    say(f"JMC_SELF ready: {JMC_SELF} (HEAD {head[:8]})")


def demo_project_block(python: Path) -> str:
    return f"""  DEMO_SANDBOX:
    jira_projects: ["DEMO"]
    repo_path: {q(DEMO_REPO)}
    vcs: git
    workspace_root: {q(WORKSPACES)}
    final_submit: manual
    components:
      app:
        path: "."
        runtime: wsl
        build:
          - {{name: compile, command: {q(f"{shlex.quote(str(python))} -m compileall -q src")}, required: true, timeout_sec: 120}}
        tests:
          - {{name: unit, command: {q(f"{shlex.quote(str(python))} -m pytest -q")}, required: true, timeout_sec: 300}}
    test_matrix:
      mode: all
      fallback: all
    code_search:
      enabled: false
    sensitive_labels: ["security", "internal-only"]
    default_template: standard
    agents: [claude-code]
"""


def jmc_self_project_block(python: Path, npm: str) -> str:
    node_modules = ROOT / "web" / "node_modules"
    copy_node_modules = (
        f"test -d node_modules || cp -al {shlex.quote(str(node_modules))} node_modules; "
    )
    backend_tests = f"{shlex.quote(str(python))} -m pytest -q"
    frontend_build = copy_node_modules + f"{shlex.quote(npm)} run build"
    frontend_tests = copy_node_modules + f"{shlex.quote(npm)} run test"
    return f"""  JMC_SELF:
    jira_projects: ["SELF"]
    repo_path: {q(JMC_SELF)}
    vcs: git
    workspace_root: {q(JMC_WORKSPACES)}
    final_submit: manual
    components:
      backend:
        path: "."
        runtime: wsl
        tests:
          - {{name: pytest, command: {q(backend_tests)}, required: true, timeout_sec: 900}}
      frontend:
        path: web
        runtime: wsl
        build:
          - {{name: build, command: {q(frontend_build)}, required: true, timeout_sec: 900}}
        tests:
          - {{name: unit, command: {q(frontend_tests)}, required: true, timeout_sec: 900}}
    test_matrix:
      mode: all
      fallback: all
    code_search:
      enabled: false
    sensitive_labels: ["security", "internal-only"]
    default_template: sandbox-self
    agents: [claude-code]
"""


def write_projects(force: bool) -> None:
    if PROJECTS_FILE.exists() and not force:
        say(f"keeping {PROJECTS_FILE.name}")
        return
    python = ROOT / ".venv" / "bin" / "python"
    npm = shutil.which("npm") or "npm"
    content = (
        "# Generated by sandbox/bootstrap.py. Do not commit.\n"
        "projects:\n"
        + demo_project_block(python)
        + jmc_self_project_block(python, npm)
    )
    PROJECTS_FILE.write_text(content, encoding="utf-8")
    say(f"wrote {PROJECTS_FILE.name} (DEMO_SANDBOX + JMC_SELF)")


def write_env(force: bool) -> None:
    if ENV_FILE.exists() and not force:
        say(f"keeping {ENV_FILE.name}")
        return
    base = read_env(ROOT / ".env")
    missing = [key for key in MODEL_KEYS if not base.get(key)]
    if missing:
        fail(
            "real-agent sandbox needs "
            + ", ".join(missing)
            + f" in {ROOT / '.env'} (copy .env.example and fill it in)"
        )
    allowlist = json.dumps(
        {"DEMO": ["Resolve Issue"], "SELF": ["Resolve Issue"]},
        ensure_ascii=False,
    )
    python = ROOT / ".venv" / "bin" / "python"
    lines = [
        "# Generated by sandbox/bootstrap.py. Do not commit; contains credentials.",
        "",
    ]
    for key in MODEL_KEYS:
        lines.append(f"{key}={dotenv_value(base[key])}")
    for key in INTERNAL_KEYS:
        lines.append(f"{key}={dotenv_value(base.get(key, ''))}")
    lines.extend(
        [
            "",
            f"PROJECTS_FILE={PROJECTS_FILE}",
            f"RUNS_ROOT={RUNS}",
            f"TEMPLATES_DIR={TEMPLATES}",
            f"JIRA_MCP_PYTHON={python}",
            f"JIRA_MCP_SERVER={SANDBOX / 'fake_jira' / 'server.py'}",
            f"JIRA_MCP_ENV_FILE={ENV_FILE}",
            f"JIRA_MCP_ALLOWED_ROOT={FAKE_JIRA / 'attachments'}",
            f"FAKE_JIRA_STATE_DIR={FAKE_JIRA}",
            f"JIRA_TRANSITION_ALLOWLIST='{allowlist}'",
            "JIRA_TRANSITION_NAME=Resolve Issue",
            "CHAT_ENABLED=0",
            "SEMPLE_ENABLED=0",
            "PHOENIX_COLLECTOR_ENDPOINT=",
            "",
        ]
    )
    ENV_FILE.write_text("\n".join(lines), encoding="utf-8")
    ENV_FILE.chmod(0o600)
    say(f"wrote {ENV_FILE.name} (600, credentials copied from .env)")


def write_web_env(force: bool) -> None:
    if WEB_ENV.exists() and not force:
        say(f"keeping {WEB_ENV.relative_to(ROOT)}")
        return
    WEB_ENV.parent.mkdir(parents=True, exist_ok=True)
    WEB_ENV.write_text(
        "VITE_API_PROXY_TARGET=http://127.0.0.1:8788\n"
        "VITE_JIRA_BASE_URL=http://127.0.0.1:8788\n",
        encoding="utf-8",
    )
    say(f"wrote {WEB_ENV.relative_to(ROOT)}")


def write_templates(force: bool) -> None:
    if TEMPLATES.exists() and not force:
        say(f"keeping {TEMPLATES}")
        return
    if TEMPLATES.exists():
        shutil.rmtree(TEMPLATES)
    TEMPLATES.mkdir(parents=True, exist_ok=True)
    for name in ("agents.yaml", "routing-policy.yaml", "security.yaml"):
        shutil.copyfile(ROOT / "templates" / name, TEMPLATES / name)
    for name in ("standard.yaml", "sandbox-self.yaml"):
        shutil.copyfile(SANDBOX / "templates" / name, TEMPLATES / name)
    say(f"templates ready: {TEMPLATES}")


def reset() -> None:
    for path in (STATE, RUNS):
        if path.exists():
            shutil.rmtree(path)
    for path in (ENV_FILE, PROJECTS_FILE, WEB_ENV):
        path.unlink(missing_ok=True)
    say("removed sandbox state and generated configs")


def validate() -> None:
    from app.config.loader import load_registry
    from app.routing.resolver import load_policy, load_templates

    registry = load_registry(PROJECTS_FILE)
    load_templates(TEMPLATES)
    load_policy(TEMPLATES / "routing-policy.yaml")
    say(
        "projects and templates validate ("
        + ", ".join(sorted(registry.projects))
        + ")"
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Prepare the local JMC sandbox")
    parser.add_argument(
        "--force",
        action="store_true",
        help="regenerate configs, templates, the demo repo, and the JMC_SELF snapshot",
    )
    parser.add_argument(
        "--reset",
        action="store_true",
        help="remove all sandbox runtime state and rebuild from scratch",
    )
    args = parser.parse_args(argv)
    force = args.force or args.reset
    if args.reset:
        reset()

    STATE.mkdir(parents=True, exist_ok=True)
    WORKSPACES.mkdir(parents=True, exist_ok=True)
    JMC_WORKSPACES.mkdir(parents=True, exist_ok=True)
    FAKE_JIRA.mkdir(parents=True, exist_ok=True)
    (FAKE_JIRA / "attachments").mkdir(parents=True, exist_ok=True)
    RUNS.mkdir(parents=True, exist_ok=True)

    prepare_demo_repo(force)
    prepare_jmc_self(force)
    write_projects(force)
    write_env(force)
    write_web_env(force)
    write_templates(force)
    validate()
    say("sandbox ready; start it with: ./dev.sh sandbox")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
