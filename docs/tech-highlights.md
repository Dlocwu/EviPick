# EviPick 技术亮点

> 项目仓库：[github.com/Dlocwu/EviPick](https://github.com/Dlocwu/EviPick)
>
> 本文基于当前代码整理，重点说明项目真正解决的工程问题、关键设计取舍以及可以展开讲解的实现细节。

---

## 1. 项目技术定位

EviPick 是一个使用 Python 实现的多源购物决策 Agent。它并不是在商品搜索接口外面套一层聊天界面，而是把一条购物决策链拆成多个职责明确、可单独校验和降级的阶段：

```text
理解需求
  → 判断是否需要追问
  → 选择允许使用的能力
  → 生成工具计划
  → 执行并收集证据
  → 复核结果并局部重规划
  → 基于证据生成回答
  → 校验最终事实
  → 保存会话和稳定偏好
```

项目的核心设计原则是：

> **LLM 负责语义决策、动态规划和自然语言解释；确定性程序负责权限、工具边界、执行预算和事实校验。**

当前数据源定位为：

- eBay Browse API：稳定商品与价格证据主链路；
- 知乎公开问答：公开问答内容、使用体验和型号发现的辅助口碑证据源；
- Mock 开发适配器：本地固定商品目录，用于离线演示和测试；
- MySQL：身份、会话、消息与长期记忆的权威存储；
- SQLite：本地价格观察和降价监控；
- Qdrant：已具备接口的可选向量索引，尚未成为默认语义记忆链路。

---

## 2. 最新总体架构

```mermaid
flowchart TD
    U[用户输入] --> C[ConversationManager]
    C --> R[Fallback Intent Router]
    R --> G[LLM Goal Analyzer]
    G --> P[Policy Router]
    P --> Q{是否需要澄清或授权}
    Q -- 是 --> C
    Q -- 否 --> L[LLM Planner / Template Planner]
    L --> V[Plan Validator]
    V --> E[Plan Executor]
    E --> S[EvidenceStore]
    S --> RV[LLM Reviewer]
    RV -- 接受 --> A[Answer Reporter]
    RV -- 可修复 --> L
    RV -- 需要用户信息 --> C
    A --> FV[LLM Verifier / Rule Verifier]
    FV --> O[证据化回答]
    O --> M[会话持久化与长期偏好提取]

    E --> EB[eBay / Mock 商品 Adapter]
    E --> ZH[知乎公开问答]
    E --> PH[价格历史与监控]
```

这套架构不是“所有请求都交给 LLM”，也不是“所有分支都写死”。它在开放语义理解和确定性工程约束之间建立了清晰边界。

---

## 3. 技术亮点总览

| 技术亮点 | 解决的问题 | 当前实现 |
| --- | --- | --- |
| LLM 主语义入口 + 规则降级 | 避免关键词路由承担开放域理解 | `LLMGoalEnricher`、`FallbackIntentRouter`、`PolicyRouter` |
| 通用需求充分性判断 | 不为充电器、电脑等每个品类编写门控 | LLM 输出 `execute / clarify / not_applicable` |
| 有边界的 Agent Loop | 既允许复核重规划，又防止无限循环 | 独立 `core/agent_loop.py`，多重预算与停止条件 |
| 动态 DAG Planner | 支持依赖、引用和多步骤工具计划 | `LLMPlanner`、`PlanStep`、`Ref`、`validate_plan` |
| 局部重规划与成功步骤复用 | 避免失败后重复访问外部平台 | `PlanExecutor.reusable_steps()` |
| 通用商品源协议 | 将 Agent 从平台专用工具名中解耦 | `CommerceAdapter`、`commerce_*` 工具 |
| Evidence-first 回答 | 防止 LLM 猜价格、链接和时机 | `EvidenceStore`、Reporter、Verifier |
| 双层最终校验 | LLM 校验异常时仍保留安全门 | LLM Verifier + 确定性 Verifier |
| 多轮状态与指代恢复 | “手机”“第一款”“eBay 吧”不会丢失前文目标 | `ConversationSession`、`_with_context()` |
| 长期记忆真正接入 Agent | 稳定偏好可跨会话召回，同时避免记住临时需求 | MySQL Recall + `LLMMemoryExtractor` |
| 授权状态机 | LLM 无法绕过知乎访问授权和用户确认 | 会话状态 + 计划校验双重门控 |
| Source-aware 多源证据 | 不把刊登价、口碑提及和本地历史价混为一谈 | Adapter 标准字段与证据投影 |
| 多 Provider 结构化调用 | 降低上层逻辑对具体模型厂商的耦合 | OpenAI、DeepSeek、Anthropic、GLM |
| 可观测与可测试 | 能解释 Agent 为什么执行、停止或降级 | Trace、结构化日志、Mock、222 项测试 |

---

## 4. LLM 是语义大脑，Router 是安全兜底

### 4.1 为什么不能只使用关键词路由

购物对话中，同一个词可能对应完全不同的意图：

```text
“提醒我低于 500 元再买”   → 创建监控
“不要提醒我，只看现在价格” → 只读查价
“现在值得买吗”             → 购买时机
“我只是问多少钱”           → 只读查价
```

如果只根据“提醒”“现在”“买”等关键词匹配，很容易忽略否定、上下文和用户真正的动作意图。

当前实现采用三层职责：

1. `FallbackIntentRouter` 只识别高信号表达、确定性实体和写操作风险；
2. `LLMGoalEnricher` 在正常模式下完成主要意图判断和语义补全；
3. `PolicyRouter` 只处理结构化 Goal 到工作流、平台和工具权限的映射。

这种拆分让关键词规则回到合理位置：它是 LLM 不可用时的保守退路，而不是另一套不断膨胀的自然语言理解系统。

### 4.2 写操作保留确定性门控

价格监控会产生持久化写入，因此 LLM 不能单独把普通查价改成监控请求。代码对 `PRICE_MONITOR_SET` 保留规则优先级和明确目标价检查，同时识别“不要提醒”等否定表达。

亮点不在于“全部交给模型”，而在于根据风险分配决策权：

- 只读语义可以由 LLM 灵活纠正；
- 外部访问由 Policy 和授权状态控制；
- 写操作必须满足确定性约束。

主要代码：

- `evipick_agent/core/router.py`
- `evipick_agent/llm/goal_enricher.py`
- `evipick_agent/core/agent.py`

---

## 5. 通用需求充分性判断，而不是品类门控字典

早期做法很容易演变成：充电器缺少设备就追问、电脑缺少用途就追问、耳机缺少场景就追问。每增加一个品类都需要新增关键词和分支，最终形成不可维护的规则表。

当前 `LLMGoalEnricher` 直接输出：

- `requirement_decision`：`execute`、`clarify` 或 `not_applicable`；
- `missing_dimension`：真正影响兼容性或检索有效性的缺失维度；
- `clarification_question`：只询问一个最关键问题；
- `decision_reason`：给 Trace 使用的判断依据。

判断原则不是“有没有品牌、预算、颜色”，而是：

> 缺失信息是否会把候选分裂为互不兼容、用途根本不同，或者导致无法形成有效检索词的集合。

例如：

- “我想买充电器”通常需要确认适配设备；
- “想看看无线鼠标，预算不限”已经足以进行探索性搜索；
- 缺少颜色只影响排序，不应阻止搜索；
- 用户明确说“随便看看”时，不应强行追问一整套参数。

这使系统可以覆盖未知商品品类，而不依赖预定义品类白名单。

---

## 6. 结构化 Goal：把自然语言变成可校验状态

LLM 不直接返回一段无法约束的分析文本，而是按照 JSON Schema 输出结构化 Goal 信息，包括：

```text
intent
category / keyword / search_query
budget_min_cents / budget_max_cents
features
platform / currency
requirement_decision
missing_dimension / clarification_question
```

结构化输出带来四个工程收益：

1. Policy Router 可以基于字段执行平台和权限校验；
2. Planner 不需要重新阅读全部自然语言；
3. Trace 可以准确记录模型提出和最终采用的意图；
4. 非法 JSON、缺失字段和低置信度可以统一降级。

其中平台字段采用额外安全规则：LLM 不能因为当前运行实例启用了 eBay，就把用户未指定的平台伪造成“用户选择了 eBay”。平台显式意图仍由用户文本或已经确认的对话状态决定；默认来源由后续 Policy 独立注入并在回答中披露。

---

## 7. 有边界的 while Agent Loop

最新代码把循环逻辑从巨大的 Agent 编排方法中抽离到 `evipick_agent/core/agent_loop.py`，形成真正可读、可测试的有界 `while` 循环：

```text
Execute
  → Review
  → Accept ──────────────→ Answer
  → Clarify ─────────────→ 暂停并等待用户
  → Replan → Validate → Execute
```

### 7.1 Agent Loop 为什么不是无限自治

循环受到多项预算共同限制：

- 默认最多 3 轮结果复核；
- 默认最多 2 次局部重规划；
- 默认最多 8 次工具调用；
- 受限商品搜索默认最多 1 次；
- 相同成功计划、重复失败和无进展计划会主动停止；
- 遇到需要登录、授权或用户补充信息的错误立即暂停。

这些预算均可以通过配置调整，但不能由 LLM 自行放大。

### 7.2 为什么遇到用户操作错误要停止

登录失效、授权缺失、验证码或风控并不是“换一个 Prompt”就能修复的错误。如果继续让 Reviewer 重规划，只会重复调用同一外部服务。

`run_agent_loop()` 会识别需要用户介入的错误码，跳过 Reviewer 和 Replan，直接把任务交回会话状态机。这既降低成本，也避免高频访问外部平台。

### 7.3 Agent Loop 与外层编排解耦

`EviPickAgent` 仍负责首次 Goal、路由、首次计划和最终回答；`run_agent_loop()` 专注：

- 复核轮次；
- 重规划次数；
- 工具调用预算；
- 商品搜索预算；
- 无进展检测；
- 成功证据复用。

这种拆分比把所有逻辑塞进一个 `run()` 更容易测试、定位和替换。

---

## 8. 动态 Planner 与可验证 DAG

### 8.1 LLM 生成的是执行图，不是自然语言计划

`LLMPlanner` 生成由 `PlanStep` 构成的 DAG。每个步骤包含：

- 唯一 `step_id`；
- 工具名称；
- 结构化参数；
- 前置依赖；
- 研究问题；
- 是否为关键步骤。

后续步骤通过 `Ref(step_id, path)` 引用前序结构化结果，例如报价详情读取搜索结果中的 SKU，而不是让模型直接编造 SKU。

### 8.2 执行前进行静态校验

`validate_plan()` 会检查：

- 工具是否存在且属于当前路由白名单；
- 步骤数是否超过 Goal 预算；
- `step_id` 是否重复；
- 依赖是否存在；
- 引用是否声明了对应依赖；
- SKU 是否来自合法搜索步骤；
- 图中是否存在环；
- 参数数量是否超过 ToolSpec 限制。

LLM 只拥有“提议计划”的权利，计划只有通过确定性验证后才能执行。

### 8.3 Template Planner 是安全降级，不是重复实现业务大脑

当动态 Planner 超时、JSON 非法或连续生成无效计划时，系统可以退回 `TemplatePlanner`。模板负责常见、安全且可预测的基础流程，例如商品搜索后查询报价。

这种设计使 LLM 故障不会直接拖垮整个 Agent，同时又不会退化成只支持固定脚本。

---

## 9. DAG 分层并发、引用解析与幂等重试

`PlanExecutor` 按拓扑层执行计划：

- 同一层、没有依赖关系的步骤通过 `asyncio.gather()` 并发；
- 下游步骤只有在依赖成功后才执行；
- `Ref` 在工具调用前解析为真实结构化参数；
- 依赖失败时，下游标记为 dependency error，而不是带空参数继续运行；
- 每个工具步骤生成稳定的幂等键；
- 可重试异常采用有限次数的退避重试；
- 显式标记为不可重试的异常立即停止。

Executor 不直接决定“答案好不好”，只负责把一个已经验证的执行图可靠地变成结构化结果。这让执行层保持单一职责。

---

## 10. 局部重规划与成功步骤复用

Agent 常见的低效做法是：最后一步失败后，把整条任务从头再执行一次。对于知乎公开问答和商品 API 访问，这会造成额外延迟、额度消耗和风控风险。

EviPick 在重规划后比较新旧步骤：

- `step_id`、工具、参数、依赖和关键性完全一致；
- 工具风险等级为 `READ`；
- 原步骤已经成功；
- 所有依赖也可以复用。

满足条件的步骤直接从上一轮 Execution 与 Evidence 中恢复，只重新执行改变或失败的分支。上游步骤变化时，其下游会自动失效，避免使用过期结果。

这相当于为 Agent 工具 DAG 实现了一层轻量的增量计算机制。

主要代码：

- `evipick_agent/core/executor.py`
- `evipick_agent/core/agent_loop.py`

---

## 11. 通用商品源协议：平台无关能力与开发适配器

代码通过 `CommerceAdapter` 协议，将 Agent 核心工具统一为：

```text
commerce_search
commerce_search_models
commerce_offer_details
commerce_price_history
```

Adapter 负责把这些标准动作转换为具体来源调用：

- `EbayCommerceAdapter`：eBay OAuth 与 Browse API；
- `MockCommerceAdapter`：本地固定商品目录，用于测试和离线演示；
- 知乎公开问答工具由 `register_zhihu_tools()` 独立注册，不混入商品 Adapter。

### 11.1 平台无关协议的价值

如果 Router、Planner、Evidence 和 Reporter 都依赖平台专用工具名称，切换商品源或新增来源时就需要在核心链路到处添加平台分支。

采用标准协议后：

- Router 只声明需要“商品搜索”；
- Planner 只生成 `commerce_*` 计划；
- Evidence 只理解统一商品字段；
- 运行时由 Registry 绑定具体 Adapter；
- 新平台主要在边界做字段归一化，不需要复制 Agent Loop。

### 11.2 运行时数据源选择

`build_runtime_agent()` 根据 `EVIPICK_COMMERCE_SOURCE` 选择一个商品源，默认 `ebay`，可选值只有 `ebay` 和 `mock`；`--mock` 参数优先于环境变量。两者对应的内部 `data_source` 分别是 `ebay_browse_api` 和 `mock_ebay`。

知乎口碑不是商品源模式：它作为独立辅助证据工具在所有运行模式下额外注册，通过 `EVIPICK_FEEDBACK_SOURCE=zhihu` 和 `EVIPICK_ZHIHU_COOKIE` 配置，只有用户同意且 Planner 判断必要时才访问。

主要代码：

- `evipick_agent/core/commerce.py`
- `evipick_agent/tools/ebay_browse.py`
- `evipick_agent/tools/mock_commerce.py`
- `evipick_agent/tools/zhihu.py`
- `tests/test_commerce_protocol.py`

---

## 12. eBay 接入不是简单翻译关键词

eBay 主链路包含：

- Production / Sandbox 环境隔离；
- OAuth Client Credentials；
- Token 缓存；
- Marketplace ID 校验；
- 中文和连写型号到英文检索词的结构化转换；
- 商品、价格、币种、成色、运费与链接归一化；
- 明显不相关配件和错误商品的过滤；
- 来源和价格口径披露。

`LLMGoalEnricher` 在检测到 eBay 商品源时，会把类似 `iphone18promax` 的输入规范为适合 Browse API 的 `iPhone 18 Pro Max`，同时禁止模型判断该型号是否真实发布、是否有货或价格是多少——这些事实必须交给 API。

Verifier 同时校验金额与币种，避免把 `USD 100` 错误表述为 `CNY 100`。最终回答还会说明刊登价不等于包含运费和税费的到手价。

---

## 13. Source-aware 多源证据模型

EviPick 不会把所有外部返回值统一称为“商品实时价”。不同来源保留各自语义：

| 来源 | 可以证明什么 | 不能证明什么 |
| --- | --- | --- |
| eBay Browse API | 当前刊登商品、刊登价、币种、成色和链接 | 最终含税含运费到手价 |
| 知乎公开问答 | 本次样本中的体验、型号提及和争议点 | 销量排行、全网口碑和实时价格 |
| SQLite 历史 | EviPick 实际观察并保存的价格 | 平台官方完整历史最低价 |

统一商品结果仍保留：

- `source`；
- `provider`；
- `price_source`；
- `price_scope`；
- `currency`；
- `observed_at`；
- `material_url` 或 `source_url`。

这使系统能够跨平台复用同一套执行协议，同时不抹掉事实含义的差异。

---

## 14. Evidence-first：把“模型知道”变成“系统能够证明”

### 14.1 所有事实先进入 EvidenceStore

工具结果不会直接拼进最终 Prompt，而是先写入 `EvidenceStore`。它负责：

- 按步骤保存结构化结果；
- 归一化旧商品工具名称；
- 建立可追溯价格与“币种 + 金额”索引；
- 建立允许引用的来源 URL 索引；
- 保存购买时机评分；
- 为 Planner、Reviewer 和 Reporter 生成受限证据视图。

### 14.2 给 LLM 的不是完整原始页面

`EvidenceStore.llm_view()` 只选择回答所需字段，并限制商品、回答和记忆数量。这样可以：

- 控制 Token 和延迟；
- 降低网页不可信文本中的 Prompt Injection 风险；
- 避免把 Cookie、调试字段或巨大原始载荷发送给模型；
- 让 Reviewer 和 Reporter 看到一致的事实结构。

知乎回答文本会被显式标记为不可信用户生成内容；长期记忆会被标记为上下文而非商品证据。

### 14.3 事实与推理分离

LLM 可以基于证据解释“为什么更适合”，但不能新增 Evidence 中不存在的价格、链接、库存或历史最低价。这是项目区别于普通一次性 Prompt 问答的关键。

---

## 15. 双层最终回答校验与可靠降级

最终回答经过两种校验能力：

### 15.1 LLM Response Verifier

模型基于 Goal、Evidence 和回答草稿返回：

- `accept`：可以直接输出；
- `rewrite`：事实可用但表达需要修正；
- `reject`：存在无法接受的事实或安全问题。

### 15.2 确定性 Verifier

规则校验器检查：

- 回答中的价格能否按币种和金额回溯到 Evidence；
- eBay 与知乎链接是否真实存在于证据中；
- 购买时机结论是否与计算结果一致；
- 是否出现“全网最低”“所有人都推荐”等无依据泛化。

### 15.3 修复 `LLM_VERIFICATION_FAILED` 的设计

模型校验器超时、返回非法 JSON 或传输失败，并不等于回答本身有事实错误。最新逻辑不会直接向用户暴露 `[校验未通过] LLM_VERIFICATION_FAILED`，而是转入确定性 Verifier：

- 规则校验通过：保留已验证的草稿；
- 规则校验不通过：使用确定性 Reporter 输出安全证据摘要；
- Trace 记录模型校验失败原因，但不把内部错误当成用户答案。

这区分了“校验服务故障”和“答案事实不可信”两个完全不同的问题。

---

## 16. 多轮会话不是简单拼接聊天记录

`ConversationSession` 保存结构化上下文：

- 品类、关键词和平台适配检索词；
- 币种、预算和偏好特征；
- 候选商品与知乎候选型号；
- 平台与内容访问授权；
- 当前等待阶段；
- 有界的最近轮次。

`ConversationManager._with_context()` 会针对不同状态恢复信息，例如：

- 用户先说“我想买充电器”，再说“手机”，第二轮是补充用途；
- 用户回答“eBay 吧”时，不把 `eBay` 当作商品品类；
- 用户说“第一款怎么样”时，尝试解析已经展示的候选；
- 用户只补充预算时，保留此前更具体的型号；
- 纯寒暄不强行继承挂起的购物目标。

`_update_context()` 再根据本轮 Goal 和 `workflow_stage` 更新状态，避免对话层和 Agent 层各自维护一套不一致的布尔变量。

### 16.1 默认商品源行为

用户未指定平台时，系统使用当前启用的默认商品源，并在回答中说明来源；不会再为普通请求强制询问平台。

用户明确指定一个当前未启用的平台时，Policy 会阻止执行，不能静默换成另一个平台冒充结果。

这同时解决了两种体验问题：

- 普通用户不需要先理解系统的平台配置；
- 明确的平台意图仍得到严格尊重。

---

## 17. 长期记忆已经接入 Agent 主链路

旧版本只有 MySQL / Qdrant 基础设施，当前版本已经完成 MySQL 长期偏好在 Agent Loop 前后的接入。

### 17.1 召回流程

```text
收到用户消息
  → 根据 user_id 和初始品类查询 MySQL active 记忆
  → 最多召回 8 条受限上下文
  → 注入 Goal Analyzer 和 Planner
  → 同时放入 EvidenceStore，标记为 context_only
```

记忆只用于偏好上下文，不能作为价格、商品或库存证据。本轮用户明确表达与旧记忆冲突时，本轮优先。

### 17.2 写入流程

每轮完成并保存来源消息后，`LLMMemoryExtractor` 只抽取用户本轮亲自表达的稳定偏好：

- 长期品牌偏好；
- 明确排除项；
- 明确的长期预算习惯；
- 长期平台偏好。

一次性预算、当前候选、地址、账号信息、健康信息和模型自行推断的偏好不会保存。只有置信度不低于阈值的项目才会写入。

### 17.3 幂等与用户隔离

- 记忆 ID 根据用户、类型、品类、属性、值和倾向生成稳定 UUID；
- 相同偏好重复表达时执行 upsert，而不是无限追加；
- 查询和删除都带 `user_id` 边界；
- MySQL 是 Source of Truth；
- Qdrant 命中还要回到 MySQL 校验归属和状态。

### 17.4 当前边界

Qdrant 已实现 Collection、写入、按用户过滤查询和删除接口，但自动 Embedding 与默认语义召回尚未接入主链路。当前 Agent 使用 MySQL 按用户和品类精确召回，不能把“向量基础设施已存在”描述成“语义记忆已经全自动运行”。

主要代码：

- `evipick_agent/llm/memory_extractor.py`
- `evipick_agent/runtime/memory.py`
- `evipick_agent/storage/mysql.py`
- `evipick_agent/vector/qdrant.py`
- `tests/test_agent_memory.py`

---

## 18. 外部访问采用状态机与执行层双重门控

受限外部能力不能只靠 Prompt 中一句“先询问用户”。EviPick 使用两层控制：

1. Conversation 状态机记录用户是否已经同意、是否确认继续查商品；
2. Planner 决策契约校验器检查计划是否遵守授权状态。

主要状态包括：

```text
idle
awaiting_clarification
awaiting_zhihu_consent
awaiting_platform_confirmation
awaiting_commerce_confirmation
```

具体行为：

- 知乎公开问答研究前先获得用户同意；
- 获得同意但尚未展示候选时，计划必须包含 `zhihu_search_feeds` 与带引用依赖的 `zhihu_model_extract` / `zhihu_product_review`，且不得提前调用商品搜索；
- 已有候选但用户未确认前，商品搜索计划会被 `COMMERCE_CONFIRMATION_REQUIRED` 拒绝；
- 未配置 `EVIPICK_ZHIHU_COOKIE` 或登录失效时返回 `ZHIHU_NOT_LOGGED_IN`，不生成无来源的型号推荐；
- 用户拒绝后不静默绕到另一个受限入口。

即使 LLM 生成了越权计划，Plan Validator、决策契约校验和会话授权状态仍可以阻止实际调用。

---

## 19. 知乎链路强调引用约束，而不是提及次数排序

知乎口碑链路包括：

1. 检查 `EVIPICK_ZHIHU_COOKIE` 是否已配置；
2. 在用户授权后通过 `zhihu_search_feeds` 搜索公开问答；
3. 通过 `zhihu_model_extract` 或 `zhihu_product_review` 提取带真实 URL 的型号候选；
4. 将候选、回答证据和用户需求交给 `LLMZhihuEvidenceAnalyzer`；
5. 输出匹配理由、优缺点、置信度和代表回答；
6. 用户确认后，通过 `commerce_search_models` 查询当前商品源。

分析器只能选择具有真实引用的候选。LLM 分析失败时，系统可以退回带引用的确定性提及频次排序，但会明确标记分析来源，不把提及次数解释为销量或质量排名。

该链路体现了“口碑证据”和“交易证据”的职责分离：知乎公开问答回答使用体验，eBay 或当前商品 Adapter 回答可购买商品和价格。

---

## 20. 多 LLM Provider 与结构化输出修复

Provider 层统一支持：

- OpenAI Responses API；
- DeepSeek Chat Completions；
- Anthropic Messages API；
- GLM 兼容接口。

上层 Goal、Planner、Reviewer、Reporter、Verifier 和 Memory Extractor 只依赖统一的 `BaseLLMProvider`。

Provider 统一处理：

- HTTPS Base URL 校验；
- 超时和状态码错误转换；
- JSON Schema 或 JSON 模式；
- Markdown code fence 清理；
- 非法 JSON 和空响应的有限重试；
- DeepSeek 等供应商的结构化输出兼容差异；
- 日志脱敏。

这使模型可以替换，而不会把供应商特有协议扩散到 Agent 业务层。

---

## 21. 可观测性围绕决策过程，而不是只看接口成功率

系统通过 `run_id`、`session_id` 和 `turn_id` 串联完整生命周期，记录：

- `turn.start` / `turn.finish`；
- `run.start` / `run.finish`；
- Router 初始分类；
- LLM 提议意图、置信度和是否被采用；
- 需求充分性判断；
- Planner 来源、计划和违规项；
- 工具调用、耗时、重试和结果摘要；
- Reviewer 决策和重规划；
- 复用步骤与停止原因；
- 最终校验来源、决策和问题；
- 记忆召回及写入结果。

HTTP 和 CLI Trace 还可以查看 Goal、Plan、Execution、Evidence 摘要和 Workflow Stage，便于回答以下问题：

- 为什么这轮追问了？
- 为什么没有调用 eBay？
- 为什么停止重规划？
- 哪个价格来自哪个工具？
- 为什么用了默认平台？
- 这条偏好是否真的被保存？

日志只记录安全摘要，不应输出 API Secret、Cookie、密码或完整敏感载荷。

---

## 22. HTTP、身份与持久化的工程化设计

项目同时提供 CLI 和 HTTP 入口。HTTP 层包含：

- 健康检查与就绪检查；
- 会话创建、对话、读取和删除；
- 价格历史查询；
- 降价监控读取与取消；
- `/v1` 路由的服务级 API Key 保护；
- Session ID 格式校验；
- 会话按用户隔离；
- 最大会话数、过期回收和历史轮数限制。

CLI 身份使用稳定的本地 Profile 到内部 `user_id` 映射，不把本地设备身份冒充成已验证账号。MySQL 会话仓库可以在进程重启后恢复上下文。

当前 API Key 属于服务级保护，不等同于完善的 Web 账号、OAuth、多租户权限系统。这一边界需要主动说明。

---

## 23. 价格历史与监控强调数据质量

价格历史不是简单地把每次请求追加一行：

- 同一商品的高频日内样本会聚合，避免某一天因为调用次数多而产生统计偏置；
- 重复快照可以替换，而不是虚增样本；
- 历史数据保留来源和价格口径；
- 外部历史需要足够密度和时间跨度才能参与判断；
- 本地观察天数不足时禁止声称“历史最低”；
- 时机结论必须能回溯到 Evidence 中的 `TimingScore`。

降价监控创建具有幂等性，保存后可以查询、触发和取消。当前仍缺少生产级后台调度和消息通知闭环，因此“监控模型与持久化已实现”不应包装成“完整提醒产品已上线”。

---

## 24. 相比普通聊天机器人或简单 RAG 的差异

| 普通实现 | EviPick 当前实现 |
| --- | --- |
| 单次 Prompt 直接回答 | Goal → Policy → Plan → Execute → Review → Answer → Verify |
| 关键词决定全部意图 | LLM 主语义判断，关键词只作安全降级 |
| 每个品类写追问规则 | LLM 通用需求充分性判断 |
| 模型输出自然语言计划 | 结构化 DAG、依赖与 Ref |
| 工具失败后整轮重跑 | 局部重规划并复用成功只读步骤 |
| 工具名与平台绑定 | `commerce_*` 协议 + Adapter |
| 网页全文直接塞给模型 | EvidenceStore 生成有界证据投影 |
| LLM 自己决定是否访问 | Policy、状态机和 Adapter 多层门控 |
| 价格只校验数字 | 同时校验币种、金额、链接和时机结论 |
| 校验模型异常就报失败 | 确定性 Verifier 接管并安全降级 |
| 聊天记录整体拼回 Prompt | 结构化会话状态与候选指代恢复 |
| 声称有“长期记忆” | 明确抽取范围、MySQL 权威存储和用户隔离 |
| 所有来源统一叫实时价 | 保留刊登价、展示价、第三方价和本地历史语义 |

---

## 25. 可测试性与当前测试基线

当前测试套件可收集 **222 项自动化测试**，覆盖：

- LLM 意图纠正与需求澄清；
- Agent Loop 多轮复核、重规划和停止条件；
- Planner Schema、DAG、引用和计划校验；
- Executor 分层执行、失败传播和成功步骤复用；
- 通用商品协议与 eBay / Mock Adapter 一致性；
- eBay OAuth、Token 缓存、查询归一化和币种校验；
- 知乎授权、Cookie 校验、候选引用和多轮确认；
- MySQL 迁移、身份、会话和长期记忆；
- Qdrant 用户过滤与向量维度校验；
- 价格历史质量、监控幂等与触发；
- HTTP API Key、会话管理和就绪状态；
- 多 LLM Provider 与非法 JSON 重试。

测试大量使用可注入 Provider Transport、Mock Adapter 和 Fixture，使核心决策逻辑不依赖真实外部平台即可验证。

需要注意：自动化测试通过不等于外部平台具有生产 SLA。eBay、知乎 Cookie 和账号风控仍需要单独进行真实环境冒烟检查。

---

## 26. 三个适合深入讲解的案例

### 26.1 “我想买充电器”为什么不能立即搜索

技术链路：

```text
Fallback Router 初步识别购物意图
  → LLM Goal 判断缺少适配设备
  → Conversation 进入 awaiting_clarification
  → 用户回答“手机”或“iPhone USB-C”
  → 结构化上下文合并原商品与新增约束
  → 信息足够后 Planner 才生成商品搜索计划
```

可讲亮点：通用语义充分性、跨轮上下文恢复、LLM 与状态机的边界。

### 26.2 “先看知乎，再去 eBay 查价”如何避免混淆证据

技术链路：

```text
知乎访问授权门控
  → 检查知乎 Cookie
  → 搜索公开问答
  → 只保留带引用候选
  → LLM 根据用户需求选 Top 3
  → 用户确认继续商品查询
  → commerce_search_models 交给 eBay Adapter
  → 最终回答分别标注口碑证据和商品证据
```

可讲亮点：多源证据编排、来源语义、引用约束和通用商品协议。

### 26.3 LLM 校验器返回非法 JSON 时为什么仍能安全回答

技术链路：

```text
LLM Reporter 已基于 Evidence 生成草稿
  → LLM Verifier 传输或 JSON 解析失败
  → 不把服务异常等同于事实失败
  → 确定性 Verifier 检查价格、币种、链接和时机结论
  → 通过则输出；不通过则使用确定性摘要
```

可讲亮点：错误分类、双层验证、可用性与事实安全之间的平衡。

---

## 27. 当前技术边界

以下能力目前不能作为已完整实现的亮点：

- 跨平台同款商品自动对齐；
- 运费、税费、汇率、优惠后的最终落地成本模型；
- Qdrant 自动 Embedding 与默认语义记忆召回；
- 用户侧记忆查看、确认、编辑和删除界面；
- 生产级定时监控和多渠道通知；
- 正式 Web 前端和完整账号权限系统；
- 全网最低价或平台官方完整历史最低价；
- 自动下单、付款或绕过平台风控。

主动说明这些边界不会削弱项目，反而能体现对数据真实性、外部依赖和生产化差距的准确判断。

---

## 28. 关键代码索引

| 能力 | 代码位置 |
| --- | --- |
| Agent 总编排 | `evipick_agent/core/agent.py` |
| 有界 Agent Loop | `evipick_agent/core/agent_loop.py` |
| 会话状态与上下文 | `evipick_agent/core/conversation.py` |
| Fallback / Policy Router | `evipick_agent/core/router.py` |
| LLM Goal 与需求充分性 | `evipick_agent/llm/goal_enricher.py` |
| LLM 动态 Planner | `evipick_agent/llm/planner.py` |
| 模板 Planner 与计划校验 | `evipick_agent/core/template_planner.py` |
| DAG 执行与步骤复用 | `evipick_agent/core/executor.py` |
| 统一商品协议 | `evipick_agent/core/commerce.py` |
| EvidenceStore | `evipick_agent/core/evidence.py` |
| 结果 Reviewer | `evipick_agent/llm/decision_reviewer.py` |
| LLM 回答生成 | `evipick_agent/llm/answer_reporter.py` |
| 最终 LLM 校验 | `evipick_agent/llm/response_verifier.py` |
| 确定性校验 | `evipick_agent/core/deterministic_verifier.py` |
| 长期偏好提取 | `evipick_agent/llm/memory_extractor.py` |
| MySQL 持久化 | `evipick_agent/storage/mysql.py` |
| Qdrant 向量接口 | `evipick_agent/vector/qdrant.py` |
| eBay Adapter | `evipick_agent/tools/ebay_browse.py` |
| Mock 开发适配器 | `evipick_agent/tools/mock_commerce.py` |
| 知乎公开问答 | `evipick_agent/tools/zhihu.py` |
| 知乎证据分析 | `evipick_agent/llm/zhihu_analyzer.py` |
| 价格历史与监控 | `evipick_agent/price/history.py`、`evipick_agent/price/monitor.py` |
| HTTP 服务 | `evipick_agent/entrypoints/server.py` |
| 日志与脱敏 | `evipick_agent/runtime/logging_setup.py` |

---

## 29. 总结口径

可以用下面这段话概括项目的技术价值：

> EviPick 的重点不是接入了多少电商平台，而是构建了一条可控的 LLM Agent 决策链。LLM 负责意图理解、通用需求澄清、动态规划和结果复核；确定性代码负责工具白名单、授权状态、DAG 校验、执行预算和事实追溯。项目通过通用 `commerce_*` 协议隔离 eBay 与 Mock 开发适配器差异，通过 EvidenceStore 和双层 Verifier 防止模型编造价格与链接，通过有界 Agent Loop 和成功步骤复用控制成本与外部访问风险，并将 MySQL 长期偏好召回真正接入每轮决策。即使模型或数据源失败，系统也能明确降级，而不是输出一个看似完整但无法验证的答案。

进一步概括，这套架构可以复用于任何“需要开放语义推理，但外部操作、成本和事实必须受控”的 Agent 场景：

```text
LLM 语义决策
  +
确定性 Policy 与权限边界
  +
可验证工具 DAG
  +
Evidence 事实层
  +
有界 Review / Replan
  +
可解释的失败降级
```
