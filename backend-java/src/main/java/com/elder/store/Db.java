package com.elder.store;

import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.core.env.Environment;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.jdbc.datasource.DataSourceTransactionManager;
import org.springframework.jdbc.datasource.DriverManagerDataSource;
import org.springframework.stereotype.Component;
import org.springframework.transaction.support.TransactionTemplate;

import javax.sql.DataSource;

/**
 * 数据库连接的唯一入口（J-01 / J-02 共用）。
 *
 * <p>为什么单独抽一个：report 和 care_task 是两个仓库，但**必须是同一个库、同一个连接配置**。
 * 如果各自建 DataSource，就会出现「报告在 A 库、任务在 B 库」这种说不清的部署形态，
 * 而且启动时会连两次、探活两次。</p>
 *
 * <p>没有库时 {@link #available()} 为 false，两个仓库各自退回内存实现。
 * 降级原因只在这里产生一次，仓库原样转述，不各写各的。</p>
 */
@Component
public class Db {

    private static final Logger log = LoggerFactory.getLogger(Db.class);

    private final JdbcTemplate jdbc;
    private final TransactionTemplate tx;
    private final String degradeReason;

    public Db(Environment env) {
        String url = env.getProperty("app.db.url", "").trim();
        JdbcTemplate j = null;
        TransactionTemplate t = null;
        String reason = "";

        if (url.isEmpty()) {
            log.info("[store] 未配置 app.db.url，业务数据存内存（重启即丢）");
        } else {
            try {
                DataSource ds = dataSource(url,
                        env.getProperty("app.db.username", ""),
                        env.getProperty("app.db.password", ""));
                JdbcTemplate probe = new JdbcTemplate(ds);
                // 立刻探活：配置错要在启动时暴露，不能等第一次点报告才发现
                probe.queryForObject("SELECT 1", Integer.class);
                j = probe;
                t = new TransactionTemplate(new DataSourceTransactionManager(ds));
                log.info("[store] 业务数据存 MySQL：{}", safeUrl(url));
            } catch (Exception e) {
                reason = "连接数据库失败：" + e.getClass().getSimpleName() + ": " + e.getMessage();
                log.warn("[store] {}，退回内存（重启即丢）", reason);
            }
        }
        this.jdbc = j;
        this.tx = t;
        this.degradeReason = reason;
    }

    public boolean available() {
        return jdbc != null;
    }

    public JdbcTemplate jdbc() {
        if (jdbc == null) {
            throw new IllegalStateException("没有可用数据库，调用方必须先判断 available()");
        }
        return jdbc;
    }

    public TransactionTemplate tx() {
        if (tx == null) {
            throw new IllegalStateException("没有可用事务管理器，调用方必须先判断 available()");
        }
        return tx;
    }

    public String degradeReason() {
        return degradeReason;
    }

    private static DataSource dataSource(String url, String user, String password) {
        DriverManagerDataSource ds = new DriverManagerDataSource();
        ds.setDriverClassName("com.mysql.cj.jdbc.Driver");
        ds.setUrl(url);
        ds.setUsername(user);
        ds.setPassword(password);
        return ds;
    }

    /** 日志只打库名部分，不打印连接参数。 */
    private static String safeUrl(String url) {
        int q = url.indexOf('?');
        return q < 0 ? url : url.substring(0, q);
    }
}
