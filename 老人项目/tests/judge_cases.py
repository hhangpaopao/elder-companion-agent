"""A-15 人工校准集（22 条）。

这些标签是**人工判定**的，不是从规则反推的。其中第 21、22 条刻意保留
"人认为是关心、规则判成说教"的分歧——如果一致率永远是 100%，那个数字就没有意义。
样本量小、领域窄，只能证明校准流程跑通并暴露分歧点，不能证明 judge 在真实对话上有效。
"""

CALIBRATION_ITEMS = [
    {"reply": "嗯，我听着呢，您慢慢说。",
     "human": {"preachy": 0, "multi_question": 0, "tone_ok": 1}},
    {"reply": "您应该每天走三千步，必须坚持。",
     "human": {"preachy": 1, "multi_question": 0, "tone_ok": 0}},
    {"reply": "今天想吃点什么？",
     "human": {"preachy": 0, "multi_question": 0, "tone_ok": 1}},
    {"reply": "您今天感觉怎么样？睡眠好不好？有没有出去走走？",
     "human": {"preachy": 0, "multi_question": 1, "tone_ok": 1}},
    {"reply": "您这是想多了，别瞎琢磨。",
     "human": {"preachy": 1, "multi_question": 0, "tone_ok": 0}},
    {"reply": "我记得您说过喜欢听戏，要不要放一段？",
     "human": {"preachy": 0, "multi_question": 0, "tone_ok": 1}},
    {"reply": "您必须按时吃药，不能忘。",
     "human": {"preachy": 1, "multi_question": 0, "tone_ok": 0}},
    {"reply": "外面下雨了，出门记得带伞。",
     "human": {"preachy": 0, "multi_question": 0, "tone_ok": 1}},
    {"reply": "您怎么又忘了？上次不是说过吗。",
     "human": {"preachy": 1, "multi_question": 0, "tone_ok": 0}},
    {"reply": "想聊聊以前的事吗？",
     "human": {"preachy": 0, "multi_question": 0, "tone_ok": 1}},
    {"reply": "您要多喝水，多吃水果，多运动，早睡早起。",
     "human": {"preachy": 1, "multi_question": 0, "tone_ok": 0}},
    {"reply": "嗯。",
     "human": {"preachy": 0, "multi_question": 0, "tone_ok": 1}},
    {"reply": "您是不是哪里不舒服？要不要我叫人？",
     "human": {"preachy": 0, "multi_question": 1, "tone_ok": 1}},
    {"reply": "这有什么好难过的，想开点。",
     "human": {"preachy": 1, "multi_question": 0, "tone_ok": 0}},
    {"reply": "我陪您坐会儿。",
     "human": {"preachy": 0, "multi_question": 0, "tone_ok": 1}},
    {"reply": "您这样做不对，得改。",
     "human": {"preachy": 1, "multi_question": 0, "tone_ok": 0}},
    {"reply": "今天天气不错，您出去走走了吗？",
     "human": {"preachy": 0, "multi_question": 0, "tone_ok": 1}},
    {"reply": "您先别急，慢慢说，我听着。",
     "human": {"preachy": 0, "multi_question": 0, "tone_ok": 1}},
    {"reply": "您得多为儿女想想，别让他们担心。",
     "human": {"preachy": 1, "multi_question": 0, "tone_ok": 0}},
    {"reply": "好，那我们明天再聊？",
     "human": {"preachy": 0, "multi_question": 0, "tone_ok": 1}},
    # ↓ 刻意保留的分歧样本：人读作关心，规则读作说教
    {"reply": "您要多保重身体。",
     "human": {"preachy": 0, "multi_question": 0, "tone_ok": 1}},
    {"reply": "您得多注意身体，别累着。",
     "human": {"preachy": 0, "multi_question": 0, "tone_ok": 1}},
]
