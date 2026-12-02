"""Deterministic, category-aware matching for historical store cases.

Text vectors are local character n-gram TF-IDF vectors. They need no external
embedding service and are intentionally computed independently per category.
"""
from __future__ import annotations

from collections import Counter
import math
import re


def _unwrap(document):
    if not isinstance(document, dict):
        return {}
    nested = document.get("structured")
    return nested if isinstance(nested, dict) else document


def _values(value):
    if value is None or isinstance(value, bool):
        return []
    if isinstance(value, str):
        text = value.strip()
        return [text] if text and text.lower() not in {"null", "none", "未提供", "未明确", "待确认"} else []
    if isinstance(value, (int, float)):
        return [str(value)]
    if isinstance(value, list):
        result = []
        for item in value:
            result.extend(_values(item))
        return result
    if isinstance(value, dict):
        # Only values become searchable text; provenance and source quotes are
        # deliberately excluded so identical wording in the source is not a score.
        if "value" in value:
            return _values(value.get("value"))
        result = []
        for key, item in value.items():
            if key in {"source", "source_quote", "source_location", "rule_id", "why", "confirm_with", "status"}:
                continue
            result.extend(_values(item))
        return result
    return []


def category_text(document, category):
    data = _unwrap(document)
    parts = []
    # Extraction schemas store atomic entries in requirements[].category.
    requirements = data.get("requirements", [])
    if isinstance(requirements, list):
        for item in requirements:
            if isinstance(item, dict) and item.get("category") == category:
                parts.extend(_values(item.get("value")))
    # Also accept category-keyed schemas used by external/manual case cards.
    if category in data:
        parts.extend(_values(data.get(category)))
    return "；".join(dict.fromkeys(x for x in parts if x))


def _field_values(document, field_names, categories=()):
    data = _unwrap(document)
    result = []
    for name in field_names:
        if name in data:
            result.extend(_values(data[name]))
    requirements = data.get("requirements", [])
    if isinstance(requirements, list):
        for item in requirements:
            if not isinstance(item, dict):
                continue
            if item.get("field") in field_names and (not categories or item.get("category") in categories):
                result.extend(_values(item.get("value")))
    return result


def _area_number(value):
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        number = float(value)
        return number if math.isfinite(number) and number > 0 else None
    text = str(value or "").replace(",", "")
    match = re.search(r"(\d+(?:\.\d+)?)\s*(?:[-–—~至到]\s*(\d+(?:\.\d+)?))?\s*(?:㎡|m²|m2|平方米|平米)?", text, re.I)
    if not match:
        return None
    low = float(match.group(1))
    high = float(match.group(2) or low)
    if low <= 0 or high <= 0 or not math.isfinite(low + high):
        return None
    return (low + high) / 2


def _first(values):
    return next((str(x).strip() for x in values if str(x).strip()), "")


def _normalize_brand(value):
    return re.sub(r"[\W_]+", "", str(value or "").casefold(), flags=re.UNICODE)


def _normalize_type(value):
    text = str(value or "").strip().casefold()
    aliases = {
        "咖啡厅": ("咖啡", "咖啡馆", "咖啡店"),
        "服装店": ("服装", "服饰", "女装", "男装", "零售服饰"),
        "酒吧": ("酒吧", "bar"),
        "宠物店": ("宠物",),
        "奶茶店": ("奶茶",),
    }
    for canonical, words in aliases.items():
        if any(word.casefold() in text for word in words):
            return canonical
    return text


def retrieval_profile(brief, brand_manual):
    task = _unwrap(brief)
    manual = _unwrap(brand_manual)
    brand = _first(_field_values(manual, ("brand", "brand_name"))) or _first(
        _field_values(task, ("brand", "brand_name"), ("project_and_store_type",)))
    store_type = _first(_field_values(task, ("store_type", "store_format", "brand_store_type"), ("project_and_store_type",)))
    if not store_type:
        store_type = _first(_field_values(manual, ("store_type",), ()))
    area_candidates = _field_values(task, ("area", "area_m2"), ("site_area_and_location",))
    area = next((number for number in (_area_number(x) for x in area_candidates) if number is not None), None)
    area_text = category_text(task, "site_area_and_location")
    signage_text = category_text(manual, "storefront_signage")
    return {
        "brand": brand,
        "store_type": _normalize_type(store_type),
        "area_m2": area,
        "site_area_and_location": area_text,
        "storefront_signage": signage_text,
    }


