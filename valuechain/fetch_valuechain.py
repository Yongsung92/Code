"""
밸류체인 탭용 시세 수집: companies.csv(chain=후공정 밸류체인/테크 플랫폼 등, segment=그 안의 분야)의 기업별 시가총액ㆍ52주 고점/저가ㆍ최근/다음 실적 발표일을 모아
valuechain.json에 쓴다. 시가총액은 원화(억원)로 환산해 같은 분야 안에서 비교할 수 있게 한다. 현재가ㆍPER은 수집하지 않는다.

출처
  - 한국 종목(6자리 코드): 네이버 증권 모바일 API (m.stock.naver.com)
  - 해외 종목(로이터 코드, 예: KLAC.O / 6857.T / ONTO.K): 네이버 해외주식 API (api.stock.naver.com)
  - 네이버에 없는 종목(대만 2360.TW / 6223.TWO, 이탈리아 TPRO.MI 등): Yahoo 시세 API (Yahoo 심볼을 naver_code에 적는다)
  - 환율(원화 환산): Yahoo 일봉 (USDKRW=X 등)

기업을 추가하려면 companies.csv에 한 줄 넣고(실적 요약을 챙길 기업은 summary=Y) `python run.py valuechain`(또는 이 파일)을 실행하면 된다.
해외 기업은 earnings/summary/에 실적 콜 요약이 하나라도 있으면 CSV가 비어 있어도 summary=Y로 본다(새 분기 '요약 대기' 알림 대상).
"""
import csv
import datetime
import glob
import json
import os
import re
import threading
import time

import requests

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CSV_PATH = os.path.join(BASE_DIR, "companies.csv")
OUT_PATH = os.path.join(BASE_DIR, "valuechain.json")
SUMMARY_DIR = os.path.join(os.path.dirname(BASE_DIR), "earnings", "summary")
UA = {"User-Agent": "Mozilla/5.0"}

_fx_cache = {}
_fx_lock = threading.Lock()


def fx_to_krw(ccy: str):
    if ccy in ("KRW", "원", ""):
        return 1.0
    if ccy not in _fx_cache:
        r = requests.get(f"https://query1.finance.yahoo.com/v8/finance/chart/{ccy}KRW=X",
                         params={"range": "5d", "interval": "1d"}, headers=UA, timeout=20)
        r.raise_for_status()
        _fx_cache[ccy] = r.json()["chart"]["result"][0]["meta"]["regularMarketPrice"]
    return _fx_cache[ccy]


def _num(s):
    if s is None:
        return None
    m = re.search(r"-?[\d,]+(?:\.\d+)?", str(s))
    return float(m.group(0).replace(",", "")) if m else None


def _derived(price, high52, low52) -> dict:
    """현재가는 저장하지 않고, 대시보드용 52주 고점 대비ㆍ저가 대비ㆍ신저가 여부만 계산한다."""
    out = {}
    if price is not None and high52:
        out["high52_drop_pct"] = round((price / high52 - 1) * 100, 1)
    if price is not None and low52:
        out["low52_gap_pct"] = round((price / low52 - 1) * 100, 1)
        # 52주 최저가 대비 20% 미만 상승이면 '52주 신저가'권으로 분류
        out["at_low52"] = bool(price < low52 * 1.20)
    return out


def _parse_cap(text: str):
    """'3조 4,400억' / '1,843억 USD' / '18.6억 USD' -> (억 단위 숫자, 통화)."""
    t = (text or "").replace(",", "").strip()
    ccy = "KRW"
    m = re.search(r"([A-Z]{3})$", t)
    if m:
        ccy = m.group(1)
        t = t[:m.start()].strip()
    jo = re.search(r"([\d.]+)\s*조", t)
    eok = re.search(r"([\d.]+)\s*억", t)
    if not jo and not eok:
        return None, ccy
    return (float(jo.group(1)) * 10000 if jo else 0) + (float(eok.group(1)) if eok else 0), ccy


def fetch_kr(code: str) -> dict:
    d = requests.get(f"https://m.stock.naver.com/api/stock/{code}/integration", headers=UA, timeout=15).json()
    info = {x.get("code"): x.get("value") for x in d.get("totalInfos", [])}
    cap, ccy = _parse_cap(info.get("marketValue"))
    high52, low52 = _num(info.get("highPriceOf52Weeks")), _num(info.get("lowPriceOf52Weeks"))
    # integration의 lastClosePrice는 '전일' 종가라 하루 늦다 -> 시가총액과 같은 기준인 basic의 최근 종가를 쓴다
    basic = requests.get(f"https://m.stock.naver.com/api/stock/{code}/basic", headers=UA, timeout=15).json()
    return {"currency": "KRW", "cap_eok": cap, "cap_ccy": ccy, "high52": high52, "low52": low52,
            **_derived(_num(basic.get("closePrice")), high52, low52)}


