package com.elder.web;

import com.elder.agent.AgentClient;
import com.elder.auth.AuthInterceptor;
import com.elder.auth.TokenService;
import com.elder.care.CareTaskService;
import com.elder.scheduler.ProactiveScheduler;
import com.elder.store.CareTask;
import com.elder.store.CareTaskRepository;
import com.elder.store.Store;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RequestParam;
import org.springframework.web.bind.annotation.RestController;

import javax.servlet.http.HttpServletRequest;
import java.time.LocalDateTime;
import java.time.format.DateTimeFormatter;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.UUID;
import java.util.List;
import java.util.Map;

/**
 * 三页面的业务接口（Java 侧）：身份、档案、在住状态、报告状态机在这里；
 * 对话/信号/日报/报告内容向 Python 内核要。
 *
 * <p>权限顺序固定：先看 role 是否允许，再看老人是否在住，最后才调下游——
 * 不把越权请求转发给 Agent（少一次无效调用，也不让越权信息进内核）。</p>
 */
@RestController
@RequestMapping("/api")
public class ApiController {

    private static final Logger log = LoggerFactory.getLogger(ApiController.class);
    private static final DateTimeFormatter TS = DateTimeFormatter.ofPattern("yyyy-MM-dd'T'HH:mm:ss");

    private final TokenService tokens;
    private final Store store;
    private final AgentClient agent;
    private final CareTaskRepository careTasks;
    private final CareTaskService careService;
    private final ProactiveScheduler proactive;
    private final String agentBaseUrl;

    public ApiController(TokenService tokens, Store store, AgentClient agent,
                         CareTaskRepository careTasks, CareTaskService careService,
                         ProactiveScheduler proactive,
                         @Value("${agent.base-url}") String agentBaseUrl) {
        this.tokens = tokens;
        this.store = store;
        this.agent = agent;
        this.careTasks = careTasks;
        this.careService = careService;
        this.proactive = proactive;
        this.agentBaseUrl = agentBaseUrl;
    }

    // ---------- 身份 ----------

    @GetMapping("/health")
    public Map<String, Object> health() {
        Map<String, Object> m = new LinkedHashMap<>();
        m.put("ok", true);
        m.put("service", "java-business");
        m.put("elders", store.elders().size());
        // 显示真实配置值：调试时把 AGENT_URL 指到 18100，health 若写死 8100 会误导排障
        m.put("agent", agentBaseUrl);
        // 报告存哪必须如实说：memory = 重启即丢，mysql = 真落库
        m.put("storage", store.storageBackend());
        String degrade = store.storageDegradeReason();
        if (!degrade.isEmpty()) {
            m.put("storage_note", degrade);   // 配了库但连不上，原因要给出来
        }
        m.put("care_tasks", careTasks.backend());
        return m;
    }

    /** 模拟上游网关签发 token（真实环境由机构网关签发，本端点仅演示）。 */
    @PostMapping("/dev/token")
    public Map<String, Object> devToken(@RequestBody(required = false) Map<String, Object> body) {
        String role = str(body == null ? null : body.get("role"), "");
        if (!"elder".equals(role) && !"reviewer".equals(role) && !"family".equals(role)) {
            throw new IllegalArgumentException("role 只能是 elder / reviewer / family");
        }
        Map<String, Object> claims = new LinkedHashMap<>();
        if ("elder".equals(role)) {
            String elderId = str(body.get("elder_id"), "E001");
            Store.Elder elder = store.elder(elderId)
                    .orElseThrow(() -> new java.util.NoSuchElementException("老人不存在：" + elderId));
            claims.put("elder_id", elder.id);
            claims.put("role", "elder");
            claims.put("checkin_status", elder.checkinStatus);
        } else {
            claims.put("elder_id", "reviewer".equals(role) ? "R001" : "F001");
            claims.put("role", role);
            claims.put("checkin_status", "在住");
        }
        claims.put("exp", System.currentTimeMillis() / 1000 + 8 * 3600);
        Map<String, Object> out = new LinkedHashMap<>();
        out.put("token", tokens.sign(claims));
        out.put("claims", claims);
        return out;
    }

