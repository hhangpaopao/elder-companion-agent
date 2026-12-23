package com.elder.store;

import java.util.List;
import java.util.Map;

/**
 * 报告存取（J-01）：把「报告放哪」这件事从 {@link Store} 里摘出来。
 *
 * <p><b>为什么抽接口</b>：本机/演示环境没有数据库时要能启动，且不能假装有库。
 * 两条实现各自如实回答 {@link #backend()}，页面横幅按它标注；连库失败走
 * {@link #degradeReason()}，由 health 显示真实原因，不静默降级。</p>
 *
 * <p><b>写入方唯一</b>：report / report_audit 只有 Java 写，Python 只出内容不改状态。</p>
 */
public interface ReportRepository {

    /** 当前实际用的后端：memory / mysql。页面与 health 按它标注，不夸大。 */
    String backend();

    /** 后端降级原因；正常时返回空串。非空时调用方必须把原因显示出来。 */
    String degradeReason();

    /** 按老人取报告，按创建时间倒序；audit 已填充。 */
    List<Store.Report> reportsOf(String elderId);

    /** 按 id 取；不存在抛 {@code NoSuchElementException}（与 Store 原行为一致）。 */
    Store.Report require(String reportId);

    /** 新增草稿，连同其已有的审计条目一起落库。 */
    void add(Store.Report report);

    /**
     * 状态变更 + 审计追加（同一事务：要么都成功，要么都不生效）。
     * 传 audit 是因为审计内容和状态是同一件事的两面，分两次写会出现「状态变了但没留痕」。
     */
    void saveTransition(Store.Report report, Map<String, Object> audit);
}
