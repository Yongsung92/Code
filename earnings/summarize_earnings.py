"""
실적 콜·미팅 전문을 읽어 요약 draft를 만드는 로컬 도구.

순서(해외 실적 콜): 전문을 먼저 노션 표에 올리고, 그 전문만 근거로 요약한 뒤,
요약 끝에 노션 페이지 링크를 단다. 전문을 못 구한 콜은 노션에도 올리지 않고
요약도 만들지 않으며, 대시보드에 전문을 못 구했다고만 표시한다(--missing).

입력:
  earnings/transcripts/TICKER_YYYY-MM-DD.txt (노션에 올린 것과 같은 전문. 로컬 전용, 서버에 올리지 않음)
참고:
  valuechain/valuechain.json(회사 정보), 이전 earnings/summary(직전 콜과 비교)
출력:
  기본: earnings/drafts/TICKER_YYYY-MM-DD.txt
  --publish: earnings/summary/TICKER_YYYY-MM-DD.txt + earnings/summary/index.json

기본은 draft만 만들고 공개 요약은 건드리지 않는다. 사람이 검토한 뒤
`--publish`로 반영한다. 기존 summary가 있으면 --force 없이는 덮어쓰지 않는다.

사용:
  python earnings/summarize_earnings.py --ticker MU --date 2026-09-30
  python earnings/summarize_earnings.py --ticker MU --date 2026-09-30 --dry-run
  python earnings/summarize_earnings.py --ticker MU --date 2026-09-30 --publish --notion-url https://app.notion.com/p/<페이지 ID>
  python earnings/summarize_earnings.py --ticker MU --date 2026-09-30 --missing --force
"""
import argparse
import datetime
import glob
import json
import os
import re
import string
import sys
import tempfile
import traceback

EARNINGS_DIR = os.path.dirname(os.path.abspath(__file__))
CODE_DIR = os.path.dirname(EARNINGS_DIR)
if CODE_DIR not in sys.path:
    sys.path.insert(0, CODE_DIR)

from llm import client as llm  # noqa: E402
import sync  # noqa: E402  (write_summary_index 재사용)

TRANSCRIPT_DIR = os.path.join(EARNINGS_DIR, "transcripts")
SUMMARY_DIR = os.path.join(EARNINGS_DIR, "summary")
DRAFT_DIR = os.path.join(EARNINGS_DIR, "drafts")
VALUECHAIN_PATH = os.path.join(CODE_DIR, "valuechain", "valuechain.json")
PROMPT_PATH = os.path.join(EARNINGS_DIR, "prompts", "earnings_summary.txt")
KST = datetime.timezone(datetime.timedelta(hours=9))

MAX_TRANSCRIPT_CHARS = int(os.environ.get("EARNINGS_MAX_TRANSCRIPT_CHARS", "120000"))
MAX_PREVIOUS_CHARS = int(os.environ.get("EARNINGS_MAX_PREVIOUS_CHARS", "12000"))
MAX_OUTPUT_CHARS = int(os.environ.get("EARNINGS_MAX_OUTPUT_CHARS", "15000"))
MIN_SECTIONS = 5
NOTION_LABEL = "노션 전문:"  # 요약 마지막 줄. dashboard.html이 링크로 바꿔 보여 준다.
NOTION_URL_RE = re.compile(r"https://app\.notion\.com/p/[0-9A-Za-z-]+")
MISSING_KIND = "전문 없음"  # 첫 줄 꼬리표. index.json의 kind로 들어가 탭 이름에 나온다.
MISSING_TEXT = f"[{MISSING_KIND}]\n실적 콜 전문을 구하지 못했습니다.\n"


class EarningsError(RuntimeError):
    """전사/요약 입력 또는 LLM 결과 오류."""


def _read_text(path: str, max_chars: int = 0) -> str:
    with open(path, encoding="utf-8-sig", errors="replace") as f:
        text = f.read()
    return text[:max_chars] if max_chars else text


def _safe_name(value: str) -> str:
    return re.sub(r"[^0-9A-Za-z_.-]+", "_", (value or "").strip()) or "UNKNOWN"


