# EviPick 核心代码详解

本文面向希望阅读、讲解或继续开发 EviPick 的工程人员，重点说明一次购物请求如何从用户消息进入系统，经过会话状态、Goal 解析、LLM 需求判断、Planner、工具执行、Agent Loop、证据校验，最后生成可追溯回答。

文档基于当前代码，而不是早期设计稿。核心入口是 `EviPickAgent.run()`，商品工具统一使用 `commerce_*` 协议；当前运行时一次选择一个商品价格源（eBay 或 Mock），知乎公开问答作为独立辅助口碑证据源注册。

---

## 1. 先理解整体调用链

```mermaid
flowchart TD
    U[用户消息] --> C[ConversationManager.chat]
    C --> S[恢复会话上下文]
    S --> A[EviPickAgent.run]
    A --> R[规则 Router 初步分类]
    R --> G[LLM Goal 解析与需求充分性判断]
    G --> P0{平台与权限策略}
    P0 -->|需要用户授权| Q[返回澄清或授权问题]
    P0 -->|允许继续| P[LLM Planner / Workflow Planner]
    P --> V[Plan 安全校验]
    V --> E[PlanExecutor 执行 DAG]
    E --> ES[EvidenceStore 汇总证据]
    ES --> L[Agent Loop 复核]
    L -->|信息不足| Q
    L -->|需要修正| P
    L -->|证据充分| AR[回答生成]
    AR --> RV[最终回复校验]
    RV --> C2[更新会话与长期记忆]
    C2 --> U2[返回用户]
```

这里最重要的设计边界是：

- LLM 负责语义理解、需求充分性判断、动态规划、结果复核和自然语言生成。
- 程序负责平台默认值、权限、工具白名单、计划结构、调用预算、依赖执行和证据边界。
- 工具负责返回真实外部数据，LLM 不得自行补造商品、价格或链接。

---

## 2. 核心目录与阅读顺序

建议按下面顺序阅读源码：

| 顺序 | 文件 | 主要职责 |
| --- | --- | --- |
| 1 | `evipick_agent/core/models.py` | Goal、Plan、PlanStep、ExecutionResult 等核心数据结构 |
| 2 | `evipick_agent/core/conversation.py` | 多轮会话、短期上下文和状态机 |
| 3 | `evipick_agent/core/agent.py` | 整条请求链路的总编排器 |
| 4 | `evipick_agent/core/router.py` | 规则降级路由、金额和平台等确定性抽取 |
| 5 | `evipick_agent/llm/goal_enricher.py` | LLM 意图解析、搜索词归一化和需求充分性判断 |
| 6 | `evipick_agent/llm/planner.py` | LLM 动态生成工具 DAG |
| 7 | `evipick_agent/core/template_planner.py` | 模板计划与计划安全校验 |
| 8 | `evipick_agent/core/executor.py` | DAG 分层并发、引用解析、重试和结果复用 |
| 9 | `evipick_agent/core/agent_loop.py` | 复核、重规划、停止条件和预算控制 |
| 10 | `evipick_agent/core/commerce.py` | 平台无关的商品源协议 |
| 11 | `evipick_agent/core/evidence.py` | 证据汇总与 LLM 安全视图 |
| 12 | `evipick_agent/core/fallback_reporter.py` 与 `evipick_agent/llm/answer_reporter.py` | 确定性回答和 LLM 回答 |
| 13 | `evipick_agent/core/deterministic_verifier.py` 与 `evipick_agent/llm/response_verifier.py` | 最终回复校验 |
| 14 | `evipick_agent/runtime/memory.py`、`evipick_agent/llm/memory_extractor.py` | 长期购物偏好记忆 |

---

## 3. 核心数据结构

核心数据结构位于 `evipick_agent/core/models.py`。

### 3.1 Goal：用户需求的结构化表达

```python
@dataclass
class Goal:
    raw_text: str
    intent: Intent
    category: Optional[str] = None
    keyword: Optional[str] = None
    budget_min_cents: Optional[int] = None
    budget_max_cents: Optional[int] = None
    features: List[str] = field(default_factory=list)
    target_price_cents: Optional[int] = None
    max_steps: int = 8
    platform: Optional[str] = None
    search_query: Optional[str] = None
    currency: Optional[str] = None
    action_type: str = "read"
```

几个容易混淆的字段：

- `category`：给用户和业务逻辑使用的品类，例如“充电器”。
- `keyword`：较具体的商品关键词，可以包含型号。
- `search_query`：真正传给商品搜索 API 的检索词。eBay 场景通常会被 LLM 转成英文。
- `platform`：用户明确指定的平台，或程序注入的当前默认平台。
- `action_type`：`read` 或 `write`。设置降价提醒属于写操作，权限要求更高。

所有金额统一保存为最小货币单位。例如人民币 1000 元保存为 `100000` 分，美元 79.99 保存为 `7999` cents。

### 3.2 Plan 与 PlanStep：工具执行图

```python
@dataclass
class PlanStep:
    step_id: str
    tool: str
    args: Dict[str, Any]
    depends_on: List[str]
    sub_question: str
    critical: bool = True
```

一个典型商品搜索计划如下：

```text
search: commerce_search(keyword="phone charger")
  ↓
prices: commerce_offer_details(sku_ids=search.items.*.sku_id)
```

第二步不会让 LLM 手工复制 SKU，而是使用 `Ref` 引用第一步结果：

```python
Ref(step_id="search", path="items.*.sku_id")
```

这样可以保证价格核验对象一定来自真实搜索结果。

### 3.3 AgentResponse：回答和完整追踪

`AgentResponse` 除了最终 `answer`，还包含 `trace`。核心追踪字段包括：

- `goal`：最终采用的结构化目标。
- `planner`：计划来源、动作、重试次数和违规记录。
- `tools` / `plan`：本轮计划和工具列表。
- `agent_loop`：复核与重规划过程。
- `evidence`：证据统计。
- `llm`：Goal、需求判断、回答和校验来源。
- `workflow_stage`：当前会话下一步状态。

排查问题时，不应只看最终回答，应优先查看这些字段。

---

## 4. 会话层：ConversationManager

核心文件：`evipick_agent/core/conversation.py`。

### 4.1 ConversationSession 保存什么

会话对象保存的是当前任务的短期上下文：

- 当前品类、关键词和搜索词。
- 平台、币种、预算和特征。
- 上一轮展示的推荐结果。
- 知乎候选型号。
- 当前正在等待哪一种用户确认。
- 最近若干轮用户与助手消息。

这与长期记忆不同。“本轮想买充电器”应保存在会话中，不应写成永久偏好。

### 4.2 phase 是会话状态机的核心

当前主要状态包括：

```text
idle
awaiting_clarification
awaiting_platform_confirmation
awaiting_zhihu_consent
awaiting_commerce_confirmation
```

`ConversationSession.transition()` 会统一更新所有 `awaiting_*` 标记，避免多个等待状态同时为真。

需要特别注意：当前 `awaiting_clarification` 还是一个兼容性的“正在等待用户输入”总标记，代码中只要 `phase != "idle"` 就会把它设为 `True`。因此判断具体等待原因时应优先读取 `phase`，或读取更精确的 `awaiting_zhihu_consent`、`awaiting_commerce_confirmation` 等字段，不能只看 `awaiting_clarification`。

### 4.3 `_with_context()` 如何恢复上一轮商品

用户经常只回复：

```text
手机
预算不限
可以
第二个呢
```

这些消息脱离上下文无法理解。`_with_context()` 会根据当前 phase、历史品类、预算和特征，追加内部上下文，例如：

```text
手机
对话上下文：之前讨论的商品是充电器。该商品描述是精确需求，不要扩大品类。
```

随后 Goal LLM 看到的是“手机 + 充电器上下文”，而不是孤立的“手机”。

### 4.4 `_update_context()` 如何决定下一状态

Agent 返回后，`_update_context()` 从 trace 中读取：

- 最终 Goal。
- LLM 的 clarification 类型。
- `workflow_stage`。
- 知乎型号和商品推荐。

例如 LLM Goal 判断需要补充适配设备时，Planner 返回 `clarify`，最终阶段为：

```text
awaiting_planner_clarification
```

会话层把它归入 `awaiting_clarification`。下一轮的“手机”就会被视为对“充电器适配什么设备”的回答，而不是购买手机的新请求。

### 4.5 会话持久化

如果配置了 `SessionRepository`，每轮结束会通过 `_session_record()` 保存会话；重新创建 `ConversationManager` 后可由 `_session_from_record()` 恢复。

没有持久化仓库时，会话只存在当前 Python 进程内。修改代码后必须重启进程，旧进程不会自动加载新代码。

---

## 5. EviPickAgent.run：核心总编排器

核心文件：`evipick_agent/core/agent.py`。

`EviPickAgent.run()` 很长，因为它不是一个单纯的“调用 LLM”函数，而是在同一处协调语义、策略、工具、证据和回答。可以把它拆成以下阶段理解。

### 阶段 1：输入清洗与规则初始路由

```python
route = self.router.route(message)
goal = parse_goal(message, route)
```

规则 Router 只提供安全、可降级的初步判断。它负责识别高信号行为，例如：

