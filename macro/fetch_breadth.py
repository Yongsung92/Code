"""
나스닥 등락주선(Advance-Decline line)을 직접 계산한다.

무료로 받을 수 있는 공식 과거 등락 종목 수 데이터가 없어서(Yahoo/FRED에 없음), 지금 나스닥에
상장된 종목 목록(Nasdaq 스크리너 API)을 받아 종목별 Yahoo 일봉 종가로 날마다
상승 종목 수(전일 대비 종가 상승) - 하락 종목 수를 세고 2020년 첫 거래일부터 누적한다.

주의: 지금 상장된 종목만 쓰므로 그사이 상장폐지된 종목이 빠진다(생존 편향). 과거로 갈수록
실제 등락주선보다 좋게 그려질 수 있어 시작을 2020년으로 짧게 잡았다.

시총 상위 2,000 등락주선: 날마다 '그날 시가총액'(종가 × 그 시점 발행주식수) 상위 2,000종목만 센다.
  - 발행주식수: SEC dei:EntityCommonStockSharesOutstanding 이력(분기 공시, 액면분할은 Yahoo 분할 이력으로 보정)
  - SEC에 없거나(외국 ADR, 다중 클래스 등) 지금 주식수와 3배 넘게 어긋나면 지금 발행주식수(나스닥 스크리너 시가총액 ÷ 현재가)로 근사
  - cache/shares/<심볼>.json에 30일간 보관

종목별 종가는 cache/breadth/<심볼>.json에 쌓아 두고, 다음 실행부터는 최근 구간만 받아 덧붙인다.

출력: nasdaq_ad.csv (date, adv, dec, ad_line)
평소에는 하루분만 나스닥 스크리너 한 번 조회로 덧붙이고(몇 초), 거래일이 이틀 이상 비었거나 --full이면
종목별 일봉으로 전체를 다시 계산한다(첫 실행 약 20분, 이후 3~5분).

사용법: python fetch_breadth.py [--full]
"""
import concurrent.futures as cf
import csv
import datetime
import json
import os
import re
import sys
import time

import requests

OUT_DIR = os.path.dirname(os.path.abspath(__file__))
OUT_CSV = os.path.join(OUT_DIR, "nasdaq_ad.csv")
CACHE = os.path.join(OUT_DIR, "cache", "breadth")
SHARES_CACHE = os.path.join(OUT_DIR, "cache", "shares")
SEC_UA = {"User-Agent": "personal-dashboard research@example.com"}
TOP_N = 2000
START = datetime.date(2020, 1, 1)
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)", "Accept": "application/json"}
WORKERS = 8


SCREENER_SHARES = {}  # 스크리너의 시가총액 ÷ 현재가 = 지금 발행주식수 (SEC 이력이 없을 때 근사용)


def nasdaq_symbols() -> list:
    r = requests.get("https://api.nasdaq.com/api/screener/stocks", params={"exchange": "nasdaq", "download": "true"},
                     headers=UA, timeout=60)
    r.raise_for_status()
    rows = r.json()["data"]["rows"]
    for x in rows:
        try:
            cap, px = float(x["marketCap"] or 0), float((x["lastsale"] or "").replace("$", "").replace(",", "") or 0)
            if cap > 0 and px > 0:
                SCREENER_SHARES[x["symbol"].strip()] = cap / px
        except ValueError:
            pass
    syms = [x["symbol"].strip() for x in rows]
    return sorted({s for s in syms if re.fullmatch(r"[A-Z]{1,5}", s)})  # 워런트ㆍ유닛 등 특수 심볼 제외


def _load(sym: str) -> dict:
    path = os.path.join(CACHE, sym + ".json")
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    return {}


