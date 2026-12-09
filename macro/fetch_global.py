"""
모니터링 탭: 비트코인ㆍ금 / S&P500 드로다운과 회복 기간 / 글로벌 중앙은행 기준금리와 인상ㆍ인하 기조.

- 비트코인(BTC-USD)ㆍ금 선물(GC=F): Yahoo 일별 종가 -> btc_gold.csv (date, btc, gold)
- S&P500(^GSPC, 1950~) 일별 종가로 고점 대비 하락률(드로다운)과 10% 이상 하락 구간을 계산,
  미국 경기침체 여부는 FRED USREC(NBER 월별)로 표시 -> sp500_drawdown.json
- 중앙은행 기준금리: BIS 정책금리 데이터셋(WS_CBPOL) 월말(2000~) + 일별(최근 2년) -> cb_rates.json
  '기조'는 3개월 전보다 금리가 오른 은행(인상) / 내린 은행(인하) 수로 본다.

사용법: python fetch_global.py
"""
import csv
import datetime
import io
import json
import os

import requests

OUT_DIR = os.path.dirname(os.path.abspath(__file__))
BTC_GOLD_CSV = os.path.join(OUT_DIR, "btc_gold.csv")
DD_JSON = os.path.join(OUT_DIR, "sp500_drawdown.json")
CB_JSON = os.path.join(OUT_DIR, "cb_rates.json")
HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}
YAHOO_URL = "https://query1.finance.yahoo.com/v8/finance/chart/{symbol}"
BIS_URL = "https://stats.bis.org/api/v2/data/dataflow/BIS/WS_CBPOL/1.0/{key}"

# BIS 국가 코드 -> 표시 이름 (주요 선진국 + 주요 신흥국)
BANKS = [("US", "미국"), ("XM", "유로존"), ("GB", "영국"), ("JP", "일본"), ("CA", "캐나다"), ("AU", "호주"),
         ("NZ", "뉴질랜드"), ("CH", "스위스"), ("SE", "스웨덴"), ("NO", "노르웨이"), ("KR", "한국"), ("CN", "중국"),
         ("IN", "인도"), ("BR", "브라질"), ("MX", "멕시코"), ("ID", "인도네시아"), ("ZA", "남아공"), ("TW", "대만")]
ADVANCED = {"US", "XM", "GB", "JP", "CA", "AU", "NZ", "CH", "SE", "NO", "KR"}


def yahoo_closes(symbol: str, start: datetime.date) -> list:
    # 윈도에서는 1970년 이전 timestamp()/utcfromtimestamp()가 실패하므로 직접 계산한다
    epoch = datetime.datetime(1970, 1, 1)
    params = {"period1": int((datetime.datetime.combine(start, datetime.time()) - epoch).total_seconds()),
              "period2": int((datetime.datetime.utcnow() - epoch).total_seconds()), "interval": "1d"}
    r = requests.get(YAHOO_URL.format(symbol=symbol), headers=HEADERS, params=params, timeout=60)
    r.raise_for_status()
    res = r.json()["chart"]["result"][0]
    out = []
    for ts, c in zip(res["timestamp"], res["indicators"]["quote"][0]["close"]):
        if c is not None:
            out.append(((epoch + datetime.timedelta(seconds=ts)).date(), c))
    return out


def fetch_btc_gold() -> int:
    btc = {d: round(c, 2) for d, c in yahoo_closes("BTC-USD", datetime.date(2014, 9, 1))}
    gold = {d: round(c, 2) for d, c in yahoo_closes("GC%3DF", datetime.date(2014, 9, 1))}
    days = sorted(set(btc) | set(gold))
    with open(BTC_GOLD_CSV, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["date", "btc", "gold"])
        for d in days:
            w.writerow([d.isoformat(), btc.get(d, ""), gold.get(d, "")])
    return len(days)


def recession_months() -> set:
    r = requests.get("https://fred.stlouisfed.org/graph/fredgraph.csv?id=USREC", headers=HEADERS, timeout=30)
    r.raise_for_status()
    out = set()
    for line in r.text.strip().splitlines()[1:]:
        d, v = line.split(",", 1)
        if v.strip() == "1":
            out.add(d[:7])
    return out


def drawdown_episodes(px: list, rec: set, threshold: float):
    # 일별 드로다운 + 구간 찾기
    episodes, peak_d, peak_v, cur = [], px[0][0], px[0][1], None
    series = []
    for d, c in px:
        if c >= peak_v:
            if cur:  # 회복
                cur["recovery"] = d
                episodes.append(cur)
                cur = None
            peak_d, peak_v = d, c
        dd = c / peak_v - 1
        series.append((d, dd))
        if dd <= -threshold:
            if not cur:
                cur = {"peak": peak_d, "peak_v": peak_v, "trough": d, "trough_v": c}
            elif c < cur["trough_v"]:
                cur["trough"], cur["trough_v"] = d, c
        elif cur and c < cur["trough_v"]:
            cur["trough"], cur["trough_v"] = d, c
    if cur:
        cur["recovery"] = None
        episodes.append(cur)

    def months(a, b):
        m, out = datetime.date(a.year, a.month, 1), set()
        while m <= b:
            out.add(m.strftime("%Y-%m"))
            m = datetime.date(m.year + (m.month == 12), m.month % 12 + 1, 1)
        return out

    rows = []
    for e in episodes:  # noqa
        rows.append({
            "peak": e["peak"].isoformat(), "trough": e["trough"].isoformat(),
            "recovery": e["recovery"].isoformat() if e["recovery"] else None,
            "depth": round((e["trough_v"] / e["peak_v"] - 1) * 100, 1),
            "days_down": (e["trough"] - e["peak"]).days,
            "days_recover": (e["recovery"] - e["trough"]).days if e["recovery"] else None,
            "days_total": (e["recovery"] - e["peak"]).days if e["recovery"] else None,
            "recession": bool(months(e["peak"], e["trough"]) & rec),
        })

    def avg(xs):
        xs = [x for x in xs if x is not None]
        return round(sum(xs) / len(xs), 1) if xs else None

    summary = {}
    for k, flag in (("recession", True), ("non_recession", False)):
        sel = [r for r in rows if r["recession"] == flag and r["recovery"]]
        summary[k] = {"count": len(sel), "depth": avg([r["depth"] for r in sel]),
                      "days_down": avg([r["days_down"] for r in sel]),
                      "days_recover": avg([r["days_recover"] for r in sel]),
                      "days_total": avg([r["days_total"] for r in sel])}
    return rows, summary, series, peak_d, peak_v


