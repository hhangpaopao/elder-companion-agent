# 调研笔记：Personal Agent 是怎么写的

> 日期：2026-11-27 · 阶段：讨论期，**只调研，未写任何项目代码**
> 触发：用户定语言为 Python，要求「去看看 personal agent 怎么写」
> 纪律：先查真实实现再下结论；区分一手 / 二手；不确定的如实标注

## 一、查了什么（出处与可信度）

| 来源 | 类型 | 拿到什么 | 可信度 |
|---|---|---|---|
| `github.com/HKUDS/nanobot` README | **一手** | 项目定位、Python 3.11+、MIT、港大 HKUDS、gateway 后台常驻、Dream 记忆、MCP、定时任务、15+ 渠道、WebUI/TUI、Python SDK、OpenAI 兼容 API；仓库 2026-11-27 当天仍有提交 | 高 |
| `github.com/zhayujie/CowAgent`（经聚合站/介绍文） | 二手 | Python / MIT / 三层记忆（context·daily·core）+ Deep Dream 蒸馏 + Markdown wiki 知识库 + 多渠道统一事件；v2.2.2 | 中，**未逐一核验仓库** |
| OpenClaw 工作空间源码解析（社区博客） | 二手 | `src/agents/workspace.ts` 把 `AGENTS.md / SOUL.md / USER.md / IDENTITY.md / TOOLS.md / HEARTBEAT.md / BOOT.md / MEMORY.md` 硬编码为常量；分层加载；Cron 与 Heartbeat 经 system event queue 联动 | 中；**但文件范式与本会话注入的身份文件同名，可作旁证** |
| nanobot 源码剖析（CSDN / gitcode） | 二手 | 包内目录结构、Gateway 四服务 `asyncio.gather`、`cron/service.py` 与 `~/.nanobot/cron/jobs.json` | 中低：**长文链接返回 404**，仅摘要可用，未采信为一手 |
| Heartbeat vs Cron 对比、五层记忆实践 | 二手（评测 / 社区帖） | 设计取舍与社区实践 | 参考，非官方 |

**如实标注的不确定项**：
- 各来源 star 数（4.7 万 / 4.8 万 / 4.9 万 / 48k）互相冲突，CowAgent 与 nanobot 数字雷同疑似聚合站串数据 → **不采信具体数字**，只说「数万 star 级、活跃维护」。
- nanobot 版本号冲突：GitHub 页面残留 `0.2.1`（2026-06）、二手文章说 `v0.3.5`（2026-09）、PyPI 有 `nanobot-ai` → **不写死版本**，需要时以仓库 tag / PyPI 为准。
- GitHub 文件列表被截断（返回内容含 `[...]`），**无法确认完整顶层目录**；二手解析给出的 `nanobot/{agent,bus,channels,cli,config,cron,heartbeat,providers,security,session,skills,templates}` 是包内结构，仅作参考。

## 二、抽出通用骨架（不绑定某个项目）

综合三个实现，personal agent 不是「聊天机器人 + 记忆」，而是**一个常驻的小型操作系统**：

```
① 常驻编排层 Gateway
   └─ asyncio.gather 并发拉起：AgentLoop / ChannelManager / CronService / HeartbeatService
   └─ 生命周期：--background、status、logs、restart、stop、开机自启
② 入口适配层 Channels → 统一内部事件
   └─ 多渠道消息归一化 → Agent Core → 回复回原渠道（同一套记忆/工具跨入口共享）
③ 触发层 Cron + Heartbeat
   └─ Cron：精确到分钟、独立会话、结果推指定渠道
   └─ Heartbeat：~30min、主会话共享上下文、批量巡检 HEARTBEAT.md
   └─ 两者通过 system event queue 联动，不是两套独立系统
④ Agent 内核 Loop
   └─ ReAct / 工具调用 / 上下文构建 / 子 Agent 委派
⑤ 记忆层（分层文件 + 定期蒸馏）
   └─ 身份 SOUL / IDENTITY · 用户 USER · 规则 AGENTS · 环境 TOOLS
   └─ 长期 MEMORY.md（仅主会话加载，含隐私）· 日记 memory/YYYY-MM-DD.md
   └─ 按「更新频率 / 安全等级 / 使用场景」三个维度分层加载，不一次全塞
   └─ 定期蒸馏：日记 → 提炼 MEMORY.md → 清理过期；双源检索；衰减策略
⑥ 会话层：JSONL 持久化 + 多会话隔离（按渠道/主题）
⑦ 模型适配层：多 provider + fallback + 本地模型（Ollama / vLLM）
⑧ 工具与安全层：MCP、文件/shell/浏览器/搜索、SSRF 防护、权限域
⑨ 交付层：WebUI / TUI / 聊天渠道
```

### 几个关键设计取舍（值得记）

