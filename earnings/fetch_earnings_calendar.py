"""
companies.csv에 등록된 기업들의 실적발표일을 가져와 earnings_calendar.csv로 저장한다.

날짜 자체는 사실관계(저작권 없음)라 Nasdaq의 공개 API(로그인 불필요)를 그대로 쓴다.
세 개의 다른 API를 합쳐서 쓰는데, 성격이 달라서다:
  - "다음 발표일"(next_earnings_date)은 /api/quote/{ticker}/info 의 notifications에
    Nasdaq이 날짜를 확정해 공지했을 때만 나타난다 - 회사가 아직 정식으로 날짜를 발표하지
    않았으면 이 API에도 없다. 이 경우 빈 칸("미정")이 맞는 상태다. 또한 발표일이 지나가면
    이 notification 자체가 사라지므로(다음 분기 날짜가 아직 공지 전이면) 발표 직후엔
    항상 한동안 빈 칸이 된다 - 정상이다.
  - "이전 발표일"(last_report_date)은 기본적으로 /api/company/{ticker}/earnings-surprise 의
    earningsSurpriseTable 첫 행(dateReported)에서 가져온다. 다만 이 테이블은 실제 EPS
    수치가 집계돼야 올라오기 때문에, 발표 당일~며칠간은 지연이 있을 수 있다.
  - 그 지연을 메우기 위해 /api/calendar/earnings?date=YYYY-MM-DD (날짜별 전체 발표기업
    목록)를 최근 며칠(RECENT_DAYS)치 긁어서, 추적 중인 티커가 그 목록에 나타나면 그 날짜를
    "이미 발표됨"으로 간주해 surprise 테이블 값과 비교해 더 최신 쪽을 last_report_date로
    쓴다. 이 캘린더는 발표 당일 바로(실제 EPS 집계 전에도) 올라오므로 지연이 거의 없다.

이 스크립트는 날짜만 다룬다. 실적 콜 "전문"은 저작권 있는 콘텐츠라 이 배치에서
자동 수집·게시하지 않는다 - 발표가 실제로 끝난 뒤 사람이 요청하면
Claude Code 세션에서 전문을 참고해 원본 요약을 작성해 summary/ 폴더에 올린다.
"""
import csv
import os
import sys
from datetime import datetime, date, timedelta

EARNINGS_DIR = os.path.dirname(os.path.abspath(__file__))
COMPANIES_PATH = os.path.join(EARNINGS_DIR, "companies.csv")
CALENDAR_PATH = os.path.join(EARNINGS_DIR, "earnings_calendar.csv")
SUMMARY_DIR = os.path.join(EARNINGS_DIR, "summary")

NASDAQ_INFO_URL = "https://api.nasdaq.com/api/quote/{ticker}/info?assetclass=stocks"
NASDAQ_SURPRISE_URL = "https://api.nasdaq.com/api/company/{ticker}/earnings-surprise"
NASDAQ_DAILY_CALENDAR_URL = "https://api.nasdaq.com/api/calendar/earnings?date={date}"
HEADERS = {
    # 짧은 "Mozilla/5.0"으로는 Nasdaq이 응답하지 않아 macro/fetch_breadth.py와 같은 값을 쓴다.
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)",
    "Accept": "application/json",
}
RECENT_DAYS = 7  # 오늘 포함 최근 며칠치 일별 캘린더를 스캔해서 발표 지연을 메울지


def load_companies() -> list:
    with open(COMPANIES_PATH, encoding="utf-8-sig") as f:
        return [r for r in csv.DictReader(f) if r.get("ticker")]


def fetch_next_date(ticker: str) -> str:
    """"다음 실적발표일"을 YYYY-MM-DD로 반환한다. Nasdaq이 아직 공지하지 않았으면 빈 문자열."""
    import requests

    resp = requests.get(NASDAQ_INFO_URL.format(ticker=ticker), headers=HEADERS, timeout=20)
    resp.raise_for_status()
    data = resp.json().get("data") or {}
    for note in data.get("notifications") or []:
        for event in note.get("eventTypes") or []:
            if event.get("eventName") == "Earnings Date":
                # "Earnings Date : Nov 3, 2026" 형태의 문자열에서 날짜만 뽑는다.
                msg = event.get("message", "")
                raw = msg.split(":", 1)[-1].strip()
                try:
                    return datetime.strptime(raw, "%b %d, %Y").date().isoformat()
                except ValueError:
                    return ""
    return ""


