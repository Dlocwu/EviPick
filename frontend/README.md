# EviPick 前端

沿用 [`../docs/design/evipick-preview.html`](../docs/design/evipick-preview.html) 的暖白与深绿视觉，使用 React + TypeScript + Vite 构建本机 Alpha 工作台。原页面案例保持独立，正式应用位于本目录。

## 安装与启动

需要 Node.js 20.19+ 或 22.12+、Python 3.9+。在项目根目录运行：

```bash
npm install --prefix frontend
npm run dev:demo
```

打开 <http://127.0.0.1:5173/>。这个命令同时启动前端和独立 Mock HTTP 后端，后端使用随机本机端口与临时 SQLite，不加载根目录 `.env`，不访问 LLM、eBay 或知乎，不使用已有 MySQL 或 `.evipick` 数据。停止命令后演示记录不再保留在服务端。

可用的 Mock 需求示例：

```text
预算1000元，推荐降噪蓝牙耳机
机械键盘降到600元提醒我
```

界面始终标明 Mock 来源；Mock 的商品链接不会作为真实商品链接打开。设置中另有纯界面演示模式，使用明确的候选占位，不调用任何后端。

## 连接已有服务

在另一终端按根目录 README 配置并启动已有 Python 服务：

```bash
python3 -m evipick_agent.entrypoints.server --source ebay
```

前端默认通过 `/api` 代理到 `http://127.0.0.1:8000`：

```bash
npm run dev
```

开发服务与演示服务使用相同前端端口，切换前先停止原命令。前端代理读取根目录 `.env` 及 `frontend/.env` 中的 `EVIPICK_API_URL`、`EVIPICK_API_KEY`，进程环境变量优先。这两个值只在 Vite 的 Node 服务端使用，不能改名成 `VITE_*`。前端不保存 LLM、电商或服务鉴权密钥。

服务未连接时会提供重新连接和界面演示入口，绝不静默用模拟数据替代真实查询。

## 已接入的页面与行为

- 决策工作台：自然语言输入、场景填入、完整回复、Markdown 安全展示、复制回答。
- 新建、继续、恢复会话；在浏览器保存最近 50 项索引，每项保存最近 30 轮。
- 我的研究：搜索、重命名与删除。重命名仅本机生效；删除会调用已有服务端删除接口。
- 授权卡片：知乎口碑研究、商品查价、平台切换。选择发送普通对话消息，最终由后端管理授权状态。
- Top 3 候选、知乎公开回答引用、来源详情抽屉和候选比较。
- 价格观察：读取列表、状态筛选、确认取消、实际历史价格记录。
- 明确的加载、空状态、请求失败、鉴权失败、服务未就绪和会话过期状态。
- 深浅主题、窄屏导航、键盘焦点、中文输入法 Enter 处理与减少动画偏好。

停止等待通过 `AbortController` 中止前端轮询。工作台通过后台任务接口提前取得 session_id 和 job_id，保存稳定 request_id；首轮提交响应丢失时也可用原 request_id 恢复同一任务。服务重启中断的任务不会自动重放写操作。

## 当前接口边界

| 体验 | 当前行为 |
| --- | --- |
| 任务进度 | 后台任务接口先返回任务编号，轮询后台实际阶段；最终回复完成后一次展示 |
| 候选报价 | `trace.recommendations` 按商品 ID 投影搜索/报价工具证据，返回价格（分）、原币种、原价、运费及运费币种、成色、卖家、图片和采集时间；确实缺失的字段保留空缺，不从回答文本推测 |
| 用户身份 | 支持服务端用户令牌或已认证网关注入；未提供账号注册与登录表单 |
| 网页二维码登录 | 无 Challenge API，提示在本机完成外部服务登录后继续 |
| 跨设备会话列表 | 无列表 API，本机索引和服务端按 ID 查询配合使用 |
| 观察与通知 | 后端定时检查、按用户隔离的监控与持久化站内通知；支持标记已读，不含邮件/短信 |
| 长期记忆与隐私管理 | 设置中可查看及确认删除当前身份的长期记忆，需要用户认证与记忆存储 |

支持服务级 API Key 和用户令牌；本机代理用 EVIPICK_USER_TOKEN 注入单个用户身份。多人使用需要已认证网关按用户转发令牌，不能共享同一用户令牌。

## 验证与构建

在项目根目录：

```bash
npm run test:frontend
npm run build
```

前端测试覆盖来源与币种边界、授权阶段、API 错误与超时、请求中断、历史恢复、浏览器存储不可用及不可信 Markdown 内容。构建产物在 `frontend/dist/`。

先启动 `npm run dev:demo`，再通过真实前端代理执行 Mock 接口联调：

```bash
npm --prefix frontend run test:integration
```

联调脚本只允许本机 URL 且强制检查 `mock_ebay` 来源，覆盖健康状态、对话、继续对话、会话读取、观察任务列表/取消及历史价格，不向真实来源发送写请求。

## 生产静态部署

`npm run preview` 用于本机查看构建结果，并支持与开发模式相同的服务端代理。正式部署将 `frontend/dist` 作为静态目录，并由同域网关代理 `/api/`。例如：

```nginx
server {
    listen 80;
    root /path/to/EviPick/frontend/dist;
    location / {
        try_files $uri $uri/ /index.html;
    }
    location /api/ {
        proxy_pass http://127.0.0.1:8000/;
        proxy_read_timeout 130s;
        # 如启用了服务级鉴权，在网关安全配置中注入对应 Header。
        # 不将 EVIPICK_API_KEY 放入浏览器脚本。
    }
}
```

当前后台任务执行器要求单个 HTTP 服务进程；账号登录、令牌签发及生产部署网关仍需由部署方提供。
