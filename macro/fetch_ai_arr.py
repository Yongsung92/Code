"""
Anthropic·OpenAI 2사 합산 ARR과 SpaceX 별도 연환산 매출을 갱신하는 배치 스크립트.

Anthropic·OpenAI는 06.ai의 공개 추정 이력을 사용한다.
  - 2024-01-01~ : 주간 추정 이력 CSV (/data/openai-anthropic-run-rate.csv)
  - 2026-10-18~ : 일별 추정 로그 CSV (/data/openai-anthropic-forecast-log.csv, target=now)
  - 매 실행일   : 06.ai 페이지의 'today' 최신 추정치를 추가로 누적한다.
2026-10-18 이전 일별 이력은 06.ai가 공개하지 않으므로 주간 추정치로 채운다.
SpaceX는 마지막으로 기록된 연환산 매출을 유지한다(새 분기 실적이 나오면
spacex_reports에 추가).

출력: macro/ai_arr.json
사용: python macro/fetch_ai_arr.py
"""
import csv
import datetime
import io
import json
import os
import re
import sys
import traceback

import requests

OUT_DIR = os.path.dirname(os.path.abspath(__file__))
OUT_PATH = os.path.join(OUT_DIR, "ai_arr.json")
URL = "https://06.ai/trackers/openai-anthropic-revenue"
WEEKLY_URL = "https://06.ai/data/openai-anthropic-run-rate.csv"
DAILY_URL = "https://06.ai/data/openai-anthropic-forecast-log.csv"
HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}

NOTE = (
    "Anthropic·OpenAI ARR(연환산 run-rate) 2사 합산 추이. "
    "2026-10-18 이후는 06.ai 일별 추정 로그, 그 이전은 06.ai 주간 추정 이력이며 "
    "매 실행일의 06.ai 최신 추정치를 추가로 누적한다. "
    "SpaceX는 합산에서 제외하고 별도 연환산 매출로 표시. "
    "회사별 회계 기준과 발표 시점이 달라 방향성 지표로만 볼 것."
)


def _estimate(html: str, company: str) -> float:
    """06.ai 페이지의 'Anthropic, today $101B' 같은 최신 추정치를 읽는다."""
    match = re.search(
        rf"{re.escape(company)}\s*,\s*today[\s\S]{{0,240}}?\$\s*([0-9][0-9,.]*)\s*B",
        html,
        re.IGNORECASE,
    )
    if not match:
        return None
    try:
        return float(match.group(1).replace(",", ""))
    except ValueError:
        return None


def _load() -> dict:
    if not os.path.exists(OUT_PATH):
        return {"updated_at": "", "unit": "$B", "points": []}
    with open(OUT_PATH, encoding="utf-8") as f:
        return json.load(f)


def _get_text(url: str) -> str:
    resp = requests.get(url, headers=HEADERS, timeout=30)
    resp.raise_for_status()
    return resp.text


def _series_from_csv(url: str, value_key: str, filter_key: str, filter_value: str) -> dict:
    """06.ai CSV -> {date: {'anthropic': x, 'openai': y}} (두 회사가 모두 있는 날짜만)."""
    by_date = {}
    for row in csv.DictReader(io.StringIO(_get_text(url))):
        if (row.get(filter_key) or "").strip().lower() != filter_value:
            continue
        lab = (row.get("lab") or "").strip().lower()
        if lab not in ("anthropic", "openai"):
            continue
        date = (row.get("date") or "").strip()
        try:
            value = float(row.get(value_key))
        except (TypeError, ValueError):
            continue
        by_date.setdefault(date, {})[lab] = value
    return {d: v for d, v in by_date.items() if "anthropic" in v and "openai" in v}


def _weekly_series() -> dict:
    return _series_from_csv(WEEKLY_URL, "run_rate_usd_b", "type", "estimate")


def _daily_series() -> dict:
    return _series_from_csv(DAILY_URL, "value", "target", "now")


def _spacex_reports(data: dict, points: list) -> list:
    """SpaceX 분기 보도값 단계(날짜 오름차순, 값이 바뀌는 시점만)."""
    saved = data.get("spacex_reports")
    if saved:
        return sorted(saved, key=lambda r: r["date"])
    steps = []
    for p in sorted(points, key=lambda x: x.get("date") or ""):
        value, date = p.get("spacex"), p.get("date")
        if value is None or not date:
            continue
        if not steps or steps[-1]["value"] != value:
            steps.append({"date": date, "value": value})
    return steps


