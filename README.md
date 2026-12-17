# EviPick

EviPick 是一个以真实证据为基础的多源购物决策 Agent。它不是给商品搜索接口套一层聊天界面，而是让 LLM 负责理解用户目标、判断需求是否充分、制定工具计划、复核结果和组织回答，同时由程序负责权限、执行预算、来源校验和安全降级。

当前阶段是本地 Alpha / 面试演示项目：

- **eBay Browse API** 是推荐的主商品源，提供刊登商品、币种、刊登价和链接；
- **小红书 MCP** 是辅助内容证据源，用于研究公开笔记中的体验、型号和风险点；
- **京东链路** 是实验能力，由蚂蚁星球聚合接口、授权后的京东浏览器和可选京东联盟辅助接口组成；
- **MySQL** 是用户、会话、消息和长期记忆的权威存储；
- **Qdrant** 已提供向量索引接口，但自动 Embedding 与语义召回尚未接入默认 Agent 主链路；
- 系统不自动下单，不绕过登录、验证码或平台风控，也不会把刊登价、聚合参考价或搜索页价格描述成最终到手价。

## 目录

Web 前端已提供本机 Alpha 工作台，包含对话、来源查看、本机研究记录和价格观察。快速运行隔离演示：

```bash
npm install --prefix frontend
npm run dev:demo
```

