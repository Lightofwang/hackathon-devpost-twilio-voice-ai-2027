# CallDesk — 语音预约与工单调度台

面向小商家（诊所、维修、理发、咨询类门店）的 Twilio Voice AI 智能体与可视化调度台（Twilio Voice AI Hackathon · Track 1: The Voice AI Agent）。

## 对照实验核心结果（[experiment.py](experiment.py)）

在相同的 **86 个**预约/到店确认与批量提醒/临时停接与预校验/连做组合/候补回补/改期/取消/查约/回头客画像/自我纠错/时段偏好/人工接管与恢复/工单/消歧/重试/合规/异常测试场景（隔离 SQLite 数据库、零付费密钥本地模式）下，对比 **无状态单轮基线（Stateless Baseline）**、**带工具校验的单轮基线（Guarded 1-Turn Baseline，已强化支持显式单号确认）** 与 **CallDesk（状态机 + 到店确认 + 停接预检 + 候补回补 + 连做时长 + 幂等防护）**：

| 指标 | Stateless Baseline | Guarded 1-Turn | CallDesk (Rules + FSM) | 变化 / 说明 |
| --- | --- | --- | --- | --- |
| 端到端任务完成率 | 22/86 (25.6%) | 35/86 (40.7%) | **81/86 (94.2%)** | 较无状态基线 **+68.6 pp**，较单轮校验基线 **+53.5 pp** |
| 多轮对话槽位保持率 | 2/6 (33.3%) | 2/6 (33.3%) | **6/6 (100.0%)** | 多轮追问、改期、服务切换、冲突改选 |
| 冲突/闭店恢复与消歧率 | 2/6 (33.3%) | 4/6 (66.7%) | **6/6 (100.0%)** | 号码归一化、多预约消歧、临近空档与顺延日期推荐 |
| 上下文、查约与接管准确率 | 1/12 (8.3%) | 1/12 (8.3%) | **12/12 (100.0%)** | 查约、回头客画像、中途改口纠错、最早/最晚偏好、接管暂停与恢复 |
| 候补与连做准确率 | 1/13 (7.7%) | 2/13 (15.4%) | **13/13 (100.0%)** | 冲突/闭店登记候补、取消/改期释放自动通知、转正防撞、75 分钟双项目连做校验 |
| 停接与预校验准确率 | 2/12 (16.7%) | 3/12 (25.0%) | **12/12 (100.0%)** | 停接原因拦截、分服务作用域封锁、影响预警脱敏、问名之前预判冲突/停接 |
| 到店确认与提醒准确率 | 0/12 (0.0%) | 5/12 (41.7%) | **12/12 (100.0%)** | 语音/DTMF 确认、消歧、改期自动重置、取消清空、停接/已确认/无号防误发、查约防误确认 |
| 冲突/营业时间/停接/幂等违规次数 | 13 | 1 | **0** | 零重复预约/候补/工单、零超营业时间或误入停接时段、零误确认 |
| 原始手机号 PII 泄露次数 | 3 | 0 | **0** | 全链路脱敏为 `***XXXX` |
| 单轮延迟（均值 / P95 / P99） | 0.338 / 0.463 / 0.836 ms | 0.408 / 0.894 / 0.958 ms | 0.889 / 1.398 / 1.764 ms | 均为本地毫秒级响应 |
| 外部 LLM/API 费用 | $0.00 | $0.00 | **$0.00** | 零密钥默认；可选接付费 LLM |

> **方法说明与诚实失败披露**：实验脚本 `python3 experiment.py` 直接调用仓库内真实 `DialogueBrain` 与 SQLite 工具层（非 mock），单轮延迟统计含本地 SQLite 读写。CallDesk 在 **5 个超分布复杂语境用例（`S33`–`S36`、`S49`）** 上未通过：模糊非钟点表达（`傍晚下班后左右`）、多人并发占坑（`帮我和我朋友约两位师傅`）、完全遗忘身份与单号（`忘了名字也忘了单号`）、条件触发改期（`如果明天下雨就改期`）以及双重否定服务排除（`别约洗头也别约剪发`；引擎现已安全拒绝误约被排除项目并反问剩余可选项目，但未盲猜 `常规咨询`/`设备检修`）——这清晰界定了零密钥规则引擎的能力边界，也是配置 `LLM_PROVIDER` / `LLM_API_KEY` 启用大模型语义解析的适用场景；本离线环境未运行真实付费 LLM 对比。详情与复现见 [JUDGES.md](JUDGES.md) 与 [COVERAGE.md](COVERAGE.md)。

## 功能亮点

