"""
대시보드 "모니터링" 탭에 쓸 코스피·코스닥 RSI(14일), 신용거래융자잔고 시계열을 받아온다.

- RSI: 지수 종가는 Yahoo Finance 차트 API(^KS11 코스피, ^KQ11 코스닥)에서 최근 10년치를
  받고, Wilder의 표준 방식(지수가중 평균, alpha=1/14)으로 로컬에서 계산한다.
- 신용거래융자잔고: 금융투자협회(KOFIA) FreeSIS "신용공여 잔고 추이"
  (https://freesis.kofia.or.kr, 서비스ID STATSCU0100000070)에서 유가증권(코스피)ㆍ코스닥
  시장별 융자잔고를 그대로 받는다(로그인 불필요, 공개 통계).

사용법: python fetch_flow.py
"""
import csv
import datetime
import os

import pandas as pd
import requests

OUT_DIR = os.path.dirname(os.path.abspath(__file__))
KOSPI_CSV = os.path.join(OUT_DIR, "kospi_rsi.csv")
KOSDAQ_CSV = os.path.join(OUT_DIR, "kosdaq_rsi.csv")
CREDIT_CSV = os.path.join(OUT_DIR, "credit_balance.csv")

YAHOO_URL = "https://query1.finance.yahoo.com/v8/finance/chart/{symbol}"
KOFIA_URL = "https://freesis.kofia.or.kr/meta/getMetaDataList.do"
HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}

RSI_PERIOD = 14
YEARS_BACK = 10


def fetch_index_closes(symbol: str) -> pd.DataFrame:
    period1 = int((datetime.datetime.now() - datetime.timedelta(days=365 * YEARS_BACK + 30)).timestamp())
    period2 = int(datetime.datetime.now().timestamp())
    params = {"period1": period1, "period2": period2, "interval": "1d"}
    resp = requests.get(YAHOO_URL.format(symbol=symbol), headers=HEADERS, params=params, timeout=30)
    resp.raise_for_status()
    result = resp.json()["chart"]["result"][0]
    timestamps = result["timestamp"]
    closes = result["indicators"]["quote"][0]["close"]

    # Yahoo가 마지막 날 일봉 종가를 늦게 채우는 경우(11/24 코스피가 None)가 있다 ->
    # 그날 장이 끝난 뒤의 시세(meta.regularMarketPrice)로 채운다
    meta = result.get("meta", {})
    off = meta.get("gmtoffset") or 0
    rt = meta.get("regularMarketTime")
    rt_day = datetime.datetime.utcfromtimestamp(rt + off).strftime("%Y-%m-%d") if rt else None
    rows = []
    for i, (ts, close) in enumerate(zip(timestamps, closes)):
        d = datetime.datetime.utcfromtimestamp(ts + off).strftime("%Y-%m-%d")
        if close is None and i == len(timestamps) - 1 and d == rt_day and meta.get("regularMarketPrice"):
            close = meta["regularMarketPrice"]
        if close is None:
            continue
        rows.append((d, close))
    df = pd.DataFrame(rows, columns=["date", "close"])
    return df


def compute_rsi(closes: pd.Series, period: int = RSI_PERIOD) -> pd.Series:
    delta = closes.diff()
    gain = delta.clip(lower=0)
    loss = -delta.clip(upper=0)
    avg_gain = gain.ewm(alpha=1 / period, min_periods=period, adjust=False).mean()
    avg_loss = loss.ewm(alpha=1 / period, min_periods=period, adjust=False).mean()
    rs = avg_gain / avg_loss
    rsi = 100 - (100 / (1 + rs))
    rsi = rsi.where(avg_loss != 0, 100)  # 손실이 전혀 없으면 RSI 100
    return rsi


def fetch_and_save(symbol: str, out_path: str) -> int:
    df = fetch_index_closes(symbol)
    df["rsi"] = compute_rsi(df["close"])
    df = df.dropna(subset=["rsi"])
    with open(out_path, "w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["date", "close", "rsi"])
        for _, row in df.iterrows():
            writer.writerow([row["date"], round(row["close"], 2), round(row["rsi"], 2)])
    return len(df)


def fetch_credit_balance() -> int:
    end = datetime.datetime.now().strftime("%Y%m%d")
    start = (datetime.datetime.now() - datetime.timedelta(days=365 * YEARS_BACK + 30)).strftime("%Y%m%d")
    body = {
        "dmSearch": {
            "tmpV40": "1000000", "tmpV41": "1", "tmpV1": "D",
            "tmpV45": start, "tmpV46": end,
            "OBJ_NM": "STATSCU0100000070BO",
        }
    }
    resp = requests.post(KOFIA_URL, json=body, headers={**HEADERS, "Content-Type": "application/json"}, timeout=60)
    resp.raise_for_status()
    rows = resp.json().get("ds1", [])

    with open(CREDIT_CSV, "w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["date", "kospi_credit", "kosdaq_credit"])
        for r in sorted(rows, key=lambda r: r["TMPV1"]):
            d = f"{r['TMPV1'][:4]}-{r['TMPV1'][4:6]}-{r['TMPV1'][6:8]}"
            writer.writerow([d, r["TMPV3"], r["TMPV4"]])
    return len(rows)


def main():
    n_kospi = fetch_and_save("%5EKS11", KOSPI_CSV)
    print(f"코스피 RSI {n_kospi}행 -> {KOSPI_CSV}")
    n_kosdaq = fetch_and_save("%5EKQ11", KOSDAQ_CSV)
    print(f"코스닥 RSI {n_kosdaq}행 -> {KOSDAQ_CSV}")
    n_credit = fetch_credit_balance()
    print(f"신용거래융자잔고 {n_credit}행 -> {CREDIT_CSV}")


if __name__ == "__main__":
    main()
