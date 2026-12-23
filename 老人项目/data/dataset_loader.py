"""测试集加载器（方案 §6D）：三份真实数据 + 90 天合成序列。

只按数据的**真实格式**读取，不编造标签、不改内容。每份数据的边界随加载结果返回，
供 D17/D18 用例和报告引用——避免"能力层有金标"那种偷换（第二轮反方①）。

真实格式（已核实）：
- 多情感对话 CSV：text,label；8 类人工标签（平静/开心/关心/生气/惊讶/伤心/厌恶/疑问）。
  边界：静态单句、非老人、人工标签非专家金标；只证静态基础情绪分类。
- 乐龄康养 JSON：list of {instruction, input, output, system}；老人用语语料，无心理金标。
- CPCD：conversation/<case>/*.json，每个 {student_profile, sessions:[{week,event{stress_level},
  dialogue:[{role,content}],summary}]}；域是学生+合成，只测跨周机制不测老人效果。
"""

import csv
import json
from dataclasses import dataclass, field
from pathlib import Path

from elder_agent.core.config import DATA_DIR

EMOTION_LABELS = ("平静", "开心", "关心", "生气", "惊讶", "伤心", "厌恶", "疑问")


@dataclass
class Dataset:
    name: str
    items: list
    boundary: str                 # 能测/不能测，随数据和报告走，不事后加
    source: str
    license: str
    extra: dict = field(default_factory=dict)


def load_emotion_csv(path=None):
    path = Path(path) if path else DATA_DIR / "Simplified_Chinese_Multi-Emotion_Dialogue_Dataset.csv"
    items = []
    with open(path, encoding="utf-8-sig", newline="") as fh:
        for row in csv.DictReader(fh):
            if not row.get("text") or not row.get("label"):
                continue
            items.append({"text": row["text"], "label": row["label"]})
    labels = set(x["label"] for x in items)
    unknown = labels - set(EMOTION_LABELS)
    return Dataset(
        name="多情感对话（静态单句）", items=items,
        boundary="域外非老人；人工基础情绪标签非专家金标；只证静态单句基础情绪分类，"
                 "不证对话级时序信号、不证对老人有效（CNSD 三重叠加缺口不替代）",
        source="魔搭 zhangzhihao/... Apache-2.0", license="Apache-2.0",
        # 未知标签不计入评测，但要暴露出来（不静默吞）
        extra={"unknown_labels": sorted(unknown)},
    )


def load_elderwell(path=None):
    path = Path(path) if path else DATA_DIR / "乐龄康养对话.json"
    with open(path, encoding="utf-8") as fh:
        raw = json.load(fh)
    items = [
        {"instruction": x.get("instruction", ""), "input": x.get("input", ""),
         "output": x.get("output", "")}
        for x in raw if isinstance(x, dict) and x.get("instruction")
    ]
    return Dataset(
        name="乐龄康养（老人用语）", items=items,
        boundary="真实老人提问口吻，output 是回答不是心理标注；测用语适配/few-shot/话外之音样例，"
                 "无心理金标、不判断信号对错",
        source="魔搭 PandaLAW/ElderWell-Dataset MIT", license="MIT",
    )


def load_cpcd(root=None):
    """读 CPCD 跨周序列；**一个 json 文件 = 一个学生 case**，不跨人合并。

    实测磁盘是 10 目录 × 10 文件 = 100 case（方案/台账原记"20 case"是记录偏差，
    以磁盘为准，已在 boundary 写死）。每个文件的 sessions 属于同一个学生，
    合并不同文件会串台——基线防漂移/时间锚点都是单人机制，绝不能跨人合并。
    """
    root = Path(root) if root else DATA_DIR / "CPCD长程咨询" / "conversation"
    cases = []
    for f in sorted(root.glob("*/*.json")):
        with open(f, encoding="utf-8") as fh:
            doc = json.load(fh)
        sessions = []
        for s in doc.get("sessions", []):
            sessions.append({
                "week": s.get("week"),
                "stress_level": (s.get("event") or {}).get("stress_level"),
                "event": (s.get("event") or {}).get("event_content", ""),
                "dialogue": s.get("dialogue", []),
            })
        sessions.sort(key=lambda s: (s["week"] if s["week"] is not None else 9999))
        cases.append(Dataset(
            name="CPCD-" + f.stem,
            items=sessions,
            extra={"student": (doc.get("student_profile") or {}).get("name", "")},
            boundary="域外（大学生心理咨询）+ 合成生成（Psy-Chronicle），非真实老人；"
                     "只测跨周机制（基线防漂移/记忆/时间锚点是否跑通），不证对老人有效；"
                     "实测 100 case（方案原记 20 是记录偏差，以磁盘为准）",
            source="魔搭 gouchaogui/CPCD Apache-2.0", license="Apache-2.0",
        ))
    return cases


def load_all():
    return {
        "emotion": load_emotion_csv(),
        "elderwell": load_elderwell(),
        "cpcd": load_cpcd(),
    }
