"""Extract the dev-stage brief from an approved plan.

The plan artifact serves human approval and therefore carries build
commands, acceptance cases, and manual verification steps.  The dev agent
must not see those: the test stage owns build and verification, and an
agent that cannot run MSBuild will otherwise spend its budget probing for
a compiler.  This module keeps the implementation sections and drops the
verification-oriented sections together with their bodies.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

_HEADING = re.compile(r"^(#{1,6})\s+(.*?)\s*#?\s*$")

# Headings that describe verification rather than implementation.  Both
# English and Chinese are matched because plans follow the ticket language.
_VERIFICATION_HEADING = re.compile(
    r"\b(build|compile|msbuild|dotnet|test|tests|testing|acceptance|"
    r"verify|verification|validate|validation|checklist|manual|smoke|qa)\b"
    r"|构建|编译|测试|验收|验证|自测|检查清单|质量保证|手工|手动|冒烟",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class DevBrief:
    """Implementation-only view of a plan."""

    text: str
    dropped_sections: tuple[str, ...] = ()


def _is_verification_heading(title: str) -> bool:
    return bool(_VERIFICATION_HEADING.search(title))


def render_dev_brief(plan_text: str) -> DevBrief:
    """Return the implementation-only portion of ``plan_text``.

    Markdown headings are treated as section boundaries.  A heading whose
    title describes build/test/acceptance content is dropped with its body;
    nested headings inherit the drop from their parent so a verification
    subsection cannot leak back into the brief.  Content before the first
    heading is always kept.
    """
    lines = plan_text.splitlines()
    headings = [
        (index, len(match.group(1)), match.group(2))
        for index, line in enumerate(lines)
        if (match := _HEADING.match(line))
    ]
    if not headings:
        return DevBrief(text=plan_text.strip())

    kept: list[str] = []
    dropped: list[str] = []
    stack: list[tuple[int, bool]] = []

    if headings[0][0] > 0:
        kept.extend(lines[: headings[0][0]])

    for position, (index, level, title) in enumerate(headings):
        while stack and stack[-1][0] >= level:
            stack.pop()
        inherited_drop = stack[-1][1] if stack else False
        is_dropped = inherited_drop or _is_verification_heading(title)
        stack.append((level, is_dropped))
        if is_dropped:
            if not inherited_drop:
                dropped.append(title)
            continue
        end = headings[position + 1][0] if position + 1 < len(headings) else len(lines)
        kept.extend(lines[index:end])

    return DevBrief(text="\n".join(kept).strip(), dropped_sections=tuple(dropped))
