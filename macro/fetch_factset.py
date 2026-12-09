"""
모니터링 탭: S&P500 이익 지표 (FactSet Earnings Insight 주간 보고서에서 추출).

FactSet은 매주 금요일(휴일이면 그 전날) 무료 공개 PDF 'Earnings Insight'를 낸다. 본문 텍스트의
핵심 수치(분기ㆍ연간 이익 증가율 전망, 12개월 선행 P/E, 가이던스, 서프라이즈 비율, 목표가)만 뽑아
factset.csv에 주마다 한 줄씩 쌓는다. 처음 실행하면 최근 2년치를 거슬러 받는다. PDF는 저장하지 않는다.
12개월 선행 EPS는 본문에 숫자가 없어 '종가 / 선행 P/E'로 계산한다.

사용법: python fetch_factset.py [--weeks 104]
"""
import csv
import datetime
import io
import os
import re
import sys

import requests

OUT_DIR = os.path.dirname(os.path.abspath(__file__))
OUT_CSV = os.path.join(OUT_DIR, "factset.csv")
URL = ("https://advantage.factset.com/hubfs/Website/Resources%20Section/Research%20Desk/"
       "Earnings%20Insight/EarningsInsight_{d}.pdf")
HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}
FIELDS = ["date", "q_label", "q_growth", "cy_label", "cy_growth", "ny_label", "ny_growth", "fwd_pe", "pe_5y", "pe_10y",
          "ttm_pe", "neg_guidance", "pos_guidance", "eps_beat", "rev_beat", "target", "close", "fwd_eps",
          "qtd_price", "qtd_fwd_eps", "url"]
MONTHS = {m: i + 1 for i, m in enumerate(["January", "February", "March", "April", "May", "June", "July", "August",
                                           "September", "October", "November", "December"])}


def pdf_text(data: bytes, pages: int = 16) -> str:
    import pypdf
    r = pypdf.PdfReader(io.BytesIO(data))
    t = "\n".join(p.extract_text() or "" for p in r.pages[:pages])
    # PDF 추출에서 숫자 사이에 끼는 공백 제거 ("1 9.1" -> "19.1", "Q 4" -> "Q4")
    t = re.sub(r"\s+", " ", t)
    for _ in range(2):
        t = re.sub(r"(\d) (?=\d[\d,]*\.\d)", r"\1", t)   # "1 9.1" -> "19.1"
        t = re.sub(r"(\d) (?=\d{0,2},\d{3})", r"\1", t)   # "1 3,356" -> "13,356"
        t = re.sub(r"(\d\.) (?=\d)", r"\1", t)            # "6. 9%" -> "6.9%"
    t = re.sub(r"\bQ (\d)", r"Q\1", t)
    t = re.sub(r"(\d+) -month", r"\1-month", t)
    return t


def num(s):
    return float(s.replace(",", "")) if s not in (None, "") else None


def parse(t: str) -> dict:
    out = {}
    m = re.search(r"(January|February|March|April|May|June|July|August|September|October|November|December) (\d{1,2}), (\d{4})", t)
    if m:
        out["date"] = datetime.date(int(m.group(3)), MONTHS[m.group(1)], int(m.group(2))).isoformat()
    for pat in [r"For (Q\d \d{4}),? the (?:estimated|blended) \(year-over-year\) earnings growth rate for the S&P 500 is (-?\d+(?:\.\d+)?)%",
                r"(?:estimated|blended) \(year-over-year\) earnings growth rate for (?:the S&P 500 for )?(Q\d \d{4}) is (-?\d+(?:\.\d+)?)%"]:
        m = re.search(pat, t)
        if m:
            out["q_label"], out["q_growth"] = m.group(1), num(m.group(2))
            break
    cys = []
    for m in re.finditer(r"For CY ?(\d{4}),[^.%]*?earnings(?: growth)?(?: rate)? of (-?\d+(?:\.\d+)?)%", t):
        if m.group(1) not in [c[0] for c in cys]:
            cys.append((m.group(1), num(m.group(2))))
    cys.sort()
    if cys:
        out["cy_label"], out["cy_growth"] = cys[0]
    if len(cys) > 1:
        out["ny_label"], out["ny_growth"] = cys[1]
    m = re.search(r"forward 12-month P/E ratio (?:for the S&P 500 )?is (\d+(?:\.\d+)?)", t)
    if m:
        out["fwd_pe"] = num(m.group(1))
        rest = t[m.end():m.end() + 400]
        a5 = re.search(r"5 ?-year average(?: of)? \(?(\d+(?:\.\d+)?)", rest)
        a10 = re.search(r"10 ?-year average(?: of)? \(?(\d+(?:\.\d+)?)", rest)
        if a5 and a10:
            out["pe_5y"], out["pe_10y"] = num(a5.group(1)), num(a10.group(1))
    m = re.search(r"trailing 12-month P/E ratio is (\d+(?:\.\d+)?)", t)
    if m:
        out["ttm_pe"] = num(m.group(1))
    m = re.search(r"(\d+) S&P 500 companies have issued negative EPS guidance and (\d+) S&P 500 companies have issued positive", t)
    if m:
        out["neg_guidance"], out["pos_guidance"] = int(m.group(1)), int(m.group(2))
    m = re.search(r"(\d+)% of S&P 500 companies ha(?:ve|s) reported a positive EPS surprise and (\d+)% of S&P 500 companies ha(?:ve|s) reported a positive revenue surprise", t)
    if m:
        out["eps_beat"], out["rev_beat"] = int(m.group(1)), int(m.group(2))
    m = re.search(r"bottom-up target price for the S&P 500 is ([\d,]+\.\d+), which is \d+(?:\.\d+)?% (?:above|below) the closing price of ([\d,]+\.\d+)", t)
    if m:
        out["target"], out["close"] = num(m.group(1)), num(m.group(2))
    m = re.search(r"price of the index has (increased|decreased) by (\d+(?:\.\d+)?)% while the forward 12-month EPS estimate has (increased|decreased) by (\d+(?:\.\d+)?)%", t)
    if m:
        out["qtd_price"] = num(m.group(2)) * (1 if m.group(1) == "increased" else -1)
        out["qtd_fwd_eps"] = num(m.group(4)) * (1 if m.group(3) == "increased" else -1)
    return out


