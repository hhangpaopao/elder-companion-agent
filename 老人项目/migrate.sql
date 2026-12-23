-- 老人陪伴 Agent · 库结构升级脚本（幂等，可反复执行）
--
-- 解决什么问题：schema.sql 用 CREATE TABLE IF NOT EXISTS，对"已存在但缺列的旧表"无效。
-- 新库换了 IP / 旧库没跟上时，会出现：
--   - turn 表整个不存在 → 1146 Table doesn't exist
--   - event 表缺 created_at → 1054 Unknown column in field list
-- 本脚本补齐所有"后加的表/列"，执行完再重跑一次 schema.sql 确保万无一失。
--
-- 用法（在能连库的环境）：
--   mysql -h 121.41.21.159 -u elderapp -p elder_agent < migrate.sql
-- 幂等说明：MySQL 没有 ADD COLUMN IF NOT EXISTS，故用 information_schema 判断后动态执行；
--           重复执行不会报错、不会重复加列。
-- 注意：本脚本只加表/加列，不删不改已有数据。

DELIMITER $$

-- 通用过程：若列不存在则添加（position 用 AFTER 指定，NULL 表示加到末尾）
DROP PROCEDURE IF EXISTS _add_col$$
CREATE PROCEDURE _add_col(IN tbl VARCHAR(64), IN col VARCHAR(64),
                          IN ddl VARCHAR(512), IN after_col VARCHAR(64))
BEGIN
  IF NOT EXISTS (SELECT 1 FROM information_schema.COLUMNS
                 WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = tbl AND COLUMN_NAME = col) THEN
    SET @s = CONCAT('ALTER TABLE `', tbl, '` ADD COLUMN ', ddl,
                    IF(after_col IS NULL, '', CONCAT(' AFTER `', after_col, '`')));
    PREPARE st FROM @s; EXECUTE st; DEALLOCATE PREPARE st;
    SELECT CONCAT('added ', tbl, '.', col) AS migration;
  END IF;
END$$

-- 通用过程：若索引不存在则添加
DROP PROCEDURE IF EXISTS _add_idx$$
CREATE PROCEDURE _add_idx(IN tbl VARCHAR(64), IN idx VARCHAR(64), IN ddl VARCHAR(512))
BEGIN
  IF NOT EXISTS (SELECT 1 FROM information_schema.STATISTICS
                 WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = tbl AND INDEX_NAME = idx) THEN
    SET @s = CONCAT('ALTER TABLE `', tbl, '` ADD INDEX ', ddl);
    PREPARE st FROM @s; EXECUTE st; DEALLOCATE PREPARE st;
    SELECT CONCAT('added index ', tbl, '.', idx) AS migration;
  END IF;
END$$

DELIMITER ;

-- ========== 1. 建缺失的表（已存在则原样不动）==========
CREATE TABLE IF NOT EXISTS `turn` (
    turn_id     BIGINT       NOT NULL AUTO_INCREMENT,
    session_id  VARCHAR(64)  NOT NULL,
    elder_id    VARCHAR(64)  NOT NULL,
    role        VARCHAR(16)  NOT NULL,
    text        TEXT         NOT NULL,
    created_at  VARCHAR(64)  NOT NULL,
    PRIMARY KEY (turn_id),
    KEY idx_turn_elder_time (elder_id, created_at),
    KEY idx_turn_session (session_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS `memory_candidate` (
    candidate_id  VARCHAR(64)  NOT NULL,
    elder_id      VARCHAR(64)  NOT NULL,
    layer         VARCHAR(16)  NOT NULL DEFAULT 'profile',
    content       TEXT         NOT NULL,
    source_anchor TEXT         NOT NULL,
    source_time   VARCHAR(64)  NOT NULL,
    field         VARCHAR(128) NOT NULL DEFAULT '',
    time_expr     VARCHAR(64)  NOT NULL DEFAULT '',
    status        VARCHAR(16)  NOT NULL DEFAULT 'pending',
    reviewed_by   VARCHAR(64)  NOT NULL DEFAULT '',
    reviewed_at   VARCHAR(64)  NOT NULL DEFAULT '',
    PRIMARY KEY (candidate_id),
    KEY idx_cand_elder_status (elder_id, status)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- ========== 2. 给已存在的旧表补列 ==========
-- event：A-03 的 seq、A-05 的 created_at/prompt_tokens/completion_tokens
CALL _add_col('event', 'seq',
    '`seq` BIGINT NOT NULL AUTO_INCREMENT UNIQUE', 'elapsed_ns');
CALL _add_col('event', 'created_at',
    '`created_at` VARCHAR(64) NOT NULL DEFAULT ''''', 'seq');
CALL _add_col('event', 'prompt_tokens',
    '`prompt_tokens` INT DEFAULT NULL', 'created_at');
CALL _add_col('event', 'completion_tokens',
    '`completion_tokens` INT DEFAULT NULL', 'prompt_tokens');
CALL _add_idx('event', 'idx_event_call', '`idx_event_call` (`tool_call_id`)');
CALL _add_idx('event', 'idx_event_session', '`idx_event_session` (`session_id`)');
CALL _add_idx('event', 'idx_event_elder_time', '`idx_event_elder_time` (`elder_id`, `created_at`)');

-- alert：A-09 的 category
CALL _add_col('alert', 'category',
    '`category` VARCHAR(32) NOT NULL DEFAULT ''''', 'handled_at');

-- memory：A-11 之前若缺 field/time_expr/valid_from/valid_to/current 也补上（老库可能没有）
CALL _add_col('memory', 'time_expr',
    '`time_expr` VARCHAR(64) NOT NULL DEFAULT ''''', 'source_time');
CALL _add_col('memory', 'field',
    '`field` VARCHAR(128) NOT NULL DEFAULT ''''', 'time_expr');
CALL _add_col('memory', 'valid_from',
    '`valid_from` VARCHAR(64) NOT NULL DEFAULT ''''', 'field');
CALL _add_col('memory', 'valid_to',
    '`valid_to` VARCHAR(64) NOT NULL DEFAULT ''''', 'valid_from');
CALL _add_col('memory', 'current',
    '`current` TINYINT(1) NOT NULL DEFAULT 1', 'valid_to');

-- signal：候选成因与确认位
CALL _add_col('signal', 'candidate',
    '`candidate` VARCHAR(255) NOT NULL DEFAULT ''''', 'source_time');
CALL _add_col('signal', 'confirmed',
    '`confirmed` TINYINT(1) NOT NULL DEFAULT 0', 'candidate');

-- 清理临时过程
DROP PROCEDURE IF EXISTS _add_col;
DROP PROCEDURE IF EXISTS _add_idx;

-- ========== 3. 验证：列出各表列，确认补齐 ==========
SELECT TABLE_NAME, COLUMN_NAME
FROM information_schema.COLUMNS
WHERE TABLE_SCHEMA = DATABASE()
  AND TABLE_NAME IN ('turn','event','alert','memory','signal','memory_candidate')
ORDER BY TABLE_NAME, ORDINAL_POSITION;