def _transcript_files(ticker: str = "") -> list:
    out = []
    pattern = re.compile(r"^(.+)_(\d{4}-\d{2}-\d{2})\.txt$")
    for path in glob.glob(os.path.join(TRANSCRIPT_DIR, "*.txt")):
        m = pattern.fullmatch(os.path.basename(path))
        if not m:
            continue
        if ticker and m.group(1) != ticker:
            continue
        out.append((m.group(1), m.group(2), path))
    return sorted(out, key=lambda x: (x[0], x[1]))


def _choose_transcript(ticker: str, date: str, transcript_path: str) -> tuple:
    if transcript_path:
        if not os.path.exists(transcript_path):
            raise EarningsError(f"전사 파일이 없습니다: {transcript_path}")
        m = re.fullmatch(r"^(.+)_(\d{4}-\d{2}-\d{2})\.txt$",
                         os.path.basename(transcript_path))
        if not m:
            raise EarningsError("전사 파일명은 TICKER_YYYY-MM-DD.txt 형식이어야 합니다.")
        return m.group(1), m.group(2), transcript_path

    if not ticker:
        raise EarningsError("--ticker 또는 --transcript를 지정하세요.")
    candidates = _transcript_files(ticker)
    if not candidates:
        available = sorted({t for t, _, _ in _transcript_files()})
        raise EarningsError(
            f"{ticker} 전사 파일이 없습니다. 사용 가능한 티커: {', '.join(available[:30])}"
        )
    if date:
        exact = [x for x in candidates if x[1] == date]
        if exact:
            return exact[-1]
        print(f"[안내] {ticker}_{date}.txt가 없어 가장 최근 전사를 사용합니다.")
    return candidates[-1]


def _load_company(ticker: str) -> dict:
    if not os.path.exists(VALUECHAIN_PATH):
        return {}
    try:
        with open(VALUECHAIN_PATH, encoding="utf-8") as f:
            companies = json.load(f).get("companies", [])
    except (OSError, ValueError):
        return {}
    for company in companies:
        if company.get("ticker") == ticker:
            return company
    for company in companies:
        if company.get("fin_code") == ticker:
            return company
    return {}


def _previous_summary(ticker: str, current_date: str) -> str:
    pattern = re.compile(r"^(.+)_(\d{4}-\d{2}-\d{2})(?:_\d+)?\.txt$")
    candidates = []
    for path in glob.glob(os.path.join(SUMMARY_DIR, f"{ticker}_*.txt")):
        m = pattern.fullmatch(os.path.basename(path))
        if m and m.group(1) == ticker and m.group(2) < current_date:
            candidates.append((m.group(2), path))
    if not candidates:
        return ""
    for _, path in sorted(candidates, reverse=True):
        text = _read_text(path, MAX_PREVIOUS_CHARS)
        if not text.startswith(f"[{MISSING_KIND}]"):  # 전문을 못 구한 콜은 건너뛴다
            return _strip_notion(text)
    return ""


def _strip_notion(text: str) -> str:
    return "\n".join(x for x in text.splitlines() if not x.startswith(NOTION_LABEL)).strip()


def _with_notion(text: str, url: str) -> str:
    """요약 끝에 노션 전문 링크 줄을 붙인다(이미 있으면 바꾼다)."""
    body = _strip_notion(text)
    return f"{body}\n\n{NOTION_LABEL} {url}\n" if url else body + "\n"


def _company_context(company: dict) -> str:
    if not company:
        return "valuechain에서 회사 정보를 찾지 못했습니다."
    cap = company.get("cap_krw_eok")
    cap_text = f"{cap:,}억원" if isinstance(cap, (int, float)) else "-"
    return "\n".join([
        f"이름: {company.get('name') or '-'}",
        f"국가: {company.get('country') or '-'}",
        f"주요 제품: {company.get('product') or '-'}",
        f"최근 실적 발표일: {company.get('last_earnings') or '-'}",
        f"다음 실적 예정일: {company.get('next_earnings') or '-'}",
        f"시가총액: {cap_text}",
        f"PER: {company.get('per') if company.get('per') is not None else '-'}",
        f"요약 대상 여부: {company.get('summary') or '-'}",
    ])


