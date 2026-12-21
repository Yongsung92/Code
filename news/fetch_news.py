"""
모니터링 탭 "산업 뉴스"용 기사 목록을 모은다(국내 + 해외).

출처는 Bing 뉴스 RSS(키 불필요). 이 PC에서는 news.google.com 연결이 막혀 있어 Bing을 쓴다.
분야(테크/에너지/우주·로봇·바이오, 2026-12-08 인프라→에너지, 2026-12-17 우주·로봇→우주·로봇·바이오로 개명) × 세부분야 키워드로 최신순 검색을 하고, 마지막으로 받은 시점
(첫 실행이면 12일 전)보다 오래된 기사가 나올 때까지 페이지를 넘긴다.

요약은 이 스크립트가 하지 않는다. 서버에서는 run_daily.sh가 배치 뒤
news/summarize_daily.py로 전날 요약을 자동 작성하고, 월요일에는
news/summarize_weekly.py로 지난주 요약도 자동 작성한다.
  summary/daily_YYYY-MM-DD.txt   - 그날(KST) 기사 요약
  summary/weekly_YYYY-MM-DD.txt  - 그 주 월요일 날짜, 월~일 기사 요약 (월요일 배치)
요약 파일 형식: "## 테크" 같은 분야 제목 줄 + 그 아래 "- " 글머리 문장들.

파일:
  news_raw.csv    - 로컬 전용, 기사 스니펫 포함(요약 작성용, 서버에 안 올림)
  news_items.csv  - 제목·출처·링크만 남긴 목록(현재 대시보드에서는 쓰지 않음)
  news_index.json - 대시보드가 읽는 요약 파일 목록

사용법:
  python fetch_news.py               # 수집 + 인덱스 갱신
  python fetch_news.py --index-only  # 요약 파일을 새로 쓴 뒤 인덱스만 갱신
"""
import argparse
import csv
import datetime
import email.utils
import glob
import json
import os
import re
import time
import urllib.parse
import xml.etree.ElementTree as ET

import requests

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
RAW_PATH = os.path.join(BASE_DIR, "news_raw.csv")
PUB_PATH = os.path.join(BASE_DIR, "news_items.csv")
INDEX_PATH = os.path.join(BASE_DIR, "news_index.json")
SUMMARY_DIR = os.path.join(BASE_DIR, "summary")

KST = datetime.timezone(datetime.timedelta(hours=9))
KEEP_DAYS = 45
FIRST_RUN_DAYS = 12  # 지난주 월요일까지 덮도록
MAX_PAGES = 20
HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}