    @GetMapping("/me")
    public Map<String, Object> me(HttpServletRequest req) {
        Map<String, Object> claims = claims(req);
        Map<String, Object> out = new LinkedHashMap<>(claims);
        String elderId = str(claims.get("elder_id"), "");
        out.put("in_residence", store.elder(elderId).map(Store.Elder::inResidence).orElse(false));
        return out;
    }

    @GetMapping("/elders")
    public Map<String, Object> elders() {
        List<Map<String, Object>> list = new ArrayList<>();
        for (Store.Elder e : store.elders()) {
            list.add(e.brief());
        }
        Map<String, Object> out = new LinkedHashMap<>();
        out.put("elders", list);
        return out;
    }

    // ---------- 老人页 ----------

    @GetMapping("/elder/page")
    public Map<String, Object> elderPage(HttpServletRequest req,
                                         @RequestParam(value = "elder_id", required = false) String elderId) {
        Map<String, Object> claims = claims(req);
        String target = elderId == null ? str(claims.get("elder_id"), "") : elderId;
        requireElderSelf(claims, target);
        requireInResidence(target);
        Map<String, Object> py = agent.get("/agent/messages?elder_id=" + target, claims);
        Map<String, Object> out = new LinkedHashMap<>(py);
        store.elder(target).ifPresent(e -> {
            out.put("name", e.name);
            out.put("checkin_status", e.checkinStatus);
        });
        return out;
    }

    @PostMapping("/elder/message")
    public Map<String, Object> elderMessage(HttpServletRequest req,
                                            @RequestBody Map<String, Object> body) {
        Map<String, Object> claims = claims(req);
        String target = str(claims.get("elder_id"), "");
        requireElderSelf(claims, target);
        requireInResidence(target);
        String text = str(body.get("text"), "").trim();
        if (text.isEmpty()) {
            throw new IllegalArgumentException("消息为空");
        }
        Map<String, Object> payload = new LinkedHashMap<>();
        payload.put("text", text);
        // 每轮一个唯一 session_id：Python 用它做 checkpoint 幂等键，
        // 两侧日志/event/turn 也用它串起来（grep 一次拿到整条链路）。
        // 白名单字符：sess- + elder_id + 12 位十六进制，与 Python 侧同格式。
        String sessionId = "sess-" + target + "-" + UUID.randomUUID().toString().replace("-", "").substring(0, 12);
        payload.put("session_id", sessionId);

        // 跨服务串联的 Java 半边：以前 id 只进 payload，Java 日志里搜不到，
        // 出错只能靠 Python 单侧追。只记 ID/步骤/耗时/失败类型，不记对话原文。
        long t0 = System.nanoTime();
        log.info("[chat] session={} elder={} step=call.start", sessionId, target);
        Map<String, Object> out;
        try {
            out = new LinkedHashMap<>(agent.post("/agent/chat", claims, payload));
        } catch (RuntimeException e) {
            log.warn("[chat] session={} elder={} step=call.fail elapsed_ms={} error={}",
                    sessionId, target, (System.nanoTime() - t0) / 1_000_000L, e.getClass().getSimpleName());
            throw e;
        }
        log.info("[chat] session={} elder={} step=call.done elapsed_ms={}",
                sessionId, target, (System.nanoTime() - t0) / 1_000_000L);

        // J-03：对话成功后再判定是否回应了关怀任务。「吃了/嗯」是确认，「等会儿」是延后。
        // 顺序很重要：先让主对话走完，确认只是副作用——它失败（如库写不进）不能让老人发不出话。
        // 保守口径：拿不准就不确认，让核查人后台手动点，也不自动替老人做承诺。
        try {
            Map<String, Object> resolved = careService.onElderReply(target, text, now());
            if (resolved != null) {
                out.put("care_task", resolved);   // 给页面回执，让老人知道提醒被记下了
            }
        } catch (Exception e) {
            // 侧链条失败不冒泡：主对话已经成功，这时候抛错会让页面显示「发送失败」而重发
            log.warn("[care] session={} elder={} step=reply.resolve.fail error={}",
                    sessionId, target, e.getClass().getSimpleName());
        }
        return out;
    }

    // ---------- 后台页（核查人） ----------

