-- 老人陪伴 Agent · MySQL 建表脚本（D2 底座）
-- 字段从 models.py 的 dataclass 精确推导，不含任何猜测字段。
-- 用法：mysql -h <host> -u <user> -p <db> < schema.sql
-- 说明：所有 id 用 VARCHAR 对齐 models.py 的 str 类型；时间用 VARCHAR 存 ISO 字符串，
--       避免时区解释分歧；JSON 字段用 MySQL 原生 JSON 类型。

CREATE TABLE IF NOT EXISTS `elder` (
    elder_id       VARCHAR(64)  NOT NULL,
    name           VARCHAR(128) NOT NULL,
    checkin_status VARCHAR(16)  NOT NULL DEFAULT '在住',  -- 在住 / 退住（A1 在住闸）
    role           VARCHAR(32)  NOT NULL DEFAULT 'elder', -- 来自 token claim
    PRIMARY KEY (elder_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS `memory` (
    memory_id     VARCHAR(64)  NOT NULL,
    elder_id      VARCHAR(64)  NOT NULL,
    layer         VARCHAR(16)  NOT NULL,  -- working / episodic / profile
    content       TEXT         NOT NULL,
    source_anchor TEXT         NOT NULL,  -- 原文锚点（A3 出处闸）
    source_time   VARCHAR(64)  NOT NULL,  -- 系统绝对时间
    time_expr     VARCHAR(64)  NOT NULL DEFAULT '',  -- 老人原话相对时间词（§5A 双层锚点）
    field         VARCHAR(128) NOT NULL DEFAULT '',  -- 画像字段名；冲突版本按 field 判定
    valid_from    VARCHAR(64)  NOT NULL DEFAULT '',
    valid_to      VARCHAR(64)  NOT NULL DEFAULT '',
    current       TINYINT(1)   NOT NULL DEFAULT 1,
    PRIMARY KEY (memory_id),
    KEY idx_memory_elder_layer (elder_id, layer),
    KEY idx_memory_current (elder_id, current)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS `signal` (
    signal_id     VARCHAR(64)  NOT NULL,
    elder_id      VARCHAR(64)  NOT NULL,
    signal_type   VARCHAR(64)  NOT NULL,
    content       TEXT         NOT NULL,
    source_anchor TEXT         NOT NULL,
    source_time   VARCHAR(64)  NOT NULL,
    candidate     VARCHAR(255) NOT NULL DEFAULT '',  -- 候选成因，标"未证实"
    confirmed     TINYINT(1)   NOT NULL DEFAULT 0,   -- 核查人确认（A4：报告只放已确认）
    PRIMARY KEY (signal_id),
    KEY idx_signal_elder_time (elder_id, source_time)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS `event` (
    event_id     VARCHAR(64)  NOT NULL,
    tool_call_id VARCHAR(64)  NOT NULL,  -- start/end/error/cancel 共享，配对核查（§6C）
    session_id   VARCHAR(64)  NOT NULL,
    elder_id     VARCHAR(64)  NOT NULL,
    kind         VARCHAR(16)  NOT NULL,
    detail       TEXT,
    elapsed_ns   BIGINT       DEFAULT NULL,
    -- 物理顺序依据：event_id 含进程随机前缀，排序无意义；seq 才是可靠时序
    seq          BIGINT       NOT NULL AUTO_INCREMENT,
    -- 按天聚合 token 用量需要日期（seq 只能给顺序）
    created_at   VARCHAR(64)  NOT NULL DEFAULT '',
    -- A-05 token 预算：必须能 SQL 聚合，不靠解析 detail 字符串
    prompt_tokens     INT      DEFAULT NULL,
    completion_tokens INT      DEFAULT NULL,
    PRIMARY KEY (event_id),
    UNIQUE KEY uk_event_seq (seq),
    KEY idx_event_call (tool_call_id),
    KEY idx_event_session (session_id),
    KEY idx_event_elder_time (elder_id, created_at)  -- 按老人+天算预算
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS `checkpoint` (
    session_id   VARCHAR(64) NOT NULL,
    step         VARCHAR(64) NOT NULL,
    tool_call_id VARCHAR(64) NOT NULL,
    state        JSON        NOT NULL,
    PRIMARY KEY (session_id, step),
    KEY idx_ckpt_call (tool_call_id)  -- 幂等去重：防重放重复写记忆
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS `alert` (
    alert_id      VARCHAR(64)  NOT NULL,
    elder_id      VARCHAR(64)  NOT NULL,
    session_id    VARCHAR(64)  NOT NULL,
    trigger_text  VARCHAR(128) NOT NULL,  -- 命中的危险话术
    source_anchor TEXT         NOT NULL,  -- 原文锚点（A3 可回溯）
    source_time   VARCHAR(64)  NOT NULL,
    status        VARCHAR(16)  NOT NULL DEFAULT 'pending',  -- pending/resolved/dismissed
    handled_by    VARCHAR(64)  NOT NULL DEFAULT '',
    handled_at    VARCHAR(64)  NOT NULL DEFAULT '',
    -- A-09 分类：self_harm / medical / fraud（三类处置不同）
    category      VARCHAR(32)  NOT NULL DEFAULT '',
    PRIMARY KEY (alert_id),
    KEY idx_alert_elder_status (elder_id, status)  -- 核查人待办：按老人+状态查
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- 候选画像（A-11）：抽取产物先落这里，人确认后才转成 `memory` 行。
-- 与 memory 物理分开的原因：未确认候选不该有任何机会被检索到——
-- 靠"检索时过滤 status"迟早漏一处，靠"不在同一张表"则结构上不可能。
-- 状态机：pending → confirmed（写 memory + 本表标 confirmed）/ rejected（只标状态，永不入画像）。
CREATE TABLE IF NOT EXISTS `memory_candidate` (
    candidate_id  VARCHAR(64)  NOT NULL,
    elder_id      VARCHAR(64)  NOT NULL,
    layer         VARCHAR(16)  NOT NULL DEFAULT 'profile',
    content       TEXT         NOT NULL,
    source_anchor TEXT         NOT NULL,  -- 原文锚点（A3 出处闸）
    source_time   VARCHAR(64)  NOT NULL,
    field         VARCHAR(128) NOT NULL DEFAULT '',
    time_expr     VARCHAR(64)  NOT NULL DEFAULT '',
    status        VARCHAR(16)  NOT NULL DEFAULT 'pending',
    reviewed_by   VARCHAR(64)  NOT NULL DEFAULT '',
    reviewed_at   VARCHAR(64)  NOT NULL DEFAULT '',
    PRIMARY KEY (candidate_id),
    KEY idx_cand_elder_status (elder_id, status)   -- 后台待确认列表：按老人+状态查
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- 对话原文（A-01）：日报证据、记忆锚点、主动关怀"今天聊过没"、回放、评测用例都靠它。
-- 一条老人发言 + 一条 Agent 回复 = 2 行，role 区分。
-- 隐私纪律：写入前脱敏（手机号/身份证/详细住址）；保留期 90 天，由清理任务按 created_at 删。
CREATE TABLE IF NOT EXISTS `turn` (
    turn_id     BIGINT       NOT NULL AUTO_INCREMENT,
    session_id  VARCHAR(64)  NOT NULL,           -- 每轮唯一，回放按会话取
    elder_id    VARCHAR(64)  NOT NULL,
    role        VARCHAR(16)  NOT NULL,           -- elder / agent
    text        TEXT         NOT NULL,
    created_at  VARCHAR(64)  NOT NULL,           -- ISO 字符串，与其它表一致
    PRIMARY KEY (turn_id),
    KEY idx_turn_elder_time (elder_id, created_at),  -- 按老人按天取（日报/主动关怀）
    KEY idx_turn_session (session_id)                -- 回放按会话取
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