# (분야, 세부분야, 국내 검색어, 해외 검색어)
TOPICS = [
    ("테크", "하이퍼스케일러", "하이퍼스케일러", "hyperscaler capex"),
    ("테크", "하이퍼스케일러", "빅테크 설비투자", "Microsoft Amazon Google Meta AI spending"),
    ("테크", "반도체", "반도체", "semiconductor"),
    ("테크", "메모리·HBM", "HBM", "HBM high bandwidth memory"),
    ("테크", "메모리·HBM", "D램 가격", "DRAM NAND prices"),
    ("테크", "후공정·패키징", "반도체 후공정 패키징", "advanced packaging OSAT"),
    ("테크", "후공정·패키징", "프로브카드", "probe card"),
    ("테크", "후공정·패키징", "하이브리드 본딩", "hybrid bonding"),
    ("테크", "전기부품", "MLCC", "MLCC capacitor"),
    ("테크", "전기부품", "커넥터 고속", "high-speed connector AI server"),
    ("테크", "소부장", "반도체 장비 소재 부품", "semiconductor equipment"),
    ("테크", "기판", "반도체 기판", "IC substrate"),
    ("테크", "광통신", "광통신 광트랜시버", "optical transceiver"),
    ("테크", "광통신", "광모듈 CPO", "co-packaged optics"),
    ("테크", "통신장비", "통신장비", "telecom network equipment"),
    # 소프트웨어·플랫폼·보안 등 하드웨어 외 테크 기업도 포함한다(2026-12-15 추가)
    ("테크", "클라우드·SaaS", "클라우드 SaaS", "cloud software SaaS"),
    ("테크", "소프트웨어·플랫폼", "소프트웨어 플랫폼 빅테크", "enterprise software platform"),
    ("테크", "사이버보안", "사이버보안", "cybersecurity software"),
    ("테크", "핀테크·결제", "핀테크 결제", "fintech digital payments"),
    ("테크", "인터넷·커머스", "인터넷 플랫폼 커머스", "e-commerce platform"),
    # AI랩은 회사마다 따로 검색한다(여러 회사명을 한 검색어에 넣으면 모두 들어간 기사만 걸린다)
    ("테크", "AI랩", "오픈AI", "OpenAI"),
    ("테크", "AI랩", "앤트로픽", "Anthropic AI"),
    ("테크", "AI랩", "스페이스X", "SpaceX"),
    ("에너지", "데이터센터", "데이터센터", "AI data center"),
    ("에너지", "데이터센터 냉각", "데이터센터 냉각", "data center liquid cooling"),
    ("에너지", "전선·케이블", "전선 케이블", "power cable HVDC"),
    ("에너지", "원전", "원전 원자력발전", "nuclear power plant SMR"),
    ("에너지", "전력기기", "전력기기 변압기", "power transformer grid equipment"),
    ("에너지", "전력반도체", "전력반도체", "power semiconductor SiC GaN"),
    ("에너지", "ESS", "ESS 에너지저장장치", "battery energy storage system"),
    ("에너지", "건설기계", "건설기계", "construction equipment excavator"),
    ("에너지", "태양광", "태양광", "solar power"),
    # 'wind power'는 강풍·정전 날씨 기사가 대량으로 걸려 해상풍력·터빈으로 좁힌다
    ("에너지", "풍력", "풍력 발전", "offshore wind farm turbine"),
    ("에너지", "가스터빈", "가스터빈", "gas turbine"),
    ("에너지", "수소연료전지", "수소연료전지", "hydrogen fuel cell"),
    ("우주/로봇/바이오", "발사체", "발사체 로켓", "rocket launch vehicle"),
    ("우주/로봇/바이오", "위성체", "인공위성", "satellite constellation"),
    ("우주/로봇/바이오", "우주 데이터센터", "우주 데이터센터", "space data center"),
    ("우주/로봇/바이오", "지상서비스", "위성 지상국", "satellite ground station"),
    ("우주/로봇/바이오", "지상서비스", "위성통신 서비스", "satellite communications service"),
    ("우주/로봇/바이오", "특수금속", "티타늄 특수합금", "superalloy titanium aerospace"),
    # 철강은 강관·후판까지 한 세부분야로 묶어 검색어 3개로 모은다
    ("우주/로봇/바이오", "철강", "철강", "steel industry"),
    ("우주/로봇/바이오", "철강", "강관", "steel pipe OCTG"),
    ("우주/로봇/바이오", "철강", "후판", "steel plate shipbuilding"),
    ("우주/로봇/바이오", "비철금속", "비철금속 구리 알루미늄", "copper aluminum prices"),
    ("우주/로봇/바이오", "로봇", "로봇 산업", "industrial robot robotics"),
    ("우주/로봇/바이오", "자율주행", "자율주행", "autonomous driving robotaxi"),
    ("우주/로봇/바이오", "휴머노이드", "휴머노이드", "humanoid robot"),
    # 2026-12-17: AI를 활용해 성장하는 헬스케어(신약개발·진단·모니터링) 추가
    ("우주/로봇/바이오", "AI 신약개발", "AI 신약개발", "AI drug discovery"),
    ("우주/로봇/바이오", "AI 의료진단", "AI 의료 진단", "AI medical diagnosis imaging"),
    ("우주/로봇/바이오", "AI 헬스케어 모니터링", "AI 헬스케어 모니터링", "AI healthcare monitoring wearable"),
    ("우주/로봇/바이오", "디지털 헬스케어", "디지털 헬스케어", "digital health AI"),
]

# 예전 세부분야 이름 -> 지금 이름 (이미 모아 둔 기사를 다시 분류할 때 쓴다)
RENAMED_SUBS = {"강관": "철강", "후판": "철강", "특수금속소재": "특수금속"}

