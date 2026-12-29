"""
가상 매니저가 보는 자료: 종목 후보(valuechain/companies.csv), 일봉(Yahoo), 이익(financials/data), 뉴스(news/).
"""
import csv
import datetime
import glob
import json
import os
import re
from concurrent.futures import ThreadPoolExecutor

import requests

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(BASE_DIR)
YAHOO_URL = "https://query1.finance.yahoo.com/v8/finance/chart/{symbol}"
HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}


def universe(markets: tuple) -> dict:
    """{코드: {name, market, segment, fin_code}}. 여러 분야에 겹친 기업은 한 번만 넣는다."""
    out = {}
    with open(os.path.join(ROOT, "valuechain", "companies.csv"), encoding="utf-8-sig", newline="") as f:
        for r in csv.DictReader(f):
            code = (r.get("naver_code") or r.get("ticker") or "").strip()
            if re.fullmatch(r"\d{4}[0-9A-Z]\d", code):
                sym, mkt = code, "KR"
            elif r.get("country") in ("미국", "한국") and re.fullmatch(r"[A-Z]+(\.(O|K|N|A))?", code):
                sym, mkt = code.split(".")[0], "US"
            else:
                continue
            if mkt in markets:
                out.setdefault(sym, {"name": r["name"].strip(), "market": mkt, "segment": r["segment"].strip(),
                                     "fin_code": (r.get("ticker") or sym).strip()})
    return out


def fetch_chart(symbol: str, days: int = 400) -> tuple:
    """Yahoo 일봉 -> (bars, splits)."""
    now = datetime.datetime.now()
    params = {"period1": int((now - datetime.timedelta(days=days)).timestamp()), "period2": int(now.timestamp()),
              "interval": "1d", "events": "split"}
    r = requests.get(YAHOO_URL.format(symbol=symbol), headers=HEADERS, params=params, timeout=30)
    r.raise_for_status()
    res = r.json()["chart"]["result"][0]
    q, meta = res["indicators"]["quote"][0], res.get("meta", {})
    off = meta.get("gmtoffset") or 0
    ts_list, bars = res.get("timestamp") or [], []
    for i, ts in enumerate(ts_list):
        close = q["close"][i]
        if close is None and i == len(ts_list) - 1:  # 마지막 날 종가가 늦게 채워지는 경우(flow/fetch_flow.py와 같은 처리)
            if (meta.get("regularMarketTime") or 0) >= ts:
                close = meta.get("regularMarketPrice")
        if close is None:
            continue
        day = datetime.datetime.fromtimestamp(ts + off, datetime.timezone.utc).strftime("%Y-%m-%d")
        bars.append({"ts": ts, "date": day, "open": q["open"][i], "close": close, "volume": q["volume"][i] or 0})
    if not bars:
        raise RuntimeError("일봉 없음")
    splits = [(s["date"], s["numerator"] / s["denominator"])
              for s in ((res.get("events") or {}).get("splits") or {}).values() if s.get("denominator")]
    return bars, sorted(splits)


def fetch_stock(sym: str, market: str) -> tuple:
    if market == "US":
        return fetch_chart(sym)
    best, err = None, None
    for suffix in (".KS", ".KQ"):  # 코스피/코스닥을 모르므로 둘 다 보고 더 최근 시세를 쓴다
        try:
            got = fetch_chart(sym + suffix)
        except Exception as e:
            err = e
            continue
        if best is None or got[0][-1]["ts"] > best[0][-1]["ts"]:
            best = got
    if best is None:
        raise err
    return best


def fetch_all(stocks: dict) -> tuple:
    """({종목: bars}, {종목: splits}, [실패 종목])"""
    bars, splits, failed = {}, {}, []

    def one(sym):
        try:
            return sym, fetch_stock(sym, stocks[sym]["market"]), None
        except Exception as e:
            return sym, None, e

    with ThreadPoolExecutor(max_workers=8) as pool:
        for sym, got, err in pool.map(one, stocks):
            if err:
                failed.append(sym)
                print(f"  {stocks[sym]['name']}({sym}) 시세 조회 실패: {err}")
            else:
                bars[sym], splits[sym] = got
    return bars, splits, failed


def features(b: list) -> dict:
    """일봉 -> 판단용 지표(등락률 %, 이동평균, 52주 고저 대비)."""
    c = [x["close"] for x in b]
    year = c[-252:]
    ret = lambda n: round((c[-1] / c[-1 - n] - 1) * 100, 1) if len(c) > n else None
    ma = lambda n: sum(c[-n:]) / n if len(c) >= n else None
    return {"price": c[-1], "date": b[-1]["date"], "r5": ret(5), "r20": ret(20), "r60": ret(60),
            "ma20": ma(20), "ma50": ma(50), "ma200": ma(200),
            "from_high": round((c[-1] / max(year) - 1) * 100, 1), "from_low": round((c[-1] / min(year) - 1) * 100, 1)}


def earnings(fin_code: str) -> dict:
    """financials/data에서 PER(최근 분기 평균 순이익 연환산)과 영업이익률. 없으면 빈 dict."""
    try:
        with open(os.path.join(ROOT, "financials", "data", f"{fin_code}.json"), encoding="utf-8") as f:
            d = json.load(f)
        cap = (d.get("market_cap") or {}).get("value")
        rows = {r["label"]: r["values"] for t in d["tables"] if t["title"] == "손익" for r in t["rows"]}
        qi = [i for i, c in enumerate(d["columns"]) if c.get("kind") != "annual"]
        def vals(label, idx):
            v = rows.get(label) or []
            return [v[i] for i in idx if i < len(v) and v[i] is not None]
        out, ni = {}, vals("지배주주순이익", qi)
        yearly = sum(ni) / len(ni) * 4 if ni else (vals("지배주주순이익", range(len(d["columns"])))[-1:] or [None])[0]
        if cap and yearly:
            out["per"] = round(cap / yearly, 1) if yearly > 0 else None
            out["loss"] = yearly <= 0
        opm = vals("영업이익률", range(len(d["columns"])))
        if opm:
            out["opm"] = round(opm[-1] * 100, 1)
        return out
    except (OSError, ValueError, KeyError, TypeError, IndexError):
        return {}


def news_text(stocks: dict, today: str, max_titles: int = 40) -> str:
    """최근 일간 뉴스 요약 + 전날ㆍ당일 기사 중 후보 기업이 나온 제목."""
    parts = []
    files = sorted(glob.glob(os.path.join(ROOT, "news", "summary", "daily_*.txt")))
    if files:
        with open(files[-1], encoding="utf-8-sig") as f:
            parts.append(f"[{os.path.basename(files[-1])[6:16]} 뉴스 요약]\n{f.read().strip()[:6000]}")
    since = (datetime.date.fromisoformat(today) - datetime.timedelta(days=1)).isoformat()
    names = [s["name"] for s in stocks.values() if len(s["name"]) >= 3]
    try:
        with open(os.path.join(ROOT, "news", "news_items.csv"), encoding="utf-8-sig", newline="") as f:
            seen = {" ".join(r["title"].split())[:120]: 1 for r in csv.DictReader(f)
                    if r["date"] >= since and any(n in r["title"] for n in names)}
        if seen:
            parts.append("[후보 기업이 나온 기사 제목]\n" + "\n".join(f"- {t}" for t in list(seen)[:max_titles]))
    except OSError:
        pass
    return "\n\n".join(parts)
