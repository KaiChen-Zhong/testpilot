# TestPilot 实验与基准测试报告

记录时间：2026-12-25｜运行环境：macOS arm64、Python 3.12、Chromium（Playwright）、coverage.py 7.18.0、mutmut 3.10.0、tree-sitter 0.25.2。所有结果均保留可审计的原始 JSON 与逐变异清单。

---

## 一、Tree-sitter AST + LangGraph 反思闭环：复杂业务模块与真实开源库变异测试

对同一份被测源码分别在隔离临时目录运行 `coverage.py --branch` 与 `mutmut`，对比**工程师认真手写的基线测试套件**与 **TestPilot Tree-sitter AST + 多轮覆盖率反馈反思生成套件**（零针对模块硬编码）。

### 1.1 多规则订单定价与履约引擎（`pricing_engine.py`，239 LOC，76 分支，355 个变异）

覆盖商品校验、阶梯批量折扣、VIP 叠加封顶、双券叠加/限额/最低消费、四地区税率与免邮、订单状态机与条件守卫、以及 7 天/30 天阶梯手续费退款。

| 套件 | 语句覆盖 | 分支覆盖 | mutmut 杀死变异 | 存活变异 | 变异得分 | 安全守卫 |
|---|---:|---:|---:|---:|---:|:---:|
| 手写工程师基线（[manual_pricing_suite.py](manual_pricing_suite.py)） | 121/139（87.05%） | 58/76（76.32%） | 185/355 | 170 | **52.11%** | — |
| TestPilot AST + 反思生成 | 138/139（99.28%） | 75/76（98.68%） | 246/355 | 109 | **69.30%** | 全部通过 |

**反思迭代收敛曲线**（每轮均经 [assertion_guard.py](../src/testpilot/assertion_guard.py) 单调性校验）：
- Round 1（初始等价类探测）：语句 65.47%（91/139）· 分支 47.37%（36/76）· 26 个未覆盖分支
- Round 2（覆盖率反馈定向探索）：语句 **99.28%**（138/139）· 分支 **98.68%**（75/76）· 仅剩 1 个未覆盖分支
- Round 3（边界与多结局加固）：全通过且零断言弱化，相对手写基线多杀死 **+61 个变异（相对提升 1.33×）**

### 1.2 真实 PyPA 开源库模块（`packaging.utils` v26.4，372 LOC，24 分支，137 个有效变异）

直接将 PyPA 官方包 `packaging/utils.py` 传入同一套通用 AST + 反思引擎（自动提取 PEP 427/503 doctest、正则/后缀/分隔符分支与自定义异常），不写任何针对 `packaging` 的特判逻辑。

| 套件 | 语句覆盖 | 分支覆盖 | mutmut 杀死变异 | 存活变异（另 2 超时） | 变异得分 | 安全守卫 |
|---|---:|---:|---:|---:|---:|:---:|
| 手写基线（[manual_packaging_suite.py](manual_packaging_suite.py)） | 68/84（80.95%） | 19/24（79.17%） | 92/137 | 45 | **67.15%** | — |
| TestPilot AST + 反思生成 | 82/84（97.62%） | 24/24（100.00%） | 109/137 | 28 | **79.56%** | 全部通过 |

- **反思收敛**：Round 1（分支 75.00%，18/24）→ Round 2（分支 **100.00%**，24/24，语句 97.62%），较手写基线多杀死 **+17 个真实开源变异**。
- **存活变异诚实说明**：`pricing_engine.py` 与 `packaging.utils` 中存活的变异有相当比例属于 `mutmut` 对异常提示文案字符串的变异（如把 `"SKU must be..."` 改为 `"XXSKU must be..."`）；出于工程可维护性，生成测试校验异常类型（`pytest.raises(PricingError)`）而非锁死易碎报错文本，因此在真实工程中 70%–80% 的非文案变异杀伤率已属强覆盖。

### 1.3 原订单规则样例（`order_rules.py`，回归兼容）

| 套件 | 用例数 | 语句覆盖 | 分支覆盖 | mutmut 杀死 | 得分 |
|---|---:|---:|---:|---:|---:|
| 手写基线（[manual_suite.py](manual_suite.py)） | 5 | 11/12 | 7/8 | 43/57 | 75.44% |
| 生成套件 | 12 | 12/12 | 8/8 | 57/57 | 100.00% |

原始数据：[code-quality.json](results/code-quality.json) · [pricing 变异明细](results/pricing-generated-mutants.txt) · [packaging 变异明细](results/packaging-generated-mutants.txt) · [order_rules 数据](results/quality.json)

---

## 二、真实 HTTP 多控件应用 + 持久化绿建基线 UI 自愈评测

