"""
해외 종목이 섞인 글로벌 ETF의 비중 계산.

KRX PDF는 해외 종목의 평가금액(VALU_AMT)과 모든 종목의 비중(COMPST_RTO)을 "-"로 준다.
그래서 국내 종목은 KRX 평가금액, 해외 종목은 1CU 주식수 x 전 거래일 현지 종가 x 원화 환율로
평가금액을 계산하고, 비중 = 종목 평가금액 / (주식 평가금액 합계 + 원화현금)으로 채운다.
  - '설정현금액'(CASH...)은 설정·환매용 현금이라 분모에서 뺀다.
  - 선물(NQZ6 등)은 명목금액이라 비중을 계산하지 않는다(비워 둠).
  - 시세를 못 찾은 종목은 비워 둔다(그날 분모에서도 빠짐).
계산해 채운 행은 calc 열에 "Y"를 적는다.

ISIN -> Yahoo 심볼은 Yahoo 검색으로 찾아 isin_yahoo.json에 저장한다.
잘못 잡힌 종목은 이 파일을 직접 고치면 된다(다음 실행부터 그 값을 쓴다).
"""
import datetime
import json
import os
import re
import time

import requests

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
MAP_PATH = os.path.join(BASE_DIR, "isin_yahoo.json")
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120 Safari/537.36"}
OTC = {"PNK", "OTC", "OQB", "OQX", "OBB"}
US_EXCHANGES = {"NMS", "NYQ", "NGM", "NCM", "ASE", "PCX", "BTS", "NAS", "NYS"}
# 시세를 더 이상 구할 수 없어 비중 계산에서 제외하는 종목. 원자료(KRX 구성종목 행)는 보존한다.
SKIP_ISINS = {
    "US86745K1043",  # SUNNOVA ENERGY INTERNATIONAL INC (Yahoo NOVA 404)
}
ISIN_RE = re.compile(r"[A-Z]{2}[A-Z0-9]{9}\d")


def is_cash(code: str, name: str) -> bool:
    return code.startswith(("KRD", "CASH")) or bool(re.search("현금|예금", name))


def is_domestic(code: str) -> bool:
    return bool(re.fullmatch(r"[0-9][0-9A-Z]{5}", code))


def _num(v):
    s = str(v or "").replace(",", "").strip()
    try:
        return float(s)
    except ValueError:
        return None


def yahoo_symbol(isin: str, name: str):
    """ISIN으로 Yahoo 검색. 장외(OTC) 시세는 빼고 첫 결과를 쓴다(ADR이 아닌 원주 ISIN은 보통 본국 상장이 먼저 나온다)."""
    for q in (isin, name):
        r = requests.get("https://query2.finance.yahoo.com/v1/finance/search",
                         params={"q": q, "quotesCount": 8, "newsCount": 0}, headers=UA, timeout=20)
        if r.status_code != 200:
            continue
        quotes = [x for x in r.json().get("quotes", []) if x.get("quoteType") in ("EQUITY", "ETF") and x.get("exchange") not in OTC]
        if isin.startswith("US"):  # 미국 ISIN(ADR 포함)은 미국 거래소 시세 (빈 TSFA.VI 같은 유럽 2차 상장 대신)
            us = [x for x in quotes if x.get("exchange") in US_EXCHANGES]
            quotes = us or quotes
        if quotes:
            return quotes[0]["symbol"]
        time.sleep(0.3)
    return None


def daily_close(symbol: str, start: datetime.date):
    """{날짜: 종가(분할 미조정 원래 가격)}, 통화"""
    r = requests.get(f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}",
                     params={"period1": int(datetime.datetime.combine(start, datetime.time()).timestamp()),
                             "period2": int(time.time()), "interval": "1d", "events": "split"},
                     headers=UA, timeout=30)
    r.raise_for_status()
    res = r.json()["chart"]["result"][0]
    offset = res["meta"].get("gmtoffset", 0)
    splits = [(int(e["date"]), e["numerator"] / e["denominator"]) for e in (res.get("events", {}).get("splits") or {}).values()]
    out = {}
    for ts, close in zip(res.get("timestamp") or [], res["indicators"]["quote"][0].get("close") or []):
        if close is None:
            continue
        factor = 1.0
        for sts, ratio in splits:  # chart 종가는 분할 소급 조정돼 있어 그 시점 실제 가격으로 되돌린다 (PDF 주식수도 그 시점 기준)
            if sts > ts:
                factor *= ratio
        out[datetime.datetime.utcfromtimestamp(ts + offset).date()] = close * factor
    return out, (res["meta"].get("currency") or "").upper()


