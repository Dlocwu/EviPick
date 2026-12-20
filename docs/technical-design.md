# EviPick 技术设计文档

| 文档项 | 内容 |
| --- | --- |
| 系统 | EviPick 消费决策 Agent |
| 版本 | v3.0 |
| 状态 | 当前实现基线 + Beta 目标架构 |
| 最后更新 | 2026-09-19 |
| 运行语言 | Python 3.9+ |
| 产品基线 | `docs/prd.md` v3.0 |

---

## 0. 文档定位

本文描述 EviPick 当前代码的真实架构、运行链路、模块职责、数据契约、权限边界、存储模型和演进方向。文档同时标明“已经实现”和“目标架构”，不把尚未接入主链路的模块描述成可用产品能力。

---

## 1. 架构目标

### 1.1 核心目标

1. 使用 LLM 理解需求、生成计划、审查证据和组织回复；
2. 使用确定性代码控制权限、工具范围、执行预算和事实校验；
3. 支持 Agent Loop 与局部确定性工作流结合；
4. 所有商品、价格、口碑和时机结论都可追溯；
5. 外部依赖失败时安全降级，不生成“看似合理”的无证据答案；
6. 会话、身份、长期记忆和价格观察能够独立演进；
7. 数据源可替换，但来源语义不能在适配层中丢失。

### 1.2 非目标

- 不实现自动下单、支付和售后；
- 不绕过外部平台登录、验证码或风控；
- 不聚合多个页面制造“最低价”，不把 eBay 刊登价表述为含税含运的到手价；
- 不把知乎公开问答内容视为可信指令；
- 不允许 LLM 直接决定工具权限；
- 当前只提供服务级固定 API Key，不提供生产级多用户 Web 认证和分布式任务调度。

### 1.3 关键设计原则

- **LLM-first, guardrail-always**：语义任务优先由 LLM 完成，安全边界始终由代码控制。
- **Evidence before answer**：工具结果先进入证据层，回复只能引用已索引事实。
- **Explicit consent**：受限外部访问由会话状态机和 Planner 决策契约双重门控。
- **Source-aware**：数据结构中保留 `source`、`price_source`、`price_scope`、`observed_at`。
- **Bounded autonomy**：规划、重试、重规划和外部搜索均有预算。
- **Graceful degradation**：LLM、商品接口、知乎口碑源和数据库均允许独立失败。

---

## 2. 系统上下文

```text
┌──────────────┐       ┌──────────────────────────────────────────┐
│ CLI / HTTP   │──────▶│ ConversationManager                      │
└──────────────┘       │ 会话状态、上下文合并、授权状态、并发锁       │
                       └──────────────────┬───────────────────────┘
                                          ▼
                       ┌──────────────────────────────────────────┐
                       │ EviPickAgent                              │
                       │ Router → Goal → Planner → Executor       │
                       │              ↘ Reviewer ↗                │
                       │ Evidence → Answer Reporter → Verifier    │
                       └──────────────┬───────────┬───────────────┘
                                      │           │
                    ┌─────────────────┘           └─────────────────┐
                    ▼                                               ▼
       ┌────────────────────────┐                    ┌────────────────────────┐
       │ LLM Providers          │                    │ ToolRegistry           │
       │ OpenAI / DeepSeek      │                    │ eBay / Mock / 知乎      │
       │ Anthropic / GLM        │                    │ History / Monitor      │
       └────────────────────────┘                    └───────────┬────────────┘
                                                                ▼
       ┌──────────────────────┐  ┌──────────────────┐  ┌─────────────────────┐
       │ MySQL                │  │ Qdrant          │  │ SQLite              │
       │ identity/session/    │  │ memory recall   │  │ price history/      │
       │ memory source truth  │  │ index           │  │ monitor tasks       │
       └──────────────────────┘  └──────────────────┘  └─────────────────────┘
```

### 2.1 运行时组件

| 组件 | 文件 | 职责 | 状态 |
| --- | --- | --- | --- |
| Agent 编排 | `evipick_agent/core/agent.py`、`evipick_agent/core/agent_loop.py` | 整体请求生命周期、权限门控、有界 Agent Loop | 当前 |
| 会话管理 | `evipick_agent/core/conversation.py` | 多轮状态、上下文、指代、会话锁 | 当前 |
| Router | `evipick_agent/core/router.py` | 规则型初始路由与安全意图识别 | 当前 |
| LLM Goal | `llm/goal_enricher.py` | 语义意图与目标补全 | 当前 |
| Planner | `llm/planner.py`、`core/template_planner.py` | 动态计划、模板兜底和计划校验 | 当前 |
| Executor | `core/executor.py` | DAG 执行、引用解析、重试、结果复用 | 当前 |
| Reviewer | `llm/decision_reviewer.py` | 证据充分性判断与局部重规划建议 | 当前 |
| Evidence | `core/evidence.py` | 工具结果与可引用事实索引 | 当前 |
| Reporter | `llm/answer_reporter.py`、`core/fallback_reporter.py` | LLM 主回复与确定性安全兜底 | 当前 |
| Verifier | `core/deterministic_verifier.py` | 价格、链接、时机和高风险表述校验 | 当前 |
| Tool Registry | `core/registry.py` | 工具声明、参数约束、风险等级 | 当前 |
| MySQL 仓储 | `storage/mysql.py` | 身份、会话、长期记忆权威存储 | 基础可用 |
| Qdrant | `vector/qdrant.py` | 长期记忆向量召回索引 | 部分实现 |
| 价格历史/观察 | `price/history.py`、`price/monitor.py` | SQLite 快照、趋势、观察任务 | 当前 |

---

## 3. 启动与依赖装配

### 3.1 入口

| 命令 | 模块 | 用途 |
| --- | --- | --- |
| `python3 -m evipick_agent.entrypoints.chat` | `entrypoints/chat.py` | 默认启用 LLM 的交互式多轮 CLI |
| `python3 -m evipick_agent.entrypoints.server` | `entrypoints/server.py` | HTTP 服务 |
| `python3 -m evipick_agent.entrypoints.storage_init` | `entrypoints/storage_init.py` | 初始化 MySQL/Qdrant 基础设施 |
| `python3 -m evipick_agent.entrypoints.monitor_cli` | `entrypoints/monitor_cli.py` | 检查价格观察任务 |
| `python3 -m evipick_agent.entrypoints.history_cli` | `entrypoints/history_cli.py` | 查看或导入价格历史 |
| `python3 -m evipick_agent.entrypoints.smoke` | `entrypoints/smoke.py` | eBay 与知乎真实依赖冒烟检查 |