def update_symbol(sym: str) -> dict:
    """{YYYY-MM-DD: 종가}. 캐시가 있으면 마지막 날짜 10일 전부터만 받아 덧붙인다."""
    closes = _load(sym)
    start = START
    if closes:
        start = datetime.date.fromisoformat(max(closes)) - datetime.timedelta(days=10)
    params = {"period1": int(datetime.datetime.combine(start, datetime.time()).timestamp()),
              "period2": int(time.time()) + 86400, "interval": "1d"}
    for attempt in range(4):
        try:
            r = requests.get(f"https://query1.finance.yahoo.com/v8/finance/chart/{sym}", params=params,
                             headers=UA, timeout=20)
            if r.status_code == 429:
                time.sleep(5 * (attempt + 1))
                continue
            if r.status_code == 404:
                return closes
            res = (r.json().get("chart") or {}).get("result")
            if not res:
                return closes
            res = res[0]
            ts = res.get("timestamp") or []
            cl = (res.get("indicators", {}).get("quote") or [{}])[0].get("close") or []
            off = res.get("meta", {}).get("gmtoffset", 0)
            for t, c in zip(ts, cl):
                if c is not None:
                    closes[datetime.datetime.utcfromtimestamp(t + off).date().isoformat()] = round(c, 4)
            break
        except (requests.RequestException, ValueError):
            time.sleep(2 * (attempt + 1))
    if closes:
        with open(os.path.join(CACHE, sym + ".json"), "w", encoding="utf-8") as f:
            json.dump(closes, f)
    return closes


def _sec_ciks() -> dict:
    r = requests.get("https://www.sec.gov/files/company_tickers.json", headers=SEC_UA, timeout=60)
    r.raise_for_status()
    return {v["ticker"].upper(): int(v["cik_str"]) for v in r.json().values()}


def _yahoo_current_shares(syms: list) -> dict:
    sess = requests.Session()
    sess.headers["User-Agent"] = UA["User-Agent"]
    sess.get("https://fc.yahoo.com", timeout=15)
    crumb = sess.get("https://query2.finance.yahoo.com/v1/test/getcrumb", timeout=15).text.strip()
    out = {}
    for i in range(0, len(syms), 50):
        try:
            res = sess.get("https://query2.finance.yahoo.com/v7/finance/quote",
                           params={"symbols": ",".join(syms[i:i + 50]), "crumb": crumb}, timeout=30).json()
            for q in res["quoteResponse"]["result"]:
                sh = q.get("sharesOutstanding") or (q["marketCap"] / q["regularMarketPrice"]
                                                    if q.get("marketCap") and q.get("regularMarketPrice") else None)
                if sh:
                    out[q["symbol"]] = float(sh)
        except Exception:
            time.sleep(2)
    return out


def _splits(sym: str) -> list:
    """[(날짜, 비율)] 2020년 이후 액면분할 (비율 = 분할 후 주식수 / 분할 전)."""
    params = {"period1": int(datetime.datetime(2020, 1, 1).timestamp()), "period2": int(time.time()),
              "interval": "3mo", "events": "split"}
    for attempt in range(3):
        try:
            r = requests.get(f"https://query1.finance.yahoo.com/v8/finance/chart/{sym}", params=params, headers=UA, timeout=20)
            if r.status_code == 429:
                time.sleep(5 * (attempt + 1)); continue
            res = (r.json().get("chart") or {}).get("result") or [{}]
            ev = (res[0].get("events") or {}).get("splits") or {}
            return sorted((datetime.datetime.utcfromtimestamp(int(v["date"])).date().isoformat(),
                           v["numerator"] / v["denominator"]) for v in ev.values() if v.get("denominator"))
        except (requests.RequestException, ValueError, KeyError):
            time.sleep(2)
    return []


