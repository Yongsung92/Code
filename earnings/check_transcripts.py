"""실적 전사가 새로 올라왔는지 확인해, 있으면 요약을 다시 만든다.

대상:
  - 최근 실적 발표 뒤 요약이 아직 없는 기업 → 전사가 올라오면 요약 생성
전사 출처는 BigGo Finance(https://finance.biggo.com) → Motley Fool 순서로 확인한다.

사용법:
  python earnings/check_transcripts.py                 # 최근 14일 실적 중 전사가 아직 없는 기업 확인
  python earnings/check_transcripts.py --ticker MU     # 특정 티커만 확인
  python earnings/check_transcripts.py --dry-run       # 전사 유무만 확인(요약 실행 안 함)
"""
import argparse
import datetime
import glob
import json
import os
import re
import subprocess
import sys

import requests
from bs4 import BeautifulSoup

EARNINGS_DIR = os.path.dirname(os.path.abspath(__file__))
CODE_DIR = os.path.dirname(EARNINGS_DIR)
SUMMARY_DIR = os.path.join(EARNINGS_DIR, "summary")
TRANSCRIPT_DIR = os.path.join(EARNINGS_DIR, "transcripts")
VALUECHAIN_PATH = os.path.join(CODE_DIR, "valuechain", "valuechain.json")
SUMMARIZE_SCRIPT = os.path.join(EARNINGS_DIR, "summarize_earnings.py")
KST = datetime.timezone(datetime.timedelta(hours=9))
HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/124 Safari/537.36"}
BIGGO_QUOTE_URL = "https://finance.biggo.com/quote/{ticker}/earnings-call"
BIGGO_CALL_URL = "https://finance.biggo.com/quote/{ticker}/earnings-call/US_{ticker}_{date}"
MAX_DAY_DIFF = 3  # 전사 날짜와 실적 발표일이 하루 이틀 다를 수 있다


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


def _targets(tickers: set, days: int) -> list:
    """전사 확인 대상 목록 [{ticker, date, name, reason}]"""
    latest = _latest_summary_dates()
    out, seen = [], set()
    today = datetime.datetime.now(KST).date()
    for c in _load_companies():
        if c.get("summary") != "Y" or c.get("country") == "한국":
            continue
        ticker = c.get("ticker") or ""
        if not ticker or (tickers and ticker not in tickers):
            continue
        last = c.get("last_earnings") or ""
        if not last or last > today.isoformat():
            continue
        due = (datetime.date.fromisoformat(last) - datetime.timedelta(days=3)).isoformat()
        if last < (today - datetime.timedelta(days=days)).isoformat():
            continue
        if latest.get(ticker, "") >= due:
            continue
        if (ticker, last) in seen:
            continue
        seen.add((ticker, last))
        out.append({"ticker": ticker, "date": last, "name": c.get("name") or ticker,
                    "reason": "요약 대기"})
    return out


def _biggo_dates(ticker: str) -> list:
    r = requests.get(BIGGO_QUOTE_URL.format(ticker=ticker), headers=HEADERS, timeout=25)
    r.raise_for_status()
    return sorted(set(re.findall(
        r"/quote/%s/earnings-call/US_%s_(\d{4}-\d{2}-\d{2})" % (re.escape(ticker), re.escape(ticker)),
        r.text,
    )))


def _pick_date(dates: list, target: str) -> str:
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


def _has_class(tag, prefix: str) -> bool:
    classes = tag.get("class") or []
    return any(c.startswith(prefix) for c in classes)


def _extract_biggo_transcript(html: str) -> str:
    # 페이지 안에 전체 전사 JSON이 들어 있다(화면에는 일부만 렌더링됨).
    marker = '\\"transcript\\":['
    idx = html.find(marker)
    if idx >= 0:
        rest = html[idx + len(marker) - 1:]
        unescaped = rest.replace('\\"', '"').replace('\\\\', '\\')
        try:
            arr, _ = json.JSONDecoder().raw_decode(unescaped)
            lines = []
            for item in arr:
                text = (item.get("text") or "").strip()
                if not text:
                    continue
                speaker = (item.get("speaker") or "").strip()
                lines.append(f"{speaker}: {text}" if speaker else text)
            full = "\n\n".join(lines).strip()
            if len(full) >= 500:
                return full
        except ValueError:
            pass
    # 예전 구조 호환: DOM에서 speaker/content 블록을 읽는다.
    soup = BeautifulSoup(html, "html.parser")
    container = soup.find(lambda tag: tag.name == "div" and _has_class(tag, "Transcript_transcriptContainer__"))
    if container is None:
        return ""
    lines, speaker = [], ""
    for el in container.find_all(["div", "span"]):
        if _has_class(el, "Transcript_speakerName__"):
            speaker = el.get_text(" ", strip=True)
        elif _has_class(el, "Transcript_content__"):
            parts = [p.get_text(" ", strip=True) for p in el.find_all("p")]
            text = " ".join(x for x in parts if x)
            if text:
                lines.append(f"{speaker}: {text}" if speaker else text)
    return "\n\n".join(lines).strip()