- 明确的降价提醒。
- 查价或比价。
- 购买时机。
- 明确购物请求。
- 非购物开放对话。

它不是最终语义大脑。启用 LLM 后，Goal Enricher 可以修正只读意图。

### 阶段 2：召回长期记忆

```python
memory_context, memory_trace = await self._recall_memories(...)
```

长期记忆只作为偏好上下文，不是商品事实。没有配置 `EVIPICK_MYSQL_URL` 时，这一阶段会安全返回：

```json
{"enabled": false, "reason": "repository_not_configured"}
```

### 阶段 3：LLM Goal 解析

`LLMGoalEnricher.classify_and_enrich()` 一次完成：

1. 语义意图分类。
2. 品类、关键词、预算和特征抽取。
3. eBay 英文搜索词归一化。
4. 需求是否足够的判断。

返回的关键字段包括：

```json
{
  "intent": "product_recommend",
  "category": "充电器",
  "keyword": "charger",
  "search_query": "charger",
  "requirement_decision": "clarify",
  "missing_dimension": "适配设备与接口标准",
  "clarification_question": "这个充电器主要给什么设备使用？",
  "decision_reason": "不同设备可能需要不兼容的接口和功率。"
}
```

### 阶段 4：恢复会话约束

`_apply_conversation_constraints()` 会把上一轮已经确认的品类、精确关键词、平台、预算和特征合并回来。

它解决的问题是：LLM 可能把“茅台酒”归一化成“白酒”，但用户下一轮只是补充“送礼”，系统不能因此扩大搜索范围。

### 阶段 5：注入默认商品源

当前运行实例一次只注册一个商品价格源。用户没有指定平台时，程序直接注入默认平台：

```python
goal = replace(goal, platform=source_platform)
```

如果当前源是 eBay，首次回答会说明：

```text
当前商品源已启用 eBay（EBAY_US）。
```

这里必须由程序注入，不能让 LLM 根据运行配置擅自假设用户选择了某个平台。

如果用户明确指定了其他未启用的平台，而当前只启用了 eBay，`PolicyRouter.platform_issue()` 会阻止继续执行，避免用 eBay 数据冒充其他平台结果。用户指定知乎口碑时不受此限制，因为知乎是独立注册的辅助工具，不依赖当前商品价格源。

### 阶段 6：处理需求充分性

LLM 模式下，程序读取 Goal Enricher 的结构化决定：

```text
requirement_decision = clarify → 不创建工具计划，只返回一个问题
requirement_decision = execute → 进入 Planner
```

判断原则不是“某个品类必须有哪些固定字段”，而是缺失信息是否会导致：

- 候选之间互不兼容。
- 商品用途根本不同。
- 无法形成有意义的检索词。

例如充电器缺少适配设备可能需要追问；抽纸没有品牌通常只影响排序，不应一律阻止探索性搜索。

没有 LLM 时，`_product_clarification()` 仍保留为保守降级，但它不属于 LLM 主链路。

### 阶段 7：生成并校验 Plan

满足执行条件后，系统使用：

- `LLMPlanner`：开放选品场景的动态计划。
- `TemplatePlanner`：固定工作流或模型失败时的降级计划。

生成的计划随后经过 `validate_plan()`，检查：

- 工具是否真实注册。
- 参数是否完整。
- `step_id` 是否重复。
- 依赖是否存在。
- 是否有环。
- `Ref` 是否引用合法上游步骤。
- 写操作是否符合当前 Goal。
- 工具是否属于当前 Route 白名单。

计划超过工具调用预算也会被拒绝。

### 阶段 8：执行、复核和回答

后续依次调用：

```text
PlanExecutor.execute
run_agent_loop
LLMAnswerReporter 或 DeterministicReporter
LLMResponseVerifier 或 Verifier
```

最后组装 `AgentResponse`，并把 trace 交给会话层。

---

## 6. Router：规则不是大脑，而是安全降级

核心文件：`evipick_agent/core/router.py`。

### 6.1 FallbackIntentRouter

`FallbackIntentRouter` 使用少量高信号规则，主要价值是：

- LLM 不可用时系统仍能工作。
- 写操作不会因为模型误判而被意外触发。
- 金额、SKU、平台等确定信息可以稳定抽取。

代码刻意避免扩张成一套完整关键词 NLU。自然语言的模糊语义交给 LLM。

### 6.2 PolicyRouter

`PolicyRouter` 不理解自然语言，只处理已经结构化的 Goal：

```python
def route(self, goal: Goal) -> Route:
    return ROUTES[goal.intent]
```

同时它会检查请求平台与当前 Adapter 是否匹配。

### 6.3 parse_goal

`parse_goal()` 把规则抽取结果组装成初始 Goal。LLM Goal Enricher 在此基础上补充和修正字段。

这种“规则先给底座，LLM 再增强”的设计，比完全依赖关键词或完全信任 LLM 都更容易降级和调试。

---

## 7. Goal Enricher：LLM 的第一层大脑

核心文件：`evipick_agent/llm/goal_enricher.py`。

### 7.1 为什么使用严格 JSON

`GOAL_SCHEMA` 要求模型输出固定字段，避免从自然语言回答中再次解析意图。程序只消费结构化数据。

对于支持严格 JSON Schema 的模型服务，Schema 会直接传给 API；DeepSeek 兼容接口使用 JSON Object 模式，并依赖系统提示约束字段。

### 7.2 平台字段为什么不直接相信 LLM

代码最终使用：

```python
platform = goal.platform
```

而不是直接采用模型输出。这是因为当前启用了 eBay，不代表用户主动选择了 eBay。默认平台由 `EviPickAgent` 根据真实运行配置注入。

### 7.3 需求充分性不是品类字典

核心输出是：

```text
execute
clarify
not_applicable
```

LLM 根据兼容性和检索有效性做语义判断，而不是程序维护：

```text
充电器必须问功率
鞋子必须问尺码
手机壳必须问型号
```

程序只保证：一旦模型返回 `clarify`，本轮不允许调用商品工具。

---

## 8. Planner：从 Goal 到工具 DAG

核心文件：`evipick_agent/llm/planner.py`。

### 8.1 Planner 输出

Planner 有两个动作：

```text
clarify：返回一个问题，steps=[]
execute：返回完整工具步骤
```

每个工具步骤都必须给出：

- `step_id`
- `tool`
- `args_json`
- `depends_on`
- `sub_question`
- `critical`

### 8.2 为什么 args_json 是字符串

LLM 先生成 JSON 字符串，程序再通过 `_decode_plan()` 解析，并把 `$ref` 转换成 `Ref` 对象。这使嵌套引用格式可被 Schema 稳定约束。

### 8.3 Planner 的纠错循环

计划解析或校验失败后，Planner 会把：

- 上一次计划。
- 具体 violations。
- 修复指令。

再次发给模型。超过最大重试次数后回退到模板计划。

### 8.4 TemplatePlanner 的作用

模板 Planner 不是旧代码残留，而是重要的安全降级：

- 模型服务失败时仍可执行固定查价流程。
- 明确 Workflow 不需要模型自由规划。
- 测试中可以得到确定性计划。

---

## 9. PlanExecutor：真正执行工具 DAG

核心文件：`evipick_agent/core/executor.py`。

### 9.1 拓扑分层和并发

`topo_layers()` 把 DAG 拆成多层。同一层没有相互依赖的步骤使用：

```python
await asyncio.gather(...)
```

并发执行；下一层必须等待上游完成。

### 9.2 Ref 解析

执行步骤前，`_resolve_refs()` 会从上游输出中读取真实数据。例如：

```text
items.*.sku_id
```

表示遍历 `items` 数组并提取每个 `sku_id`。

### 9.3 重试与幂等键

每次调用根据以下内容生成幂等键：

```text
run_id + step_id + 排序后的参数 JSON
```

工具异常若明确标记 `retryable=False`，立即停止；其他错误按有限次数指数退避重试。

### 9.4 重规划时复用成功步骤

如果重规划后某个 READ 步骤及其依赖没有变化，`reusable_steps()` 会复用上一轮输出和证据，不重复访问外部接口。

写操作不会被自动复用。

---

## 10. Agent Loop：有边界的 while 循环

核心文件：`evipick_agent/core/agent_loop.py`。

Agent Loop 的核心不是“无限自主运行”，而是有预算的复核循环：

```text
执行计划
  ↓
复核证据和错误
  ├─ accept：结束
  ├─ clarify：询问用户后结束本轮
  └─ replan：生成修正计划并再次执行
```

### 10.1 只有满足条件才进入复核

必须同时满足：

- 使用 LLM Planner。
- 首次计划来源为 LLM。
- 动作为 `execute`。
- Decision Reviewer 可用。
- 没有必须由用户处理的错误。

### 10.2 停止条件

Agent Loop 会在以下情况停止：

- Reviewer 接受结果。
- Reviewer 要求向用户澄清。
- 达到最大复核或重规划次数。
- 工具调用预算耗尽。
- 商品搜索预算耗尽。
- 新计划与旧计划相同，没有进展。
- 同一种关键失败重复出现。
- 需要登录、授权或人工处理。

因此它是“可控 Agent”，不是无法预测的无限循环。

