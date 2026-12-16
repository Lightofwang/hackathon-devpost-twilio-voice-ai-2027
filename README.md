# CallDesk — 语音预约与工单调度台

面向小商家（诊所、维修、理发、咨询类门店）的 Twilio Voice AI 智能体与可视化调度台（Twilio Voice AI Hackathon · Track 1: The Voice AI Agent）。

## 功能亮点

- **Twilio ConversationRelay 实时语音接入**：提供 `POST /twilio/voice` TwiML 入口与 `WS /ws/relay` WebSocket 处理器，支持 `setup`、`prompt`、`dtmf`、`interrupt`（barge-in 打断）与 `text` / `end` 指令返回。
- **零付费密钥本地运行**：默认内置规则 + 状态机对话大脑（`DialogueBrain`），覆盖 **预约、改期、取消、查工单、营业时间、转人工** 六大意图及兜底引导；配置 `LLM_PROVIDER` 与 `LLM_API_KEY` 后可切换 LLM（OpenAI / Anthropic / Gemini），异常时自动回落至规则引擎。
- **SQLite 业务工具层**：`check_availability`、`book_appointment`、`reschedule_appointment`、`cancel_appointment`、`lookup_ticket`、`escalate_to_human`，支持预约时间冲突检测、幂等键去重与取消后空档即时释放。
- **四视图原生 Web 控制台**：
  1. **通话台**：模拟来电对话、快捷话术、智能体意图与槽位状态、工具调用轨迹、人工插话接管、外呼触发器。
  2. **预约日历**：按日查看空档、手动新增预约、标记完成/取消预约。
  3. **通话记录**：按日期/结果筛选通话、查看逐轮转写抽屉、工单状态列表（电话号码脱敏显示后四位）。
  4. **设置**：营业时间、服务项目与时长、话术模板在线编辑并即时生效。

## 快速运行（零密钥本地模式）

```bash
cd projects/devpost-twilio-voice-ai-2027
pip install -r requirements.txt
uvicorn app.main:app --host 0.0.0.0 --port 8000
```

启动后浏览器访问 `http://localhost:8000` 即可体验：
- 顶部绿色徽章显示 **本地模拟（零密钥）**，可在「通话台」一键发起模拟预约并在「预约日历」实时查看结果。

## 环境变量（可选，用于接入真实 Twilio 与 LLM）

| 变量名 | 说明 | 默认值 |
| --- | --- | --- |
| `TWILIO_ACCOUNT_SID` | Twilio Account SID | 空（本地模拟模式） |
| `TWILIO_AUTH_TOKEN` | Twilio Auth Token | 空（本地模拟模式） |
| `TWILIO_PHONE_NUMBER` | Twilio 购买的号码（E.164） | 空 |
| `PUBLIC_BASE_URL` | 公网反代地址（用于生成 `wss://.../ws/relay`） | 自动从请求 `Host` 推导 |
| `LLM_PROVIDER` | 可选 `openai` / `anthropic` / `gemini` | 空（规则引擎） |
| `LLM_API_KEY` | LLM API 密钥 | 空 |
| `LLM_MODEL` | 自定义模型名称 | 各厂商默认轻量模型 |
| `CALLDESK_DB_PATH` | SQLite 数据库路径 | `data/calldesk.db` |

## 自动化测试

```bash
cd projects/devpost-twilio-voice-ai-2027
python3 -m unittest discover -s tests -v
```

测试覆盖：
- `tests/test_brain.py`：六类意图识别、中英文日期时间抽取、多轮预约/改期/取消、工单与转人工、LLM 失败自动回落规则引擎。
- `tests/test_tools.py`：空档计算、冲突检测（409）、幂等键去重、取消释放空档、工单查询与升级。
- `tests/test_api.py`：模拟通话全链路、电话脱敏、预约 CRUD、设置更新、外呼模拟、`POST /twilio/voice` TwiML 生成与 `WS /ws/relay` 事件往返。

## 界面说明（截图清单）

部署或本地启动后可在以下 4 个视图截取演示画面：
1. **通话台视图**：左侧点击「预约明天15:00剪发」，中间展示来电与智能体气泡，右侧展示 `intent: book`、`slots` 与 `check_availability` → `book_appointment` 工具调用轨迹。
2. **预约日历视图**：展示当日空档网格（绿色空闲 / 灰色已占）与已创建预约卡片。
3. **通话记录视图**：展示脱敏来电列表与右侧逐轮转写详情抽屉。
4. **设置视图**：展示营业时间、服务项目列表与话术模板编辑表单。

## Live call（真实 Twilio 联调说明）

本项目代码已就绪真实 Twilio ConversationRelay 接入；由于当前自动化开发环境未配置真实 Twilio 付费凭据与公网电话号码，未执行真实公网 PSTN 拨号。接入真实 Twilio 时只需：
1. 使用 ngrok / Cloudflare Tunnel 暴露 `http://localhost:8000` 为 `https://<your-domain>`；
2. 设置环境变量 `TWILIO_ACCOUNT_SID`、`TWILIO_AUTH_TOKEN`、`TWILIO_PHONE_NUMBER` 及 `PUBLIC_BASE_URL=https://<your-domain>`；
3. 在 Twilio Console 将号码的 **A call comes in** Webhook 指向 `https://<your-domain>/twilio/voice`（`HTTP POST`）；
4. 启动服务后顶部模式徽章自动切换为蓝色 **Twilio 已连接**，拨打 Twilio 号码即可进入 `WS /ws/relay` 实时语音对话。

## 开源协议

本项目基于 [MIT License](LICENSE) 开源。