    @GetMapping("/reviewer/dashboard")
    public Map<String, Object> dashboard(HttpServletRequest req,
                                         @RequestParam("elder_id") String elderId,
                                         @RequestParam(value = "date", required = false) String date) {
        Map<String, Object> claims = claims(req);
        requireRole(claims, "reviewer");
        String q = "/agent/dashboard?elder_id=" + elderId
                + (date == null || date.isEmpty() ? "" : "&date=" + date);
        Map<String, Object> out = new LinkedHashMap<>(agent.get(q, claims));
        List<Map<String, Object>> reports = new ArrayList<>();
        for (Store.Report r : store.reportsOf(elderId)) {
            reports.add(r.toMap());
        }
        out.put("reports", reports);
        store.elder(elderId).ifPresent(e -> out.put("elder", e.brief()));
        return out;
    }

    @PostMapping("/reviewer/signal")
    public Map<String, Object> confirmSignal(HttpServletRequest req,
                                             @RequestBody Map<String, Object> body) {
        Map<String, Object> claims = claims(req);
        requireRole(claims, "reviewer");
        Map<String, Object> payload = new LinkedHashMap<>();
        payload.put("signal_id", str(body.get("signal_id"), ""));
        payload.put("confirmed", Boolean.TRUE.equals(body.get("confirmed")));
        return agent.post("/agent/signal/confirm", claims, payload);
    }

    @PostMapping("/reviewer/report/draft")
    public Map<String, Object> draft(HttpServletRequest req,
                                     @RequestBody Map<String, Object> body) {
        Map<String, Object> claims = claims(req);
        requireRole(claims, "reviewer");
        String elderId = str(body.get("elder_id"), "");
        Map<String, Object> payload = new LinkedHashMap<>();
        payload.put("elder_id", elderId);
        Map<String, Object> py = agent.post("/agent/report/draft", claims, payload);
        @SuppressWarnings("unchecked")
        Map<String, Object> content = (Map<String, Object>) py.get("report");

        Store.Report r = new Store.Report(
                "R-" + elderId + "-" + Long.toString(System.currentTimeMillis(), 36),
                elderId, str(content.get("period"), ""));
        r.layers = castMap(content.get("layers"));
        r.confirmedCount = intOf(content.get("confirmed_count"));
        r.audit.add(Store.audit("draft", "agent", now(), ""));

        store.addReport(r);
        Map<String, Object> out = new LinkedHashMap<>();
        out.put("status", "ok");
        out.put("report", r.toMap());
        return out;
    }

    @PostMapping("/reviewer/report/submit")
    public Map<String, Object> submit(HttpServletRequest req, @RequestBody Map<String, Object> body) {
        Map<String, Object> claims = claims(req);
        requireRole(claims, "reviewer");
        Store.Report r = store.requireReport(str(body.get("report_id"), ""));
        return wrap(store.submit(r, str(claims.get("elder_id"), "reviewer"), now()));
    }

    @PostMapping("/reviewer/report/approve")
    public Map<String, Object> approve(HttpServletRequest req, @RequestBody Map<String, Object> body) {
        Map<String, Object> claims = claims(req);
        requireRole(claims, "reviewer");
        Store.Report r = store.requireReport(str(body.get("report_id"), ""));
        return wrap(store.approve(r, str(claims.get("elder_id"), "reviewer"),
                now(), str(body.get("note"), "")));
    }

    @PostMapping("/reviewer/report/reject")
    public Map<String, Object> reject(HttpServletRequest req, @RequestBody Map<String, Object> body) {
        Map<String, Object> claims = claims(req);
        requireRole(claims, "reviewer");
        Store.Report r = store.requireReport(str(body.get("report_id"), ""));
        return wrap(store.reject(r, str(claims.get("elder_id"), "reviewer"),
                now(), str(body.get("note"), "")));
    }

    @PostMapping("/reviewer/alert/resolve")
    public Map<String, Object> resolveAlert(HttpServletRequest req,
                                            @RequestBody Map<String, Object> body) {
        Map<String, Object> claims = claims(req);
        requireRole(claims, "reviewer");
        Map<String, Object> payload = new LinkedHashMap<>();
        payload.put("alert_id", str(body.get("alert_id"), ""));
        payload.put("status", str(body.get("status"), "resolved"));
        return agent.post("/agent/alerts/resolve", claims, payload);
    }

