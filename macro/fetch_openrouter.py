"""
모니터링 탭: OpenRouter 토큰 사용량(모델·에이전트) 및 주요 LLM API 토큰 가격 추이.

출처:
  - https://openrouter.ai/rankings (상위 20개 모델 일별 토큰 + 상위 20개 앱 일/주/월 토큰·에이전트 비중)
  - https://openrouter.ai/api/v1/models (주요 모델 입력/출력/캐시 100만 토큰당 가격 USD)

매일 배치 실행 시 스냅샷을 누적 저장해 시계열을 쌓는다.
출력: macro/openrouter.json
"""
import datetime
import json
import os

import requests

OUT_DIR = os.path.dirname(os.path.abspath(__file__))
OUT_PATH = os.path.join(OUT_DIR, "openrouter.json")
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120 Safari/537.36"}

PRICE_TARGETS = [
    ("OpenAI 플래그십", "OpenAI", ["openai/gpt-6.2-astra-pro", "openai/gpt-6.2-astra", "openai/gpt-5.4-pro", "openai/gpt-5.4", "openai/gpt-5"]),
    ("OpenAI 경량/중급", "OpenAI", ["openai/gpt-6.2-sol-pro", "openai/gpt-6.2-sol", "openai/gpt-6-luna", "openai/gpt-5-mini", "openai/gpt-4o-mini"]),
    ("Anthropic 플래그십", "Anthropic", ["anthropic/claude-opus-5.5", "anthropic/claude-mythos-5.2", "anthropic/claude-fable-5.2", "anthropic/claude-opus-4.6", "anthropic/claude-opus-4"]),
    ("Anthropic 중급", "Anthropic", ["anthropic/claude-sonnet-5.5", "anthropic/claude-sonnet-4.6", "anthropic/claude-sonnet-4"]),
    ("Anthropic 경량", "Anthropic", ["anthropic/claude-haiku-5.5", "anthropic/claude-haiku-4.5", "anthropic/claude-3.5-haiku"]),
    ("Google 플래그십", "Google", ["google/gemini-4-carbon", "google/gemini-3-pro", "google/gemini-2.5-pro"]),
    ("Google 미드 (Neon)", "Google", ["google/gemini-4-neon", "google/gemini-3.7-flash"]),
    ("Google 경량", "Google", ["google/gemini-4-hydrogen", "google/gemini-2.5-flash"]),
    ("Amazon (Ergo)", "Amazon", ["amazon/ergo-1.0", "amazon/ergo-1.0-20261201"]),
    ("DeepSeek 주력", "DeepSeek", ["deepseek/deepseek-v4.1-flash", "deepseek/deepseek-v4.1-flash-1017", "deepseek/deepseek-r1", "deepseek/deepseek-chat"]),
    ("Z.ai GLM", "Z.ai", ["z-ai/glm-5.4", "z-ai/glm-5.3-flash", "z-ai/glm-5.3"]),
    ("Moonshot Kimi", "Moonshot", ["moonshotai/kimi-k3.1-pro", "moonshotai/kimi-k2.5"]),
]

REASONING_KEYWORDS = ("reason", "think", "r1", "o1", "o3", "o4", "opus", "pro", "ultra", "astra", "mythos", "fable")


def _parse_json_at(text: str, start: int):
    return json.JSONDecoder().raw_decode(text, start)[0]


