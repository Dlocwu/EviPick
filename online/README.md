# 线上 Node 适配器

线上站点 <https://37qiazi0powd4tyqh06.traesite.cn> 实际运行的是这个 Node.js 20 适配器。它和 `evipick_agent/` 里的 Python 参考实现是两套代码；排查线上问题时，先看这个目录。

## 文件

| 文件 | 说明 |
| --- | --- |
| `server.mjs` | 单文件 HTTP 服务：静态文件、会话/任务 API、eBay Browse API、DeepSeek 回复、需求追问和重置 |
| `data.json` | 10 位博主、30 款商品、冷启动问题等线上数据 |
| `web/` | 前端构建产物，来自 `frontend/` |
| `build.sh` | 把运行时文件复制到 `dist/` |
| `run.sh` | Node 进程启动脚本 |

## 本地运行

Node 适配器不会自己读取 `.env`，需要先在当前 Shell 或部署配置里提供环境变量：

```bash
export DEEPSEEK_API_KEY=...
export EVIPICK_LLM_MODEL=deepseek-chat
export EBAY_ENVIRONMENT=sandbox
export EBAY_SANDBOX_CLIENT_ID=...
export EBAY_SANDBOX_CLIENT_SECRET=...
export EBAY_MARKETPLACE_ID=EBAY_US
node server.mjs
```

启动后访问 <http://127.0.0.1:8000/>。也可以设置 `PORT` 改变端口。

**不要**把 DeepSeek Key、eBay Secret 或部署平台里的 `execution_config.json` 提交到仓库。

## 线上部署

这是 Trae 平台上的 Node.js 20 应用：

- `build.sh` 会把 `server.mjs`、`data.json`、`run.sh` 和 `web/` 放进 `dist/`；
- `run.sh` 启动 `node server.mjs`，监听 `PORT`（默认 8000）；
- 环境变量由部署平台注入。

修改 `frontend/` 后需要重新构建，并把 `frontend/dist` 的产物更新到 `web/`；只改 `server.mjs` 不需要重建 `web/`。

## 已实现的行为

- 新需求在开始搜索前先做需求完整性判断；缺少商品品类/用途、电脑用途等关键信息时先追问，补充后继续原流程。
- 支持多轮条件调整（预算、品牌、排除项、品类切换），并用本地商品补足 eBay 候选。
- 回复优先由 DeepSeek 按角色口吻生成，价格校验失败时回退模板。
- 会话内重置：输入 `重新来`、`重新开始`、`重来`、`重置`、`从头来`、`换个需求`、`换需求`、`清空条件` 会清空当前分类、预算、特征和候选，并保留当前博主角色；也可以带新需求，例如 `重新来，想买耳机`。
- 页面右上角「新决策」是另一条路径：新建/切换会话，不删除历史记录。
