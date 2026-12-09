"""
밸류체인 기업별 최근 실적 발표일 / 다음 실적 발표일.

출처 (위에서부터 우선)
  - 미국 상장(ADR 포함): Nasdaq API (최근 = earnings-surprise 표 첫 행, 다음 = 공지된 Earnings Date)
  - 한국: DART 거래소공시 '영업(잠정)실적' 공시일 (없으면 최근 정기보고서 접수일),
          다음 = 앞으로 열릴 실적발표 기업설명회(IR) (dart/ir_events.csv)
  - 중국 A주: Eastmoney 정기보고서 예약 공시일(预约披露)
  - 공통 보충: Yahoo quote의 earningsTimestamp* (다음 날짜는 회사가 공지한 것만, 추정일은 비움)
"""
import csv
import datetime
import os
import re
import sys

import requests

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(BASE_DIR)
UA = {"User-Agent": "Mozilla/5.0"}
STALE_DAYS = 200  # 이보다 오래된 '최근 발표일'은 Yahoo의 낡은 값으로 보고 버린다


def yahoo_symbols(code: str) -> list:
    if re.fullmatch(r"\d{4}[0-9A-Z]\d", code):
        return [code + ".KS", code + ".KQ"]
    m = re.fullmatch(r"([A-Z]+)\.(O|K|N|A)", code)  # 네이버 로이터 코드의 미국 거래소 접미사
    return [m.group(1) if m else code]


def is_us_listed(sym: str) -> bool:
    return bool(re.fullmatch(r"[A-Z]+", sym))


def _d(ts):
    return datetime.datetime.utcfromtimestamp(ts).date() if ts else None


def yahoo_dates(sess, crumb, symbols: list) -> dict:
    """{symbol: (최근, 다음, 다음이_예상인가)}"""
    out, today = {}, datetime.date.today()
    for i in range(0, len(symbols), 40):
        res = sess.get("https://query2.finance.yahoo.com/v7/finance/quote",
                       params={"symbols": ",".join(symbols[i:i + 40]), "crumb": crumb},
                       timeout=30).json()["quoteResponse"]["result"]
        for q in res:
            ds = {_d(q.get(k)) for k in ("earningsTimestamp", "earningsTimestampStart", "earningsTimestampEnd")} - {None}
            past = [d for d in ds if d < today and (today - d).days <= STALE_DAYS]
            fut = [d for d in ds if d > today]
            out[q["symbol"]] = (max(past) if past else None, min(fut) if fut else None,
                                bool(q.get("isEarningsDateEstimate")))
    return out


def _fec():
    sys.path.insert(0, os.path.join(ROOT, "earnings"))
    import fetch_earnings_calendar as fec
    return fec


def nasdaq_recent(tickers: set) -> dict:
    """Nasdaq 일별 실적 캘린더(최근 7일, 오늘 제외)에 나온 발표일 {ticker: date}.
    발표가 끝나면 'Earnings Date' 공지는 곧 사라지고 earnings-surprise 표는 EPS 집계 뒤에야
    갱신돼 그 사이 며칠간 최근 발표일이 이전 분기로 남는다 - 이 캘린더로 그 틈을 메운다."""
    try:
        return _fec().fetch_recent_reported_dates(tickers)
    except Exception as e:
        print(f"  Nasdaq 일별 실적 캘린더 조회 실패: {e}")
        return {}


def nasdaq_dates(ticker: str, recent: str = ""):
    fec = _fec()
    last, nxt = "", ""
    try:
        last = fec.fetch_last_report_date(ticker)
    except Exception:
        pass
    try:
        nxt = fec.fetch_next_date(ticker)
    except Exception:
        pass
    today = datetime.date.today().isoformat()
    if nxt and nxt < today:  # (한국 시간 기준 오늘 발표 예정분은 아직 미국 발표 전일 수 있어 제외) 발표가 끝난 날짜가 아직 'Earnings Date'로 남아 있는 경우
        last, nxt = max(last, nxt), ""
    if recent and recent > last:
        last = recent
        if nxt and nxt <= recent:  # 이미 지난 발표일이 다음 발표일로 남아 있는 경우
            nxt = ""
    return last or None, nxt or None


