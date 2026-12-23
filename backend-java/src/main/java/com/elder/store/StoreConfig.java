package com.elder.store;

import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;

/**
 * 存储装配（J-01 / J-02）：有库用库，没库用内存，**但必须说出来是哪种**。
 *
 * <p>开关只有一个：{@code app.db.url} 非空才连库（判断与探活都在 {@link Db} 里）。
 * 故意不做「有 MYSQL_HOST 就自动连」——那样 .env 里填着云端地址、服务器没开时会
 * 拖慢启动并刷错误日志，而且人分不清「连库失败」和「本来就没配库」。</p>
 *
 * <p>连库失败不导致启动失败：退回内存并记下原因，由 {@code /api/health} 与页面横幅显示。
 * 静默退回内存是最坏的选项——核查人会把演示数据当成真实记录。</p>
 */
@Configuration
public class StoreConfig {

    @Bean
    public ReportRepository reportRepository(Db db) {
        if (!db.available()) {
            return new MemoryReportRepository(db.degradeReason());
        }
        return new MySqlReportRepository(db.jdbc(), db.tx());
    }

    @Bean
    public CareTaskRepository careTaskRepository(Db db) {
        if (!db.available()) {
            return new MemoryCareTaskRepository(db.degradeReason());
        }
        return new MySqlCareTaskRepository(db.jdbc());
    }
}