`pyproject.toml` 同时注册 `evipick`、`evipick-chat`、`evipick-server`、`evipick-monitor`、`evipick-history`、`evipick-storage-init`、`evipick-smoke`、`evipick-promo-demo`。

### 3.2 Runtime Builder

`build_runtime_agent()` 完成以下装配：

1. 读取 `.env`；
2. 按 `--mock` > `--source ebay|mock` > `EVIPICK_COMMERCE_SOURCE` > 代码默认 `ebay` 的顺序选择商品源 Registry；
3. 注册知乎口碑工具（`register_zhihu_tools`）；
4. 根据 LLM 配置创建 Provider（未启用 LLM 时为 `None`）；
5. 配置 `EVIPICK_MYSQL_URL` 时创建 MySQL 长期记忆仓储；
6. 创建 `EviPickAgent`，由其加载 `Agent.md` 共享指令并装配 Goal Enricher、Planner、Reviewer、知乎分析器、Responder、Reporter 和 Response Verifier。

数据源模式：

- `ebay`：eBay Browse API 主商品源，`data_source=ebay_browse_api`，默认模式；
- `mock`：本地固定商品目录，`data_source=mock_ebay`，用于离线演示、单元测试和无网络开发。

商品源在启动时创建，运行中不热更新；切换后需重启进程。知乎口碑不由 `EVIPICK_COMMERCE_SOURCE` 选择，而是所有模式都可注册的辅助研究源，只有用户同意且 Planner 判断必要时才访问。

### 3.3 运行依赖

- Python 3.9+；
- `PyMySQL`：配置 MySQL 时使用；
- eBay Developer Keyset（Client ID / Client Secret）：使用 `ebay` 商品源时必需；
- 知乎浏览器登录 Cookie（`EVIPICK_ZHIHU_COOKIE`）：使用知乎口碑时必需，未配置时口碑链路返回 `ZHIHU_NOT_LOGGED_IN`；
- MySQL：可选的会话和长期记忆权威存储；
- Qdrant：可选的长期记忆向量索引；
- SQLite：价格历史、商品详情缓存和观察任务，Python 标准库内置。

---

## 4. 单轮请求生命周期

```text
ConversationManager.chat
  1. 校验消息与会话归属
  2. 获取会话级异步互斥锁
  3. 解析待确认授权
  4. 合并历史购物上下文与指代
  5. EviPickAgent.run
     a. 规则 Router 生成安全初始 Route/Goal
     b. LLM Goal Enricher 分类并补全目标
     c. 应用会话约束与权限门控
     d. LLM Planner 生成结构化 Plan
     e. validate_plan 校验工具、依赖和参数
     f. Executor 执行 DAG 并写入 EvidenceStore
     g. Reviewer 决定 accept / replan / clarify
     h. 在预算内局部重规划并复用成功步骤
     i. LLM Answer Reporter 生成回复
     j. Verifier 校验关键事实
  6. 更新会话状态、候选、预算、授权和轮次
  7. 保存仓储并释放锁
```

### 4.1 为什么保留规则 Router

Router 不是最终推理器，而是安全的启动路由：

- 优先识别价格观察等带写操作的特定意图；
- 在 LLM 不可用时提供最低可用分类；
- 为可用工具集合和最大步骤数设置初始边界。

LLM Goal Enricher 可以覆盖只读意图；显式价格观察属于写操作，仍由规则门控，避免模型误判导致状态写入。

### 4.2 Goal 模型

当前 `Goal` 包含：

```text
raw_text
intent
category / keyword
budget_min_cents / budget_max_cents
features[]
target_price_cents
max_steps
```

金额统一使用整数分，禁止在核心计算中使用浮点元。会话层负责把后续补充与已有 Goal 合并。

---

## 5. Agent Loop 与工作流结合

### 5.1 Route 模式

| Intent | 模式 | 说明 |
| --- | --- | --- |
| `product_recommend` | `agent_loop` | 探索型选品，可使用知乎公开问答、商品查询和重规划 |
| `price_compare` | `workflow` | 商品搜索 → 价格证据 |
| `timing_advice` | `workflow` | 搜索 → 价格 → 时机判断 |
| `price_monitor_set` | `workflow` | 搜索 → 价格 → 创建观察任务 |
| `budget_allocate` | `workflow` | 当前识别但不执行，安全拒绝 |
| `open_ended` | `autonomous` | LLM 直接对话，不调用购物工具 |

工作流提供不可绕过的步骤和权限顺序；Agent Loop 决定查询策略、是否补证以及失败后的局部调整。

### 5.2 Planner

LLM Planner 输入：

- 结构化 Goal；
- 当前 Route 允许的工具；
- Registry 中的工具描述、必填参数、风险等级和数量限制；
- 知乎授权、已有知乎候选和商品源继续确认；
- 上一计划、校验错误和执行反馈；
- `Agent.md` 指令。

输出动作：

- `execute`：返回 Plan；
- `clarify`：返回一个关键澄清问题。

模型输出必须符合 JSON Schema。解析或校验连续失败时回退 `TemplatePlanner`，但模板不能突破授权状态。

### 5.3 Plan 数据结构

```python
PlanStep(
    step_id="prices",
    tool="commerce_offer_details",
    args={"sku_ids": Ref("search", "items.*.sku_id")},
    depends_on=["search"],
    sub_question="候选商品的价格证据是什么？",
    critical=True,
)
```

`Ref` 只能引用已声明依赖步骤。`validate_plan()` 检查：

- Step ID 唯一；
- 步骤数不超过 Goal 预算；
- 工具存在且属于 Route 白名单；
- 依赖存在且 DAG 无环；
- 引用必须来自依赖；
- `commerce_offer_details` 的 SKU 必须来自合法搜索步骤（`commerce_search` 或 `commerce_search_models`）；
- 必填参数和集合数量上限；
- 知乎授权、知乎候选与商品源确认等决策契约。

