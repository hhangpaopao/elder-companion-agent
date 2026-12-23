package com.elder.agent;

import com.fasterxml.jackson.databind.ObjectMapper;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.boot.web.client.RestTemplateBuilder;
import org.springframework.http.HttpEntity;
import org.springframework.http.HttpHeaders;
import org.springframework.http.HttpMethod;
import org.springframework.http.MediaType;
import org.springframework.http.ResponseEntity;
import org.springframework.stereotype.Component;
import org.springframework.web.client.HttpStatusCodeException;
import org.springframework.web.client.RestTemplate;

import java.nio.charset.StandardCharsets;
import java.time.Duration;
import java.util.Base64;
import java.util.LinkedHashMap;
import java.util.Map;

/**
 * Python Agent 内核（8100）客户端。
 *
 * <p>调用约定：带 `X-Agent-Key` 内网共享密钥 + `X-Claim`（把 Java 已验签的 claim 原样透传）。
 * Python 侧会**再校验一次**在住/越权/角色——两层都校验，防内网直连绕过边界。</p>
 *
 * <p>失败如实上抛：Python 返回 4xx/5xx 时把它翻译成同义状态码，不吞掉、不降级成假数据。</p>
 */
@Component
public class AgentClient {

    private static final ObjectMapper JSON = new ObjectMapper();

    private final RestTemplate rest;
    private final String baseUrl;
    private final String key;

    public AgentClient(RestTemplateBuilder builder,
                       @Value("${agent.base-url}") String baseUrl,
                       @Value("${agent.key}") String key) {
        this.rest = builder
                .setConnectTimeout(Duration.ofSeconds(3))
                .setReadTimeout(Duration.ofSeconds(20))
                .build();
        this.baseUrl = baseUrl.endsWith("/") ? baseUrl.substring(0, baseUrl.length() - 1) : baseUrl;
        this.key = key;
    }

    public Map<String, Object> get(String path, Map<String, Object> claims) {
        return call(HttpMethod.GET, path, claims, null);
    }

    public Map<String, Object> post(String path, Map<String, Object> claims, Map<String, Object> body) {
        return call(HttpMethod.POST, path, claims, body);
    }

    @SuppressWarnings("unchecked")
    private Map<String, Object> call(HttpMethod method, String path,
                                     Map<String, Object> claims, Map<String, Object> body) {
        HttpHeaders headers = new HttpHeaders();
        headers.setContentType(MediaType.APPLICATION_JSON);
        headers.set("X-Agent-Key", key);
        headers.set("X-Claim", encodeClaim(claims));
        HttpEntity<Object> entity = new HttpEntity<>(body == null ? new LinkedHashMap<>() : body, headers);
        try {
            ResponseEntity<Map> resp = rest.exchange(baseUrl + path, method, entity, Map.class);
            return resp.getBody() == null ? new LinkedHashMap<>() : resp.getBody();
        } catch (HttpStatusCodeException e) {
            int status = e.getStatusCode().value();
            throw new AgentException(status, "Python Agent 拒绝（HTTP " + status + "）："
                    + shorten(e.getResponseBodyAsString()));
        } catch (org.springframework.web.client.ResourceAccessException e) {
            throw new AgentException(503, "连不上 Python Agent（8100）："
                    + e.getMessage() + "；请先启动 python agent_server.py");
        }
    }

    private static String encodeClaim(Map<String, Object> claims) {
        try {
            byte[] raw = JSON.writeValueAsBytes(claims);
            return Base64.getUrlEncoder().withoutPadding().encodeToString(raw);
        } catch (Exception e) {
            throw new IllegalStateException("claim 序列化失败: " + e.getMessage(), e);
        }
    }

    private static String shorten(String s) {
        if (s == null) {
            return "";
        }
        String t = s.replaceAll("\\s+", " ").trim();
        return t.length() > 300 ? t.substring(0, 300) + "…" : t;
    }

    /** 下游拒绝/不可用；status 直接作为本服务返回码。 */
    public static class AgentException extends RuntimeException {
        public final int status;

        public AgentException(int status, String message) {
            super(message);
            this.status = status;
        }
    }
}
