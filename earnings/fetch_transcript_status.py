"""전사 기반 요약이 아직 없는 기업의 '실적 콜 전문' 게시 여부를 확인한다.

기존처럼 실적 발표일만 지나면 요약 대기를 띄우지 않고,
Motley Fool·BigGo Finance 등에 실적 콜 전문(full transcript)이
실제로 올라온 기업만 요약 대기로 표시하기 위한 상태 파일을 만든다.

출력:
  earnings/transcript_status.json
    {"updated_at": ..., "items": {"MU": {"date": ..., "available": true, ...}}}

사용법:
  python earnings/fetch_transcript_status.py
  python earnings/fetch_transcript_status.py --ticker MU
  python earnings/fetch_transcript_status.py --dry-run
"""
import argparse
import datetime
import glob
import json
import os
import re
import sys
import time

import requests

EARNINGS_DIR = os.path.dirname(os.path.abspath(__file__))
CODE_DIR = os.path.dirname(EARNINGS_DIR)
SUMMARY_DIR = os.path.join(EARNINGS_DIR, "summary")
VALUECHAIN_PATH = os.path.join(CODE_DIR, "valuechain", "valuechain.json")
STATUS_PATH = os.path.join(EARNINGS_DIR, "transcript_status.json")
KST = datetime.timezone(datetime.timedelta(hours=9))
HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/124 Safari/537.36"}
FOOL_QUOTE_URL = "https://www.fool.com/quote/{exch}/{ticker}/"
BIGGO_QUOTE_URL = "https://finance.biggo.com/quote/{ticker}/earnings-call"
MAX_DAY_DIFF = 3


def _load_companies() -> list:
    try:
        with open(VALUECHAIN_PATH, encoding="utf-8") as f:
            return json.load(f).get("companies", [])
    except (OSError, ValueError):
        return []


def _latest_summary_dates() -> dict:
    """티커별 최신 요약 날짜."""
    latest = {}
    pattern = re.compile(r"^(.+)_(\d{4}-\d{2}-\d{2})(?:_\d+)?\.txt$")
    for path in glob.glob(os.path.join(SUMMARY_DIR, "*.txt")):
        m = pattern.fullmatch(os.path.basename(path))
        if not m:
            continue
        ticker, date = m.group(1), m.group(2)
        latest[ticker] = max(latest.get(ticker, ""), date)
    return latest


def _targets(tickers: set) -> list:
    """전사 기반 요약이 최신 실적을 따라가지 못한 기업 목록."""
    latest = _latest_summary_dates()
    out, seen = [], set()
    today = datetime.datetime.now(KST).date().isoformat()
    for c in _load_companies():
        if c.get("summary") != "Y" or c.get("country") == "한국":
            continue
        ticker = c.get("ticker") or ""
        last = c.get("last_earnings") or ""
        if not ticker or not last or last > today or ticker in seen:
            continue
        if tickers and ticker not in tickers:
            continue
        due = (datetime.date.fromisoformat(last) - datetime.timedelta(days=3)).isoformat()
        if latest.get(ticker, "") >= due:
            continue
        seen.add(ticker)
        out.append({"ticker": ticker, "date": last, "name": c.get("name") or ticker})
    return out


def _near_date(dates: list, target: str) -> str:
    target_day = datetime.date.fromisoformat(target)
    best = None
    for d in dates:
        try:
            diff = abs((datetime.date.fromisoformat(d) - target_day).days)
        except ValueError:
            continue
        if diff <= MAX_DAY_DIFF and (best is None or diff < best[0] or (diff == best[0] and d > best[1])):
            best = (diff, d)
    return best[1] if best else ""


def _fool_available(ticker: str, target_date: str) -> dict:
    """Motley Fool 인용 페이지에서 해당 실적일의 콜 전사 링크를 찾는다."""
    for exch in ("nasdaq", "nyse"):
        try:
            r = requests.get(FOOL_QUOTE_URL.format(exch=exch, ticker=ticker.lower()),
                             headers=HEADERS, timeout=20)
        except requests.RequestException:
            continue
        if r.status_code != 200:
            continue
        hits = re.findall(r"/earnings/call-transcripts/(\d{4})/(\d{2})/(\d{2})/([a-z0-9-]+)/?",
                          r.text)
        by_date = {f"{y}-{m}-{d}": slug for y, m, d, slug in hits}
        date = _near_date(list(by_date), target_date)
        if not date:
            continue
        url = (f"https://www.fool.com/earnings/call-transcripts/"
               f"{date[:4]}/{date[5:7]}/{date[8:10]}/{by_date[date]}/")
        try:
            page = requests.get(url, headers=HEADERS, timeout=20)
            ok = page.status_code == 200 and len(page.text) > 5000 and "article-body" in page.text
        except requests.RequestException:
            ok = False
        if ok:
            return {"date": date, "available": True, "source": "Motley Fool", "url": url}
    return {}


def _biggo_available(ticker: str, target_date: str) -> dict:
    try:
        r = requests.get(BIGGO_QUOTE_URL.format(ticker=ticker), headers=HEADERS, timeout=20)
    except requests.RequestException:
        return {}
    if r.status_code != 200:
        return {}
    dates = sorted(set(re.findall(
        r"/quote/%s/earnings-call/US_%s_(\d{4}-\d{2}-\d{2})" % (re.escape(ticker), re.escape(ticker)),
        r.text,
    )))
    date = _near_date(dates, target_date)
    if not date:
        return {}
    url = f"https://finance.biggo.com/quote/{ticker}/earnings-call/US_{ticker}_{date}"
    try:
        page = requests.get(url, headers=HEADERS, timeout=20)
        ok = page.status_code == 200 and "Transcript_transcriptContainer" in page.text
    except requests.RequestException:
        ok = False
    if ok:
        return {"date": date, "available": True, "source": "BigGo Finance", "url": url}
    return {}


def check(ticker: str, target_date: str) -> dict:
    """전사 전문 게시 여부. 찾으면 available=True, 아니면 available=False."""
    for finder in (_fool_available, _biggo_available):
        try:
            found = finder(ticker, target_date)
        except Exception:  # noqa: BLE001 - 한 소스 실패가 전체를 막지 않게
            found = {}
        if found:
            return found
        time.sleep(0.2)
    return {"date": target_date, "available": False, "source": "", "url": ""}


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except AttributeError:
            pass
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--ticker", action="append", default=[], help="확인할 티커 (여러 번 지정 가능)")
    parser.add_argument("--dry-run", action="store_true", help="상태 파일을 쓰지 않고 결과만 출력")
    args = parser.parse_args()

    now = datetime.datetime.now(KST)
    print(f"[{now:%Y-%m-%d %H:%M:%S}] 전사 전문 게시 여부 확인 시작")
    targets = _targets({t.upper() for t in args.ticker})
    items = {}
    if targets:
        os.makedirs(SUMMARY_DIR, exist_ok=True)
        for t in targets:
            res = check(t["ticker"], t["date"])
            res["target_date"] = t["date"]
            items[t["ticker"]] = res
            state = f"{res.get('source')} 게시" if res.get("available") else "전문 없음"
            print(f"  [{t['ticker']}] {t['date']} {t['name']}: {state}")
    else:
        print("  확인할 기업이 없습니다.")
    if not args.dry_run:
        data = {"updated_at": now.strftime("%Y-%m-%d %H:%M"), "items": items}
        with open(STATUS_PATH, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=1)
        print(f"상태 저장: {STATUS_PATH} ({len(items)}개)")
    print(f"[{datetime.datetime.now(KST):%Y-%m-%d %H:%M:%S}] 전사 전문 게시 여부 확인 종료")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
