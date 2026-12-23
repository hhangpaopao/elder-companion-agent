package com.elder.care;

import com.elder.store.CareTask;
import com.elder.store.CareTaskRepository;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.stereotype.Service;

import java.time.LocalDateTime;
import java.time.format.DateTimeFormatter;
import java.util.Arrays;
import java.util.HashSet;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;

/**
 * 关怀任务状态机（J-03）：{@code pending → delivered → confirmed / snoozed / missed}。
 *
 * <p><b>职责边界</b>：本类只推进「已经投递出去的任务」的后续状态，<b>不产生新任务</b>、
 * <b>不负责投递</b>（那是 J-02）。它也不改 Python 的任何计数——「今天发了几次」的唯一
 * 真相仍在 Python 的 event 里，这里只回答「那条发过的任务，老人回应了没有」。</p>
 *
 * <p><b>为什么用 CAS 而不是先读后写</b>：核查人点确认与老人回「吃了」可能同时到达。
 * 条件 UPDATE（{@code WHERE status='delivered'}）保证只有第一个改得动，第二个拿到 0 行，
 * 不会产生「确认了两次」的假审计。这也是任务清单里「重复确认幂等」的落点。</p>
 */
@Service
public class CareTaskService {

    private static final Logger log = LoggerFactory.getLogger(CareTaskService.class);
    private static final DateTimeFormatter TS = DateTimeFormatter.ofPattern("yyyy-MM-dd'T'HH:mm:ss");

    /** snooze 后重新提醒的间隔；只改 due_at，不自动重投（见类注释）。 */
    static final long SNOOZE_MINUTES = 30L;

    /** 允许人工推进的终态；pending 不能直接跳到这些状态。 */
    private static final Set<String> ALLOWED_MANUAL = new HashSet<>(
            Arrays.asList("confirmed", "snoozed", "missed"));

    private final CareTaskRepository tasks;

    public CareTaskService(CareTaskRepository tasks) {
        this.tasks = tasks;
    }

    /**
     * 老人回复后由聊天入口调用：只对最近一条 delivered 任务判定，命中才推进。
     *
     * <p><b>为什么只挑最近一条</b>：一次回复只能针对一件事。若有多条 delivered，
     * 让核查人逐条点，而不是一句话把它们全确认——那等于替老人做了没说过的承诺。</p>
     *
     * @return 命中的任务与状态；未命中或已被别人先确认时返回 null（不是错误）
     */
    public Map<String, Object> onElderReply(String elderId, String text, String now) {
        String decision = ReplyResolver.resolve(text);
        if (decision.isEmpty()) {
            return null;
        }
        CareTask latest = tasks.latestDelivered(elderId);
        if (latest == null) {
            return null;
        }
        return transition(latest.taskId, "delivered", decision, now);
    }

    /**
     * 核查人手动推进（后台页用）。CAS 保证并发下只有一人成功。
     *
     * <p><b>允许从 pending 或 delivered 转</b>：两类任务起点不同——
     * {@code delivered} 是已经发给老人的关怀（J-02 投递后），{@code pending} 是
     * Agent 信号生成的护理待办（还没投递、也不需要投递给老人，就是给护理员看的）。
     * 两者都该能被人工处置；终态（confirmed/snoozed/missed）不可再改。</p>
     *
     * @return 状态变更结果；不合法状态或已被处理时抛 IllegalArgumentException
     */
    public Map<String, Object> manualResolve(String taskId, String status, String now) {
        if (!ALLOWED_MANUAL.contains(status)) {
            throw new IllegalArgumentException("只允许 confirmed / snoozed / missed，收到：" + status);
        }
        CareTask t = tasks.findById(taskId);
        if (t == null) {
            throw new java.util.NoSuchElementException("关怀任务不存在：" + taskId);
        }
        String from = t.status;
        if (!"pending".equals(from) && !"delivered".equals(from)) {
            throw new IllegalStateException(
                    "任务当前状态是 " + from + "，只有 pending / delivered 才能推进；重复操作不会改写记录");
        }
        Map<String, Object> done = transition(taskId, from, status, now);
        if (done == null) {
            throw new IllegalStateException(
                    "任务当前状态是 " + t.status + "，只有 pending / delivered 才能推进；重复操作不会改写记录");
        }
        return done;
    }