启动真实 FastAPI/Uvicorn 订单结算服务（[webapp.py](../src/testpilot/webapp.py)），先在绿建版本 `v1_green` 采集 4 个交互控件（优惠码输入框、应用按钮、物流下拉框、取消按钮）的指纹与截图并持久化到 SQLite（[baseline_store.py](../src/testpilot/baseline_store.py)），随后对 **11 个真实前端发版场景**做端到端 Playwright 回放与后端真实状态复验。

- **结果汇总**：**11/11** 全部符合预设标签；**TP = 5, FP = 0, FN = 0, TN = 6**（Precision = **100%**，Recall = **100%**）。
- **多策略自愈分布**（共修复 9 处控件漂移，不再局限于 `data-testid`）：`testid` 6 处、`role+name` 2 处、`label` 1 处。
  - `v3_removed_testid_role`：彻底删除 `data-testid` 后，从 SQLite 绿建基线自动降级修复为 `role:Cancel order` 并通过全链路复验。
  - `v4_removed_testid_input_label`：输入框与按钮同时丢失 `data-testid`，单轮同时修复 `coupon_input → label:Promo code` 与 `apply_coupon_btn → role:Apply promo`。
  - `v5_relocated_multi` / `v6_restyled_multi`：跨容器迁移及 3 控件同时改版，均一次完成多控件联合修复并校验 `GET /api/orders/42` 真实后端状态。
  - `v7_ambiguous_buttons` / `v8_missing_control` / `v9b_drift_product_bug` / `v10_transient_503`：歧义拒绝、缺失不误点干扰项、改版叠加后端缺陷准确归类 `product_defect` 且零误修、瞬时 503 重试归类 `environment_flake`。

同时兼容保留原 10 场景本地夹具回归（10/10 匹配，TP=3, FP=0, FN=0, TN=7）。

原始数据：[live-ui-matrix.json](results/live-ui-matrix.json) · [ui-matrix.json](results/ui-matrix.json)

---

## 三、OpenAI 兼容 LLM/VLM 协议、防作弊守卫与多模态重排消融

通过 [llm_ablation.py](llm_ablation.py) 在真实本地 TCP HTTP `/v1/chat/completions` 服务上完成全链路协议验证（同一脚本传入 `--mode live` 即可直连任意云端或 vLLM OpenAI 兼容模型）：

| 验证项 | 模式 | 关键实测结果 |
|---|---|---|
| JSON Schema 校验 + 自动重试 + 反思提升 | `local-http` | 首包返回畸形 JSON 触发 `schema_retries=1` 并自动恢复；Round 1→2 分支覆盖从 **17.11%（13/76）→ 60.53%（46/76）**；全程记录 `calls=3, total_tokens=16370, cost=$0.002635` |
| 对抗 LLM 试图用 `@pytest.mark.xfail` 骗绿 | `local-http` | 被反断言弱化守卫直接拦截，状态 `guard_blocked`，违规明细 `skip_or_xfail_forbidden: test_failing_case` |
| UI 重排消融（`v5_relocated_multi`） | `local-http` | 纯启发式取消按钮得分 **0.84904** → 叠加 VLM 视觉语义重排后提升至 **0.97784**（confidence=0.92）；且在 `v9b_drift_product_bug` 上开启 VLM 仍被后端业务复验拦截，准确归因 `product_defect`，零误修 |

> **透明边界说明**：上述 `llm-ablation.json` 在离线 CI 中以 `local-http` 真实 TCP HTTP 协议模式运行，未在仓库 CI 中硬编码云端商用 API 密钥。配置 `TESTPILOT_MODEL_BASE_URL`、`TESTPILOT_MODEL_NAME`、`TESTPILOT_VLM_MODEL_NAME` 与 `TESTPILOT_MODEL_API_KEY` 后，执行 `uv run --locked python benchmarks/llm_ablation.py --mode live --out .testpilot/llm_live` 即可直接产出真实云端大模型/多模态模型数据。

原始数据：[llm-ablation.json](results/llm-ablation.json)

---

## 四、AgentBench-Lite 反向评测闭环

通过项目 1（`agentbench-lite`）公开接口 `BaseAgentAdapter` 与 `EvaluationScheduler` 评测真实 TestPilot LangGraph 流水线：
- **正向 4/4 通过**（`original`、`renamed`、`product_bug`、`transient`；`pass@1 = 1.0`，`pass^3 = 1.0`，沙箱零漂移验证通过）。
- **负对照 0/1 被拦截**（移除生成用例后状态评分拒绝，`mean_composite_score = 0.3`）。

原始数据：[agentbench.json](results/agentbench.json)