def fetch_rankings(pricing_by_id: dict = None, open_by_id: dict = None) -> dict:
    r = requests.get("https://openrouter.ai/rankings", headers=UA, timeout=30)
    r.raise_for_status()
    unesc = r.text.replace('\\"', '"')

    models_data = []
    idx = unesc.find('{"data":[{"date":"')
    if idx >= 0:
        models_data = _parse_json_at(unesc, idx).get("data") or []

    apps_data = {}
    aidx = unesc.find('{"day":[{"app_id":')
    if aidx >= 0:
        apps_data = _parse_json_at(unesc, aidx)

    if not models_data and not apps_data:
        raise RuntimeError("OpenRouter 랭킹 페이지에서 데이터를 찾지 못했습니다.")

    date_str = (models_data[0].get("date") or "")[:10] if models_data else datetime.date.today().isoformat()
    total_prompt = sum(int(x.get("total_prompt_tokens") or 0) for x in models_data)
    total_comp = sum(int(x.get("total_completion_tokens") or 0) for x in models_data)
    total_tokens = total_prompt + total_comp
    native_reasoning = sum(int(x.get("total_native_tokens_reasoning") or 0) for x in models_data)
    flagship_tokens = sum(
        int(x.get("total_prompt_tokens") or 0) + int(x.get("total_completion_tokens") or 0)
        for x in models_data
        if any(k in (x.get("model_permaslug") or "").lower() for k in REASONING_KEYWORDS)
    )

    def summarize_apps(arr):
        if not arr:
            return {"total_t": None, "agent_t": None, "agent_pct": None}
        tot = sum(int(a.get("total_tokens") or 0) for a in arr)
        ag = sum(
            int(a.get("total_tokens") or 0)
            for a in arr
            if any("agent" in c.lower() for c in ((a.get("app") or {}).get("categories") or []))
        )
        return {
            "total_t": round(tot / 1e12, 2),
            "agent_t": round(ag / 1e12, 2),
            "agent_pct": round(ag / tot * 100, 1) if tot else None,
        }

    pricing_by_id = pricing_by_id or {}
    open_by_id = open_by_id or {}
    model_rows = []
    for x in models_data:
        slug = x.get("model_permaslug", "")
        ptok = int(x.get("total_prompt_tokens") or 0)
        ctok = int(x.get("total_completion_tokens") or 0)
        base = "-".join(slug.split("-")[:-1]) if slug.split("-")[-1].isdigit() else slug
        pr = pricing_by_id.get(slug) or pricing_by_id.get(base) or {}
        try:
            pp = float(pr.get("prompt") or 0)
            cp = float(pr.get("completion") or 0)
        except (TypeError, ValueError):
            pp, cp = 0.0, 0.0
        spend_m = round((ptok * pp + ctok * cp) / 1e6, 2) if (pp > 0 or cp > 0) else 0.0
        model_rows.append({
            "model": slug,
            "open": bool(open_by_id.get(slug, open_by_id.get(base))),
            "total_t": round((ptok + ctok) / 1e12, 2),
            "prompt_t": round(ptok / 1e12, 2),
            "comp_t": round(ctok / 1e12, 2),
            "spend_m": spend_m,
        })

    top_models = sorted(model_rows, key=lambda m: m["total_t"], reverse=True)[:10]
    top_models_spend = sorted([m for m in model_rows if m["spend_m"] > 0], key=lambda m: m["spend_m"], reverse=True)[:10]

    top_apps_week = [
        {
            "rank": a.get("rank"),
            "title": (a.get("app") or {}).get("title") or "",
            "categories": (a.get("app") or {}).get("categories") or [],
            "tokens_t": round(int(a.get("total_tokens") or 0) / 1e12, 2),
        }
        for a in (apps_data.get("week") or [])[:10]
    ]

    return {
        "date": date_str,
        "top20_total_t": round(total_tokens / 1e12, 2),
        "top20_prompt_t": round(total_prompt / 1e12, 2),
        "top20_comp_t": round(total_comp / 1e12, 2),
        "comp_share_pct": round(total_comp / total_tokens * 100, 2) if total_tokens else None,
        "native_reasoning_t": round(native_reasoning / 1e12, 3),
        "flagship_share_pct": round(flagship_tokens / total_tokens * 100, 1) if total_tokens else None,
        "apps_day": summarize_apps(apps_data.get("day")),
        "apps_week": summarize_apps(apps_data.get("week")),
        "apps_month": summarize_apps(apps_data.get("month")),
        "top_models": top_models,
        "top_models_spend": top_models_spend,
        "top_apps_week": top_apps_week,
    }


def _per_m(val):
    try:
        v = float(val)
        return round(v * 1e6, 4) if v >= 0 else None
    except (TypeError, ValueError):
        return None