- **Twilio ConversationRelay 实时语音接入**：提供 `POST /twilio/voice` TwiML 入口与 `WS /ws/relay` WebSocket 处理器，支持 `setup`、`prompt`、`dtmf`、`interrupt`（barge-in 打断）与 `text` / `end` 指令返回。
- **零付费密钥本地运行**：默认内置规则 + 状态机对话大脑（`DialogueBrain`），覆盖 **预约、改期、取消、查工单、营业时间、转人工** 六大意图及兜底引导；配置 `LLM_PROVIDER` 与 `LLM_API_KEY` 后可切换 LLM（OpenAI / Anthropic / Gemini），异常时自动回落至规则引擎。
- **SQLite 业务工具层**：`check_availability`（支持连做自定义时长与停接时段标注）、`probe_slot_status`（问名前预校验）、`book_appointment`、`confirm_appointment`（到店确认、防重复、改期重置与取消清空）、`list_unconfirmed_for_reminder`（批量提醒规划，自动跳过已确认、已提醒、无号与停接冲突）、`reschedule_appointment`、`cancel_appointment`、`add_to_waitlist`（候补回补与取消/改期释放自动通知）、`create_blackout` / `list_blackouts` / `delete_blackout`（分服务临时停接封锁与受影响客户预警）、`lookup_ticket`、`escalate_to_human`，支持预约时间冲突检测、幂等键去重与停接时段防误通知候补。
- **五视图原生 Web 控制台（`概览` → `通话台` → `预约日历` → `通话记录` → `设置`）**：
  1. **概览**：核心场景故事、来电闭环流程示意、实时库统计快照（含候补排队）与 86 场景受控实验实测对比。
  2. **通话台**：SSE 实时在线会话队列、分栏「模拟来电 / 外呼触发」控制、对话转写、到店确认/候补/连做快捷话术、人工接管暂停 AI 与一键「恢复 AI 托管」、回头客画像与工具调用轨迹。
  3. **预约日历**：顶部「到店确认进度与批量提醒」漏斗条（`待提醒`/`已提醒`/`已确认到店`/`待改期`/`停接拦截` + 一键 `批量提醒未确认` 与确认状态筛选）、按日查看空档（绿色空闲 / 灰色已占 / 琥珀停接 + 图例与当日停接说明）、手动新增预约、预约确认状态徽章、一键确认到店/服务端脱敏提醒外呼、标记完成/取消预约；底部含「候补队列与空档回补」面板与「临时停接与午休封锁」面板。
  4. **通话记录**：按日期/结果筛选通话（含 `confirmed`、`waitlist_joined`、`appointment_lookup`）、分页列表、逐轮转写详情抽屉（含回头客标识）、工单状态列表（电话号码脱敏显示后四位）。
  5. **设置**：营业时间、服务项目与时长、话术模板（含到店确认与候补确认模板）在线编辑并即时生效。

![CallDesk 首页概览](docs/screenshot-home.png)

## 快速运行（零密钥本地模式）

```bash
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
python3 -m unittest discover -s tests -v
```

测试覆盖：
- `tests/test_brain.py`：六类意图识别、中英文日期时间抽取、多轮预约/改期/取消、工单与转人工、LLM 失败自动回落规则引擎。
- `tests/test_tools.py`：空档计算、冲突检测（409）、幂等键去重、取消释放空档、工单查询与升级。
- `tests/test_api.py`：模拟通话全链路、电话脱敏、预约 CRUD、设置更新、外呼模拟、`POST /twilio/voice` TwiML 生成与 `WS /ws/relay` 事件往返。

## 界面说明（截图清单）

首页概览截图已保存于 [docs/screenshot-home.png](docs/screenshot-home.png)，其余视图可通过哈希地址直接访问：
1. **概览 (`/#overview`)**：不对称分栏首屏、来电闭环示意、3 步工作流与 86 场景受控实验实测账本。
2. **通话台 (`/#call-desk`)**：实时会话队列、模拟来电/外呼分栏控制、到店确认/候补/连做快捷话术、人工接管与恢复 AI、来电客户画像与工具调用轨迹。
3. **预约日历 (`/#calendar`)**：到店确认进度漏斗条与一键批量提醒未确认、当日空档网格（绿色空闲 / 灰色已占 / 琥珀停接 + 图例与说明）、手动新增与服务端脱敏提醒外呼、候补队列与空档回补面板，以及临时停接与午休封锁面板。
4. **通话记录 (`/#logs`)**：脱敏来电列表、KPI 统计条与右侧逐轮转写详情抽屉。
5. **设置 (`/#settings`)**：营业时间、服务项目列表与话术模板（含 `confirm_confirmed`、`waitlist_confirmed`）编辑表单。

## Live call（真实 Twilio 联调说明）

本项目代码已就绪真实 Twilio ConversationRelay 接入；由于当前自动化开发环境未配置真实 Twilio 付费凭据与公网电话号码，未执行真实公网 PSTN 拨号。接入真实 Twilio 时只需：
1. 使用 ngrok / Cloudflare Tunnel 暴露 `http://localhost:8000` 为 `https://<your-domain>`；
2. 设置环境变量 `TWILIO_ACCOUNT_SID`、`TWILIO_AUTH_TOKEN`、`TWILIO_PHONE_NUMBER` 及 `PUBLIC_BASE_URL=https://<your-domain>`；
3. 在 Twilio Console 将号码的 **A call comes in** Webhook 指向 `https://<your-domain>/twilio/voice`（`HTTP POST`）；
4. 启动服务后顶部模式徽章自动切换为蓝色 **Twilio 已连接**，拨打 Twilio 号码即可进入 `WS /ws/relay` 实时语音对话。

## 开源协议

本项目基于 [MIT License](LICENSE) 开源。