    /**
     * 关怀任务列表（J-02 投递记录）。J-05 的「任务列表」面板直接用它。
     *
     * <p>只读：状态推进由调度器/确认链路做，页面不该能改任务状态。</p>
     */
    @GetMapping("/reviewer/care-tasks")
    public Map<String, Object> careTasks(HttpServletRequest req,
                                         @RequestParam("elder_id") String elderId,
                                         @RequestParam(value = "limit", defaultValue = "20") int limit) {
        Map<String, Object> claims = claims(req);
        requireRole(claims, "reviewer");
        int capped = Math.max(1, Math.min(limit, 100));   // 别让一次查询把整张表拉出来
        List<Map<String, Object>> list = new ArrayList<>();
        for (CareTask t : careTasks.recent(elderId, capped)) {
            list.add(t.toMap());
        }
        Map<String, Object> out = new LinkedHashMap<>();
        out.put("elder_id", elderId);
        out.put("tasks", list);
        out.put("storage", careTasks.backend());
        return out;
    }

    /** 关怀任务状态计数（J-03）。只数已取回的 limit 条，不做跨表推测。 */
    @GetMapping("/reviewer/care-summary")
    public Map<String, Object> careSummary(HttpServletRequest req,
                                           @RequestParam("elder_id") String elderId) {
        Map<String, Object> claims = claims(req);
        requireRole(claims, "reviewer");
        return careService.summary(elderId, 100);
    }

    /**
     * 核查人手动推进关怀任务（J-03）：confirmed / snoozed / missed。
     *
     * <p>只能从 delivered 转，CAS 保证重复点击不改第二条记录——第二次会收到明确错误，
     * 而不是「又成功一次」的假象。</p>
     */
    @PostMapping("/reviewer/care-task/resolve")
    public Map<String, Object> resolveCareTask(HttpServletRequest req,
                                               @RequestBody Map<String, Object> body) {
        Map<String, Object> claims = claims(req);
        requireRole(claims, "reviewer");
        Map<String, Object> out = new LinkedHashMap<>();
        out.put("status", "ok");
        out.put("care_task", careService.manualResolve(
                str(body.get("task_id"), ""), str(body.get("status"), ""), now()));
        return out;
    }

    /**
     * 手动触发一次主动关怀（测试用）：复用调度器同一条 plan→投递→记任务链路。
     * 传 now 可绕过 8:00-20:00 窗口，方便凌晨演示；force=true 时再跳过间隔/每日上限/安静期，
     * 让核查人能连着点几次测投递与状态机（Python 侧记为 proactive.test，不占真实额度）。
     */
    @PostMapping("/reviewer/care-task/trigger")
    public Map<String, Object> triggerCareTask(HttpServletRequest req,
                                               @RequestBody(required = false) Map<String, Object> body) {
        Map<String, Object> claims = claims(req);
        requireRole(claims, "reviewer");
        String elderId = str(body == null ? null : body.get("elder_id"), "");
        String now = str(body == null ? null : body.get("now"), "");
        boolean force = Boolean.TRUE.equals(body == null ? null : body.get("force"));
        Map<String, Object> result = proactive.triggerOnce(elderId, now, force);
        log.info("[care-trigger] elder={} now={} force={} outcome={}",
                elderId, now, force, result.get("outcome"));
        return result;
    }

    // ---------- 观测与记忆面板（J-05：只读透传 Python） ----------

    /**
     * 观测健康（A-07 数据）。Java 不重算：配对核查的真相在 Python 的 event 表，
     * 这里只是带 reviewer 鉴权透传，页面拿到什么就显示什么。
     */
    @GetMapping("/reviewer/audit/pairing")
    public Map<String, Object> auditPairing(HttpServletRequest req,
                                            @RequestParam(value = "elder_id", required = false) String elderId,
                                            @RequestParam(value = "date", required = false) String date) {
        Map<String, Object> claims = claims(req);
        requireRole(claims, "reviewer");
        StringBuilder q = new StringBuilder("/agent/audit/pairing?");
        if (date != null && !date.isEmpty()) {
            q.append("date=").append(url(date)).append('&');
        }
        if (elderId != null && !elderId.isEmpty()) {
            q.append("elder_id=").append(url(elderId));
        }
        return agent.get(q.toString(), claims);
    }

