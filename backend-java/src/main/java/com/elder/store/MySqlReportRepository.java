package com.elder.store;

import com.fasterxml.jackson.core.type.TypeReference;
import com.fasterxml.jackson.databind.ObjectMapper;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.transaction.support.TransactionTemplate;

import java.util.ArrayList;
import java.util.Collections;
import java.util.HashMap;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.NoSuchElementException;

/**
 * MySQL 实现（J-01）：报告的真相在库里，内存不留副本。
 *
 * <p>为什么不「内存为准 + 异步同步到库」：那样会有两个真相，进程重启或并发写时
 * 谁对谁错说不清。这里每次读都回库，写就在库里写，内存不参与判断。</p>
 *
 * <p>状态变更与审计写在同一个事务里：审计是「谁在什么时候批了这份报告」的唯一证据，
 * 不能出现状态变了却没留痕的情况。</p>
 */
public class MySqlReportRepository implements ReportRepository {

    private static final String COLS =
            "report_id, elder_id, period, status, layers, confirmed_count, reviewer, published_at, created_at";

    private final JdbcTemplate jdbc;
    private final TransactionTemplate tx;
    private final ObjectMapper json = new ObjectMapper();

    public MySqlReportRepository(JdbcTemplate jdbc, TransactionTemplate tx) {
        this.jdbc = jdbc;
        this.tx = tx;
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
    public List<Store.Report> reportsOf(String elderId) {
        List<Map<String, Object>> rows = jdbc.queryForList(
                "SELECT " + COLS + " FROM `report` WHERE elder_id = ? "
                        + "ORDER BY created_at DESC, report_id DESC", elderId);
        List<Store.Report> out = new ArrayList<>();
        for (Map<String, Object> row : rows) {
            out.add(toReport(row));
        }
        attachAudits(out);
        return out;
    }

    @Override
    public Store.Report require(String reportId) {
        List<Map<String, Object>> rows = jdbc.queryForList(
                "SELECT " + COLS + " FROM `report` WHERE report_id = ?", reportId);
        if (rows.isEmpty()) {
            throw new NoSuchElementException("报告不存在：" + reportId);
        }
        Store.Report r = toReport(rows.get(0));
        attachAudits(Collections.singletonList(r));
        return r;
    }

    @Override
    public void add(Store.Report report) {
        tx.execute(status -> {
            jdbc.update("INSERT INTO `report` (" + COLS + ") VALUES (?,?,?,?,?,?,?,?,?)",
                    report.id, report.elderId, report.period, report.status,
                    toJson(report.layers), report.confirmedCount, report.reviewer,
                    report.publishedAt, report.createdAt);
            // 草稿生成时就带着第一条审计，一起写进去，避免「有报告没留痕」
            for (Map<String, Object> a : report.audit) {
                insertAudit(report.id, a);
            }
            return null;
        });
    }

    @Override
    public void saveTransition(Store.Report report, Map<String, Object> audit) {
        tx.execute(status -> {
            int n = jdbc.update(
                    "UPDATE `report` SET status = ?, reviewer = ?, published_at = ? WHERE report_id = ?",
                    report.status, report.reviewer, report.publishedAt, report.id);
            if (n != 1) {
                // 影响行数不是 1 说明报告不在了（或 id 重复，主键下不可能）：必须报错而不是静默
                throw new IllegalStateException("报告状态未更新（影响 " + n + " 行）：" + report.id);
            }
            insertAudit(report.id, audit);
            return null;
        });
    }

    private void insertAudit(String reportId, Map<String, Object> audit) {
        jdbc.update(
                "INSERT INTO `report_audit` (report_id, `action`, actor, acted_at, note) VALUES (?,?,?,?,?)",
                reportId,
                asString(audit.get("action")),
                asString(audit.get("by")),
                asString(audit.get("time")),
                asString(audit.get("note")));
    }

    /** 一次查完所有报告的审计，按 audit_id 排序，避免 N+1。 */
    private void attachAudits(List<Store.Report> reports) {
        if (reports.isEmpty()) {
            return;
        }
        List<Object> ids = new ArrayList<>();
        Map<String, Store.Report> byId = new HashMap<>();
        for (Store.Report r : reports) {
            ids.add(r.id);
            byId.put(r.id, r);
        }
        String placeholders = String.join(",", Collections.nCopies(ids.size(), "?"));
        List<Map<String, Object>> rows = jdbc.queryForList(
                "SELECT report_id, `action`, actor, acted_at, note FROM `report_audit` "
                        + "WHERE report_id IN (" + placeholders + ") ORDER BY audit_id", ids.toArray());
        for (Map<String, Object> row : rows) {
            Store.Report r = byId.get(asString(row.get("report_id")));
            if (r != null) {
                r.audit.add(Store.audit(
                        asString(row.get("action")),
                        asString(row.get("actor")),
                        asString(row.get("acted_at")),
                        asString(row.get("note"))));
            }
        }
    }

    private Store.Report toReport(Map<String, Object> row) {
        Store.Report r = new Store.Report(
                asString(row.get("report_id")),
                asString(row.get("elder_id")),
                asString(row.get("period")));
        r.status = asString(row.get("status"));
        r.confirmedCount = row.get("confirmed_count") instanceof Number
                ? ((Number) row.get("confirmed_count")).intValue() : 0;
        r.reviewer = asString(row.get("reviewer"));
        r.publishedAt = asString(row.get("published_at"));
        r.createdAt = asString(row.get("created_at"));
        r.layers = fromJson(row.get("layers"));
        return r;
    }

    private String toJson(Map<String, Object> layers) {
        try {
            return json.writeValueAsString(layers == null ? new LinkedHashMap<>() : layers);
        } catch (Exception e) {
            throw new IllegalStateException("报告内容序列化失败：" + e.getMessage(), e);
        }
    }

    private Map<String, Object> fromJson(Object raw) {
        if (raw == null) {
            return new LinkedHashMap<>();
        }
        if (raw instanceof Map) {
            @SuppressWarnings("unchecked")
            Map<String, Object> m = (Map<String, Object>) raw;
            return m;
        }
        try {
            return json.readValue(String.valueOf(raw), new TypeReference<LinkedHashMap<String, Object>>() { });
        } catch (Exception e) {
            // 库里的内容坏了要让人看见，不能当成"没有内容"继续跑
            throw new IllegalStateException("报告内容解析失败：" + e.getMessage(), e);
        }
    }

    private static String asString(Object o) {
        return o == null ? "" : String.valueOf(o);
    }
}