_spx = {}


def spx_close_before(d: str):
    """보고서 날짜 전 거래일의 S&P500 종가 (보고서에 종가가 없는 주의 선행 EPS 계산용)."""
    if not _spx:
        epoch = datetime.datetime(1970, 1, 1)
        r = requests.get("https://query1.finance.yahoo.com/v8/finance/chart/%5EGSPC", headers=HEADERS, timeout=60,
                         params={"period1": int((datetime.datetime(2015, 1, 1) - epoch).total_seconds()),
                                 "period2": int((datetime.datetime.utcnow() - epoch).total_seconds()), "interval": "1d"})
        res = r.json()["chart"]["result"][0]
        for ts, c in zip(res["timestamp"], res["indicators"]["quote"][0]["close"]):
            if c is not None:
                _spx[(epoch + datetime.timedelta(seconds=ts)).date().isoformat()] = round(c, 2)
    prev = [k for k in _spx if k < d]
    return _spx[max(prev)] if prev else None


def load() -> dict:
    if not os.path.exists(OUT_CSV):
        return {}
    with open(OUT_CSV, encoding="utf-8-sig") as f:
        return {r["date"]: r for r in csv.DictReader(f)}


def fetch_week(friday: datetime.date):
    """그 주 금요일부터 거꾸로 월요일까지 파일명을 시도한다(휴일이면 목요일 등에 낸다)."""
    for back in range(0, 5):
        d = friday - datetime.timedelta(days=back)
        url = URL.format(d=d.strftime("%m%d%y"))
        r = requests.get(url, headers=HEADERS, timeout=60)
        if r.status_code == 200 and r.content[:4] == b"%PDF":
            row = parse(pdf_text(r.content))
            row["url"] = url
            row.setdefault("date", d.isoformat())
            if not row.get("close"):
                row["close"] = spx_close_before(row["date"])
            if row.get("close") and row.get("fwd_pe"):
                row["fwd_eps"] = round(row["close"] / row["fwd_pe"], 2)
            return row
    return None


def main():
    weeks = int(sys.argv[sys.argv.index("--weeks") + 1]) if "--weeks" in sys.argv else 104
    rows = load()
    today = datetime.date.today()
    friday = today - datetime.timedelta(days=(today.weekday() - 4) % 7)
    have_weeks = {datetime.date.fromisoformat(d).isocalendar()[:2] for d in rows}
    new = miss = 0
    for i in range(weeks):
        f = friday - datetime.timedelta(weeks=i)
        if f.isocalendar()[:2] in have_weeks:
            if i == 0:
                continue
            continue
        try:
            row = fetch_week(f)
        except Exception as e:
            print(f"  {f} 실패: {e!r}")
            miss += 1
            continue
        if not row:
            miss += 1
            continue
        rows[row["date"]] = row
        new += 1
        print(f"  {row['date']} {row.get('q_label')} {row.get('q_growth')}% · 선행 P/E {row.get('fwd_pe')} · 선행 EPS {row.get('fwd_eps')}")
    with open(OUT_CSV, "w", encoding="utf-8-sig", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=FIELDS, extrasaction="ignore")
        w.writeheader()
        for d in sorted(rows):
            w.writerow(rows[d])
    print(f"FactSet Earnings Insight: 새로 {new}주 (못 찾음 {miss}) -> {OUT_CSV} (총 {len(rows)}주)")


if __name__ == "__main__":
    main()
