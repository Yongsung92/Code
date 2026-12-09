"""
모니터링 탭의 나스닥종합 · Baa10Y 신용스프레드 차트 데이터를 받아온다.

- 나스닥종합: Yahoo Finance 차트 API에서 1990년부터 일별 종가.
- Baa10Y 신용스프레드: FRED BAA10Y 시리즈(Moody's Baa 회사채 수익률 - 10년 국채 수익률).
- 금리ㆍ구리 차트(2000~):
  - 미국 기준금리: FRED DFEDTAR(목표금리, ~2008-12-15) + DFEDTARU(목표범위 상단, 2008-12-16~) -> fedfunds.csv
  - 미국 10년물 국채 금리: FRED DGS10 -> ust10y.csv
  - 구리 선물(COMEX, 달러/파운드): Yahoo HG=F 일별 종가 -> copper.csv
- 하이일드 스프레드: FRED BAMLH0A0HYM2(ICE BofA 미국 하이일드 OAS), BAMLH0A3HYC(CCC 이하 OAS) -> hy_spread.csv
  FRED는 라이선스 때문에 최근 3년치만 주므로, 받을 때마다 기존 파일과 합쳐 과거 값을 계속 쌓는다.

사용법: python fetch_macro.py
"""
import csv
import datetime
import os

import requests

OUT_DIR = os.path.dirname(os.path.abspath(__file__))
NASDAQ_CSV = os.path.join(OUT_DIR, "nasdaq.csv")
BAA10Y_CSV = os.path.join(OUT_DIR, "baa10y.csv")
FEDFUNDS_CSV = os.path.join(OUT_DIR, "fedfunds.csv")
UST10Y_CSV = os.path.join(OUT_DIR, "ust10y.csv")
COPPER_CSV = os.path.join(OUT_DIR, "copper.csv")
RATES_FROM = "2000-01-01"
HY_CSV = os.path.join(OUT_DIR, "hy_spread.csv")

YAHOO_URL = "https://query1.finance.yahoo.com/v8/finance/chart/{symbol}"
FRED_URL = "https://fred.stlouisfed.org/graph/fredgraph.csv?id={series_id}"
HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}


def write_csv(path: str, header: list, rows: list) -> int:
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(header)
        writer.writerows(rows)
    return len(rows)


def fetch_yahoo_index(symbol: str, out_path: str, start_year: int = 1990) -> int:
    params = {
        "period1": int(datetime.datetime(start_year, 1, 1).timestamp()),
        "period2": int(datetime.datetime.now().timestamp()),
        "interval": "1d",
    }
    resp = requests.get(YAHOO_URL.format(symbol=symbol), headers=HEADERS, params=params, timeout=30)
    resp.raise_for_status()
    result = resp.json()["chart"]["result"][0]
    closes = result["indicators"]["quote"][0]["close"]
    rows = [
        (datetime.datetime.utcfromtimestamp(ts).strftime("%Y-%m-%d"), round(close, 2))
        for ts, close in zip(result["timestamp"], closes) if close is not None
    ]
    return write_csv(out_path, ["date", "close"], rows)


def fetch_fred_series(series_id: str, value_col: str, out_path: str) -> int:
    resp = requests.get(FRED_URL.format(series_id=series_id), headers=HEADERS, timeout=30)
    resp.raise_for_status()
    rows = []
    for line in resp.text.strip().splitlines()[1:]:
        d, v = line.split(",", 1)
        if v.strip() not in (".", ""):
            rows.append((d, float(v)))
    return write_csv(out_path, ["date", value_col], rows)


def fred_rows(series_id: str) -> list:
    resp = requests.get(FRED_URL.format(series_id=series_id), headers=HEADERS, timeout=30)
    resp.raise_for_status()
    out = []
    for line in resp.text.strip().splitlines()[1:]:
        d, v = line.split(",", 1)
        if v.strip() not in (".", "") and d >= RATES_FROM:
            out.append((d, float(v)))
    return out


def fetch_fed_target(out_path: str) -> int:
    """기준금리: 2008-12-15까지는 단일 목표금리(DFEDTAR), 그 뒤는 목표범위 상단(DFEDTARU)."""
    old = [r for r in fred_rows("DFEDTAR") if r[0] <= "2008-12-15"]
    new = [r for r in fred_rows("DFEDTARU") if r[0] > "2008-12-15"]
    return write_csv(out_path, ["date", "fedfunds"], old + new)


def fetch_hy_spread(out_path: str) -> int:
    """하이일드ㆍCCC OAS. 기존 파일의 과거 값은 남기고 새로 받은 값으로 덮어쓴다."""
    merged = {}
    if os.path.exists(out_path):
        with open(out_path, encoding="utf-8-sig") as f:
            for r in csv.DictReader(f):
                merged[r["date"]] = {"hy": r.get("hy", ""), "ccc": r.get("ccc", "")}
    for sid, col in (("BAMLH0A0HYM2", "hy"), ("BAMLH0A3HYC", "ccc")):
        resp = requests.get(FRED_URL.format(series_id=sid), headers=HEADERS, timeout=30)
        resp.raise_for_status()
        for line in resp.text.strip().splitlines()[1:]:
            d, v = line.split(",", 1)
            if v.strip() not in (".", ""):
                merged.setdefault(d, {"hy": "", "ccc": ""})[col] = v.strip()
    rows = [(d, merged[d]["hy"], merged[d]["ccc"]) for d in sorted(merged)]
    return write_csv(out_path, ["date", "hy", "ccc"], rows)


def main():
    print(f"나스닥종합 {fetch_yahoo_index('%5EIXIC', NASDAQ_CSV)}행 -> {NASDAQ_CSV}")
    print(f"Baa10Y 신용스프레드 {fetch_fred_series('BAA10Y', 'baa10y', BAA10Y_CSV)}행 -> {BAA10Y_CSV}")
    print(f"미국 기준금리 {fetch_fed_target(FEDFUNDS_CSV)}행 -> {FEDFUNDS_CSV}")
    print(f"미국 10년물 {write_csv(UST10Y_CSV, ['date', 'ust10y'], fred_rows('DGS10'))}행 -> {UST10Y_CSV}")
    print(f"구리 선물 {fetch_yahoo_index('HG%3DF', COPPER_CSV, 2000)}행 -> {COPPER_CSV}")
    print(f"하이일드ㆍCCC 스프레드 {fetch_hy_spread(HY_CSV)}행 -> {HY_CSV}")


if __name__ == "__main__":
    main()