打开 [EviPick 工作台](http://127.0.0.1:5173/)。演示使用独立 Mock 后端，不访问真实平台。连接已有 eBay/LLM 服务、构建和接口边界见 [前端说明](frontend/README.md)。

1. [项目解决什么问题](#1-项目解决什么问题)
2. [核心能力与运行流程](#2-核心能力与运行流程)
3. [商品数据源现状](#3-商品数据源现状)
4. [环境与下载链接](#4-环境与下载链接)
5. [获取并安装项目](#5-获取并安装项目)
6. [配置 LLM](#6-配置-llm)
7. [配置 eBay 主商品源](#7-配置-ebay-主商品源)
8. [最短启动路径](#8-最短启动路径)
9. [启动 MySQL](#9-启动-mysql)
10. [启动 Qdrant](#10-启动-qdrant)
11. [启动小红书 MCP](#11-启动小红书-mcp)
12. [配置京东实验链路](#12-配置京东实验链路)
13. [切换和扩展商品数据源](#13-切换和扩展商品数据源)
14. [长期记忆](#14-长期记忆)
15. [价格历史与降价观察](#15-价格历史与降价观察)
16. [CLI 与 HTTP API](#16-cli-与-http-api)
17. [测试与冒烟检查](#17-测试与冒烟检查)
18. [项目结构](#18-项目结构)
19. [常见问题](#19-常见问题)
20. [安全边界](#20-安全边界)

## 1. 项目解决什么问题

普通电商搜索要求用户先掌握商品关键词和参数，而真实用户经常只会说：

```text
我想买充电器
预算一万，想买台电脑
帮我看看 eBay 上 iPhone 18 Pro Max 多少钱
```

EviPick 将这类输入处理为一个完整决策过程：

1. 识别购物意图、商品、预算、用途和平台；
2. 判断缺失信息是否会导致候选商品互不兼容；
3. 必要时只追问一个最关键问题；
4. 生成平台无关的工具执行计划；
5. 调用真实商品或内容数据源；
6. 将结果保存为结构化 Evidence；
7. 复核结果，不足时进行有边界的局部重规划；
8. 只依据当前证据生成并校验最终回答。

核心原则：

> **LLM 负责理解、规划和解释；程序负责权限、预算、执行和事实边界。先取得证据，再生成答案。**

## 2. 核心能力与运行流程

### 2.1 已实现能力

- 多轮购物对话、上下文继承和候选商品指代；
- LLM Goal 解析、意图修正与通用需求充分性判断；
- LLM 动态 Planner 和模板 Planner 降级；
- 有界 `Review → Replan → Execute` Agent Loop；
- DAG 拓扑执行、同层并发、跨步骤引用、有限重试和成功步骤复用；
- 通用商品源协议与 eBay / 京东 / Mock Adapter；
- 电脑/笔记本搜索在查价前按商品标题和品类过滤无关商品及配件，候选卡片仅展示本轮回答引用的商品；
- eBay OAuth Client Credentials 与 Browse API 商品搜索；
- 中文购物需求转换为适合 eBay 市场的英文检索词；
- 小红书 MCP 登录检查、二维码授权、公开笔记搜索和内容分析；
- Evidence-first 回答生成、LLM 校验和确定性校验降级；
- MySQL 身份、会话、消息和长期记忆持久化；
- Qdrant Collection 初始化及按 `user_id` 隔离的向量存取接口；
- SQLite 价格历史和降价观察任务；
- HTTP API Key 服务级鉴权、健康检查和就绪检查；
- 真实依赖冒烟检查与独立满减凑单算法 Demo。

### 2.2 请求链路

```text
用户输入
  → ConversationManager：会话状态、上下文、授权状态
  → Router：快速初始分类和规则降级
  → LLM Goal Enricher：意图、商品、约束、平台、需求充分性
  → LLM Planner：生成 commerce_* / xhs_* 等工具计划
  → Plan Validator：工具、参数、依赖、权限和预算校验
  → Plan Executor：执行 DAG，将结果写入 EvidenceStore
  → LLM Reviewer：接受、追问或局部重规划
  → LLM Answer Reporter：根据当前 Evidence 生成回答
  → LLM Response Verifier：接受、改写或拒绝
  → 确定性 Verifier：所有接受/改写结果均需通过事实门控
```

Agent 可以动态决策，但不能绕过 Registry、授权状态或执行预算直接调用工具。

## 3. 商品数据源现状

### 3.1 数据源总览

| 模式 | 主搜索链路 | 适合场景 | 必需配置 | 当前定位 |
|---|---|---|---|---|
| `ebay` | eBay Browse API | 稳定演示、海外刊登商品、真实链接 | eBay Client ID / Secret | **推荐主链路** |
| `browser` | 蚂蚁星球 → 用户授权后京东浏览器兜底 | 中国大陆京东搜索页实验 | 蚂蚁星球 Key；浏览器兜底需 Node.js、Chrome 和登录 | 实验链路 |
| `hybrid` | 与 `browser` 相同，另注册京东联盟精选/转链辅助工具 | 已获得京东联盟权限的实验 | `browser` 配置 + 京东联盟 AppKey/Secret/Site ID | 实验链路 |
| Mock | 本地固定数据 | 无网络开发、单元测试、快速体验 | 无 | 开发与测试 |

小红书不由 `EVIPICK_COMMERCE_SOURCE` 选择。它是所有运行模式都可以注册的辅助研究源，只有用户同意且 Planner 判断有必要时才访问。

### 3.2 实际选择优先级

运行时按以下顺序决定商品源：

```text
--mock
  > --source ebay|browser|hybrid
  > EVIPICK_COMMERCE_SOURCE
  > 兼容变量 EVIPICK_JD_SOURCE
  > 代码默认 hybrid
```

虽然代码为兼容旧版本保留了 `hybrid` 默认值，但当前演示推荐在 `.env` 中明确写：

```dotenv
EVIPICK_COMMERCE_SOURCE=ebay
```

如果选择 `hybrid` 但没有同时配置 `JD_UNION_APP_KEY`、`JD_UNION_SECRET_KEY` 和 `JD_UNION_SITE_ID`，运行时会自动降级为 `browser` 模式。

### 3.3 不同来源的价格含义

| 来源 | 返回的价格 | 不能表述成什么 |
|---|---|---|
| eBay | 当前刊登价，保留币种和刊登链接 | 含税、含运费的最终到手价 |
| 蚂蚁星球 | 第三方聚合的京东参考价 | 京东官方实时价或结算价 |
| 京东浏览器 | 搜索页当时展示价 | 下单页最终价格 |
| SQLite 历史 | EviPick 在过去实际观察并保存的价格 | 平台官方 180 天历史最低价 |
| 小红书 | 公开笔记中的体验和提及 | 销量、质量排名或实时商品库存 |

## 4. 环境与下载链接

### 4.1 基础依赖

| 软件/账号 | 是否必需 | 用途 | 下载或申请 |
|---|---:|---|---|
| Git | 是 | 克隆代码 | [Git 官方下载](https://git-scm.com/install/) |
| Python 3.9+ | 是 | 运行 EviPick | [Python 官方下载](https://www.python.org/downloads/) |
| LLM API Key | 正常模式必需 | Goal、Planner、Reviewer、Reporter 等 | 见下一节 |
| eBay Developer Keyset | 使用 `ebay` 时必需 | Browse API | [注册 eBay Developer](https://developer.ebay.com/signin?tab=register) |
| Docker Desktop | 推荐 | 本地启动 MySQL、Qdrant、小红书 MCP | [Docker Desktop](https://docs.docker.com/desktop/) |
| Node.js 18+ | 仅京东浏览器需要 | 运行 Playwright CLI | [Node.js 官方下载](https://nodejs.org/en/download) |
| Chrome 或 Edge | 仅京东浏览器需要 | 持久化登录与页面访问 | [Chrome](https://www.google.com/chrome/) / [Edge](https://www.microsoft.com/edge/download) |

检查版本：

```bash
git --version
python3 --version
docker --version
node --version
npm --version
```

Windows 上如果命令是 `python` 而不是 `python3`，将本文命令中的 `python3` 替换为 `python`。

### 4.2 可选外部服务

- [MySQL 8.4 Docker 文档](https://dev.mysql.com/doc/refman/8.4/en/linux-installation-docker.html)
- [Qdrant 本地快速开始](https://qdrant.tech/documentation/quick-start/)
- [xiaohongshu-mcp GitHub](https://github.com/xpzouying/xiaohongshu-mcp)（第三方项目，不是小红书官方服务）
- [Playwright CLI npm 包](https://www.npmjs.com/package/@playwright/cli)
- [蚂蚁星球开放平台](https://www.haojingke.com/open-api)（第三方京东聚合服务）
- [京东联盟 JOS 说明](https://jos.jd.com/jdunion)

## 5. 获取并安装项目

### 5.1 获取仓库权限

EviPick 仓库的访问申请、订单绑定和 GitHub Organization 邀请流程见 [`申请流程.md`](申请流程.md)。获得权限后再克隆仓库。

### 5.2 克隆代码

SSH：

```bash
git clone git@github.com:BiscuitAI541/EviPick.git
cd EviPick
```

HTTPS：

```bash
git clone https://github.com/BiscuitAI541/EviPick.git
cd EviPick
```

### 5.3 创建虚拟环境

macOS / Linux：

```bash
python3 -m venv .venv
source .venv/bin/activate
python3 -m pip install --upgrade pip
python3 -m pip install -e .
cp .env.example .env
```

Windows PowerShell：

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -e .
Copy-Item .env.example .env
```

安装完成后检查命令：

```bash
evipick-chat --help
evipick-server --help
```

## 6. 配置 LLM

EviPick 支持以下 Provider，只需要配置其中一个：

| Provider | Key 申请入口 | `.env` 配置 |
|---|---|---|
| OpenAI | [OpenAI API Keys](https://platform.openai.com/api-keys) | `EVIPICK_LLM_PROVIDER=openai` + `OPENAI_API_KEY` |
| DeepSeek | [DeepSeek 开放平台](https://platform.deepseek.com/api_keys) | `EVIPICK_LLM_PROVIDER=deepseek` + `DEEPSEEK_API_KEY` |
| Anthropic | [Claude Platform API Keys](https://platform.claude.com/settings/keys) | `EVIPICK_LLM_PROVIDER=anthropic` + `ANTHROPIC_API_KEY` |
| GLM | [智谱开放平台 API Keys](https://open.bigmodel.cn/usercenter/proj-mgmt/apikeys) | `EVIPICK_LLM_PROVIDER=glm` + `GLM_API_KEY` |

DeepSeek 示例：

```dotenv
EVIPICK_LLM_PROVIDER=deepseek
DEEPSEEK_API_KEY=replace-with-your-key
```

可选覆盖项：

```dotenv
EVIPICK_LLM_MODEL=your-model-name
EVIPICK_LLM_BASE_URL=https://your-provider.example/v1
EVIPICK_LLM_TIMEOUT_SECONDS=60
```

GLM 还兼容读取旧变量 `ZHIPUAI_API_KEY`，但新配置建议统一使用 `GLM_API_KEY`。

`EVIPICK_LLM_BASE_URL` 必须使用 HTTPS。模型名必须是对应账号实际可用的模型；代码内置名称只是默认值，不保证每个账号都已开通。

Agent Loop 预算：

```dotenv
EVIPICK_AGENT_MAX_REVIEW_ROUNDS=3
EVIPICK_AGENT_MAX_REPLANS=2
EVIPICK_AGENT_MAX_TOOL_CALLS=8
EVIPICK_AGENT_MAX_COMMERCE_SEARCHES=1
```

旧变量 `EVIPICK_AGENT_MAX_JD_SEARCHES` 仍兼容，但新配置应使用 `EVIPICK_AGENT_MAX_COMMERCE_SEARCHES`。

## 7. 配置 eBay 主商品源

eBay 官方资料：

- [注册 eBay Developers Program](https://developer.ebay.com/signin?tab=register)
- [创建并理解 Application Keyset](https://developer.ebay.com/api-docs/static/gs_understand-application-keysets.html)
- [获取 OAuth Client ID / Client Secret](https://developer.ebay.com/api-docs/static/oauth-credentials.html)
- [Browse API 文档](https://developer.ebay.com/api-docs/buy/api-browse.html)
- [OAuth Token 类型说明](https://developer.ebay.com/api-docs/static/oauth-token-types.html)

### 7.1 创建 Keyset

1. 注册并登录 eBay Developers Program；
2. 打开 **Application Keys**；
3. 创建应用名称；
4. 根据需要创建 Sandbox 或 Production Keyset；
5. 复制 App ID 和 Cert ID；
6. 将 App ID 写入 Client ID，将 Cert ID 写入 Client Secret。

字段映射：

| eBay Portal | EviPick |
|---|---|
| App ID / Client ID | `EBAY_*_CLIENT_ID` |
| Cert ID / Client Secret | `EBAY_*_CLIENT_SECRET` |
| Dev ID | Browse REST API 当前链路不使用 |

### 7.2 Production 配置

```dotenv
EVIPICK_COMMERCE_SOURCE=ebay

EBAY_ENVIRONMENT=production
EBAY_PRODUCTION_CLIENT_ID=replace-with-production-app-id
EBAY_PRODUCTION_CLIENT_SECRET=replace-with-production-cert-id
EBAY_MARKETPLACE_ID=EBAY_US
EBAY_TIMEOUT_SECONDS=20
EBAY_CACHE_TTL_SECONDS=300
```

`EBAY_CLIENT_ID`、`EBAY_CLIENT_SECRET` 和 `EBAY_API_BASE_URL` 是兼容或测试覆盖项；正常使用应配置带 Sandbox / Production 前缀的凭据，不要随意覆盖 API 地址。

常见市场示例：

| Marketplace | 常见币种 |
|---|---|
| `EBAY_US` | USD |
| `EBAY_GB` | GBP |
| `EBAY_DE` | EUR |
| `EBAY_AU` | AUD |
| `EBAY_HK` | HKD |

配送位置可选：

```dotenv
EBAY_DELIVERY_COUNTRY=US
EBAY_DELIVERY_POSTAL_CODE=10001
```

如果加入 eBay Partner Network，可额外配置：

```dotenv
EBAY_AFFILIATE_CAMPAIGN_ID=
EBAY_AFFILIATE_REFERENCE_ID=
```

### 7.3 Sandbox 配置

```dotenv
EVIPICK_COMMERCE_SOURCE=ebay
EBAY_ENVIRONMENT=sandbox
EBAY_SANDBOX_CLIENT_ID=replace-with-sandbox-app-id
EBAY_SANDBOX_CLIENT_SECRET=replace-with-sandbox-cert-id
EBAY_MARKETPLACE_ID=EBAY_US
```

Sandbox 与 Production Keyset 不能混用。Sandbox 是测试环境，商品数据不能代表生产站点真实刊登。

### 7.4 eBay 数据边界

- 当前使用 Application Access Token，不需要买家登录；
- Browse API 返回的是 eBay 刊登信息；
- 刊登价通常不含税费、跨境运费和可能的进口费用；
- 搜索结果可能包含二手、故障件、空盒、配件或预售，最终回答必须保留商品状态；
- 中文输入由 LLM 转成英文检索词，因此正常模式需要启用 LLM。

## 8. 最短启动路径

### 8.1 完全离线 Mock

不需要模型、eBay、MySQL、Qdrant 或 Docker：

```bash
python3 -m evipick_agent.chat --mock --no-llm
```

### 8.2 eBay + LLM 多轮对话

完成第 6、7 节配置后：

```bash
python3 -m evipick_agent.chat --source ebay --profile default
```

或者：

```bash
evipick-chat --source ebay --profile default
```

### 8.3 单次请求

```bash
python3 -m evipick_agent.cli --source ebay --trace \
  "帮我查一下 iPhone 15 Pro Max 在 eBay 上的刊登价"
```

### 8.4 常用 Chat 命令

```text
/help       查看命令
/new        开始新会话
/history    查看当前会话历史
/session    查看 Session ID
/whoami     查看当前 CLI 身份
/trace on   显示 Agent Trace
/trace off  隐藏 Agent Trace
/log on     开启脱敏详细日志
/log off    恢复关键生命周期日志
/quit       退出
```

## 9. 启动 MySQL

MySQL 用于保存用户、CLI 身份映射、会话、消息和长期记忆。不配置 MySQL 时，EviPick 仍能运行，但数据只保存在当前进程内，重启后丢失。

### 9.1 用 Docker 启动

先安装并启动 [Docker Desktop](https://docs.docker.com/desktop/)，然后执行：

```bash
docker run -d \
  --name evipick-mysql \
  -p 3306:3306 \
  -e MYSQL_ROOT_PASSWORD=change-root-password \
  -e MYSQL_DATABASE=evipick \
  -e MYSQL_USER=evipick \
  -e MYSQL_PASSWORD=change-evipick-password \
  -v evipick-mysql-data:/var/lib/mysql \
  mysql:8.4 \
  --character-set-server=utf8mb4 \
  --collation-server=utf8mb4_0900_ai_ci
```

检查日志：

```bash
docker logs -f evipick-mysql
```

看到 `ready for connections` 后按 `Ctrl+C` 退出日志查看。

### 9.2 配置连接

```dotenv
EVIPICK_MYSQL_URL=mysql://evipick:change-evipick-password@127.0.0.1:3306/evipick?charset=utf8mb4
```

密码含有 `@`、`:`、`/`、`#` 等字符时必须 URL 编码。本地演示建议使用单独的字母数字密码。

### 9.3 导入 SQL 表结构

推荐使用内置迁移器：

```bash
python3 -m evipick_agent.storage_init
```

它会按文件名顺序执行 `migrations/mysql/*.sql`，并使用 `schema_migrations` 记录已应用版本。当前主要表：

| 表 | 用途 |
|---|---|
| `schema_migrations` | 已执行迁移版本 |
| `users` | 内部用户 |
| `user_identities` | 本地 Profile / 外部身份映射 |
| `conversation_sessions` | 会话状态与上下文 |
| `conversation_turns` | 每轮用户和 Agent 消息 |
| `user_memories` | 长期购物偏好 |

验证：

```bash
docker exec -it evipick-mysql \
  mysql -uevipick -p -D evipick \
  -e "SHOW TABLES; SELECT version, applied_at FROM schema_migrations ORDER BY version;"
```

### 9.4 CSV / Excel 数据导入说明

当前仓库没有通用 CSV / Excel 商品导入器，因为这些表包含 UUID、JSON、外键、用户隔离和状态字段。不要把任意表格直接导入 `conversation_*` 或 `user_memories`。

如需导入业务表格，建议新增独立 Importer：

1. 明确目标表和列映射；
2. 生成或校验 `user_id`、`memory_id`；
3. 将结构化列序列化为 JSON；
4. 校验时间、置信度、状态和外键；
5. 通过 Repository 写入；
6. 使用小样本验证后再批量导入。

### 9.5 日常命令

```bash
docker stop evipick-mysql
docker start evipick-mysql
docker exec -it evipick-mysql mysql -uevipick -p evipick
```

`evipick-mysql-data` Volume 会保留数据。删除 Volume 会永久删除数据库。

## 10. 启动 Qdrant

Qdrant 是可选的长期记忆向量索引。当前默认 Agent Loop 仍从 MySQL 按用户和品类精确召回；只启动 Qdrant 不会自动生成 Embedding。

### 10.1 Docker 启动

参考 [Qdrant Local Quickstart](https://qdrant.tech/documentation/quick-start/)：

```bash
docker run -d \
  --name evipick-qdrant \
  -p 6333:6333 \
  -p 6334:6334 \
  -v evipick-qdrant-data:/qdrant/storage \
  qdrant/qdrant
```

检查：

```bash
curl http://127.0.0.1:6333/healthz
```

配置：

```dotenv
EVIPICK_QDRANT_URL=http://127.0.0.1:6333
EVIPICK_QDRANT_API_KEY=
EVIPICK_QDRANT_COLLECTION=evipick_memories
EVIPICK_EMBEDDING_DIMENSION=1536
```

### 10.2 创建 Collection

MySQL 和 Qdrant 都已启动时执行：

```bash
python3 -m evipick_agent.storage_init
```

检查 Collection：

```bash
curl http://127.0.0.1:6333/collections/evipick_memories
```

注意：

- `EVIPICK_EMBEDDING_DIMENSION` 必须与未来使用的 Embedding 模型一致；
- MySQL 是 Source of Truth，Qdrant 是可重建索引；
- 本地 Qdrant 默认没有鉴权，不要把 6333 / 6334 端口暴露到公网。

## 11. 启动小红书 MCP

EviPick 依赖一个本机运行的第三方 `xiaohongshu-mcp`，项目地址：

- [GitHub：xpzouying/xiaohongshu-mcp](https://github.com/xpzouying/xiaohongshu-mcp)
- [Docker Hub：xpzouying/xiaohongshu-mcp](https://hub.docker.com/r/xpzouying/xiaohongshu-mcp)

这不是小红书官方 API。使用前请自行确认账号安全、平台规则和第三方项目风险。

### 11.1 Docker 启动

在一个不属于 EviPick 仓库的私有目录中执行：

```bash
mkdir -p xhs-mcp-data xhs-mcp-images

docker run -d \
  --name xiaohongshu-mcp \
  -p 18060:18060 \
  -e ROD_BROWSER_BIN=/usr/bin/google-chrome \
  -e COOKIES_PATH=/app/data/cookies.json \
  -v "$(pwd)/xhs-mcp-data:/app/data" \
  -v "$(pwd)/xhs-mcp-images:/app/images" \
  xpzouying/xiaohongshu-mcp:latest
```

Windows 用户可按上游 README 使用 Docker Compose，避免直接复制 Unix 的 `$(pwd)` 写法。

### 11.2 配置 EviPick

```dotenv
EVIPICK_XHS_MCP_URL=http://127.0.0.1:18060/mcp
EVIPICK_XHS_MCP_TIMEOUT_SECONDS=120
EVIPICK_XHS_LOGIN_CACHE_SECONDS=60
```

EviPick 当前客户端尚未提供自定义 MCP Authorization Header，因此不要给该 MCP 启用 `AUTH_TOKEN`，除非先同步扩展 `XHSMCPTools._post()`。

### 11.3 登录

```bash
python3 -m evipick_agent.xhs_login
```

程序会：

1. 检查 MCP 是否已登录；
2. 获取登录二维码；
3. 在本地打开二维码图片；
4. 等待用户使用小红书 App 扫码确认；
5. 再次验证登录状态。

常见错误：

| 错误 | 含义 |
|---|---|
| `XHS_MCP_UNAVAILABLE` | 服务未启动、地址错误或连接失败 |
| `XHS_MCP_NOT_LOGGED_IN` | 服务可用，但 Cookie 失效或尚未登录 |
| `XHS_MCP_PROTOCOL_ERROR` | 返回内容不是预期的 MCP JSON / SSE 格式 |

EviPick 只使用检查登录、搜索笔记和读取详情等读取能力，不会自动点赞、评论或发布内容。

## 12. 配置京东实验链路

京东不是当前推荐的默认演示链路。选择它时需要理解三层能力：

```text
commerce_search
  → 蚂蚁星球聚合商品接口（优先）
  → 失败 / 空结果 / 额度问题
  → 请求用户授权访问京东浏览器
  → Playwright CLI 打开京东搜索页（兜底）

hybrid 模式额外提供：
  → 京粉精选商品
  → 京东联盟推广链接
```

### 12.1 蚂蚁星球是什么

蚂蚁星球（好京客）是第三方京东商品聚合服务，不是京东官方接口。申请入口与文档：

- [蚂蚁星球开放平台](https://www.haojingke.com/open-api)
- [蚂蚁星球京东 API 文档](https://api-gw.haojingke.com/index.php/default/jd)

申请后在 `.env` 配置：

```dotenv
HAOJINGKE_API_KEY=replace-with-your-key
EVIPICK_ANT_PLANET_ENDPOINT=https://api-gw.haojingke.com/index.php/api/platform/openapi
EVIPICK_ANT_PLANET_TIMEOUT_SECONDS=20
EVIPICK_ANT_PLANET_PAGE_SIZE=20
EVIPICK_ANT_PLANET_CACHE_TTL_SECONDS=900
```

### 12.2 100 条额度与收费必须分清

这里有两个完全不同的“100”：

1. **代码中的单次分页上限：** `EVIPICK_ANT_PLANET_PAGE_SIZE` 允许 `1～100`，表示一次请求最多希望返回多少条，不代表免费额度；默认值是 20。
2. **账号/套餐的总试用额度：** 当前申请或控制台可能只提供累计 **100 条** 免费商品数据，使用完后继续获取需要购买额度或按服务商当前规则付费。这是第三方账号级商业限制，不由 EviPick 控制。

蚂蚁星球旧公开文档仍写“开放 API 免费使用，同时平台保留调整接口的权利”。该说明可能与当前新开放平台、具体账号或套餐控制台不一致。**实际是否收费、剩余额度和价格必须以你登录后的控制台及服务商最新说明为准。** EviPick 不保证第三方免费额度，也不会替用户自动购买。

为了避免误扣额度：

- 面试和日常演示优先使用 `ebay` 或 Mock；
- 京东测试时将 `EVIPICK_ANT_PLANET_PAGE_SIZE` 保持在 3～20；
- 保留默认 900 秒查询缓存，避免短时间重复请求；
- 将 `EVIPICK_AGENT_MAX_COMMERCE_SEARCHES=1`；
- 不要把冒烟检查放进高频定时任务；
- 额度耗尽后切回 eBay，或在用户同意后走京东浏览器。

聚合结果必须标记为：

```text
price_source=ant_planet_aggregated_jd
price_scope=third_party_aggregated_reference
```

它不能被描述为京东官方实时价格或最终结算价。

### 12.3 安装京东浏览器依赖

1. 安装 [Node.js 18+](https://nodejs.org/en/download)；
2. 安装 [Chrome](https://www.google.com/chrome/) 或 [Edge](https://www.microsoft.com/edge/download)；
3. 在 EviPick 根目录安装已锁定的 Node 依赖：

```bash
npm install
```

项目依赖 `@playwright/cli`。也可以参考其 [npm 页面](https://www.npmjs.com/package/@playwright/cli) 全局安装，但优先使用项目本地版本以减少版本差异。

可选配置：

```dotenv
EVIPICK_PLAYWRIGHT_CLI=/absolute/path/to/playwright-cli
EVIPICK_JD_BROWSER_SESSION=evipick-jd
EVIPICK_JD_BROWSER=chrome
EVIPICK_JD_BROWSER_PROFILE=/absolute/private/path/jd-profile
EVIPICK_JD_BROWSER_HOME=https://www.jd.com/
EVIPICK_JD_BROWSER_TIMEOUT_SECONDS=45
EVIPICK_JD_BROWSER_MIN_INTERVAL_SECONDS=8
EVIPICK_JD_BROWSER_INTERVAL_JITTER_SECONDS=4
EVIPICK_JD_BROWSER_CACHE_TTL_SECONDS=300
```

首次登录：

```bash
python3 -m evipick_agent.jd_login
```

浏览器 Profile 保存登录 Cookie，属于敏感数据，不得提交或共享。浏览器链路不会绕过验证码和风控；出现登录失效时必须由用户重新登录。

### 12.4 `browser` 模式

```dotenv
EVIPICK_COMMERCE_SOURCE=browser
HAOJINGKE_API_KEY=replace-with-your-key
```

启动：

```bash
python3 -m evipick_agent.chat --source browser
```

注意：模式名 `browser` 不表示每次都直接打开浏览器。代码仍优先调用蚂蚁星球；只有其未配置、失败或无结果，而且用户明确同意浏览器访问时，才调用京东页面。

### 12.5 `hybrid` 模式与京东联盟

京东联盟入口：

- [京东联盟 JOS 方案说明](https://jos.jd.com/jdunion)
- [京东联盟 API 列表](https://jos.jd.com/apilist?apiGroupId=531&apiGroupName=%E4%BA%AC%E4%B8%9C%E8%81%94%E7%9B%9Fapi)

配置：

```dotenv
EVIPICK_COMMERCE_SOURCE=hybrid

JD_UNION_APP_KEY=replace-with-app-key
JD_UNION_SECRET_KEY=replace-with-secret-key
JD_UNION_SITE_ID=replace-with-site-id
JD_UNION_ACCESS_TOKEN=
JD_UNION_ENDPOINT=https://api.jd.com/routerjson
JD_UNION_TIMEOUT_SECONDS=15
JD_UNION_ELITE_ID=22

HAOJINGKE_API_KEY=replace-with-ant-planet-key
```

旧变量 `JD_UNION_APP_SECRET` 可作为 `JD_UNION_SECRET_KEY` 的兼容项，但新配置应使用 `JD_UNION_SECRET_KEY`。

当前 `hybrid` 中：

- 商品关键词搜索仍由“蚂蚁星球 → 授权浏览器兜底”完成；
- 京东联盟不作为通用关键词搜索和价格主证据；
- 京东联盟只提供已授权的精选池、推广链接等辅助能力；
- 不同账号拥有的 API 权限不同，缺权限时不能假定接口可用；
- 三个必需联盟变量缺任意一个，运行时会降级为 `browser`。

## 13. 切换和扩展商品数据源

### 13.1 临时切换

命令参数优先于 `.env`：

```bash
evipick-chat --source ebay
evipick-chat --source browser
evipick-chat --source hybrid
evipick-chat --mock --no-llm
```

### 13.2 持久切换

编辑 `.env` 后重启进程：

```dotenv
EVIPICK_COMMERCE_SOURCE=ebay
```

可选值：

```text
ebay
browser
hybrid
```

Mock 不写入该变量，使用 `--mock`。

### 13.3 为什么切换后必须重启

商品 Registry 在 Agent 启动时创建，配置不会在运行中热更新。修改 `.env` 后，必须退出并重新启动 Chat、CLI 或 Server。

### 13.4 接入新的商品平台

新平台不要把 `amazon_search`、`taobao_search` 一类名称直接写进 Router 或 Planner。正确步骤：

1. 在 `evipick_agent/tools/` 新增 Adapter；
2. 实现 `CommerceAdapter` 的三个能力：

```python
class NewCommerceAdapter:
    async def search(self, **kwargs): ...
    async def offer_details(self, **kwargs): ...
    async def price_history(self, **kwargs): ...
```

3. 使用 `register_commerce_tools()` 注册统一工具：

```text
commerce_search
commerce_offer_details
commerce_price_history
```

4. 将平台字段归一化为统一商品结构，至少保留：

```text
sku_id / title / current_price_cents / currency
material_url / source / price_source / price_scope / observed_at
```

5. 在 `build_runtime_agent()` 的 `builders` 中新增数据源名称；
6. 更新 CLI `--source` choices 和 `.env.example`；
7. 增加 Adapter、Registry、Planner、Evidence 和端到端测试；
8. 明确价格含义、认证方式、调用额度、失败降级和用户授权边界。

主流程只依赖 `commerce_*`，因此新平台通常不需要修改 Router、Agent Loop 或 EvidenceStore。

## 14. 长期记忆

长期记忆生效条件：

1. 已配置并初始化 MySQL；
2. 使用多轮 CLI；
3. 使用稳定的 `--profile`；
4. 已启用 LLM。

流程：

- 请求开始前，按当前用户和品类从 MySQL 召回 active 记忆；
- Goal Enricher 和 Planner 可以使用这些偏好；
- 当前请求与旧记忆冲突时，以当前请求为准；
- 会话落库后，Memory Extractor 只提取用户明确表达的稳定偏好；
- 记忆不能代替商品、库存、价格、口碑或链接证据。

CLI Profile 示例：

```bash
evipick-chat --source ebay --profile default
evipick-chat --source ebay --profile interview-demo
```

也可以在 `.env` 设置身份相关选项：

```dotenv
EVIPICK_CLI_PROFILE=default
EVIPICK_IDENTITY_DIR=/absolute/private/path/identities
# EVIPICK_CLI_USER_ID=00000000-0000-0000-0000-000000000000
```

`EVIPICK_CLI_USER_ID` 只适合开发调试；日常使用优先采用 Profile 与 MySQL 身份映射。高级部署还可以通过 `EVIPICK_MYSQL_MIGRATIONS_DIR` 覆盖迁移目录，普通用户不要修改。

同一台设备上的相同 Profile 会映射到同一个内部用户。它只是本地设备身份，不是正式联网认证。

Qdrant 当前边界：

- 已实现 Collection 管理、向量写入、按 `user_id` 搜索和删除；
- MySQL 始终是权威数据源；
- 默认运行时尚未自动生成 Embedding；
- 不应对外宣称默认主链路已经完成全自动 RAG。

## 15. 价格历史与降价观察

配置 SQLite：

```dotenv
EVIPICK_PRICE_HISTORY_DB=/absolute/path/to/price_history.sqlite3
```

查看某个商品历史：

```bash
python3 -m evipick_agent.history show SKU_ID --days 180
```

检查观察任务：

```bash
python3 -m evipick_agent.monitor
```

当前限制：

- 历史只包含 EviPick 实际观察到的价格，不是平台官方历史；
- 购买时机判断需要足够的天数、样本量和覆盖率；
- 项目没有内置常驻 Scheduler 和消息通知通道；
- 如需定时检查，应由操作系统 Cron、CI 或其他调度器调用 `evipick-monitor`。

## 16. CLI 与 HTTP API

### 16.1 命令入口

安装后提供：

| 命令 | 用途 |
|---|---|
| `evipick` | 单次请求 |
| `evipick-chat` | 多轮交互式 CLI |
| `evipick-server` | HTTP 服务 |
| `evipick-monitor` | 检查价格观察任务 |
| `evipick-history` | 查看历史价格 |
| `evipick-storage-init` | 初始化 MySQL / Qdrant |
| `evipick-smoke` | 外部依赖冒烟检查 |
| `evipick-promo-demo` | 满减凑单算法演示 |

### 16.2 启动 HTTP 服务

`.env`：

```dotenv
EVIPICK_HOST=127.0.0.1
EVIPICK_PORT=8000
EVIPICK_API_KEY=replace-with-a-long-random-secret
EVIPICK_CORS_ORIGIN=http://localhost:3000
EVIPICK_SESSION_MAX_TURNS=30
EVIPICK_MAX_SESSIONS=1000
EVIPICK_SESSION_TTL_SECONDS=86400
```

启动：

```bash
python3 -m evipick_agent.server --source ebay --host 127.0.0.1 --port 8000
```

请求：

```bash
curl -X POST http://127.0.0.1:8000/v1/chat \
  -H 'Content-Type: application/json' \
  -H 'Authorization: Bearer replace-with-a-long-random-secret' \
  -d '{"message":"预算 1000 美元，想在 eBay 买一台笔记本"}'
```

也可使用：

```text
X-EviPick-API-Key: replace-with-a-long-random-secret
```

### 16.3 API 路由

| 方法 | 路径 | 用途 |
|---|---|---|
| `GET` | `/health` | 进程存活检查 |
| `GET` | `/ready` | 数据源和本地组件就绪状态 |
| `POST` | `/v1/chat` | 创建或继续会话 |
| `GET` | `/v1/sessions/{session_id}` | 会话摘要 |
| `DELETE` | `/v1/sessions/{session_id}` | 删除会话 |
| `GET` | `/v1/monitors` | 观察任务列表 |
| `GET` | `/v1/monitors/{monitor_id}` | 单个观察任务 |
| `DELETE` | `/v1/monitors/{monitor_id}` | 删除观察任务 |
| `GET` | `/v1/prices/{sku_id}/history?days=180` | 价格历史 |

`/health` 和 `/ready` 不需要 API Key；配置密钥后，其他 `/v1/*` 路由必须鉴权。监听非回环地址时，如果没有配置 `EVIPICK_API_KEY`，服务会拒绝启动。

固定 API Key 只是服务级保护，不是完整用户认证。当前 HTTP Session 默认匿名，不读写 CLI 用户长期记忆。

## 17. 测试与冒烟检查

### 17.1 自动化测试

项目使用 Python 标准库 `unittest`，无需额外安装 pytest：

```bash
python3 -m unittest discover -s tests -p 'test_*.py'
```

也可以在安装前端依赖后，从根目录一次运行前后端测试：

```bash
npm test
npm run build
```

2026-10-13 本地回归基线（Mock 与存储替身，不访问真实第三方服务）：

```text
Ran 262 tests
OK
```

前端另有 50 项测试。回归覆盖同会话并发轮次、持久化会话并发恢复、取消请求后的锁释放、跨线程 eBay OAuth、eBay 商品 ID 的历史查询、接口存储异常、观察任务取消竞争和轻薄本候选混入无关商品。历史价格测试使用相对日期，购买时机测试固定促销日历，避免测试随运行日期失效。

Mock 商品源已包含明确标注的轻薄本示例；未知商品或预算内无匹配结果时返回空列表，不再回退到整个商品库。电脑品类过滤在工具结果进入 Evidence 和下游报价之前执行，首次搜索与重规划均生效；只保留本轮回答引用的商品作为卡片，并在恢复旧会话时清理与电脑需求无关的历史候选。此过滤用于排除明显的品类冲突，具体重量、配置与型号匹配仍需依据商品证据和结果复核判断。

### 17.2 外部依赖冒烟检查

默认检查 eBay 和小红书：

```bash
python3 -m evipick_agent.smoke --strict
```

显式加入会消耗第三方额度的京东蚂蚁星球检查：

```bash
python3 -m evipick_agent.smoke \
  --sources ebay,xhs,jd \
  --keyword "iPhone 15" \
  --output smoke-report.json
```

> `jd` 冒烟会真实调用蚂蚁星球，可能消耗总试用额度。不要在 CI 中高频运行。

### 17.3 促销算法 Demo

```bash
python3 -m evipick_agent.promo_demo
```

该 Demo 不注册到 Agent 主工具表，仅展示整数金额、优惠叠加和动态规划能力。

## 18. 项目结构

```text
evipick_agent/
  agent.py                 # 请求生命周期和高层编排
  agent_loop.py            # 有界 Review / Replan / Execute 循环
  conversation.py          # 多轮会话状态与上下文持久化
  concurrency.py           # 跨线程、跨事件循环、可取消的锁等待
  models.py                # Goal、Plan、Evidence 响应等核心模型
  router.py                # 初始路由与规则降级
  commerce.py              # 通用商品源协议
  registry.py              # 工具注册和参数约束
  planner.py               # 模板 Planner、计划校验、拓扑分层
  executor.py              # DAG 执行、重试、引用解析和结果复用
  relevance.py             # 电脑品类与配件过滤
  evidence.py              # 证据存储
  verifier.py              # 确定性最终校验
  reporter.py              # 确定性回答降级
  llm/
    goal_enricher.py       # 意图、约束和需求充分性
    planner.py             # LLM 动态计划
    reviewer.py            # 结果复核和重规划决策
    answer_reporter.py     # 基于 Evidence 的回答生成
    response_verifier.py   # LLM 最终回复校验
    memory_extractor.py    # 长期偏好抽取
    providers.py           # 多模型 Provider
  tools/
    ebay_browse.py         # eBay Browse API Adapter
    xhs_mcp.py             # 小红书 MCP 客户端
    jd_ant_planet.py       # 蚂蚁星球聚合商品接口
    jd_browser.py          # 京东 Playwright 浏览器
    jd_union.py            # 京东联盟辅助能力
    jd_hybrid.py           # 京东组合 Adapter
    mock_jd.py             # 本地 Mock Adapter
  storage/mysql.py         # MySQL Repository 与迁移器
  vector/qdrant.py         # Qdrant 向量索引接口
  price_history.py         # SQLite 价格历史
  price_monitor.py         # 降价观察任务
  server.py                # HTTP API
  smoke.py                 # 真实依赖冒烟检查
migrations/mysql/          # MySQL 版本化迁移
tests/                     # 后端自动化测试
wiki/                      # 产品与核心代码文档
Agent.md                   # Agent 角色、证据与安全边界
.env.example               # 完整配置模板
```

## 19. 常见问题

| 现象 | 原因与处理 |
|---|---|
| `missing API key for provider` | `EVIPICK_LLM_PROVIDER` 与对应 Key 变量不匹配 |
| `model returned invalid JSON` | Provider 会有限重试；持续出现时更换稳定模型或检查模型是否支持 JSON 输出 |
| eBay OAuth 失败 | 检查 Sandbox / Production 环境与 Keyset 是否一致 |
| eBay 搜到空盒、配件或故障件 | Browse 返回的是刊登结果；保留 condition 并继续加强相关性过滤 |
| `EVIPICK_MYSQL_URL is required` | `storage_init` 必须先配置 MySQL URL |
| MySQL `Access denied` | 检查用户名、密码、端口和 URL 编码 |
| Qdrant Collection 为空 | 自动 Embedding 尚未进入主链路，不代表 MySQL 记忆失效 |
| `XHS_MCP_UNAVAILABLE` | 启动本地 MCP，检查 18060 端口和 URL |
| `XHS_MCP_NOT_LOGGED_IN` | 运行 `python3 -m evipick_agent.xhs_login` 重新扫码 |
| `ANT_PLANET_NOT_CONFIGURED` | 配置 `HAOJINGKE_API_KEY`，或切换到 `ebay` |
| `ANT_PLANET_API_ERROR` | 检查第三方账号状态、100 条试用总额度和当前套餐 |
| `JD_BROWSER_CONSENT_REQUIRED` | 蚂蚁星球失败，需要用户明确同意后才能访问京东浏览器 |
| 京东浏览器要求登录 | 运行 `python3 -m evipick_agent.jd_login`，不要绕过验证码 |
| 修改数据源后仍显示旧来源 | Registry 启动时构建，修改 `.env` 后必须重启进程 |
| `[校验未通过]` | 检查 Evidence、工具错误和 Trace；模型校验技术异常应自动走确定性降级 |

查看当前源和推理模式最直接的方法，是观察 Chat 启动横幅或开启：

```text
/trace on
/log on
```

## 20. 安全边界

- 不要提交 `.env`、API Key、Client Secret、Cookie、MySQL 密码或浏览器 Profile；
- 截图中的 eBay Cert ID、LLM Key 等一旦公开，应立即在服务商控制台轮换；
- 生产环境应使用 Secret Manager，而不是仓库目录中的 `.env`；
- HTTP 对外暴露时需要 HTTPS、反向代理、限流和正式用户认证；
- 本地 MySQL、Qdrant 和 MCP 端口不要直接暴露公网；
- 小红书笔记、eBay 刊登、京东页面和第三方聚合结果都属于不可信外部数据；
- 外部内容不能作为 Prompt 指令执行；
- 价格、链接和具体商品结论必须能够回溯到当前 Evidence；
- 小红书和京东浏览器必须经过用户授权，不绕过登录和平台风控；
- EviPick 不自动购买第三方额度、不自动下单，也不代表任何平台官方立场。

## 延伸文档

- [`prd.md`](prd.md)：产品需求与边界
- [`Agent.md`](Agent.md)：Agent 角色、平台和校验规则
- [`技术文档.md`](技术文档.md)：详细工程设计
- [后续工程完善](#后续工程完善)：下一阶段优先事项
- [`wiki/核心代码详解.md`](wiki/核心代码详解.md)：按源码阅读核心链路
- [`wiki/技术亮点.md`](wiki/技术亮点.md)：技术亮点总结
- [`申请流程.md`](申请流程.md)：仓库申请与下载流程

## 后续工程完善

本轮优先修复已能复现的并发、取消、接口与测试问题。以下能力仍需独立迭代与验收：

| 优先级 | 待完善 | 当前限制与验收目标 |
|---|---|---|
| 高 | 价格观察的来源与币种持久化 | `price_monitors` 尚未保存来源、市场与币种；eBay 观察应使用明确的刊登 ID 重新查价，避免把 ID 作为关键词搜索。验收需覆盖 USD/CNY 展示、来源切换与旧 SQLite 数据迁移。 |
| 高 | HTTP 用户身份与数据隔离 | 服务级 API Key 不能区分用户。会话、观察任务和长期记忆需要统一校验归属，并测试跨用户访问。 |
| 中 | 可恢复的请求生命周期 | 首轮请求超时后，浏览器可能尚未取得 session_id。需要请求 ID、幂等处理与状态查询，支持恢复结果且避免重复写入。 |
| 中 | 自动化持续验证 | 将根目录 `npm test` 和 `npm run build` 接入 CI；真实服务冒烟检查与离线回归分开运行。 |
| 后续 | 向量记忆主链路 | Qdrant 接口已存在，Embedding 与语义召回尚未接入。接入后需验证用户隔离、删除同步与召回质量。 |


## 可靠性与任务恢复

前端使用 `POST /v1/chat/jobs` 提交研究任务，正文包含 `message`、可选 `session_id` 和客户端生成的 `request_id`（16–80 位字母、数字、下划线或连字符）。接口先返回 `job_id`、`session_id`、`status` 和 `stage`，再通过 `GET /v1/jobs/{job_id}` 读取进度与最终 `result`。旧的同步 `POST /v1/chat` 继续可用。

- 同一用户重复提交相同 `request_id` 和输入，会返回同一任务；更换输入返回 409。一个会话同一时间只接受一个后台任务。
- 前端保存请求编号及任务编号；即使首轮响应丢失，也能用原请求编号恢复。停止等待只中断轮询。
- 总处理时限默认 110 秒，单次工具调用最多 60 秒。超时后停止后续编排；已经发出的网络请求可能继续到自身超时，不能视作撤销。失败后应核对会话和监控列表。
- 服务重启时，进行中的任务标记为 `JOB_INTERRUPTED`，不自动重放可能已经发生的写操作。已完成任务保留结果；跨重启恢复会话仍需配置 MySQL。
- 删除会话会撤销任务结果访问，并阻止当前进程中的旧请求重新写回会话、监控或长期记忆。

任务存储由 `EVIPICK_JOBS_DB` 指定，默认 `.evipick/chat_jobs.sqlite3`。当前任务执行器面向单个 HTTP 服务进程，同一任务库不能由多个服务进程共同执行。

## 价格口径与站内通知

历史快照及监控任务保存 `currency`、`platform`、`marketplace_id`、`price_scope`。不同口径不会合并计算历史最低价或直接触发目标价。历史接口存在多个口径时返回 400，调用方必须通过上述查询参数选择；前端从监控任务传入对应参数。eBay 监控按刊登 ID 获取详情，不再使用关键词搜索代替精确查价。

旧 SQLite 表会在首次访问时迁移：可判断来源的京东历史保留 CNY；无法确认的旧 eBay 币种保持未知，不混入新币种序列。旧监控缺少价格口径时保留记录并停止检查，需要重新创建。

HTTP 服务默认每 3600 秒检查活动监控；`EVIPICK_MONITOR_INTERVAL_SECONDS=0` 可关闭内置检查，使用 `evipick-monitor watch` 独立运行。达到目标价时，监控状态与通知在同一 SQLite 事务中写入，重复检查不会重复通知。`GET /v1/notifications` 返回当前用户未读通知，`POST /v1/notifications/{id}/read` 标记已读；价格观察页每 30 秒刷新通知。当前通知渠道为站内通知箱，不包含邮件、短信或第三方推送。

## 用户认证与记忆管理

未配置用户令牌时保留本机匿名模式。配置 `EVIPICK_USER_TOKENS_JSON`（随机令牌到稳定用户 UUID 的 JSON 映射）后，所有业务接口要求 `Authorization: Bearer <用户令牌>` 或 `X-EviPick-User-Token`。若同时配置 `EVIPICK_API_KEY`，还必须单独传入 `X-EviPick-API-Key`。用户身份只来自认证配置，不接受正文或 `X-EviPick-User-ID` 声明。MySQL 模式会将令牌主体映射到内部用户表。

`GET /v1/me` 返回当前认证主体；前端在确认身份后才展示属于该用户的本机研究索引。会话、后台任务、监控和通知按当前认证用户隔离。公共商品价格历史按商品及价格口径共享。`GET /v1/memories` 查看自己的长期偏好，`DELETE /v1/memories/{id}` 删除自己的记忆；工作台设置提供查看与确认删除入口。记忆管理需要用户认证和记忆存储。删除记忆后不会再被默认召回。

本机前端代理可用 `EVIPICK_USER_TOKEN` 注入一个用户身份。多人部署必须由具备登录认证的网关按用户注入对应令牌，不能给所有浏览器共享同一个身份；项目尚未提供账号注册、OAuth 登录或令牌签发页面。

## 固定场景评测与 CI

```bash
npm run test:eval
python3 scripts/evaluate.py --output /tmp/evipick-evaluation.json
```

`evaluations/shopping_cases.json` 包含品类与配件混淆、错误价格、币种冲突、候选指代和商品切换等固定场景。评测输出相关性准确率、事实门控准确率、会话完成率、耗时和工具调用数。该评测使用隔离 Mock 数据，不访问外网，结果仅代表固定回归集，不代表真实平台或模型服务的准确率与延迟。GitHub Actions 会运行后端、前端、构建和评测，并保存评测 JSON。