- **为什么文件分成那么多**：不是随意拆，而是三个维度不同 —— 更新频率（IDENTITY 几乎不改 vs 日记每天写）、安全等级（MEMORY.md 含隐私，群聊不能加载）、使用场景（心跳只需 HEARTBEAT.md）。文件级取舍比段落级截断干净。
- **Heartbeat vs Cron**：前者共享主会话上下文、成本低、适合多任务批量巡检；后者独立会话、精度高、适合精确定时。Cron 可把任务塞进事件队列等下次心跳执行（`sessionTarget: main`）。
- **记忆生命周期**：写入即时（日记）→ 提炼定期（MEMORY.md）→ 过时清理。社区实践给出「三问提炼法」（1 个月后还有用吗 / 能指导行动吗 / 是否重复）与三色标签，报告 token 下降约 80%（社区自测，**未经复现，仅作参考**）。
- **版本控制 workspace**：把工作空间纳入 Git，追踪 Agent 的「成长」，也正好对应我们已定的「可用版本 → GitHub 恢复锚点」。

## 三、与方案 C / 项目 A 对照

| 骨架层 | 方案 C v2.0 现状 | 判定 |
|---|---|---|
| ④ Agent 内核 | Kernel Adapter + Claude Agent SDK + 四状态机 | ✅ 已有，直接复用 |
| ⑧ 工具与安全 | Tool Guard 三级拦截、Workspace、MCP Hub | ✅ 已有 |
| 可观测 | 统一事件总线 + 事件溯源 + 三层可观测性 | ⚠️ 有，但**方向是出口观测**（monitor_event / tool_start），不是入口消息归一化 |
| ① 常驻编排 | 无（当前是按需会话 / API） | ❌ **缺**，且是服务形态变化，不是加个库 |
| ② 入口归一化 | 无 | ❌ **缺**，多渠道统一成内部事件 |
| ③ Cron + Heartbeat | 无 | ❌ **缺**（上一轮只说「加个 cron」，低估了） |
| ⑤ 分层记忆 + 蒸馏 | 仅有「文件记忆起步」的设想 | ❌ **缺**蒸馏 / 衰减 / 分层加载策略 |
| ⑥ 多会话隔离 | 单一 session_id | ⚠️ 不足，需按渠道/主题隔离 |
| ⑨ WebUI / TUI | 用户已定**不写前端** | 🚫 **不照搬**，改用 CLI / API + 已有 WebSocket 调试面板 |

> **对我上一轮判断的修正**：我曾说「方案 C 已覆盖 personal agent 六层里的四层，缺的只有事件触发 + 长期记忆两块，是增量不是重做」。看完真实实现，这个说法偏乐观 —— 至少还漏了 **常驻编排、入口侧消息归一化、会话/身份隔离** 三处，且「常驻」是形态变化。如实记录，不硬撑原判断。

## 四、对我们项目的启发（是候选，不是定案）

1. **最小可跑骨架**若要走 personal agent：常驻 Gateway + 双向事件总线 + 单一 CLI 入口 + Cron/Heartbeat + 分层文件记忆 + Agent Loop。渠道先只留一个，不铺 15 个。
2. **不写前端**这条要守住：WebUI / TUI / 多渠道是这些项目最重的部分，砍掉后正好能「小而深」，也避免重做项目 A。
3. **别照抄的部分**：多 Agent 委派、自我进化、知识图谱 wiki —— 与「证据检索型 / 不硬堆」的既有边界冲突，也踩 RULE 05 的错配（让检索型 Agent 写自己的代码）。
4. **可直接借的设计**：分层加载三维度、Cron 与 Heartbeat 联动、记忆蒸馏生命周期、workspace 纳入 Git 作恢复锚点。
5. **读源码顺序建议**（真要动手时）：`session/` → `bus/` → `agent/loop` → `cron/` + `heartbeat/` → `templates/`（记忆文件）。先读数据契约再看编排，比从 Gateway 往下啃省时间。

## 五、九问核对（本轮只做调研，选型待定）

- 第 1 问（为什么用）：用户要求「看看怎么写」，目的是给定位讨论提供真实参照，避免凭印象设计。
- 第 2 问（不用行不行）：行 —— 可以不定 personal agent 形态，直接按项目 A 的形态继续；调研不是项目成功的前提。
- 第 5 问（哪一层）：调研对象落在**服务编排 / 入口适配 / 记忆层**，不与方案 C 的 Runtime 内核抢位置。
- 第 7 问（验证指标）：**待补** —— 常驻可用性、崩溃恢复成功率、心跳误触发率、记忆蒸馏后 token 下降比例，需定位定稿后给实数。
- 第 9 问（失败兜底）：**待补** —— 进程崩溃谁拉起、渠道断连重连、心跳重复触发、记忆并发写冲突，目前都无结论，如实标注。
- 第 3/4/6/8 问：方案 C 讨论中已覆盖（替代框架、为何不选 TS+Pi、内核角色、移除后退化），本轮不重复。

## 六、下一步（等你选）

- A：继续 **3.1 项目定位** —— 先定「是不是 personal agent、为谁服务、和项目 A 什么关系」，再回头看哪些机制真要。
- B：先深挖某一层（常驻编排 / 记忆 / 触发），把机制聊透再定位。
- C：直接去读 nanobot 源码（clone 或在线读 `session/` `bus/` `cron/`），出一手目录级笔记。

本轮：未写项目代码、未装任何依赖、未启服务、未做对外动作、未 clone 仓库（只读网页）。