def fetch_drawdown() -> int:
    px = yahoo_closes("%5EGSPC", datetime.date(1950, 1, 1))
    rec = recession_months()
    rows, summary, series, peak_d, peak_v = drawdown_episodes(px, rec, 0.10)
    rows5, summary5, _, _, _ = drawdown_episodes(px, rec, 0.05)
    # 차트용: 주 단위(금요일 기준 마지막 거래일)로 줄인다
    weekly, last_wk = [], None
    for d, dd in series:
        wk = d.isocalendar()[:2]
        if weekly and wk == last_wk:
            weekly[-1] = (d, dd)
        else:
            weekly.append((d, dd))
        last_wk = wk
    weekly[-1] = series[-1]
    last_d, last_dd = series[-1]
    data = {"updated_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M"), "threshold": 10,
            "current": {"date": last_d.isoformat(), "close": round(px[-1][1], 2), "drawdown": round(last_dd * 100, 2),
                        "peak": peak_d.isoformat(), "peak_close": round(peak_v, 2)},
            "summary": summary, "episodes": rows, "summary5": summary5, "episodes5": rows5,
            "series": [[d.isoformat(), round(dd * 100, 2)] for d, dd in weekly]}
    with open(DD_JSON, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False)
    return len(rows)


def bis_rows(freq: str, start: str) -> dict:
    key = freq + "." + "+".join(c for c, _ in BANKS)
    r = requests.get(BIS_URL.format(key=key), params={"startPeriod": start, "format": "csv"}, headers=HEADERS, timeout=120)
    r.raise_for_status()
    out = {}
    for row in csv.DictReader(io.StringIO(r.text)):
        v = row.get("OBS_VALUE", "")
        if v in ("", "NaN"):
            continue
        out.setdefault(row["REF_AREA"], []).append((row["TIME_PERIOD"], float(v)))
    for k in out:
        out[k].sort()
    return out


def fetch_cb_rates() -> int:
    monthly = bis_rows("M", "2000-01")
    start = (datetime.date.today() - datetime.timedelta(days=730)).isoformat()
    daily = bis_rows("D", start)
    banks = []
    for code, name in BANKS:
        m = monthly.get(code, [])
        dl = daily.get(code, [])
        if not m and not dl:
            continue
        # 금리 변경 시점 (일별)
        changes = [{"date": d, "from": p, "to": v} for (pd_, p), (d, v) in zip(dl, dl[1:]) if abs(v - p) > 1e-9]
        last = dl[-1] if dl else (m[-1][0] + "-28", m[-1][1])
        ref = datetime.date.fromisoformat(last[0])

        def ago(days):
            t = (ref - datetime.timedelta(days=days)).isoformat()
            prev = [v for d, v in dl if d <= t]
            return prev[-1] if prev else None
        r3, r6, r12 = ago(91), ago(182), ago(365)
        banks.append({"code": code, "name": name, "advanced": code in ADVANCED,
                      "monthly": [[d, v] for d, v in m], "last_date": last[0], "rate": last[1],
                      "chg3m": round(last[1] - r3, 2) if r3 is not None else None,
                      "chg6m": round(last[1] - r6, 2) if r6 is not None else None,
                      "chg12m": round(last[1] - r12, 2) if r12 is not None else None,
                      "last_change": changes[-1] if changes else None, "changes": changes[-12:]})
    # 기조 지수: 월마다 3개월 전보다 오른 은행 / 내린 은행 비율(%)
    months = sorted({d for b in banks for d, _ in b["monthly"]})
    diffusion = []
    for i, mo in enumerate(months):
        if i < 3:
            continue
        up = dn = n = 0
        for b in banks:
            mm = dict((d, v) for d, v in b["monthly"])
            a, p = mm.get(mo), mm.get(months[i - 3])
            if a is None or p is None:
                continue
            n += 1
            up += a > p + 1e-9
            dn += a < p - 1e-9
        if n:  # 아직 다 발표되지 않은 최근 달은 아래에서 뺀다
            diffusion.append([mo, round(up / n * 100, 1), round(dn / n * 100, 1), n])
    nmax = max((x[3] for x in diffusion), default=0)
    while diffusion and diffusion[-1][3] < nmax * 0.85:
        diffusion.pop()
    data = {"updated_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M"), "banks": banks, "diffusion": diffusion,
            "source": "BIS Central bank policy rates (WS_CBPOL)"}
    with open(CB_JSON, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False)
    return len(banks)


def main():
    import sys
    fails = 0
    for label, fn in (("비트코인ㆍ금", fetch_btc_gold), ("S&P500 드로다운 구간", fetch_drawdown), ("중앙은행 기준금리", fetch_cb_rates)):
        try:
            print(f"{label} {fn()}건")
        except Exception as e:
            fails += 1
            print(f"{label} 실패: {e}")
    sys.exit(1 if fails else 0)


if __name__ == "__main__":
    main()