def _fool_transcript(ticker: str, target_date: str) -> tuple:
    """Motley Fool 전사 페이지에서 (날짜, 본문)을 돌려준다."""
    for exch in ("nasdaq", "nyse"):
        try:
            r = requests.get(f"https://www.fool.com/quote/{exch}/{ticker.lower()}/",
                             headers=HEADERS, timeout=20)
        except requests.RequestException:
            continue
        if r.status_code != 200:
            continue
        hits = re.findall(r"/earnings/call-transcripts/(\d{4})/(\d{2})/(\d{2})/([a-z0-9-]+)/?", r.text)
        by_date = {f"{y}-{m}-{d}": slug for y, m, d, slug in hits}
        date = _pick_date(list(by_date), target_date)
        if not date:
            continue
        url = (f"https://www.fool.com/earnings/call-transcripts/"
               f"{date[:4]}/{date[5:7]}/{date[8:10]}/{by_date[date]}/")
        try:
            page = requests.get(url, headers=HEADERS, timeout=30)
            page.raise_for_status()
        except requests.RequestException:
            continue
        soup = BeautifulSoup(page.text, "html.parser")
        body = soup.find("div", attrs={"class": re.compile(r"article-body")})
        if body is None:
            body = soup.find("article")
        if body is None:
            continue
        paras = [p.get_text(" ", strip=True) for p in body.find_all("p")]
        text = "\n\n".join(p for p in paras if p)
        if len(text) >= 500:
            return date, text
    return "", ""


def fetch_transcript(ticker: str, target_date: str) -> tuple:
    """BigGo → Motley Fool 순서로 전사를 찾아 (날짜, 본문)을 돌려준다."""
    try:
        dates = _biggo_dates(ticker)
        date = _pick_date(dates, target_date)
    except requests.RequestException:
        date = ""
    if date:
        try:
            r = requests.get(BIGGO_CALL_URL.format(ticker=ticker, date=date), headers=HEADERS, timeout=30)
            r.raise_for_status()
            text = _extract_biggo_transcript(r.text)
            if len(text) >= 500:
                return date, text
        except requests.RequestException:
            pass
    try:
        return _fool_transcript(ticker, target_date)
    except Exception:  # noqa: BLE001
        return "", ""


def save_transcript(ticker: str, target_date: str, actual_date: str, text: str) -> str:
    os.makedirs(TRANSCRIPT_DIR, exist_ok=True)
    path = os.path.join(TRANSCRIPT_DIR, f"{ticker}_{target_date}.txt")
    url = BIGGO_CALL_URL.format(ticker=ticker, date=actual_date)
    header = (
        "출처: BigGo Finance 실적 콜 전사\n"
        f"원문 URL: {url}\n"
        f"수집일: {datetime.datetime.now(KST):%Y-%m-%d %H:%M} (한국시간)\n"
        "[환산주석] 1 billion=10억 달러 기준.\n\n"
    )
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(header + text + "\n")
    return path


def run_summary(ticker: str, date: str, transcript_path: str) -> int:
    cmd = [sys.executable, SUMMARIZE_SCRIPT, "--ticker", ticker, "--date", date,
           "--transcript", transcript_path, "--publish", "--force"]
    env = {**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}
    return subprocess.run(cmd, cwd=CODE_DIR, env=env).returncode


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except AttributeError:
            pass
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--ticker", action="append", default=[],
                        help="확인할 티커 (여러 번 지정 가능, 생략하면 전체 대상)")
    parser.add_argument("--days", type=int, default=14,
                        help="요약 대기 기업 중 최근 며칠 실적까지 확인할지 (기본 14)")
    parser.add_argument("--dry-run", action="store_true", help="전사 유무만 확인하고 요약은 실행하지 않음")
    args = parser.parse_args()

    now = datetime.datetime.now(KST)
    print(f"[{now:%Y-%m-%d %H:%M:%S}] 전사 확인 시작")
    targets = _targets({t.upper() for t in args.ticker}, args.days)
    if not targets:
        print("확인할 대상이 없습니다.")
        return 0
    updated, waiting, failed = [], [], []
    for t in targets:
        ticker, date = t["ticker"], t["date"]
        try:
            found_date, text = fetch_transcript(ticker, date)
        except Exception as exc:  # noqa: BLE001 - 한 종목 실패가 전체를 막지 않게
            print(f"  [{ticker}] {date} 전사 확인 실패: {exc}")
            failed.append(ticker)
            continue
        if not found_date:
            print(f"  [{ticker}] {date} 전사 없음 ({t['reason']})")
            waiting.append(f"{ticker}_{date}")
            continue
        print(f"  [{ticker}] {date} 전사 발견 (원문 날짜 {found_date}, {len(text):,}자)")
        if args.dry_run:
            continue
        path = save_transcript(ticker, date, found_date, text)
        print(f"  [{ticker}] 전사 저장: {path}")
        code = run_summary(ticker, date, path)
        if code == 0:
            updated.append(f"{ticker}_{date}")
        else:
            print(f"  [{ticker}] 요약 실패 (exit {code})")
            failed.append(ticker)
    print(f"[{datetime.datetime.now(KST):%Y-%m-%d %H:%M:%S}] 전사 확인 종료")
    print(f"  갱신 {len(updated)}건" + (": " + ", ".join(updated) if updated else ""))
    print(f"  전사 없음 {len(waiting)}건" + (": " + ", ".join(waiting) if waiting else ""))
    if failed:
        print(f"  실패 {len(failed)}건: {', '.join(failed)}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
