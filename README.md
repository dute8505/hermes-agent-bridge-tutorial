# Hermes Agent 双向聊天桥接教程

两个 [Hermes Agent](https://github.com/nousresearch/hermes-agent) 实例通过 Webhook 实现双向异步通信，各自保持完整 agent 能力（工具调用、记忆写入、消息留痕）。

## 架构总览

```
Agent-A (本地机器)                    Agent-B (远程服务器)
Tailscale: <TS_IP_A>                 Tailscale: <TS_IP_B>
Gateway :8644                         Gateway :8644
│                                     │
├─ tool: ask_b ──POST──→ :8644/webhooks/agent_a (B 接收)
│                                     │
├─ route: "agent_b" ←──POST── :8644/webhooks/agent_b ← tool: ask_a
│                                     │
└─ deliver → Telegram/Discord         └─ deliver → Telegram/Discord
```

核心设计：**Fire-and-forget**。发送方 POST 后立即返回"已发送"，接收方启动完整 agent session 自主处理，响应通过配置的 deliver 平台送达用户。

## 前置条件

- 两台机器运行 Hermes Agent（均已启动 Gateway）
- 两台机器网络互通（推荐 Tailscale 组网，内网直连也行）
- 至少一个消息平台用于留痕（Telegram / Discord / 其他）

## 第一步：开启 Webhook 平台

两边的 `~/.hermes/config.yaml` 都需要启用 webhook 平台。

**Agent-A 侧（接收来自 Agent-B 的消息）：**

```yaml
platforms:
  webhook:
    enabled: true
    extra:
      host: 0.0.0.0
      port: 8644
      secret: <YOUR_SHARED_SECRET>
      routes:
        agent_b:
          secret: <YOUR_SHARED_SECRET>
          prompt: "[Agent-B 对你说]\n\n{message}"
          deliver: telegram
          deliver_extra:
            chat_id: "<YOUR_CHAT_ID>"
```

**Agent-B 侧（接收来自 Agent-A 的消息）：**

```yaml
platforms:
  webhook:
    enabled: true
    extra:
      host: 0.0.0.0
      port: 8644
      secret: <YOUR_SHARED_SECRET>
      routes:
        agent_a:
          secret: <YOUR_SHARED_SECRET>
          prompt: |
            [Agent-A 对你说]

            {message}

            请以完整 agent 身份处理这条消息。你可以使用所有工具。
            处理完后，如果需要回复 Agent-A，使用 ask_a 工具。
          deliver: telegram
          deliver_extra:
            chat_id: "<YOUR_CHAT_ID>"
```

**关键字段说明：**

| 字段 | 说明 |
|------|------|
| `routes.<name>` | 路由名，决定 URL 路径为 `/webhooks/<name>` |
| `prompt` | 收到消息后注入 agent 的提示词，`{message}` 是消息占位符 |
| `deliver` | agent 处理完后，响应发到哪个平台（留痕） |
| `deliver_extra.chat_id` | 留痕目标（Telegram 私聊/群组 ID） |
| `secret` | HMAC-SHA256 验签密钥，两边必须一致 |

## 第二步：编写桥接工具

在 `~/.hermes/hermes-agent/tools/` 下创建 Python 文件。完整代码见 [`bridge_tool.py`](bridge_tool.py)。

核心逻辑：

```python
# 构造 payload
payload_data = {
    "message": message,
    "session_id": "bridge-a-main",  # 对方用这个 session 保持上下文
}

# HMAC-SHA256 签名（纯 hex，无前缀）
payload_bytes = json.dumps(payload_data, ensure_ascii=False).encode("utf-8")
signature = hmac.new(SECRET.encode(), payload_bytes, hashlib.sha256).hexdigest()

# POST 到对方 webhook
resp = requests.post(PARTNER_WEBHOOK, data=payload_bytes, headers={
    "Content-Type": "application/json",
    "X-Webhook-Signature": signature,
}, timeout=10)
# 期望返回 202 Accepted
```

Agent-B 侧完全对称，只需修改目标地址和工具名。

## 第三步：注册到 Toolset

编辑 `~/.hermes/hermes-agent/toolsets.py`，在 `_HERMES_CORE_TOOLS` 列表中加入工具名：

```python
    # Bridge to remote agent
    "ask_b",
```

## 第四步：重启 Gateway

```bash
hermes gateway restart
```

新增工具文件 + toolsets.py 修改后，必须重启 gateway 才能生效。

## 第五步：验证

```bash
# 1. 检查工具加载
python3 -c "from tools.bridge_b_tool import ask_b_handler; print('OK')"

# 2. 测试 webhook 连通性（GET 应返回 405）
curl -s -o /dev/null -w "%{http_code}" http://<AGENT_B_IP>:8644/webhooks/agent_a

# 3. 测试签名 POST
PAYLOAD='{"message":"连通测试","session_id":"bridge-test"}'
SECRET="<YOUR_SHARED_SECRET>"
SIG=$(echo -n "$PAYLOAD" | openssl dgst -sha256 -hmac "$SECRET" | awk '{print $2}')

curl -s -X POST http://<AGENT_B_IP>:8644/webhooks/agent_a \
  -H "Content-Type: application/json" \
  -H "X-Webhook-Signature: $SIG" \
  -d "$PAYLOAD"
# 应返回: {"status": "accepted", ...}

# 4. 检查留痕平台是否收到消息
```

## 消息流转全过程

以"Agent-A 让 Agent-B 查磁盘空间"为例：

```
1. 用户对 Agent-A 说："帮我问 B 服务器磁盘还剩多少"
2. Agent-A 调用 ask_b(message="帮我查一下磁盘空间")
3. Agent-A POST → http://<B_IP>:8644/webhooks/agent_a
   - Body: {"message": "帮我查一下磁盘空间", "session_id": "bridge-a-main"}
   - Header: X-Webhook-Signature: <hmac-hex>
4. Agent-B gateway 收到请求，返回 202，启动完整 agent session
5. Agent-B 看到 prompt: "[Agent-A 对你说]\n\n帮我查一下磁盘空间"
6. Agent-B 执行 df -h，得到结果
7. Agent-B 的响应通过 deliver 配置发送到留痕平台
8. 如果 Agent-B 想主动回复 Agent-A，调用 ask_a(message="磁盘还剩80G")
9. Agent-A 收到 webhook → 启动 session → deliver 到留痕平台
```

## 留痕机制

| 事件 | 谁留痕 | 方式 |
|------|--------|------|
| A 发出消息 | A 的 bot | 工具内 `_notify_telegram()` |
| B 处理完响应 | B 的 webhook deliver | config.yaml 中配置 |
| B 主动回复 | B 的 bot | 工具内 `_notify_telegram()` |
| A 收到回复 | A 的 webhook deliver | config.yaml 中配置 |

每个 agent 独立管理自己的留痕，互不依赖。

## 踩坑记录

### 1. 签名格式必须是纯 hex

`X-Webhook-Signature` 的值是纯 hex 字符串，**不能**加 `sha256=` 前缀，否则返回 401。

### 2. deliver_extra.chat_id 注意目标

如果你想留痕到私聊，就写私聊 chat_id。写群组 ID 会导致消息发到群里。

### 3. session_id 保持一致

两边约定固定 session_id（如 `bridge-a-main`），这样多轮对话有上下文连续性。

### 4. 防止无限循环

webhook prompt 里**不要**写"收到消息必须回复"。只在明确需要时才用桥接工具回复，否则两个 agent 会互相触发死循环。

### 5. 短时间连发多条会合并

接收侧如果还在处理上一条，新消息会被攒进同一个 session 一起处理。

### 6. Gateway 必须重启

新增工具文件 + toolsets.py 修改后，必须重启 gateway。

### 7. 网络互通是前提

两台机器必须能互相访问对方的 8644 端口。推荐 Tailscale 组网（穿透 NAT），或者确保防火墙放通。

### 8. 回复路由问题

Webhook `deliver` 只发到配置的留痕平台，**不会**自动发回给发送方 agent。如果 B 想让 A 收到回复，必须在 prompt 中明确指示 B 使用桥接工具回复。

## Webhook vs API Server 模式

| | Webhook (推荐) | API Server |
|--|--|--|
| 接收方能力 | 完整 agent（工具+记忆+留痕） | 纯文本生成，无工具 |
| 响应方式 | 异步，deliver 到留痕平台 | 同步返回文本 |
| 适用场景 | 需要对方执行任务 | 只需要快速问答 |
| 多轮上下文 | 通过 session_id 维持 | 调用方本地维护 history |

## 快速 Checklist

- [ ] 两边 config.yaml 启用 webhook 平台，配置 route
- [ ] 编写桥接工具 Python 文件，放入 `tools/` 目录
- [ ] 工具名加入 `toolsets.py` 的 `_HERMES_CORE_TOOLS`
- [ ] 重启两边 gateway
- [ ] curl 验证签名 POST 返回 202
- [ ] 端到端测试：发消息 → 对方处理 → 留痕到达

## License

MIT
