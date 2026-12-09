"""
D램ㆍ낸드 현물가격 (모니터링 탭 '메모리 가격' 차트).

DRAMeXchange(TrendForce) 첫 화면에 공개된 현물가 표(로그인 불필요)를 읽어 품목별 평균가를 쌓는다.
  - DRAM Spot (일별): DDR5 16Gb, DDR4 16Gb, DDR4 8Gb (session average, 달러/칩)
  - Wafer Spot (주별): 512Gb·256Gb TLC 낸드 웨이퍼 (달러/칩 환산 평균)
날짜는 각 표의 'Last Update' 날짜를 쓴다(주간 표는 같은 날짜가 반복되면 덮어씀).
과거 시세는 회원 전용이라 배치를 돌린 날부터 쌓인다. 계약가(contract)는 무료 회원 로그인이 필요해 아직 미포함.
출력: macro/memory_spot.csv (date, item, avg)
"""
import csv
import datetime
import os
import re

import requests
from bs4 import BeautifulSoup

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "memory_spot.csv")
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/120 Safari/537.36"}
WANT = {  # 표의 품목명 -> 차트 이름
    "DDR5 16Gb (2Gx8) 4800/5600": "DDR5 16Gb",
    "DDR4 16Gb (2Gx8) 3200": "DDR4 16Gb",
    "DDR4 8Gb (1Gx8) 3200": "DDR4 8Gb",
    "512Gb TLC": "NAND 512Gb TLC 웨이퍼",
    "256Gb TLC": "NAND 256Gb TLC 웨이퍼",
}


def parse(html: str):
    """[(date, item, avg)] - 각 가격표의 'Last Update: Nov.25 2026' 날짜와 Session Average 열."""
    s = BeautifulSoup(html, "html.parser")
    out = []
    for t in s.find_all("table"):
        if t.find("table"):
            continue  # 표 안에 표가 있는 레이아웃용 바깥 표는 건너뛴다
        rows = [[c.get_text(" ", strip=True) for c in tr.find_all(["td", "th"])] for tr in t.find_all("tr")]
        if not rows or not rows[0] or rows[0][0] != "Item" or "Session Average" not in rows[0]:
            continue
        ai = rows[0].index("Session Average")
        # 이 표 바로 앞의 'Last Update' 날짜
        prev = t.find_previous(string=re.compile(r"Last Update"))
        m = re.search(r"([A-Z][a-z]{2})\.?\s*(\d{1,2})\s+(\d{4})", prev or "")
        if not m:
            continue
        d = datetime.datetime.strptime(f"{m.group(1)} {m.group(2)} {m.group(3)}", "%b %d %Y").date().isoformat()
        for r in rows[1:]:
            name = re.sub(r"\s+", " ", r[0]).strip() if r else ""
            if name in WANT and len(r) > ai:
                try:
                    out.append((d, WANT[name], float(r[ai].replace(",", ""))))
                except ValueError:
                    pass
    return out


def main() -> int:
    r = requests.get("https://www.dramexchange.com/", headers=UA, timeout=30)
    r.raise_for_status()
    new = parse(r.text)
    rows = {}
    if os.path.exists(OUT):
        with open(OUT, encoding="utf-8-sig") as f:
            for x in csv.DictReader(f):
                rows[(x["date"], x["item"])] = x["avg"]
    for d, item, v in new:
        rows[(d, item)] = v
        print(f"  {d} {item:<20} {v}")
    with open(OUT, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["date", "item", "avg"])
        for (d, item), v in sorted(rows.items()):
            w.writerow([d, item, v])
    print(f"메모리 현물가 {len(new)}개 품목 -> {OUT}")
    return 0 if new else 1


if __name__ == "__main__":
    raise SystemExit(main())
