package com.elder.store;

import org.springframework.stereotype.Component;

import java.util.ArrayList;
import java.util.Collection;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Optional;

/**
 * 业务数据。
 *
 * <p><b>为什么在 Java</b>：老人档案与在住状态、周期报告的审核状态机属于业务真源，
 * 按分工归 Java；Python 只管算（对话/信号/日报/报告草拟）。</p>
 *
 * <p><b>边界</b>：老人名册仍是内置（没有注册流程）；报告自 J-01 起交给
 * {@link ReportRepository}——配了库就落库，没配就内存，两种都会如实标注。
 * 状态机规则留在本类，不随存储方式变化。</p>
 */
@Component
public class Store {

    public static class Elder {
        public final String id;
        public final String name;
        public final String checkinStatus;

        public Elder(String id, String name, String checkinStatus) {
            this.id = id;
            this.name = name;
            this.checkinStatus = checkinStatus;
        }

        public boolean inResidence() {
            return "在住".equals(checkinStatus);
        }

        public Map<String, Object> brief() {
            Map<String, Object> m = new LinkedHashMap<>();
            m.put("elder_id", id);
            m.put("name", name);
            m.put("checkin_status", checkinStatus);
            return m;
        }
    }

    public static class Report {
        public final String id;
        public final String elderId;
        public final String period;
        public String status = "draft";               // draft / pending_review / published / rejected
        public Map<String, Object> layers = new LinkedHashMap<>();
        public int confirmedCount;
        public String reviewer = "";
        public String publishedAt = "";
        public String createdAt = "";                 // 落库后按它倒序，内存实现也照此排序
        public final List<Map<String, Object>> audit = new ArrayList<>();

        public Report(String id, String elderId, String period) {
            this.id = id;
            this.elderId = elderId;
            this.period = period;
        }

        public Map<String, Object> toMap() {
            Map<String, Object> m = new LinkedHashMap<>();
            m.put("report_id", id);
            m.put("elder_id", elderId);
            m.put("period", period);
            m.put("status", status);
            m.put("layers", layers);
            m.put("confirmed_count", confirmedCount);
            m.put("reviewer", reviewer);
            m.put("published_at", publishedAt);
            m.put("audit", audit);
            return m;
        }
    }

    private final Map<String, Elder> elders = new LinkedHashMap<>();
    private final ReportRepository reports;

    public Store(ReportRepository reports) {
        this.reports = reports;
        elders.put("E001", new Elder("E001", "张阿姨", "在住"));
        elders.put("E002", new Elder("E002", "李伯伯", "在住"));
        elders.put("E003", new Elder("E003", "王奶奶", "在住"));
        elders.put("E004", new Elder("E004", "陈爷爷", "退住"));   // 演示在住闸 A1
    }

    public static Map<String, Object> audit(String action, String by, String time, String note) {
        Map<String, Object> m = new LinkedHashMap<>();
        m.put("action", action);
        m.put("by", by);
        m.put("time", time);
        m.put("note", note);
        return m;
    }

    public Collection<Elder> elders() {
        return elders.values();
    }

    public Optional<Elder> elder(String id) {
        return Optional.ofNullable(elders.get(id));
    }

    /** 当前报告存在哪：memory / mysql。health 与页面横幅按它标注。 */
    public String storageBackend() {
        return reports.backend();
    }

    /** 降级原因；正常为空串。非空的必须显示出来。 */
    public String storageDegradeReason() {
        return reports.degradeReason();
    }

    public void addReport(Report r) {
        if (r.createdAt == null || r.createdAt.isEmpty()) {
            r.createdAt = nowIso();
        }
        reports.add(r);
    }

    public List<Report> reportsOf(String elderId) {
        return reports.reportsOf(elderId);
    }

    public Report requireReport(String id) {
        return reports.require(id);
    }

    // ---------- 报告状态机（业务规则在 Java，不放在 Python） ----------
    // 三处共同的纪律：先校验当前状态 → 内存改 → 落库；落库抛错就把内存改回去，
    // 不让「页面上是已发布、库里还是待审」这种分歧存在。

    public Report submit(Report r, String reviewer, String time) {
        if (!"draft".equals(r.status)) {
            throw new IllegalStateException("只有草稿可提交审核，当前 " + r.status);
        }
        return transition(r, "pending_review", r.reviewer, r.publishedAt,
                "submit", reviewer, time, "");
    }

    public Report approve(Report r, String reviewer, String time, String note) {
        if (!"pending_review".equals(r.status)) {
            throw new IllegalStateException("只有待审报告可发布，当前 " + r.status);
        }
        return transition(r, "published", reviewer, time, "approve", reviewer, time, note);
    }

    public Report reject(Report r, String reviewer, String time, String note) {
        if (!"pending_review".equals(r.status)) {
            throw new IllegalStateException("只有待审报告可驳回，当前 " + r.status);
        }
        return transition(r, "rejected", reviewer, r.publishedAt, "reject", reviewer, time, note);
    }

    private Report transition(Report r, String status, String reviewer, String publishedAt,
                              String action, String actor, String time, String note) {
        String oldStatus = r.status;
        String oldReviewer = r.reviewer;
        String oldPublishedAt = r.publishedAt;
        r.status = status;
        r.reviewer = reviewer;
        r.publishedAt = publishedAt;
        Map<String, Object> entry = audit(action, actor, time, note);
        try {
            reports.saveTransition(r, entry);
        } catch (RuntimeException e) {
            r.status = oldStatus;
            r.reviewer = oldReviewer;
            r.publishedAt = oldPublishedAt;
            throw e;
        }
        r.audit.add(entry);
        return r;
    }

    /** 与 Python 侧资源同一格式：秒级 ISO，便于两边对时间。 */
    public static String nowIso() {
        return java.time.LocalDateTime.now().withNano(0)
                .format(java.time.format.DateTimeFormatter.ofPattern("yyyy-MM-dd'T'HH:mm:ss"));
    }
}
