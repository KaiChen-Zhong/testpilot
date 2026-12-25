# TestPilot

TestPilot 是一个面向 **AI for QA** 场景的智能测试生成与 UI 自动化自愈系统：

1. **Tree-sitter AST + LangGraph 反思闭环**：解析任意 Python 业务或开源模块 AST，经状态机驱动测试点设计、人工审阅、代码生成、隔离覆盖率执行（`coverage.py --branch`）与多轮条件回环反思，并由静态 AST **反断言弱化守卫**防止测试作弊（删断言、`skip/xfail`、篡改规格测试）。
2. **持久化绿建基线 + 多策略 UI 自愈**：绿建阶段将多类控件（输入框、下拉框、按钮）的 DOM/ARIA/截图指纹持久化至 SQLite；发版定位失效时支持 `testid / label / placeholder / role+name / css` 多策略候选重定位与可选 VLM 视觉重排，仅在全新 Chromium 上下文完成 **HTTP 响应 + 页面 DOM + 后端真实数据状态** 端到端复验后，产出单文件修复提案并自动提交 GitHub 草稿 PR。
3. **准生产控制面与工具生态**：内置 FastAPI 控制面与 Web 审阅/证据看板、加固 Docker 配置、4 工具 MCP stdio 服务，并已接入 [AgentBench-Lite](integration/run_agentbench.py) 完成“用评测 Harness 反向评测测试 Agent”闭环。

## 架构总览

```mermaid
flowchart LR
    subgraph CodeFlow["代码测试 Multi-Agent 反思闭环"]
        ast["Tree-sitter AST 解析"] --> design["测试点设计"]
        design --> rev{"人工审阅\n(LangGraph Interrupt)"}
        rev -->|批准| synth["测试生成 (AST / LLM)"]
        synth --> guard["AST 安全与反断言弱化守卫"]
        guard --> exec["隔离执行 + 分支覆盖率"]
        exec --> reflect{"反思判定"}
        reflect -->|覆盖缺口/脚本错误| guard
        reflect -->|规格失败| bug["suspected_product_bug"]
        reflect -->|收敛| done["产出报告"]
    end

    subgraph UIFlow["实时 HTTP UI 自愈与草稿 PR"]
        green["绿建快照入库 (SQLite)"] --> replay["Chromium 全链路回放"]
        replay -->|定位缺失| cand["多策略候选 (testid/label/role/css)\n+ 5通道打分 + 可选 VLM"]
        cand --> verify["新 Context 复验 API/DOM/后端态"]
        verify -->|通过| pr["单文件 GitHub 草稿 PR"]
    end
```

## 实测结果摘要

完整数据与原始产物见 [实验报告](benchmarks/REPORT.md) 与 [原始结果目录](benchmarks/results/)。

### 1. 代码生成与变异测试（`coverage.py` + `mutmut`｜含真实云端 `deepseek-v4.1-flash-1214` 实测）

| 被测目标 | 套件模式 | 语句覆盖 | 分支覆盖 | mutmut 杀死 | 变异得分 | 云端 Token / 成本 |
|---|---|---:|---:|---:|---:|---:|
| `pricing_engine.py`（239 LOC） | 手写工程师基线 | 87.05% | 76.32% | 185/355 | 52.11% | 0 |
| `pricing_engine.py`（239 LOC） | TestPilot 离线 AST + 反思 | 99.28% | 98.68% | 246/355 | 69.30% | 0 |
| `pricing_engine.py`（239 LOC） | **TestPilot + 云端 `deepseek-v4.1-flash-1214`** | **100.00%** | **100.00%** | **264/355** | **74.37%** | 61,140 tok / \$0.028 |
| `packaging.utils` v26.4（372 LOC） | 手写基线（真实 PyPA 开源库） | 80.95% | 79.17% | 92/137 | 67.15% | 0 |
| `packaging.utils` v26.4（372 LOC） | TestPilot 离线 AST + 反思 | 97.62% | 100.00% | 109/137 | 79.56% | 0 |
| `packaging.utils` v26.4（372 LOC） | **TestPilot + 云端 `deepseek-v4.1-flash-1214`** | **98.81%** | **100.00%** | **129/137** | **94.16%** | 49,935 tok / \$0.023 |
| `order_rules.py`（17 LOC） | 兼容合同样例（手写 vs 生成） | 91.7%→100% | 87.5%→100% | 43/57→57/57 | 75.4%→100% | 0 |

### 2. 实时 HTTP 多控件 UI 自愈、真实云端原生 VLM 消融与反向评测