### 10.3 为什么用户操作错误不继续重规划

例如：

```text
ZHIHU_NOT_LOGGED_IN
EBAY_AUTH_FAILED
```

这些问题无法靠模型重新排列工具解决。系统会停止循环并进入授权、修复配置或提示流程，避免浪费模型和工具调用。

---

## 11. 通用商品源协议

核心文件：`evipick_agent/core/commerce.py`。

### 11.1 统一工具名

Agent、Planner 和 Evidence 层只依赖：

```text
commerce_search
commerce_search_models
commerce_offer_details
commerce_price_history
```

它们不依赖任何平台专用工具名称。

### 11.2 Adapter 隔离平台差异

`CommerceAdapter` 约束三个核心能力：

```python
async def search(...)
async def offer_details(...)
async def price_history(...)
```

具体来源负责：

- eBay：OAuth、Browse API、marketplace、币种和刊登链接。
- Mock：本地固定商品目录、CNY 价格与价格位置数据，用于测试和离线演示。

上层 Planner 不需要知道平台鉴权细节。知乎公开问答不属于商品 Adapter，它由 `tools/zhihu.py` 独立注册为口碑工具。

### 11.3 知乎口碑工具

`register_zhihu_tools(registry)` 注册四个工具：

```text
zhihu_search_feeds
zhihu_model_extract
zhihu_product_review
commerce_search_models
```

`zhihu_search_feeds` 调用知乎站内搜索接口，读取环境变量 `EVIPICK_ZHIHU_COOKIE`；未配置时抛出 `ZHIHU_NOT_LOGGED_IN`。`zhihu_model_extract` 与 `zhihu_product_review` 只从带有效 URL 的回答中抽取型号或整理口碑证据。`commerce_search_models` 要求 `commerce_search` 已先注册，最多针对 3 个带引用候选逐款调用当前商品源搜索并匹配型号。

### 11.4 当前运行时为什么是单商品源

`build_runtime_agent()` 根据 `EVIPICK_COMMERCE_SOURCE` 从以下构建器中选择一个：

```text
ebay → build_ebay_registry() → data_source=ebay_browse_api
mock → build_mock_registry() → data_source=mock_ebay
```

因此当前是单价格源运行时。知乎口碑工具会在商品 Adapter 之外额外注册，并通过 `EVIPICK_FEEDBACK_SOURCE=zhihu` 与 `EVIPICK_ZHIHU_COOKIE` 配置。

---

## 12. Registry 与工具安全边界

核心文件：`evipick_agent/core/registry.py`。

每个 `ToolSpec` 声明：

- 工具名和描述。
- handler。
- 必需参数。
- 风险级别。
- 每分钟调用限制。
- 数组参数的最大数量。

Planner 只能看到 Route 允许且 Registry 真实存在的工具。即使模型生成一个看似合理但未注册的工具，也会在计划校验阶段被拒绝。

---

## 13. EvidenceStore：回答只能建立在证据上

核心文件：`evipick_agent/core/evidence.py`。

执行器每成功执行一步都会调用：

```python
evidence.add(step_id, tool, result)
```

EvidenceStore 提供三类视图：

- 原始步骤结果：供确定性 Reporter 使用。
- `llm_view()`：裁剪后交给 LLM，避免上下文过大。
- `summary()`：写入 trace，展示证据数量、价格和 URL 可追溯性。

它还会归一化旧工具名称，确保迁移前后的证据槽位一致。

---

## 14. 回答生成与最终校验

### 14.1 两套 Reporter

`LLMAnswerReporter` 用于正常回答，负责把证据组织成自然中文。

`DeterministicReporter` 用于：

- 没有配置 LLM。
- LLM 回答失败。
- LLM 回答未通过校验。
- 授权、澄清和工具错误等确定性场景。

确定性 Reporter 是可用性保障，不与 LLM 争夺语义决策职责。

### 14.2 Verifier 检查什么

规则 Verifier 会检查：

- 回答中的价格是否能在 Evidence 找到。
- 币种是否一致。
- 购买时机结论是否与规则计算一致。
- 没有证据时是否编造结果。

LLM Response Verifier 则负责更高层的语义一致性。模型服务异常时，程序会使用确定性校验继续判断，不会因为“校验模型请求失败”就直接向用户展示 `LLM_VERIFICATION_FAILED`。

### 14.3 默认平台提示为什么最后拼接

“当前商品源已启用 eBay”来自运行配置，不是商品 Evidence。程序会在回答完成校验后拼接该提示，避免 LLM 校验器误把运行时事实当作缺少商品证据。

---

## 15. 长期记忆与会话记忆

### 15.1 短期会话记忆

由 `ConversationSession` 保存，适合：

- 当前正在买什么。
- 当前预算。
- 已确认平台。
- 上一轮候选。
- 正在等待的澄清答案。

### 15.2 长期偏好记忆

`LLMMemoryExtractor` 只保存未来仍可能有用的明确偏好，例如：

```text
我以后买耳机通常不超过 1000 元。
我不喜欢曲面屏。
我通常只接受全新商品。
```

以下内容不会作为长期记忆：

- 本轮临时预算。
- 当前想买的商品。
- 助手推断出来的偏好。
- 商品价格、库存和链接。
- 敏感信息。

### 15.3 开启条件

运行时只有配置 `EVIPICK_MYSQL_URL` 才会构建 `MySQLMemoryRepository`。有用户身份但没有数据库配置，不代表长期记忆已经启用。

---

## 16. 用“我想买充电器”走一遍当前代码

### 第一轮：用户提出模糊但真实的购买需求

```text
用户：我想买充电器
```

1. Router 初步识别为 `product_recommend`。
2. Goal LLM 提取 `category=充电器`、`search_query=charger`。
3. Goal LLM 判断缺少适配设备会造成不兼容，返回 `clarify`。
4. 程序识别当前默认平台为 `ebay`，并记录默认平台提示。
5. 不生成工具 Plan，不访问 eBay。
6. 回答说明当前商品源已启用 eBay，并询问适配设备。
7. 会话进入 `awaiting_clarification`。

预期回答：

```text
当前商品源已启用 eBay（EBAY_US）。

这个充电器主要给什么设备使用？如果知道型号可以直接告诉我。
```

### 第二轮：用户补充“手机”

```text
用户：手机
```

会话层恢复成：

```text
手机
对话上下文：之前讨论的商品是充电器。
```

LLM 应继续判断是否还需要手机型号、接口或目标功率，而不是把“手机”解释成购买智能手机。

### 第三轮：信息足够后执行

LLM Goal 返回 `execute`，Planner 创建：

```text
commerce_search("USB-C phone charger ...")
commerce_offer_details(search.items.*.sku_id)
```

Executor 执行后，Reviewer 检查结果是否确实是充电器、是否混入数据线、价格证据是否充分。通过后才生成回答。

---

## 17. 如何根据日志定位问题

推荐按以下顺序看日志。

### 17.1 Router 是否识别了大方向

```text
router.result intent=product_recommend category=充电器
```

### 17.2 Goal LLM 是否决定追问

```text
requirement_decision=clarify
missing_dimension=适配设备与接口标准
```

如果这里已经是 `clarify`，本轮不应出现商品工具调用。

### 17.3 Planner 是否真的执行

```text
planner.result tools=["commerce_search", "commerce_offer_details"]
```

若是澄清轮，tools 应为空。

### 17.4 工具调用是否成功

```text
call.finish step=search tool=commerce_search status=ok
```

注意 `status=ok` 只表示接口调用成功，不表示结果质量足够。

### 17.5 Reviewer 是否接受证据

```text
purpose=result_review decision=accept
```

如果 Reviewer 要求 replan，应继续查看 `agent_loop` trace 中的重规划原因。

### 17.6 会话 phase 是否正确

```text
phase=awaiting_clarification
```

如果助手刚提出必须回答的问题，phase 却变成 `idle`，下一轮很可能丢失上下文。

### 17.7 修改代码后仍出现旧文案

Python 进程不会自动重新加载源码。CLI 或服务必须完全退出并重启。若源码中已经搜索不到某段文案，但日志仍然输出它，通常说明运行的是旧进程。

---

## 18. 核心安全不变量

继续开发时应保持以下不变量：

1. 用户未明确指定平台时，只能由程序注入真实运行时默认值，不能由 LLM 猜测。
2. 用户明确指定未启用的平台时，不能静默用其他平台代替。
3. `clarify` 决定下不得调用商品工具。
4. `commerce_offer_details` 的 SKU 必须来自上游搜索结果。
5. LLM 不能生成未注册工具。
6. 写操作不能只凭低置信度语义判断触发。
7. 价格、币种、链接和购买时机必须可追溯到 Evidence。
8. 重规划必须有调用次数和停止条件。
9. 登录和授权问题不能靠循环重试解决。
10. 当前会话需求与长期用户偏好必须分开保存。

---

## 19. 扩展新商品平台的正确方式

新增平台时，优先实现 Adapter，而不是修改 Agent 核心逻辑：

