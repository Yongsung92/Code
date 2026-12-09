"""
AI 가속기(GPU) 임대가격 (모니터링 탭 'AI 가속기 임대가격' 차트).

vast.ai 마켓플레이스의 공개 검색 API(로그인 불필요)에서 GPU 종류별 임대 매물을 받아
GPU 1장당 시간당 가격(달러)의 중앙값ㆍ최저가ㆍ매물 수를 하루 한 번 기록한다.
과거 시세를 주는 무료 출처가 없어 배치를 돌린 날부터 쌓인다(같은 날 다시 돌리면 덮어씀).
마켓 시세라 하이퍼스케일러 장기계약 단가보다 낮고 변동이 크다 - 방향성 참고용.
출력: macro/gpu_rental.csv (date, gpu, median, min, offers)
"""
import csv
import datetime
import json
import os
import statistics
import urllib.parse

import requests

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "gpu_rental.csv")
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/120 Safari/537.36", "Accept": "application/json"}
GPUS = ["B200", "H200", "H100 SXM", "H100 NVL", "A100 SXM4", "RTX 5090"]


def fetch(gpu: str):
    q = urllib.parse.quote(json.dumps({"gpu_name": {"eq": gpu}, "rentable": {"eq": True}}))
    r = requests.get(f"https://cloud.vast.ai/api/v0/bundles/?q={q}", headers=UA, timeout=30)
    r.raise_for_status()
    prices = [(o.get("dph_total") or 0) / (o.get("num_gpus") or 1) for o in r.json().get("offers", [])]
    prices = [p for p in prices if p > 0]
    if not prices:
        return None
    return round(statistics.median(prices), 3), round(min(prices), 3), len(prices)


def main() -> int:
    today = datetime.date.today().isoformat()
    rows = []
    if os.path.exists(OUT):
        with open(OUT, encoding="utf-8-sig") as f:
            rows = [r for r in csv.DictReader(f) if r["date"] != today]
    got = 0
    for g in GPUS:
        try:
            v = fetch(g)
        except Exception as e:
            print(f"  {g} 조회 실패: {e}")
            continue
        if v:
            rows.append({"date": today, "gpu": g, "median": v[0], "min": v[1], "offers": v[2]})
            got += 1
            print(f"  {g:<10} 중앙값 ${v[0]}/시간  최저 ${v[1]}  매물 {v[2]}")
        else:
            print(f"  {g:<10} 임대 가능 매물 없음")
    rows.sort(key=lambda r: (r["date"], r["gpu"]))
    with open(OUT, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["date", "gpu", "median", "min", "offers"])
        w.writeheader(); w.writerows(rows)
    print(f"GPU 임대가격 {got}종 -> {OUT}")
    return 0 if got else 1


if __name__ == "__main__":
    raise SystemExit(main())
