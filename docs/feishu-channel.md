# 飞书收票渠道配置说明

AccuCount 的 AI 财税模块支持把飞书机器人的消息接入 **票据收件箱**：同事在飞书里发送文字票据要素或发票文件，系统自动识别入发票台账，并在原消息下回复处理结果。同一消息按 `message_id` 幂等去重，不会重复入账。

> 本期仅接入飞书，微信渠道暂不接入。所有飞书配置和密钥只保存在本地 `data/` 目录，不会上传到第三方。

## 1. 支持的消息

| 消息类型 | 处理方式 |
| --- | --- |
| 文字 `text` | 按文字要素识别：完整要素直接入发票台账；要素不足则归档为「待补充要素」 |
| 文件 `file` | 通过飞书 OpenAPI 下载并归档到 `data/intake/`，支持 PDF / XML / Excel / CSV / TXT / OFD / 图片（单文件 ≤ 20MB） |
| 图片 `image` | 下载归档，标记「待补充要素或等待 OCR」；当前版本尚未接 OCR |
| 富文本 `post` | 提取标题/正文文字与内嵌图片，分别作为文字项和图片项进入收件箱 |
| 其他（语音、视频、表情、卡片等） | 回复「暂不支持该类型消息」，不产生收件箱记录 |

识别成功后会回复示例：

```text
已收到票据：AI 财税收件箱 #12（已完成）
• 飞书电子发票.xml：已入台账，新增 1 张发票
请到 AccuCount 的「发票台账」核对并生成凭证草稿。
```

## 2. 两种接入方式

### 方式 A：长连接（推荐，本地/内网部署）

- 本系统作为客户端主动连接飞书开放平台 WebSocket，**不需要公网 IP、域名或 HTTPS 证书**。
- 后端主进程通过子进程运行 `python -u -m app.feishu_worker`；配置保存后自动启动/重启，服务退出时自动回收。长连接异常不会影响主服务与正常记账。
- 页面渠道卡片会每 5 秒刷新状态：未配置 / 已停用 / 连接中 / 已连接 / 连接异常 / 已停止。

### 方式 B：事件回调（有公网 HTTPS 地址）

- 请求地址：`https://<你的域名>/api/channels/feishu/events`
- 该入口不依赖登录态，自行校验 Verification Token 或 Encrypt Key（AES-256-CBC + SHA-256 签名），校验失败返回 401。
- 支持飞书 URL 验证（`url_verification` 返回 `challenge`）和加密事件解密。
- 回调先快速返回 200，再在后台下载附件、解析入收件箱并回复，避免飞书 3 秒超时重试；重复推送会被幂等跳过。

## 3. 飞书开放平台配置步骤（一次性）

