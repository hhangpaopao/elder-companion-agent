package com.elder.store;

import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.NoSuchElementException;

/**
 * 内存实现：没有数据库时用，进程重启即丢。
 *
 * <p>保留原有 seed（一份「已审核发布」的样例报告），用来演示家属页的正常态。
 * seed 内容全部虚构，且只在内存实现里出现——接了 MySQL 就不再凭空造数据，
 * 库空就让家属页如实显示「报告尚未审核发布」，而不是拿演示报告充真实记录。</p>
 *
 * <p>加锁的原因：Tomcat 是多线程的，原来 ArrayList 被并发读写会丢数据或
 * 抛 ConcurrentModificationException。报告数量很小，整表锁的代价可以忽略。</p>
 */
public class MemoryReportRepository implements ReportRepository {

    private final List<Store.Report> reports = new ArrayList<>();
    private final String degradeReason;

    public MemoryReportRepository() {
        this("");
    }

    /** @param degradeReason 由 MySql 实现创建失败时传入的原因，非空即表示"本该连库但没连上"。 */
    public MemoryReportRepository(String degradeReason) {
        this.degradeReason = degradeReason == null ? "" : degradeReason;
        seedPublishedReport();
    }

    @Override
    public String backend() {
        return "memory";
    }

    @Override
    public String degradeReason() {
        return degradeReason;
    }

    @Override
    public synchronized List<Store.Report> reportsOf(String elderId) {
        List<Store.Report> out = new ArrayList<>();
        for (Store.Report r : reports) {
            if (r.elderId.equals(elderId)) {
                out.add(new Copy(r).value());     // 交出副本，防调用方改到内部状态
            }
        }
        // 与 MySQL 实现保持同样的顺序语义：新的在前
        out.sort((a, b) -> b.createdAt.compareTo(a.createdAt));
        return out;
    }

    @Override
    public synchronized Store.Report require(String reportId) {
        return new Copy(find(reportId)).value();
    }

    @Override
    public synchronized void add(Store.Report report) {
        reports.add(new Copy(report).value());
    }

    @Override
    public synchronized void saveTransition(Store.Report report, Map<String, Object> audit) {
        Store.Report target = find(report.id);
        target.status = report.status;
        target.reviewer = report.reviewer;
        target.publishedAt = report.publishedAt;
        if (audit != null) {
            target.audit.add(new LinkedHashMap<>(audit));
        }
    }

    private Store.Report find(String reportId) {
        for (Store.Report r : reports) {
            if (r.id.equals(reportId)) {
                return r;
            }
        }
        throw new NoSuchElementException("报告不存在：" + reportId);
    }

    /** 深拷贝：内存实现不该把内部对象引用直接交出去（不然调用方一改就绕过了锁）。 */
    private static final class Copy {
        private final Store.Report r;

        Copy(Store.Report src) {
            Store.Report d = new Store.Report(src.id, src.elderId, src.period);
            d.status = src.status;
            d.confirmedCount = src.confirmedCount;
            d.reviewer = src.reviewer;
            d.publishedAt = src.publishedAt;
            d.createdAt = src.createdAt;
            d.layers = deepCopyMap(src.layers);
            for (Map<String, Object> a : src.audit) {
                d.audit.add(new LinkedHashMap<>(a));
            }
            this.r = d;
        }

        Store.Report value() {
            return r;
        }

        @SuppressWarnings("unchecked")
        private static Map<String, Object> deepCopyMap(Map<String, Object> src) {
            Map<String, Object> out = new LinkedHashMap<>();
            for (Map.Entry<String, Object> e : src.entrySet()) {
                Object v = e.getValue();
                if (v instanceof Map) {
                    out.put(e.getKey(), deepCopyMap((Map<String, Object>) v));
                } else if (v instanceof List) {
                    List<Object> list = new ArrayList<>();
                    for (Object item : (List<?>) v) {
                        list.add(item instanceof Map ? deepCopyMap((Map<String, Object>) item) : item);
                    }
                    out.put(e.getKey(), list);
                } else {
                    out.put(e.getKey(), v);
                }
            }
            return out;
        }
    }

    // ---------- 演示数据（仅内存态） ----------

    /** 给家属页一个「已审核发布」的样例；E002/E003 故意留空，演示「生成中≠无数据」。 */
    private void seedPublishedReport() {
        Store.Report r = new Store.Report("R-SEED-001", "E001", "2026-11-22 ~ 2026-11-28");
        Map<String, Object> layers = new LinkedHashMap<>();
        List<Map<String, Object>> facts = new ArrayList<>();
        facts.add(fact("提到与女儿外出，情绪偏正向"));
        facts.add(fact("提及已故配偶"));
        layers.put("事实层", facts);
        List<String> observe = new ArrayList<>();
        observe.add("本期共记录 2 条可回溯观察");
        layers.put("观察层", observe);
        List<Map<String, Object>> candidates = new ArrayList<>();
        Map<String, Object> c = new LinkedHashMap<>();
        c.put("content", "丧偶未适应（未证实）");
        c.put("status", "未证实");
        candidates.add(c);
        layers.put("候选层", candidates);
        List<String> disclaimer = new ArrayList<>();
        disclaimer.add("本报告为日常陪伴观察，非诊断、不主张正确性；不构成医疗建议。");
        layers.put("声明层", disclaimer);
        r.layers = layers;
        r.confirmedCount = 2;
        r.status = "published";
        r.reviewer = "R001";
        r.publishedAt = "2026-11-28T21:10:00";
        r.createdAt = "2026-11-28T21:00:00";
        r.audit.add(Store.audit("draft", "agent", "2026-11-28T21:00:00", ""));
        r.audit.add(Store.audit("submit", "R001", "2026-11-28T21:05:00", ""));
        r.audit.add(Store.audit("approve", "R001", "2026-11-28T21:10:00", "seed 演示数据"));
        reports.add(r);
    }

    private static Map<String, Object> fact(String content) {
        Map<String, Object> m = new LinkedHashMap<>();
        m.put("content", content);     // 家属视图只给内容，锚点留在后台
        return m;
    }
}
