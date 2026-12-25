# TestPilot 实验与基准测试报告

记录时间：2026-12-25｜运行环境：macOS arm64、Python 3.12、Chromium（Playwright）、coverage.py 7.18.0、mutmut 3.10.0、tree-sitter 0.25.2｜云端实测模型：阿里云百炼兼容模式 **`deepseek-v4.1-flash-1214`**（原生多模态推理模型）。所有结果均保留可审计的原始 JSON 与逐变异清单。

---

## 一、代码测试生成与变异测试三方对照（手写基线 vs 离线 AST 反思 vs 真实云端 `deepseek-v4.1-flash-1214`）

对同一份被测源码分别在隔离临时目录运行 `coverage.py --branch` 与 `mutmut`，横向对比：
1. **工程师手写基线套件**
2. **TestPilot 离线 Tree-sitter AST + 多轮覆盖率反思**（零模型成本）
3. **TestPilot + 真实云端 `deepseek-v4.1-flash-1214`**（带 AST 安全守卫、Schema 自动重试与 Token/成本遥测）

### 1.1 多规则订单定价与履约引擎（`pricing_engine.py`，239 LOC，76 分支，355 个变异）

覆盖商品校验、阶梯批量折扣、VIP 叠加封顶、双券叠加/限额/最低消费、四地区税率与免邮、订单状态机与条件守卫、以及 7 天/30 天阶梯手续费退款。

| 套件 | 语句覆盖 | 分支覆盖 | mutmut 杀死变异 | 变异得分 | 安全守卫 | 云端 Token / 估算成本 |
|---|---:|---:|---:|---:|:---:|---:|
| 手写工程师基线（[manual_pricing_suite.py](manual_pricing_suite.py)） | 121/139（87.05%） | 58/76（76.32%） | 185/355 | **52.11%** | — | 0 |
| TestPilot 离线 AST + 反思（3 轮） | 138/139（99.28%） | 75/76（98.68%） | 246/355 | **69.30%** | 全部通过 | 0 |
| **TestPilot + 云端 `deepseek-v4.1-flash-1214`** | **139/139（100.00%）** | **76/76（100.00%）** | **264/355** | **74.37%** | **全部通过（43 函数 / 112 用例）** | 61,140 tokens（含 29,731 reasoning，1 次 Schema 自动重试）/ \$0.0282 |

- **离线模式收敛曲线**：Round 1（分支 47.37%，36/76）→ Round 2（分支 98.68%，75/76）→ Round 3（多结局加固），零 Token 成本即多杀死 +61 个变异。
- **真实云端模型表现**：直达 **100% 语句覆盖 + 100% 分支覆盖**，杀死 **264/355** 个变异，较手写基线多杀死 **+79 个变异（1.43×）**；且在首包格式偏差时自动触发 `schema_retries=1` 并成功恢复。

### 1.2 真实 PyPA 开源库模块（`packaging.utils` v26.4，372 LOC，24 分支，137 个有效变异）

直接将 PyPA 官方包 `packaging/utils.py` 传入同一套通用引擎（零针对模块硬编码）。

| 套件 | 语句覆盖 | 分支覆盖 | mutmut 杀死变异 | 变异得分 | 安全守卫 | 云端 Token / 估算成本 |
|---|---:|---:|---:|---:|:---:|---:|
| 手写基线（[manual_packaging_suite.py](manual_packaging_suite.py)） | 68/84（80.95%） | 19/24（79.17%） | 92/137 | **67.15%** | — | 0 |
| TestPilot 离线 AST + 反思（3 轮） | 82/84（97.62%） | 24/24（100.00%） | 109/137 | **79.56%** | 全部通过 | 0 |
| **TestPilot + 云端 `deepseek-v4.1-flash-1214`** | **83/84（98.81%）** | **24/24（100.00%）** | **129/137** | **94.16%** | **全部通过（37 函数 / 126 用例）** | 49,935 tokens（含 30,543 reasoning）/ \$0.0233 |

- **真实开源库变异杀伤率达 94.16%（仅 8 个存活变异，另 2 个超时）**，较手写基线多杀死 **+37 个真实变异**，较离线模式多杀死 **+20 个变异**（真实模型额外精准断言了 PEP 427/503 错误消息关键字与 `keyword-only` 参数契约）。

### 1.3 原订单规则样例（`order_rules.py`，兼容回归）

| 套件 | 用例数 | 语句覆盖 | 分支覆盖 | mutmut 杀死 | 得分 |
|---|---:|---:|---:|---:|---:|
| 手写基线（[manual_suite.py](manual_suite.py)） | 5 | 11/12 | 7/8 | 43/57 | 75.44% |
| 生成套件 | 12 | 12/12 | 8/8 | 57/57 | 100.00% |

原始数据：[code-quality.json](results/code-quality.json) · [llm-live-benchmark.json](results/llm-live-benchmark.json) · [pricing 云端变异明细](results/pricing-live-llm-mutants.txt) · [packaging 云端变异明细](results/packaging-live-llm-mutants.txt)

---

## 二、真实 HTTP 多控件应用 + 持久化绿建基线 + 原生多模态 VLM UI 自愈消融

启动真实 FastAPI/Uvicorn 订单结算服务（[webapp.py](../src/testpilot/webapp.py)），在绿建版本 `v1_green` 采集 4 个控件（优惠码输入框、应用按钮、物流下拉框、取消按钮）指纹与截图持久化至 SQLite（[baseline_store.py](../src/testpilot/baseline_store.py)）。

