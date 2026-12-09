"""
매일 새로 올라온 "기업설명회(IR)개최" 공시(DART 거래소공시, pblntf_ty=I)를 모아 ir_events.csv에 쌓는다.

유가증권시장은 "기업설명회(IR)개최(안내공시)", 코스닥/코넥스는 "기업설명회(IR)개최"라는
이름으로 올라온다. 사후 보고인 "기업설명회(IR)개최결과"는 제외한다.
일시/장소/대상자/목적 등은 list.json에 없어서 원문(document.xml)을 받아 표를 읽는다. 시장마다
표 모양이 달라("1. 일시 및 장소 | 일시 | 2026-11-23 | 10:00" vs 시작일/종료일 별도 행)
칸 위치 대신 라벨 텍스트로 값을 찾는다.

인자 없이 실행하면 마지막으로 조회를 마친 날짜 다음날부터 어제까지 이어서 조회한다
(insider_buy_tracker.py와 같은 방식, API 키도 같은 것을 쓴다).

사용법:
  python ir_tracker.py                              # 마지막 조회일 다음날 ~ 어제
  python ir_tracker.py --date 20261118               # 특정 하루만
  python ir_tracker.py --start-date 20261001          # 백필(어제까지)

조회 뒤에는 지난주~다음주에 개최일이 있는 종목의 시가총액·업종(네이버 증권)을 ir_mcap.json에
갱신한다. 모니터링 탭의 "이번 주 IR" 칸은 업종이 테크/인프라/우주에 드는 종목만 보여준다.
"""
import argparse
import csv
import datetime
import json
import os
import re
import time

import requests
from bs4 import BeautifulSoup

from insider_buy_tracker import API_BASE, _get_with_retry, fetch_document_xmls, get_api_key

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CSV_PATH = os.path.join(BASE_DIR, "ir_events.csv")
LAST_CHECKED_PATH = os.path.join(BASE_DIR, ".ir_last_checked_date.txt")
MCAP_PATH = os.path.join(BASE_DIR, "ir_mcap.json")

MARKET = {"Y": "유가증권", "K": "코스닥", "N": "코넥스", "E": "기타"}

FIELDNAMES = [
    "수집일자", "접수번호", "공시일자", "법인명", "종목코드", "시장", "보고서명",
    "개최일", "종료일", "시간", "장소", "대상자", "목적", "방법", "주요내용", "후원기관", "원문링크",
]

DATE_RE = re.compile(r"(\d{4})\s*[-.년]\s*(\d{1,2})\s*[-.월]\s*(\d{1,2})")
TIME_RE = re.compile(r"\b(\d{1,2}:\d{2})\b")

# (CSV 컬럼, 라벨 판정 함수) - 라벨은 앞 번호("3. ")와 공백을 뗀 텍스트로 비교한다
LABELS = [
    ("장소", lambda s: s.endswith("장소") and "게재" not in s and "일시" not in s),
    ("대상자", lambda s: "대상자" in s),
    ("목적", lambda s: "목적" in s),
    ("방법", lambda s: "방법" in s),
    ("주요내용", lambda s: s.startswith("주요") and "내용" in s),
    ("후원기관", lambda s: "후원" in s),
]


def fetch_ir_list(api_key: str, date_str: str) -> list:
    results, page_no = [], 1
    while True:
        params = {"crtfc_key": api_key, "bgn_de": date_str, "end_de": date_str,
                  "pblntf_ty": "I", "page_no": page_no, "page_count": 100}
        data = _get_with_retry(f"{API_BASE}/list.json", params, timeout=20).json()
        status = data.get("status")
        if status == "013":
            break
        if status != "000":
            raise RuntimeError(f"list.json 오류: {status} {data.get('message')}")
        results.extend(data.get("list", []))
        if page_no >= int(data.get("total_page", 1) or 1):
            break
        page_no += 1
        time.sleep(0.15)
    return [f for f in results
            if "기업설명회" in (f.get("report_nm") or "") and "결과" not in f["report_nm"]]


def _norm_label(s: str) -> str:
    return re.sub(r"^\s*\d+\s*[.)]\s*", "", s).replace(" ", "")


def _fmt_date(m) -> str:
    return f"{m.group(1)}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"