def fx_series(ccy: str, start: datetime.date) -> dict:
    """{날짜: 1{ccy}당 원화}. Yahoo의 DKKKRW=X처럼 직접 환율 이력이 비어 있으면 달러 경유로 계산한다."""
    direct, _ = daily_close(f"{ccy}KRW=X", start)
    if len(direct) >= 20 or ccy == "USD":
        return direct
    usdkrw, _ = daily_close("KRW=X", start)
    usdccy, _ = daily_close(f"{ccy}=X", start)  # 1달러당 ccy
    return {d: usdkrw[d] / v for d, v in usdccy.items() if d in usdkrw and v}


def _before(series: dict, day: datetime.date):
    """day 전날까지 중 가장 최근 값 (PDF 날짜 D는 전 거래일 종가 기준)"""
    best = None
    for d in series:
        if d < day and (best is None or d > best):
            best = d
    return series[best] if best and (day - best).days <= 7 else None


def fill_weights(rows_by_date: dict, only_unfinalized: bool = True) -> int:
    """rows_by_date {YYYYMMDD: [row]}의 비중 "-"인 날짜에 평가금액·비중을 채운다. 채운 날짜 수를 반환."""
    def need(rows):
        return sum(1 for r in rows if str(r.get("COMPST_RTO", "")).strip() == "-") / max(len(rows), 1) >= 0.5

    dates = sorted(d for d, rows in rows_by_date.items() if not only_unfinalized or need(rows) or any(r.get("calc") == "Y" for r in rows))
    if not dates:
        return 0
    mapping = json.load(open(MAP_PATH, encoding="utf-8")) if os.path.exists(MAP_PATH) else {}
    foreign = {}
    for d in dates:
        for r in rows_by_date[d]:
            code, name = r["COMPST_ISU_CD"], r["COMPST_ISU_NM"]
            if (not is_cash(code, name) and not is_domestic(code)
                    and code not in SKIP_ISINS and ISIN_RE.fullmatch(code)):
                foreign[code] = name
    for isin, name in sorted(foreign.items()):
        if isin not in mapping:
            mapping[isin] = {"name": name, "symbol": yahoo_symbol(isin, name)}
            print(f"  ISIN {isin} {name} -> {mapping[isin]['symbol']}")
            time.sleep(0.3)
    with open(MAP_PATH, "w", encoding="utf-8") as f:
        json.dump(mapping, f, ensure_ascii=False, indent=1, sort_keys=True)

    start = datetime.date(int(dates[0][:4]), int(dates[0][4:6]), int(dates[0][6:])) - datetime.timedelta(days=10)
    prices, ccy = {}, {}
    for isin in foreign:
        sym = (mapping.get(isin) or {}).get("symbol")
        if not sym:
            continue
        try:
            prices[isin], ccy[isin] = daily_close(sym, start)
        except Exception as e:
            print(f"  {sym} 시세 실패: {e}")
        time.sleep(0.2)
    fx = {"KRW": None}
    for c in sorted(set(ccy.values()) - {"KRW", ""}):
        base, mult = (c, 1.0)
        if c in ("GBP", "GBX", "GBPENCE"):  # 런던 시세는 펜스
            base, mult = "GBP", (0.01 if c != "GBP" else 1.0)
        if c == "ILA":
            base, mult = "ILS", 0.01
        try:
            fx[c] = (fx_series(base, start), mult)
        except Exception as e:
            print(f"  환율 {base}KRW 실패: {e}")

    filled = 0
    for d in dates:
        day = datetime.date(int(d[:4]), int(d[4:6]), int(d[6:]))
        rows = rows_by_date[d]
        values = {}
        cash = 0.0
        for i, r in enumerate(rows):
            code, name = r["COMPST_ISU_CD"], r["COMPST_ISU_NM"]
            if is_cash(code, name):
                if code.startswith("KRD"):
                    cash += _num(r.get("COMPST_AMT")) or 0
                continue
            sh = _num(r.get("COMPST_ISU_CU1_SHRS"))
            if not sh:
                continue
            if is_domestic(code):
                v = _num(r.get("VALU_AMT"))
            elif code in prices and ccy.get(code) in fx:
                p = _before(prices[code], day)
                if ccy[code] == "KRW":
                    rate = 1.0
                else:
                    series, mult = fx[ccy[code]]
                    rate = _before(series, day)
                    rate = rate * mult if rate else None
                v = sh * p * rate if p and rate else None
            else:
                v = None
            if v:
                values[i] = v
        total = sum(values.values()) + cash
        if not values or total <= 0:
            continue
        for i, r in enumerate(rows):
            code, name = r["COMPST_ISU_CD"], r["COMPST_ISU_NM"]
            if i in values:
                if not is_domestic(code):
                    r["VALU_AMT"] = f"{values[i]:,.0f}"
                r["COMPST_RTO"] = f"{values[i] / total * 100:.2f}"
                r["calc"] = "Y"
            elif code.startswith("KRD"):
                r["COMPST_RTO"] = f"{cash / total * 100:.2f}"
                r["calc"] = "Y"
        filled += 1
    return filled