def eastmoney_dates(code: str):
    r = requests.get("https://datacenter-web.eastmoney.com/api/data/v1/get",
                     params={"reportName": "RPT_PUBLIC_BS_APPOIN", "columns": "ALL",
                             "filter": f'(SECURITY_CODE="{code}")', "sortColumns": "REPORT_DATE",
                             "sortTypes": "-1", "pageSize": "4"}, headers=UA, timeout=20).json()
    rows = (r.get("result") or {}).get("data") or []
    today = datetime.date.today().isoformat()
    last = max((x["ACTUAL_PUBLISH_DATE"][:10] for x in rows if x.get("ACTUAL_PUBLISH_DATE")), default=None)
    fut = [(x.get("THIRD_CHANGE_DATE") or x.get("SECOND_CHANGE_DATE") or x.get("FIRST_CHANGE_DATE")
            or x.get("FIRST_APPOINT_DATE") or "")[:10] for x in rows if not x.get("ACTUAL_PUBLISH_DATE")]
    fut = [d for d in fut if d and d > today]
    return last, (min(fut) if fut else None)


def _dart():
    sys.path.insert(0, os.path.join(ROOT, "financials"))
    sys.path.insert(0, os.path.join(ROOT, "dart"))
    import fetch_financials as ff
    from insider_buy_tracker import get_api_key
    return ff, get_api_key()


def kr_last_date(ff, key, code: str):
    corp = ff.corp_code_of(key, code)
    bgn = (datetime.date.today() - datetime.timedelta(days=150)).strftime("%Y%m%d")
    lst = ff.dart_json(key, "list.json", {"corp_code": corp, "bgn_de": bgn, "page_count": 100}).get("list") or []
    prelim = [f["rcept_dt"] for f in lst if re.search(r"잠정\)?\s*실적", f["report_nm"])]
    periodic = [f["rcept_dt"] for f in lst if re.search(r"(분기|반기|사업)보고서", f["report_nm"])
                and "첨부" not in f["report_nm"]]
    d = max(prelim, default=None) or max(periodic, default=None)
    return f"{d[:4]}-{d[4:6]}-{d[6:]}" if d else None


def kr_next_ir() -> dict:
    """{종목코드: 앞으로 열릴 실적발표 IR 개최일}"""
    path = os.path.join(ROOT, "dart", "ir_events.csv")
    out, today = {}, datetime.date.today().isoformat()
    if not os.path.exists(path):
        return out
    with open(path, encoding="utf-8-sig", newline="") as f:
        for r in csv.DictReader(f):
            d = r.get("개최일") or ""
            text = (r.get("목적") or "") + (r.get("주요내용") or "")
            if d > today and re.search(r"실적|결산", text):
                c = r["종목코드"]
                out[c] = min(out.get(c, d), d)
    return out


def add_dates(items: list, codes: list, sess, crumb) -> None:
    """items[i]에 last_earnings / next_earnings / next_earnings_estimate / earnings_src를 채운다."""
    syms = sorted({s for c in codes for s in yahoo_symbols(c)})
    try:
        yd = yahoo_dates(sess, crumb, syms)
    except Exception as e:
        print(f"  Yahoo 실적일 조회 실패: {e}")
        yd = {}
    try:
        ff, key = _dart()
    except Exception as e:
        print(f"  DART 키 없음 (한국 최근 발표일 생략): {e}")
        ff = key = None
    ir = kr_next_ir()
    recent = nasdaq_recent({s for c in codes for s in yahoo_symbols(c)[:1] if is_us_listed(s)})

    def one(pair):  # 기업 하나 (동시 8개로 돌린다)
        it, code = pair
        y = next((yd[s] for s in yahoo_symbols(code) if s in yd), (None, None, False))
        last, nxt, est = (y[0].isoformat() if y[0] else None), (y[1].isoformat() if y[1] else None), y[2]
        src = "Yahoo"
        sym = yahoo_symbols(code)[0]
        try:
            if is_us_listed(sym):
                nl, nn = nasdaq_dates(sym, recent.get(sym, ""))
                if nl or nn:
                    src = "Nasdaq"
                last = nl or last
                if nn:
                    nxt, est = nn, False
            elif re.fullmatch(r"\d{4}[0-9A-Z]\d", code) and ff:
                last = kr_last_date(ff, key, code) or last
                src = "DART"
                if code in ir:
                    nxt, est = ir[code], False
            elif re.fullmatch(r"\d{6}\.S[SZ]", code):
                el, en = eastmoney_dates(code[:6])
                last = el or last
                if en:
                    nxt, est = en, False
                src = "Eastmoney"
        except Exception as e:
            print(f"  {it.get('name')}: 실적일 조회 실패 {e}")
        if est:  # 회사가 공지하지 않은 추정일(Yahoo 예상)은 비운다
            nxt, est = None, False
        it.update({"last_earnings": last, "next_earnings": nxt,
                   "next_earnings_estimate": bool(nxt and est), "earnings_src": src})
        return f"  {it.get('name'):<20} 최근 {last or '-'}  다음 {nxt or '-'}{' (예상)' if nxt and est else ''}  [{src}]"

    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=8) as pool:
        for line in pool.map(one, list(zip(items, codes))):
            print(line)
