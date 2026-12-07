# Jira Mission Control

[English](README.md)

把 Jira 工单变成一条可见、可控、可追溯的交付流程：读取工单 → 生成计划 → 人工确认 → 开发 → 测试 → 回写 Jira。

它是本地单用户工具，不替代 Jira，也不自动合并、发布或提交代码。它负责把 agent 的工作串起来，并把每一步的证据留在本地。

## 它解决什么问题

- 不用再手工把 Jira 描述复制给 agent，再手工把结果贴回 Jira。
- 每一步都有记录：用了哪个模板、哪个模型、哪个 workspace、哪次 commit、哪次测试失败。
- 人始终在关键节点上：计划要批准，失败要决定重试还是终止。
- 失败或重试不会污染下游，每次尝试都从干净的基线开始。

## 工作方式

1. 在 **Sessions** 新建 session，填入 Jira 工单号。
2. 后台读取工单、按项目模板选择 agent 和模型，生成计划。
3. 计划完成后，session 里出现审批卡，由你批准或拒绝。
4. 批准后进入 dev，再进入 test；失败会停在 retry gate。
5. 测试通过后回写 Jira：评论、状态流转，必要时附截图。
6. **Board** 是只读看板；**Run detail** 是证据页，不放操作按钮。

## 架构

- `app/`：FastAPI + LangGraph 状态机，SQLite WAL 存事件和 checkpoint，SSE 推送实时状态。
- `mcp/`：独立的 Jira 6.0.5 MCP server，通过 stdio 提供查询、评论、transition、附件能力。
- `web/`：React + Vite，Board / Sessions / RunDetail / Knowledge / Evaluation。
- 每次 attempt 使用独立 workspace；上游失败或重试不会继承脏状态。

## 主要能力

- **任务模板与模型路由**：`security` / `standard` 模板按阶段选择 agent 和模型；安全工单强制使用内部模型，失败时阻塞而不是回退外部。
- **隔离执行**：每次 attempt 使用独立 workspace；支持 git worktree、SVN 快照、multi-repo file-sync。
- **组件测试矩阵**：按改动文件选择要构建/测试的组件，支持依赖关系和 Windows/WSL 双 runtime。
- **Board**：Inbox / Planned / In Progress / Testing / Done / Blocked。
- **RunDetail 执行图**：从真实事件生成 Mermaid 流程图，展示 plan、gate、dev、test、retry、Jira 的实际路径；历史 run 缺少 gate 事件时会标注 `inferred`。
- **Prompt 证据**：保存每次 plan/dev attempt 实际发送的提示词、sha256 和重试 diff；Phoenix 只记录哈希，不保存正文。
- **Knowledge**：复盘生成候选知识，人工接受后才进入后续计划检索。
- **Evaluation**：汇总每次 run 的尝试、返工、人工闸门、成本和外部调用，只提供证据，不自动调参。
- **Sessions 对话**：围绕当前 run 提问；对话使用配置的 dsh 模型，只读沙箱，不修改代码或 Jira。
- **截图证据**：组件启用 screenshots 后，测试通过时抓图并附加到 Jira。

## 快速开始

要求：

- Python 3.12
- [uv](https://docs.astral.sh/uv/)
- Node.js 20.19+ / 22.12+（前端，Vite 7 要求）
- 可访问的 Jira 6.0.5
- 可选：Claude Code / dsh（按模板实际使用）

```bash
uv sync

cp projects.example.yaml projects.yaml   # 改成你的仓库路径和 Jira 项目键
cp .env.example .env                     # 填 Jira 账号密码等
cp web/.env.example web/.env             # 前端 Jira 地址

uv run uvicorn app.main:app --port 8787

npm --prefix web install
npm --prefix web run dev
```

打开 http://localhost:5173。

`projects.yaml` 和 `.env` 都已被 gitignore，不会提交。

## Jira MCP

Jira 6.0.5 使用账号密码认证，没有 API Token。MCP server 在：

```text
mcp/jira_6_0_5_mcp/
```

如果 Jira 只能从 Windows 访问（例如 WSL 里访问不了），就把 `JIRA_MCP_PYTHON` 指向 Windows 上的 Python，让后端通过这个 Python 启动 stdio MCP server。配置项见 `.env.example`。

Transition 默认全部拒绝。需要执行状态流转时，显式配置：

```bash
JIRA_TRANSITION_ALLOWLIST={"DEMO": ["Resolve Issue"]}
```

## 常用配置

| 变量 | 作用 |
|---|---|
| `JIRA_BASE_URL` | Jira 地址 |
| `JIRA_USER` / `JIRA_PASSWORD` | Jira 登录账号 |
| `PROJECTS_FILE` | 项目注册表路径，默认 `projects.yaml` |
| `JIRA_MCP_PYTHON` | 启动 Jira MCP server 的 Python |
| `JIRA_MCP_ENV_FILE` | MCP server 读取的 env 文件 |
| `JIRA_TRANSITION_NAME` | 测试通过后执行的 transition |
| `JIRA_TRANSITION_ALLOWLIST` | 项目级 transition 白名单，空 = 全部拒绝 |
| `RUNS_ROOT` | 事件、checkpoint、产物的根目录 |

项目注册表的最小结构：

- `jira_projects`：Jira 项目键
- `repo_path` / `workspace_root`：代码和 workspace 路径
- `components`：组件、runtime、build、tests
- `sensitive_labels`：触发安全模板的标签

完整示例见 `projects.example.yaml`。

## 安全边界

- 安全工单使用 `security` 模板，orchestrator 和所有阶段都必须是内部模型。
- 安全 run 不允许回退外部模型；模型不可用时阻塞。
- 工具不会执行 `svn commit`、merge、push 或 deploy。
- 工具只输出 commit / patch，最终提交由人 review 后手动完成。
- 密钥只从 env / 本地凭据读取，不写日志、不写 trace、不进入 Git。
- 不在仓库中提交 `.env`、`jira.env`、SQLite、日志、agent 报告或截图。

## 测试

```bash
uv run pytest
npm --prefix web run test
npm --prefix web run build
```

注意：`test` 阶段执行的是项目配置里的 build/test matrix。某些项目目前只配置了 build gate，这意味着“测试通过”只代表构建通过，不代表功能测试通过。具体以 `projects.yaml` 和测试报告为准。

## 目录

```text
app/            FastAPI、LangGraph、执行器、Jira 适配
mcp/            Jira 6.0.5 MCP server
web/            React + Vite 前端
templates/      任务模板和路由策略
tests/          单元测试和集成测试
projects.example.yaml
```

## 当前限制

- 本地单用户，不做多租户和权限系统。
- Jira 版本按 6.0.5 验证。
- 知识只建议、不自动改写；评估只给证据，不自动调参。
- 不是“全自动交付”：关键节点仍需要人批准和判断。