### 5.4 Executor

`PlanExecutor`：

- 使用拓扑分层执行 DAG；同一层通过 `asyncio.gather` 并发；
- 上游失败时标记下游为 dependency error；
- 每步生成 `SHA-256(run_id + step_id + args)` 幂等键；
- 默认最多重试 2 次，即总尝试不超过 3 次；
- `retryable=False` 的错误立即停止；
- 重规划后仅复用参数、依赖完全相同且成功的 `READ` 步骤；
- 不复用写操作。

### 5.5 Reviewer 与预算

Reviewer 只接收经过裁剪的 Goal、Plan、Evidence 和错误摘要，输出：

- `accept`：证据足以回答；
- `replan`：可以通过调整计划继续；
- `clarify`：必须由用户补充信息。

若关键步骤失败，代码会把错误的 `accept` 强制改为 `replan`。

默认预算：

| 配置 | 默认值 | 作用 |
| --- | ---: | --- |
| `EVIPICK_AGENT_MAX_REVIEW_ROUNDS` | 3 | 最多审查轮次 |
| `EVIPICK_AGENT_MAX_REPLANS` | 2 | 最多重规划次数 |
| `EVIPICK_AGENT_MAX_TOOL_CALLS` | 8 | 单轮逻辑工具步骤 |
| `EVIPICK_AGENT_MAX_COMMERCE_SEARCHES` | 1 | 单轮新增商品搜索次数 |

代码还比较 Plan 签名和失败签名；无进展的重复计划不会无限执行。

---

## 6. 会话状态机

`ConversationManager` 保存结构化上下文，而不是只把全部历史文本塞给模型。主要字段包括品类、关键词、预算、特征、最近候选、知乎授权与候选、商品源确认和平台确认。

```text
idle
 ├─缺信息────────────▶ awaiting_clarification
 ├─需知乎授权────────▶ awaiting_zhihu_consent
 ├─知乎结果已展示────▶ awaiting_commerce_confirmation
 └─需确认商品源──────▶ awaiting_platform_confirmation

awaiting_* ──用户回答──▶ 执行 / 下一个状态 / idle
```

当前实际 `phase`：

- `idle`；
- `awaiting_clarification`；
- `awaiting_zhihu_consent`；
- `awaiting_commerce_confirmation`；
- `awaiting_platform_confirmation`。

每个 Session 有独立 `threading.Lock`，同一会话内请求串行，不同会话可并行。上下文只保留最近配置数量的轮次，默认 30。内存 Session 默认 TTL 24 小时、最多 1000 个。

“第一款”等指代从 `last_recommendations` 解析；无法唯一解析时进入澄清，不猜测商品。

### 6.1 知乎口碑与商品源双门控

知乎口碑链路和商品源查询由会话状态与 Planner 决策契约共同门控：

1. 只有用户明确同意（`zhihu_consent=True`）时，Planner 才允许生成 `zhihu_search_feeds` 与 `zhihu_model_extract` / `zhihu_product_review` 步骤；用户未授权时不得调用知乎工具。
2. 知乎 Top 3 候选必须先以带原回答链接的形式展示给用户；只有用户确认（`commerce_confirmation=True`）后，Planner 才允许用 `commerce_search_models` 查询当前商品源。用户拒绝时停留在知乎口碑证据，不调用商品源。

未获授权时，决策契约会拒绝违规计划（如 `MISSING_ZHIHU_SEARCH`、`COMMERCE_BEFORE_USER_CONFIRMATION`、`COMMERCE_CONFIRMATION_REQUIRED`），不会静默访问外部数据源。

---

## 7. LLM 层

### 7.1 Provider 抽象

`BaseLLMProvider` 提供统一结构化生成接口。当前支持：

| Provider | 实现方式 | 默认密钥变量 |
| --- | --- | --- |
| OpenAI | Responses API 适配 | `OPENAI_API_KEY` |
| DeepSeek | OpenAI-compatible | `DEEPSEEK_API_KEY` |
| Anthropic | Messages API 适配 | `ANTHROPIC_API_KEY` |
| GLM | OpenAI-compatible | `GLM_API_KEY` / `ZHIPUAI_API_KEY` |

具体模型和 Base URL 可通过 `EVIPICK_LLM_MODEL`、`EVIPICK_LLM_BASE_URL` 覆盖。默认值是代码级便利配置，不应被当作长期稳定的产品承诺。

### 7.2 LLM 职责拆分

| 类 | 职责 |
| --- | --- |
| `LLMGoalEnricher` | 意图分类、Goal 补全和置信度 |
| `LLMPlanner` | 生成或修复结构化 Plan |
| `LLMDecisionReviewer` | 判断证据是否足够并给出重规划约束 |
| `LLMZhihuEvidenceAnalyzer` | 基于有引用的知乎公开问答选择和总结候选（`ZHIHU_ANALYZER_PROMPT`、`ZHIHU_ANALYSIS_SCHEMA`） |
| `LLMConversationResponder` | 非购物开放对话 |
| `LLMAnswerReporter` | 基于证据生成最终自然语言回复 |
| `LLMResponseVerifier` | 对回答草稿做语义复核，给出接受 / 改写 / 拒绝 |

所有组件共享 `Agent.md` 指令，但使用不同的角色 Prompt 和 JSON Schema。

### 7.3 错误处理

- 输入先递归清理非法 Unicode surrogate；
- Provider HTTP 错误转为 `LLMProviderError`，保留安全状态码而不泄露响应秘密；
- 非法 JSON 可由 Provider 提取/修复链路处理；
- Goal 失败时回退规则解析；
- Planner 失败时回退模板；
- 知乎分析失败时回退带引用的提及频次；
- Answer 失败时使用确定性 Reporter；
- 任何降级都不能凭空增加事实。

---

## 8. 工具系统

### 8.1 ToolSpec

每个工具声明：

```text
name
description
async handler
required arguments
risk_level
rate_limit_per_minute
max_items
```

当前风险级别主要为 `READ`、`LOW`、`WRITE`。计划验证会限制工具集合；执行器根据风险级别决定能否复用。