def fetch_prices() -> list:
    r = requests.get("https://openrouter.ai/api/v1/models", headers=UA, timeout=30)
    r.raise_for_status()
    models = r.json().get("data") or []
    by_id = {m["id"]: m for m in models}
    out = []
    for label, provider, candidates in PRICE_TARGETS:
        hit = None
        for cid in candidates:
            if cid in by_id:
                hit = by_id[cid]
                break
        if not hit:
            prefix = candidates[0].split("/")[0] + "/"
            for m in models:
                if m["id"].startswith(prefix) and ":" not in m["id"]:
                    hit = m
                    break
        if not hit:
            continue
        pr = hit.get("pricing") or {}
        out.append({
            "label": label,
            "provider": provider,
            "id": hit["id"],
            "name": hit.get("name") or hit["id"],
            "prompt": _per_m(pr.get("prompt")),
            "completion": _per_m(pr.get("completion")),
            "cache_read": _per_m(pr.get("input_cache_read")),
            "open": bool(hit.get("is_open_weight")),
        })
    pricing_by_id = {m["id"]: (m.get("pricing") or {}) for m in models}
    open_by_id = {m["id"]: bool(m.get("is_open_weight")) for m in models}
    return out, pricing_by_id, open_by_id


def fetch_weekly_chart() -> list:
    """OpenRouter 최근 1년(53주) 주간 전체 토큰 추이 + 주요 제공사별 합계 (단위: 조 토큰 T)."""
    r = requests.get(
        "https://openrouter.ai/api/frontend/v1/public/stats/rankings/model-rankings-chart",
        headers=UA,
        timeout=30,
    )
    r.raise_for_status()
    arr = (r.json().get("data") or {}).get("data") or []
    out = []
    today = datetime.date.today()
    for w in arr:
        wk = w.get("x")
        ys = w.get("ys") or {}
        if not wk or not ys:
            continue
        # 진행 중인 이번 주(월요일 + 7일 > 오늘)는 부분 집계라 표시 플래그를 남긴다
        try:
            wk_date = datetime.date.fromisoformat(wk)
            partial = (wk_date + datetime.timedelta(days=7)) > today
        except ValueError:
            partial = False
        tot = sum(float(v or 0) for v in ys.values())
        by_prov = {"openai": 0.0, "anthropic": 0.0, "google": 0.0, "deepseek": 0.0}
        others = 0.0
        other_top = 0.0
        for k, v in ys.items():
            val = float(v or 0)
            if k == "Others":
                others += val
                continue
            kl = k.lower()
            matched = False
            for p in by_prov:
                if kl.startswith(p + "/"):
                    by_prov[p] += val
                    matched = True
                    break
            if not matched:
                other_top += val
        out.append({
            "week": wk,
            "partial": partial,
            "total_t": round(tot / 1e12, 2),
            "openai_t": round(by_prov["openai"] / 1e12, 2),
            "anthropic_t": round(by_prov["anthropic"] / 1e12, 2),
            "google_t": round(by_prov["google"] / 1e12, 2),
            "deepseek_t": round(by_prov["deepseek"] / 1e12, 2),
            "other_top_t": round(other_top / 1e12, 2),
            "others_t": round(others / 1e12, 2),
        })
    return sorted(out, key=lambda x: x["week"])


