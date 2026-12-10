"""Catalog and local candidate selection for lecture discovery."""

import re
from datetime import date, timedelta

from lecture_sources import INDEX_URL


SOURCES = {
    "sustech-business": ("南方科技大学", "商学院", INDEX_URL, "business_lectures.json"),
    "cuhksz-sme": ("香港中文大学（深圳）", "经管学院", "https://sme.cuhk.edu.cn/taxonomy/term/66", "cuhksz_sme.json"),
    "szu-economics": ("深圳大学", "经济学院", "https://eco.szu.edu.cn/xsky/xshd.htm", "szu_economics.json"),
    "tsinghua-sigs": ("清华大学深圳国际研究生院", "学术动态", "https://www.sigs.tsinghua.edu.cn/xsdt/list.htm", "tsinghua_sigs.json"),
}

TOPICS = {
    "经济与管理": {
        "博弈论与机制设计": ("game theory", "mechanism design", "auction", "information design", "拍卖", "信息设计"),
        "金融与资产定价": ("portfolio", "asset pricing", "finance", "投资组合", "金融"),
        "计量经济与因果推断": ("causal inference", "econometrics", "treatment effect", "计量经济", "因果推断"),
        "战略与组织": ("strategy", "organization", "entrepreneurship", "战略", "创业"),
    },
    "运筹与工业工程": {
        "运筹优化与决策": ("optimization", "robust", "decision", "运筹", "优化", "决策"),
        "供应链与物流": ("supply chain", "logistics", "inventory", "供应链", "物流", "库存"),
        "随机过程与排队": ("stochastic", "queueing", "markov", "随机过程", "排队"),
    },
    "计算机与数据科学": {
        "人工智能与智能体": ("ai", "artificial intelligence", "machine learning", "agent", "llm", "人工智能", "智能体", "大模型"),
        "数据科学与统计学习": ("data science", "statistical learning", "statistics", "数据科学", "统计"),
        "人机交互": ("human computer interaction", "human-ai", "人机交互"),
    },
    "人文与社会科学": {
        "公共政策与治理": ("public policy", "governance", "公共政策", "治理"),
        "社会学与行为科学": ("sociology", "behavioral", "社会学", "行为科学"),
    },
    "基础科学与工程": {
        "数学与应用数学": ("applied mathematics", "mathematics", "数学"),
        "材料与能源": ("materials", "energy", "材料", "能源"),
        "生物医学与健康": ("biomedical", "health", "生物医学", "健康"),
    },
}

SEARCH_DAYS = {"7": 7, "14": 14, "30": 30, "all": None}
MAX_CANDIDATES = 24
MAX_RESULTS = 8


def load_catalog(load_snapshot):
    sources, events = [], []
    for source_id, (school, department, url, filename) in SOURCES.items():
        snapshot = load_snapshot(filename)
        records = [
            {**event, "source_id": source_id, "school": school, "department": department}
            for event in snapshot.get("events", [])
        ]
        events.extend(records)
        sources.append({"id": source_id, "school": school, "department": department,
                        "url": url, "count": len(records), "connected": bool(snapshot),
                        "fetched_at": snapshot.get("fetched_at"), "warnings": snapshot.get("warnings", [])})
    return sources, sorted(events, key=lambda row: row.get("starts_at") or "", reverse=True)


def select_candidates(events, selected_sources, days, today, topic, terms, query):
    end = today + timedelta(days=days - 1) if days is not None else None
    query = query.casefold()
    search_words = re.findall(r"[a-z][a-z0-9-]+|[\u4e00-\u9fff]{2,}", query)
    query_aliases = []
    for group in TOPICS.values():
        for label, aliases in group.items():
            if any(term_matches(word, query) for word in (label, *aliases)):
                query_aliases.extend(aliases)
    preferred = dict.fromkeys(word.casefold() for word in (*search_words, *query_aliases, *topic, *terms) if word.strip())
    matches = []
    for event in events:
        if event["source_id"] not in selected_sources:
            continue
        if end is not None:
            started = event.get("starts_at") or ""
            try:
                day = date.fromisoformat(started[:10])
            except ValueError:
                continue
            if not today <= day <= end:
                continue
        fields = [event.get(key) or "" for key in ("topic_title", "title", "speaker", "notice_text")]
        text = " ".join([*fields, *(event.get("keywords") or [])]).casefold()
        hits = [word for word in preferred if term_matches(word, text)]
        matches.append((event, hits))
    matches.sort(key=lambda row: len(row[1]), reverse=True)
    return matches


def term_matches(word, text):
    if word.isascii():
        return bool(re.search(rf"\b{re.escape(word)}s?\b", text))
    return word in text