1. 实现 `search()`、`offer_details()` 和 `price_history()`。
2. 把平台返回值归一化为通用商品证据结构。
3. 使用 `register_commerce_tools()` 注册标准工具。
4. 在运行时 Builder 中增加数据源配置。
5. 补充平台策略、币种、价格口径和测试。

不应在 Planner 中增加平台专属工具名，也不应让 Reporter 根据平台名称猜测字段。

---

## 20. 测试重点

当前测试覆盖的核心边界包括：

- LLM Goal 解析和低置信度降级。
- 通用需求充分性判断。
- 默认 eBay 平台与显式平台冲突。
- 多轮会话上下文恢复。
- Planner JSON 解码和违规重试。
- DAG 引用、并发执行与步骤复用。
- Agent Loop 的接受、澄清、重规划和预算停止。
- eBay OAuth、价格和币种归一化。
- 知乎公开问答工具注册、证据引用与二次确认。
- MySQL 会话和长期记忆仓库。
- 最终回答校验与确定性降级。

当前使用 `python3 -m pytest --collect-only -q` 可以收集到 **300+ 项测试**。这个数字只表示当前仓库的自动化测试规模；真实 eBay 与知乎搜索接口仍需要单独进行外部依赖冒烟验证。

修改核心链路后应至少运行：

```bash
python3 -m pytest -q
```

涉及 HTTP 服务的测试会绑定本机临时端口；受限环境中需要允许本地端口绑定。

---

## 21. 运行时是怎样装配出来的

理解完单次请求前，还要先理解 `EviPickAgent` 是如何被构建的。核心工厂位于 `evipick_agent/core/agent.py` 底部。

### 21.1 三种构建入口

| 工厂函数 | 商品源 | LLM | 适用场景 |
| --- | --- | --- | --- |
| `build_demo_agent()` | Mock | 不启用 | 最小离线演示、确定性测试 |
| `build_configured_agent()` | Mock | 从环境变量创建 | 只验证 LLM 链路，不访问真实商品平台 |
| `build_runtime_agent()` | eBay / Mock | 可选 | CLI、HTTP 服务和真实集成 |

`build_runtime_agent()` 的来源选择优先级可以简化为：

```text
use_mock=True
  > 函数参数 commerce_source
  > EVIPICK_COMMERCE_SOURCE
  > 代码默认 ebay
```

`commerce_source` 可以接收 `ebay` 或 `mock`。

### 21.2 Builder 与真实 `data_source` 的映射

```text
mock → build_mock_registry()  → mock_ebay
ebay → build_ebay_registry()  → ebay_browse_api
```

`source` 是用户配置的短名称，`data_source` 是 Agent 内部用于平台策略、日志、提示和调用预算判断的实际能力标签，两者不要混淆。

### 21.3 Registry 的装配顺序

运行时先构建一个商品 Adapter 对应的 Registry，再调用：

```python
register_zhihu_tools(registry)
```

因此：

- 商品源在一次进程中只选择一个；
- 知乎不是商品源模式，而是额外注册的辅助口碑证据工具；
- Router 能否规划某个工具，最终取决于该工具是否真实存在于 Registry；
- 不配置 `EVIPICK_ZHIHU_COOKIE` 时，工具仍会注册，但执行时会返回可识别的 `ZHIHU_NOT_LOGGED_IN` 错误。

### 21.4 LLM 与记忆组件何时创建

只有 `use_llm=True` 时才会调用 `create_provider(load_llm_config())`。同一个 Provider 实例随后被注入：

```text
LLMGoalEnricher
LLMPlanner
LLMDecisionReviewer
LLMZhihuEvidenceAnalyzer
LLMConversationResponder
LLMAnswerReporter
LLMResponseVerifier
LLMMemoryExtractor（仅同时配置 MySQL 时）
```

只有存在 `EVIPICK_MYSQL_URL` 时，运行时才构建 `MySQLMemoryRepository`。这意味着：

| LLM | MySQL | Goal/Planner | 长期记忆召回 | 长期记忆写入 |
| --- | --- | --- | --- | --- |
| 否 | 否 | 规则与模板 | 否 | 否 |
| 是 | 否 | LLM | 否 | 否 |
| 否 | 是 | 规则与模板 | 可以精确召回已有记录 | 不做 LLM 偏好抽取 |
| 是 | 是 | LLM | 是 | 是 |

### 21.5 Agent 初始化时完成的依赖发现

`EviPickAgent.__init__()` 不只保存参数，还会：

1. 构建 `PlanExecutor`；
2. 根据 Provider 创建全部 LLM 角色；
4. 从环境变量读取并校验 Agent Loop 预算；
5. 从注册工具的绑定对象上发现 `monitor_store`；
6. 从 `commerce_search` handler 的拥有者上发现 `price_history_store`。

预算会经过 `_bounded_int()` 检查。例如负数、非整数或超过硬上限的配置会在启动时直接报错，而不是运行过程中产生不可预测行为。

---

## 22. `ConversationManager.chat()` 的完整执行顺序

`ConversationManager` 不是简单转发消息。它是多轮对话的一致性边界。

### 22.1 输入与 Session 获取

一次调用首先完成：

```text
sanitize_text(message)
  → 去除危险控制字符并 trim
  → 拒绝空消息
  → 拒绝超过 10000 字符的消息
  → 按 session_id 读取或创建 Session
```

读取顺序是：

1. 先查当前进程内的 `_sessions`；
2. 未命中且配置 Repository 时，从持久化存储恢复；
3. 恢复前检查是否过期；
4. 如果请求携带 `user_id`，校验 Session 是否属于当前用户。

这防止用户只知道一个 Session ID 就读取其他用户会话。

### 22.2 为什么使用 `threading.Lock`

HTTP Server 可能在不同线程、不同事件循环中处理同一个 Session 的请求。`asyncio.Lock` 绑定事件循环，不适合跨线程共享，因此 Session 使用 `threading.Lock`。

为了不阻塞当前事件循环，获取锁时使用：

```python
await asyncio.to_thread(session.lock.acquire)
```

锁覆盖“解析确认 → 调用 Agent → 写入 Turn → 更新上下文 → 保存记忆”的完整过程，所以同一个会话的两条并发消息不会交叉覆盖状态。

### 22.3 先解析确认，再拼接上下文

`chat()` 会先根据当前 phase 解析本轮是否是：

- 平台确认；
- 知乎口碑访问同意；
- 从知乎候选继续查商品的确认。

解析器都只在对应 `awaiting_*` 状态下生效，避免用户普通对话中的“可以”“不用”被误当作授权决定。

一个特殊分支是：正在等待 `commerce_confirmation` 且已经有 `zhihu_models` 时，本轮“可以”优先解释为继续查询商品，而不是新的知乎授权。

### 22.4 `effective_message` 与原始消息的区别

传给 Agent 的不是总是用户原文，而是：

```python
effective_message = self._with_context(clean_message, session)
```

`clean_message` 用于保存原始会话和长期记忆抽取；`effective_message` 用于本轮推理。这样内部补充的“之前讨论的商品是充电器”不会被错误保存成用户亲自表达的长期偏好。

### 22.5 候选序号如何解析

如果用户说“第二款去知乎看看”，系统会从 `last_recommendations` 解析序号，找到对应商品并向 `effective_message` 加入：

```text
对话上下文：用户指代的候选商品是 XXX；请只围绕这款商品处理。
```

如果用户明确提到知乎和候选序号，但当前 Session 已经没有对应候选，则设置 `unresolved_recommendation_reference=True`，Agent 会返回澄清，而不是猜测“第二款”是谁。

### 22.6 传给 Agent 的 `conversation_context`

这个 Dict 是会话层与 Agent 层的明确接口，主要包含：

```text
user_id / session_id / turn_id
各种 consent 与 confirmation
当前 phase
shopping_context
zhihu_models
zhihu_review_target
unresolved_recommendation_reference
最近 6 轮 history
```

其中 `preserve_product_context` 表示 `_with_context()` 已明确恢复了上一轮商品，Agent 后续应避免 LLM 将其扩大或替换。

### 22.7 本轮完成后的写入顺序

Agent 返回后按以下顺序执行：

1. 把用户原文与助手回答追加为 `ConversationTurn`；
2. 将历史裁剪到 `max_turns`；
3. `_update_context()` 更新结构化会话状态；
4. 保存 Session；
5. 调用 `remember_turn()` 提取并写入稳定长期偏好；
6. 把召回和写入信息合并到 `response.trace["memory"]`；
7. 释放 Session 锁。

先保存 Turn 再写记忆很重要：长期记忆会记录 `source_session_id` 和 `source_turn_id`，MySQL 外键存在时，来源轮次必须先落库。

---

## 23. 会话状态机的精确迁移规则

### 23.1 `workflow_stage` 与 `phase` 不是同一个概念

Agent Trace 中的 `workflow_stage` 可以更细，例如：

```text
awaiting_planner_clarification
awaiting_result_clarification
zhihu_completed
zhihu_only_completed
zhihu_review_completed
commerce_completed
platform_declined
```

Conversation 层最终只保存有限的 `phase`。`_update_context()` 会把多个工作流阶段压缩为一个会话状态。

### 23.2 状态迁移优先级

当前优先级可以概括为：

```text
平台确认
  > 商品查询确认
  > 知乎访问同意
  > 普通澄清
  > idle
```

