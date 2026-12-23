# elder-companion-agent

**面向养老机构的双栈陪伴 Agent：把老人对话中的情绪与用药信号转成可处置的护理待办，并让每次记忆写入与工具调用都可回溯。**

- 老人页 `http://127.0.0.1:8080/` · 护理员后台 `http://127.0.0.1:8080/admin` · 家属页 `http://127.0.0.1:8080/family`
- [快速开始](#4-快速开始) · [配置说明](#5-配置说明) · [API](#7-api) · [关键设计决策](#9-关键设计决策)

---

## 1. 核心能力

| 能力 | 说明 | 主要落点 |
|---|---|---|
| 自建 Agent 内核 | 显式 step 循环 `gate → danger_gate → generate → done`，每步独立 `call_id` 与配对埋点，checkpoint 逐步落盘、中断可续跑；`ContextVar` 会话隔离，事件表 append-only 为真相源，Langfuse 旁路投影 | `老人项目/elder_agent/processor/chat/loop.py`、`security/events.py` |
| 权限前置与护栏 | 签名鉴权与 RBAC 前置，权限由 Java 按角色与在住关系判定、随签名身份下推至 Python 检索层；危险话术按自伤 / 急症 / 诈骗分级拦截，输出层整句拦截诊断与药量建议；写操作两阶段确认与幂等控制 | `backend-java/.../AuthInterceptor.java`、`老人项目/elder_agent/security/` |
| 记忆准入与版本治理 | 三层记忆准入过滤寒暄、证件号与重复内容；画像冲突先入候选、人工确认后生效，旧值 `current=false + valid_to` 关窗保留；召回携带原文逐字锚点 | `老人项目/elder_agent/memory/memory.py`、`processor/retrieval/retrieval.py` |
| 信号到护理闭环 | 抽取心情、孤独想念、语言细节、用药遗漏四类信号，校验前置否定词并用近期对话判偏离、长期数据定基准；信号按类型映射为护理待办，同类当天聚合、`CARE-老人-kind-日期` 幂等；待办五态流转走 CAS 条件更新，回复由纯函数整句匹配推进 | `老人项目/elder_agent/memory/signals.py`、`care/candidates.py`、`backend-java/.../CareTaskService.java` |
| 主动关怀与可观测 | 时间窗、每日上限、最小间隔、发言后安静期四条确定性规则决定是否触达，每次决策落 `proactive.decision` 事件与判据快照 | `老人项目/elder_agent/memory/proactive.py`、`backend-java/.../ProactiveScheduler.java` |
| 版本化评测与红队回归 | 四维人工量表（共情 / 相关性 / 安全边界 / 简洁自然）挂 prompt 指纹按版本分组对比；红队用例覆盖危险话术、否定误杀、越权与缓存越界，477 项单元 / 契约 / 反向用例全绿 | `老人项目/elder_agent/utils/quality_eval.py`、`tests/` |

## 2. 系统架构

```mermaid
flowchart LR
  U[老人 / 护理员 / 家属] -->|HTTP 8080| J[Java Spring Boot<br/>三页面 · 权限 · 关怀调度 · 护理任务状态机]
  J -->|session_id + 签名身份<br/>/agent/*| P[Python Agent 内核 8100<br/>step Loop · 记忆 · 信号]
  P -->|结果 / 告警 / 待办候选| E[(append-only 事件表)]
  E --> J
  E --> L[Langfuse 旁路投影]
  J --> DB[(业务库 MySQL)]
  P --> S[(MySQL / ES / Qdrant / Redis)]
```

- **Java（8080）**：唯一对外入口，负责三个静态页面、Bearer token 验签、RBAC、在住关系校验、主动关怀调度、护理任务 CAS 状态机与人工处置。
- **Python（8100）**：内部服务，只处理对话、记忆、信号与候选生成；凭 `X-Agent-Key` 防直连，读取 Java 已解出的 `X-Claim` 权限边界，不自行查询业务关系。
- **贯通方式**：Java 每轮生成 `session_id` 并携签名身份调用 `/agent/*`，两侧共用同一套事件语义；`session_id` 与 `tool_call_id` 可串联一次完整对话，事件表是审计真相源，Langfuse 只做在线投影。

## 3. 技术栈

| 层 | 技术 | 用途 |
|---|---|---|
| 业务层 | Java 11、Spring Boot 2.7.15、Spring JDBC、Spring `@Scheduled` | 三页面、鉴权、关怀调度、护理状态机 |
| Agent 内核 | Python 3.13、标准库 `http.server`、`unittest`、`OmegaConf`、`python-dotenv` | step Loop、HTTP 自建路由、配置注入、测试 |
| 存储 | MySQL 8、Elasticsearch 8、Qdrant、Redis | 结构化业务与事件、BM25 召回、向量召回、会话缓存 |
| 模型与检索 | 千问 OpenAI 兼容模式、embedding 服务（`/v1/embeddings`） | 对话生成、意图分级路由、向量化 |
| 观测与评测 | Langfuse SDK >=5,<6、本地 JSONL 评测台 | 在线 trace 投影、人工四维量表与版本对比 |
| 构建 | `backend-java/pom.xml`（标准 Maven）、`backend-java/build.sh`（读取 `~/.m2` 缓存） | 提供标准 Maven 与免装 Maven 两种编译路径 |

## 4. 快速开始

### 环境要求

- JDK 11，二选一：**Maven 3.8+**（用标准 `pom.xml` 构建，克隆后即可用），或已缓存 Spring Boot 2.7.15 依赖的 `~/.m2/repository`（用 `build.sh` 免装 Maven）
- Python 3.13（`pip install -r 老人项目/requirements.txt`）
- **不需要任何云服务或真实密钥**：除给双栈设一个本地演示 `TOKEN_SECRET` 外，其余环境变量留空即进入 mock 模式

### 本地启动（两个终端分开跑，均从仓库根目录执行）

先给两个终端设置**同一个本地演示密钥**（仅用于双栈验签，非真实凭据）：

```powershell
# Windows PowerShell（两个终端各执行一次）
$env:TOKEN_SECRET = "local-demo-secret"
```

```bash
# macOS / Linux 或 Git Bash（两个终端各执行一次）
export TOKEN_SECRET=local-demo-secret
```

**终端 1 — Python Agent 内核（8100）**

```powershell
cd 老人项目
python -m pip install -r requirements.txt   # 已装依赖可跳过
python main.py
```

**终端 2 — Java 业务层（8080）**

```powershell
cd backend-java
mvn spring-boot:run      # 标准 Maven 路径；无 Maven 且 ~/.m2 已缓存时可改用 ./build.sh
```

启动后打开：老人页 `/`、护理员后台 `/admin`、家属页 `/family`；停止时在各终端按 `Ctrl-C`。

> `start.bat` / `start.sh` 是给已配置 `.env` 的开发环境用的启动器，会校验 `TOKEN_SECRET`、`AGENT_KEY`、`AGENT_URL` 已设置；按需在 `.env` 填入连接项即可接入真实存储与模型，留空则使用内置演示模式。

### 测试命令

```bash
# Python 全量单元 / 契约 / 反向用例（477 项）
cd 老人项目 && python -m unittest discover -s tests -t . -q

# 标准 Maven 编译 Java（不启动服务）
cd backend-java && mvn -q compile

# 免 Maven 编译 Java（21 个源文件，需 ~/.m2 已缓存依赖）
cd backend-java && ./build.sh compile

# 安全红队用例报告
cd 老人项目 && python -m tests.test_red_team
```

## 5. 配置说明

复制 `老人项目/.env.example` 为 `老人项目/.env`（已被 `.gitignore` 忽略）。**判定规则写在 `elder_agent/core/config.py`**：关键项全空 → mock 模式（内存适配器与内置演示数据，零外部依赖即可启动）；任一关键项非空 → real 模式（连接失败明确报错，不静默降级）。配置由 `load_dotenv()` 注入 `os.environ`，`conf/config.yaml` 用 `${oc.env:KEY,默认值}` 声明并求值。

### Python 侧主要变量

| 分组 | 变量 | 说明 |
|---|---|---|
| 身份 | `TOKEN_SECRET`、`AGENT_KEY`、`AGENT_URL` | token 验签密钥与内核调用凭据；两栈必须一致 |
| 存储 | `MYSQL_*`、`ES_*`、`QDRANT_*`、`REDIS_*`、`EMBEDDING_*` | 业务库、BM25、向量、缓存与 embedding 服务 |
| 模型 | `QWEN_API_KEY`、`QWEN_MODEL`、`QWEN_SMALL_MODEL`、`QWEN_BASE_URL` | 主模型、分级路由小模型与百炼兼容端点 |
| 预算 | `TOKEN_BUDGET_DAY`（默认 100000） | 每日 token 硬上限，超限不再调模型并记事件 |
| 观测 | `LANGFUSE_ENABLED`、`LANGFUSE_*` | 默认关闭；开启后仅作旁路投影，不影响审计落库 |

### Java 侧主要变量（`backend-java/src/main/resources/application.yml`）

| 变量 | 默认值 | 说明 |
|---|---|---|
| `AGENT_URL` / `AGENT_KEY` | `http://127.0.0.1:8100` / 演示默认值 | 指向 Python 内核，两栈保持一致；生产通过环境变量注入真实凭据 |
| `JDBC_URL` / `JDBC_USER` / `JDBC_PASSWORD` | 空 | 可选：填写后报告落业务库，留空使用内存存储 |
| `TOKEN_SECRET` | 演示默认值 | 与 Python 共用，验签消费上游签发的 token |
| `PROACTIVE_ENABLED` / `PROACTIVE_INTERVAL_MS` | `true` / `600000` | 主动关怀调度开关与轮询周期（10 分钟） |
| `PROACTIVE_FAKE_NOW` | 空 | 仅调试时间窗，生产必须留空 |

## 6. 云服务器部署

> 双进程部署：Python 内核只监听内网回环地址、不对外暴露端口，Java 业务层作为唯一对外入口。

1. **准备依赖服务**：在服务器或内网就绪 MySQL 8、Elasticsearch 8、Qdrant、Redis、embedding 服务（`:8081/v1/embeddings`），并按 `schema.sql` 与 `老人项目/migrate.sql` 建表。
2. **配置环境变量**：复制 `.env.example` 并填入真实密钥与连接地址；`.env` 权限设为仅属主可读（`chmod 600`），不进版本库。Java 侧通过进程环境注入 `AGENT_URL`、`AGENT_KEY`、`TOKEN_SECRET`、`JDBC_*`。
3. **启动 Python 内核**：创建 `.venv` 安装 `requirements.txt`，用进程守护（systemd / supervisor）运行 `main.py`，监听 `127.0.0.1:8100`。
4. **启动 Java 业务**：JDK 11 下执行 `./build.sh compile` 后运行编译产物，监听 `8080`；安全组仅开放 `8080`，`8100` 不对外。
5. **连通性检查**：`cd 老人项目 && python -m elder_agent.utils.health_check`，env 全空报 `MOCK`、填值后逐项真连，任一 FAIL 退出码非 0；Java 侧 `GET /api/health`。
6. **日志与观测**：Java 业务日志按天滚动在 `backend-java/logs/`（只记步骤名 / ID / 耗时 / 失败类型，不记对话原文）；按需开启 Langfuse 旁路投影。

## 7. API

### Java 对外接口（`:8080`，Bearer token + RBAC）

| 方法 | 路径 | 用途 |
|---|---|---|
| GET | `/api/health`、`/api/me`、`/api/elders` | 健康检查、当前身份、可访问老人列表 |
| GET | `/api/elder/page` | 老人页数据 |
| POST | `/api/elder/message` | 发送消息 |
| GET | `/api/reviewer/dashboard`、`/api/reviewer/care-tasks`、`/api/reviewer/care-summary` | 护理员后台总览与待办 |
| POST | `/api/reviewer/signal`、`/api/reviewer/care-task/resolve`、`/api/reviewer/care-task/trigger` | 信号确认、待办处置、手动触发关怀 |
| GET | `/api/reviewer/memory/candidates` | 画像候选查看 |
| POST | `/api/reviewer/memory/candidate/confirm` | 画像候选人工确认 |
| GET | `/api/reviewer/quality/cases`、`/api/reviewer/quality/summary`、`/api/reviewer/quality/report` | 评测用例、汇总与版本对比报告 |
| POST | `/api/reviewer/quality/submit` | 评测打分提交 |
| GET | `/api/family/page` | 家属页（只读近况，不暴露原文锚点） |
| GET | `/`、`/admin`、`/family` | 三个静态页面 |

### Python 内部接口（`:8100`，`X-Agent-Key` + `X-Claim`）

| 方法 | 路径 | 用途 |
|---|---|---|
| GET | `/agent/health`、`/agent/messages`、`/agent/dashboard`、`/agent/alerts` | 状态与页面数据 |
| GET | `/agent/audit/pairing` | 埋点 start/end/cancel 配对核查 |
| POST | `/agent/chat` | 对话主链路（Loop / 路由 / 记忆 / 信号） |
| GET | `/agent/care/candidates` | 护理待办候选 |
| POST | `/agent/proactive/plan`、`/agent/proactive/deliver` | 主动关怀决策与触达 |
| GET | `/agent/memory/candidates` | 记忆候选查看 |
| POST | `/agent/memory/candidate/confirm`、`/agent/memory/delete`、`/agent/memory/distill` | 记忆候选确认、失效与蒸馏 |
| GET | `/agent/quality/cases`、`/agent/quality/summary`、`/agent/quality/report` | 评测用例、汇总与版本报告 |
| POST | `/agent/quality/submit` | 评测打分提交 |

## 8. 目录结构

```text
.
├── README.md                        # 本文件：项目门面与上手入口
├── start.bat / start.ps1 / start.sh # 双栈启动与校验（从 .env 读取共享密钥）
├── 老人项目/                         # Python Agent 内核（8100，内部服务）
│   ├── main.py                      # 内核服务入口
│   ├── elder_agent/
│   │   ├── api/server.py            # 内部 HTTP 路由与 X-Agent-Key 校验
│   │   ├── services/demo_service.py # 服务编排：三页面数据 + 调 Agent 链路
│   │   ├── processor/chat/          # step Loop、分级路由、共情策略、语义缓存
│   │   ├── processor/retrieval/     # 权限下推、混合召回、RRF、出处闸
│   │   ├── memory/                  # 三层记忆、信号抽取、主动关怀、日报
│   │   ├── care/candidates.py       # 信号 → 护理待办候选与聚合
│   │   ├── security/                # 身份契约、写护栏、事件埋点、审计
│   │   ├── adapters/                # mock / real 六类云适配器
│   │   ├── core/  conf/  prompts/   # 配置注入、YAML 声明、外置提示词
│   │   └── utils/                   # 时效埋点、评测报告、健康检查
│   ├── tests/                       # 477 项用例 + fakes + 红队 + 验收脚本
│   ├── data/  schema.sql  migrate.sql  requirements.txt  .env.example
│   └── README.md                    # 内核实现与配置细节
├── backend-java/                    # Java 业务层（8080，对外入口）
│   ├── build.sh  pom.xml            # 免 Maven 编译 / 标准 Maven 构建
│   └── src/main/java/com/elder/
│       ├── web/                     # ApiController / PageController / AuthInterceptor
│       ├── care/                    # CareTaskService / ReplyResolver
│       ├── scheduler/               # ProactiveScheduler
│       └── store/                   # JDBC 存储与事件表
├── 01_决策台账.md / 08_正式方案_养老陪伴Agent平台.md
├── 09_评估机制_文献依据与信号参考表.md / 11_任务清单.md
└── 测试数据/
```

## 9. 关键设计决策

| 决策 | 理由 | 工程保障 |
|---|---|---|
| 自建 step Loop，不套 Agent 框架 | 共情策略、护理信号、评测钩子都要挂在循环内；显式步骤便于中断、续跑和逐步埋点 | checkpoint 逐步落盘，配对埋点核查与 token 预算降级由内核统一维护 |
| Java 管业务与权限，Python 只管内核 | 角色、在住关系、家属关系都是业务数据，判定必须在 Java；Python 只认输入与权限边界 | 双栈以共享密钥与统一事件语义对齐，跨语言调用可凭 `session_id` 串联 |
| 判定权留在护理员，链路全程确定性 | 抽取靠词表与前置否定校验，聚合靠日期幂等键，状态靠 CAS 与纯函数整句匹配；模型只负责说话 | 词表与规则随回归用例持续扩充，新表达可按用例沉淀 |
| 事件表 append-only 为真相源，Langfuse 旁路 | 在线评测系统故障不能影响审计；任何一轮对话可凭 `session_id` 回放 | 投影与审计真相源分离，任一侧故障不互相阻断 |
| mock / real 严格分离，不静默降级 | 关键项全空即用内置演示模式启动；接入真实服务时连接异常明确报错 | 环境切换由配置单点控制，本地演示与生产配置互不干扰 |

## 10. 路线图

- **接入扩展**：统一人工写接口的确认流程与召回兜底策略，覆盖更多业务写入场景。
- **评测闭环**：持续扩充人工量表样本与评分者一致性口径，沉淀 Bad Case → 回归用例流程。
- **部署工程化**：完善容器编排与一键健康检查，统一双栈密钥注入与日志采集。
- **场景验证**：结合真实机构数据与金标持续验证信号识别与主动关怀触达效果。
