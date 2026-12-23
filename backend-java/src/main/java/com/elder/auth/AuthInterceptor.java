package com.elder.auth;

import org.springframework.stereotype.Component;
import org.springframework.web.servlet.HandlerInterceptor;

import javax.servlet.http.HttpServletRequest;
import javax.servlet.http.HttpServletResponse;
import java.util.Map;

/**
 * 边界鉴权：/api/** 一律要求 Bearer token。
 *
 * <p>白名单只有两个：/api/dev/token（模拟上游网关签发）与 /api/health。
 * 静态页面不拦（页面本身不含数据，数据全靠带 token 的接口取）。</p>
 */
@Component
public class AuthInterceptor implements HandlerInterceptor {

    public static final String CLAIMS_ATTR = "claims";
    private final TokenService tokenService;

    public AuthInterceptor(TokenService tokenService) {
        this.tokenService = tokenService;
    }

    @Override
    public boolean preHandle(HttpServletRequest request, HttpServletResponse response,
                             Object handler) throws Exception {
        String header = request.getHeader("Authorization");
        if (header == null || !header.startsWith("Bearer ")) {
            return reject(response, 401, "缺少 Authorization: Bearer <token>");
        }
        try {
            Map<String, Object> claims = tokenService.verify(header.substring(7).trim());
            request.setAttribute(CLAIMS_ATTR, claims);
            return true;
        } catch (TokenService.TokenException e) {
            return reject(response, 401, e.getMessage());
        }
    }

    private boolean reject(HttpServletResponse response, int code, String message) throws Exception {
        response.setStatus(code);
        response.setContentType("application/json;charset=UTF-8");
        response.getWriter().write("{\"error\":" + quote(message) + ",\"type\":\"TokenError\"}");
        return false;
    }

    private static String quote(String s) {
        return "\"" + s.replace("\\", "\\\\").replace("\"", "\\\"") + "\"";
    }
}