def fetch_last_report_date(ticker: str) -> str:
    """가장 최근(이미 끝난) 실적발표일을 YYYY-MM-DD로 반환한다. earnings-surprise 표의
    첫 행이 가장 최신 분기다. 데이터가 없으면 빈 문자열."""
    import requests

    resp = requests.get(NASDAQ_SURPRISE_URL.format(ticker=ticker), headers=HEADERS, timeout=20)
    resp.raise_for_status()
    rows = (resp.json().get("data") or {}).get("earningsSurpriseTable", {}).get("rows") or []
    if not rows:
        return ""
    raw = rows[0].get("dateReported", "")
    try:
        return datetime.strptime(raw, "%m/%d/%Y").date().isoformat()
    except ValueError:
        return ""


def fetch_recent_reported_dates(tickers: set, days_back: int = RECENT_DAYS) -> dict:
    """최근 days_back일치(어제까지, 오늘 제외) Nasdaq 일별 실적 캘린더를 스캔해서,
    추적 중인 티커가 그 날 발표 목록에 있으면 {ticker: date} 로 기록한다.
    같은 티커가 여러 날 걸리면(드물지만) 가장 최신 날짜를 남긴다.
    오늘 날짜는 일부러 제외한다 - 이 캘린더는 "오늘 발표 예정"인 기업도 장 시작 전부터
    미리 올려두기 때문에(예: 프리마켓 발표 예정 종목이 실제로는 아직 발표 전인데도 뜸),
    당일엔 "이미 발표됨"을 확정할 수 없다. 해당 종목은 다음날 이 함수가 다시 스캔할 때
    (어제 날짜로서) 확정된다 - 하루 지연이 남지만 surprise 테이블만 썼을 때보다는 훨씬 빠르다.
    날짜별 호출 하나가 실패해도 나머지는 계속 진행한다 - 전체를 막지 않는다."""
    import requests

    found = {}
    today = date.today()
    for offset in range(1, days_back + 1):
        d = (today - timedelta(days=offset)).isoformat()
        try:
            resp = requests.get(NASDAQ_DAILY_CALENDAR_URL.format(date=d), headers=HEADERS, timeout=20)
            resp.raise_for_status()
            rows = (resp.json().get("data") or {}).get("rows") or []
        except Exception as e:
            print(f"[일별캘린더 {d}] 조회 실패: {e}")
            continue
        for row in rows:
            sym = (row.get("symbol") or "").strip()
            if sym in tickers and (sym not in found or found[sym] < d):
                found[sym] = d
    return found


def summary_exists(ticker: str, report_date: str) -> bool:
    if not report_date:
        return False
    return os.path.exists(os.path.join(SUMMARY_DIR, f"{ticker}_{report_date}.txt"))


def main() -> bool:
    companies = load_companies()
    today = date.today().isoformat()
    tickers = {row["ticker"].strip() for row in companies}

    recent_reported = fetch_recent_reported_dates(tickers)

    rows = []
    needs_summary = []  # 실적발표는 끝났는데 아직 summary/ 에 파일이 없는 것들
    for row in companies:
        ticker = row["ticker"].strip()
        company = row["company"].strip()

        try:
            next_date = fetch_next_date(ticker)
        except Exception as e:
            print(f"[{ticker}] 다음 발표일 조회 실패: {e}")
            next_date = ""

        try:
            last_report_date = fetch_last_report_date(ticker)
        except Exception as e:
            print(f"[{ticker}] 이전 발표일 조회 실패: {e}")
            last_report_date = ""

        # surprise 테이블은 실제 EPS 집계까지 지연이 있을 수 있으니, 일별 캘린더에서
        # 더 최신 발표일이 확인되면 그쪽을 우선한다(그 테이블이 아직 못 따라온 경우).
        recent_date = recent_reported.get(ticker, "")
        if recent_date and recent_date > last_report_date:
            last_report_date = recent_date

        rows.append({
            "ticker": ticker,
            "company": company,
            "next_earnings_date": next_date,
            "last_report_date": last_report_date,
            "updated_at": today,
        })

        if last_report_date and not summary_exists(ticker, last_report_date):
            needs_summary.append((ticker, company, last_report_date))

    with open(CALENDAR_PATH, "w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=["ticker", "company", "next_earnings_date", "last_report_date", "updated_at"])
        writer.writeheader()
        writer.writerows(rows)

    print(f"{len(rows)}개 기업 실적일 갱신 -> {CALENDAR_PATH}")
    if needs_summary:
        print("다음 기업들은 실적발표가 지나갔지만 아직 요약이 없습니다:")
        for ticker, company, d in needs_summary:
            print(f"  - {company}({ticker}): {d}")
    return True


if __name__ == "__main__":
    sys.exit(0 if main() else 1)