def shares_history(sym: str, cik, now_shares) -> list:
    """[(날짜, 분할 보정 발행주식수)] 오래된 순. 캐시 30일."""
    path = os.path.join(SHARES_CACHE, sym + ".json")
    if os.path.exists(path) and time.time() - os.path.getmtime(path) < 30 * 86400:
        with open(path, encoding="utf-8") as f:
            cached = [tuple(x) for x in json.load(f)]
        if cached:
            return cached
    pts = []
    if cik:
        try:
            time.sleep(0.5)  # SEC 초당 10회 제한 (작업자 5개)
            r = requests.get(f"https://data.sec.gov/api/xbrl/companyconcept/CIK{cik:010d}/dei/EntityCommonStockSharesOutstanding.json",
                             headers=SEC_UA, timeout=30)
            if r.ok:
                by_end = {}
                for u in r.json()["units"].get("shares", []):
                    if u["end"] >= "2019-01-01" and u["val"] > 0:
                        by_end[u["end"]] = u["val"]
                pts = sorted(by_end.items())
        except (requests.RequestException, ValueError, KeyError):
            pts = []
    if pts:
        splits = _splits(sym)
        adj = []
        for d, v in pts:
            for sd, ratio in splits:  # 공시일 뒤에 일어난 분할만큼 곱해 지금 기준으로 맞춘다
                if sd > d:
                    v *= ratio
            adj.append((d, v))
        pts = adj
        if now_shares and not (1 / 3 <= pts[-1][1] / now_shares <= 3):
            pts = []  # 단위ㆍ클래스가 어긋난 경우
    if not pts and now_shares:
        pts = [("2019-01-01", now_shares)]
    with open(path, "w", encoding="utf-8") as f:
        json.dump(pts, f)
    return pts


def top_n_breadth(all_closes: dict, shares: dict) -> dict:
    """{날짜: (상승, 하락)} — 그날 시총 상위 TOP_N 종목 기준."""
    import bisect
    by_day = {}
    for sym, closes in all_closes.items():
        pts = shares.get(sym)
        if not pts:
            continue
        ds = [p[0] for p in pts]
        days = sorted(d for d in closes if d >= START.isoformat())
        for a, b in zip(days, days[1:]):
            i = bisect.bisect_right(ds, b) - 1
            sh = pts[max(i, 0)][1]
            by_day.setdefault(b, []).append((closes[b] * sh, closes[b] > closes[a], closes[b] < closes[a]))
    out = {}
    for d, items in by_day.items():
        items.sort(key=lambda x: x[0], reverse=True)
        top = items[:TOP_N]
        out[d] = (sum(1 for x in top if x[1]), sum(1 for x in top if x[2]))
    return out


NASDAQ_CSV = os.path.join(OUT_DIR, "nasdaq.csv")  # fetch_macro.py가 먼저 갱신(거래일 달력으로 씀)


def _read_rows(path: str) -> list:
    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8-sig") as f:
        return list(csv.reader(f))[1:]


def us_market_open() -> bool:
    import zoneinfo
    now = datetime.datetime.now(zoneinfo.ZoneInfo("America/New_York"))
    return now.weekday() < 5 and datetime.time(9, 25) <= now.time() <= datetime.time(16, 20)


def fast_update() -> bool:
    """마지막으로 계산한 날 다음 거래일 하루만 빠졌으면, 나스닥 스크리너 한 번 조회(그날 등락률ㆍ종가 기준 시총)로
    그날 줄만 덧붙인다. 이미 최신이면 아무것도 안 한다. 이틀 이상 비었으면 False(전체 계산으로 메움)."""
    rows = _read_rows(OUT_CSV)
    days = [r[0] for r in _read_rows(NASDAQ_CSV) if r and r[0] >= START.isoformat()]
    if not rows or len(days) < 2:
        return False
    last_done, latest = rows[-1][0], days[-1]
    if last_done >= latest:
        print(f"나스닥 등락주선 이미 최신 ({last_done})")
        return True
    if days[-2] != last_done:
        print(f"나스닥 등락주선 {last_done} 이후 {latest}까지 여러 거래일이 비어 전체 계산으로 메움")
        return False
    if us_market_open():
        print("미국 장중이라 오늘 등락은 확정 전 -> 건너뜀")
        return True
    r = requests.get("https://api.nasdaq.com/api/screener/stocks", params={"exchange": "nasdaq", "download": "true"},
                     headers=UA, timeout=60)
    r.raise_for_status()
    items = []
    for x in r.json()["data"]["rows"]:
        if not re.fullmatch(r"[A-Z]{1,5}", x["symbol"].strip()):
            continue
        try:
            pct = float((x["pctchange"] or "").replace("%", "") or "nan")
            cap = float(x["marketCap"] or 0)
        except ValueError:
            continue
        if pct == pct:
            items.append((cap, pct))
    adv = sum(1 for _, p in items if p > 0)
    dec = sum(1 for _, p in items if p < 0)
    top = sorted(items, key=lambda t: t[0], reverse=True)[:TOP_N]
    adv2, dec2 = sum(1 for _, p in top if p > 0), sum(1 for _, p in top if p < 0)
    line, line2 = int(rows[-1][3]) + adv - dec, int(rows[-1][6]) + adv2 - dec2
    with open(OUT_CSV, "a", encoding="utf-8", newline="") as f:
        csv.writer(f).writerow([latest, adv, dec, line, adv2, dec2, line2])
    print(f"나스닥 등락주선 {latest} 추가 (스크리너 1회): 전체 {adv}↑ {dec}↓ 누적 {line:,} / 상위 {TOP_N} {adv2}↑ {dec2}↓ 누적 {line2:,}")
    return True