    /** 记忆候选队列（A-11）。status 默认 pending，避免把已确认的一起拉出来。 */
    @GetMapping("/reviewer/memory/candidates")
    public Map<String, Object> memoryCandidates(HttpServletRequest req,
                                                @RequestParam("elder_id") String elderId,
                                                @RequestParam(value = "status", defaultValue = "pending") String status) {
        Map<String, Object> claims = claims(req);
        requireRole(claims, "reviewer");
        return agent.get("/agent/memory/candidates?elder_id=" + url(elderId)
                + "&status=" + url(status), claims);
    }

    /** 候选确认动作沿用 Python 已有的接口，Java 不重复实现状态机。 */
    @PostMapping("/reviewer/memory/candidate/confirm")
    public Map<String, Object> confirmCandidate(HttpServletRequest req,
                                                @RequestBody Map<String, Object> body) {
        Map<String, Object> claims = claims(req);
        requireRole(claims, "reviewer");
        Map<String, Object> payload = new LinkedHashMap<>();
        payload.put("candidate_id", str(body.get("candidate_id"), ""));
        payload.put("confirmed", Boolean.TRUE.equals(body.get("confirmed")));
        return agent.post("/agent/memory/candidate/confirm", claims, payload);
    }

    // ---------- 陪伴质量人工评测（人工 rubric，非自动指标；Java 只转发，不重复实现） ----------

    @GetMapping("/reviewer/quality/cases")
    public Map<String, Object> qualityCases(HttpServletRequest req,
                                            @RequestParam(value = "elder_id", required = false) String elderId,
                                            @RequestParam(value = "extract", required = false) String extract,
                                            @RequestParam(value = "limit", required = false) String limit) {
        Map<String, Object> claims = claims(req);
        requireRole(claims, "reviewer");
        StringBuilder q = new StringBuilder("/agent/quality/cases?");
        if (elderId != null && !elderId.isEmpty()) {
            q.append("elder_id=").append(url(elderId)).append('&');
        }
        if (extract != null && !extract.isEmpty()) {
            q.append("extract=").append(url(extract)).append('&');
        }
        if (limit != null && !limit.isEmpty()) {
            q.append("limit=").append(url(limit));
        }
        return agent.get(q.toString(), claims);
    }

    @PostMapping("/reviewer/quality/submit")
    public Map<String, Object> qualitySubmit(HttpServletRequest req,
                                             @RequestBody Map<String, Object> body) {
        Map<String, Object> claims = claims(req);
        requireRole(claims, "reviewer");
        Map<String, Object> payload = new LinkedHashMap<>();
        payload.put("sample_id", str(body.get("sample_id"), ""));
        payload.put("rater", str(body.get("rater"), ""));
        Object scores = body.get("scores");
        payload.put("scores", scores instanceof Map ? scores : new LinkedHashMap<String, Object>());
        payload.put("comment", str(body.get("comment"), ""));
        payload.put("prompt_version", str(body.get("prompt_version"), ""));
        return agent.post("/agent/quality/submit", claims, payload);
    }

    @GetMapping("/reviewer/quality/summary")
    public Map<String, Object> qualitySummary(HttpServletRequest req,
                                              @RequestParam(value = "elder_id", required = false) String elderId) {
        Map<String, Object> claims = claims(req);
        requireRole(claims, "reviewer");
        String path = (elderId != null && !elderId.isEmpty())
                ? "/agent/quality/summary?elder_id=" + url(elderId)
                : "/agent/quality/summary";
        return agent.get(path, claims);
    }

    @GetMapping("/reviewer/quality/report")
    public Map<String, Object> qualityReport(HttpServletRequest req,
                                             @RequestParam(value = "elder_id", required = false) String elderId) {
        Map<String, Object> claims = claims(req);
        requireRole(claims, "reviewer");
        String path = (elderId != null && !elderId.isEmpty())
                ? "/agent/quality/report?elder_id=" + url(elderId)
                : "/agent/quality/report";
        return agent.get(path, claims);
    }