def _spacex_at(reports: list, date: str, fallback):
    value = reports[0]["value"] if reports else fallback
    for r in reports:
        if r["date"] <= date:
            value = r["value"]
        else:
            break
    return value


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except AttributeError:
            pass

    data = _load()
    old_points = data.get("points") or []
    reports = _spacex_reports(data, old_points)
    fallback_spacex = reports[-1]["value"] if reports else None

    series = {}
    source_for = {}
    weekly_ok = False
    try:
        weekly = _weekly_series()
        if weekly:
            weekly_ok = True
            for d, v in weekly.items():
                series[d] = v
                source_for[d] = WEEKLY_URL
    except (requests.RequestException, ValueError, KeyError, UnicodeDecodeError) as exc:
        print(f"[경고] 06.ai 주간 ARR 이력 조회 실패: {exc}")
    if not weekly_ok:
        for p in old_points:
            d = p.get("date")
            if d and p.get("anthropic") is not None and p.get("openai") is not None:
                series[d] = {"anthropic": p["anthropic"], "openai": p["openai"]}
                source_for[d] = URL

    try:
        for d, v in _daily_series().items():
            series[d] = v
            source_for[d] = DAILY_URL
    except (requests.RequestException, ValueError, KeyError, UnicodeDecodeError) as exc:
        print(f"[경고] 06.ai 일별 ARR 로그 조회 실패: {exc}")

    # 이력 CSV에 아직 없는 최근 자체 기록(페이지 today로 쌓인 날)은 유지한다.
    last_src = max(series) if series else ""
    for p in old_points:
        d = p.get("date")
        if d and d > last_src and p.get("anthropic") is not None and p.get("openai") is not None:
            series.setdefault(d, {"anthropic": p["anthropic"], "openai": p["openai"]})
            source_for.setdefault(d, URL)

    today = datetime.date.today().isoformat()
    try:
        page = _get_text(URL)
        anthropic = _estimate(page, "Anthropic")
        openai = _estimate(page, "OpenAI")
    except (requests.RequestException, ValueError) as exc:
        print(f"[경고] 06.ai 오늘 ARR 조회 실패: {exc}")
        anthropic = openai = None
    if anthropic is not None and openai is not None:
        series[today] = {"anthropic": round(anthropic, 1), "openai": round(openai, 1)}
        source_for[today] = URL
        print(
            f"AI ARR {today}: Anthropic {anthropic:.1f}B + OpenAI {openai:.1f}B "
            f"= {round(anthropic + openai, 1)}B (2사 합산, SpaceX {fallback_spacex}B 별도)"
        )

    if not series:
        print("[경고] 수집된 ARR 데이터가 없어 기존 파일을 유지합니다.")
        return 0
    if fallback_spacex is None:
        print("[경고] SpaceX 기준값을 찾지 못해 기존 파일을 유지합니다.")
        return 0

    labels = {
        WEEKLY_URL: "06.ai weekly ARR history",
        DAILY_URL: "06.ai daily estimate log",
        URL: "06.ai ARR tracker",
    }
    points = []
    for d in sorted(series):
        a = round(series[d]["anthropic"], 1)
        o = round(series[d]["openai"], 1)
        src = source_for.get(d, URL)
        points.append({
            "date": d,
            "anthropic": a,
            "openai": o,
            "spacex": _spacex_at(reports, d, fallback_spacex),
            "total": round(a + o, 1),
            "basis": "estimated",
            "sources": [{"label": labels.get(src, "06.ai ARR tracker"), "url": src}],
        })

    data["points"] = points
    data["updated_at"] = today if today in series else max(series)
    data["note"] = NOTE
    old_sources = data.get("sources") or []
    extra_sources = [s for s in old_sources if "06.ai" not in s and "Dealroom" not in s]
    data["sources"] = [
        "06.ai ARR tracker", "06.ai weekly ARR history CSV", "06.ai daily estimate log CSV"
    ] + extra_sources
    old_urls = data.get("source_urls") or []
    extra_urls = [u for u in old_urls if "06.ai" not in u and "dealroom" not in u.lower()]
    data["source_urls"] = [URL, WEEKLY_URL, DAILY_URL] + extra_urls
    data["spacex_reports"] = reports
    data.setdefault("unit", "$B")
    data.setdefault("total_basis", "Anthropic + OpenAI (SpaceX 제외)")

    with open(OUT_PATH, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)

    print(f"AI ARR 이력 {len(points)}개 포인트 ({points[0]['date']} ~ {points[-1]['date']}) -> {OUT_PATH}")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception:
        traceback.print_exc()
        raise SystemExit(1)