def _build_prompt(ticker: str, date: str, company: dict, transcript: str,
                  previous: str) -> str:
    with open(PROMPT_PATH, encoding="utf-8") as f:
        template = string.Template(f.read())
    truncated = transcript[:MAX_TRANSCRIPT_CHARS]
    transcript_note = ""
    if len(transcript) > MAX_TRANSCRIPT_CHARS:
        transcript_note = (
            f"\n[주의] 전사 원문이 {len(transcript):,}자로 길어 앞 {MAX_TRANSCRIPT_CHARS:,}자만 포함했습니다.\n"
        )
    return template.substitute(
        ticker=ticker,
        date=date,
        company=_company_context(company),
        previous=previous or "이전 요약 없음",
        transcript=transcript_note + truncated,
    )


def _normalize_summary(text: str) -> str:
    text = re.sub(r"^```(?:markdown|md)?\s*", "", (text or "").strip(), flags=re.I)
    text = re.sub(r"\s*```$", "", text).strip()
    lines = text.splitlines()
    start = None
    for i, line in enumerate(lines):
        if re.match(r"^\s*1\.", line):
            start = i
            break
    if start is None:
        return ""
    cleaned = []
    for raw in lines[start:]:
        line = raw.strip()
        if not line:
            continue
        line = re.sub(r"^#{1,6}\s*", "", line)
        line = re.sub(r"\*\*(.+?)\*\*", r"\1", line)
        line = re.sub(r"`([^`]+)`", r"\1", line)
        line = re.sub(r"^\s*[-*•]\s+", "", line)
        line = " ".join(line.split())
        if not line or line.startswith("출처:") or line.startswith("http"):
            continue
        if re.match(r"^\d+\.", line) and cleaned:
            cleaned.append("")
        cleaned.append(line)
    if not cleaned or not re.match(r"^1\.", cleaned[0]):
        return ""
    sections = sum(1 for line in cleaned if re.match(r"^\d+\.", line))
    if sections < MIN_SECTIONS:
        return ""
    result = "\n".join(cleaned).strip()
    if len(result) > MAX_OUTPUT_CHARS:
        return ""
    return result + "\n"


def _write_atomic(path: str, text: str) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{os.path.basename(path)}.", suffix=".tmp",
                               dir=os.path.dirname(path))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        os.replace(tmp, path)
        try:
            os.chmod(path, 0o644)
        except OSError:
            pass
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _draft_path(ticker: str, date: str) -> str:
    return os.path.join(DRAFT_DIR, f"{_safe_name(ticker)}_{date}.txt")


def _summary_path(ticker: str, date: str) -> str:
    return os.path.join(SUMMARY_DIR, f"{_safe_name(ticker)}_{date}.txt")


def _call_summary(prompt: str) -> tuple:
    system = (
        "당신은 한국어 실적 콜·미팅 분석가입니다. 제공된 자료에 없는 숫자나 인용을 "
        "만들지 않으며, 확인할 수 없는 내용은 '자료에 없음'이라고 표시합니다. "
        "요구된 번호 섹션 형식만 출력합니다."
    )
    messages = [
        {"role": "system", "content": system},
        {"role": "user", "content": prompt},
    ]
    max_tokens = 6000
    strict = False
    last_error = "요약 생성 실패"
    for attempt in range(1, 4):
        user = prompt
        if strict:
            user += (
                "\n\n[형식 재작성]\n이전 응답은 형식이 맞지 않았습니다. "
                "반드시 '1. 핵심 결론'부터 '6. 리스크·관전 포인트'까지 번호 섹션을 만들고, 각 제목 아래에 "
                "불릿 없이 평문 1~4줄만 쓰세요. 다른 서두나 맺음말은 쓰지 마세요."
            )
        result = llm.chat(
            [{"role": "system", "content": system},
             {"role": "user", "content": user}],
            max_tokens=max_tokens,
            temperature=0.2 if not strict else 0.1,
            reasoning_effort="minimal",
        )
        usage = result.get("usage") or {}
        finish = result.get("finish_reason") or ""
        print(
            f"  LLM 시도 {attempt}/3, max_tokens={max_tokens}, "
            f"모델={result.get('model') or llm.model_name()}, "
            f"토큰={usage.get('total_tokens', '-')}, finish={finish or '-'}"
        )
        if finish == "length":
            last_error = f"응답이 max_tokens({max_tokens})에서 잘렸습니다."
            print(f"  [재시도] {last_error}")
            if max_tokens < 8000:
                max_tokens = 8000
                continue
            raise EarningsError(last_error)
        summary = _normalize_summary(result.get("text") or "")
        if summary:
            return summary, usage
        last_error = "번호 섹션 형식이 아니거나 분량이 적절하지 않습니다."
        print(f"  [재시도] {last_error}")
        strict = True
    raise EarningsError(last_error)


