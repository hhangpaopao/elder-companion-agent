package com.elder.store;

import java.util.LinkedHashMap;
import java.util.Map;

/**
 * 一条关怀/提醒任务（J-02 写，J-03 推进状态机）。
 *
 * <p>状态：{@code pending}（内容已定、还没送到）→ {@code delivered}（已写进老人会话）
 * → {@code confirmed / snoozed / missed}。J-02 只负责前面两步，
 * 后面的确认判定在 J-03。</p>
 *
 * <p><b>它不承担幂等职责</b>：「今天发了几次」的真相在 Python 的 {@code proactive.sent} 事件里。
 * 这里只回答「发过什么、送到没有」，两个问题分开存，才不会出现两份互相打架的计数。</p>
 */
public class CareTask {

    public final String taskId;
    public final String elderId;
    public final String kind;        // proactive / medication / followup
    public final String content;
    /** snooze 时会改约定时间，故可变；其余字段一旦建立不再变。 */
    public String dueAt;
    public final String createdAt;
    public String status = "pending";
    public String deliveredAt = "";
    public String resolvedAt = "";

    public CareTask(String taskId, String elderId, String kind, String content,
                    String dueAt, String createdAt) {
        this.taskId = taskId;
        this.elderId = elderId;
        this.kind = kind;
        this.content = content;
        this.dueAt = dueAt;
        this.createdAt = createdAt;
    }

    public Map<String, Object> toMap() {
        Map<String, Object> m = new LinkedHashMap<>();
        m.put("task_id", taskId);
        m.put("elder_id", elderId);
        m.put("kind", kind);
        m.put("content", content);
        m.put("due_at", dueAt);
        m.put("status", status);
        m.put("delivered_at", deliveredAt);
        m.put("resolved_at", resolvedAt);
        m.put("created_at", createdAt);
        return m;
    }
}