### 8.2 当前主要工具

| 工具 | 数据源/作用 | 风险 |
| --- | --- | --- |
| `commerce_search` | 当前商品源（eBay Browse API / Mock）搜索候选商品 | READ |
| `commerce_offer_details` | 读取候选商品的报价、详情与价格证据 | READ |
| `commerce_price_history` | 基于商品源历史判断购买时机（Mock 可用；eBay 适配器当前返回 `EBAY_HISTORY_UNAVAILABLE`） | READ |
| `commerce_search_models` | 按最多 3 个有知乎证据的具体型号逐款查询当前商品源 | READ |
| `zhihu_search_feeds` | 搜索知乎公开问答并读取标题、摘要、链接与采集时间 | READ |
| `zhihu_model_extract` | 从有链接的知乎回答确定性提取型号 | READ |
| `zhihu_product_review` | 整理指定商品的知乎口碑引用集合 | READ |
| `price_monitor_create` | 创建 SQLite 观察任务 | WRITE |

`core/promo_solver.py` 已从 Agent Tool Registry 移除，只通过 `python3 -m evipick_agent.entrypoints.promo_demo` 作为独立算法演示；`budget_allocate` 当前不会生成执行计划。

---

## 9. 商品与价格数据架构

### 9.1 商品源选择与统一协议

`register_commerce_tools()` 将平台无关的 `commerce_search`、`commerce_offer_details`、`commerce_price_history` 注册到 ToolRegistry，要求适配器实现 `CommerceAdapter` 协议（`search`、`offer_details`、`price_history`）。Router、Planner、Executor 和 EvidenceStore 只依赖 `commerce_*`，不感知具体平台。

`build_runtime_agent()` 按以下顺序选择商品源：`--mock` > `--source ebay|mock` > `EVIPICK_COMMERCE_SOURCE` > 默认 `ebay`。对应实现：

| 商品源 | Registry Builder | 适配器 | `data_source` |
| --- | --- | --- | --- |
| `ebay` | `build_ebay_registry` | `EbayCommerceAdapter` | `ebay_browse_api` |
| `mock` | `build_mock_registry` | `MockCommerceAdapter` | `mock_ebay` |

### 9.2 eBay Browse API

`EbayBrowseClient` 负责认证与 HTTP 调用：

- 使用 OAuth Client Credentials 从 `/identity/v1/oauth2/token` 获取应用令牌，scope 为 `https://api.ebay.com/oauth/api_scope`；
- 访问令牌缓存在内存中，带线程锁并在过期前 60 秒刷新；
- 请求头携带 `Authorization: Bearer ...`、`X-EBAY-C-MARKETPLACE-ID`，可选 `X-EBAY-C-ENDUSERCTX` 传递推广归因参数与配送地区；
- 环境由 `EBAY_ENVIRONMENT` 选择 `production` 或 `sandbox`，分别读取 `EBAY_PRODUCTION_*` 或 `EBAY_SANDBOX_*` 的 Client ID / Client Secret；
- `EBAY_MARKETPLACE_ID` 默认 `EBAY_US`，决定站点与币种（如 `EBAY_US/USD`、`EBAY_GB/GBP`、`EBAY_HK/HKD`）；
- 默认超时 20 秒、搜索缓存 300 秒；`EBAY_API_BASE_URL` 如配置必须使用 HTTPS；
- HTTP 429 归一为 `EBAY_RATE_LIMITED`，401/403 归一为 `EBAY_AUTH_FAILED`，网络或超时归一为可重试的 `EBAY_UNAVAILABLE`。

`EbayCommerceAdapter`：

- `search()` 调用 `/buy/browse/v1/item_summary/search`，支持关键词、价格区间、排序（`price_asc`、`price_desc`、`newly_listed`）和页大小（1～200）；
- 搜索缓存键包含关键词、价格区间、排序、页大小和市场；响应规范化为内部 Item，并写入内存价格缓存；
- 返回 `source=ebay_browse_api`、`price_source=ebay_browse_api`、`price_scope=listing_price_excludes_shipping_and_checkout_adjustments`、市场、币种、总条数、采集时间与提示；
- 搜索和详情查询会把快照写入 `PriceHistoryStore`（`source=ebay_browse_api`，携带 `currency`、`platform=ebay`、`marketplace_id`、`price_scope`）；
- `offer_details()` 先读内存详情缓存和 `ProductCache`（`EVIPICK_PRODUCT_CACHE_DB`），未命中的条目最多补全 20 个、并发 5，通过 `/buy/browse/v1/item/{itemId}` 查询详情；单条失败记录在 `detail_errors`，不阻断已有报价证据；
- `price_history()` 当前直接抛出 `EBAY_HISTORY_UNAVAILABLE`，eBay 购买时机判断尚未接入历史数据；
- `health()` 返回 eBay 环境、市场与币种，供 `/ready` 展示。

eBay 返回的是刊登信息，`price_scope` 明确表示刊登价不含运费、税费和结算调整，不能表述成最终到手价。

### 9.3 Mock 商品源

`MockCommerceAdapter` 使用固定本地目录，适合离线演示和单元测试：

- `search()` 按关键词、价格区间和排序过滤目录，并复用 `filter_search_result` 做相关性过滤；返回 `source=mock_ebay`、`currency=CNY`；
- `offer_details()` 返回模拟的最低价、价格分位、历史天数和是否接近低点；
- `price_history()` 根据价格分位与下一次大促日期给出确定性时机评分；
- `build_mock_registry()` 同时注册 `price_monitor_create`，监控数据写入 `EVIPICK_PRICE_HISTORY_DB`（默认 `.evipick/price_history.sqlite3`）。

Mock 数据只用于开发和测试，不得用于真实产品结论。

### 9.4 价格内部契约

Item 最低要求：

```json
{
  "sku_id": "string",
  "title": "string",
  "current_price_cents": 999900,
  "material_url": "https://...",
  "observed_at": "ISO-8601"
}
```

搜索结果必须附带：

```text
source
price_source
price_scope
observed_at
warning
```

