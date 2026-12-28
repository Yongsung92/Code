"""
테마 탭: 네이버 증권 국내 테마별 등락 순위 (일간ㆍ주간ㆍ월간).

출처: 네이버 증권 테마 순위 API (stock.naver.com/api/stockSecurity/rankings/v2/domestic/themes)
각 기간별로 등락률 순 테마 목록을 모아 상승ㆍ하락 종목 수, 상승률 상위 대표 종목,
시가총액ㆍ거래대금(원화)을 함께 저장한다.

출력: market/naver_themes.json
"""
import datetime
import json
import os
import time
import urllib.parse
import urllib.request

OUT_DIR = os.path.dirname(os.path.abspath(__file__))
OUT_PATH = os.path.join(OUT_DIR, "naver_themes.json")
API_URL = "https://stock.naver.com/api/stockSecurity/rankings/v2/domestic/themes"
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120 Safari/537.36",
    "Referer": "https://stock.naver.com/market/stock/kr/theme",
    "Accept": "application/json",
}
PERIODS = [("daily", "일간"), ("weekly", "주간"), ("monthly", "월간")]
MAX_PAGES = 8
PAGE_SIZE = 100


def num(value):
    """API가 문자열로 주는 숫자를 int/float로 바꾼다. 빈 값은 None."""
    if value is None or value == "":
        return None
    text = str(value).replace(",", "").strip()
    if text in {"", "-"}:
        return None
    try:
        return float(text) if "." in text else int(text)
    except ValueError:
        return None


def fetch_json(url: str) -> dict:
    req = urllib.request.Request(url, headers=HEADERS)
    with urllib.request.urlopen(req, timeout=20) as res:
        return json.loads(res.read().decode("utf-8"))


def theme_row(item: dict) -> dict:
    code = str(item.get("code") or "")
    leaders = []
    for row in (item.get("topByChangeRate") or [])[:5]:
        leaders.append({
            "code": str(row.get("code") or ""),
            "name": row.get("name") or "",
            "changeRate": num(row.get("value")),
        })
    return {
        "rank": num(item.get("ranking")),
        "code": code,
        "name": item.get("name") or "",
        "changeRate": num(item.get("changeRate")),
        "rising": num(item.get("risingCount")) or 0,
        "falling": num(item.get("fallingCount")) or 0,
        "unchanged": num(item.get("unchangedCount")) or 0,
        "marketCap": num(item.get("totalMarketCap")),
        "tradingValue": num(item.get("totalTradingValue")),
        "leaders": leaders,
        "url": f"https://stock.naver.com/market/stock/kr/theme/1?no={code}",
    }


def fetch_period(period: str) -> list:
    rows = []
    seen = set()
    cursor = None
    for _ in range(MAX_PAGES):
        query = {"sortType": "changeRate", "size": str(PAGE_SIZE), "period": period}
        if cursor:
            query["cursor"] = cursor
        data = fetch_json(f"{API_URL}?{urllib.parse.urlencode(query)}")
        items = data.get("items") or []
        for item in items:
            row = theme_row(item)
            if not row["code"] or row["code"] in seen:
                continue
            seen.add(row["code"])
            rows.append(row)
        if not items or not data.get("hasNext") or not data.get("cursor"):
            break
        cursor = data["cursor"]
        time.sleep(0.15)
    rows.sort(key=lambda r: (r["rank"] is None, r["rank"] or 0))
    return rows


def main() -> int:
    payload = {
        "updated_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M"),
        "source": "https://stock.naver.com/market/stock/kr/theme",
        "periods": {},
    }
    failed = []
    for period, label in PERIODS:
        try:
            rows = fetch_period(period)
            if not rows:
                raise RuntimeError("테마 목록이 비어 있습니다.")
            payload["periods"][period] = rows
            print(f"  {label}({period}): {len(rows)}개 테마")
        except Exception as e:
            print(f"  {label}({period}) 실패: {e}")
            failed.append(period)

    if not payload["periods"]:
        print("네이버 테마 데이터를 가져오지 못했습니다.")
        return 1

    with open(OUT_PATH, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False)

    suffix = f" (실패: {', '.join(failed)})" if failed else ""
    print(f"네이버 테마 -> {OUT_PATH} ({payload['updated_at']}){suffix}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
