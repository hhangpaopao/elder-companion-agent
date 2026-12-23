package com.elder.care;

import java.util.Arrays;
import java.util.HashSet;
import java.util.Set;

/**
 * 老人回复 → 关怀任务状态（J-03）。<b>纯函数，不调模型、不碰 IO。</b>
 *
 * <p>为什么用整句精确匹配而不是「包含某词」：之前踩过「我不好」被情绪词表误判为负面
 * 的坑。这里同理——「我不好」里虽有「好」，但整句不是「好」，不能确认任务。
 * 确认吃药这种事，误判比漏判代价大：宁可让核查人手动点，也不自动认错。</p>
 *
 * <p>词表故意收窄到「一句话就能当回答」的短句；长句一律不匹配，交回主对话处理。
 * 规范化只去空白和标点，不做同义词扩展——扩展就该上模型了，那会引入抖动。</p>
 */
public final class ReplyResolver {

    private static final Set<String> CONFIRM = new HashSet<>(Arrays.asList(
            "吃了", "吃了药", "吃过", "吃过了", "好", "好的", "嗯", "嗯嗯",
            "知道了", "收到", "已吃"));
    private static final Set<String> SNOOZE = new HashSet<>(Arrays.asList(
            "等会儿", "等一下", "待会儿", "待会", "晚点", "稍后", "过会儿", "回头说"));

    private ReplyResolver() {}

    /** @return {@code confirmed} / {@code snoozed}，不匹配返回空串。 */
    public static String resolve(String text) {
        String n = normalize(text);
        if (n.isEmpty()) {
            return "";
        }
        if (CONFIRM.contains(n)) {
            return "confirmed";
        }
        if (SNOOZE.contains(n)) {
            return "snoozed";
        }
        return "";
    }

    /** 去空白与中英文标点；不改变汉字本身，避免把「好」和「不好」抹成同一个词。 */
    static String normalize(String text) {
        if (text == null) {
            return "";
        }
        StringBuilder b = new StringBuilder();
        for (int i = 0; i < text.length(); i++) {
            char c = text.charAt(i);
            if (Character.isWhitespace(c)) {
                continue;
            }
            if ("，。！？、；：,.!?;:~～…".indexOf(c) >= 0) {
                continue;
            }
            b.append(c);
        }
        return b.toString();
    }
}
