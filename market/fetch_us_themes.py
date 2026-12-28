"""
테마 탭: 주달(judal.co.kr) 미국 주식 테마별 등락 데이터.

출처: https://www.judal.co.kr/usTheme (전체 미국 테마, 시가총액순 / page/2, page/3 …)
각 테마의 구분(섹터/테마), 종목 수, 등락률, 3일 합산(금일ㆍ전일ㆍ전전일),
52주 상승률ㆍ하락률, 테마지수, 시가총액(달러)을 수집한다.

출력: market/us_themes.json
"""
from __future__ import annotations

import datetime
import html
import json
import os
import re
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed

OUT_DIR = os.path.dirname(os.path.abspath(__file__))
OUT_PATH = os.path.join(OUT_DIR, "us_themes.json")
BASE_URL = "https://www.judal.co.kr/usTheme"
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120 Safari/537.36",
    "Accept-Language": "ko-KR,ko;q=0.9",
}
MAX_PAGES = 10
PAGE_SIZE = 100

ROW_RE = re.compile(r"<tr\b.*?</tr>", re.S)
TD_RE = re.compile(r"<td\b[^>]*>(.*?)</td>", re.S)
TAG_RE = re.compile(r"<[^>]+>")


def fetch_html(url: str) -> str:
    req = urllib.request.Request(url, headers=HEADERS)
    with urllib.request.urlopen(req, timeout=30) as res:
        return res.read().decode("utf-8", "replace")


def strip_tags(text: str) -> str:
    return html.unescape(TAG_RE.sub("", text)).strip()


def parse_pct(text: str):
    s = html.unescape(text or "").replace("%", "").replace(",", "").replace(" ", "").strip()
    if s in {"", "-"}:
        return None
    try:
        return float(s)
    except ValueError:
        return None


def parse_int(text: str):
    s = html.unescape(text or "").replace(",", "").replace(" ", "").strip()
    if not re.fullmatch(r"-?\d+", s):
        return None
    return int(s)


def parse_market_cap(text: str):
    """'40조 5090억 달러' -> (원화 아님, 달러 숫자, 원문)."""
    s = html.unescape(text or "").strip()
    jo = re.search(r"([\d,.]+)\s*조", s)
    eok = re.search(r"([\d,.]+)\s*억", s)
    value = 0.0
    if jo:
        value += float(jo.group(1).replace(",", "")) * 1e12
    if eok:
        value += float(eok.group(1).replace(",", "")) * 1e8
    if not jo and not eok:
        plain = re.search(r"([\d,.]+)", s)
        if plain:
            value = float(plain.group(1).replace(",", ""))
        else:
            return None, s
    return int(round(value)), s


def parse_day_tooltip(row: str) -> dict:
    """3일 합산 셀의 툴팁(금일/전일/전전일)에서 각 일별 등락률을 뽑는다.
    툴팁은 <td> 여는 태그의 data-bs-title 속성에 들어 있으므로 행 전체에서 찾는다."""
    out = {"daily": None, "prev1": None, "prev2": None}
    for raw in re.findall(r'data-bs-title="([^"]*)"', row):
        title = html.unescape(raw)
        if "금일" not in title:
            continue
        for key, label in (("daily", "금일"), ("prev1", "전일"), ("prev2", "전전일")):
            hit = re.search(label + r"\s*:\s*([+-]?[\d.,]+)\s*%", title)
            if hit:
                out[key] = parse_pct(hit.group(1))
        break
    return out


