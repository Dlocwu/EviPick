# EviPick

**EviPick** 是一个以真实证据为基础的购物决策 Agent：先理解需求，再规划取证步骤，最后用「博主角色」把候选商品排成「1 款主推 + 2 款备选」。

**在线体验**：[https://37qiazi0powd4tyqh06.traesite.cn](https://37qiazi0powd4tyqh06.traesite.cn)

## 功能亮点

- **需求解析 → 取证规划 → 角色化推荐**：从一句自然语言里提取品类、预算和偏好，生成工具计划并核验商品证据，再由角色权重完成排序。
- **10 位结构化博主角色**：人设标签、口头禅、语言风格、擅长品类与 6 维选品权重，覆盖体验种草、参数实测、影像创作、横评避坑、稳妥综合等类型；助手回复头部展示当前角色头像。
- **实时商品检索与主图校验**：线上接入 eBay Browse API 实时检索商品，服务端校验商品主图可达性并剔除缺图/坏图商品；候选不足时用本地商品库补足，卡片展示商品主图与标签。
- **商品证据详情**：详情弹窗展示来源、价格、运费、成色、采集时间与商品标签；缺失字段不显示占位文案。
- **多轮聊天调整**：推荐后可以继续说“更看重续航”“预算降到 2500 以内”“不要红米”“换成耳机，预算 1000 以内”“1 万左右呢”，条件累计生效并实时更新候选卡片；每轮回复优先由大模型按角色人设与约束生成。
- **回答校验与收敛**：决策裁判 / 回复校验器拦截无依据价格、错配商品和未排序候选，让回答在 3 轮内收敛到明确推荐。
- **可离线演示**：内置 8 大品类 30 款标准化 Mock 商品与本地商品主图，不依赖外部平台即可完整走通流程。

## 界面预览

| 角色选择 | 推荐结果 |
| --- | --- |
| ![角色选择](docs/screenshots/role_cards.jpg) | ![推荐结果](docs/screenshots/candidate_cards.jpg) |
| 商品详情 | 继续追问 |
| ![商品详情](docs/screenshots/detail_dialog.jpg) | ![继续追问](docs/screenshots/followup_reply.jpg) |

## 快速开始（离线演示）

前置要求：Node.js 20+、Python 3.9+。

1. 安装前端依赖：

   ```bash
   npm install --prefix frontend
   ```

2. 启动本地演示（Mock 后端 + 前端）：

   ```bash
   npm run dev:demo
   ```

3. 打开 [EviPick 工作台](http://127.0.0.1:5173/)。

本地演示使用独立 Python Mock 后端，不访问真实平台；在线体验版接入 eBay Browse API 实时检索与大模型多轮回复，商品不足时由本地商品库补足。连接已有 eBay/LLM 服务、构建和接口边界见 [前端说明](frontend/README.md)。

## 技术栈

- **前端**：React 19、Vite 8、TypeScript、Vitest
- **Agent 后端**：Python 3.12、`evipick_agent`（角色流程、证据存储、工具规划、回答校验）
- **线上适配**：Node.js 20 适配器（同源 API、eBay Browse API、DeepSeek 多轮回复、前端构建产物），源码见 [online](online/README.md)
- **演示数据**：Mock 商品源（8 品类 30 款商品）、B 站真实博主头像、本地商品主图

## 目录与文档导航

仓库按「代码 / 配置 / 文档 / 评测」组织，先看这张表就能知道每个文件夹对应什么内容：

| 路径 | 是什么 | 给谁看 |
| --- | --- | --- |
| `evipick_agent/` | 后端：`core/` 编排与证据、`llm/` 模型角色、`persona/` 博主推荐、`price/` 价格、`runtime/` 运行时、`entrypoints/` 入口、`tools/` 数据源 | 开发 |
| `frontend/` | 前端：网页工作台界面（React + Vite + TypeScript） | 开发 |
| `online/` | 线上 Node.js 20 适配器：线上站点实际运行的 API、eBay 搜索与回复代码 | 开发/部署 |
| `migrations/` | 数据库建表脚本（MySQL） | 开发 |
| `tests/` | 自动化测试 | 开发 |
| `scripts/` | 评测、冒烟检查等辅助脚本 | 开发 |
| `evaluations/` | 固定评测用例数据 | 开发/评测 |
| `docs/` | 所有文档：产品需求、技术设计、开发难点、业务流程、截图、原型 | 所有人 |
| `Agent.md` | 后端的「行为契约」提示词，运行时会被加载 | 开发 |
| `.env.example` | 环境变量模板（复制成 `.env` 后填写） | 部署/开发 |
| `pyproject.toml` | Python 后端的打包与命令入口定义 | 开发 |
| `package.json` | 顶层脚本（一键测试、构建） | 开发 |
| `.github/workflows/` | 持续集成（CI）配置 | 开发 |
| `README.md` | 本文件：项目入口与完整使用说明 | 所有人 |

### 文档导航

- [完整使用指南（安装 / 配置 / API / FAQ）](docs/setup.md)
- [前端说明](frontend/README.md)
- [产品需求文档](docs/prd.md)
- [数据与结构说明](docs/data-reference.md)
- [技术设计文档](docs/technical-design.md)
- [业务流程说明](docs/business-flow.md)
- [技术亮点](docs/tech-highlights.md)
- [核心代码详解](docs/code-walkthrough.md)
- [项目开发难点](docs/development-challenges.md)
- [文档总目录](docs/README.md)

---

## 完整使用指南

从安装、配置、数据源、API 到常见问题与安全边界的完整手册见 [docs/setup.md](docs/setup.md)。