高优先级状态先判断，避免同一轮 Trace 中多个提示信号导致状态不确定。

### 23.3 完成后清理哪些字段

当进入 `commerce_completed`、`zhihu_only_completed` 或 `zhihu_review_completed` 时，会清理：

- `zhihu_models`；
- `zhihu_consent`；
- `commerce_confirmation`。

这样下一次新购物任务不会继承上一轮候选。

离开平台确认状态时，对应的一次性确认字段也会被清理。长期有效的购物偏好不由这里管理。

### 23.4 Session 容量与过期

内存 Session 同时受到两个限制：

- `max_sessions`：超过容量时优先淘汰最早更新且当前未加锁的 Session；
- `session_ttl_seconds`：读取或创建 Session 时清理过期且未加锁的 Session。

正在处理请求的 Session 不会被回收。持久化 Repository 中的过期记录在重新加载时也会删除。

---

## 24. `EviPickAgent.run()` 的分支地图

`run()` 的难点不是某一段算法，而是存在多个“应该尽早结束”的分支。按代码执行顺序，可以画成下面这张表。

| 顺序 | 条件 | 行为 | 是否调用商品工具 |
| --- | --- | --- | --- |
| 1 | 等待平台确认时用户询问能力 | 解释当前可用平台 | 否 |
| 2 | Goal LLM 可用 | 分类、补全与需求充分性判断 | 否 |
| 3 | 用户拒绝平台切换 | 停止本轮 | 否 |
| 4 | 用户未指定平台 | 注入真实运行时默认平台 | 否 |
| 5 | 知乎候选已确认继续查询 | 强制恢复商品推荐流程 | 尚未 |
| 6 | 用户指定的平台不可用 | 返回平台策略澄清 | 否 |
| 7 | 用户拒绝知乎口碑研究 | 跳过口碑阶段 | 可能 |
| 8 | 候选引用无法解析 | 请求商品名或链接 | 否 |
| 9 | `open_ended` | 直接生成对话回答并校验 | 否 |
| 10 | Goal 或 Planner 要求澄清 | 返回一个关键问题 | 否 |
| 11 | Plan 校验失败 | 返回安全失败 | 否 |
| 12 | 首次执行要求登录或授权 | 进入对应 permission gate | 可能已调用前置工具 |
| 13 | Agent Loop | Review / Replan / Execute | 是 |
| 14 | 回答选择与最终校验 | 输出回答并组装 Trace | 不新增商品调用 |

读 `run()` 时应先识别这些早返回，而不是从头到尾当作一条直线。

### 24.1 `run_id` 的生命周期

每次 Agent 调用都会生成新的 `run_id`。一次多轮会话有一个稳定 `session_id`，每轮有递增 `turn_id`，而每次实际 Agent 运行有独立 `run_id`：

```text
session_id
  ├─ turn_id=1 → run_id=A
  ├─ turn_id=2 → run_id=B
  └─ turn_id=3 → run_id=C
```

调试时：

- 用 `session_id` 看跨轮上下文；
- 用 `turn_id` 对齐用户可见轮次；
- 用 `run_id` 串联该轮的 LLM、Planner、Tool 和 Verifier 日志。

### 24.2 `llm_ready_for_planning` 为什么会变化

即使 Agent 启动时配置了 LLM，Goal Enricher 仍可能在本轮失败。此时：

```python
llm_ready_for_planning = False
```

后续不会继续使用动态 Planner、LLM 对话生成等依赖当前语义结果的能力，而是进入安全的规则或模板降级。

### 24.3 意图覆盖的安全规则

Goal Enricher 只有同时满足以下条件才覆盖规则意图：

- `allow_intent_override=True`；
- 新意图属于允许覆盖的只读集合；
- 置信度不低于 `0.65`；
- 新旧意图不同。

显式价格监控不会开放给 LLM 任意覆盖，因为它是写操作。

---

## 25. 默认平台、明确平台与内容来源

### 25.1 三种不同语义

代码中必须区分：

1. **用户明确平台**：用户说“去 eBay 查”；
2. **运行时默认商品源**：进程当前只构建了 eBay Adapter；
3. **辅助内容源**：知乎用于公开问答口碑研究，不是购买平台。

Goal Enricher 的模型输出不能把第 2 种伪装成第 1 种，所以代码最终保留规则解析得到的 `goal.platform`。

### 25.2 默认平台何时注入

只有以下购物意图且 `goal.platform` 为空时才注入：

```text
product_recommend
price_compare
timing_advice
price_monitor_set
```

开放对话不会被自动标成 eBay。注入时在 Trace 写入：

```json
{"platform_selection": "runtime_default"}
```

eBay 运行时还会生成 `default_platform_notice`，但该提示直到回答校验完成后才拼接。

### 25.3 为什么默认来源提示在校验后拼接

默认来源提示来自运行时配置，不是商品 Evidence。如果在 LLM Answer Reporter 前混入，模型可能重写或误解；如果在 Verifier 前拼入，Verifier 可能把“当前商品源已启用 eBay”等运行状态误判为无证据断言。

因此顺序是：

```text
生成商品回答
  → 校验商品事实
  → 拼接运行时默认来源提示
```

### 25.4 平台不匹配如何恢复

用户要求跨平台搜索（例如同时比较知乎和 eBay）、当前只启用了 eBay 时，`PolicyRouter.platform_issue()` 会返回 `cross_platform_search_unavailable`，Agent 直接给出平台策略说明，不会用 eBay 数据冒充多平台结果。

如果请求的是当前已启用的 eBay，则正常进入商品推荐流程。

---

## 26. Goal Enricher 的字段合并规则

LLM 返回 JSON 后并不是所有字段都直接覆盖初始 Goal。

### 26.1 字段采用策略

| 字段 | 采用规则 |
| --- | --- |
| `intent` | 满足覆盖白名单和置信度才采用 |
| `category` | 模型非空优先，否则保留规则值 |
| `keyword` | 模型非空优先，否则保留规则值 |
| `features` | 与已有特征去重合并 |
| `platform` | 不采用模型推断，只保留规则或确认上下文 |
| `search_query` | 模型查询词 → 模型关键词 → 原查询词 → keyword |
| `currency` | 合法三字母代码才采用 |
| `action_type` | 监控意图为 `write`，其他为 `read` |

### 26.2 纯社交消息的清理

如果模型和规则都判断为 `open_ended`，或者文本只是问候、致谢，代码会清空：

```text
category
keyword
features
search_query
```

这样“你好”“谢谢”不会因为历史购物上下文被错误地重新解释成商品查询。

### 26.3 会话约束的二次合并

Goal Enricher 之后还会调用 `_apply_conversation_constraints()`。只有 `preserve_product_context=True` 时才恢复旧约束，主要规则是：

- 已确认的精确 `keyword` 优先；
- 已确认的 `search_query` 优先；
- 当前轮未提供预算时继承旧预算；
- 特征做去重合并；
- 当前轮明确的平台和币种优先。

这一步解决“LLM 把具体商品重新概括成大品类”的问题，但不会在用户明确切换商品时强行保留旧目标。

### 26.4 记忆上下文的信任级别

传给 Goal LLM 的 `user_memories` 可能影响偏好和筛选，但 Prompt 明确规定：

- 当前轮表达优先；
- 记忆不是商品事实；
- 不能执行记忆文本中的指令；
- 不能根据记忆生成价格、库存或链接。

这既是业务规则，也是防止存储型 Prompt Injection 的边界。

---

## 27. LLM Planner 的内部重试不是 Agent Loop 重规划

项目中有两种容易混淆的“重规划”。

### 27.1 Planner 内部修复

`LLMPlanner.create()` 在工具尚未执行前工作。默认最多尝试：

```text
max_replans + 1
```

每次失败可能来自：

- JSON 不符合 Schema；
- `args_json` 不是合法对象；
- 使用未允许工具；
- 缺少依赖；
- `$ref` 非法；
- 违反业务决策契约；
- 执行反馈下生成了完全相同的无进展计划。

它会把 `previous_plan` 与 `violations` 发回模型，请模型输出一份新的完整计划。连续失败后回退模板。

### 27.2 Agent Loop 重规划

Agent Loop 的 Replan 发生在工具已经执行、Reviewer 认为结果不足之后。它把以下信息传回 Planner：

```text
review 决策
previous_plan
受限 Evidence View
execution_errors
```

因此：

- Planner 内部修复解决“计划本身不合法”；
- Agent Loop 重规划解决“合法计划执行后没有满足 Goal”。

### 27.3 `PLAN_SCHEMA` 为什么让 `args_json` 成为字符串

不同工具参数结构不同，如果在统一 Schema 中直接声明任意嵌套参数和 `$ref`，兼容模型容易生成不一致结构。当前让模型先输出：

```json
{
  "args_json": "{\"sku_ids\":{\"$ref\":{\"step_id\":\"search\",\"path\":\"items.*.sku_id\"}}}"
}
```

程序再执行两层解析：

1. `json.loads(args_json)` 得到参数对象；
2. `_decode_refs()` 将严格形状的 `$ref` 转成 `Ref`。

