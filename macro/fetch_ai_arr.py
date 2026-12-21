"""
Anthropic·OpenAI 2사 합산 ARR과 SpaceX 별도 연환산 매출을 갱신하는 배치 스크립트.

Anthropic·OpenAI는 06.ai의 공개 일일 추정치를 읽고, SpaceX는 마지막으로
기록된 연환산 매출을 유지한다(새 분기 실적이 나오면 ai_arr.json의 마지막
spacex 값을 직접 갱신). 2026년 초~현재의 보도 기준 이력은 ai_arr.json에
seed로 보존한다.

출력: macro/ai_arr.json
사용: python macro/fetch_ai_arr.py
"""
import datetime
import json
import os
import re
import sys
import traceback

import requests

OUT_DIR = os.path.dirname(os.path.abspath(__file__))
OUT_PATH = os.path.join(OUT_DIR, "ai_arr.json")
URL = "https://06.ai/trackers/openai-anthropic-revenue"
HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}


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


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except AttributeError:
            pass

    data = _load()
    points = data.get("points") or []
    last_spacex = next(
        (p["spacex"] for p in reversed(points) if p.get("spacex") is not None), None
    )
    try:
        resp = requests.get(URL, headers=HEADERS, timeout=30)
        resp.raise_for_status()
        anthropic = _estimate(resp.text, "Anthropic")
        openai = _estimate(resp.text, "OpenAI")
    except (requests.RequestException, ValueError) as exc:
        print(f"[경고] 06.ai ARR 조회 실패, 기존 데이터를 유지합니다: {exc}")
        return 0

    if anthropic is None or openai is None or last_spacex is None:
        print("[경고] Anthropic/OpenAI 최신 추정치 또는 SpaceX 기준값을 찾지 못했습니다.")
        return 0

    today = datetime.date.today().isoformat()
    total = round(anthropic + openai, 1)  # 합산은 Anthropic+OpenAI 2사만(SpaceX는 별도)
    point = {
        "date": today,
        "anthropic": round(anthropic, 1),
        "openai": round(openai, 1),
        "spacex": last_spacex,
        "total": total,
        "basis": "estimated",
        "sources": [
            {"label": "06.ai ARR tracker", "url": URL},
        ],
    }
    by_date = {p.get("date"): p for p in points if p.get("date")}
    by_date[today] = point
    data["points"] = [by_date[d] for d in sorted(by_date)]
    data["updated_at"] = today
    with open(OUT_PATH, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)

    print(
        f"AI ARR {today}: Anthropic {anthropic:.1f}B + OpenAI {openai:.1f}B "
        f"= {total:.1f}B (2사 합산, SpaceX {last_spacex:.1f}B 별도) -> {OUT_PATH}"
    )
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception:
        traceback.print_exc()
        raise SystemExit(1)