- **真实 FastAPI 订单结算 Web 应用（11 个发版场景）**：基于 SQLite 持久化绿建基线，**11/11** 符合预期标签，**TP=5, FP=0, FN=0, TN=6**（Precision/Recall 均 100%）；覆盖 `data-testid` 彻底移除后自动降级至 `role+name` 与 `label`、多控件并发改版，以及歧义/缺失/改版叠加后端缺陷零误修。
- **真实云端原生多模态 VLM 消融（阿里云百炼 `deepseek-v4.1-flash-1214`，7 场景）**：**7/7** 命中预期、**FP=0**（9 次视觉调用、6,399 `image_tokens`、总耗时 14.66s、估算成本 \$0.003）；在 `v5_relocated_multi` 上 VLM 将改版按钮匹配分由 **0.849 提升至 0.975**；在 `v8_missing_control` 上主动返回 `candidate=null`；在 `v7_ambiguous_buttons` 与 `v9b_drift_product_bug` 上结合分差与后端态复验保持零误修。
- **自然语言需求直通与防作弊门禁**：真实 `deepseek-v4.1-flash-1214` 从 [examples/order.md](examples/order.md) 100% 精确提取合同并完成自愈与归因复核（`agrees_with_rule=true`，耗时 7.57s，\$0.0007）；离线 CI 对抗实验验证注入 `@pytest.mark.xfail` 被守卫直接拦截（`guard_blocked`）。
- **AgentBench-Lite 反向评测**：正向 4/4 通过（`pass@1 = 1.0`），移除生成用例的负对照被状态评分拒绝（0/1）。

## 快速开始

需要 Python 3.12 与 `uv`（Linux CI 安装 Chromium 请加 `--with-deps`）。

```bash
uv sync --locked
uv run --locked playwright install chromium
```

### 1. 对任意 Python 模块运行 AST + LangGraph 反思闭环

```bash
uv run --locked testpilot code-run src/testpilot/pricing_engine.py \
  --module-name testpilot.pricing_engine --max-rounds 3
```

### 2. 绿建基线采集与真实 HTTP 多控件 UI 自愈

```bash
uv run --locked testpilot capture-baseline --db .testpilot/baselines --build-sha v1_green
uv run --locked testpilot live-ui v3_removed_testid_role --db .testpilot/baselines --out .testpilot/live_role
uv run --locked testpilot live-ui v4_removed_testid_input_label --db .testpilot/baselines --out .testpilot/live_multi
```

### 3. 启动 Web 审阅与证据看板（支持 Docker 一键部署）

```bash
uv run --locked testpilot serve --host 127.0.0.1 --port 8080
# 打开 http://127.0.0.1:8080 即可触发任务、在线 Approve/Reject LangGraph 审阅节点、查看截图证据与覆盖率曲线

# 或使用加固容器部署：
docker compose up --build
```

### 4. 订单合同工作流、人工审阅、MCP 与 GitHub 草稿 PR

```bash
uv run --locked testpilot run examples/order.json --review --variant renamed
uv run --locked testpilot resume <run-id> approve
uv run --locked testpilot publish .testpilot/replay/repair.json --repo OWNER/REPO --base main
uv run --locked testpilot-mcp   # MCP stdio 暴露 4 个工具
```

### 5. 接入真实云端或本地 OpenAI 兼容 LLM / VLM

设置 `TESTPILOT_MODEL_BASE_URL`、`TESTPILOT_MODEL_NAME`、`TESTPILOT_VLM_MODEL_NAME`（可选）与 `TESTPILOT_MODEL_API_KEY` 后，CLI/Web 控制面与评测脚本自动启用真实模型并记录 Token/时延/成本遥测：

```bash
# 运行完整云端真实 LLM + 原生 VLM 端到端基准（含自然语言需求、双模块 mutmut、7 场景视觉消融）
uv run --locked python benchmarks/live_llm_benchmark.py --out .testpilot/llm_live
```

## 复现全套验证与基准

```bash
uv run --locked ruff check && uv run --locked ruff format --check
uv run --locked pytest -q --timeout=90
uv run --locked python benchmarks/code_quality.py --out .testpilot/code_quality
uv run --locked python benchmarks/live_ui_matrix.py --out .testpilot/live_ui
uv run --locked python benchmarks/llm_ablation.py --mode local-http --out .testpilot/llm_ablation
uv run --locked python benchmarks/ui_matrix.py --out .testpilot/ui
uv run --locked python benchmarks/quality.py --out .testpilot/quality
uv run --with-editable ../agentbench-lite python integration/run_agentbench.py --out .testpilot/agentbench
```

更多细节请参阅：
- [需求与技术设计](docs/REQUIREMENTS.md)
- [生产落地、灰度上线与安全治理方案](docs/PRODUCTION_ROLLOUT.md)
- [完整实验报告](benchmarks/REPORT.md)