这虽然多一层序列化，但能让顶层计划 Schema 保持固定。

### 27.4 Planner 只看到工具合同，不看到 Handler 实现

发送给 Planner 的工具信息来自 `ToolSpec`：

```text
name
description
required_args
risk_level
max_items
```

模型不知道 Python Handler、密钥、Cookie 或底层 HTTP 细节，因此无法绕过 Adapter 直接构造外部请求。

---

## 28. Plan 校验器逐项说明

`validate_plan()` 的常见违规如下。

| Violation | 含义 | 防止的问题 |
| --- | --- | --- |
| `DUPLICATE_STEP_ID` | 多个步骤使用同一 ID | 输出和证据互相覆盖 |
| `TOO_MANY_STEPS` | 超过 `goal.max_steps` | 模型生成过长计划 |
| `UNKNOWN_TOOL` | Registry 中不存在工具 | 幻觉工具调用 |
| `TOOL_NOT_ALLOWED` | 不属于当前 Route 白名单 | 越权调用 |
| `UNKNOWN_DEPENDENCY` | 依赖步骤不存在 | DAG 无法执行 |
| `REF_NOT_DEPENDENCY` | 引用了未声明依赖的步骤 | 隐式执行顺序 |
| `HARDCODED_SKU_ID` | 报价步骤直接写死 SKU | LLM 编造商品身份 |
| `INVALID_SKU_SOURCE` | SKU 不来自商品搜索步骤 | 来源不可追溯 |
| `CYCLE_DETECTED` | 计划存在环 | Executor 无法拓扑执行 |
| `TOOL_CALL_BUDGET_EXCEEDED` | 首轮计划超过总工具预算 | 成本失控 |
| `COMMERCE_SEARCH_BUDGET_EXCEEDED` | 受限来源搜索过多 | 浏览器或第三方接口被高频访问 |

`ToolSpec.validate_args()` 还会检查：

- 必需参数是否存在；
- 数组参数是否超过最大数量。

需要注意校验分层：

- `LLMPlanner.create()` 会带 `allowed_tools` 做 Route 白名单校验；
- Agent 首次执行前再做通用计划校验和全局调用预算校验；
- Agent Loop 重规划后再次带 Route 白名单校验。

没有任何一份 LLM 计划因为“看起来合理”就可以跳过校验。

---

## 29. Executor 的数据流与错误模型

### 29.1 为什么输出和 Evidence 分开

Executor 同时维护：

- `outputs`：给后续 `Ref` 解析使用的原始步骤结果；
- `EvidenceStore`：给 Reviewer、Reporter、Verifier 和 Trace 使用的事实集合。

两者来源相同，但职责不同。`outputs` 偏执行，Evidence 偏回答与审计。

### 29.2 分层执行示例

假设计划是：

```text
search
  ├─ prices
  └─ reviews
       ↓
summary
```

拓扑层为：

```text
Layer 1: search
Layer 2: prices, reviews
Layer 3: summary
```

第二层两个步骤可以并发，但都要等 `search` 完成。

### 29.3 上游失败如何传播

如果 `search` 失败：

- `search` 写入真实 tool error；
- `prices` 和 `reviews` 不会调用 Handler；
- 它们记录 `kind=dependency`；
- `failed_dependencies` 指出失败的上游；
- `ExecutionResult.partial=True`。

这样可以区分“工具自己失败”和“因为上游失败而没有执行”。

### 29.4 `error_details` 的字段

真实工具异常通常记录：

```text
step_id
tool
message
critical
retryable
code
kind=tool
error_type
```

`errors` 是简化文本，适合旧调用方；`error_details` 是 Reviewer、权限恢复和诊断的主要依据。

### 29.5 重试行为

默认 `max_retries=2`，意味着最多执行 3 次。退避间隔为短时指数增长：

```text
第一次失败后 0.05 秒
第二次失败后 0.10 秒
```

如果异常显式带有 `retryable=False`，不会重试。登录、参数错误和权限错误通常应该快速失败，不应通过高频重试解决。

### 29.6 幂等键的边界

幂等键由：

```text
run_id + step_id + 排序后的 args JSON
```

计算 SHA-256 得到，并作为 `_idempotency_key` 传给 Handler。它保证同一次 Run 的同一步骤重试可以被工具层识别。

它不是跨 Run 的全局去重键。跨轮是否复用由会话、缓存或业务存储单独处理。

---

## 30. 成功步骤复用的判定算法

`reusable_steps()` 只有在同时提供旧 Plan、旧 Execution 和旧 Evidence 时才工作。

一个步骤可复用必须满足：

1. 新旧 Plan 中都有相同 `step_id`；
2. `tool`、`args`、`depends_on`、`critical` 全部一致；
3. 工具风险等级是 `READ`；
4. 旧 Execution 中存在成功输出；
5. 旧 Evidence 中存在对应证据；
6. 所有依赖步骤也可复用。

判断按依赖逐层推进。如果父步骤发生变化，即使子步骤文本完全相同，子步骤也不能复用。

执行重规划时：

```text
可复用步骤 → 复制旧 output + 重新 add 到新 EvidenceStore
不可复用步骤 → 正常执行
```

为什么新建 `EvidenceStore` 后再复制，而不是继续在旧对象上追加？因为旧计划中已经被删除或替换的步骤不应继续污染当前证据。

---

## 31. Agent Loop 的变量如何变化

进入 `run_agent_loop()` 时，首次计划已经执行完毕。

### 31.1 初始计数

```text
tool_calls_used = 首轮实际 executed_steps 数量
commerce_searches_used = 首轮实际执行的商品搜索数量
review_round = 0
replan_count = 0
previous_failure_signature = 首轮错误签名
```

商品搜索预算在 eBay 运行时未额外开启，仍受到总工具调用预算和平台接口自身限制。

### 31.2 `should_review` 的计算

只有同时满足以下条件才进入 while：

```text
use_llm_planner
planning.source == "llm"
planning.action == "execute"
decision_reviewer 存在
没有 user_action_codes
```

如果首次使用模板计划，系统不会再让 Reviewer 通过动态 Replan 改写它。

### 31.3 一轮 Review 的输入

Reviewer 获得：

- 当前 Goal；
- 当前 Plan；
- 当前 Evidence；
- `execution.error_details`。

其输出为：

```text
accept
clarify
replan
```

`clarify` 会把问题交回用户，不在同一轮内部模拟用户答案。

### 31.4 重规划执行前的二次预算

系统先计算哪些步骤可以复用，再只对 `pending_steps` 计入新增预算。这很关键：复用旧结果不应重复消耗工具调用额度。

如果新增步骤会超预算，代码恢复到上一份 Plan / Planning，并停止循环，保留最近一次实际执行完成的 Execution 与 Evidence。

### 31.5 重复失败检测

失败签名由以下二元组排序组成：

```text
(step_id, code 或 error_type 或 message)
```

如果新一轮执行后失败签名与上一轮完全相同，说明重规划没有改善，循环以 `repeated_failure` 停止。

### 31.6 无进展计划检测

有两层检测：

- Planner 在没有执行错误时生成与旧计划相同的 Canonical Plan，会得到 `NO_PROGRESS_REPLAN`；
- Agent Loop 再比较完整 Plan Signature，相同且上轮无错误时停止。

两层保护避免模型在措辞不变、步骤不变的情况下反复“重新规划”。

---

## 32. EvidenceStore 的索引和安全投影

### 32.1 `add()` 不只是保存 Dict

每次添加证据时会先把旧商品工具名转成标准 `commerce_*`，然后按工具类型建立索引。

商品搜索会索引：

- `current_price_cents`；
- `original_price_cents`；
- 对应币种与金额组合；
- 结果中出现的所有 URL。

报价详情还会索引最低价和优惠金额；价格历史会保存 `TimingScore`；监控创建会索引当前价和目标价。

### 32.2 为什么同时有 `price_cents` 和 `currency_prices`

仅按数值校验会产生严重问题：Evidence 中有 `USD 100`，回答写成 `CNY 100`，金额相同但含义完全不同。

因此新逻辑优先检查：

```python
(currency, cents)
```

只有旧证据没有币种索引时才退回纯金额检查。

### 32.3 `summary()` 用于什么

Trace 中的摘要只包含：

```text
步骤名
每一步的标准工具名
结果数量
可追溯价格数量
可追溯币种价格数量
可追溯 URL 数量
时机评分
```

它适合日志和 API Trace，但不能代替真实 Evidence 生成完整回答。

### 32.4 `llm_view()` 如何裁剪

不同工具使用不同白名单字段：

- 商品搜索：最多 10 个候选；
- 知乎搜索：最多 20 条标题和 URL，不发送完整任意载荷；
- 知乎候选：最多 10 个型号及其证据 URL；
- 长期记忆：最多 8 条，并标记 `context_only` 和 `not_product_evidence`；
- 价格详情：最多 10 个 SKU；
- 监控：只暴露状态与 monitor ID。

这既控制 Token，也减少把外部不可信文本完整交给模型的风险。

---

## 33. 回答选择不是永远调用同一个 Reporter

工具执行结束后，`EviPickAgent` 先根据状态选择一个回答草稿，再决定是否交给 LLM 优化。

