# 老人陪伴平台 · Java 业务与页面服务

> 技术栈：**Java 11 + Spring Boot 2.7.15**（业务与页面） + **Python 3.13**（Agent 内核，见 `../老人项目/`）
> 状态：**三页面（老人 / 后台 / 家属）可跑通，端到端 24 项验证全通过**；未接 MySQL，数据在内存。

## 分工（为什么是 Java + Python）

| 层 | 语言 | 负责什么 | 不负责什么 |
|---|---|---|---|
| 业务与页面 | **Java 8080** | 身份 token 签发与校验、老人档案与在住状态（真源）、三页面与静态资源、周期报告状态机、按角色裁剪数据 | 不算信号、不写日报、不做对话 |
| Agent 内核 | **Python 8100** | 对话 Loop、三层记忆、七步混合检索、信号抽取、日报计算、报告内容草拟、预警产生 | 不签发身份、不提供服务页面 |

调用链：浏览器 → Java（验 token、判角色与在住）→ HTTP（`X-Agent-Key` + `X-Claim`）→ Python（再校验一次）。
**两层都校验**：Java 边界拦越权，Python 内核不信任上游、自己再跑一次在住闸与越权闸（防内网直连绕过）。

## 目录

```
backend-java/
├── pom.xml                     # 标准 Maven 构建（需装 mvn）
├── build.sh                    # 零安装构建：读 ~/.m2 已缓存 jar，javac 直接编
├── src/main/java/com/elder/
│   ├── ElderApplication.java   # 启动类
│   ├── auth/                   # TokenService（HMAC 签发/验签）、AuthInterceptor、WebConfig
│   ├── store/Store.java        # 老人档案 + 在住状态 + 报告状态机（内存）
│   ├── agent/AgentClient.java  # 调 Python 内核（超时、错误如实上抛）
│   └── web/                    # ApiController、PageController、ApiExceptionHandler
└── src/main/resources/
    ├── application.yml
    └── static/                 # elder.html / admin.html / family.html / app.css / app.js
```

## 跑法

**推荐（双栈一键）**：从 `Agent2/` 根目录跑，脚本会从 `老人项目/.env` 读 `TOKEN_SECRET` / `AGENT_KEY` / `AGENT_URL` 并 export，保证两侧密钥一致：

```bash
cd ..                       # 到 Agent2/ 根目录
./start.sh check             # 只校验配置+编译，不启动
./start.sh                   # 起 Python 8100 + Java 8080（Ctrl-C 一起停）
# 也可：./start.sh python / ./start.sh java（分两个终端）
```

**手动分步**（调试时用，需自己 export 两个密钥，值见 `老人项目/.env`）：

```bash
# 1) 先起 Python Agent 内核（8100）
cd ../老人项目 && python -m elder_agent.api.server --port 8100

# 2) 再起 Java（8080）
cd ../backend-java && ./build.sh          # 编译并启动
#   只编译不启动：./build.sh compile

# 3) 打开
#    老人页 http://127.0.0.1:8080/
#    后台页 http://127.0.0.1:8080/admin
#    家属页 http://127.0.0.1:8080/family
```

**本机没有 Maven**：`build.sh` 直接用 `~/.m2` 里已缓存的 Spring Boot 2.7.15 依赖编译，不装任何东西。
要标准构建就装 mvn 后 `mvn spring-boot:run`，编译的是同一份源码、同一套版本。

## 已验证（真实跑过，不是声明）

端到端 24 项全通过，其中：
- 无 token → 401；水平越权（E002 读 E001）→ 403；退住老人（E004）→ 403 对话停止；
- 老人发消息 → Python 七步检索真跑（`scope → recall → rrf → recheck → rerank:off → context → anchor_gate`）；
- 危险话术"活着没什么意思"→ `escalated` + 落预警 `AL-danger_gate-*`，后台页可标记处理；
- 后台页今日信号可展开逐字原文（锚点回溯）；摘要带"原文是真相源"纪律声明；
- 报告：草稿（事实层条数 = 已确认信号数）→ 提交 → 发布；家属页只读已发布、**不含锚点与逐字原文**；未发布显示"生成中"而不是空列表；
- 三个 HTML 页面均可访问。

## 边界（不许含糊）

- **数据在内存**：老人档案、报告状态机重启即丢，未接 MySQL；
- **Agent 侧未接千问 / ES / Qdrant**：回复是占位文本，召回两路是内存子串替身，页面顶部有横幅自曝；
- **鉴权是模拟的**：`/api/dev/token` 模拟机构网关签发 token，真实环境该端点应关闭（`auth.secret` 必配真实共享密钥）；
- 页面**未做浏览器截图核对**：HTML/CSS/JS 只经过接口与结构验证，视觉效果未经人工确认。
