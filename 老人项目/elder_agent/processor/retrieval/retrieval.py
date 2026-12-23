"""混合检索七步链路（D7–D8，方案 §4）。

七步（每步可断言，顺序与方案一致）：
  1 权限前置    allowed_elder_ids 下推到两路查询（不允许空范围放行全库）
  2 两路召回    ES BM25 + Qdrant（向量来自 embedding:8081）；任一路挂了另一路仍可出
  3 RRF 融合    纯代码 score=Σ1/(k+rank)，绕开 BM25/余弦尺度不同，可复算
  4 权限复核    融合后再按 elder_id 校验一次（双保险）
  5 rerank      可插拔、默认关；理由=收益无实测（第二轮反方⑥），不是"记忆少够用"
  6 截断入上下文 按 画像 > 已确认事实 > 近期对话 优先级 + 时间倒序，k 固定
  7 出处闸      无 source_anchor 丢弃（与 A3 一致）

候选 payload 字段约定：memory_id / elder_id / layer / content / source_anchor /
source_time / current——与 models.Memory 同名；真实索引/collection 的 payload
schema 需按真实服务校准（env 给不了），此处不猜字段别名。

边界：本模块只做代码可断言的融合与闸门；检索效果（召回质量）无金标、不主张。
"""

import logging
import warnings
from dataclasses import dataclass, field

from elder_agent.adapters.adapters import AdapterError

log = logging.getLogger("elder_agent.retrieval")

RRF_K = 60                 # 固定，不临时拍
DEFAULT_TOP_K = 5          # 进上下文的条数，固定
DEFAULT_PER_ROUTE = 20     # 每路召回条数（方案 top-20~50 的下限）

# 按需检索触发词：指向"问往事"的粗触发（代码层确定性，不做语义意图分类——无金标）
RECALL_HINTS = (
    "记得", "记不记得", "还记得", "上次", "之前", "以前", "那天", "当时",
    "昨天", "上周", "上个月", "去年", "当初", "早先", "从前",
)

LAYER_PRIORITY = {"profile": 0, "episodic": 1, "working": 2}


@dataclass
class Candidate:
    """一路召回的候选（统一 ES/Qdrant payload 形态）。"""
    memory_id: str
    elder_id: str
    content: str
    layer: str = "episodic"
    source_anchor: str = ""
    source_time: str = ""
    current: bool = True
    origin: str = ""        # 来自哪一路：keyword / vector / both（仅诊断，不参与排序）

    @classmethod
    def from_payload(cls, payload, origin):
        """缺 memory_id/elder_id 的 payload 无法定序也无法权限校验 → 返回 None。"""
        if not isinstance(payload, dict):
            return None
        mid, eid = payload.get("memory_id"), payload.get("elder_id")
        if not mid or not eid:
            return None
        return cls(
            memory_id=str(mid), elder_id=str(eid),
            content=str(payload.get("content", "")),
            layer=str(payload.get("layer", "episodic")),
            source_anchor=str(payload.get("source_anchor", "") or ""),
            source_time=str(payload.get("source_time", "") or ""),
            current=bool(payload.get("current", True)),
            origin=origin,
        )


def rrf_fuse(rankings, k=RRF_K):
    """RRF 名次融合（纯代码、零 API、可复算）。

    rankings: [["id1","id2",...], ["id2","id1",...]]，每路按名次有序（第 0 名 rank=1）。
    返回 [(memory_id, score, [路序号...])，...]，按 score 降序；同分按 id 升序保证确定性。
    """
    scores = {}
    for route_idx, ids in enumerate(rankings):
        seen = set()   # 同一路里重复 id 只计最高名次一次
        for rank, mid in enumerate(ids, start=1):
            if mid in seen:
                continue
            seen.add(mid)
            prev_score, prev_routes = scores.get(mid, (0.0, []))
            scores[mid] = (
                prev_score + 1.0 / (k + rank),
                prev_routes + [route_idx],
            )
    ordered = sorted(scores.items(), key=lambda kv: (-kv[1][0], kv[0]))
    return [(mid, info[0], info[1]) for mid, info in ordered]


def rank_candidates(candidates, top_k=DEFAULT_TOP_K):
    """步6：按 画像 > 已确认事实 > 近期对话 优先级排序后截断。

    "已确认事实"在现有 Memory 字段上用 current=True 近似（不做脑补的语义判定）；
    同优先级内按 source_time（ISO 字符串）倒序，稳定排序保留组内时间顺序。
    """
    by_time_desc = sorted(candidates, key=lambda c: c.source_time, reverse=True)
    return sorted(
        by_time_desc,
        key=lambda c: (LAYER_PRIORITY.get(c.layer, 9), 0 if c.current else 1),
    )[:top_k]


def should_retrieve(text):
    """按需检索触发：问往事才检索，闲聊不检索（方案 §4 Agentic RAG 行）。

    代码层关键词粗触发；不主张语义意图分类的正确性（无金标，效果层不主张）。
    """
    text = text or ""
    return any(hint in text for hint in RECALL_HINTS)