1. 登录 [飞书开放平台](https://open.feishu.cn/)，创建「企业自建应用」。
2. 在「凭证与基础信息」复制 **App ID** 和 **App Secret**。
3. 在「添加应用能力」中启用 **机器人**。
4. 在「权限管理」开通：
   - `im:message`：收发单聊/群聊消息（用于接收消息事件、调用回复接口）
   - `im:resource`：下载消息中的文件/图片资源
5. 在「事件与回调 → 事件配置」订阅事件 **`im.message.receive_v1`**（接收消息）：
   - 长连接模式：选择「使用长连接接收事件」。保存 AccuCount 配置后，如果飞书后台提示长连接未建立，请确认 AccuCount 卡片状态为「已连接」再保存订阅。
   - 事件回调模式：选择「将事件发送至开发者服务器」，请求地址填 `https://<你的域名>/api/channels/feishu/events`，并复制页面显示的 Verification Token（如开启加密则再填 Encrypt Key）。
6. 在「版本管理与发布」创建版本并发布，可用范围覆盖需要发发票的同事。
7. 回到 AccuCount →「AI 财税 → 票据收件箱」→ 点击飞书收票渠道卡片的「配置飞书渠道」，填写 App ID / App Secret，点击「测试连接」成功后保存。

## 4. 页面使用

- **票据收件箱顶部卡片**：显示渠道状态、App ID、接入方式、自动回复、允许发送人、回调校验方式、事件回调地址、最近收票摘要与错误信息。
- **配置弹窗**：
  - `App ID` / `App Secret`：App Secret 留空表示保持已保存密钥不变；
  - `测试连接`：校验应用凭证与机器人能力，结果在弹窗内直接显示；
  - `启用飞书渠道`：关闭后保留配置但不再接收/处理消息；
  - `自动回复处理结果`：关闭后仍正常入收件箱，但不调用飞书回复接口；
  - `允许发送人 open_id`：留空不限制；非白名单成员发消息会被拒绝，并收到自己的 `open_id` 方便加入白名单；
  - `Verification Token` / `Encrypt Key`：事件回调模式使用，留空表示保持已保存值不变。
- **收件箱详情抽屉**：飞书来源的消息会额外显示「发送人 open_id」和「外部消息 ID」，均支持一键复制，方便配置白名单或排查问题。
- **只读角色**：可以查看渠道状态和收件记录，看不到「配置」按钮；所有写入接口后端也会返回 403。

## 5. 环境变量（可选，适合容器/无页面初始化场景）

配置文件 `data/feishu_config.json` 优先；不存在时才读取以下环境变量：

| 变量 | 说明 | 默认 |
| --- | --- | --- |
| `ACCUCOUNT_FEISHU_APP_ID` | 飞书应用 App ID | 空 |
| `ACCUCOUNT_FEISHU_APP_SECRET` | 飞书应用 App Secret | 空 |
| `ACCUCOUNT_FEISHU_ENABLED` | 是否启用（`1/true`） | `false` |
| `ACCUCOUNT_FEISHU_MODE` | `long_connection` / `webhook` | `long_connection` |
| `ACCUCOUNT_FEISHU_REPLY_ENABLED` | 是否自动回复（`0/false` 关闭） | `true` |
| `ACCUCOUNT_FEISHU_ALLOWED_SENDERS` | 允许发送人 open_id，逗号分隔 | 空（不限制） |
| `ACCUCOUNT_FEISHU_VERIFICATION_TOKEN` | 事件回调 Verification Token | 空 |
| `ACCUCOUNT_FEISHU_ENCRYPT_KEY` | 事件回调 Encrypt Key | 空 |
| `ACCUCOUNT_FEISHU_API_BASE` | 飞书 OpenAPI 基地址（测试用 mock） | `https://open.feishu.cn` |
| `ACCUCOUNT_FEISHU_DISABLE_WORKER` | 设为 `1` 时禁用长连接子进程（仅回调/测试） | 未设置 |

## 6. 本地数据文件

- `data/feishu_config.json`：渠道配置（含 App Secret，仅保存在本机；已纳入一致性备份 ZIP）。
- `data/feishu_status.json`：长连接/回调运行状态、最近收票摘要与错误，供页面展示。
- `data/feishu_worker.log`：长连接子进程日志。
- `data/intake/`：飞书消息下载的原始附件（与网页/Excel 导入附件共用）。

## 7. 常见问题

- **保存配置成功但卡片显示「连接异常」**：检查 App ID / App Secret 是否正确、应用是否已启用机器人能力、服务器能否访问 `open.feishu.cn`（长连接需要出网 WebSocket 443 端口）。可先点「测试连接」验证凭证。
- **飞书发消息后没有回复/没有进收件箱**：确认卡片状态为「已连接」（长连接）或「事件回调模式」（回调）、飞书后台已订阅 `im.message.receive_v1` 并发布新版本、应用可用范围包含发送人、机器人已在会话中；如配置了发送人白名单，确认对方 `open_id` 在白名单内。
- **提示「暂不支持文件 xx 的格式」**：当前支持 PDF / XML / Excel（xlsx、xlsm）/ CSV / TXT / OFD / 图片（jpg、jpeg、png 等）；可转换成 PDF 或 Excel 后重新发送。
- **回复失败但票据已入收件箱**：查看卡片底部「回复失败」提示，常见原因是机器人不在会话中或未开通 `im:message` 权限；不影响已识别的发票数据。
- **修改配置时 App Secret / Token 留空**：表示保持已保存值不变；更换 App ID 时则必须重新填写 App Secret。

## 8. 测试

```bash
cd backend
python test_feishu_channel.py
python test_ai_framework.py
```

`test_feishu_channel.py` 使用临时 `ACCUCOUNT_DATA` 与本地模拟飞书 OpenAPI 服务，覆盖配置权限、测试连接、回调校验/加密、文字/XML/图片/富文本消息、幂等去重、白名单、自动回复开关等 15 项检查，不会触碰真实数据。