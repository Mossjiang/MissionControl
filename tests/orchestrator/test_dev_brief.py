from app.orchestrator.dev_brief import render_dev_brief


def test_dev_brief_keeps_implementation_and_drops_build_acceptance() -> None:
    plan = """# DEMO-1 Export list to Excel

## Objective and scope

Export the filtered list to Excel.

## Files to change

- src/Export.cs
- web/List.cshtml

## Required changes

### src/Export.cs

Add an export action that reuses the list query.

## Constraints

Do not change permission checks.

## Build and acceptance

Run `msbuild Demo.csproj /p:Configuration=Debug`.

1. Export with a filter returns only matching rows.
2. The file starts with a UTF-8 BOM.
3. Manual check: open the file in Excel.
"""

    brief = render_dev_brief(plan)

    assert "Export the filtered list to Excel." in brief.text
    assert "src/Export.cs" in brief.text
    assert "Add an export action that reuses the list query." in brief.text
    assert "Do not change permission checks." in brief.text
    assert brief.dropped_sections == ("Build and acceptance",)
    assert "msbuild" not in brief.text
    assert "Build and acceptance" not in brief.text
    assert "UTF-8 BOM" not in brief.text
    assert "Manual check" not in brief.text


def test_dev_brief_drops_chinese_verification_sections() -> None:
    plan = """# ERPB-000 收料通知单序时簿导出

## 1. 目标与范围

导出序时簿数据。

## 4. 改动文件清单

- Controllers/ReceiveController.cs

## 6. 验证 / 验收标准

运行 msbuild Web.csproj /p:Configuration=Debug。

1. 空结果导出表头正常。
2. 手动验证：Excel 打开无乱码。

## 7. 风险与注意事项

只读导出，不改变现有权限。
"""

    brief = render_dev_brief(plan)

    assert "导出序时簿数据。" in brief.text
    assert "Controllers/ReceiveController.cs" in brief.text
    assert "只读导出，不改变现有权限。" in brief.text
    assert "msbuild" not in brief.text
    assert "验证 / 验收标准" not in brief.text
    assert "手动验证" not in brief.text


def test_dev_brief_drops_verification_subsection_under_kept_section() -> None:
    plan = """## Required changes

Add the export action.

### Build command

Run msbuild after editing.

### Notes

Keep the diff small.
"""

    brief = render_dev_brief(plan)

    assert "Add the export action." in brief.text
    assert "Keep the diff small." in brief.text
    assert "Build command" not in brief.text
    assert "msbuild" not in brief.text


def test_dev_brief_keeps_plan_without_sections() -> None:
    brief = render_dev_brief("# Plan\n\nImplement it.\n")

    assert brief.text == "# Plan\n\nImplement it."
    assert brief.dropped_sections == ()


def test_dev_brief_with_only_verification_sections_is_empty() -> None:
    brief = render_dev_brief(
        "## Build and acceptance\n\nRun msbuild and the acceptance cases.\n"
    )

    assert brief.text == ""
    assert brief.dropped_sections == ("Build and acceptance",)