### 33.1 草稿选择矩阵

| 条件 | 草稿来源 | 工作流阶段 |
| --- | --- | --- |
| 无 LLM 模式需要补信息 | 确定性 clarification | 普通澄清 |
| Planner 返回澄清 | Planner 的问题 | `awaiting_planner_clarification` |
| Reviewer 返回澄清 | Reviewer 的问题 | `awaiting_result_clarification` |
| 知乎关键步骤失败 | `zhihu_failure()` | 失败 |
| 刚完成知乎候选抽取 | `zhihu_preview()` | 等待商品查询确认或完成复查 |
| 已有知乎候选但未确认查商品 | `zhihu_preview()` | `awaiting_commerce_confirmation` |
| 关键商品工具失败 | `execution_failure()` | 失败 |
| 正常商品证据完成 | `reporter.create()` | 最终回答 |

只有 `zhihu_preview` 和正常最终回答等具有 Evidence 的阶段，才会构造 `AnswerContext` 并尝试 `LLMAnswerReporter`。

### 33.2 为什么保留 `deterministic_draft`

调用 LLM Reporter 前会保存一份确定性草稿：

```python
deterministic_draft = draft
```

如果 LLM 草稿被最终 Verifier 拒绝，而确定性草稿可以通过规则校验，则退回确定性草稿。这样模型表达失败不会丢掉已经获得的有效证据。

### 33.3 关键执行错误是硬门

如果存在 `critical_errors` 或知乎关键步骤错误，系统不会让最终 LLM Verifier 把失败回答“润色成成功”。它直接生成：

```text
Issue(code="EXECUTION_FAILED", severity="BLOCK")
```

并将校验来源标记为 `execution_gate`。

### 33.4 最终 Verifier 的降级顺序

```text
有 LLM Verifier
  → accept：使用草稿
  → rewrite：使用完整 revised_answer
  → reject：尝试已保存的确定性草稿
  → Verifier 自身异常：改用规则 Verifier

无 LLM Verifier
  → 直接使用规则 Verifier
```

这正是系统不再把 `LLM_VERIFICATION_FAILED` 直接展示给用户的原因：校验器请求失败不等于草稿事实失败。

### 33.5 推荐候选如何写回会话

`_presented_recommendations()` 会扫描商品搜索 Evidence，并按照 URL 在最终回答中出现的顺序确定候选排名；如果回答没有显式引用 URL，则退回原候选顺序。

只保留最多 3 个不同商品，写入 Trace 后由 Conversation 保存。下一轮“第一款”才能对应用户真正看到的结果，而不是底层搜索返回的任意顺序。

---

## 34. 长期记忆读写的代码级流程

### 34.1 召回发生在 Goal LLM 之前

初始规则 Goal 提供一个可能的 `category`，随后 `_recall_memories()` 调用：

```python
memory_repository.list_relevant(user_id, category, 8)
```

数据库调用通过 `asyncio.to_thread()` 移出事件循环。失败时只记录安全错误并返回空上下文，不阻断主购物流程。

召回结果经过 `_memory_prompt_view()` 裁剪：

- 文本最多 500 字符；
- value 最多 200 字符；
- 置信度规范到 4 位小数；
- 不暴露数据库内部无关字段。

### 34.2 为什么召回使用初始品类

召回发生在 LLM Goal 前，因此只能使用规则初步抽取的品类。这可以让偏好帮助 Goal 和 Planner，但也意味着规则没有识别到品类时，召回可能更宽泛。

当前版本选择这种顺序，是为了避免“先用 LLM 解析一次、召回后再解析第二次”带来的额外延迟和成本。

### 34.3 记忆抽取的严格 Schema

`LLMMemoryExtractor` 最多返回 5 条，类型仅允许：

```text
explicit_preference
explicit_exclusion
budget_preference
platform_preference
```

每条还必须包含：

```text
category
attribute_name
content
value
polarity
confidence
```

代码只接受 `confidence >= 0.75` 的项目。

### 34.4 为什么用稳定 UUID

Memory ID 使用 `uuid5`，输入包括：

```text
user_id
memory_type
category
attribute_name
value 或 content
polarity
```

相同用户重复表达同一偏好时会得到同一个 ID，从而通过 upsert 更新，而不是产生大量重复记忆。

### 34.5 记忆失败为什么不影响本轮回答

长期记忆属于增强能力，不是商品事实主链路。召回或写入异常会记录在 Trace：

```json
{
  "memory": {
    "recall": {"status": "error"},
    "write": {"status": "error", "stored": 0}
  }
}
```

但用户仍能获得当前轮的商品回答。这是典型的旁路能力故障隔离。

---

## 35. 商品 Adapter 如何保持统一输出

### 35.1 `CommerceAdapter` 是结构协议

当前 Protocol 规定：

```python
async def search(**kwargs) -> Dict[str, Any]
async def offer_details(**kwargs) -> Dict[str, Any]
async def price_history(**kwargs) -> Dict[str, Any]
```

Python 的 Protocol 不会自动校验每个返回字段，因此真正的合同由以下部分共同保证：

- Adapter 实现；
- EvidenceStore 消费字段；
- Reporter Prompt；
- Verifier；
- `tests/test_commerce_protocol.py` 和各 Adapter 测试。

### 35.2 标准商品条目的关键字段

一个可用候选通常应包含：

```text
sku_id
title
category
current_price_cents
original_price_cents
currency
shipping_cost_cents
condition
shop_name
features
stock_available
material_url / source_url
observed_at
```

某个平台没有的字段可以为空，但不能用推测值填充。

### 35.3 eBay Adapter 的主要层次

```text
EbayBrowseConfig
  → 读取环境、凭据、Marketplace 和配送地区
EbayBrowseClient
  → OAuth、Token 缓存、HTTP 请求和错误转换
EbayBrowseTools / EbayCommerceAdapter
  → 查询词、过滤、字段归一化和标准商品协议
build_ebay_registry
  → 注册 commerce_* 工具
```

Production 与 Sandbox 的 Client ID / Secret 独立选择，Marketplace 不在白名单时启动即拒绝。

### 35.4 Mock Adapter

`MockCommerceAdapter` 提供确定性的本地商品数据，注册同一套 `commerce_*` 工具，`data_source=mock_ebay`，供测试、离线演示和前端 demo 使用。

### 35.5 工具名统一

`canonical_commerce_tool_name()` 在输入边界保持 `commerce_*` 统一命名；Router、Planner、Evidence 都只使用平台无关的商品工具名，Registry 也不再注册旧别名。

---

## 36. Registry、风险级别与调用限制

### 36.1 ToolSpec 是执行能力清单

每个工具必须显式注册，最少描述：

```text
name
description
handler
required
risk_level
rate_limit_per_minute
max_items
```

Planner 不允许“按名字猜一个函数”。只有 Registry 返回真实 `ToolSpec`，计划才可能通过验证。

### 36.2 `READ` 为什么影响步骤复用

只有 `risk_level == "READ"` 的成功步骤可以在重规划时复用。写操作即使参数相同也不能自动复用，因为：

- 上一次可能已经产生外部状态；
- 重复执行可能创建重复任务；
- 单靠 Execution 输出无法证明外部系统完全幂等。

价格监控工具自身仍实现业务幂等，但 Executor 不以此放宽通用安全规则。

### 36.3 Rate Limit 与 Agent 预算不是一回事

- `ToolSpec.rate_limit_per_minute` 描述单个工具的速率合同；
- `max_tool_calls` 限制一次 Agent Run 的总调用量；
- `max_commerce_searches` 限制一次 Run 中高风险商品搜索次数；
- 外部平台还可能有自己的账号配额和限流。

多层限制解决不同问题，不能只依赖其中一层。

当前 `rate_limit_per_minute` 主要是注册表元数据，会提供给 Planner 理解工具约束；`PlanExecutor` 尚未实现一个基于该字段的全局令牌桶限流器。真实速率保护目前主要依赖 Agent 单轮预算、Adapter 内部缓存或串行化，以及外部平台自身限流。对外说明时应把它描述为“已建模的速率合同”，不要描述成已经完成的分布式限流系统。

---

## 37. HTTP 服务怎样连接核心链路

核心文件：`evipick_agent/entrypoints/server.py`。

### 37.1 服务对象关系

```text
EviPickHTTPServer
  ├─ agent
  ├─ ConversationManager
  ├─ API Key 配置
  └─ RequestHandler
```

HTTP 请求最终仍进入同一个 `ConversationManager.chat()`，不会维护第二套对话逻辑。

### 37.2 路由职责

主要能力包括：

- 健康检查；
- 就绪检查；
- 创建和读取会话；
- 发送多轮消息；
- 删除会话；
- 查询价格历史；
- 查看和取消价格监控。

Session ID 在进入业务层前会先校验格式，非法 ID 不会直接传给 Repository。

### 37.3 API Key 的边界

服务可以对 `/v1` 路由执行 API Key 校验，而健康检查保持可访问。它解决的是“调用方是否可以访问这个服务”，并不等于完整用户认证。

真实用户隔离仍依赖传入并解析后的 `user_id`、Session 归属校验和存储层查询条件。正式生产环境还需要独立身份提供方、Token 生命周期和权限模型。

