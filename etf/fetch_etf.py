"""
ETF 구성종목 비중 시계열 수집 (KRX 정보데이터시스템 "PDF 세부안내" 내부 API).

상장일부터 오늘까지 영업일별 구성종목/비중을 받아 ETF별 CSV에 쌓는다. 이미 받은 날짜는
건너뛰고, 비중이 아직 확정 안 된("-") 최근 날짜만 다시 받는다.

로그인은 krx_login.py가 처리한다(쿠키 캐시 -> 만료 시 Selenium 자동 재로그인).
자격증명은 최초 1회 `python save_credentials.py krx` 로 저장해둔다.

  python fetch_etf.py               # 전체 (time -> ace_life -> time_ai -> koact_power -> koact 순)
  python fetch_etf.py koact         # 골라서

순서: 로그인 직후엔 네트워크/KRX 세션이 불안정해 맨 처음 도는 ETF가 날짜를 건너뛰는
경우가 많았다. 그래서 상대적으로 덜 중요한 koact를 맨 뒤에 둔다.
"""
import csv
import os
import sys
import time
from datetime import date, timedelta

import requests

import global_weights
import krx_login

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

ETFS = {
    "time": {"ticker": "0162Y0", "isin": "KR70162Y0008", "name": "TIME 코스닥액티브",
             "listing": date(2026, 3, 10), "csv": "time_holdings_timeseries.csv"},
    "ace_life": {"ticker": "494330", "isin": "KR7494330004", "name": "ACE 라이프자산주주가치액티브",
                 "listing": date(2024, 10, 15), "csv": "ace_life_holdings_timeseries.csv"},
    "time_ai": {"ticker": "456600", "isin": "KR7456600006", "name": "TIME 글로벌AI인공지능액티브",
                "listing": date(2023, 5, 16), "csv": "time_ai_holdings_timeseries.csv", "global": True},
    "koact_power": {"ticker": "475070", "isin": "KR7475070009", "name": "KoAct 글로벌친환경전력인프라액티브",
                    "listing": date(2024, 1, 18), "csv": "koact_power_holdings_timeseries.csv", "global": True},
    "koact": {"ticker": "0163Y0", "isin": "KR70163Y0007", "name": "KoAct 코스닥액티브",
              "listing": date(2026, 3, 10), "csv": "koact_holdings_timeseries.csv"},
}

RETRY_UNFINALIZED_WITHIN_DAYS = 5  # 이보다 오래된 "-" 데이터는 휴장일로 보고 재시도 안 함
REQUEST_INTERVAL_SEC = 0.4

URL = "https://data.krx.co.kr/comm/bldAttendant/getJsonData.cmd"
HEADERS = {
    "accept": "application/json, text/javascript, */*; q=0.01",
    "accept-language": "ko-KR,ko;q=0.9,en-US;q=0.8,en;q=0.7",
    "content-type": "application/x-www-form-urlencoded; charset=UTF-8",
    "origin": "https://data.krx.co.kr",
    "referer": "https://data.krx.co.kr/contents/MDC/MDI/mdiLoader/index.cmd?menuId=MDC0201030105",
    "user-agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/151.0.0.0 Safari/537.36",
    "x-requested-with": "XMLHttpRequest",
}
VALUE_FIELDS = ["COMPST_ISU_CD", "COMPST_ISU_CD2", "COMPST_ISU_NM", "MKT_ID",
                "COMPST_ISU_CU1_SHRS", "VALU_AMT", "COMPST_AMT", "COMPST_RTO"]
FIELDS = ["date", *VALUE_FIELDS, "calc"]  # calc=Y: 비중을 global_weights.py가 계산해 채운 행


def fetch_one_day(session: requests.Session, cookies: dict, etf: dict, trd_dd: str) -> list:
    data = {
        "bld": "dbms/MDC/STAT/standard/MDCSTAT05001",
        "locale": "ko_KR",
        "tboxisuCd_finder_secuprodisu1_1": f"{etf['ticker']}/{etf['name']}",
        "isuCd": etf["isin"],
        "isuCd2": etf["isin"],
        "codeNmisuCd_finder_secuprodisu1_1": etf["name"],
        "param1isuCd_finder_secuprodisu1_1": "",
        "trdDd": trd_dd,
        "share": "1",
        "money": "1",
        "csvxls_isNo": "false",
    }
    resp = session.post(URL, headers=HEADERS, cookies=cookies, data=data, timeout=20)
    if resp.status_code != 200:
        raise RuntimeError(f"HTTP {resp.status_code}: {resp.text[:200]}")
    try:
        payload = resp.json()
    except ValueError as e:
        raise RuntimeError(f"JSON parse fail (session expired?): {resp.text[:200]}") from e
    if "output" not in payload:
        raise RuntimeError(f"unexpected response: {resp.text[:200]}")
    return payload["output"]