    /**
     * Agent 信号 → 护理待办（J-02 上游）：按天幂等建一条。
     *
     * <p><b>幂等靠 taskId</b>：候选 id 是 {@code CARE-老人-kind-日期}，同一人同一天
     * 同一类只可能建一条，调度器每 10 分钟跑一次也不会堆出重复待办。</p>
     *
     * <p><b>为什么不在这里判"该不该建"</b>：判据在 Python 的 {@code care/candidates.py}，
     * 这里只按 {@code create_task} 落库。两处各判一遍必然出现口径分歧。</p>
     *
     * @return true = 本次新建；false = 已存在（不是错误）
     */
    public boolean createIfAbsent(String taskId, String elderId, String kind,
                                  String content, String dueAt, String now) {
        if (tasks.findById(taskId) != null) {
            return false;
        }
        CareTask task = new CareTask(taskId, elderId, kind, content,
                dueAt == null || dueAt.isEmpty() ? now : dueAt, now);
        try {
            tasks.add(task);
            log.info("[care] 由信号生成护理待办 {}（{}）：{}", taskId, kind, content);
            return true;
        } catch (RuntimeException e) {
            // 并发插入时主键冲突：查得到就说明别人先建了，属正常幂等；
            // 查不到才是真失败，抛出去让调度器记 warning，不吞掉
            if (tasks.findById(taskId) != null) {
                return false;
            }
            throw e;
        }
    }

    /** 条件迁移：只有当前状态等于 from 才写入，返回 null 表示没抢到（已被处理）。 */
    private Map<String, Object> transition(String taskId, String from, String to, String now) {
        String dueAt = "snoozed".equals(to) ? plusMinutes(now, SNOOZE_MINUTES) : "";
        boolean changed = tasks.transition(taskId, from, to, now, dueAt);
        if (!changed) {
            log.info("[care] 任务 {} 已被处理或状态不符，跳过（from={}, to={}）", taskId, from, to);
            return null;
        }
        log.info("[care] 任务 {} 状态 {} → {}（{}）", taskId, from, to, now);
        Map<String, Object> out = new LinkedHashMap<>();
        out.put("task_id", taskId);
        out.put("from", from);
        out.put("status", to);
        out.put("resolved_at", now);
        if (!dueAt.isEmpty()) {
            out.put("due_at", dueAt);   // 只有 snoozed 才改约定时间
        }
        out.put("auto_redeliver", false);  // 明确告诉调用方：不会自动重投
        return out;
    }

    /** 供后台展示：某老人最近任务的简要计数，不做主观判断。 */
    public Map<String, Object> summary(String elderId, int limit) {
        List<CareTask> list = tasks.recent(elderId, limit);
        int delivered = 0, confirmed = 0, snoozed = 0, missed = 0, pending = 0;
        for (CareTask t : list) {
            switch (t.status) {
                case "delivered": delivered++; break;
                case "confirmed": confirmed++; break;
                case "snoozed": snoozed++; break;
                case "missed": missed++; break;
                default: pending++;
            }
        }
        Map<String, Object> out = new LinkedHashMap<>();
        out.put("elder_id", elderId);
        out.put("total", list.size());
        out.put("delivered", delivered);
        out.put("confirmed", confirmed);
        out.put("snoozed", snoozed);
        out.put("missed", missed);
        out.put("pending", pending);
        return out;
    }

    static String plusMinutes(String iso, long minutes) {
        try {
            return LocalDateTime.parse(iso, TS).plusMinutes(minutes).format(TS);
        } catch (Exception e) {
            // 时间格式异常不能阻断状态推进：保留原值，宁可不改 due_at 也不猜一个时间
            log.warn("[care] 无法解析时间 {}，snooze 不改 due_at：{}", iso, e.getMessage());
            return "";
        }
    }
}