def parse_ir_document(xml_text: str) -> dict:
    soup = BeautifulSoup(xml_text, "html.parser")
    rows = [[c.get_text(" ", strip=True) for c in tr.find_all(["td", "th"], recursive=False)]
            for tr in soup.find_all("tr")]
    info = {k: "" for k, _ in LABELS}
    info.update({"개최일": "", "종료일": "", "시간": ""})

    # 일시: "일시" 라벨이 나온 행부터 "장소"/"대상" 라벨 전까지에서 첫 날짜·시간을 찾는다
    in_when = False
    dates, times = [], []
    for cells in rows:
        labels = [_norm_label(c) for c in cells]
        if any(l.startswith("일시") for l in labels[:2]):
            in_when = True
        elif in_when and any(l.endswith("장소") or "대상" in l for l in labels[:1]):
            in_when = False
        if in_when:
            for c in cells:
                dates += [_fmt_date(m) for m in DATE_RE.finditer(c)]
                times += TIME_RE.findall(c)
        if dates and not in_when:
            break
    if dates:
        info["개최일"] = dates[0]
        if len(dates) > 1 and dates[1] != dates[0]:
            info["종료일"] = dates[1]
    if times:
        info["시간"] = times[0]

    for cells in rows:
        for i, c in enumerate(cells[:-1]):
            label = _norm_label(c)
            for key, match in LABELS:
                if not info[key] and match(label):
                    val = cells[i + 1].strip()
                    if val and _norm_label(val) not in ("일시", "장소"):
                        info[key] = val
    return info


def collect(api_key: str, date_str: str) -> list:
    out = []
    now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    for f in fetch_ir_list(api_key, date_str):
        rcept_no = f["rcept_no"]
        info = {}
        try:
            for xml_text in fetch_document_xmls(api_key, rcept_no):
                info = parse_ir_document(xml_text)
                if info.get("개최일"):
                    break
        except (RuntimeError, requests.exceptions.RequestException) as e:
            print(f"  [경고] {e}")
        time.sleep(0.2)
        out.append({
            "수집일자": now,
            "접수번호": rcept_no,
            "공시일자": f.get("rcept_dt", ""),
            "법인명": f.get("corp_name", ""),
            "종목코드": f.get("stock_code", ""),
            "시장": MARKET.get(f.get("corp_cls", ""), f.get("corp_cls", "")),
            "보고서명": re.sub(r"\s+", " ", f.get("report_nm", "")).strip(),
            **{k: info.get(k, "") for k in ("개최일", "종료일", "시간", "장소", "대상자", "목적", "방법", "주요내용", "후원기관")},
            "원문링크": f"https://dart.fss.or.kr/dsaf001/main.do?rcpNo={rcept_no}",
        })
    return out


def save_to_csv(rows: list) -> int:
    file_exists = os.path.exists(CSV_PATH)
    existing = set()
    if file_exists:
        with open(CSV_PATH, newline="", encoding="utf-8-sig") as f:
            existing = {r["접수번호"] for r in csv.DictReader(f)}
    new_rows = [r for r in rows if r["접수번호"] not in existing]
    if not new_rows:
        return 0
    with open(CSV_PATH, "a", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=FIELDNAMES)
        if not file_exists:
            writer.writeheader()
        writer.writerows(new_rows)
    return len(new_rows)


def get_last_checked_date():
    if os.path.exists(LAST_CHECKED_PATH):
        with open(LAST_CHECKED_PATH, encoding="utf-8") as f:
            return f.read().strip() or None
    return None


def run_range(api_key, start, end, track_progress):
    total = 0
    d = start
    while d <= end:
        date_str = d.strftime("%Y%m%d")
        d += datetime.timedelta(days=1)
        print(f"[{date_str}] 조회 중...")
        try:
            rows = collect(api_key, date_str)
        except (RuntimeError, requests.exceptions.RequestException) as e:
            print(f"  -> [경고] {date_str} 조회 실패, 건너뜀: {e}")
            continue
        n = save_to_csv(rows)
        print(f"  -> IR 개최 공시 {len(rows)}건 중 신규 {n}건 저장")
        total += n
        if track_progress:
            with open(LAST_CHECKED_PATH, "w", encoding="utf-8") as f:
                f.write(date_str)
    print(f"완료: {start:%Y%m%d} ~ {end:%Y%m%d}, 신규 {total}건 -> {CSV_PATH}")


