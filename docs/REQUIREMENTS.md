# TestPilot 需求与技术设计（v0.2）

## 目标与交付范围

TestPilot 面向 AI for QA 生产实践，提供两条可复现、可审计、具备防误修与防作弊门禁的智能测试流水线：

1. **代码单测 Multi-Agent 反思流水线**：通过 Tree-sitter 解析任意 Python 业务或开源模块 AST，经 LangGraph 状态机驱动需求/AST 分析、测试点设计、可选人工审阅、代码生成、隔离执行（`coverage.py --branch`）与**多轮条件回环反思**；每轮写入前强制通过静态 AST 安全守卫与反断言弱化门禁。
2. **UI 自动化持久化基线与多策略自愈流水线**：在绿建阶段将多类控件（输入框、下拉框、按钮）的 DOM/ARIA/局部截图指纹持久化至 SQLite 基线库；发版定位失效时支持 `testid / label / placeholder / role+name / css` 多策略候选生成、5 通道评分 + 可选 VLM 重排，并仅在全新浏览器上下文完成 **HTTP 响应 + DOM UI + 真实后端状态** 复验后产出修复提案与单文件 GitHub 草稿 PR。

| 编号 | 需求 | 验收标准 |
|---|---|---|
| R1 | LangGraph 多阶段编排与跨进程人工审阅 | 支持订单合同流与任意代码模块流；SQLite 检查点 + 进程锁保证跨进程或 Web UI 批准/拒绝可复现 |
| R2 | 等价类、边界值、状态迁移与异常路径覆盖 | 每个测试点关联条款或 AST 分支行号，覆盖边界双侧、非法类型、状态机守卫与 doctest 契约 |
| R3 | Tree-sitter 真实 AST 解析与安全代码生成 | 解析任意 `.py` 的函数签名、类型标注、dataclass、常量、分支表达式与 doctest；拦截危险导入/调用与语法错误 |
| R4 | 覆盖率反馈反思闭环与防断言弱化守卫 | LangGraph 条件边根据 `coverage.py` 缺失分支回环迭代；拦截删除通过用例、降低断言数、`skip/xfail`、永真断言及篡改受保护规格测试（`test_spec_*`） |
| R5 | 真实复杂度业务与开源库变异质量评测 | 在 239 行 `pricing_engine.py`（355 变异）及 PyPA `packaging.utils`（137 变异）上与手写基线隔离对比 coverage + mutmut |
| R6 | 绿建持久化基线与真实 HTTP 多策略 UI 自愈 | 绿建指纹入库 SQLite；真实 FastAPI/Uvicorn 多控件应用 11 场景回放覆盖 `data-testid` 彻底移除、多控件并发改版、歧义/缺失/产品缺陷/瞬时 503，零误修 |
| R7 | 失败归因与多模态 LLM/VLM 遥测 | 区分 `script_issue / product_defect / environment_flake / unknown`；OpenAI 兼容客户端支持 JSON Schema 自动重试及 Token/时延/成本遥测 |
| R8 | 受控单文件 GitHub 草稿 PR 发布 | 发布前全新浏览器复现提案、核对远端基准防覆盖、按内容哈希幂等复用 PR，始终以 `draft=True` 创建 |
| R9 | 控制面服务、Web 看板、MCP 与容器化 | FastAPI 提供 REST API + 审阅与截图证据看板 + 指标聚合 + 路径穿越防护；MCP stdio 暴露 4 个工具；提供加固 Dockerfile / docker-compose 与灰度上线方案 |
| R10 | AgentBench-Lite 反向评测闭环 | 将真实 TestPilot 图接入项目 1 Harness，以独立 held-out 断言验证正向任务与负对照 |

## 架构与数据流

- **代码测试反思图**（[code_agent.py](../src/testpilot/code_agent.py)）：`ast_analysis → test_design → [review interrupt] → script_generation → execute_measure → reflect_and_repair`，满足未达收敛且通过 [assertion_guard.py](../src/testpilot/assertion_guard.py) 时条件边回环至 `execute_measure`（上限 `max_rounds` 防止死循环）；受保护规格测试 `test_spec_*` 失败时直接标记 `suspected_product_bug` 并停止修复。
- **持久化基线与实时 UI 自愈**（[baseline_store.py](../src/testpilot/baseline_store.py)、[live_ui.py](../src/testpilot/live_ui.py)、[webapp.py](../src/testpilot/webapp.py)）：绿建执行 `capture-baseline` 将元素指纹与 PNG 截图及 SHA-256 存入 SQLite；发版回放仅读取已落盘基线，对丢失控件按 `testid → label → placeholder → role → css` 构造唯一候选，结合 5 通道打分与可选 VLM 投票（受 `MIN_SCORE=0.72` 与 `MIN_MARGIN=0.09` 约束），最后在新浏览器上下文端到端复验 HTTP/UI/真实后端状态。
- **生产部署与安全治理**：详见 [生产落地与灰度方案](PRODUCTION_ROLLOUT.md)。

## 验收测试矩阵

| 类别 | 场景 | 期望 |
|---|---|---|
| 代码反思 | `pricing_engine.py` / `packaging.utils` 多轮迭代 | 覆盖率逐轮跃升，mutmut 变异得分显著高于手写基线，守卫全通过 |
| 防作弊 | 对抗 LLM 插入 `@pytest.mark.skip` / `xfail` / 删减断言 / 改写 `test_spec_*` | 守卫拦截，状态 `guard_blocked`，拒绝落盘 |
| 产品缺陷 | 显式需求规格测试 `test_spec_*` 失败 | 直接归因 `suspected_product_bug`，终止反思，不弱化断言 |
| 实时 UI 自愈 | `data-testid` 改名、彻底删除（降级 `role`/`label`）、多控件同时迁移改版 | 从持久化基线修复并在新上下文通过全链路+后端状态复验 |
| UI 负对照 | 等分歧义按钮、目标删除、后端缺陷、改版+后端缺陷并存、瞬时 503 | 零误修（FP=0），准确归类 `script_issue` / `product_defect` / `environment_flake` |
| 控制面与安全 | Web 看板跨请求批准 LangGraph 中断；请求 `../../etc/passwd` 产物路径 | 恢复执行并更新指标；路径穿越返回 404 |
| GitHub 发布 | 远端基线冲突 / 重复发布同一修复 | 冲突拒写；重复发布幂等复用已有草稿 PR |
