package com.elder.scheduler;

import com.elder.agent.AgentClient;
import com.elder.care.CareTaskService;
import com.elder.store.CareTask;
import com.elder.store.CareTaskRepository;
import com.elder.store.Store;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.scheduling.annotation.Scheduled;
import org.springframework.stereotype.Component;

import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.UUID;

/**
 * 主动关怀调度（J-02）：每 10 分钟问一次 Python「现在该不该关怀谁」，该发就发。
 *
 * <p><b>分工（与 A-10 的边界，别搞混）</b>：</p>
 * <ul>
 *   <li>Java 只做三件事：定时触发、调 {@code /agent/proactive/plan}、按 {@code should_send} 投递并记账。</li>
 *   <li>「发不发」的判据（6 小时间隔 / 每日 ≤2 / 8:00–20:00 / 错过不补发）全在 Python 的
 *       {@code memory/proactive.py}，Java 不查库、不数次数、不缓存任何计数。</li>
 *   <li>幂等真相也是 Python 的 {@code proactive.sent} 事件：同一老人再问一次会返回
 *       {@code too_soon}，所以本类**重试也不会有重复打扰**。</li>
 * </ul>
 *
 * <p>为什么不在 Java 也存一份「今天发了几次」：那会有两个真相，某次两边不一致时
 * 谁也说不清该信谁。{@code care_task} 只回答「发过什么、送到没有」。</p>
 *
 * <p><b>已知取舍</b>：Python 在返回前就记了 {@code proactive.sent}。若随后投递失败，
 * 今天这个槽位算用掉了（宁可漏一次，不重复打扰）。失败会留下一条 {@code pending} 的
 * care_task，让人能在后台看见「这次没送到」——它**不会自动重试**。</p>
 */
@Component
public class ProactiveScheduler {

    private static final Logger log = LoggerFactory.getLogger(ProactiveScheduler.class);

    /** 与 Python 侧 REVIEWER_CLAIM 一致：规划接口要求 reviewer 角色。 */
    private static final Map<String, Object> CLAIM = buildClaim();

    private final Store store;
    private final AgentClient agent;
    private final CareTaskRepository tasks;
    private final CareTaskService careService;
    private final boolean enabled;
    /** 仅调试用：非空时把它当"现在"传给 Python。生产必须为空，否则会在错误的时间打扰老人。 */
    private final String fakeNow;

    public ProactiveScheduler(Store store,
                              AgentClient agent,
                              CareTaskRepository tasks,
                              CareTaskService careService,
                              @Value("${app.proactive.enabled:true}") boolean enabled,
                              @Value("${app.proactive.fake-now:}") String fakeNow) {
        this.store = store;
        this.agent = agent;
        this.tasks = tasks;
        this.careService = careService;
        this.enabled = enabled;
        this.fakeNow = fakeNow == null ? "" : fakeNow.trim();
        if (!this.fakeNow.isEmpty()) {
            log.warn("[proactive] 已启用 fake-now={}，仅用于调试，生产必须留空", this.fakeNow);
        }
    }

    @Scheduled(fixedDelayString = "${app.proactive.interval-ms:600000}",
               initialDelayString = "${app.proactive.initial-delay-ms:60000}")
    public void tick() {
        if (!enabled) {
            return;
        }
        int checked = 0;
        int sent = 0;
        int skipped = 0;
        int failed = 0;

        for (Store.Elder elder : store.elders()) {
            // 退住老人不打扰（A1 在住闸在 Java 这层先挡一次，Python 还会再挡一次）
            if (!elder.inResidence()) {
                continue;
            }
            checked++;
            try {
                String outcome = str(handle(elder, "", false).get("outcome"));
                if ("sent".equals(outcome)) {
                    sent++;
                } else if ("delivery_failed".equals(outcome)) {
                    failed++;
                } else {
                    skipped++;
                }
            } catch (Exception e) {
                failed++;
                // 单个人失败不影响其他人：继续下一轮循环，本轮结束再汇总
                log.warn("[proactive] {} 规划失败，本轮跳过：{}", elder.id, e.getMessage());
            }
            // 信号 → 护理待办：与关怀投递互不影响，失败只告警，不影响上面的统计
            ingestCareCandidates(elder);
        }

        if (checked > 0) {
            log.info("[proactive] 本轮检查 {} 人：投递 {}，未到点 {}，失败 {}",
                    checked, sent, skipped, failed);
        }
    }

