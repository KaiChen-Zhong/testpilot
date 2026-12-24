# TestPilot 生产落地、灰度上线与安全治理方案

本文档回答团队在实际研发流水线中引入 TestPilot 时最核心的五个工程问题：**如何安全执行 AI 生成代码、如何防止自愈掩盖真缺陷、如何渐进式灰度上线、如何收敛权限边界，以及如何度量效果与控制成本。**

---

## 1. 系统部署架构

```mermaid
flowchart TB
    subgraph Triggers["触发入口"]
        PR["GitHub PR / Release Webhook"]
        CLI["CLI / MCP (IDE Agent)"]
        UI["Web 审阅控制台 (FastAPI)"]
    end

    subgraph ControlPlane["控制面 (TestPilot Server)"]
        LG["LangGraph 状态机 + SQLite/PG Checkpointer"]
        AG["AST 安全守卫 + 反断言弱化门禁"]
        BS["绿建 UI 基线库 (SQLite / S3 + SHA)"]
        OBS["可观测性 (Token/成本/覆盖率/FP-FN)"]
    end

    subgraph Sandbox["执行隔离面"]
        PY["无网只读容器 (pytest + coverage + mutmut)"]
        PW["独立 Chromium Context (服务隔离 + 业务态复验)"]
    end

    subgraph Outputs["受控产出"]
        CMT["Phase 1: PR Comment 建议 (Shadow Mode)"]
        DPR["Phase 2: 单文件 Draft PR (人工审核合入)"]
    end

    Triggers --> LG
    LG --> AG --> PY
    LG --> BS --> PW
    LG --> OBS
    PY --> Outputs
    PW --> Outputs
```

- **服务形态**：FastAPI 控制面（`testpilot serve`）提供 REST API、Web 人工审阅页面、截图/候选分值对比看板与 `/api/metrics` 聚合指标；镜像由 [Dockerfile](../Dockerfile) 和 [docker-compose.yml](../docker-compose.yml) 封装，默认以非 root 用户、`read_only: true`、`cap_drop: ALL`、`no-new-privileges:true` 运行。
- **状态持久化**：LangGraph 中断检查点与绿建 UI 基线库分离存储。生产多副本部署时可将 `SqliteSaver` 替换为 `langgraph-checkpoint-postgres`，将基线 PNG 迁移至对象存储（S3/MinIO），保持 `BaselineStore` 接口不变。

---

## 2. 防误修与防“测试作弊（Reward Hacking）”双门禁

### 2.1 代码测试生成：防 LLM 偷懒改绿
在真实 LLM 反思闭环中，模型经常试图通过删除失败用例、添加 `@pytest.mark.skip`/`xfail`、或者把严格断言改为 `assert result is not None` 来“骗绿”。TestPilot 在每轮反思写入前强制执行 [assertion_guard.py](../src/testpilot/assertion_guard.py)：
1. **语法与危险 API 拦截**：Tree-sitter 语法校验 + AST 拦截 `subprocess`/`socket`/`shutil`/`ctypes`/`urllib`/`requests`/`httpx`/`eval`/`exec`/`open(..., 'w')`。
2. **反空断言与反跳过**：禁止无断言函数、禁止 `assert True` 等永真式、禁止任何 `skip`/`xfail`。
3. **单调不降约束**：反思迭代中，此前已通过的测试函数不可被删除或减少断言数，整套套件的有效断言总数只增不减。
4. **受保护规格断言（`test_spec_*`）**：来自需求合同的规格测试一旦失败，直接归类为 `suspected_product_bug` 并终止反思循环，严禁自动修改该用例 AST。

