package com.elder.store;

import java.util.List;

/**
 * 关怀任务存取（J-02 建，J-03 加状态推进）。
 *
 * <p>存取层只做「记、查、条件改状态」；「什么回复算确认」的业务规则在
 * {@code com.elder.care.ReplyResolver}，不在这里。条件迁移用 CAS，
 * 让并发的两次确认只有一次成功——这是幂等的落点，不靠上层「记得检查」。</p>
 */
public interface CareTaskRepository {

    /** memory / mysql。页面与 health 按它标注。 */
    String backend();

    /** 降级原因；正常为空串。 */
    String degradeReason();

    void add(CareTask task);

    /** 某老人最近的任务，按创建时间倒序。 */
    List<CareTask> recent(String elderId, int limit);

    /** 按 id 取一条；不存在返回 null。 */
    CareTask findById(String taskId);

    /** 最近一条待回应的 delivered 任务；没有返回 null。 */
    CareTask latestDelivered(String elderId);

    /**
     * CAS 状态迁移：仅当当前状态等于 {@code from} 才写。
     *
     * @param newDueAt 非空时同时改写约定时间（snooze 用）；空串表示不动
     * @return true = 本次真的改了；false = 已被别人先改或状态不符
     */
    boolean transition(String taskId, String from, String to,
                       String resolvedAt, String newDueAt);
}