def is_unfinalized(rows: list) -> bool:
    """당일 데이터가 아직 확정되지 않아 비중이 대부분 "-"로 오는 경우.
    주식수는 먼저 저장해두고, 다음 실행 때 다시 받아 비중이 채워졌으면 덮어쓴다."""
    if not rows:
        return False
    dash = sum(1 for r in rows if str(r.get("COMPST_RTO", "")).strip() == "-")
    return dash / len(rows) >= 0.5


def load_rows(path: str) -> dict:
    rows_by_date = {}
    if os.path.exists(path):
        with open(path, encoding="utf-8-sig", newline="") as f:
            for row in csv.DictReader(f):
                rows_by_date.setdefault(row["date"], []).append(row)
    return rows_by_date


def write_rows(path: str, rows_by_date: dict) -> int:
    total = 0
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=FIELDS, restval="")
        writer.writeheader()
        for trd_dd in sorted(rows_by_date):
            writer.writerows(rows_by_date[trd_dd])
            total += len(rows_by_date[trd_dd])
    return total


class KrxClient:
    """쿠키를 공유하며, 세션이 만료되면 한 번 재로그인하고 그래도 실패하면 3초 뒤 한 번 더 시도한다."""

    def __init__(self):
        self.cookies = krx_login.get_cookies()
        self.session = requests.Session()

    def fetch(self, etf: dict, trd_dd: str) -> list:
        try:
            return fetch_one_day(self.session, self.cookies, etf, trd_dd)
        except Exception as e:
            print(f"[{trd_dd}] 실패: {e} -> 자동 재로그인 시도")
        try:
            self.cookies = krx_login.get_cookies(force_login=True)
            self.session = requests.Session()
            return fetch_one_day(self.session, self.cookies, etf, trd_dd)
        except Exception as e:
            print(f"[{trd_dd}] 재로그인 후 실패, 3초 후 재시도: {e}")
        time.sleep(3)
        self.session = requests.Session()
        return fetch_one_day(self.session, self.cookies, etf, trd_dd)


def update_etf(client: KrxClient, etf: dict) -> None:
    path = os.path.join(BASE_DIR, etf["csv"])
    rows_by_date = load_rows(path)
    today = date.today()
    # "-"(미확정)인 날짜는 최근 며칠만 재시도한다. 그보다 오래된 건 실제 휴장일로 본다.
    retry_cutoff = today - timedelta(days=RETRY_UNFINALIZED_WITHIN_DAYS)

    print(f"--- {etf['name']} ({etf['ticker']}) ---")
    d = etf["listing"]
    while d <= today:
        trd_dd = d.strftime("%Y%m%d")
        existing = rows_by_date.get(trd_dd)
        skip = d.weekday() >= 5 or (existing and (d < retry_cutoff or not is_unfinalized(existing)))
        d += timedelta(days=1)
        if skip:
            continue

        try:
            rows = client.fetch(etf, trd_dd)
        except Exception as e:
            print(f"[{trd_dd}] 재시도 후에도 실패, 이 날짜는 건너뜀: {e}")
            time.sleep(REQUEST_INTERVAL_SEC)
            continue

        if rows:
            rows_by_date[trd_dd] = [{"date": trd_dd, **{k: r.get(k, "") for k in VALUE_FIELDS}} for r in rows]
            note = " (비중 미확정, 다음 실행 때 갱신)" if is_unfinalized(rows) else ""
            print(f"[{trd_dd}] {len(rows)}개 종목 저장{note}")
        else:
            print(f"[{trd_dd}] 데이터 없음 (휴장일 등)")
        time.sleep(REQUEST_INTERVAL_SEC)

    if etf.get("global"):  # KRX가 비중을 주지 않는 해외 혼합 ETF -> 종가·환율로 계산
        print(f"비중 계산: {global_weights.fill_weights(rows_by_date)}일")
    print(f"완료. 총 {write_rows(path, rows_by_date)}행 -> {path}")


def main() -> int:
    keys = sys.argv[1:] or list(ETFS)
    unknown = [k for k in keys if k not in ETFS]
    if unknown:
        print(f"알 수 없는 ETF: {', '.join(unknown)} (가능: {', '.join(ETFS)})")
        return 1
    try:
        client = KrxClient()
    except RuntimeError as e:
        print(e)
        return 1

    failed = []
    for key in keys:
        try:
            update_etf(client, ETFS[key])
        except Exception as e:
            print(f"{key} 실패: {e}")
            failed.append(key)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