    // ---------- 家属页 ----------

    @GetMapping("/family/page")
    public Map<String, Object> familyPage(HttpServletRequest req,
                                          @RequestParam("elder_id") String elderId) {
        Map<String, Object> claims = claims(req);
        requireRole(claims, "family");
        Map<String, Object> out = new LinkedHashMap<>();
        store.elder(elderId).ifPresent(e -> out.put("elder", e.brief()));
        List<Map<String, Object>> published = new ArrayList<>();
        for (Store.Report r : store.reportsOf(elderId)) {
            if ("published".equals(r.status)) {
                published.add(familyReport(r));
            }
        }
        if (published.isEmpty()) {
            out.put("status", "generating");
            out.put("reason", "报告尚未审核发布（不是无数据）");
        } else {
            out.put("status", "ok");
            out.put("reports", published);
        }
        return out;
    }

    /** 家属视图：只给已发布内容，**剔除锚点与逐字原文**（§2 家属权限）。 */
    private Map<String, Object> familyReport(Store.Report r) {
        Map<String, Object> view = new LinkedHashMap<>();
        view.put("report_id", r.id);
        view.put("period", r.period);
        view.put("published_at", r.publishedAt);
        Map<String, Object> layers = new LinkedHashMap<>();
        List<String> facts = new ArrayList<>();
        Object rawFacts = r.layers.get("事实层");
        if (rawFacts instanceof List) {
            for (Object item : (List<?>) rawFacts) {
                if (item instanceof Map) {
                    Object content = ((Map<?, ?>) item).get("content");
                    if (content != null) {
                        facts.add(String.valueOf(content));   // 只留内容，anchor 不出去
                    }
                }
            }
        }
        layers.put("事实层", facts);
        layers.put("观察层", r.layers.getOrDefault("观察层", new ArrayList<>()));
        layers.put("候选层", r.layers.getOrDefault("候选层", new ArrayList<>()));
        layers.put("声明层", r.layers.getOrDefault("声明层", new ArrayList<>()));
        view.put("layers", layers);
        return view;
    }

    // ---------- 工具 ----------

    @SuppressWarnings("unchecked")
    private static Map<String, Object> claims(HttpServletRequest req) {
        Object v = req.getAttribute(AuthInterceptor.CLAIMS_ATTR);
        if (!(v instanceof Map)) {
            throw new TokenService.TokenException("缺少身份（拦截器未生效）");
        }
        return (Map<String, Object>) v;
    }

    private static void requireRole(Map<String, Object> claims, String role) {
        if (!role.equals(str(claims.get("role"), ""))) {
            throw new SecurityException("角色无权限：需要 " + role + "，当前 " + claims.get("role"));
        }
    }

    private static void requireElderSelf(Map<String, Object> claims, String target) {
        requireRole(claims, "elder");
        if (!target.equals(str(claims.get("elder_id"), ""))) {
            throw new SecurityException("水平越权：只能访问自己的信息");
        }
    }

    private void requireInResidence(String elderId) {
        Store.Elder e = store.elder(elderId)
                .orElseThrow(() -> new java.util.NoSuchElementException("老人不存在：" + elderId));
        if (!e.inResidence()) {
            throw new SecurityException("退住或身份过期，对话已停");
        }
    }

    private static Map<String, Object> wrap(Store.Report r) {
        Map<String, Object> out = new LinkedHashMap<>();
        out.put("status", "ok");
        out.put("report", r.toMap());
        return out;
    }

    @SuppressWarnings("unchecked")
    private static Map<String, Object> castMap(Object o) {
        return o instanceof Map ? (Map<String, Object>) o : new LinkedHashMap<>();
    }

    private static int intOf(Object o) {
        return o instanceof Number ? ((Number) o).intValue() : 0;
    }

    private static String str(Object o, String def) {
        return o == null ? def : String.valueOf(o);
    }

    /** 查询参数转义：elder_id / date 来自页面，不能拼进 URL 就完事。 */
    private static String url(String s) {
        return java.net.URLEncoder.encode(s == null ? "" : s, java.nio.charset.StandardCharsets.UTF_8);
    }

    private static String now() {
        return LocalDateTime.now().withNano(0).format(TS);
    }
}