@dataclass
class RetrievalResult:
    candidates: list = field(default_factory=list)   # 最终进上下文的 Candidate
    context_text: str = ""
    steps: list = field(default_factory=list)        # 执行轨迹（诊断用）
    degraded: list = field(default_factory=list)     # 降级路：[(路名, 错误类型, 错误摘要)]
    dropped_no_anchor: int = 0                       # 出处闸丢弃数
    dropped_invalid: int = 0                         # 无 id / 无 elder_id 的废弃 payload 数
    removed_by_recheck: int = 0                      # 权限复核剔除数


class HybridRetriever:
    """七步链路；适配器由外部注入，mock 模式也能跑通（不验证效果）。"""

    def __init__(self, search, vector, embedding, storage=None,
                 reranker=None, enable_rerank=False, rrf_k=RRF_K, top_k=DEFAULT_TOP_K,
                 per_route=DEFAULT_PER_ROUTE):
        self.search = search
        self.vector = vector
        self.embedding = embedding
        self.storage = storage
        self.reranker = reranker
        self.enable_rerank = enable_rerank
        self.rrf_k = rrf_k
        self.top_k = top_k
        self.per_route = per_route

    def retrieve(self, query, allowed_elder_ids):
        result = RetrievalResult()
        # 去重但保序：set 迭代顺序随进程 hash 种子变化，下推参数顺序抖动会破坏可复现性
        allowed_list = list(dict.fromkeys(str(e) for e in (allowed_elder_ids or [])))
        allowed = set(allowed_list)
        if not allowed:
            raise AdapterError("权限前置拒绝：allowed_elder_ids 为空，不放行全库检索")

        # 1 权限前置：范围下推到两路查询（real 适配器转成 ES filter / Qdrant query_filter）
        result.steps.append("scope:%d" % len(allowed))

        # 2 两路召回：任一路挂了另一路仍可出结果；两路都挂则明确失败，不假装有结果
        keyword_payloads, vector_payloads = [], []
        try:
            keyword_payloads = self.search.keyword_search(
                query, top_k=self.per_route, elder_ids=list(allowed_list)
            ) or []
        except Exception as exc:
            result.degraded.append(("keyword", type(exc).__name__, str(exc)[:120]))
        try:
            vec = self.embedding.embed(query)
            vector_payloads = self.vector.vector_search(
                vec, top_k=self.per_route, elder_ids=list(allowed_list)
            ) or []
        except Exception as exc:
            result.degraded.append(("vector", type(exc).__name__, str(exc)[:120]))
        if not keyword_payloads and not vector_payloads:
            raise AdapterError("两路召回均无结果且全部降级：%s" % (
                [(d[0], d[1]) for d in result.degraded]
            ))
        result.steps.append(
            "recall:keyword=%d,vector=%d" % (len(keyword_payloads), len(vector_payloads))
        )

        # 3 RRF 融合：按 memory_id 名次融合，绕开两路尺度不同
        # 无效 payload（缺 memory_id/elder_id）不进 RRF id 列表，否则复核时无法按 id 取回 → KeyError
        by_id, kw_ids, vec_ids = {}, [], []
        for payloads, origin, ids in (
            (keyword_payloads, "keyword", kw_ids),
            (vector_payloads, "vector", vec_ids),
        ):
            for payload in payloads:
                cand = Candidate.from_payload(payload, origin)
                if cand is None:
                    result.dropped_invalid += 1
                    continue
                ids.append(cand.memory_id)
                by_id.setdefault(cand.memory_id, cand)
        fused = rrf_fuse([kw_ids, vec_ids], k=self.rrf_k)
        result.steps.append("rrf:%d" % len(fused))

        # 4 权限复核：融合后再校验一次，防某路过滤漏网；同时把融合名次写回来源诊断
        ordered = []
        for mid, _, routes in fused:
            if by_id[mid].elder_id not in allowed:
                continue
            cand = by_id[mid]
            cand.origin = "+".join(("keyword", "vector")[r] for r in routes)
            ordered.append(cand)
        result.removed_by_recheck = len(fused) - len(ordered)
        result.steps.append("recheck:%d(removed=%d)" % (
            len(ordered), result.removed_by_recheck
        ))
        if not ordered:
            return result   # 复核后全被剔除：空结果，明确不返回越权内容

        # 5 rerank：默认关；收益无实测不默认开（不是"记忆少够用"）
        if self.enable_rerank:
            if self.reranker is None:
                log.warning("rerank 已开启但未提供 reranker，跳过（不阻塞检索）")
            else:
                try:
                    ordered = self.reranker(query, ordered)
                except Exception as exc:
                    log.warning("rerank 失败跳过（不阻塞）：%s: %s" % (type(exc).__name__, exc))
        result.steps.append("rerank:%s" % ("on" if self.enable_rerank else "off"))

        # 6 截断入上下文：优先级排序 + 固定 top-k
        picked = rank_candidates(ordered, top_k=self.top_k)
        result.steps.append("context:%d" % len(picked))

        # 7 出处闸：无锚点丢弃，与 A3 一致
        kept = [c for c in picked if c.source_anchor]
        result.dropped_no_anchor = len(picked) - len(kept)
        result.candidates = kept
        result.context_text = "\n".join(
            "[%s/%s] %s (锚点:%s)" % (c.layer, c.origin, c.content, c.source_anchor)
            for c in kept
        )
        result.steps.append("anchor_gate:%d(dropped=%d)" % (
            len(kept), result.dropped_no_anchor
        ))
        return result