def _parse_won(text: str):
    """네이버 시가총액 문자열 '3조 4,400억' -> 억원 정수."""
    t = (text or "").replace(",", "").replace(" ", "")
    m = re.fullmatch(r"(?:(\d+)조)?(?:(\d+)억)?(?:원)?", t)
    if not m or not (m.group(1) or m.group(2)):
        return None
    return int(m.group(1) or 0) * 10000 + int(m.group(2) or 0)


# 네이버 증권 업종(industryCode 이름) -> 모니터링 탭 뉴스 분야(테크/인프라/우주)
INDUSTRY_CATEGORY = {
    "반도체와반도체장비": "테크", "전자장비와기기": "테크", "통신장비": "테크",
    "전기장비": "인프라", "전기제품": "인프라", "기계": "인프라", "에너지장비및서비스": "인프라",
    "전기유틸리티": "인프라",
    "우주항공과국방": "우주", "철강": "우주", "비철금속": "우주",
}
# 업종만으로는 갈리지 않는 종목 (종목코드: 분야)
CODE_CATEGORY = {
    "000720": "인프라",  # 현대건설: 원전
    "009830": "인프라",  # 한화솔루션: 태양광
}


def update_market_caps():
    """지난주 월요일 ~ 다음주 금요일에 개최일이 있는 종목의 시가총액(억원)·업종·분야를 ir_mcap.json에 쓴다."""
    if not os.path.exists(CSV_PATH):
        return
    today = datetime.date.today()
    monday = today - datetime.timedelta(days=today.weekday())
    lo = (monday - datetime.timedelta(days=7)).isoformat()
    hi = (monday + datetime.timedelta(days=11)).isoformat()
    with open(CSV_PATH, encoding="utf-8-sig", newline="") as f:
        codes = sorted({r["종목코드"] for r in csv.DictReader(f)
                        if r.get("종목코드") and lo <= (r.get("개최일") or "") <= hi})
    headers = {"User-Agent": "Mozilla/5.0"}
    try:
        groups = requests.get("https://m.stock.naver.com/api/stocks/industry", params={"page": 1, "pageSize": 100},
                              headers=headers, timeout=15).json().get("groups", [])
        industry_name = {str(g["no"]): g["name"] for g in groups}
    except Exception as e:
        print(f"  업종 목록 조회 실패: {e}")
        industry_name = {}
    caps, industry, category = {}, {}, {}
    for code in codes:
        try:
            resp = requests.get(f"https://m.stock.naver.com/api/stock/{code}/integration", headers=headers, timeout=15)
            resp.raise_for_status()
            data = resp.json()
            info = {x.get("code"): x.get("value") for x in data.get("totalInfos", [])}
            v = _parse_won(info.get("marketValue"))
            if v is not None:
                caps[code] = v
            name = industry_name.get(str(data.get("industryCode") or ""))
            if name:
                industry[code] = name
            cat = CODE_CATEGORY.get(code) or INDUSTRY_CATEGORY.get(name or "")
            if cat:
                category[code] = cat
        except Exception as e:
            print(f"  시가총액 조회 실패 {code}: {e}")
        time.sleep(0.15)
    with open(MCAP_PATH, "w", encoding="utf-8") as f:
        json.dump({"updated_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M"), "unit": "억원",
                   "caps": caps, "industry": industry, "category": category}, f, ensure_ascii=False, indent=1)
    print(f"시가총액·업종 갱신: {len(caps)}/{len(codes)}종목, 테크/인프라/우주 {len(category)}종목 -> {MCAP_PATH}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--date")
    parser.add_argument("--start-date")
    parser.add_argument("--end-date")
    args = parser.parse_args()

    api_key = get_api_key()
    yesterday = datetime.datetime.now() - datetime.timedelta(days=1)
    parse = lambda s: datetime.datetime.strptime(s, "%Y%m%d")
    if args.date:
        run_range(api_key, parse(args.date), parse(args.date), track_progress=False)
    elif args.start_date:
        run_range(api_key, parse(args.start_date), parse(args.end_date) if args.end_date else yesterday, True)
    else:
        last = get_last_checked_date()
        start = parse(last) + datetime.timedelta(days=1) if last else yesterday
        if start > yesterday:
            print("이미 최신 상태입니다 (조회할 새 날짜 없음).")
        else:
            run_range(api_key, start, yesterday, track_progress=True)
    update_market_caps()


if __name__ == "__main__":
    main()