def run(date: str = "", ticker: str = "", force: bool = False,
        dry_run: bool = False, print_prompt: bool = False,
        publish: bool = False, transcript_path: str = "", notion_url: str = "") -> int:
    """전사 파일을 읽어 draft를 만들고, publish=True일 때만 summary/index에 반영한다."""
    ticker, date, path = _choose_transcript(ticker, date, transcript_path)
    today = datetime.datetime.now(KST).date().isoformat()
    if date > today:
        raise EarningsError(f"미래 날짜 전사는 요약할 수 없습니다: {date}")
    is_domestic = re.fullmatch(r"\d{6}", ticker) is not None  # 국내 탐방ㆍ콜 노트는 노션 표 대상이 아님
    if publish and not is_domestic and not notion_url:
        raise EarningsError("전문을 노션에 먼저 올리고 --notion-url로 그 페이지 주소를 지정하세요.")
    transcript = _read_text(path)
    print(f"  전사 사용: {ticker}_{date}.txt ({len(transcript):,}자)")
    company = _load_company(ticker)
    previous = _previous_summary(ticker, date)
    prompt = _build_prompt(ticker, date, company, transcript, previous)

    draft_path = _draft_path(ticker, date)
    summary_path = _summary_path(ticker, date)
    if publish and os.path.exists(summary_path) and not force:
        print(f"{summary_path} 가 이미 있습니다. 덮어쓰려면 --force를 사용하세요.")
        return 2

    if print_prompt:
        print(f"  이전 요약: {'있음' if previous else '없음'}")
        print(f"  회사 정보: {'있음' if company else '없음'}")
        print(f"  프롬프트 길이: {len(prompt):,}자")
        print("  --- 프롬프트 앞부분 ---")
        print(prompt[:3000].rstrip())
        print("  ---")
        return 0

    if os.path.exists(draft_path) and not force and not dry_run:
        if publish:
            print(f"기존 draft를 publish합니다: {draft_path}")
            text = _read_text(draft_path)
        else:
            print(f"draft가 이미 있습니다: {draft_path} (다시 만들려면 --force)")
            return 0
    else:
        summary, usage = _call_summary(prompt)
        text = summary
        if not dry_run:
            _write_atomic(draft_path, text)
            print(f"draft 저장: {draft_path}")
        print(f"  요약 길이: {len(text):,}자, 토큰: {usage.get('total_tokens', '-')}")

    if dry_run:
        print("\n----- 요약 draft 미리보기 (파일 쓰지 않음) -----")
        print(text.rstrip())
        print("----- 미리보기 끝 -----")
        return 0

    if publish:
        if os.path.exists(summary_path) and not force:
            print(f"{summary_path} 가 이미 있습니다. --force 없이는 덮어쓰지 않습니다.")
            return 2
        _write_atomic(summary_path, _with_notion(text, notion_url))
        sync.write_summary_index()
        print(f"summary 저장: {summary_path}")
        print("earnings/summary/index.json 갱신 완료")
        print("공개 반영은 검토 후 GitHub main에 커밋ㆍ푸시하면 다음 06:00 배치에서 됩니다.")
    return 0