# 세부분야별 제외 패턴(제목+요약에 있으면 버림). 검색어가 넓어 엉뚱한 기사가 대량으로 걸리는 곳만.
EXCLUDE = {
    "풍력": r"wind advisor|wind warning|wind gust|gusts|high winds?\b|strong winds?|power outage|outages|without power|"
            r"storm|weather|forecast|tornado|강풍|돌풍|태풍|기상",
    # 장관 후보자 '인공위성 연구원' 경력 논란 같은 정치 기사
    "위성체": r"한준호|인사청문|장관 후보자|후보자",
    "지상서비스": r"한준호|인사청문|장관 후보자|후보자",
    "태양광": r"floodlight|power station review|solar generator|Prime Big Deal|\bdeals?\b|glass cleaner",
}


def excluded(sub: str, title: str, desc: str) -> bool:
    pat = EXCLUDE.get(sub)
    return bool(pat and re.search(pat, f"{title} {desc}", re.I))


RAW_FIELDS = ["pub_kst", "date", "region", "category", "sub", "title", "source", "url", "desc"]
PUB_FIELDS = ["pub_kst", "date", "region", "category", "sub", "title", "source", "url"]


def _real_url(link: str) -> str:
    q = urllib.parse.parse_qs(urllib.parse.urlparse(link).query)
    return q.get("url", [link])[0]


def _clean(s: str) -> str:
    return re.sub(r"\s+", " ", (s or "").replace("\xa0", " ")).strip()


def fetch_topic(query: str, region: str, cutoff: datetime.datetime) -> list:
    loc = {"cc": "kr", "setlang": "ko-kr"} if region == "국내" else {"cc": "us", "setlang": "en-us"}
    out, seen = [], set()
    for page in range(MAX_PAGES):
        params = {"q": query, "format": "rss", "qft": 'sortbydate="1"', "first": page * 10 + 1, **loc}
        for attempt in range(3):
            try:
                r = requests.get("https://www.bing.com/news/search", params=params, headers=HEADERS, timeout=20)
                items = ET.fromstring(r.content).findall(".//item")
                break
            except (requests.RequestException, ET.ParseError):
                time.sleep(2 ** attempt)
        else:
            print(f"  [경고] {query} {page + 1}페이지 실패")
            break
        if not items:
            break
        oldest = None
        new = 0
        for it in items:
            url = _real_url(it.findtext("link") or "")
            if url in seen:
                continue
            seen.add(url)
            new += 1
            try:
                pub = email.utils.parsedate_to_datetime(it.findtext("pubDate")).astimezone(KST)
            except (TypeError, ValueError):
                continue
            oldest = pub if oldest is None or pub < oldest else oldest
            if pub < cutoff:
                continue
            source = ""
            for child in it:
                if child.tag.endswith("Source"):
                    source = _clean(child.text)
            out.append({"pub": pub, "title": _clean(it.findtext("title")), "source": source,
                        "url": url, "desc": _clean(it.findtext("description"))[:300]})
        if new == 0 or (oldest is not None and oldest < cutoff):
            break
        time.sleep(0.4)
    return out


def load_raw() -> list:
    if not os.path.exists(RAW_PATH):
        return []
    with open(RAW_PATH, encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def write_csv(path, fields, rows):
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)


def write_index(collected_at: str = ""):
    if not collected_at and os.path.exists(INDEX_PATH):
        with open(INDEX_PATH, encoding="utf-8") as f:
            collected_at = json.load(f).get("updated_at", "")
    found = {"daily": [], "weekly": []}
    for p in glob.glob(os.path.join(SUMMARY_DIR, "*.txt")):
        m = re.match(r"(daily|weekly)_(\d{4}-\d{2}-\d{2})\.txt$", os.path.basename(p))
        if m:
            found[m.group(1)].append(m.group(2))
    daily, weekly = found["daily"], found["weekly"]
    rows = load_raw()
    idx = {
        "updated_at": collected_at or datetime.datetime.now(KST).strftime("%Y-%m-%d %H:%M"),  # 기사 수집 시각
        "latest_article": max((r["pub_kst"] for r in rows), default=""),
        "daily": sorted(daily),
        "weekly": sorted(weekly),
    }
    with open(INDEX_PATH, "w", encoding="utf-8") as f:
        json.dump(idx, f, ensure_ascii=False, indent=1)
    print(f"인덱스 갱신: 일간 요약 {len(daily)}개, 주간 요약 {len(weekly)}개")