def fetch_world(code: str) -> dict:
    d = requests.get(f"https://api.stock.naver.com/stock/{code}/basic", headers=UA, timeout=15).json()
    if not d.get("closePrice"):
        raise RuntimeError("네이버 해외주식에 없는 코드")
    info = {x.get("code"): x.get("value") for x in d.get("stockItemTotalInfos", [])}
    cap, ccy = _parse_cap(info.get("marketValue"))
    price_ccy = (d.get("currencyType") or {}).get("code") or ccy
    high52, low52 = _num(info.get("highPriceOf52Weeks")), _num(info.get("lowPriceOf52Weeks"))
    return {"currency": price_ccy, "cap_eok": cap, "cap_ccy": ccy, "high52": high52, "low52": low52,
            **_derived(_num(d.get("closePrice")), high52, low52)}


_yahoo = {}


def _yahoo_session():
    """Yahoo quote API는 쿠키+crumb이 있어야 열린다."""
    if not _yahoo:
        sess = requests.Session()
        sess.headers["User-Agent"] = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120 Safari/537.36"
        sess.get("https://fc.yahoo.com", timeout=15)
        _yahoo["s"] = sess
        _yahoo["crumb"] = sess.get("https://query2.finance.yahoo.com/v1/test/getcrumb", timeout=15).text.strip()
    return _yahoo["s"], _yahoo["crumb"]


def fetch_yahoo(code: str) -> dict:
    """네이버에 없는 종목(대만 .TW/.TWO, 이탈리아 .MI 등): Yahoo 시세 API."""
    sess, crumb = _yahoo_session()
    res = sess.get("https://query2.finance.yahoo.com/v7/finance/quote",
                   params={"symbols": code, "crumb": crumb}, timeout=20).json()["quoteResponse"]["result"]
    if not res:
        raise RuntimeError("Yahoo에도 없는 코드")
    q = res[0]
    high52, low52 = q.get("fiftyTwoWeekHigh"), q.get("fiftyTwoWeekLow")
    return {"currency": q.get("currency"), "cap_eok": q["marketCap"] / 1e8 if q.get("marketCap") else None,
            "cap_ccy": q.get("currency"), "high52": high52, "low52": low52,
            **_derived(q.get("regularMarketPrice"), high52, low52)}


def _tickers_with_call() -> set:
    """실적 콜 요약이 있는 티커 (첫 줄이 [탐방]ㆍ[영상] 같은 꼬리표면 실적 콜이 아니다)."""
    found = set()
    for path in glob.glob(os.path.join(SUMMARY_DIR, "*.txt")):
        m = re.fullmatch(r"(.+)_\d{4}-\d{2}-\d{2}(_\d+)?\.txt", os.path.basename(path))
        if not m or m.group(1) in found:
            continue
        with open(path, encoding="utf-8-sig") as f:
            if not re.fullmatch(r"\[.+?\]", f.readline().strip()):
                found.add(m.group(1))
    return found


def main() -> int:
    with open(CSV_PATH, encoding="utf-8-sig", newline="") as f:
        rows = [r for r in csv.DictReader(f) if r.get("name")]
    out, failed, codes = [], [], []
    with_call = _tickers_with_call()
    _yahoo_session()  # 스레드마다 따로 만들지 않게 미리

    def quote(r):
        """시세 조회 (동시 8개). 반환 (item, code, 메시지, 실패했나)."""
        code = (r.get("naver_code") or r.get("ticker") or "").strip()
        item = {k: (r.get(k) or "").strip() for k in ("chain", "segment", "name", "country", "ticker", "product", "summary")}
        if item["country"] != "한국" and item["ticker"] in with_call:
            item["summary"] = "Y"
        m = re.fullmatch(r"(\d+)\.TWO?", code)  # 실적 탭 코드 (TSMC: 티커 TSM, 실적은 MOPS 2330)
        item["fin_code"] = m.group(1) if m else r.get("ticker", "")
        try:
            if re.fullmatch(r"\d{4}[0-9A-Z]\d", code):
                q = fetch_kr(code)
            else:
                try:
                    q = fetch_world(code)
                except Exception:
                    q = fetch_yahoo(code)  # 네이버 해외주식에 없으면 Yahoo
            with _fx_lock:
                rate = fx_to_krw(q["cap_ccy"]) if q.get("cap_eok") else None
            q["cap_krw_eok"] = round(q["cap_eok"] * rate) if rate else None
            item.update(q)
            return item, code, f"  {r['name']:<20} 시총 {q['cap_krw_eok'] or 0:>12,}억원  {q.get('currency') or ''}", False
        except Exception as e:
            return item, code, f"  {r['name']}: 조회 실패 {e}", True

    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=8) as pool:
        for (item, code, msg, bad), r in zip(pool.map(quote, rows), rows):  # 결과는 csv 순서 그대로
            print(msg)
            if bad:
                failed.append(r["name"])
            out.append(item)
            codes.append(code)
    print("실적 발표일 조회")
    try:
        import earnings_dates
        sess, crumb = _yahoo_session()
        earnings_dates.add_dates(out, codes, sess, crumb)
    except Exception as e:
        print(f"  실적 발표일 조회 실패: {e}")
    with open(OUT_PATH, "w", encoding="utf-8") as f:
        json.dump({"updated_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M"),
                   "fx": {k: round(v, 4) for k, v in _fx_cache.items()}, "companies": out},
                  f, ensure_ascii=False, indent=1)
    print(f"밸류체인 {len(out)}개 기업 -> {OUT_PATH}" + (f" (실패: {', '.join(failed)})" if failed else ""))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
