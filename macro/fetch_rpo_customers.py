"""
RPO 고객 구성 자동 갱신: 새 SEC 공시·뉴스에 고객명/금액이 명시된 경우만 갱신하고,
불확실하거나 새 근거가 없으면 기존 값을 유지한다.

입력:
  - macro/rpo_customers.json (기존 행)
  - SEC EDGAR 최근 공시(8-K·10-Q·10-K, financials/cache)
  - news/news_raw.csv 최근 기사
  - earnings/transcripts·summary (있으면)
출력:
  - macro/rpo_customers.json (스키마 유지, sources 갱신)
사용:
  python macro/fetch_rpo_customers.py
  python macro/fetch_rpo_customers.py --dry-run
"""
import argparse
import csv
import datetime
import json
import os
import re
import sys
import traceback

from bs4 import BeautifulSoup

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
for _p in (ROOT, os.path.join(ROOT, "financials")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from llm import client as llm  # noqa: E402
import edgar  # noqa: E402

OUT_PATH = os.path.join(HERE, "rpo_customers.json")
RAW_NEWS = os.path.join(ROOT, "news", "news_raw.csv")
FORMS = ("8-K", "10-Q", "10-K", "10-Q/A", "10-K/A")
KEYWORDS = ("rpo", "remaining performance", "backlog", "contract", "customer",
            "고객", "수주", "계약", "openai", "anthropic", "meta", "azure", "aws", "tpu")
MAX_FILING_TEXT = 12000
MAX_SOURCES_PER_COMPANY = 4

COMPANIES = [
    {"match": "마이크로소프트", "ticker": "MSFT", "terms": ("microsoft", "msft", "azure")},
    {"match": "아마존", "ticker": "AMZN", "terms": ("amazon", "amzn", "aws")},
    {"match": "알파벳", "ticker": "GOOGL", "terms": ("alphabet", "google", "googl", "gcp")},
    {"match": "오라클", "ticker": "ORCL", "terms": ("oracle", "orcl")},
    {"match": "코어위브", "ticker": "CRWV", "terms": ("coreweave", "crwv")},
]


def _today() -> str:
    return datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=9))).date().isoformat()


def _has_keyword(text: str) -> bool:
    low = (text or "").lower()
    return any(k in low for k in KEYWORDS)


def _snippets(text: str, limit: int = MAX_FILING_TEXT) -> str:
    """키워드 주변만 잘라 LLM 입력으로 쓴다(보고서 전체를 넣지 않는다)."""
    text = " ".join((text or "").split())
    if not text:
        return ""
    low = text.lower()
    positions = sorted({m.start() for k in KEYWORDS for m in re.finditer(re.escape(k), low)})
    if not positions:
        return ""
    chunks, end = [], 0
    for pos in positions:
        if pos < end:
            continue
        start = max(0, pos - 500)
        end = min(len(text), pos + 900)
        chunks.append(text[start:end])
        if sum(len(x) for x in chunks) >= limit:
            break
    return "\n".join(chunks)[:limit]


def _filing_sources(company: dict, cutoff: str) -> list:
    sym = company["ticker"]
    try:
        cik = edgar.cik_of(sym)
        subs = edgar.submissions(cik)
    except Exception as exc:
        print(f"  [{sym}] SEC 목록 조회 실패: {exc}")
        return []
    picks = []
    for f in subs:
        if f.get("form") not in FORMS or (f.get("date") or "") <= cutoff:
            continue
        if f.get("date") and f.get("accession") and f.get("primary"):
            picks.append(f)
        if len(picks) >= 2:
            break
    out = []
    for f in picks:
        try:
            url = edgar.filing_url(cik, f["accession"], f["primary"])
            acc = f["accession"].replace("-", "")
            html = edgar.sec_get(url, cache_name=f"rpo_cust_{acc}.html")
            soup = BeautifulSoup(html, "html.parser")
            for tag in soup(["script", "style"]):
                tag.decompose()
            text = " ".join(soup.get_text(" ").split())
            snip = _snippets(text)
            if snip:
                out.append({
                    "label": f"SEC {f['form']} {f['date']}",
                    "url": url,
                    "text": snip,
                })
        except Exception as exc:
            print(f"  [{sym}] {f.get('form')} {f.get('date')} 본문 조회 실패: {exc}")
    return out


def _news_sources(company: dict, cutoff: str) -> list:
    if not os.path.exists(RAW_NEWS):
        return []
    terms = company["terms"]
    out = []
    try:
        with open(RAW_NEWS, encoding="utf-8-sig", newline="") as f:
            rows = list(csv.DictReader(f))
    except (OSError, ValueError):
        return []
    for r in rows:
        date = (r.get("date") or "").strip()
        if not date or date <= cutoff:
            continue
        blob = f"{r.get('title') or ''} {r.get('desc') or ''}".lower()
        if not any(t in blob for t in terms) or not _has_keyword(blob):
            continue
        title = " ".join((r.get("title") or "").split())
        desc = " ".join((r.get("desc") or "").split())[:500]
        out.append({
            "label": f"뉴스 {date}: {title[:60]}",
            "url": r.get("url") or "",
            "text": f"{title} — {desc}",
        })
        if len(out) >= MAX_SOURCES_PER_COMPANY:
            break
    return out


