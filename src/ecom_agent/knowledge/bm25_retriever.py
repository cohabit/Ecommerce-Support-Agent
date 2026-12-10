"""Pure-Python deterministic BM25 + keyword hybrid retriever for policy FAQs."""

from __future__ import annotations

import math
import re
from collections import Counter
from typing import Iterable

from ecom_agent.knowledge.faq_loader import (
    PolicyFaqDocument,
    PolicyFaqHit,
    SearchPolicyFaqOutput,
)

_STOPWORDS = frozenset(
    {
        "的",
        "了",
        "吗",
        "呢",
        "吧",
        "啊",
        "呀",
        "在",
        "是",
        "有",
        "和",
        "与",
        "及",
        "或",
        "我",
        "你",
        "您",
        "他",
        "她",
        "它",
        "这",
        "那",
        "个",
        "会",
        "能",
        "可以",
        "请问",
        "一下",
        "怎么",
        "什么",
        "多少",
        "多久",
        "怎么算",
        "怎么办",
    }
)

_DOMAIN_LEXICON = (
    "七天无理由",
    "无理由退货",
    "以换代修",
    "增值税专用发票",
    "电子普通发票",
    "电子发票",
    "机械键盘",
    "降噪耳机",
    "入耳式",
    "头戴式",
    "移动电源",
    "固态硬盘",
    "存储卡",
    "显示器的",
    "显示器",
    "扩展坞",
    "运费险",
    "防伪封条",
    "人为损坏",
    "批量采购",
    "教育优惠",
    "会员积分",
    "优惠券",
    "满减",
    "价保",
    "延保",
    "坏点",
    "亮点",
    "拒收",
    "拦截",
    "到付",
    "催发货",
    "预售",
    "截单",
    "锂电池",
    "偏远地区",
    "接收器",
    "充电仓",
    "红冲",
    "税号",
    "抬头",
    "补开",
    "质保",
    "保修",
    "赠品",
    "脚贴",
    "拆封",
    "签收",
    "发货",
    "退货",
    "换货",
    "退款",
    "邮费",
    "运费",
    "包邮",
    "发票",
    "专票",
    "普票",
)


def tokenize_mixed(text: str, extra_terms: Iterable[str] = ()) -> list[str]:
    """Deterministic Chinese/English hybrid tokenizer (lexicon + 2/3-grams + alnum)."""
    cleaned = re.sub(r"[^\w\u4e00-\u9fff]+", " ", text.lower()).strip()
    if not cleaned:
        return []

    tokens: list[str] = []
    # 1. Alphanumeric words
    for word in re.findall(r"[a-z0-9]{2,}", cleaned):
        tokens.append(word)

    # 2. Domain lexicon & document-specific keyword hits
    lexicon = set(_DOMAIN_LEXICON)
    for term in extra_terms:
        t = term.strip().lower()
        if len(t) >= 2:
            lexicon.add(t)

    for term in lexicon:
        if term in cleaned:
            tokens.append(term)

    # 3. CJK character 2-grams and 3-grams
    for chunk in re.findall(r"[\u4e00-\u9fff]+", cleaned):
        if chunk in _STOPWORDS:
            continue
        length = len(chunk)
        if length == 1:
            tokens.append(chunk)
            continue
        for size in (2, 3):
            if length >= size:
                for idx in range(length - size + 1):
                    gram = chunk[idx : idx + size]
                    if gram not in _STOPWORDS:
                        tokens.append(gram)

    return tokens