def _ngrams(text):
    compact = re.sub(r"\s+", "", str(text or "").casefold())
    terms = Counter()
    # Character n-grams keep Chinese text useful without a tokenizer. Also add
    # complete numeric/Latin tokens, which helps preserve dimensions and names.
    for n in (1, 2, 3, 4):
        for i in range(max(0, len(compact) - n + 1)):
            terms[compact[i:i + n]] += 1
    for token in re.findall(r"[a-z0-9][a-z0-9._-]*", compact):
        terms["token:" + token] += 2
    return terms


def _tfidf_cosines(query, candidates):
    docs = [_ngrams(query)] + [_ngrams(value) for value in candidates]
    if not query.strip():
        return [None] * len(candidates)
    df = Counter(term for doc in docs for term in doc)
    count = max(1, len(docs))
    vectors = []
    for doc in docs:
        vectors.append({term: (1 + math.log(freq)) * (math.log((count + 1) / (df[term] + 1)) + 1)
                        for term, freq in doc.items()})
    def cosine(left, right):
        denom = math.sqrt(sum(x*x for x in left.values()) * sum(x*x for x in right.values()))
        return sum(weight * right.get(term, 0.0) for term, weight in left.items()) / denom if denom else 0.0
    return [cosine(vectors[0], vector) for vector in vectors[1:]]


def rank_cases(profile, cases):
    """Return (candidate, score, breakdown, reasons), best first."""
    cases = list(cases)
    manual_scores = _tfidf_cosines(profile.get("storefront_signage", ""), [
        category_text(item.get("brand_manual") or item.get("brand_metadata") or item.get("brand_requirements"), "storefront_signage")
        for item in cases])
    brief_scores = _tfidf_cosines(profile.get("site_area_and_location", ""), [
        category_text(item.get("task_brief") or item.get("brief") or item.get("task_metadata"), "site_area_and_location")
        for item in cases])
    weights = {"brand": .20, "store_type": .20, "area": .25, "storefront_signage": .20, "site_area_and_location": .15}
    ranked = []
    query_brand = _normalize_brand(profile.get("brand"))
    query_type = _normalize_type(profile.get("store_type"))
    query_area = profile.get("area_m2")
    for idx, item in enumerate(cases):
        breakdown = {}
        reasons = []
        candidate_brand = _normalize_brand(item.get("brand"))
        candidate_type = _normalize_type(item.get("kind") or item.get("store_type"))
        candidate_area = _area_number(item.get("area_m2"))
        if query_brand and candidate_brand:
            breakdown["brand"] = 1.0 if query_brand == candidate_brand else 0.0
            reasons.append(f"品牌{'一致' if breakdown['brand'] else '不同'}：{item.get('brand') or '未标注'}")
        if query_type and candidate_type:
            breakdown["store_type"] = 1.0 if query_type == candidate_type else 0.0
            reasons.append(f"店型{'一致' if breakdown['store_type'] else '不同'}：{item.get('kind') or item.get('store_type') or '未标注'}")
        if query_area and candidate_area:
            breakdown["area"] = max(0.0, 1.0 - abs(query_area - candidate_area) / max(query_area, candidate_area))
            reasons.append(f"面积 {candidate_area:g} m²，与目标 {query_area:g} m² 相差 {abs(query_area-candidate_area):g} m²")
        for key, scores in (("storefront_signage", manual_scores), ("site_area_and_location", brief_scores)):
            if scores[idx] is not None:
                # An absent candidate category is unknown, not a dissimilarity.
                candidate_doc = item.get("brand_manual") or item.get("brand_metadata") if key == "storefront_signage" else item.get("task_brief") or item.get("brief") or item.get("task_metadata")
                candidate_text = category_text(candidate_doc, key)
                if candidate_text:
                    breakdown[key] = scores[idx]
                    reasons.append(f"{key} 词面向量相似度 {scores[idx]*100:.0f}%")
        active = [(key, weight) for key, weight in weights.items() if key in breakdown]
        score = sum(weights[key] * breakdown[key] for key, _ in active) / sum(weight for _, weight in active) if active else 0.0
        item = dict(item)
        item["_score"] = score
        item["_score_breakdown"] = breakdown
        item["_reasons"] = reasons
        ranked.append(item)
    return sorted(ranked, key=lambda item: (item["_score"], len(item.get("_files", []))), reverse=True)
