package com.elder;

import org.springframework.boot.SpringApplication;
import org.springframework.boot.autoconfigure.SpringBootApplication;
import org.springframework.scheduling.annotation.EnableScheduling;

import java.io.BufferedReader;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.Paths;

/**
 * 老人陪伴平台 · Java 业务与页面服务（8080）。
 *
 * 分工：Java 负责身份签发/校验、老人档案与在住状态、三页面与静态资源、周期报告状态机；
 * 智能能力（对话、记忆、检索、信号、日报、报告草拟）由 Python Agent（8100）提供。
 */
@SpringBootApplication
@EnableScheduling   // J-02 主动关怀调度（ProactiveScheduler）
public class ElderApplication {
    public static void main(String[] args) {
        loadEnv();
        SpringApplication.run(ElderApplication.class, args);
    }

    /**
     * 启动时把 老人项目/.env 的键注入 System property，供 application.yml 的 ${KEY} 解析。
     * 这样无论从 start.bat 还是 IDEA 直接 Run，Java 都能拿到与 Python 一致的密钥。
     * 已存在的环境变量/system property 优先，不被覆盖（生产可由外部注入）。
     */
    private static void loadEnv() {
        String[][] candidates = {
            {"..", "老人项目", ".env"},   // 从 backend-java/ 启动
            {"老人项目", ".env"},          // 从 Agent2/ 启动
            {".env"}                       // 从 老人项目/ 启动
        };
        String cwd = System.getProperty("user.dir", ".");
        for (String[] parts : candidates) {
            Path p = Paths.get(cwd);
            for (String part : parts) {
                p = p.resolve(part);
            }
            if (Files.isRegularFile(p)) {
                loadEnvFile(p);
                return;
            }
        }
        System.out.println("[elder] 未找到 .env，使用 application.yml 默认值（dev）");
    }

    private static void loadEnvFile(Path p) {
        int loaded = 0;
        try (BufferedReader r = Files.newBufferedReader(p, StandardCharsets.UTF_8)) {
            String line;
            while ((line = r.readLine()) != null) {
                line = line.trim();
                if (line.isEmpty() || line.startsWith("#")) {
                    continue;
                }
                int idx = line.indexOf('=');
                if (idx <= 0) {
                    continue;
                }
                String key = line.substring(0, idx).trim();
                String val = line.substring(idx + 1).trim();
                if (val.length() >= 2
                        && ((val.startsWith("\"") && val.endsWith("\""))
                         || (val.startsWith("'") && val.endsWith("'")))) {
                    val = val.substring(1, val.length() - 1);
                }
                if (System.getProperty(key) == null && System.getenv(key) == null) {
                    System.setProperty(key, val);
                    loaded++;
                }
            }
            System.out.println("[elder] 已载入 .env: " + p.toAbsolutePath() + "（" + loaded + " 个键）");
        } catch (Exception e) {
            System.err.println("[elder] 读取 .env 失败: " + e.getMessage());
        }
    }
}