class PolicyFaqRetriever:
    """In-memory Okapi BM25 + keyword overlap retriever with confidence thresholding."""

    def __init__(
        self,
        documents: list[PolicyFaqDocument],
        *,
        k1: float = 1.5,
        b: float = 0.75,
        k_norm: float = 3.0,
        threshold: float = 0.28,
        min_keyword_overlap: float = 0.28,
    ) -> None:
        self._documents = list(documents)
        self._k1 = k1
        self._b = b
        self._k_norm = k_norm
        self._threshold = threshold
        self._min_keyword_overlap = min_keyword_overlap

        self._lexicon: set[str] = set(_DOMAIN_LEXICON)
        for doc in self._documents:
            for kw in doc.keywords:
                if len(kw.strip()) >= 2:
                    self._lexicon.add(kw.strip().lower())

        self._doc_term_freqs: list[Counter[str]] = []
        self._doc_lengths: list[int] = []
        self._doc_freq: Counter[str] = Counter()

        for doc in self._documents:
            corpus_text = " ".join([doc.title, *doc.question_patterns, doc.content])
            tokens = tokenize_mixed(corpus_text, extra_terms=self._lexicon)
            tf = Counter(tokens)
            self._doc_term_freqs.append(tf)
            self._doc_lengths.append(len(tokens))
            for term in tf:
                self._doc_freq[term] += 1

        self._avg_dl = (
            sum(self._doc_lengths) / len(self._doc_lengths) if self._doc_lengths else 1.0
        )

    @property
    def documents(self) -> list[PolicyFaqDocument]:
        return list(self._documents)

    def _idf(self, term: str) -> float:
        n_docs = len(self._documents)
        df = self._doc_freq.get(term, 0)
        return math.log(1.0 + (n_docs - df + 0.5) / (df + 0.5))

    def _bm25_score(self, query_tokens: list[str], doc_idx: int) -> float:
        tf_map = self._doc_term_freqs[doc_idx]
        dl = self._doc_lengths[doc_idx] or 1
        score = 0.0
        for term in set(query_tokens):
            tf = tf_map.get(term, 0)
            if tf == 0:
                continue
            idf = self._idf(term)
            denom = tf + self._k1 * (1.0 - self._b + self._b * dl / self._avg_dl)
            score += idf * (tf * (self._k1 + 1.0)) / denom
        return score

    @staticmethod
    def _keyword_overlap(query: str, query_tokens: set[str], doc: PolicyFaqDocument) -> float:
        q_lower = re.sub(r"[^\w\u4e00-\u9fff]+", "", query.lower())
        if not q_lower:
            return 0.0

        # Check explicit keyword matches in query text
        kw_hits = 0
        for kw in doc.keywords:
            kw_clean = re.sub(r"[^\w\u4e00-\u9fff]+", "", kw.lower())
            if not kw_clean:
                continue
            if kw_clean in q_lower:
                kw_hits += 1
            else:
                kw_tokens = set(tokenize_mixed(kw))
                if kw_tokens and (len(kw_tokens & query_tokens) / len(kw_tokens)) >= 0.6:
                    kw_hits += 1

        kw_ratio = min(1.0, kw_hits / max(1, min(4, len(doc.keywords))))

        # Boost if query strongly overlaps title or question_patterns
        best_pattern_overlap = 0.0
        for pattern in [doc.title, *doc.question_patterns]:
            p_tokens = set(tokenize_mixed(pattern))
            if not p_tokens:
                continue
            overlap = len(p_tokens & query_tokens) / len(p_tokens)
            if overlap > best_pattern_overlap:
                best_pattern_overlap = overlap

        if kw_hits == 0 and best_pattern_overlap < 0.6:
            return 0.0

        return min(1.0, max(kw_ratio, 0.85 * best_pattern_overlap + 0.15 * kw_ratio))

    def search(self, query: str, *, top_k: int = 3) -> SearchPolicyFaqOutput:
        """Execute hybrid BM25 + keyword search and apply confidence threshold."""
        q_tokens = tokenize_mixed(query, extra_terms=self._lexicon)
        if not q_tokens:
            return SearchPolicyFaqOutput(
                query=query,
                confident=False,
                threshold=self._threshold,
                hits=[],
            )

        q_token_set = set(q_tokens)
        scored_hits: list[PolicyFaqHit] = []

        for idx, doc in enumerate(self._documents):
            bm25_raw = self._bm25_score(q_tokens, idx)
            bm25_norm = bm25_raw / (bm25_raw + self._k_norm) if bm25_raw > 0 else 0.0
            kw_overlap = self._keyword_overlap(query, q_token_set, doc)
            if kw_overlap < self._min_keyword_overlap:
                continue
            hybrid_score = round(0.65 * bm25_norm + 0.35 * kw_overlap, 4)

            if hybrid_score >= self._threshold:
                scored_hits.append(
                    PolicyFaqHit(
                        doc_id=doc.doc_id,
                        category=doc.category,
                        title=doc.title,
                        content=doc.content,
                        score=min(1.0, hybrid_score),
                        bm25_raw=round(bm25_raw, 4),
                        keyword_overlap=round(kw_overlap, 4),
                    )
                )

        scored_hits.sort(key=lambda h: (h.score, h.bm25_raw), reverse=True)
        top_hits = scored_hits[:top_k]
        return SearchPolicyFaqOutput(
            query=query,
            confident=len(top_hits) > 0,
            threshold=self._threshold,
            hits=top_hits,
        )
