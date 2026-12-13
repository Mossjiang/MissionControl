# Jira Mission Control 本地沙箱

这个目录提供一套隔离的本地环境，用来改进 Jira Mission Control 本身：编排、门禁、事件、前端、prompt 和成本策略。它使用 fake Jira，不会读写真实 Jira；所有 run 状态都在 `runs-sandbox/` 和 `sandbox/.state/` 下。

## 两个目标项目

| 项目 | 工单前缀 | 目标仓库 | 用途 |
|---|---|---|---|
| `DEMO_SANDBOX` | `DEMO-*` | `sandbox/.state/demo-repo`（迷你 Python 仓库） | 快速验证 plan→gate→dev→test→jira_sync 链路 |
| `JMC_SELF` | `SELF-*` | `sandbox/.state/jmc-self`（当前工作区的独立快照） | 真正优化 JMC 自身，跑后端 pytest + 前端 build/test |

## 组成

```text
浏览器 :5175
  → Vite（mode=sandbox，/api 代理到 :8788）
  → FastAPI :8788（projects.sandbox.yaml，runs-sandbox/）
  → fake Jira MCP（sandbox/fake_jira/server.py，JSON 状态）
  → Claude Code（真实模型，按模板收紧预算）
  → demo repo / JMC_SELF worktree（每次 run 从 baseline commit 创建）
  → 后端 pytest + 前端 npm build/test
  → 写回 fake Jira 的 comment/transition
```

- **fake Jira**：实现真实 MCP server 的工具面（`get_issue`、`search_issues`、`add_comment`、`get_transitions`、`transition_issue`、`attach_screenshots` 等），所有写操作记录在 `sandbox/.state/fake_jira/writes.jsonl`。
- **demo 仓库**：Python 小仓库，基线 `RETRY_LIMIT = 0`，测试期望 `3`；dev 阶段修复后 test 通过。不需要 .NET/Windows 工具链。
- **JMC_SELF**：bootstrap 把当前工作区复制到 `sandbox/.state/jmc-self` 并做一次 baseline commit。它不包含 `.git`、`node_modules`、`.venv`、`runs*`、`sandbox/`、本地配置或凭据。
- **真实 agent**：plan/dev 使用 `.env` 里的 `ANTHROPIC_*` 凭据和模型。

## 命令

```bash
./dev.sh sandbox          # 启动 backend :8788 + web :5175
./dev.sh sandbox-status
./dev.sh sandbox-restart
./dev.sh sandbox-stop

./dev.sh sandbox-check    # 免费 preflight，不调用模型
./dev.sh sandbox-smoke    # 真实模型端到端跑一张工单（会花钱）
./dev.sh sandbox-reset    # 清空沙箱状态并重新生成
```

第一次 `sandbox` 会自动运行 `sandbox/bootstrap.py`。打开 http://127.0.0.1:5175，新建 session：

- `DEMO-101`：默认 `standard` 模板，跑迷你仓库；
- `SELF-104`：选择 `sandbox-self` 模板，跑 JMC 自身的前端优化任务。

命令行 smoke：

```bash
# 迷你仓库
./dev.sh sandbox-smoke --ticket DEMO-101

# JMC 自身，使用更宽松的 sandbox-self 模板
./dev.sh sandbox-smoke --ticket SELF-104 --template sandbox-self
```

## 工单

种子工单位于 `sandbox/fake_jira/issues.json`。当前包含：

- `DEMO-101` / `DEMO-102`：迷你仓库回归/重放。
- `DEMO-103`：带 `security` 标签，走 `security` 模板；没有 `INTERNAL_*` 凭据时应 fail closed。
- `DEMO-104`：前端优化任务，但 demo repo 没有前端，只会在 plan 中标注 blocked。
- `SELF-104`：同一张前端优化任务，映射到 `JMC_SELF`，有真实前端。

新增工单只需在 `issues.json` 中追加条目。fake Jira 会把种子里**尚未存在**的工单合并进 `state.json`，不会覆盖已有评论/状态；已有 `state.json` 无需删除。若想彻底重置评论/状态，运行 `./dev.sh sandbox-reset`。

`SELF-*` 的 transition allowlist 已在 `.env.sandbox` 中配置为 `Resolve Issue`；新增其他前缀时需要同时改 `projects.sandbox.yaml` 和 `.env.sandbox`，并重启 backend。

## JMC_SELF 的测试矩阵

`projects.sandbox.yaml` 中 `JMC_SELF` 有两个组件：

- `backend`：`path: "."`，运行 `<项目 venv>/bin/python -m pytest -q`；
- `frontend`：`path: web`，build 运行 `npm run build`（`tsc --noEmit && vite build`），test 运行 `npm run test`（`vitest run`）。

测试阶段在 dev commit 的新 worktree 中执行；worktree 不含 `node_modules`，所以前端命令会先执行：

```bash
test -d node_modules || cp -al <live-web>/node_modules node_modules
```

即用硬链接复用当前仓库的 `web/node_modules`，避免每次 `npm install`。如果当前仓库没有 `web/node_modules`，先执行 `npm --prefix web install`。

## 生成物

以下路径都由 bootstrap 生成并已 gitignore：

- `projects.sandbox.yaml`：沙箱项目注册表（`DEMO_SANDBOX` + `JMC_SELF`，绝对路径）。
- `.env.sandbox`：沙箱后端环境变量；只复制模型凭据，不复制 `JIRA_*`，权限 600。
- `web/.env.sandbox`：Vite 代理目标。
- `sandbox/.state/`：demo 仓库、JMC_SELF 快照、templates、fake Jira 状态、worktrees、dev.sh pid/log。
- `runs-sandbox/`：沙箱 run 证据。

`JMC_SELF` 是**当前工作区的快照**，不会自动把 agent 的修改合并回 live 仓库。run 完成后，从 `runs-sandbox/<run>/artifacts/dev-*/manifest.json` 取 `result_commit`，然后：

```bash
git -C sandbox/.state/jmc-self show <result_commit>
# 需要时把提交 cherry-pick 回 live 仓库
```

重新生成快照（会丢弃 `sandbox/.state/jmc-self` 里的手工改动）：

```bash
.venv/bin/python sandbox/bootstrap.py --force
```

## 成本

`sandbox-smoke` 和 UI 里的每次 plan/dev 都会调用真实模型。模板决定 per-attempt 上限：

- `sandbox/templates/standard.yaml`（默认，迷你仓库）：plan `max_tool_calls=15` / `$0.40`，dev `25` / `$0.80`。本机一次 `DEMO-101` 实测约 `$0.49`。
- `sandbox/templates/sandbox-self.yaml`（JMC_SELF）：plan `max_tool_calls=50` / `$1.50`，dev `70` / `$2.50`。JMC 代码库更大，实际成本取决于探索量；达到上限会打开 limit gate，而不是静默重试。

修改模板后运行 `bootstrap.py --force` 同步到 `sandbox/.state/templates/`。

## 安全边界

- 沙箱不会设置 `JIRA_BASE_URL`、`JIRA_USER`、`JIRA_PASSWORD`；唯一 Jira 后端是 fake Jira。
- `.env.sandbox`、`projects.sandbox.yaml`、`runs-sandbox/`、`sandbox/.state/` 都不入库。
- `DEMO-103` 用于验证 security 路由；缺内部凭据时应失败关闭，这本身是预期行为。
- `JMC_SELF` 快照不包含 `.env`、`projects.yaml`、`sandbox/`、`runs*`、`.venv`、`node_modules` 或本地绝对配置；只包含产品代码和测试。