    /**
     * 把 Agent 信号转成护理待办（J-02 上游）。
     *
     * <p><b>判据不在 Java</b>：「哪类信号该建待办」全在 Python 的 {@code care/candidates.py}，
     * 这里只按候选自带的 {@code create_task} 决定落不落库。危险话术 {@code create_task=false}
     * ——它走已有预警通道，不会在这里变成第二条待办。</p>
     *
     * <p><b>幂等</b>：taskId 用候选自带的 {@code candidate_id}（{@code CARE-老人-kind-日期}），
     * 每 10 分钟跑一轮也不会堆出重复任务。</p>
     *
     * <p><b>失败只告警</b>：这是关怀投递之外的附加动作，Python 不可达不能影响本轮关怀。</p>
     */
    private void ingestCareCandidates(Store.Elder elder) {
        Map<String, Object> res;
        try {
            res = agent.get("/agent/care/candidates?elder_id=" + elder.id, CLAIM);
        } catch (Exception e) {
            log.warn("[care] {} 拉取护理候选失败，本轮跳过：{}", elder.id, e.getMessage());
            return;
        }
        Object raw = res.get("candidates");
        if (!(raw instanceof List)) {
            return;   // 结构不符就当没有，不猜
        }
        int created = 0;
        for (Object o : (List<?>) raw) {
            if (!(o instanceof Map)) {
                continue;
            }
            Map<?, ?> c = (Map<?, ?>) o;
            if (!Boolean.TRUE.equals(c.get("create_task"))) {
                continue;   // 预警类不建待办：两套待办会互相打架
            }
            String taskId = str(c.get("candidate_id"));
            String kind = str(c.get("kind"));
            String title = str(c.get("title"));
            if (taskId.isEmpty() || kind.isEmpty() || title.isEmpty()) {
                continue;   // 字段缺失就跳过，不拼一条残缺任务
            }
            try {
                if (careService.createIfAbsent(taskId, elder.id, kind,
                        careContent(c, title),
                        str(c.get("source_time")), Store.nowIso())) {
                    created++;
                }
            } catch (Exception e) {
                log.warn("[care] {} 候选 {} 落库失败：{}", elder.id, taskId, e.getMessage());
            }
        }
        if (created > 0) {
            log.info("[care] {} 由信号新建 {} 条护理待办", elder.id, created);
        }
    }

    /**
     * 待办正文 = 标题 + 最多两条原文锚点。
     *
     * <p><b>为什么带锚点</b>：护理员看到「建议主动关怀」一定会问「凭什么」，
     * 锚点就是依据；不带锚点的待办只能靠猜，等于把可回溯做成摆设。
     * 只取两条——待办是一行字，不是证据列表，多了反而没人看。</p>
     */
    private String careContent(Map<?, ?> c, String title) {
        Object raw = c.get("anchors");
        if (!(raw instanceof List)) {
            return title;
        }
        StringBuilder b = new StringBuilder(title);
        int used = 0;
        for (Object a : (List<?>) raw) {
            if (used >= 2) {
                break;
            }
            String s = str(a).trim();
            if (s.isEmpty()) {
                continue;
            }
            b.append(used == 0 ? "（原文：" : " / ").append(s);
            used++;
        }
        if (used > 0) {
            b.append("）");
        }
        return b.toString();
    }

    /**
     * 手动触发一次关怀（J-05 测试按钮）：复用 {@link #tick()} 完全相同的链路，
     * 唯一区别是允许传一个测试 now 绕过 8:00-20:00 窗口——否则凌晨测试永远"未到点"。
     *
     * <p>仍然走 Python 的判据（次数/间隔/安静期），所以同一老人刚发过仍会返回 skipped，
     * 按钮不会绕过幂等——它只绕过"现在几点"这一个条件。</p>
     *
     * @param elderId 老人 id；为空时取第一个在住老人，方便单人演示
     * @param testNow 测试时间锚点（yyyy-MM-dd'T'HH:mm:ss）；为空则用真实时间
     * @param force   测试通道：透传给 Python 跳过「每日上限/6 小时间隔/6 小时安静期」，
     *                可反复触发以测投递与状态机。测试发送在 Python 侧记 proactive.test，
     *                不占真实额度，所以关掉 force 后判据仍然干净。
     */
    public Map<String, Object> triggerOnce(String elderId, String testNow, boolean force) {
        Map<String, Object> out = new LinkedHashMap<>();
        Store.Elder target = null;
        if (elderId != null && !elderId.trim().isEmpty()) {
            target = store.elder(elderId).orElse(null);
        } else {
            for (Store.Elder e : store.elders()) { if (e.inResidence()) { target = e; break; } }
        }
        if (target == null) {
            out.put("ok", false);
            out.put("error", "找不到老人：" + (elderId == null ? "" : elderId));
            return out;
        }
        if (!target.inResidence()) {
            out.put("ok", false);
            out.put("error", "老人已退住，不触发关怀：" + target.id);
            return out;
        }
        // 手动触发不做 enabled 闸：测试就是要能触发；fake-now 也不叠加，统一用传入的 testNow。
        out.put("ok", true);
        out.put("force", force);
        out.putAll(handle(target, testNow == null ? "" : testNow.trim(), force));
        return out;
    }