### 2.2 UI 定位自愈：严防“把真 Bug 修没了”
1. **基线来源严格隔离**：基线指纹（DOM/ARIA/局部截图/SHA）仅在**绿建流水线**通过 `capture-baseline` 持久化入库（[baseline_store.py](../src/testpilot/baseline_store.py)），绝不在线上改版时动态猜测旧态。
2. **多策略降级定位**：不依赖单一 `data-testid`，按 `testid → label/placeholder → role+name → css` 优先级生成唯一选择器，覆盖按钮、输入框、下拉框等多种控件。
3. **置信度与分差双阈值**：必须同时满足 `top_score >= 0.72` 且 `top1 - top2 >= 0.09`；候选歧义或控件被删除时立即拒修。
4. **独立上下文全链路业务复验**：VLM 与启发式打分只提供候选排序；提案必须在全新 Chromium Context 中重跑完整交互并同时通过 **HTTP 响应 + 页面 DOM 状态 + 后端真实数据状态** 校验后才允许落盘，确保“改版 + 后端缺陷并存”（如 `v9b_drift_product_bug`）时准确报 `product_defect` 且零误修。

---

## 3. 分阶段灰度上线策略（Rollout Playbook）

| 阶段 | 持续周期 | 工作模式 | 准出指标（Gate） |
|---|---|---|---|
| **Phase 0：离线基准验证** | 1 周 | 在目标仓库历史改版与核心模块上回放（不接入主分支 CI） | UI 自愈 FP = 0；代码生成套件全部通过安全守卫；单次成本与耗时可控 |
| **Phase 1：Shadow Mode（只评不改）** | 2 周 | CI 失败后触发 TestPilot 归因与修复建议，仅在 PR Comment 输出候选对比和补丁 diff，不创建分支 | 人工抽检归因准确率 ≥ 90%；定位修复建议误报率（FP）< 2%；P95 额外耗时 < 60s |
| **Phase 2：Canary Draft PR** | 2–4 周 | 仅对 1–2 个非核心前端/工具仓库启用自动创建 **Draft PR**，仅允许修改定位清单或指定测试目录 | 自动 PR 人工采纳率 ≥ 75%；零线上漏测事故；CI 二次关闭自愈复验通过率 100% |
| **Phase 3：受控推广与门禁化** | 长期运营 | 扩展到更多业务线；保留“永不自动 Merge”硬约束；定期将误判/漏修样本沉淀回评测矩阵 | 建立月度自愈召回/误修趋势与 LLM Token 成本看板 |

---

## 4. 权限最小化与回滚预案

- **GitHub 权限边界**：使用 Fine-grained PAT 或 GitHub App，仅授予目标单仓 `Contents: Write` 与 `Pull requests: Write`，且发布器（[github.py](../src/testpilot/github.py)）强制检查：
  - 仅提交单文件定位清单差异（拒绝夹带运行产物或业务源码改动）；
  - 远端基准文件 SHA/内容发生漂移时立即拒绝覆盖；
  - 基于提案内容哈希生成幂等分支名，重复触发复用已有 PR，防止刷爆 PR 队列；
  - PR 始终以 `draft=True` 创建，由 CI 在 `--no-heal` 模式下独立复验并由维护者人工合入。
- **执行沙箱隔离**：生产 Worker 使用无外网容器（`--network=none`）、只读源码挂载、CPU/内存/超时硬配额运行被测代码，防止第三方依赖或生成测试污染宿主机。
- **紧急回滚开关**：通过仓库变量关闭 `publish` 开关即可一键退回 Phase 1 Shadow Mode；已创建的 `testpilot/repair-*` 草稿 PR 均未合入主分支，直接关闭分支即可零影响清理。

---

## 5. 可观测性与成本治理

- **模型调用遥测**（[model.py](../src/testpilot/model.py)）：记录每次运行的 `calls`、`schema_retries`、`prompt_tokens`、`completion_tokens`、`total_latency_ms` 与估算美元成本。
- **分层降本策略**：
  1. 代码测试优先用 Tree-sitter AST 与 doctest 完成首轮覆盖，仅对 `coverage.py` 暴露的未覆盖分支发起反思补齐，避免全量重复生成；
  2. UI 自愈默认先跑零成本的本地 5 通道启发式筛选，仅在候选缺失定位器且开启多模态复核时调用 VLM，并限定最多 `MAX_CANDIDATES = 12` 个可见候选；
  3. 明确设置反思上限 `max_rounds`（默认 3 轮）与超时预算，杜绝 Agent 死循环和失控 Token 账单。
