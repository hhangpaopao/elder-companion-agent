package com.elder.store;

import org.springframework.jdbc.core.JdbcTemplate;

import java.util.ArrayList;
import java.util.List;
import java.util.Map;

/**
 * MySQL 实现（J-02）：表见 {@code db/schema_java.sql} 的 {@code care_task}。
 *
 * <p>写入用普通 INSERT，不做 upsert：一条任务就是一个事实，重复写应当暴露成
 * 主键冲突而不是被悄悄合并——那说明调用方逻辑有问题，得让人看见。</p>
 */
public class MySqlCareTaskRepository implements CareTaskRepository {

    private final JdbcTemplate jdbc;

    public MySqlCareTaskRepository(JdbcTemplate jdbc) {
        this.jdbc = jdbc;
    }

    @Override
    public String backend() {
        return "mysql";
    }

    @Override
    public String degradeReason() {
        return "";
    }

    @Override
    public void add(CareTask t) {
        jdbc.update("INSERT INTO `care_task` "
                        + "(task_id, elder_id, kind, content, due_at, status, "
                        + "delivered_at, resolved_at, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
                t.taskId, t.elderId, t.kind, t.content, t.dueAt, t.status,
                t.deliveredAt, t.resolvedAt, t.createdAt);
    }

    @Override
    public List<CareTask> recent(String elderId, int limit) {
        List<Map<String, Object>> rows = jdbc.queryForList(
                "SELECT task_id, elder_id, kind, content, due_at, status, "
                        + "delivered_at, resolved_at, created_at FROM `care_task` "
                        + "WHERE elder_id = ? ORDER BY created_at DESC, task_id DESC LIMIT ?",
                elderId, limit);
        List<CareTask> out = new ArrayList<>();
        for (Map<String, Object> row : rows) {
            out.add(toTask(row));
        }
        return out;
    }

    @Override
    public CareTask findById(String taskId) {
        List<Map<String, Object>> rows = jdbc.queryForList(
                "SELECT task_id, elder_id, kind, content, due_at, status, "
                        + "delivered_at, resolved_at, created_at FROM `care_task` WHERE task_id = ?",
                taskId);
        return rows.isEmpty() ? null : toTask(rows.get(0));
    }

    @Override
    public CareTask latestDelivered(String elderId) {
        List<Map<String, Object>> rows = jdbc.queryForList(
                "SELECT task_id, elder_id, kind, content, due_at, status, "
                        + "delivered_at, resolved_at, created_at FROM `care_task` "
                        + "WHERE elder_id = ? AND status = 'delivered' "
                        + "ORDER BY created_at DESC, task_id DESC LIMIT 1",
                elderId);
        return rows.isEmpty() ? null : toTask(rows.get(0));
    }

    /**
     * 条件迁移交给数据库：UPDATE 的 WHERE 带 status，rowcount=0 就是没抢到。
     * 不先 SELECT 再 UPDATE——那两步之间会被并发插队，是两个真相的来源。
     */
    @Override
    public boolean transition(String taskId, String from, String to,
                              String resolvedAt, String newDueAt) {
        if (newDueAt == null || newDueAt.isEmpty()) {
            return jdbc.update(
                    "UPDATE `care_task` SET status = ?, resolved_at = ? "
                            + "WHERE task_id = ? AND status = ?",
                    to, nullToEmpty(resolvedAt), taskId, from) == 1;
        }
        return jdbc.update(
                "UPDATE `care_task` SET status = ?, resolved_at = ?, due_at = ? "
                        + "WHERE task_id = ? AND status = ?",
                to, nullToEmpty(resolvedAt), newDueAt, taskId, from) == 1;
    }

    private static String nullToEmpty(String s) {
        return s == null ? "" : s;
    }

    private static CareTask toTask(Map<String, Object> row) {
        CareTask t = new CareTask(
                str(row.get("task_id")),
                str(row.get("elder_id")),
                str(row.get("kind")),
                str(row.get("content")),
                str(row.get("due_at")),
                str(row.get("created_at")));
        t.status = str(row.get("status"));
        t.deliveredAt = str(row.get("delivered_at"));
        t.resolvedAt = str(row.get("resolved_at"));
        return t;
    }

    private static String str(Object o) {
        return o == null ? "" : String.valueOf(o);
    }
}
