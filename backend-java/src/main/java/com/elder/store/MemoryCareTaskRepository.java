package com.elder.store;

import java.util.ArrayList;
import java.util.List;

/**
 * 内存实现（无库时）：进程重启即丢。
 *
 * <p>它存在的意义不是「凑一个实现」，而是让无库环境也能把 J-02 的触发与记账逻辑
 * 跑通并断言——有库只是换了存放位置，行为应当一致。</p>
 */
public class MemoryCareTaskRepository implements CareTaskRepository {

    private final List<CareTask> tasks = new ArrayList<>();
    private final String degradeReason;

    public MemoryCareTaskRepository() {
        this("");
    }

    public MemoryCareTaskRepository(String degradeReason) {
        this.degradeReason = degradeReason == null ? "" : degradeReason;
    }

    @Override
    public String backend() {
        return "memory";
    }

    @Override
    public String degradeReason() {
        return degradeReason;
    }

    @Override
    public synchronized void add(CareTask task) {
        tasks.add(task);
    }

    @Override
    public synchronized List<CareTask> recent(String elderId, int limit) {
        List<CareTask> out = new ArrayList<>();
        for (int i = tasks.size() - 1; i >= 0 && out.size() < limit; i--) {
            CareTask t = tasks.get(i);
            if (t.elderId.equals(elderId)) {
                out.add(t);
            }
        }
        return out;
    }

    @Override
    public synchronized CareTask findById(String taskId) {
        for (CareTask t : tasks) {
            if (t.taskId.equals(taskId)) {
                return t;
            }
        }
        return null;
    }

    @Override
    public synchronized CareTask latestDelivered(String elderId) {
        for (int i = tasks.size() - 1; i >= 0; i--) {
            CareTask t = tasks.get(i);
            if (t.elderId.equals(elderId) && "delivered".equals(t.status)) {
                return t;
            }
        }
        return null;
    }

    /** 比较与写入在同一个 synchronized 块里：两个并发确认只有一个能成功。 */
    @Override
    public synchronized boolean transition(String taskId, String from, String to,
                                           String resolvedAt, String newDueAt) {
        CareTask t = findById(taskId);
        if (t == null || !from.equals(t.status)) {
            return false;
        }
        t.status = to;
        t.resolvedAt = resolvedAt == null ? "" : resolvedAt;
        if (newDueAt != null && !newDueAt.isEmpty()) {
            t.dueAt = newDueAt;
        }
        return true;
    }
}