def theme_row(row: str) -> dict | None:
    if "/usTheme/" not in row or "us-star" not in row:
        return None
    idx_m = re.search(r'data-theme-idx="(\d+)"', row)
    if not idx_m:
        return None
    cells = TD_RE.findall(row)
    if len(cells) < 9:
        return None

    name_cell = cells[1]
    name_m = re.search(r'<a[^>]*us-tk[^>]*>(.*?)</a>', name_cell, re.S)
    if not name_m:
        return None
    name = strip_tags(name_m.group(1))
    desc_m = re.search(r'us-stock-info[^>]*title="([^"]*)"', name_cell)
    description = html.unescape(desc_m.group(1)) if desc_m else ""
    kind_m = re.search(r'class="us-badge"[^>]*>(.*?)</span>', row, re.S)
    kind = strip_tags(kind_m.group(1)) if kind_m else ""

    days = parse_day_tooltip(row)
    cap_value, cap_text = parse_market_cap(strip_tags(cells[8]))
    idx = idx_m.group(1)
    return {
        "id": idx,
        "name": name,
        "kind": kind,
        "description": description,
        "stockCount": parse_int(strip_tags(cells[2])),
        "changeRate": parse_pct(strip_tags(cells[3])),
        "daily": days["daily"] if days["daily"] is not None else parse_pct(strip_tags(cells[3])),
        "prev1": days["prev1"],
        "prev2": days["prev2"],
        "threeDay": parse_pct(strip_tags(cells[4])),
        "high52": parse_pct(strip_tags(cells[5])),
        "low52": parse_pct(strip_tags(cells[6])),
        "indexValue": parse_pct(strip_tags(cells[7])),
        "marketCapUsd": cap_value,
        "marketCapText": cap_text,
        "url": f"https://www.judal.co.kr/usTheme/{idx}",
    }


def fetch_leaders(theme_id: str) -> list:
    """테마 상세 페이지의 구성종목 표에서 등락률 상위 5종목을 뽑는다."""
    doc = fetch_html(f"{BASE_URL}/{theme_id}")
    members = []
    for row in ROW_RE.findall(doc):
        if "us-member-change" not in row:
            continue
        name_m = re.search(r'<a[^>]*class="us-tk"[^>]*>(.*?)</a>', row, re.S)
        chg_m = re.search(r"us-member-change.*?<span[^>]*>([^<]+)</span>", row, re.S)
        if not name_m or not chg_m:
            continue
        rate = parse_pct(chg_m.group(1))
        if rate is None:
            continue
        tick_m = re.search(r'class="us-member-ticker"[^>]*>(.*?)</a>', row, re.S)
        members.append({
            "name": strip_tags(name_m.group(1)),
            "ticker": strip_tags(tick_m.group(1)) if tick_m else "",
            "changeRate": rate,
        })
    members.sort(key=lambda m: m["changeRate"], reverse=True)
    return members[:5]


def fetch_page(page: int) -> tuple[list, int]:
    url = BASE_URL if page == 1 else f"{BASE_URL}/page/{page}"
    doc = fetch_html(url)
    rows = [theme_row(r) for r in ROW_RE.findall(doc)]
    rows = [r for r in rows if r]
    return rows, doc.count("/usTheme/")


def main() -> int:
    themes = []
    seen = set()
    try:
        for page in range(1, MAX_PAGES + 1):
            rows, _ = fetch_page(page)
            if not rows:
                break
            for row in rows:
                if row["id"] in seen:
                    continue
                seen.add(row["id"])
                themes.append(row)
            print(f"  {page}페이지: {len(rows)}개 테마")
            if len(rows) < PAGE_SIZE:
                break
            time.sleep(0.4)
    except Exception as e:
        print(f"주달 미국 테마 수집 실패: {e}")
        return 1

    if not themes:
        print("주달 미국 테마 목록을 읽지 못했습니다.")
        return 1

    print("  구성종목 상승률 상위 수집 중...")
    failed = 0
    done = 0
    with ThreadPoolExecutor(max_workers=5) as ex:
        futures = {ex.submit(fetch_leaders, t["id"]): t for t in themes}
        for fut in as_completed(futures):
            theme = futures[fut]
            try:
                theme["leaders"] = fut.result()
            except Exception as e:
                theme["leaders"] = []
                failed += 1
                if failed <= 5:
                    print(f"    {theme['name']}({theme['id']}) 실패: {e}")
            done += 1
            if done % 50 == 0:
                print(f"    {done}/{len(themes)}")
    print(f"  구성종목 수집 완료 (실패 {failed}개)")

    payload = {
        "updated_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M"),
        "source": BASE_URL,
        "count": len(themes),
        "themes": themes,
    }
    with open(OUT_PATH, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False)
    print(f"주달 미국 테마 -> {OUT_PATH} ({len(themes)}개, {payload['updated_at']})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