def _summary_sources(company: dict, cutoff: str) -> list:
    """로컬 실적 요약/전사가 새 날짜로 있으면 입력에 보탠다."""
    ticker = company["ticker"]
    out = []
    for sub in ("summary", "transcripts"):
        folder = os.path.join(ROOT, "earnings", sub)
        if not os.path.isdir(folder):
            continue
        for name in sorted(os.listdir(folder), reverse=True):
            m = re.fullmatch(rf"{re.escape(ticker)}_(\d{{4}}-\d{{2}}-\d{{2}}).*\.txt", name)
            if not m or m.group(1) <= cutoff:
                continue
            try:
                text = open(os.path.join(folder, name), encoding="utf-8", errors="replace").read()
            except OSError:
                continue
            snip = _snippets(text)
            if snip:
                out.append({"label": f"{sub} {m.group(1)}", "url": "", "text": snip})
            if len(out) >= 2:
                break
        if len(out) >= 2:
            break
    return out


def _llm_update(company: dict, current: str, sources: list) -> dict:
    blocks = "\n\n".join(f"[{s['label']}]\n{s['text']}" for s in sources)
    prompt = (
        "RPO 고객 구성은 회사가 정기적으로 공시하지 않는 경우가 많습니다. 아래 [현재 구성]과 "
        "[새 근거]만 보고, 새 근거에 고객명·금액·기간이 명시된 경우에만 구성을 갱신하세요.\n"
        "- 새 근거에 없는 추정·전망·고객명을 만들어내지 마세요.\n"
        "- 고객명과 금액이 새 근거에 함께 명시되지 않았으면 update=false로 기존 값을 유지하세요.\n"
        "- 언론·추정이면 basis를 estimated, 회사/SEC 명시이면 reported로 쓰세요.\n"
        "- 출력은 JSON 하나만: "
        '{"update": true/false, "composition": "한국어 구성 요약", "basis": "reported|estimated", "reason": "짧은 근거"}\n\n'
        f"[회사] {company['ticker']}\n[현재 구성]\n{current}\n\n[새 근거]\n{blocks}"
    )
    result = llm.chat(
        [{"role": "system", "content": "당신은 RPO 고객 구성 편집자입니다. 반드시 JSON만 출력합니다."},
         {"role": "user", "content": prompt}],
        max_tokens=1800, temperature=0.0, reasoning_effort="minimal",
    )
    text = result.get("text") or ""
    match = re.search(r"\{.*\}", text, flags=re.S)
    if not match:
        raise ValueError("LLM 응답에서 JSON을 찾지 못했습니다")
    return json.loads(match.group(0))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dry-run", action="store_true", help="파일을 저장하지 않고 변경 예정만 출력")
    args = parser.parse_args()

    with open(OUT_PATH, encoding="utf-8") as f:
        data = json.load(f)
    cutoff = data.get("last_checked") or data.get("updated_at") or ""
    today = _today()
    rows = data.get("rows") or []
    changed = []
    checked_sources = []

    for company in COMPANIES:
        row = next((r for r in rows if len(r) >= 2 and company["match"] in (r[0] or "")), None)
        if not row:
            continue
        sources = (_filing_sources(company, cutoff)
                   + _news_sources(company, cutoff)
                   + _summary_sources(company, cutoff))
        if not sources:
            continue
        print(f"[{company['ticker']}] 새 근거 {len(sources)}건 -> LLM 검토")
        try:
            verdict = _llm_update(company, row[1], sources)
        except Exception as exc:
            print(f"  [{company['ticker']}] LLM 검토 실패, 기존 값 유지: {exc}")
            continue
        if not verdict.get("update") or not (verdict.get("composition") or "").strip():
            print(f"  [{company['ticker']}] 명시 근거 없음 -> 기존 값 유지")
            continue
        composition = " ".join(str(verdict["composition"]).split())
        if len(composition) < 20:
            print(f"  [{company['ticker']}] 갱신 내용이 너무 짧아 유지")
            continue
        if composition != row[1]:
            row[1] = composition
            changed.append(company["ticker"])
        for s in sources:
            if s["label"] not in data.setdefault("sources", []):
                data["sources"].append(s["label"])
            checked_sources.append({"ticker": company["ticker"], "label": s["label"], "url": s["url"]})

    data["last_checked"] = today
    data["note"] = (
        "RPO 고객 구성은 회사가 정기적으로 공시하지 않아 실적 콜 발언·계약 공시·언론 보도로 정리한다. "
        "새 SEC 공시·뉴스에 고객명·금액이 명시된 경우만 자동 갱신하고, 불확실하면 기존 값을 유지한다. "
        "비중은 회사 공식 수치가 아니면 '추정'으로 표시."
    )
    if changed:
        data["updated_at"] = today
        if checked_sources:
            data["source_details"] = checked_sources

    print(f"RPO 고객 구성: 갱신 {changed or '없음'} (기준 {cutoff or '-'} -> {today})")
    if not args.dry_run:
        with open(OUT_PATH, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=1)
    elif changed:
        print("[dry-run] 파일을 저장하지 않았습니다.")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception:
        traceback.print_exc()
        raise SystemExit(1)
