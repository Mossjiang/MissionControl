# jira-6.0.5-mcp

Jira 6.0.5 的 MCP server（stdio），供编排器 / agent 读取工单、写评论、执行状态流转、上传截图与附件。

## Tools

| Tool | Purpose |
|---|---|
| `get_server_info` | Jira 版本 / build / server title |
| `search_issues(jql, max_results)` | JQL 搜索 |
| `get_issue(issue_key, include_comments)` | 工单详情 + 最近 10 条评论 + 附件列表 |
| `add_comment(issue_key, body)` | 写 wiki markup 评论 |
| `get_transitions(issue_key)` | 列出可用 workflow transition |
| `transition_issue(issue_key, transition_name)` | 执行 transition（必须配置项目白名单） |
| `upload_attachment(issue_key, file_path, filename?)` | 上传单个本地文件 |
| `upload_attachments(issue_key, file_paths)` | 批量上传，逐文件返回错误 |
| `upload_attachment_base64(issue_key, filename, content_base64)` | 上传内存中的图片/文件 |
| `attach_screenshots(issue_key, file_paths, caption)` | 上传截图并自动写 `!filename!` 图片评论 |

## 配置

复制 `.env.example` 为本地 `jira.env`（Jira 6.0.5 没有 API Token，使用账号密码）：

```bash
JIRA_BASE_URL=https://jira.example.com
JIRA_USER=...
JIRA_PASSWORD=...
```

附件安全配置（强烈建议显式设置）：

```bash
# 允许上传的文件根目录，冒号分隔
JIRA_MCP_ALLOWED_ROOTS=/path/to/worktrees:/path/to/artifacts
JIRA_MCP_MAX_ATTACHMENT_MB=10
JIRA_MCP_ALLOWED_EXTENSIONS=.png,.jpg,.jpeg,.gif,.webp,.pdf,.txt,.log,.json,.md

# transition 执行白名单；留空 = 全部拒绝
JIRA_MCP_TRANSITION_ALLOWLIST={"DEMO": ["开始进行", "解决问题", "关闭问题"]}
```

启动（stdio）：

```bash
python server.py --env-file /path/to/jira.env --allowed-root /path/to/artifacts
```

Claude Code / 其他 MCP 客户端配置示例：

```json
{
  "mcpServers": {
    "jira-6.0.5": {
      "command": "python",
      "args": [
        "/path/to/agentdemo/mcp/jira_6_0_5_mcp/server.py",
        "--env-file", "/path/to/agentdemo/jira.env",
        "--allowed-root", "/path/to/artifacts"
      ],
      "env": {
        "JIRA_MCP_TRANSITION_ALLOWLIST": "{\"DEMO\": [\"开始进行\", \"解决问题\", \"关闭问题\"]}"
      }
    }
  }
}
```

## Test 阶段截图证据

约定：

1. test attempt 把前端截图写到 `runs_wt/<run>/artifacts/<attempt>/screenshots/*.png`（artifacts 目录本身是 manifest 的一部分）。
2. test attempt 验收后，由**编排器**（不是 worker）调用 `attach_screenshots(issue_key, paths, caption)`。
3. 工具上传文件并自动写评论：
   - 图片：`!filename.png!`（Jira wiki markup 直接嵌入）
   - 非图片：`[^filename.log]`（链接）
4. Jira 凭据只存在于编排器 / MCP server，worker 不直接持有。

示例：

```python
attach_screenshots(
    "DEMO-102",
    ["/path/to/artifacts/a4/screenshots/checkout.png"],
    caption="Frontend adjustment evidence — checkout flow",
)
```

## 安全

- 附件路径必须位于 `JIRA_MCP_ALLOWED_ROOTS` 内；扩展名白名单；默认 10 MB 上限。
- Jira 6.0.5 的附件 XSRF 头是旧拼写 `X-Atlassian-Token: nocheck`（见 JRASERVER-34749）；server 先发 `nocheck`，失败再回退 `no-check`。
- transition 执行默认**全部拒绝**；必须在 `JIRA_MCP_TRANSITION_ALLOWLIST` 中按项目显式开启。
- 密码只从 env file / 环境变量读取，不写日志、不回传。
- 附件推荐只上传截图、测试报告、日志；不要上传源码归档或含敏感数据的文件。

## 验证

单元测试（本地 mock Jira，不触碰真实工单）：

```bash
python tests/test_service.py
```

只读真实 smoke（需要 `langchain-mcp-adapters`，建议用 spike 03 的 venv）：

```bash
python smoke_client.py
```

已验证（2026-12-04）：

- 15 个单元测试全过：search / get / comment / transitions / 白名单 / 附件路径逃逸 / 扩展名 / 多文件 / 截图评论
- 真实只读 smoke：`server_info` 6.0.5；`search_issues` 返回示例工单；`get_transitions` 返回可用 transition
- 真实附件 + 截图证据 PASS：上传成功，并生成带 `!filename!` 的截图评论
- 真实 transition PASS：`开始进行` → `进行中`
- Jira 6.0.5 附件 XSRF 头：`nocheck` 优先，`no-check` 回退
