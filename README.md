# TestPilot

TestPilot 将订单业务需求转成可执行测试。它能追踪用例与需求条款的对应关系，识别 UI 改版引发的定位器失效，并在独立浏览器上下文中验证修复后创建 GitHub 草稿 PR。

## 运行

需要 Python 3.12 和 uv。Linux CI 安装 Chromium 时使用 `--with-deps`。

```bash
uv sync --locked
uv run --locked playwright install chromium
uv run --locked testpilot run examples/order.json --variant renamed
```

命令输出 JSON 并打印运行 ID。检查点、用例脚本、pytest 输出与浏览器证据保存在 `.testpilot/runs/<run-id>/`。带 `--review` 的运行先返回 `awaiting_review`，可以使用另一个终端恢复。

```bash
uv run --locked testpilot plan examples/order.json
uv run --locked testpilot run examples/order.json --review --variant renamed
uv run --locked testpilot resume <run-id> approve
uv run --locked testpilot ui renamed --out .testpilot/replay --manifest examples/locators.json
```

`resume … reject` 结束本次运行。CLI 退出码 `0` 表示命令执行成功或正在等待审阅，`1` 表示测试失败，`2` 表示输入或操作错误。直接运行生成 UI pytest 时，使用 `TESTPILOT_VARIANT` 指定 UI 版本，使用 `TESTPILOT_LOCATORS` 指定定位清单。生成脚本默认关闭自愈，适合验证修改后的清单。

## 工作流

```mermaid
flowchart LR
    req["需求解析"] --> design["测试点设计"]
    design --> cases["生成用例"]
    cases --> review{"人工审阅（可选）"}
    review -->|批准| script["生成 pytest / Playwright"]
    review -->|拒绝| stop["结束"]
    script --> run["执行与归因"]
    run -->|旧定位器失效| heal["DOM、ARIA、截图匹配"]
    heal --> verify["新上下文复验 API、UI、服务端状态"]
    verify -->|通过| proposal["定位清单差异"]
    proposal -->|启用发布| pr["GitHub 草稿 PR"]
```

- 默认使用类型化 JSON。设置 `TESTPILOT_MODEL_BASE_URL`、`TESTPILOT_MODEL_NAME` 和服务需要的 `TESTPILOT_MODEL_API_KEY` 后，可以直接输入 [自然语言需求](examples/order.md)。接口采用 Chat Completions JSON object，选用支持图像输入的模型时，候选排序可附加视觉建议。模型结果经过 schema 校验。
- 缺失定位器才会启动搜索。在高置信度、足够分差和业务复验同时成立时，才生成修复。HTTP 503 在全新上下文复验一次。证据不足时输出 `unknown`。
- MCP 以 stdio 暴露 `plan_order_tests` 和 `replay_order_ui`。在项目目录运行 `uv run --locked testpilot-mcp`。MCP 回放返回留存证据的路径。

详细定义和验收矩阵见 [需求与技术设计](docs/REQUIREMENTS.md)。

## 发布修复 PR

本地先得到 `repair.json`，用已登录的 gh 或进程环境中的 `GH_TOKEN` 执行发布。GitHub API 需要目标仓库的 Contents 和 Pull requests 写权限。

```bash
uv run --locked testpilot publish .testpilot/replay/repair.json \
  --repo OWNER/REPO --base main
```

发布器会重新启动 Chromium，复现并检查提案，核对远端清单，创建单文件草稿 PR。重复发布同一提案返回已有 PR。GitHub Actions 的 `Replay and propose locator repair` 支持手动调度，勾选 `publish` 时使用仓库 secret `TESTPILOT_PR_TOKEN`。草稿合并由仓库维护者决定。

## 实测结果

公开数据来自仓库内的订单规则样例。手写基线有 5 个用例，生成套件有 12 个用例。两者对同一份源码分别运行，变异分母均为 57。 [实验报告](benchmarks/REPORT.md)

| 指标 | 手写 | 生成 |
|---|---:|---:|
| 语句覆盖 | 11/12 | 12/12 |
| 分支覆盖 | 7/8 | 8/8 |
| mutmut 杀死变异 | 43/57（75.44%） | 57/57（100%） |

- Chromium 回放 10/10 符合预设标签。3 个可修复改版全部复验通过，7 个负例无误修。
- AgentBench-Lite 对真实 TestPilot 图执行 4 个任务，全部通过。移除生成用例的负对照被状态评分拒绝。

```bash
uv run --locked pytest -q --timeout=60
uv run --locked python benchmarks/ui_matrix.py --out .testpilot/ui
uv run --locked python benchmarks/quality.py --out .testpilot/quality
uv run --with-editable ../agentbench-lite python integration/run_agentbench.py --out .testpilot/agentbench
```

最后一条命令需要项目 1 的本地源码，适配器通过其公开的 `BaseAgentAdapter` 与 `EvaluationScheduler` 接口运行。独立的 TestPilot CLI、MCP 和 CI 无需安装 AgentBench-Lite。
