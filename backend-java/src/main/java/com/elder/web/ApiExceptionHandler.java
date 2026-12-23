package com.elder.web;

import com.elder.agent.AgentClient;
import com.elder.auth.TokenService;
import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.ExceptionHandler;
import org.springframework.web.bind.annotation.RestControllerAdvice;

import java.util.LinkedHashMap;
import java.util.Map;
import java.util.NoSuchElementException;

/**
 * 统一错误出口：不吞异常，把真实原因和类型回给前端，便于排障与答辩演示。
 * 状态码与 Python 侧保持一致语义：401 身份 / 403 权限 / 404 不存在 / 400 请求错 / 5xx 下游。
 */
@RestControllerAdvice
public class ApiExceptionHandler {

    @ExceptionHandler(TokenService.TokenException.class)
    public ResponseEntity<Map<String, Object>> token(TokenService.TokenException e) {
        return build(401, "TokenError", e.getMessage());
    }

    @ExceptionHandler(SecurityException.class)
    public ResponseEntity<Map<String, Object>> forbidden(SecurityException e) {
        return build(403, "PermissionError", e.getMessage());
    }

    @ExceptionHandler(NoSuchElementException.class)
    public ResponseEntity<Map<String, Object>> notFound(NoSuchElementException e) {
        return build(404, "NotFound", e.getMessage());
    }

    @ExceptionHandler({IllegalArgumentException.class, IllegalStateException.class})
    public ResponseEntity<Map<String, Object>> badRequest(RuntimeException e) {
        return build(400, "BadRequest", e.getMessage());
    }

    @ExceptionHandler(AgentClient.AgentException.class)
    public ResponseEntity<Map<String, Object>> agent(AgentClient.AgentException e) {
        int status = e.status <= 0 ? 502 : e.status;
        return build(status, "AgentError", e.getMessage());
    }

    @ExceptionHandler(Exception.class)
    public ResponseEntity<Map<String, Object>> other(Exception e) {
        return build(500, e.getClass().getSimpleName(), e.getMessage());
    }

    private static ResponseEntity<Map<String, Object>> build(int code, String type, String message) {
        Map<String, Object> body = new LinkedHashMap<>();
        body.put("error", message == null ? type : message);
        body.put("type", type);
        return ResponseEntity.status(code).body(body);
    }
}