def fetch_weekly_spend(pricing_by_id: dict) -> dict:
    """OpenRouter 최근 1년 제공사별 주간 추정 지출($M/주).

    '주별 가중평균 단가' 방식: 각 주의 모델 믹스(model-rankings-chart 주간 모델 토큰)에
    모델별 유효 단가를 적용해 그 주의 제공사별 가중평균 단가($/1M tokens)를 구하고,
    제공사 주간 전체 토큰(market-share)에 곱한다. (고정 단가가 아니라 주마다 믹스가 반영됨)
    """
    # 1) 현재 주간 모델별 토큰/단가 -> '모델별 유효 단가($/1M tokens)'와 제공사 평균 단가
    r_m = requests.get(
        "https://openrouter.ai/api/frontend/v1/public/stats/rankings/models?view=week",
        headers=UA,
        timeout=30,
    )
    r_m.raise_for_status()
    wk_models = r_m.json().get("data") or []
    prov_tok, prov_spend = {}, {}
    model_rate, model_rate_base = {}, {}
    for x in wk_models:
        slug = x.get("model_permaslug") or ""
        prov = slug.split("/")[0].lower() if "/" in slug else "others"
        ptok = int(x.get("total_prompt_tokens") or 0)
        ctok = int(x.get("total_completion_tokens") or 0)
        base = "-".join(slug.split("-")[:-1]) if slug.split("-")[-1].isdigit() else slug
        p = pricing_by_id.get(slug) or pricing_by_id.get(base) or {}
        try:
            pp = float(p.get("prompt") or 0)
            cp = float(p.get("completion") or 0)
        except (TypeError, ValueError):
            pp, cp = 0.0, 0.0
        tok = ptok + ctok
        if tok > 0 and (pp > 0 or cp > 0):
            spend = ptok * pp + ctok * cp
            rate = spend / tok * 1e6  # $/1M tokens
            model_rate[slug] = rate
            model_rate_base[base] = rate
            prov_tok[prov] = prov_tok.get(prov, 0) + tok
            prov_spend[prov] = prov_spend.get(prov, 0.0) + spend

    blended = {p: round(prov_spend[p] / tok * 1e6, 4) for p, tok in prov_tok.items() if tok > 0}
    other_rates = [v for k, v in blended.items() if k not in ("anthropic", "openai", "google", "deepseek")]
    fallback_rate = round(sum(other_rates) / len(other_rates), 4) if other_rates else 0.35

    # 2) 주별 모델 토큰(model-rankings-chart)으로 그 주의 제공사별 가중평균 단가 계산
    r_c = requests.get(
        "https://openrouter.ai/api/frontend/v1/public/stats/rankings/model-rankings-chart",
        headers=UA,
        timeout=30,
    )
    r_c.raise_for_status()
    chart_arr = (r_c.json().get("data") or {}).get("data") or []
    week_rate = {}  # {week: {provider: $/1M tokens}} 그 주 모델 믹스 기준 가중평균 단가
    week_prov_tok = {}  # {week: {provider: tokens}} 그 주 차트(상위 모델)가 커버한 제공사 토큰
    for w in chart_arr:
        wk = w.get("x")
        ys = w.get("ys") or {}
        if not wk:
            continue
        pt, ps = {}, {}
        for slug, tokv in ys.items():
            if slug == "Others":
                continue
            prov = slug.split("/")[0].lower() if "/" in slug else "others"
            base = "-".join(slug.split("-")[:-1]) if slug.split("-")[-1].isdigit() else slug
            rate = model_rate.get(slug) or model_rate_base.get(base) or blended.get(prov)
            if rate is None:
                continue
            t = float(tokv or 0)
            pt[prov] = pt.get(prov, 0.0) + t
            ps[prov] = ps.get(prov, 0.0) + t * rate
        week_rate[wk] = {p: ps[p] / pt[p] for p in pt if pt[p] > 0}
        week_prov_tok[wk] = {p: pt[p] for p in pt if pt[p] > 0}

    # 3) market-share 주별 제공사 전체 토큰 × 그 주 가중평균 단가 = 주간 추정 지출
    r_ms = requests.get(
        "https://openrouter.ai/api/frontend/v1/public/stats/rankings/market-share",
        headers=UA,
        timeout=30,
    )
    r_ms.raise_for_status()
    ms_arr = r_ms.json().get("data") or []

    today = datetime.date.today()
    series = []
    for w in ms_arr:
        wk = w.get("x")
        ys = w.get("ys") or {}
        if not wk or not ys:
            continue
        try:
            wk_date = datetime.date.fromisoformat(wk)
            partial = (wk_date + datetime.timedelta(days=7)) > today
        except ValueError:
            partial = False

        wr = week_rate.get(wk, {})
        wpt = week_prov_tok.get(wk, {})
        sp = {"anthropic": 0.0, "openai": 0.0, "google": 0.0, "deepseek": 0.0, "other": 0.0}
        for prov, tok in ys.items():
            pk = prov.lower()
            ms_tok = float(tok or 0)
            chart_rate = wr.get(pk)
            blended_rate = blended.get(pk)
            cov = min(1.0, (wpt.get(pk) / ms_tok)) if (chart_rate is not None and ms_tok > 0 and wpt.get(pk)) else 0.0
            # 그 주 차트 커버 비중만큼만 주별 단가 반영, 나머지는 제공사 평균 단가로 보정
            if chart_rate is not None and blended_rate is not None:
                rate = chart_rate * cov + blended_rate * (1 - cov)
            elif chart_rate is not None:
                rate = chart_rate
            else:
                rate = blended_rate if blended_rate is not None else fallback_rate
            usd_m = ms_tok * rate / 1e12  # $M
            if pk in ("anthropic", "openai", "google", "deepseek"):
                sp[pk] += usd_m
            else:
                sp["other"] += usd_m
        total_m = sum(sp.values())
        series.append({
            "week": wk,
            "partial": partial,
            "total_m": round(total_m, 2),
            "anthropic_m": round(sp["anthropic"], 2),
            "openai_m": round(sp["openai"], 2),
            "google_m": round(sp["google"], 2),
            "deepseek_m": round(sp["deepseek"], 2),
            "other_m": round(sp["other"], 2),
        })

    return {
        "blended_rates": {k: blended.get(k) for k in ("anthropic", "openai", "google", "deepseek") if k in blended},
        "fallback_rate": fallback_rate,
        "weekly_rates": {wk: {p: round(r, 4) for p, r in wr.items()} for wk, wr in week_rate.items()},
        "series": sorted(series, key=lambda x: x["week"]),
    }