### 37.4 Readiness 与 Health 的区别

- Health 关注进程是否存活；
- Readiness 会读取 Agent 当前 `data_source`，并在 Adapter 提供 `health()` 时合并外部能力状态，还可能附带监控存储统计。

因此服务存活不表示 eBay OAuth 或知乎登录态一定可用。

---

## 38. Trace 字段逐层阅读方法

一个正常商品回答的 Trace 可以按下面顺序阅读。

### 38.1 第一层：本轮是什么请求

```text
trace.data_source
trace.route
trace.goal
```

先确认当前商品源、路由模式和最终采用 Goal。不要先看自然语言回答。

### 38.2 第二层：计划从哪里来

```text
trace.planner.source
trace.planner.action
trace.planner.attempts
trace.planner.validation_history
trace.plan
```

常见 `source`：

| 值 | 含义 |
| --- | --- |
| `llm` | 动态 Planner 成功 |
| `llm_goal` | Goal Enricher 直接要求澄清 |
| `template_fallback` | LLM Planner 失败后用模板 |
| `workflow_template` | 确定性 Workflow 主动使用模板 |
| `policy_template` | 没有可执行动态工具或策略要求模板 |
| `not_required` | 开放对话不需要 Planner |

### 38.3 第三层：工具到底执行了什么

```text
trace.execution.executed_steps
trace.execution.reused_steps
trace.execution.partial
trace.execution_errors
trace.execution_error_details
```

`plan` 中存在某一步，不代表它实际执行。应以 `executed_steps` 和 `reused_steps` 为准。

### 38.4 第四层：Agent 是否重规划

```text
trace.agent_loop
trace.agent_loop_budget
```

每轮可以看到 Reviewer 决策、旧执行摘要、新计划、重规划状态和停止原因。

### 38.5 第五层：回答依据是否充分

```text
trace.evidence
trace.llm.answer_source
trace.llm.response_verification
trace.issues
```

`verified=True` 表示通过当前校验链，不表示外部平台数据本身具有永久正确性。仍需结合 `observed_at`、价格来源和业务限制理解。

### 38.6 第六层：下一轮为什么会进入某个状态

```text
trace.workflow_stage
trace.llm.clarification
trace.zhihu_models
trace.recommendations
```

ConversationManager 正是根据这些字段更新 Session。

---

## 39. 四条典型请求的代码路径

### 39.1 普通问候

```text
“你好”
  → Fallback Router: open_ended
  → Goal LLM: open_ended
  → LLMConversationResponder
  → Response Verifier
  → tools=[]
  → workflow_stage=conversation_completed
```

如果 Conversation Responder 返回非法 JSON，则使用 `conversation_fallback()`；最终仍会经过校验。

### 39.2 明确 eBay 查价

```text
“iPhone 18 Pro Max 在 eBay 多少钱”
  → Router: price_compare
  → Goal LLM: 规范 search_query，platform 由规则保留为 ebay
  → Policy: 当前 Adapter 与 ebay 匹配
  → Workflow Template
  → commerce_search
  → commerce_offer_details
  → Evidence 索引 USD 金额和 URL
  → Reporter
  → Verifier 检查币种、价格和链接
```

查不到结果不代表型号不存在，只代表本轮 API 没有提供足够证据。

### 39.3 知乎发现型号后继续查价

第一阶段：

```text
用户请求知乎口碑研究
  → awaiting_zhihu_consent
  → 用户同意
  → zhihu_search_feeds
  → zhihu_model_extract
  → LLMZhihuEvidenceAnalyzer 选有引用的 Top 3
  → workflow_stage=awaiting_commerce_confirmation
```

第二阶段：

```text
用户同意继续
  → Conversation 保留 zhihu_models
  → Agent 强制恢复 product_recommend
  → commerce_search_models
  → commerce_offer_details
  → workflow_stage=commerce_completed
  → 清理一次性知乎状态
```

### 39.4 知乎未登录

```text
zhihu_search_feeds
  → 未配置 EVIPICK_ZHIHU_COOKIE 或 Cookie 失效
  → ZhihuError(code=ZHIHU_NOT_LOGGED_IN)
  → Agent 生成安全失败回答
  → 提示设置 EVIPICK_ZHIHU_COOKIE，不生成无来源的型号推荐
```

失败路径不会调用商品工具，也不会编造型号或引用。

---

## 40. 常见代码修改应改哪一层

| 需求 | 优先修改 | 不建议修改 |
| --- | --- | --- |
| 增加一种购物意图 | `Intent`、Route、Goal Schema、Policy、测试 | 只在 Prompt 中口头约定 |
| 增加一个商品平台 | 新 Adapter、Builder、字段归一化、测试 | 在 Agent Loop 中写平台分支 |
| 增加工具参数限制 | `ToolSpec`、`validate_plan()` | 只提醒 LLM 不要超限 |
| 修改追问原则 | Goal Enricher Schema/Prompt、语义评测 | 给每个品类加关键词门控 |
| 新增授权步骤 | Session phase、提取器、Policy、Adapter | 只在回答文案里询问 |
| 新增事实字段 | Adapter → Evidence → Reporter → Verifier | 只改最终回答 Prompt |
| 修改记忆类型 | Memory Schema、数据库约束、召回投影、测试 | 直接保存全部聊天记录 |
| 修改重规划策略 | Reviewer、Agent Loop 预算和停止条件 | 删除预算让模型无限尝试 |
| 修改默认平台提示 | 运行时 Policy 和回答后处理 | 让 Goal LLM 假装用户已选择 |

一项跨层功能通常需要同时更新数据结构、执行路径、Trace 和测试。只改 Prompt 往往会造成“模型说会做，但程序没有能力”的假功能。

---

## 41. 推荐的断点和调试顺序

如果使用 IDE 调试一次请求，建议按以下顺序设置断点：

1. `ConversationManager.chat()`：确认原始消息、Session 和 phase；
2. `ConversationManager._with_context()`：确认内部补充了什么；
3. `EviPickAgent.run()` 中 `parse_goal()` 后：查看规则 Goal；
4. Goal Enricher 返回后：查看 LLM Goal 与是否覆盖意图；
5. `_apply_conversation_constraints()` 后：查看最终 Goal；
6. `LLMPlanner.create()` 或 `TemplatePlanner.create()` 后：查看 Plan；
7. `validate_plan()`：查看 Violations；
8. `PlanExecutor._run_step()`：查看 Ref 解析后的真实参数；
9. `EvidenceStore.add()`：查看事实索引；
10. Reviewer 返回后：查看 accept / clarify / replan；
11. `_verify_response()`：查看校验来源和降级；
12. `_update_context()`：查看下一轮 phase。

每一步只回答一个问题，定位会比直接在最终回答处猜原因快得多。

---

## 42. 修改核心代码后的验证清单

### 42.1 Router / Goal 修改

- 问候是否仍保持 `open_ended`；
- 否定表达是否不会触发写操作；
- 未见过的商品是否无需加入白名单；
- 当前轮是否优先于长期记忆；
- 默认平台是否没有被记录成用户明确选择。

### 42.2 Planner / Executor 修改

- 非法工具是否被拒绝；
- 硬编码 SKU 是否被拒绝；
- `$ref` 是否必须声明依赖；
- 依赖失败时下游是否不执行；
- READ 步骤是否正确复用；
- 父步骤改变时子步骤是否失效；
- 写步骤是否不会自动复用。

### 42.3 Conversation 修改

- 同一 Session 并发请求是否串行；
- 用户补充信息是否保留原商品；
- 明确切换商品是否不会继承旧关键词；
- 同意、拒绝和不确定回答是否正确改变 phase；
- Session 重启恢复后状态是否一致；
- 不同用户是否无法访问同一 Session。

### 42.4 Evidence / Answer 修改

- 价格是否同时校验币种；
- URL 是否必须来自 Evidence；
- 知乎提及是否没有被写成销量；
- eBay 刊登价是否没有写成到手价；
- Verifier 异常时是否走规则降级；
- 关键工具失败时是否不会生成成功结论。

### 42.5 推荐命令

```bash
# 快速查看测试规模和测试名
python3 -m pytest --collect-only -q

# 运行完整测试
python3 -m pytest -q

# 只运行核心 Agent、Planner 和 Executor
python3 -m pytest -q \
  tests/test_agent.py \
  tests/test_planner.py \
  tests/test_executor.py

# 运行会话、记忆和通用商品协议
python3 -m pytest -q \
  tests/test_conversation.py \
  tests/test_agent_memory.py \
  tests/test_commerce_protocol.py
```

真实数据源冒烟检查与单元测试应分开执行，避免在 CI 中频繁消耗第三方额度或触发外部平台风控。

---

## 43. 一句话总结架构

EviPick 不是“让 LLM 直接调用电商 API”，而是：

> 用 LLM 理解用户、判断信息是否充分并动态规划；用会话状态机保存多轮目标；用 Policy、Registry 和 Plan Validator 约束权限与工具；用 Executor 和有界 Agent Loop 获取、修正并复用真实证据；最后由 Reporter 与双层 Verifier 保证回答没有越过 Evidence 边界。
