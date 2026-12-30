"""
AI 모니터링 탭: LLM 토큰 가격 지수(전체 · 독점 모델 · 오픈 모델, 100만 토큰당 USD) 일별 수집.

출처: TrakToken Spend Index (https://www.traktoken.com/spend-index, CC BY 4.0 - 출처 표시와 링크 필요)
  - /downloads/ttsi.csv : 2025-12-01부터의 일별 전체 이력(매일 갱신)
OpenRouter 일간 상위 50개 모델의 사용량으로 가중한 단가(입력 80% + 출력 20%)이며,
2026-03-17 이전은 출처가 가격을 추정(price_extrapolated)해 사용량 구성 변화만 반영한다.
매 실행마다 전체 이력을 다시 받고, 받은 파일에 없는 기존 날짜는 지우지 않는다.
오픈 단가가 독점 단가 이상인 날은 출처의 분류 오류로 보고 두 값을 비운다(전체 값은 유지).

출력: macro/token_index.json
사용: python macro/fetch_token_index.py
"""
import csv
import datetime
import io
import json
import os
import sys

import requests

OUT_DIR = os.path.dirname(os.path.abspath(__file__))
OUT_PATH = os.path.join(OUT_DIR, "token_index.json")
CSV_URL = "https://www.traktoken.com/downloads/ttsi.csv"
PAGE_URL = "https://www.traktoken.com/spend-index"
HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}
# 출력 키 -> CSV 열 이름
COLUMNS = {"all": "spend_price_usd", "prop": "spend_price_f_usd", "open": "spend_price_o_usd"}


def _num(value):
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    return round(v, 4) if 0 < v < 1000 else None


def fetch_points() -> dict:
    """CSV 전체 이력 -> {날짜: {date, all, prop, open, est}}. 열 이름이 바뀌면 KeyError."""
    resp = requests.get(CSV_URL, headers=HEADERS, timeout=30)
    resp.raise_for_status()
    lines = [ln for ln in resp.content.decode("utf-8-sig").splitlines() if ln and not ln.startswith("#")]
    reader = csv.DictReader(io.StringIO("\n".join(lines)))
    missing = [c for c in ["date", *COLUMNS.values()] if c not in (reader.fieldnames or [])]
    if missing:
        raise KeyError(f"CSV 열이 없습니다: {', '.join(missing)}")
    out = {}
    for row in reader:
        try:
            date = datetime.date.fromisoformat((row["date"] or "")[:10]).isoformat()
        except ValueError:
            continue
        point = {"date": date, **{k: _num(row[c]) for k, c in COLUMNS.items()}}
        if point["all"] is None:
            continue
        # 오픈이 독점보다 비싼 날은 출처의 분류 오류로 본다(2026-11-25 하루: 독점 $1.13, 오픈 $2.33) -> 둘 다 비움
        if point["prop"] and point["open"] and point["open"] >= point["prop"]:
            print(f"[경고] {date} 독점 ${point['prop']} / 오픈 ${point['open']} 역전 -> 두 값은 비움")
            point["prop"] = point["open"] = None
        point["est"] = "price_extrapolated" in (row.get("flags") or "")
        out[date] = point
    return out


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")

    points = {}
    if os.path.exists(OUT_PATH):
        with open(OUT_PATH, encoding="utf-8") as f:
            points = {p["date"]: p for p in json.load(f).get("points") or []}
    try:
        fresh = fetch_points()
    except (requests.RequestException, KeyError, UnicodeDecodeError) as exc:
        print(f"토큰 가격 지수 수집 실패(기존 파일 유지): {exc}")
        return 1
    if not fresh:
        print("토큰 가격 지수 수집 실패(기존 파일 유지): 읽은 값이 없습니다")
        return 1
    points.update(fresh)

    rows = [points[d] for d in sorted(points)]
    payload = {
        "updated_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M"),
        "unit": "USD/1M tokens",
        "source": {"label": "TrakToken Spend Index", "url": PAGE_URL, "license": "CC BY 4.0"},
        "points": rows,
    }
    with open(OUT_PATH, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=1)
    last = rows[-1]
    print(f"토큰 가격 지수: {rows[0]['date']} ~ {last['date']} {len(rows)}일, "
          f"전체 ${last['all']} / 독점 ${last['prop']} / 오픈 ${last['open']} -> {OUT_PATH}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