def main() -> int:
    existing = {}
    if os.path.exists(OUT_PATH):
        try:
            with open(OUT_PATH, encoding="utf-8") as f:
                existing = json.load(f)
        except (OSError, ValueError):
            existing = {}

    prices, pricing_by_id, open_by_id = fetch_prices()
    snap = fetch_rankings(pricing_by_id, open_by_id)
    weekly = fetch_weekly_chart()
    weekly_spend = fetch_weekly_spend(pricing_by_id)
    today = datetime.date.today().isoformat()

    history = {h["date"]: h for h in (existing.get("history") or []) if h.get("date")}
    history[snap["date"]] = {
        "date": snap["date"],
        "top20_total_t": snap["top20_total_t"],
        "top20_prompt_t": snap["top20_prompt_t"],
        "top20_comp_t": snap["top20_comp_t"],
        "comp_share_pct": snap["comp_share_pct"],
        "flagship_share_pct": snap["flagship_share_pct"],
        "apps_day_t": snap["apps_day"]["total_t"],
        "apps_day_agent_pct": snap["apps_day"]["agent_pct"],
        "apps_week_t": snap["apps_week"]["total_t"],
        "apps_week_agent_pct": snap["apps_week"]["agent_pct"],
        "apps_month_t": snap["apps_month"]["total_t"],
        "apps_month_agent_pct": snap["apps_month"]["agent_pct"],
    }

    price_history = {h["date"]: h for h in (existing.get("price_history") or []) if h.get("date")}
    price_history[today] = {
        "date": today,
        "models": {
            p["label"]: {"id": p["id"], "prompt": p["prompt"], "completion": p["completion"], "cache_read": p["cache_read"]}
            for p in prices
        },
    }

    payload = {
        "updated_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M"),
        "latest": snap,
        "prices": prices,
        "weekly_history": weekly,
        "weekly_spend": weekly_spend,
        "history": [history[d] for d in sorted(history)],
        "price_history": [price_history[d] for d in sorted(price_history)],
    }
    with open(OUT_PATH, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=1)

    print(
        f"OpenRouter({snap['date']}): 상위20 모델 일간 {snap['top20_total_t']}T "
        f"(출력 {snap['top20_comp_t']}T, {snap['comp_share_pct']}%), "
        f"주간 앱 {snap['apps_week']['total_t']}T (에이전트 {snap['apps_week']['agent_pct']}%), "
        f"가격 추적 {len(prices)}개 -> {OUT_PATH}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