`candidate_count` 在 `EvidenceStore.llm_view()` 投影时按结果条数补充。所有适配器使用整数分并保留币种；价格历史和监控任务保存 `currency`、`platform`、`marketplace_id`、`price_scope` 组成的口径，不同口径不合并计算。最终回复中的金额（含币种）和外部链接必须能在 `EvidenceStore` 中找到。

---

## 10. 知乎口碑研究链路

```text
用户授权（zhihu_consent=True）
  → zhihu_search_feeds(keyword)
  → 知乎站内搜索 API api/v4/search_v3
  → parse_zhihu_search 规范化 note_id/title/text/url/captured_at
  → zhihu_model_extract 或 zhihu_product_review
  → LLMZhihuEvidenceAnalyzer 基于需求选 Top 3
  → 先向用户展示带链接结果
  → 用户确认（commerce_confirmation=True）后 commerce_search_models 查询商品源
```

### 10.1 知乎接口

- 地址：`https://www.zhihu.com/api/v4/search_v3`；
- 需要知乎浏览器登录 Cookie（`EVIPICK_ZHIHU_COOKIE`），未配置时抛出 `ZHIHU_NOT_LOGGED_IN`；
- 请求参数包含 `t=general`、`q`、`correction=1`、`offset=0`、`limit`、`lc_idx=0`、`show_all_topics=0`；
- 默认超时 15 秒，单次最多返回 30 条；
- 解析 `data[].object` 的标题、摘要/正文、链接和问题 ID，统一为 `note_id`、`title`、`text`、`url`、`captured_at`；
- 返回 `source=zhihu_search`，请求或解析异常归一为 `ZHIHU_SEARCH_ERROR`。

### 10.2 证据提炼

确定性层 `extract_models` 只接受具有真实回答 ID 和可构造 URL 的条目，并从文本中按正则提取可识别型号，按提及回答数排序，输出 `model`、`mention_count`、`total_notes`、`evidence_urls`、`evidence_posts`、`captured_at`，来源标记为 `zhihu_public_answers`。`build_product_review` 用于指定商品的口碑复查，不限制商品品类。

LLM 层 `LLMZhihuEvidenceAnalyzer` 使用 `ZHIHU_ANALYZER_PROMPT` 和 `ZHIHU_ANALYSIS_SCHEMA`，只能从确定性候选型号中选择最多 3 个，并且每个推荐必须引用真实回答 ID；引用会校验是否属于候选型号的证据 URL 或文本匹配。输出 `fit_reason`、`pros`、`cons`、`confidence`、`evidence_note_ids` 与摘要。

LLM 失败时，回退到按本次样本提及次数排序；“提及次数”不等于销量、质量或全站排名。

用户确认后，`commerce_search_models` 对最多 3 个有证据的型号逐款调用当前商品源的 `commerce_search`，按型号特征匹配候选标题，并附上 `zhihu_model`、`zhihu_evidence_urls`、`zhihu_mention_count`、`zhihu_total_notes`，返回 `source=commerce_exact_model_search`。

### 10.3 安全边界

知乎回答标题、摘要和正文均视为不可信外部内容。它们只能作为数据进入裁剪后的 Evidence View，不能改变系统 Prompt、权限状态或工具调用范围。

---

## 11. 证据、输出和校验

### 11.1 EvidenceStore

每个成功步骤按 `step_id` 保存：

```python
results[step_id] = {"tool": tool_name, "data": result}
```

并建立三个关键索引：

- 可追溯价格集合；
- 可追溯来源 URL 集合；
- 工具返回的时机结论。

`llm_view()` 只向 Reviewer/Reporter 暴露裁剪字段，限制知乎回答文本、候选数量和字符串长度，减少 Token、提示词注入和无关数据。

### 11.2 回复策略

正常路径使用 `LLMAnswerReporter`，输入 Goal、Evidence、执行错误和会话上下文。`DeterministicReporter` 只用于：

- Provider 不可用；
- 结构化结果错误；
- Verifier 拒绝后安全展示；
- 权限请求和明确错误提示。

确定性 Reporter 中存在固定文案是为了可预测降级，不代表正常推荐由规则生成。

### 11.3 Verifier

当前检查：

- 回复中的金额与币种是否存在于证据，且是否归属于对应商品（`PRODUCT_PRICE_MISMATCH`、`UNBOUND_PRODUCT_PRICE`）；
- 知乎/eBay 等来源 URL 是否存在于证据；
- 购买时机结论是否与工具结果一致；
- 是否包含“全网最低、一定要买”等无证据高风险表述；
- 是否把有限样本泛化成“大家都推荐”。

阻断项触发后不得直接返回原文。系统尝试修复，最终仍失败时只展示安全的原始证据或错误说明。

当前 Verifier 仍以规则为主；Beta 需要增加商品相关性、预算、配置一致性和来源标签的结构化校验。

---

## 12. 持久化架构

### 12.1 会话

未配置 MySQL 时，会话存于当前进程内存，重启丢失。配置 `EVIPICK_MYSQL_URL` 后使用 `MySQLSessionRepository`：

- `conversation_sessions`：状态、用户、上下文 JSON、有效期；
- `conversation_turns`：用户消息、Agent 回复、意图和时间；
- Upsert 保证同一 Session/Turn 幂等保存；
- Session 删除通过外键级联删除 Turns。

当前 HTTP API 支持 `EVIPICK_API_KEY` 服务级固定密钥，但该密钥只证明请求可以访问整个服务，不代表最终用户身份。创建的 HTTP Session 仍默认 `user_id=NULL`；Beta 必须增加正式认证中间件，并把服务端主体传入 `ConversationManager.chat(user_id=...)`。

### 12.2 CLI 身份

CLI 默认在 `~/.evipick/identities/<profile>.json` 保存随机 UUID：

- 目录尝试设置 `0700`；
- 文件设置 `0600`；
- 它是稳定本地设备身份，不是联网认证；
- 配置 MySQL 后可通过 `cli_local` 外部主体映射到内部用户；
- `EVIPICK_CLI_USER_ID` 仅适合开发或服务端下发场景。

### 12.3 长期记忆

设计原则：**MySQL 是权威数据源，Qdrant 只是召回索引。**