### 2.1 全量 11 场景实时 HTTP 自愈矩阵（离线 5 通道启发式）
- **11/11** 符合预期标签；**TP = 5, FP = 0, FN = 0, TN = 6**（Precision = **100%**，Recall = **100%**）。
- 共修复 9 处漂移：`testid` 6 处、`role+name` 2 处、`label` 1 处（含 `data-testid` 彻底删除及 3 控件并发改版）；同时兼容保留原 10 场景本地夹具回归（10/10，TP=3, FP=0, TN=7）。

### 2.2 真实云端原生多模态 VLM（`deepseek-v4.1-flash-1214`）7 场景消融实测

将绿建持久化基线截图与当前候选局部截图直接发送给 **`deepseek-v4.1-flash-1214`**（9 次原生视觉调用，共消耗 **6,399 `image_tokens`** / **15,094 `total_tokens`**，总耗时 **14.66s**，均次 **1.63s**，估算成本 **\$0.002995**）：

| 发版场景 | 预期 | 纯启发式得分 / 状态 | 叠加真实 VLM 得分 / 状态 | VLM 视觉判断与护栏行为 |
|---|---|---|---|---|
| `v2_renamed_testid` | 自愈 (`testid`) | 1.000 / `healed` | 1.000 / `healed` | 命中候选 1（conf=0.99），复验通过 |
| `v3_removed_testid_role` | 自愈 (`role`) | 1.000 / `healed` | 1.000 / `healed` | 彻底移除 testid 后命中候选 1（conf=0.99），降级为 `role:Cancel order` |
| `v4_removed_testid_input_label` | 双控件自愈 (`label`+`role`) | 1.000, 1.000 / `healed` | 1.000, 1.000 / `healed` | 准确区分 Promo 输入框与干扰 Search SKU 输入框（conf=0.99/0.98） |
| `v5_relocated_multi` | 跨容器双控件自愈 | 按钮 **0.849** / 下拉 **0.957** | 按钮 **0.975** / 下拉 **1.000** | **VLM 使改版重定位按钮置信度显著跃升 +0.126**（conf=0.90/0.98） |
| `v7_ambiguous_buttons` | 拒绝（歧义） | `ambiguous_candidates` | `ambiguous_candidates` | 即便 VLM 偏好其一，**`MIN_MARGIN=0.09` 护栏仍稳健拦截歧义，FP=0** |
| `v8_missing_control` | 拒绝（缺失） | `below_confidence_threshold` | `below_confidence_threshold` | **VLM 主动输出 `candidate=null`**（conf=0.90），识别剩余按钮非语义等价 |
| `v9b_drift_product_bug` | `product_defect`（拒修） | `candidate_business_mismatch` | `candidate_business_mismatch` | VLM 精准找到改名按钮（conf=1.0），**随后新上下文后端态复验捕获真缺陷，零误修** |

- **汇总**：**7/7 全部匹配预期，FP = 0**。

---

## 三、真实云端自然语言需求端到端 & 对抗防作弊验证

1. **自然语言 Markdown 需求直通（[examples/order.md](../examples/order.md) → `deepseek-v4.1-flash-1214`）**：
   - 云端模型准确提取严格 Pydantic 合同（`contract_exact_match = true`），生成 12 条单测全部通过，自动修复改版定位器 `order-cancel-v2`（VLM `confidence=0.99`），LLM 归因复核与规则引擎完全一致（`agrees_with_rule = true`，准确引用证据 `["initial", "verification"]`）；全流程 **3 次调用、耗时 7.57s、2,812 tokens（588 image_tokens）、估算成本 \$0.000731**。
2. **对抗测试作弊与 Schema 重试（[llm_ablation.py](llm_ablation.py) `local-http` 确定性 CI 验证）**：
   - 对抗 LLM 试图注入 `@pytest.mark.xfail` 骗绿时被 [assertion_guard.py](../src/testpilot/assertion_guard.py) 直接拦截（`guard_blocked`，`skip_or_xfail_forbidden`）；畸形 JSON 触发 `schema_retries=1` 自动修复。

### 真实云端联调中发现并修复的 3 个生产级边界问题
在首次接入真实 `deepseek-v4.1-flash-1214` 跑全量实验时，实际暴露并修复了离线 mock 测不出的三个工程坑：
1. **推理模型 Token 分配**：推理模型在低 `max_tokens` 下会把额度耗尽在 `reasoning_tokens` 导致正文为空；已放开生成预算、延长超时至 180s 并将 `reasoning_tokens` 与 `image_tokens` 纳入遥测。
2. **测试类语法支持**：真实 LLM 会生成 `class Test*:` 结构化测试类；已升级 `assertion_guard.py` 同时解析顶层函数与测试类方法。
3. **参数化用例名与多行 Import 合并**：JUnit 报告中 `@pytest.mark.parametrize` 用例名带 `[param]` 后缀，且多行 `from ... import (...)` 不可按行去重；已升级 `code_agent.py` 按基础名对齐并基于 Python AST 合并/定向替换失败函数。

---

## 四、AgentBench-Lite 反向评测闭环

通过项目 1（`agentbench-lite`）公开接口 `BaseAgentAdapter` 与 `EvaluationScheduler` 评测真实 TestPilot LangGraph 流水线：
- **正向 4/4 通过**（`original`、`renamed`、`product_bug`、`transient`；`pass@1 = 1.0`，`pass^3 = 1.0`，沙箱零漂移验证通过）。
- **负对照 0/1 被拦截**（移除生成用例后状态评分拒绝，`mean_composite_score = 0.3`）。

原始数据：[agentbench.json](results/agentbench.json) · [live-ui-matrix.json](results/live-ui-matrix.json) · [llm-ablation.json](results/llm-ablation.json) · [llm-live-benchmark.json](results/llm-live-benchmark.json)