def collect():
    now = datetime.datetime.now(KST)
    rows = load_raw()
    if rows:
        last = max(r["pub_kst"] for r in rows)
        # 직전 수집 시점보다 하루 더 거슬러 올라가 늦게 색인된 기사도 줍는다
        cutoff = datetime.datetime.strptime(last, "%Y-%m-%d %H:%M").replace(tzinfo=KST) - datetime.timedelta(days=1)
    else:
        cutoff = (now - datetime.timedelta(days=FIRST_RUN_DAYS)).replace(hour=0, minute=0, second=0, microsecond=0)
    for r in rows:
        r["sub"] = RENAMED_SUBS.get(r["sub"], r["sub"])
    dedup = {}
    for r in rows:
        dedup.setdefault((r["url"], r["sub"]), r)
    rows = list(dedup.values())
    keys = {(r["url"], r["sub"]) for r in rows}
    have_sub = {(r["sub"], r["region"]) for r in rows}
    first_cutoff = (now - datetime.timedelta(days=FIRST_RUN_DAYS)).replace(hour=0, minute=0, second=0, microsecond=0)
    # 이전 버전에서 분야가 바뀐 세부분야는 지금 TOPICS 기준으로 다시 분류한다
    cat_of = {sub: cat for cat, sub, _, _ in TOPICS}
    rows = [r for r in rows if r["sub"] in cat_of]  # 빠진 세부분야(정유·화학 등) 기사는 버린다
    rows = [r for r in rows if not excluded(r["sub"], r["title"], r.get("desc", ""))]  # 이미 모은 잡음도 정리
    keys = {(r["url"], r["sub"]) for r in rows}
    for r in rows:
        r["category"] = cat_of[r["sub"]]
    total_new = 0
    for cat, sub, q_ko, q_en in TOPICS:
        for region, q in (("국내", q_ko), ("해외", q_en)):
            # 새로 추가된 세부분야는 첫 실행과 같은 기간만큼 거슬러 받는다
            got = fetch_topic(q, region, cutoff if (sub, region) in have_sub else first_cutoff)
            n = 0
            for a in got:
                if (a["url"], sub) in keys or excluded(sub, a["title"], a["desc"]):
                    continue
                keys.add((a["url"], sub))
                rows.append({"pub_kst": a["pub"].strftime("%Y-%m-%d %H:%M"), "date": a["pub"].strftime("%Y-%m-%d"),
                             "region": region, "category": cat, "sub": sub, "title": a["title"],
                             "source": a["source"], "url": a["url"], "desc": a["desc"]})
                n += 1
            total_new += n
            print(f"[{cat}/{sub}/{region}] {len(got)}건 중 신규 {n}건")
            time.sleep(0.4)

    keep_from = (now - datetime.timedelta(days=KEEP_DAYS)).strftime("%Y-%m-%d")
    rows = [r for r in rows if r["date"] >= keep_from]
    rows.sort(key=lambda r: r["pub_kst"], reverse=True)
    write_csv(RAW_PATH, RAW_FIELDS, rows)
    write_csv(PUB_PATH, PUB_FIELDS, rows)
    print(f"완료: 신규 {total_new}건, 보관 {len(rows)}건 (최근 {KEEP_DAYS}일)")

    # 요약 대기 안내: 어제 일간 요약, 지난주 주간 요약이 없으면 알려준다
    yday = (now - datetime.timedelta(days=1)).strftime("%Y-%m-%d")
    last_mon = (now - datetime.timedelta(days=now.weekday() + 7)).strftime("%Y-%m-%d")
    for kind, d in (("daily", yday), ("weekly", last_mon)):
        if not os.path.exists(os.path.join(SUMMARY_DIR, f"{kind}_{d}.txt")):
            print(f"요약 대기: {kind}_{d}.txt (일일은 summarize_daily.py, 주간은 월요일 summarize_weekly.py가 자동 작성)")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--index-only", action="store_true")
    args = parser.parse_args()
    os.makedirs(SUMMARY_DIR, exist_ok=True)
    collected_at = ""
    if not args.index_only:
        collect()
        collected_at = datetime.datetime.now(KST).strftime("%Y-%m-%d %H:%M")
    write_index(collected_at)


if __name__ == "__main__":
    main()