def main():
    if "--full" not in sys.argv and fast_update():
        return
    os.makedirs(CACHE, exist_ok=True)
    syms = nasdaq_symbols()
    print(f"나스닥 상장 종목 {len(syms)}개")
    adv, dec = {}, {}
    all_closes = {}
    done = 0
    with cf.ThreadPoolExecutor(WORKERS) as ex:
        for sym, closes in zip(syms, ex.map(update_symbol, syms)):
            all_closes[sym] = closes
            done += 1
            days = sorted(d for d in closes if d >= START.isoformat())
            for a, b in zip(days, days[1:]):
                if closes[b] > closes[a]:
                    adv[b] = adv.get(b, 0) + 1
                elif closes[b] < closes[a]:
                    dec[b] = dec.get(b, 0) + 1
            if done % 500 == 0:
                print(f"  {done}/{len(syms)}")
    # 시총 상위 2,000 기준
    os.makedirs(SHARES_CACHE, exist_ok=True)
    ciks = _sec_ciks()
    now = dict(SCREENER_SHARES)
    if len(now) < len(syms) * 0.8:  # 스크리너 값이 부족하면 Yahoo로 보충
        now.update({k: v for k, v in _yahoo_current_shares(syms).items() if k not in now})
    print(f"발행주식수 이력 수집 (SEC CIK {sum(1 for x in syms if x in ciks)}개, Yahoo 현재 주식수 {len(now)}개)")
    shares = {}
    with cf.ThreadPoolExecutor(5) as ex:
        for sym, pts in zip(syms, ex.map(lambda x: shares_history(x, ciks.get(x), now.get(x)), syms)):
            shares[sym] = pts
    print(f"  주식수 확보 {sum(1 for v in shares.values() if v)}개 (SEC 이력 {sum(1 for v in shares.values() if len(v) > 1)}개)")
    top = top_n_breadth(all_closes, shares)

    days = sorted(set(adv) | set(dec))
    # 휴일에 일부 종목만 잡힌 날 등 표본이 너무 적은 날은 뺀다
    totals = sorted(adv.get(d, 0) + dec.get(d, 0) for d in days)
    median = totals[len(totals) // 2] if totals else 0
    rows, line, line2 = [], 0, 0
    for d in days:
        a, b = adv.get(d, 0), dec.get(d, 0)
        if a + b < median * 0.3:
            continue
        a2, b2 = top.get(d, (0, 0))
        line += a - b
        line2 += a2 - b2
        rows.append((d, a, b, line, a2, b2, line2))
    with open(OUT_CSV, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["date", "adv", "dec", "ad_line", "adv_top", "dec_top", "ad_line_top"])
        w.writerows(rows)
    print(f"나스닥 등락주선 {len(rows)}일 -> {OUT_CSV} (마지막 {rows[-1] if rows else '-'})")


if __name__ == "__main__":
    main()
