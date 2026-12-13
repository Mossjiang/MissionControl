from __future__ import annotations

from enum import Enum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class Runtime(str, Enum):
    windows = "windows"
    wsl = "wsl"


class CheckConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1)
    command: str = Field(min_length=1)
    cwd: str | None = None
    required: bool = True
    timeout_sec: int = Field(default=600, gt=0)
    requires: list[str] = Field(default_factory=list)


class ScreenshotConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool = False
    capture: str = "playwright"
    pages: list[str] = Field(default_factory=list)


class ComponentConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str = Field(min_length=1)
    source_path: str | None = None
    runtime: Runtime
    build: list[CheckConfig] = Field(default_factory=list)
    tests: list[CheckConfig] = Field(default_factory=list)
    depends_on: list[str] = Field(default_factory=list)
    screenshots: ScreenshotConfig | None = None

    @model_validator(mode="after")
    def validate_checks(self) -> ComponentConfig:
        names = [check.name for check in self.build + self.tests]
        if len(names) != len(set(names)):
            raise ValueError(f"component {self.path}: check names must be unique")
        return self


class BootstrapConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: Literal["git-init-from-directory", "file-sync"]
    source: str | None = None
    baseline_repo: str | None = None
    exclude: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_source(self) -> BootstrapConfig:
        if self.type == "git-init-from-directory" and not self.source:
            raise ValueError("git-init-from-directory requires source")
        return self


class WorkspaceBootstrapConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: Literal["file-sync"]
    exclude: list[str] = Field(default_factory=list)


class TestMatrixConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mode: Literal["affected", "all"] = "affected"
    fallback: Literal["all"] = "all"
    include_dependents: bool = False


class CodeSearchConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool = True
    top_k: int = Field(default=10, ge=1, le=50)
    max_snippet_lines: int = Field(default=30, ge=5, le=200)
    max_chars: int = Field(default=12000, ge=1000, le=50000)
    timeout_sec: int = Field(default=20, ge=1, le=120)
    # Optional extra queries. {ticket} and {summary} are substituted.
    queries: list[str] = Field(default_factory=list)
    # Semble indexes a source-only mirror on the local filesystem instead of
    # stat-ing /mnt/d on every call.
    mirror: bool = True
    mirror_extensions: list[str] = Field(
        default_factory=lambda: [
            ".cs",
            ".cshtml",
            ".py",
            ".java",
            ".go",
            ".rs",
            ".ts",
            ".tsx",
            ".js",
            ".jsx",
            ".vue",
            ".rb",
            ".php",
        ]
    )
    mirror_exclude_dirs: list[str] = Field(
        default_factory=lambda: [
            ".git",
            ".nuget",
            "packages",
            "node_modules",
            "bin",
            "obj",
            "dist",
            "build",
            ".vs",
            "TestResults",
            "Scripts",
            "App_Data",
            "App_Log",
        ]
    )


class ProjectConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    jira_projects: list[str] = Field(min_length=1)
    repo_path: str = Field(min_length=1)
    vcs: Literal["git", "multi-repo", "directory"]
    bootstrap: BootstrapConfig | None = None
    workspace_root: str = Field(min_length=1)
    workspace_bootstrap: WorkspaceBootstrapConfig | None = None
    final_submit: str = "manual"
    toolchain: dict[str, str] = Field(default_factory=dict)
    components: dict[str, ComponentConfig] = Field(min_length=1)
    test_matrix: TestMatrixConfig = Field(default_factory=TestMatrixConfig)
    code_search: CodeSearchConfig = Field(default_factory=CodeSearchConfig)
    sensitive_labels: list[str] = Field(default_factory=lambda: ["security", "internal-only"])
    default_template: str = "standard"
    agents: list[str] = Field(default_factory=lambda: ["claude-code", "dsh"])

    @model_validator(mode="after")
    def validate_components(self) -> ProjectConfig:
        if len(self.jira_projects) != len(set(self.jira_projects)):
            raise ValueError("jira_projects must be unique")

        for name, component in self.components.items():
            for dependency in component.depends_on:
                if dependency not in self.components:
                    raise ValueError(
                        f"component {name}: unknown dependency {dependency!r}"
                    )

        if self.vcs == "multi-repo":
            missing = [
                name
                for name, component in self.components.items()
                if not component.source_path
            ]
            if missing:
                raise ValueError(
                    "multi-repo components require source_path: " + ", ".join(missing)
                )

        self.topological_order()
        return self

    def topological_order(self) -> list[str]:
        """Return component names in dependency order; raise on cycles."""
        state: dict[str, int] = {name: 0 for name in self.components}
        order: list[str] = []

        def visit(name: str, stack: list[str]) -> None:
            if state[name] == 1:
                cycle = " -> ".join([*stack, name])
                raise ValueError(f"dependency cycle: {cycle}")
            if state[name] == 2:
                return
            state[name] = 1
            for dependency in self.components[name].depends_on:
                visit(dependency, [*stack, name])
            state[name] = 2
            order.append(name)

        for name in self.components:
            visit(name, [])
        return order
