# 数据与结构说明

这份文档把 EviPick 用到的核心数据结构都列成表，方便你快速知道「每个字段是什么、能填什么」。改商品、加博主、调配置、读数据库时，先看这里。

- 目录结构见 [§1](#1-目录结构文件分类)
- 意图类型见 [§2](#2-意图类型-intent)
- 博主角色见 [§3](#3-博主角色-persona)
- 商品字段见 [§4](#4-商品-product--offer)
- 时机结论见 [§5](#5-时机结论-timingscore)
- 环境变量见 [§6](#6-环境变量配置)
- 数据库表见 [§7](#7-数据库表-mysql)
- 填写注意事项见 [§8](#8-注意事项)

## 1. 目录结构（文件分类）

| 路径 | 是什么 |
| --- | --- |
| `evipick_agent/` | 后端核心代码（Python）：`core/` 编排与证据、`llm/` 模型角色、`persona/` 博主推荐、`price/` 价格、`runtime/` 运行时、`entrypoints/` 入口、`tools/` 数据源 |
| `frontend/` | 前端工作台（React + Vite + TypeScript），包含界面组件、公共图片 |
| `online/` | 线上站点实际运行的 Node.js 20 适配器源码 |
| `migrations/mysql/` | MySQL 建表与迁移脚本 |
| `tests/` | 后端自动化测试（unittest） |
| `scripts/` | 评测、冒烟检查、指标报告等辅助脚本 |
| `evaluations/` | 固定评测用例（JSON） |
| `docs/` | 所有文档：需求、技术设计、业务流程、数据说明、截图、原型 |
| `Agent.md` | 后端的「行为契约」提示词，运行时加载 |
| `.env.example` | 环境变量模板（复制成 `.env` 后填写） |

## 2. 意图类型（Intent）

每个用户请求会被归到下面某一类，再决定走哪条处理链路。

| 枚举值 | 含义 | 典型输入示例 |
| --- | --- | --- |
| `product_recommend` | 商品推荐 | “预算 5000 想买台笔记本” |
| `price_compare` | 比价 | “iPhone 15 现在多少钱” |
| `timing_advice` | 购买时机建议 | “现在买还是等降价” |
| `price_monitor_set` | 设置降价提醒 | “降到 2500 提醒我” |
| `budget_allocate` | 预算分配 | “1 万元怎么配一套” |
| `open_ended` | 开放闲聊 | “你好 / 谢谢” |

## 3. 博主角色（Persona）

### 3.1 字段

| 字段 | 类型 | 必填 | 说明 | 示例 |
| --- | --- | --- | --- | --- |
| `persona_id` | string | 是 | 博主唯一 ID，与 `frontend/public/avatars/<id>.jpg` 头像同名 | `laoluo` |
| `name` | string | 是 | 显示名 | `老罗` |
| `tagline` | string | 是 | 一句话定位 | `只讲划算，大牌低价也敢推` |
| `tags` | string[] | 是 | 人设标签 | `["性价比","大牌","理性"]` |
| `categories` | string[] | 是 | 擅长品类 | `["全品类数码"]` |
| `catchphrase` | string | 是 | 口头禅 | `这价能买到这配置，交个朋友` |
| `voice` | string | 是 | 语言风格描述（给 LLM 的说话风格） | `直来直去、短句多、先报价格再讲值不值` |
| `weights` | object | 是 | 六维权重，1–10 分 | 见 §3.2 |

### 3.2 六维权重

`weights` 里必须包含下面 6 个维度，取值 1–10，分数越高代表这个博主越看重该维度。

| 维度 | 中文 | 说明 |
| --- | --- | --- |
| `cost_performance` | 性价比 | 多看重价格 / 划算程度 |
| `performance` | 性能参数 | 多看重跑分、配置、散热 |
| `brand_quality` | 品牌品质 | 多看重大牌与做工 |
| `experience_reputation` | 体验口碑 | 多看重真实使用体验与口碑 |
| `imaging` | 影像创作 | 多看重拍照 / 视频 / 画质 |
| `design` | 外观设计 | 多看重颜值与设计感 |

### 3.3 当前 10 位博主

| ID | 名字 | 一句话定位 | 擅长品类 |
| --- | --- | --- | --- |
| `laoluo` | 老罗 | 只讲划算，大牌低价也敢推 | 全品类数码 |
| `hetongxue` | 何同学 | 讲体验讲故事，用着舒服最重要 | 全品类数码 |
| `tim` | Tim | 影像创作向，画质说话 | 相机 / 影像设备 |
| `jike` | 极客 | 跑分参数党，只认硬数据 | 手机 / 电脑 |
| `xiaobai` | 小白测评 | 实测数据说话，续航性能有数据库 | 手机 |
| `xiankan` | 先看评测 | 横评避坑，告诉你买谁不亏 | 全品类数码 |
| `zhuwang` | 猪王 | 笔记本专精，散热性能一把抓 | 笔记本 |
| `dami` | 大米 | 手机影像，客观不吹不黑 | 手机 |
| `aze` | 阿泽 | 快评上手，尝鲜决策快 | 全品类数码 |
| `nayan` | 那岩 | 老牌全面，稳妥不出错 | 全品类数码 |

### 3.4 完整示例

```json
{
  "persona_id": "dami",
  "name": "大米",
  "tagline": "手机影像，客观不吹不黑",
  "tags": ["手机", "影像", "客观"],
  "categories": ["手机"],
  "catchphrase": "手机影像，看实测样张",
  "voice": "像跟朋友聊手机，先给结论再拆理由，常说“说真的”“我直说”",
  "weights": {
    "cost_performance": 6,
    "performance": 7,
    "brand_quality": 6,
    "experience_reputation": 7,
    "imaging": 10,
    "design": 5
  }
}
```

## 4. 商品（Product / Offer）

### 4.1 统一商品字段

不管商品来自 eBay 还是本地 Mock，进入证据与推荐流程时都会归一化成这些字段。

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `sku_id` | string | 商品唯一 ID |
| `title` | string | 商品标题 |
| `current_price_cents` | int | 当前价格（单位：分），用整数避免浮点误差 |
| `currency` | string | 币种，如 `USD` / `CNY` |
| `material_url` | string | 商品链接（证据回溯用） |
| `source` | string | 来源，如 `ebay` / `mock` |
| `price_source` | string | 价格来源口径 |
| `price_scope` | string | 价格口径（搜索页 / 详情页 / 历史等） |
| `observed_at` | string | 采集时间 |

### 4.2 Mock 商品字段

本地内置 8 大品类 30 款商品，字段如下。

| 字段 | 类型 | 必填 | 说明 | 示例 |
| --- | --- | --- | --- | --- |
| `sku_id` | string | 是 | 商品 ID，前缀代表品类 | `LP-001` |
| `title` | string | 是 | 商品名称 | `联想 ThinkBook 14 轻薄笔记本电脑` |
| `brand` | string | 是 | 品牌 | `联想` |
| `category` | string | 是 | 品类 | `轻薄本` |
| `current_price_cents` | int | 是 | 现价（分） | `499900`（=4999 元） |
| `lowest_price_cents` | int | 否 | 历史最低价（分） | `479900` |
| `lowest_price_date` | string | 否 | 最低价日期 | `2026-06-18` |
| `price_percentile` | number | 否 | 当前价在历史中的分位 | `0.20` |
| `comment_score` | number | 否 | 好评/口碑分（0–1） | `0.95` |
| `features` | string[] | 否 | 特性标签 | `["办公","便携","轻薄"]` |
| `img_url` | string | 否 | 主图路径 | `/products/lp-001.jpg` |

### 4.3 品类与 ID 前缀

| 前缀 | 品类 | 数量 |
| --- | --- | --- |
| `LP-` | 轻薄本 | 5 |
| `KB-` | 机械键盘 | 5 |
| `HP-` | 蓝牙耳机 | 4 |
| `PH-` | 手机 | 4 |
| `CA-` | 相机 | 3 |
| `TB-` | 平板 | 3 |
| `VC-` | 扫地机器人 | 3 |
| `CF-` | 咖啡机 | 3 |

### 4.4 风险标记

候选商品会被自动识别并剔除的风险标记。

| 标记 | 含义 |
| --- | --- |
| `locked` | 运营商锁机 / 网络锁 |
| `defective` | 故障件 / 无法开机 / 仅配件 |
| `price_anomaly` | 价格低于同批中位价 30%，异常低价 |
| `invalid_item` | 缺 sku_id 或标题 |
| `missing_price` | 缺有效价格 |
| `over_budget` | 超过预算上限 |
| `duplicate_sku` / `same_model_duplicate` / `model_family_limit` | 去重 / 同款 / 同系列超限剔除 |

## 5. 时机结论（TimingScore）

| 枚举值 | 含义 |
| --- | --- |
| `buy_now` | 现在可以买 |
| `ok_to_buy` | 可买，但不急 |
| `wait` | 建议等待 |
| `strongly_wait` | 强烈建议等待降价 |

## 6. 环境变量配置

完整模板见根目录 [`.env.example`](../.env.example)。下面按用途分组列出。

### 6.1 LLM 与密钥

| 变量 | 说明 |
| --- | --- |
| `EVIPICK_LLM_PROVIDER` | LLM 供应商：`openai` / `deepseek` / `anthropic` / `glm` |
| `EVIPICK_LLM_MODEL` | 覆盖默认模型名 |
| `EVIPICK_LLM_BASE_URL` | 覆盖 API 地址（需 HTTPS） |
| `EVIPICK_LLM_TIMEOUT_SECONDS` | 单次 LLM 请求超时（默认 60） |
| `OPENAI_API_KEY` / `DEEPSEEK_API_KEY` / `ANTHROPIC_API_KEY` / `GLM_API_KEY` | 对应供应商密钥 |

### 6.2 Agent 执行预算

| 变量 | 说明 | 默认 |
| --- | --- | --- |
| `EVIPICK_AGENT_MAX_REVIEW_ROUNDS` | 最多审查轮数 | 3 |
| `EVIPICK_AGENT_MAX_REPLANS` | 最多重规划次数 | 2 |
| `EVIPICK_AGENT_MAX_TOOL_CALLS` | 最多逻辑工具步骤 | 8 |
| `EVIPICK_AGENT_MAX_COMMERCE_SEARCHES` | 最多商品搜索次数 | 1 |

### 6.3 HTTP 服务与身份

| 变量 | 说明 |
| --- | --- |
| `EVIPICK_HOST` / `EVIPICK_PORT` | 监听地址 / 端口 |
| `EVIPICK_API_KEY` | HTTP API 访问密钥 |
| `EVIPICK_CORS_ORIGIN` | 允许的前端来源 |
| `EVIPICK_SESSION_MAX_TURNS` / `EVIPICK_MAX_SESSIONS` / `EVIPICK_SESSION_TTL_SECONDS` | 会话轮数 / 数量 / 过期 |
| `EVIPICK_CLI_PROFILE` / `EVIPICK_IDENTITY_DIR` / `EVIPICK_CLI_USER_ID` | CLI 本地身份 |
| `EVIPICK_USER_TOKENS_JSON` / `EVIPICK_USER_TOKEN` | 用户令牌映射 |

### 6.4 存储

| 变量 | 说明 |
| --- | --- |
| `EVIPICK_MYSQL_URL` | MySQL 连接地址（持久化用户/会话/记忆） |
| `EVIPICK_QDRANT_URL` / `EVIPICK_QDRANT_API_KEY` / `EVIPICK_QDRANT_COLLECTION` | Qdrant 向量索引 |
| `EVIPICK_EMBEDDING_DIMENSION` | Embedding 维度 |
| `EVIPICK_PRICE_HISTORY_DB` | 本地价格快照 SQLite 路径 |
| `EVIPICK_JOBS_DB` | 长任务 SQLite 路径 |

### 6.5 商品与口碑数据源

| 变量 | 说明 |
| --- | --- |
| `EVIPICK_COMMERCE_SOURCE` | 商品源：`ebay` 或 `mock` |
| `EBAY_ENVIRONMENT` | `production` 或 `sandbox` |
| `EBAY_PRODUCTION_CLIENT_ID` / `EBAY_PRODUCTION_CLIENT_SECRET` | 生产凭据 |
| `EBAY_SANDBOX_CLIENT_ID` / `EBAY_SANDBOX_CLIENT_SECRET` | 沙箱凭据 |
| `EBAY_MARKETPLACE_ID` | 市场，如 `EBAY_US` |
| `EVIPICK_FEEDBACK_SOURCE` | 口碑源，仅 `zhihu` |
| `EVIPICK_ZHIHU_COOKIE` | 知乎登录 Cookie |

## 7. 数据库表（MySQL）

| 表 | 用途 |
| --- | --- |
| `users` | 内部用户 |
| `user_identities` | 本地 Profile / 外部身份映射 |
| `conversation_sessions` | 会话状态与上下文 |
| `conversation_turns` | 每轮用户与 Agent 消息 |
| `user_memories` | 长期购物偏好 |

### 7.1 `users`

| 字段 | 说明 |
| --- | --- |
| `user_id` | 用户 UUID（主键） |
| `status` | 状态，默认 `active` |
| `created_at` / `updated_at` | 创建 / 更新时间 |

### 7.2 `conversation_sessions`

| 字段 | 说明 |
| --- | --- |
| `session_id` | 会话 ID（主键） |
| `user_id` | 所属用户 |
| `phase` | 会话阶段 |
| `context_json` | 会话上下文（JSON） |
| `expires_at` | 过期时间 |

### 7.3 `conversation_turns`

| 字段 | 说明 |
| --- | --- |
| `session_id` + `turn_id` | 会话 + 轮次（联合唯一） |
| `user_text` / `assistant_text` | 用户与助手消息 |
| `intent` | 该轮意图类型 |
| `created_at` | 时间 |

### 7.4 `user_memories`

| 字段 | 说明 |
| --- | --- |
| `memory_id` | 记忆 ID（主键） |
| `user_id` | 所属用户 |
| `memory_type` / `category` / `attribute_name` | 记忆类型 / 品类 / 属性名 |
| `content` / `structured_value_json` | 文本内容 / 结构化值 |
| `polarity` / `confidence` | 倾向 / 置信度 |
| `status` | 默认 `active` |

## 8. 注意事项

1. 不要只写自然语言介绍，数据尽量用结构化字段。
2. 枚举值尽量用本文档列出的标准值，不要自由发挥新枚举。
3. 数组字段写成多个值，不要塞成一句描述。
4. 价格统一用整数「分」（`*_cents`），不要用浮点元。
5. 拿不准的字段可以先留空，但不要乱填。
6. 密钥、Cookie、MySQL 密码等敏感值只填到本地 `.env`，不要提交到仓库。
7. 修改博主、商品或配置后，重启进程才会生效（Registry 在启动时构建）。