    /**
     * @param nowOverride 非空时覆盖 fakeNow 传给 Python（仅测试按钮用），空则沿用 fakeNow/真实时间
     * @param force       透传给 Python 的测试通道开关；调度器恒传 false
     * @return 含 outcome(sent/delivery_failed/skipped) / reason / text / task_id 的结构化结果
     */
    private Map<String, Object> handle(Store.Elder elder, String nowOverride, boolean force) {
        Map<String, Object> result = new LinkedHashMap<>();
        Map<String, Object> body = new LinkedHashMap<>();
        body.put("elder_id", elder.id);
        String effectiveNow = !nowOverride.isEmpty() ? nowOverride : fakeNow;
        if (!effectiveNow.isEmpty()) {
            body.put("now", effectiveNow);   // 调试口子：仅测试按钮/fake-now 时出现
        }
        if (force) {
            body.put("force", true);         // 仅测试按钮会出现；调度器永远不带
        }

        Map<String, Object> plan = agent.post("/agent/proactive/plan", CLAIM, body);
        boolean shouldSend = Boolean.TRUE.equals(plan.get("should_send"));
        String reason = str(plan.get("reason"));
        result.put("elder_id", elder.id);
        result.put("now", effectiveNow.isEmpty() ? Store.nowIso() : effectiveNow);
        result.put("reason", reason);
        result.put("should_send", shouldSend);
        if (!shouldSend) {
            log.debug("[proactive] {} 不发：{}", elder.id, reason);
            result.put("outcome", "skipped");
            return result;
        }

        String text = str(plan.get("text"));
        if (text.isEmpty()) {
            // 该发却没内容：Python 侧异常，本轮不投递，也不记任务（记了就是一条空任务）
            log.warn("[proactive] {} 判定该发但文案为空（reason={}），本轮不投递", elder.id, reason);
            result.put("outcome", "skipped");
            return result;
        }

        String now = Store.nowIso();
        CareTask task = new CareTask("P-" + elder.id + "-" + UUID.randomUUID().toString().substring(0, 8),
                elder.id, "proactive", text, now, now);

        Map<String, Object> deliverBody = new LinkedHashMap<>();
        deliverBody.put("elder_id", elder.id);
        deliverBody.put("text", text);
        try {
            agent.post("/agent/proactive/deliver", CLAIM, deliverBody);
            task.status = "delivered";
            task.deliveredAt = now;
            log.info("[proactive] {} 已投递（reason={}）：{}", elder.id, reason, shorten(text));
        } catch (Exception e) {
            // 投递失败仍要记一条：这是「这次没送到」的唯一证据。
            // 状态留 pending 而不是删除——删掉就等于什么都没发生过。
            task.status = "pending";
            log.warn("[proactive] {} 投递失败（已记 pending，不自动重试）：{}", elder.id, e.getMessage());
        }

        tasks.add(task);
        result.put("text", text);
        result.put("task_id", task.taskId);
        result.put("task_status", task.status);
        result.put("outcome", "delivered".equals(task.status) ? "sent" : "delivery_failed");
        return result;
    }

    private static Map<String, Object> buildClaim() {
        Map<String, Object> m = new LinkedHashMap<>();
        m.put("elder_id", "R001");
        m.put("role", "reviewer");
        m.put("checkin_status", "在住");
        return m;
    }

    private static String str(Object o) {
        return o == null ? "" : String.valueOf(o);
    }

    private static String shorten(String s) {
        String t = s.replaceAll("\\s+", " ").trim();
        return t.length() > 40 ? t.substring(0, 40) + "…" : t;
    }
}