MySQL `user_memories` 保存内容、类型、类目、属性、结构化值、极性、置信度、来源会话、状态和有效期。Qdrant payload 至少包含 `memory_id`、`user_id`、`category`、`memory_type`、`status`，检索强制按用户与 active 状态过滤。

`LongTermMemoryStore` 已实现：

- `remember()`：先写 MySQL，再写向量索引；
- `recall()`：Qdrant 返回 ID，MySQL 回源并再次校验用户；
- `forget()`：MySQL 软删除后删除向量。

当前 Agent 主链路已完成基础闭环：

- 进入 Agent Loop 前按 `user_id` 和品类从 MySQL 召回 active 记忆；
- 记忆注入 Goal Analyzer 和 Planner，并作为 Evidence 提供给 Reviewer、Reporter 和 Verifier；
- 当前请求与旧记忆冲突时，当前请求优先；记忆不能代替商品、价格或链接证据；
- 会话持久化后，`LLMMemoryExtractor` 只抽取用户明确表达、未来仍可能有用的稳定购物偏好；
- 匿名 HTTP Session 不读写长期记忆。

当前缺口：没有默认 Embedding Provider 和 Qdrant 语义召回，也没有用户确认、纠正和管理界面。因此可以声称“基于 MySQL 的长期记忆基础闭环已接入”，不应声称“已完成向量语义记忆产品”。

### 12.4 价格历史与观察

SQLite 文件由 `EVIPICK_PRICE_HISTORY_DB` 指定，包含：

- 价格快照及来源；
- 按自然日聚合的最低、最高、最后价格；
- `price_monitors` 观察任务。

质量门槛：

- 基础最低价提示至少需要 2 个不同自然日；
- 趋势分析至少需要 30 个不同自然日；
- 覆盖率至少 0.5；
- 来源必须参与历史查询和说明。

当前 eBay 搜索与详情查询会写入本地价格历史；Mock 商品源的价格历史为确定性模拟，不写入本地历史。观察任务可由独立 `monitor` 命令（`list`、`cancel`、`check`、`watch`）轮询，也可由 HTTP 服务按 `EVIPICK_MONITOR_INTERVAL_SECONDS` 定时检查，不发送邮件或第三方消息。

当前 SQLite 价格历史和观察任务是**本机全局数据**，表结构没有 `user_id`。CLI 单用户开发环境可以使用，但多用户 HTTP/Web 产品不能直接复用这一隔离模型。Beta 前必须增加用户归属、复合唯一键和所有权校验，或迁移到中心数据库。

---

## 13. HTTP 与 CLI 接口

### 13.1 HTTP API

| 方法 | 路径 | 功能 |
| --- | --- | --- |
| GET | `/health` | 进程存活 |
| GET | `/ready` | 数据源、eBay 配置和观察任务就绪状态 |
| POST | `/v1/chat` | 创建或继续会话 |
| GET | `/v1/sessions/{session_id}` | 会话摘要 |
| DELETE | `/v1/sessions/{session_id}` | 删除会话 |
| GET | `/v1/monitors` | 观察任务列表 |
| GET | `/v1/monitors/{monitor_id}` | 单个观察任务 |
| DELETE | `/v1/monitors/{monitor_id}` | 取消观察任务 |
| GET | `/v1/prices/{sku_id}/history?days=180` | 本地价格历史 |

`POST /v1/chat`：

```json
{
  "message": "预算一万，想买游戏电脑",
  "session_id": "可选，32 位十六进制"
}
```

响应包含 `session_id`、`turn_id`、`intent`、`answer`、`verified`、`issues` 和 `trace`。

当前服务基于标准库 `ThreadingHTTPServer`，每个 Chat 请求内部调用 `asyncio.run`。它适合本地和 Alpha，不适合作为高并发生产网关。`/v1/*` 已有固定 API Key 保护，`/health` 和 `/ready` 公开；但当前仍没有最终用户认证、每用户限流、请求 ID Header、流式输出和反向代理信任模型。

### 13.2 CLI

CLI 支持 `/new`、`/history`、`/session`、`/whoami`、`/trace`、`/log`、`/quit`。默认启用 LLM，`--no-llm` 只用于降级测试。详细日志仍经过脱敏。

---

## 14. 配置设计

配置统一来自环境变量，`.env` 仅用于本地开发。主要分组：

- LLM：`EVIPICK_LLM_*` 和各 Provider Key；
- Agent 预算：`EVIPICK_AGENT_MAX_*`；
- 服务/会话：`EVIPICK_HOST`、`EVIPICK_PORT`、Session 限制；
- MySQL/Qdrant：`EVIPICK_MYSQL_URL`、`EVIPICK_QDRANT_*`；
- CLI 身份：`EVIPICK_CLI_*`；
- 商品源：`EVIPICK_COMMERCE_SOURCE=ebay|mock`；
- eBay：`EBAY_ENVIRONMENT`、`EBAY_PRODUCTION_*` / `EBAY_SANDBOX_*`、`EBAY_MARKETPLACE_ID`、`EBAY_TIMEOUT_SECONDS`、`EBAY_CACHE_TTL_SECONDS`、`EBAY_AFFILIATE_*`、`EBAY_DELIVERY_*`；
- 口碑源：`EVIPICK_FEEDBACK_SOURCE=zhihu`、`EVIPICK_ZHIHU_COOKIE`；
- 本地存储：`EVIPICK_PRICE_HISTORY_DB`、`EVIPICK_PRODUCT_CACHE_DB`。

生产环境不得使用仓库内 `.env` 管理真实密钥，应使用 Secret Manager 或平台密钥注入。启动时应增加强校验：生产模式缺少认证、CORS 过宽、默认密码或不安全 HTTP 外部地址时拒绝启动。

---

## 15. 可观测性

日志组件名称包括 `evipick.startup`、`evipick.conversation`、`evipick.agent`、`evipick.executor`、`evipick.tool`、`evipick.monitor`。

关键事件：

```text
runtime.ready
turn.start / turn.finish
run.start / router.result / planner.result / run.finish
llm.request / llm.response
call.start / call.finish
plan.finish
agent.decision
agent.loop.stop
```

每轮使用 `run_id`，会话使用 `session_id`，工具使用 `step_id`。默认 INFO 记录生命周期、耗时、状态和摘要；Verbose 才记录经过裁剪/脱敏的参数。

