package com.elder.auth;

import com.fasterxml.jackson.databind.ObjectMapper;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.stereotype.Component;

import javax.crypto.Mac;
import javax.crypto.spec.SecretKeySpec;
import java.nio.charset.StandardCharsets;
import java.util.Base64;
import java.util.LinkedHashMap;
import java.util.Map;

/**
 * 身份 token 的签发与校验（方案 §2.3 身份信任根）。
 *
 * <p>格式与 Python 侧 identity.py 完全一致：base64url(claim JSON) + "." + HMAC-SHA256 hex。
 * 这样 Java 签发的 token 能原样透传给 Python 内核做二次校验（纵深防御）。</p>
 *
 * <p><b>边界</b>：真实环境由机构网关签发，本服务只模拟网关；业务接口一律只从 token 取身份，
 * 不接受 URL/表单里的 role。</p>
 */
@Component
public class TokenService {

    private static final ObjectMapper JSON = new ObjectMapper();
    private final String secret;

    public TokenService(@Value("${auth.secret:}") String secret) {
        this.secret = secret == null ? "" : secret;
    }

    public String sign(Map<String, Object> claims) {
        try {
            byte[] raw = JSON.writeValueAsBytes(claims);
            String payload = Base64.getUrlEncoder().withoutPadding()
                    .encodeToString(raw);
            return payload + "." + hmac(payload);
        } catch (Exception e) {
            throw new IllegalStateException("签发 token 失败: " + e.getMessage(), e);
        }
    }

    @SuppressWarnings("unchecked")
    public Map<String, Object> verify(String token) {
        if (secret.isEmpty()) {
            throw new TokenException("未配置 auth.secret，拒绝所有 token（不裸奔）");
        }
        if (token == null || token.split("\\.", -1).length != 2) {
            throw new TokenException("token 格式非法");
        }
        int dot = token.lastIndexOf('.');
        String payload = token.substring(0, dot);
        String sig = token.substring(dot + 1);
        if (!constantTimeEquals(sig, hmac(payload))) {
            throw new TokenException("token 签名不符（伪造或篡改）");
        }
        try {
            byte[] decoded = Base64.getUrlDecoder().decode(payload);
            Map<String, Object> claims = JSON.readValue(decoded, LinkedHashMap.class);
            Object exp = claims.get("exp");
            if (exp instanceof Number && ((Number) exp).longValue() > 0
                    && System.currentTimeMillis() / 1000 >= ((Number) exp).longValue()) {
                throw new TokenException("token 已过期");
            }
            return claims;
        } catch (TokenException e) {
            throw e;
        } catch (Exception e) {
            throw new TokenException("token claim 解析失败: " + e.getMessage());
        }
    }

    private String hmac(String payload) {
        try {
            Mac mac = Mac.getInstance("HmacSHA256");
            mac.init(new SecretKeySpec(secret.getBytes(StandardCharsets.UTF_8), "HmacSHA256"));
            byte[] out = mac.doFinal(payload.getBytes(StandardCharsets.US_ASCII));
            StringBuilder sb = new StringBuilder(out.length * 2);
            for (byte b : out) {
                sb.append(String.format("%02x", b));
            }
            return sb.toString();
        } catch (Exception e) {
            throw new IllegalStateException("HMAC 计算失败: " + e.getMessage(), e);
        }
    }

    private static boolean constantTimeEquals(String a, String b) {
        if (a == null || b == null || a.length() != b.length()) {
            return false;
        }
        int diff = 0;
        for (int i = 0; i < a.length(); i++) {
            diff |= a.charAt(i) ^ b.charAt(i);
        }
        return diff == 0;
    }

    /** token 伪造/篡改/过期 → 401。 */
    public static class TokenException extends RuntimeException {
        public TokenException(String message) {
            super(message);
        }
    }
}
