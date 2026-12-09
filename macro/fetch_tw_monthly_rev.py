"""
모니터링 탭: 대만 핵심 부품사(MLCC·기판·CCL·광통신) 월간 매출 추이 (MOPS 공시).

출처:
  - MOPS 월별 영업수입 요약표 (상장 sii / 상궤 otc):
    https://mopsov.twse.com.tw/nas/t21/{mkt}/t21sc03_{roc_y}_{m}_0.html
  - 최신월 보완: TWSE / TPEx OpenAPI (t187ap05_L / mopsfin_t187ap05_O)

이미 받은 과거 월은 tw_monthly_rev.json에 캐시하고, 최근 2개월만 매 실행마다 재조회한다.
출력: macro/tw_monthly_rev.json (단위: 백만 대만달러, YoY/MoM %)
"""
import datetime
import json
import os
import time

import requests
from bs4 import BeautifulSoup

OUT_DIR = os.path.dirname(os.path.abspath(__file__))
OUT_PATH = os.path.join(OUT_DIR, "tw_monthly_rev.json")
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120 Safari/537.36"}

COMPANIES = [
    ("2327", "sii", "MLCC", "Yageo (국거)"),
    ("2492", "sii", "MLCC", "Walsin (화신과)"),
    ("3037", "sii", "기판", "Unimicron (신흥)"),
    ("8046", "sii", "기판", "Nan Ya PCB (남전)"),
    ("3189", "sii", "기판", "Kinsus (경석)"),
    ("2383", "sii", "CCL/PCB", "Elite Material (대광전)"),
    ("2368", "sii", "CCL/PCB", "Gold Circuit (금상전)"),
    ("6442", "sii", "광통신", "EZconn (광성)"),
    ("3450", "sii", "광통신", "LandMark (연균)"),
    ("4979", "otc", "광통신", "LuxNet (화성광)"),
    ("3363", "otc", "광통신", "FOCI (상전)"),
    ("3163", "otc", "광통신", "Browave (파약위)"),
]

START_YM = (2024, 1)


def _num(s: str):
    s = (s or "").replace(",", "").strip()
    try:
        return float(s)
    except ValueError:
        return None


def _months_until(end_y: int, end_m: int) -> list:
    y, m = START_YM
    out = []
    while (y, m) <= (end_y, end_m):
        out.append((y, m))
        m += 1
        if m > 12:
            y, m = y + 1, 1
    return out


def fetch_mops_month(mkt: str, y: int, m: int, wanted: set) -> dict:
    roc = y - 1911
    url = f"https://mopsov.twse.com.tw/nas/t21/{mkt}/t21sc03_{roc}_{m}_0.html"
    r = requests.get(url, headers=UA, timeout=25)
    if r.status_code != 200:
        return {}
    r.encoding = "big5"
    soup = BeautifulSoup(r.text, "html.parser")
    out = {}
    for tr in soup.find_all("tr"):
        tds = [td.get_text(strip=True) for td in tr.find_all("td")]
        if len(tds) >= 7 and tds[0] in wanted:
            rev_k = _num(tds[2])
            mom = _num(tds[5])
            yoy = _num(tds[6])
            if rev_k is not None:
                out[tds[0]] = {
                    "rev_m": round(rev_k / 1000.0, 1),
                    "mom": round(mom, 1) if mom is not None else None,
                    "yoy": round(yoy, 1) if yoy is not None else None,
                }
    return out


def fetch_openapi_latest(wanted_sii: set, wanted_otc: set) -> dict:
    out = {}
    for url, wanted in (
        ("https://openapi.twse.com.tw/v1/opendata/t187ap05_L", wanted_sii),
        ("https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap05_O", wanted_otc),
    ):
        try:
            rows = requests.get(url, headers=UA, timeout=25).json()
        except Exception:
            continue
        for row in rows:
            code = str(row.get("公司代號") or "").strip()
            if code not in wanted:
                continue
            ym_raw = str(row.get("資料年月") or "").strip()
            if len(ym_raw) < 4:
                continue
            ym = f"{int(ym_raw[:-2]) + 1911}-{int(ym_raw[-2:]):02d}"
            rev_k = _num(row.get("營業收入-當月營收"))
            mom = _num(row.get("營業收入-上月比較增減(%)"))
            yoy = _num(row.get("營業收入-去年同月增減(%)"))
            if rev_k is not None:
                out.setdefault(ym, {})[code] = {
                    "rev_m": round(rev_k / 1000.0, 1),
                    "mom": round(mom, 1) if mom is not None else None,
                    "yoy": round(yoy, 1) if yoy is not None else None,
                }
    return out


def main() -> int:
    companies = [{"code": c, "market": mkt, "group": grp, "name": nm} for c, mkt, grp, nm in COMPANIES]
    wanted_sii = {c["code"] for c in companies if c["market"] == "sii"}
    wanted_otc = {c["code"] for c in companies if c["market"] == "otc"}

    existing = {}
    if os.path.exists(OUT_PATH):
        try:
            with open(OUT_PATH, encoding="utf-8") as f:
                existing = json.load(f)
        except (OSError, ValueError):
            existing = {}

    data = existing.get("data") or {}
    today = datetime.date.today()
    prev_y, prev_m = (today.year, today.month - 1) if today.month > 1 else (today.year - 1, 12)
    months = _months_until(prev_y, prev_m)
    recent_set = set(months[-2:])

    fetched = 0
    for y, m in months:
        ym = f"{y}-{m:02d}"
        have = data.get(ym) or {}
        need_sii = not wanted_sii.issubset(have) or (y, m) in recent_set
        need_otc = not wanted_otc.issubset(have) or (y, m) in recent_set
        if not need_sii and not need_otc:
            continue
        merged = dict(have)
        if need_sii:
            merged.update(fetch_mops_month("sii", y, m, wanted_sii))
            time.sleep(0.15)
        if need_otc:
            merged.update(fetch_mops_month("otc", y, m, wanted_otc))
            time.sleep(0.15)
        if merged:
            data[ym] = merged
            fetched += 1

    for ym, mp in fetch_openapi_latest(wanted_sii, wanted_otc).items():
        data.setdefault(ym, {}).update(mp)

    months_sorted = sorted(ym for ym, mp in data.items() if mp)
    payload = {
        "updated_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M"),
        "unit": "백만 대만달러 (NTD M)",
        "companies": companies,
        "months": months_sorted,
        "data": {ym: data[ym] for ym in months_sorted},
    }
    with open(OUT_PATH, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=1)

    latest = months_sorted[-1] if months_sorted else "-"
    print(f"대만 월간 매출: {len(companies)}개사, {len(months_sorted)}개월 (최신 {latest}, 이번 조회 {fetched}개월) -> {OUT_PATH}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