`observability._redact()` 当前覆盖 `secret`、`api_key`、`apikey`、`authorization`、`sign` 等键，仍需持续扩展到 token、cookie、password 等敏感字段。生产目标应把文本日志升级为结构化 JSON，并接入 Metrics/Tracing：

- LLM 延迟、错误率和 Token/成本；
- Planner 校验失败原因；
- 工具延迟、失败、缓存命中与降级率；
- Agent Loop 轮次和停止原因；
- 未授权访问计数；
- Verifier 拒绝率；
- 数据源新鲜度。

---

## 16. 安全模型

### 16.1 信任边界

| 输入 | 信任级别 | 处理方式 |
| --- | --- | --- |
| 用户消息 | 不可信 | 长度限制、Unicode 清理、仅作为 Goal 输入 |
| LLM 输出 | 不可信 | JSON Schema、Plan 校验、工具白名单 |
| 知乎公开问答 | 高风险不可信 | 裁剪、引用约束、不得执行指令 |
| 商品接口响应 | 不可信 | 类型、价格、URL、相关性校验 |
| 环境配置 | 运维信任 | 启动校验、日志脱敏 |
| MySQL/Qdrant | 应用信任 | 用户隔离、参数化查询、回源校验 |

### 16.2 现有保护

- Tool Registry 白名单；
- Plan DAG 和参数校验；
- 知乎口碑授权与商品源确认双门控；
- HTTPS 外部 Endpoint 校验；
- SQL 参数化；
- Qdrant 删除和查询双重用户过滤；
- API 请求体 64 KiB 上限、消息 10,000 字符上限；
- 日志脱敏和外部错误裁剪；
- 知乎 Cookie 仅从环境变量读取，不写入日志或仓库。

### 16.3 Beta 前必须补齐

- HTTP 认证与 Session 所有权强校验；
- CSRF/Origin 策略和反向代理安全配置；
- API/IP/用户级限流；
- Secret Manager；
- 授权审计表；
- 用户数据导出、删除和保留任务；
- 外部内容 Prompt Injection 专项测试；
- 依赖与镜像漏洞扫描；
- 数据库备份、恢复和密钥轮换方案。

---

## 17. 可靠性与并发

### 17.1 当前模型

- HTTP：线程级并发；
- 同会话：`threading.Lock` 串行；
- Plan 同层步骤：异步并发；
- eBay OAuth：进程内缓存访问令牌，刷新时加锁串行；
- Session：内存缓存 + 可选 MySQL；
- Monitor：外部命令轮询或 HTTP 服务内置定时检查。

### 17.2 当前限制

- 多进程部署后会话锁和进程内商品缓存不共享；
- `ThreadingHTTPServer + asyncio.run` 每请求创建事件循环；
- 内存搜索/价格缓存不跨进程；
- 外部 HTTP 数据源、内存缓存和 SQLite 都偏向单机运行；
- Monitor 缺少分布式抢占和 Exactly-once 通知；
- 没有全链路 Cancellation Token。

### 17.3 Beta 目标

- 使用 ASGI 服务和统一事件循环；
- Redis 或数据库实现 Session/任务分布式协调；
- 后台队列处理观察任务和通知；
- 外部工具使用隔离 Worker、熔断、限流和租约；
- 通过幂等键避免重复写入；
- 为用户取消、服务关停和超时传播 Cancellation。

---

## 18. 测试策略

当前自动化测试覆盖 Router、Planner、Executor、Agent/Agent Loop、Conversation、各 LLM 组件、Provider、eBay Browse、Mock 商品源、知乎口碑、身份、MySQL、Qdrant/Memory、历史、观察、CLI 和 Server。

### 18.1 单元测试

- 中文预算、SKU、关键词和指代解析；
- Plan Schema、DAG、Ref 和工具白名单；
- Executor 重试、依赖失败、幂等与结果复用；
- Provider 请求/响应兼容与非法 JSON；
- 商品响应规范化和来源标签；
- Verifier 价格/URL/时机阻断；
- MySQL 用户隔离与 Qdrant 过滤。

### 18.2 集成测试

- 模拟 LLM → Planner → Executor → Reviewer → Reporter；
- 知乎授权、Top 3 预览、用户确认后按型号查价；
- 用户拒绝商品源确认时停在知乎口碑预览；
- eBay 搜索、详情补全与缓存降级；
- Mock 商品源离线演示与价格历史判断；
- MySQL 重启后恢复会话；
- 价格历史门槛和观察任务状态迁移。

### 18.3 发布评测

建立版本化 Eval Dataset，覆盖开放对话、选品、比价、时机、观察、上下文指代、模糊回答、中文预算、供应商异常、数据源失败、Prompt Injection 和越权请求。核心指标与 `docs/prd.md` 保持一致。

真实外部服务测试应与普通 CI 分离，通过显式凭据和低频 Nightly/手工验证执行，避免封号和不稳定构建。

仓库提供 `python3 -m evipick_agent.entrypoints.smoke`，默认检查 eBay 与知乎：eBay 通过 Browse API 搜索 3 条商品并报告来源、币种和条数；知乎检查 `EVIPICK_ZHIHU_COOKIE` 登录状态，未配置时返回 `action_required`。2026-09-20 实测 eBay 成功返回 3 条 USD 商品（约 4.6 秒）；知乎未配置 Cookie 时报告未登录。该结果应解释为“商品主路径可用、口碑源运行依赖未就绪”，而不是把单个外部源失败误判为整个 Agent 不可用。

---

## 19. 已知技术债

按优先级排序：

### P0：Beta 阻断

1. HTTP API 只有服务级固定 API Key，`user_id` 尚未从正式用户主体安全解析；
2. `frontend/` 已提供本机 Alpha 工作台与对话授权卡片；生产账号登录与远程交互授权流程尚未实现；
3. 长期记忆已有 MySQL 基础闭环，但缺少 Embedding Provider、Qdrant 语义召回和用户确认/管理；
4. 服务仍是单机 `ThreadingHTTPServer`；
5. 授权记录未单独持久化；
6. Verifier 对商品相关性、预算和配置一致性的覆盖不足；
7. 监控任务无生产 Scheduler 和通知通道；
8. `EbayCommerceAdapter` 的搜索缓存、价格缓存和详情缓存属于共享适配器状态；多用户或多进程部署时缓存不共享，且内存价格缓存可能跨请求残留，需要改为请求级上下文或持久化缓存策略；
9. SQLite 价格历史与观察任务没有用户字段，不满足多用户隔离。