def mark_missing(ticker: str, date: str, force: bool = False) -> int:
    """전문을 끝내 못 구한 콜: 요약 자리에 안내문만 둔다.

    서버는 요약 파일을 추가ㆍ갱신만 하므로 지우지 않고 안내문으로 덮어쓴다.
    """
    path = _summary_path(ticker, date)
    if os.path.exists(path) and not force:
        print(f"{path} 가 이미 있습니다. 안내문으로 바꾸려면 --force를 사용하세요.")
        return 2
    _write_atomic(path, MISSING_TEXT)
    sync.write_summary_index()
    print(f"전문 없음 표시: {path}")
    return 0


def _date_arg(value: str) -> str:
    try:
        return datetime.date.fromisoformat(value).isoformat()
    except ValueError as exc:
        raise argparse.ArgumentTypeError("날짜는 YYYY-MM-DD 형식으로 입력하세요.") from exc


def _notion_arg(value: str) -> str:
    url = value.split("?")[0].strip()
    if not NOTION_URL_RE.fullmatch(url):
        raise argparse.ArgumentTypeError("노션 주소는 https://app.notion.com/p/<페이지 ID> 형식이어야 합니다.")
    return url


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except AttributeError:
            pass

    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--ticker", help="티커 (예: MU, 005930)")
    parser.add_argument("--date", type=_date_arg, help="전사 날짜 (기본: 가장 최근 전사)")
    parser.add_argument("--transcript", help="전사 파일 경로를 직접 지정")
    parser.add_argument("--publish", action="store_true",
                        help="검토한 draft를 earnings/summary와 index에 반영")
    parser.add_argument("--notion-url", type=_notion_arg, default=None,
                        help="전문을 올린 노션 페이지 주소 (해외 실적 콜 --publish에 필수)")
    parser.add_argument("--missing", action="store_true",
                        help="전문을 못 구한 콜로 표시 (--ticker와 --date 필요, LLM 호출 없음)")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--dry-run", action="store_true", help="LLM 호출 후 파일을 쓰지 않음")
    group.add_argument("--print-prompt", action="store_true",
                       help="LLM 호출 없이 입력/프롬프트만 확인")
    parser.add_argument("--force", action="store_true",
                        help="기존 draft/summary도 덮어씀")
    args = parser.parse_args()

    if args.publish and (args.dry_run or args.print_prompt):
        parser.error("--publish는 --dry-run/--print-prompt와 함께 쓸 수 없습니다.")
    if args.missing:
        if not args.ticker or not args.date or args.publish or args.dry_run or args.print_prompt:
            parser.error("--missing은 --ticker, --date와만 함께 씁니다(--force 가능).")
        return mark_missing(args.ticker, args.date, args.force)
    if not args.ticker and not args.transcript:
        print("사용 가능한 전사(최근 30개):")
        for ticker, date, _ in _transcript_files()[-30:]:
            print(f"  {ticker}_{date}.txt")
        print("--ticker 또는 --transcript를 지정하세요.")
        return 2

    now = datetime.datetime.now(KST)
    print(f"[{now:%Y-%m-%d %H:%M:%S}] 실적 요약 시작"
          f" (ticker={args.ticker or '파일에서 추론'}, date={args.date or '최신'})")
    try:
        status = run(
            date=args.date or "",
            ticker=args.ticker or "",
            force=args.force,
            dry_run=args.dry_run,
            print_prompt=args.print_prompt,
            publish=args.publish,
            transcript_path=args.transcript or "",
            notion_url=args.notion_url or "",
        )
    except (llm.LLMError, EarningsError, OSError) as exc:
        print(f"[실패] {exc}")
        return 1
    except Exception:
        traceback.print_exc()
        print("[실패] 예상하지 못한 오류")
        return 1
    now = datetime.datetime.now(KST)
    print(f"[{now:%Y-%m-%d %H:%M:%S}] 실적 요약 종료 (exit {status})")
    return status


if __name__ == "__main__":
    raise SystemExit(main())

