"""
AI CAPEX 가이던스 자동 갱신: 회사 실적발표·SEC 공시·뉴스에 CAPEX 수치가
명시된 경우에만 ai_capex.json의 CAPEX 가이던스 표를 갱신한다.

- 대상: title에 CAPEX와 가이던스가 들어간 표의 회사별 셀만
- 제외: Goldman Sachs 등 데이터센터 전력(GW)·리서치 전망 표는 수동 유지
- 새 근거가 없거나 불확실하면 기존 값 유지
입력: macro/ai_capex.json, SEC EDGAR 최근 공시, news/news_raw.csv, 로컬 실적 요약
출력: macro/ai_capex.json (last_checked, auto_sources, 갱신 셀)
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

OUT_PATH = os.path.join(HERE, "ai_capex.json")
RAW_NEWS = os.path.join(ROOT, "news", "news_raw.csv")
FORMS = ("8-K", "10-Q", "10-K", "10-Q/A", "10-K/A")
KEYWORDS = ("capital expenditure", "capital expenditures", "capex", "data center",
            "data center power", "guidance", "설비투자", "데이터센터", "가이던스", "2026", "2027")
MAX_FILING_TEXT = 12000
MAX_SOURCES_PER_COMPANY = 4

COMPANIES = [
    {"match": "마이크로소프트", "ticker": "MSFT", "terms": ("microsoft", "msft", "azure")},
    {"match": "아마존", "ticker": "AMZN", "terms": ("amazon", "amzn", "aws")},
    {"match": "알파벳", "ticker": "GOOGL", "terms": ("alphabet", "google", "googl", "gcp")},
    {"match": "메타", "ticker": "META", "terms": ("meta", "meta platforms")},
    {"match": "오라클", "ticker": "ORCL", "terms": ("oracle", "orcl")},
    {"match": "코어위브", "ticker": "CRWV", "terms": ("coreweave", "crwv")},
    {"match": "테슬라", "ticker": "TSLA", "terms": ("tesla", "tsla")},
    {"match": "xAI", "ticker": "", "terms": ("xai", "spacex", "grok")},
]


def _today() -> str:
    return datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=9))).date().isoformat()


def _has_keyword(text: str) -> bool:
    low = (text or "").lower()
    return any(k in low for k in KEYWORDS)


def _snippets(text: str, limit: int = MAX_FILING_TEXT) -> str:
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


def _sec_sources(company: dict, cutoff: str) -> list:
    sym = company["ticker"]
    if not sym:
        return []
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
            html = edgar.sec_get(url, cache_name=f"ai_capex_{acc}.html")
            soup = BeautifulSoup(html, "html.parser")
            for tag in soup(["script", "style"]):
                tag.decompose()
            text = " ".join(soup.get_text(" ").split())
            snip = _snippets(text)
            if snip:
                out.append({"label": f"SEC {f['form']} {f['date']}", "url": url, "text": snip})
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
    ticker = company["ticker"]
    if not ticker:
        return []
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


def _target_tables(data: dict) -> list:
    return [t for t in data.get("tables", [])
            if "CAPEX" in (t.get("title") or "") and "가이던스" in (t.get("title") or "")]


def _company_rows(data: dict, company: dict) -> list:
    out = []
    for t in _target_tables(data):
        head = t.get("head") or []
        for row in t.get("rows") or []:
            if row and company["match"] in str(row[0]):
                out.append({"table": t.get("title") or "", "head": head, "row": row})
    return out


def _llm_update(company: dict, rows: list, sources: list) -> dict:
    blocks = "\n\n".join(f"[{s['label']}]\n{s['text']}" for s in sources)
    table_text = json.dumps(rows, ensure_ascii=False, indent=1)
    prompt = (
        "아래 [현재 CAPEX 표]와 [새 근거]만 보고, 새 근거에 해당 회사의 CAPEX 금액·가이던스가 "
        "명시된 경우에만 표의 칸을 갱신하세요.\n"
        "- 새 근거에 명시되지 않은 수치·전망을 만들어내지 마세요.\n"
        "- 회사명/금액/분기가 명시되지 않았으면 updates를 빈 배열로 두세요.\n"
        "- 데이터센터 GW·Goldman Sachs 등 리서치 전망은 갱신 대상이 아닙니다.\n"
        "- 표의 column은 [현재 CAPEX 표]의 head에 있는 값과 정확히 같아야 합니다.\n"
        "- 언론·추정이면 basis=estimated, 회사/SEC 명시이면 reported.\n"
        "- JSON 하나만: "
        '{"updates":[{"table":"표 제목","column":"3Q26","value":"135~145","basis":"reported|estimated","reason":"짧은 근거"}]}\n\n'
        f"[회사] {company['match']}\n[현재 CAPEX 표]\n{table_text}\n\n[새 근거]\n{blocks}"
    )
    result = llm.chat(
        [{"role": "system", "content": "당신은 AI CAPEX 표 편집자입니다. 반드시 JSON만 출력합니다."},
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
    changed = []
    checked = []

    for company in COMPANIES:
        rows = _company_rows(data, company)
        if not rows:
            continue
        sources = (_sec_sources(company, cutoff)
                   + _news_sources(company, cutoff)
                   + _summary_sources(company, cutoff))
        if not sources:
            continue
        print(f"[{company['match']}] 새 근거 {len(sources)}건 -> LLM 검토")
        try:
            verdict = _llm_update(company, rows, sources)
        except Exception as exc:
            print(f"  [{company['match']}] LLM 검토 실패, 기존 값 유지: {exc}")
            continue
        updates = verdict.get("updates") or []
        if not updates:
            print(f"  [{company['match']}] 명시 근거 없음 -> 기존 값 유지")
            continue
        for u in updates:
            col = str(u.get("column") or "").strip()
            val = " ".join(str(u.get("value") or "").split())[:80]
            if not col or not val:
                continue
            target = None
            for t in _target_tables(data):
                if u.get("table") and u["table"] != t.get("title"):
                    continue
                if col not in (t.get("head") or []):
                    continue
                row = next((r for r in t.get("rows") or [] if r and company["match"] in str(r[0])), None)
                if row is not None:
                    target = (t, row, (t["head"]).index(col))
                    break
            if not target:
                print(f"  [{company['match']}] 표/열 검증 실패: {u}")
                continue
            t, row, idx = target
            old = row[idx] if idx < len(row) else ""
            if val == old:
                continue
            row[idx] = val
            changed.append(f"{company['match']} {t['title']} {col}: {old} -> {val}")
            for s in sources:
                if s["label"] not in data.setdefault("auto_sources", []):
                    data["auto_sources"].append(s["label"])
                checked.append({"company": company["match"], "label": s["label"], "url": s["url"]})
        print(f"  [{company['match']}] 검토 완료")

    data["last_checked"] = today
    data["note"] = (
        "하이퍼스케일러 CAPEX 가이던스. 회사 실적발표·SEC·뉴스에 명시된 CAPEX만 자동 갱신하고, "
        "근거가 없거나 불확실하면 기존 값을 유지한다."
    )
    if changed:
        data["updated_at"] = today
        if checked:
            data["source_details"] = checked
    print(f"AI CAPEX: 갱신 {len(changed)}건 (기준 {cutoff or '-'} -> {today})")
    for c in changed:
        print("  ", c)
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