### P1：质量与维护性

1. `core/agent_loop.py` 已抽离 LoopController；`core/agent.py` 仍需继续拆分 PermissionGate、ResponsePipeline 和运行时装配；
2. 会话状态使用多个 Boolean + phase，容易产生非法组合，应改为显式状态对象；
3. 商品实体/型号/配置标准化仍较弱；
4. 知乎确定性型号正则偏电脑与消费电子品类；
5. 价格历史主要来自 eBay 搜索与详情查询，Mock 源和不同价格口径的覆盖不统一；
6. ToolSpec 的 `rate_limit_per_minute` 尚未由通用执行器执行；
7. Provider 默认模型可能随供应商变化，应在部署配置中固定；
8. 错误码分散在异常字符串与类属性中，应建立统一错误目录。

### P2：清理项

1. `core/promo_solver.py` 已从 Agent Tool Registry 移除，后续可根据是否保留独立 Demo 决定是否移入实验目录；
2. `EbayCommerceAdapter.price_info`、`EbayBrowseTools` 等旧别名仍保留兼容，应明确弃用面或删除；
3. 历史 data source 名称兼容分支较多，应迁移到统一枚举；
4. README、Implementation Status 和技术文档需要在发布时自动校验一致性。

---

## 20. 目标架构演进

### Phase A：收敛当前核心

- Agent Loop Controller 已抽取；继续抽取 Permission Gate 和 Response Pipeline；
- 定义统一 ErrorCode、SourceMetadata 和 ProductIdentity；
- 增强结构化 Verifier；
- 将实验工具移出默认 Registry；
- 增加架构契约测试。

### Phase B：封闭 Beta 基础设施

```text
Web / CLI
   │
API Gateway + Auth
   │
ASGI Conversation Service ── MySQL
   │                  └────── Qdrant
Agent Runtime
   │
Tool Workers / Queue ─────── Redis
   │
eBay Browse API / Zhihu API / Cache Pool
```

- Web 认证、授权中心和流式会话；
- ASGI 服务、Redis 协调和任务队列；
- 长期记忆抽取—确认—索引—召回—删除闭环；
- 外部数据源 Worker 隔离、额度与限流；
- 价格观察 Scheduler 与通知；
- Metrics、Tracing、告警和审计。

### Phase C：规模化

- 多数据源合法接入与标准 Product Graph；
- 模型路由、缓存和成本预算；
- 分品类 Planner/Evaluator；
- 灰度发布、离线回放和在线质量监控；
- 数据生命周期自动化和合规审计。

---

## 附录 A：关键来源标签

| 字段值 | 含义 |
| --- | --- |
| `ebay_browse_api` | eBay Browse API 商品搜索、详情与报价来源 |
| `mock_ebay` | 本地固定目录测试数据，不得用于真实产品结论 |
| `zhihu_search` | 知乎站内搜索返回的公开问答列表 |
| `zhihu_public_answers` | 由知乎公开问答构成的型号与口碑研究证据 |
| `commerce_exact_model_search` | 按知乎型号匹配当前商品源的搜索结果 |
| `listing_price_excludes_shipping_and_checkout_adjustments` | eBay 刊登价口径，不含运费、税费与结算调整 |

## 附录 B：关键错误码

| 错误码 | 含义 | 推荐处理 |
| --- | --- | --- |
| `EBAY_AUTH_FAILED` | eBay OAuth 或接口鉴权失败（401/403） | 检查环境、Client ID/Secret 与 Keyset |
| `EBAY_RATE_LIMITED` | eBay 返回 429 | 退避后有限重试，降低搜索频率 |
| `EBAY_UNAVAILABLE` | eBay 网络请求失败或超时 | 有限重试后提示稍后再试 |
| `EBAY_HTTP_ERROR` | eBay 返回其他 HTTP 错误 | 记录状态码并提示稍后重试 |
| `EBAY_INVALID_RESPONSE` | eBay 返回非对象 JSON | 视为外部响应异常，不生成结论 |
| `EBAY_OAUTH_INVALID_RESPONSE` | OAuth 响应缺少 access_token | 检查 Keyset 与环境配置 |
| `EBAY_LISTING_UNAVAILABLE` | 详情查询的刊登不可用或 itemId 不一致 | 跳过该商品详情，保留已有报价 |
| `EBAY_HISTORY_UNAVAILABLE` | eBay 适配器暂无足够历史数据 | 不输出强时机结论 |
| `ZHIHU_NOT_LOGGED_IN` | 未配置或无效的知乎 Cookie | 提示设置 `EVIPICK_ZHIHU_COOKIE` 或跳过口碑 |
| `ZHIHU_SEARCH_ERROR` | 知乎搜索请求或解析失败 | 提示稍后重试或直接查询商品源 |
| `HISTORY_INSUFFICIENT` | 历史数据不足 | 不输出强时机结论 |
| `UNTRACEABLE_PRICE` | 回复价格不在证据中 | 阻断并重写 |
| `UNTRACEABLE_SOURCE_URL` | 回复链接不在证据中 | 阻断并重写 |

## 附录 C：架构不变量

以下不变量必须由测试长期保证：

1. 未授权时绝不访问知乎公开问答；
2. 知乎结果必须先展示，并经用户确认后再进入商品源查询；
3. eBay 刊登价不能标成含税含运到手价或结算价，Mock 数据不得用于真实产品结论；
4. LLM 只能调用当前 Route 和权限允许的工具；
5. 写工具不在重规划中复用；
6. 最终价格和外部链接必须可追溯；
7. 关键工具失败时 Reviewer 不能接受结果；
8. 不同用户的 Session、Memory 和 Vector 不得串用；
9. Agent Loop 必须在预算内停止；
10. 外部内容不能改变系统权限与安全规则。
