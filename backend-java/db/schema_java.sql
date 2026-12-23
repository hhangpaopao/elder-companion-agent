-- 老人陪伴平台 · Java 业务表（J-01）
-- 库：与 Python 同一个库 elder_agent（A-01 已建），表前缀不加，靠表名区分归属。
--
-- 分工纪律（一条数据只有一个写入方）：
--   report / report_audit / care_task  → 只有 Java 写。Python 只出内容，不改状态。
--   memory / signal / event / alert / turn / memory_candidate → 只有 Python 写。
--
-- 时间统一用 VARCHAR 存 ISO 字符串，与 Python 侧 schema.sql 一致（避免时区解释分歧）。

-- 周期报告：状态机在 Java（draft → pending_review → published / rejected）
CREATE TABLE IF NOT EXISTS `report` (
    report_id       VARCHAR(64)  NOT NULL,
    elder_id        VARCHAR(64)  NOT NULL,
    period          VARCHAR(64)  NOT NULL DEFAULT '',   -- 如 2026-11-22 ~ 2026-11-28
    status          VARCHAR(16)  NOT NULL DEFAULT 'draft',
    layers          JSON         NOT NULL,              -- 四层内容（事实/观察/候选/声明）
    confirmed_count INT          NOT NULL DEFAULT 0,    -- 只算已确认信号
    reviewer        VARCHAR(64)  NOT NULL DEFAULT '',
    published_at    VARCHAR(64)  NOT NULL DEFAULT '',
    created_at      VARCHAR(64)  NOT NULL DEFAULT '',
    PRIMARY KEY (report_id),
    KEY idx_report_elder_status (elder_id, status)      -- 后台按老人查；家属页只要 published
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- 报告审计：只追加，不更新不删除。谁能证明「这份报告谁在什么时候批的」就看它。
CREATE TABLE IF NOT EXISTS `report_audit` (
    audit_id   BIGINT       NOT NULL AUTO_INCREMENT,
    report_id  VARCHAR(64)  NOT NULL,
    `action`   VARCHAR(32)  NOT NULL,                   -- draft / submit / approve / reject
    actor      VARCHAR(64)  NOT NULL,                   -- agent / R001
    acted_at   VARCHAR(64)  NOT NULL,
    note       VARCHAR(255) NOT NULL DEFAULT '',
    PRIMARY KEY (audit_id),
    KEY idx_audit_report (report_id, audit_id)          -- 按报告取，且保持追加顺序
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- 关怀任务：J-03 才写代码，J-01 先把表建好，避免二次改表。
-- 状态机：pending → delivered → confirmed / snoozed / missed
CREATE TABLE IF NOT EXISTS `care_task` (
    task_id      VARCHAR(64)  NOT NULL,
    elder_id     VARCHAR(64)  NOT NULL,
    kind         VARCHAR(32)  NOT NULL,                 -- medication / followup / visit
    content      VARCHAR(512) NOT NULL,
    due_at       VARCHAR(64)  NOT NULL,                 -- 应触发时间（ISO）
    status       VARCHAR(16)  NOT NULL DEFAULT 'pending',
    delivered_at VARCHAR(64)  NOT NULL DEFAULT '',
    resolved_at  VARCHAR(64)  NOT NULL DEFAULT '',
    created_at   VARCHAR(64)  NOT NULL DEFAULT '',
    PRIMARY KEY (task_id),
    KEY idx_task_elder_status (elder_id, status),
    KEY idx_task_due (status, due_at)                   -- 调度器：扫到点的 pending
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
