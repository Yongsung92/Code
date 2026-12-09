"""
모니터링 탭의 "미국 매크로 지표" 월별 표에 쓸 데이터를 받아온다.

14개 지표 중 10개는 공개 API로 자동 갱신하고, 나머지 4개는
무료로 안정적으로 긁어올 API가 없어(ISM은 라이선스 데이터라 FRED에서도 빠졌고, ADP와
미시간대 5년 기대인플레이션도 공식 무료 API가 없음) 사람이 발표 직후 손으로 넣어줘야
한다(MANUAL_METRICS) - 이 스크립트는 그 값들을 건드리지 않고 그대로 보존한다.

자동 갱신:
  - jolts        : FRED JTSJOL (구인 건수, 천 명) -> 만 명 단위로 변환
  - nfp          : FRED PAYEMS (비농업고용 레벨, 천 명)의 전월 대비 증감 -> 만 명
  - unemployment : FRED UNRATE (실업률, %)
  - cpi_yoy      : FRED CPIAUCNS (CPI 비계절조정 지수)의 전년동월 대비 증감률(%)
  - ppi_yoy      : FRED PPIFIS (PPI 최종수요 지수)의 전년동월 대비 증감률(%)
  - retail_mom   : FRED RSAFS (소매판매액, 백만 달러)의 전월 대비 증감률(%)
  - nyfed_1y/3y/5y : 뉴욕 연은 소비자기대조사(SCE) 공개 엑셀의 기대인플레이션 중앙값(%)
  - mich_1y      : FRED MICH (미시간대 1년 기대인플레이션, %)
  - gdp          : FRED A191RL1Q225SBEA (실질 GDP 성장률, 전기 대비 연율 %, 분기) -> 분기 마지막 달(3ㆍ6ㆍ9ㆍ12월) 칸

수동 입력 필요(발표되면 이 스크립트가 아니라 사람이 macro/us_indicators.csv에 직접 추가):
  - ism_mfg, ism_svc : ISM 제조업/서비스업 PMI
  - adp              : ADP 전미고용보고서(전월 대비, 만 명)
  - mich_5y          : 미시간대 5년(장기) 기대인플레이션(%)
  (updated_at 칸은 비워두면 다음 실행 때 그날 날짜가 찍혀 대시보드에서 3일간 강조된다)

사용법: python fetch_indicators.py
"""
import csv
import datetime
import os

import requests

OUT_DIR = os.path.dirname(os.path.abspath(__file__))
CSV_PATH = os.path.join(OUT_DIR, "us_indicators.csv")

FRED_URL = "https://fred.stlouisfed.org/graph/fredgraph.csv?id={series_id}"
SCE_URL = "https://www.newyorkfed.org/medialibrary/interactives/sce/sce/downloads/data/FRBNY-SCE-Data.xlsx"
HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}

MANUAL_METRICS = {"ism_mfg", "ism_svc", "adp", "mich_5y"}


def fetch_fred_series(series_id: str) -> dict:
    """{'YYYY-MM-01': value} 형태로 반환한다. 결측('.')은 건너뛴다."""
    resp = requests.get(FRED_URL.format(series_id=series_id), headers=HEADERS, timeout=30)
    resp.raise_for_status()
    out = {}
    for line in resp.text.strip().splitlines()[1:]:
        d, v = line.split(",", 1)
        if v.strip() in (".", ""):
            continue
        out[d] = float(v)
    return out


def month_key(d: str) -> str:
    return d[:7] + "-01"


def prev_month(d: str) -> str:
    dt = datetime.date.fromisoformat(d)
    y, m = dt.year, dt.month - 1
    if m == 0:
        y, m = y - 1, 12
    return f"{y:04d}-{m:02d}-01"


def prev_year(d: str) -> str:
    dt = datetime.date.fromisoformat(d)
    return f"{dt.year - 1:04d}-{dt.month:02d}-01"


def load_existing(path: str) -> dict:
    """{(metric, date): (value, updated_at)} 로 읽어온다."""
    rows = {}
    if not os.path.exists(path):
        return rows
    with open(path, encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        has_col = "updated_at" in (reader.fieldnames or [])
        for r in reader:
            # updated_at 컬럼이 생기기 전 값은 언제 들어왔는지 모르므로 "-"(하이라이트 안 함)
            rows[(r["metric"], r["date"])] = (r["value"], (r.get("updated_at") or "") if has_col else "-")
    return rows


def _same(a, b) -> bool:
    try:
        return abs(float(a) - float(b)) < 1e-9
    except (TypeError, ValueError):
        return str(a) == str(b)


def stamp_updates(old: dict, new: dict) -> dict:
    """새로 생긴 값이나 바뀐 값에 오늘 날짜를 찍는다(대시보드가 3일간 강조 표시).
    값이 그대로면 이전 updated_at을 유지한다. updated_at이 빈 칸인 행은 사람이 CSV에
    직접 추가한 수동 지표로 보고 이번 실행 날짜를 찍는다."""
    today = datetime.date.today().isoformat()
    out = {}
    for k, v in new.items():
        prev = old.get(k)
        if prev is None or not _same(prev[0], v) or not prev[1]:
            out[k] = (v, today)
        else:
            out[k] = (v, prev[1])
    return out


def save_rows(path: str, rows: dict) -> None:
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["metric", "date", "value", "updated_at"])
        for (metric, date) in sorted(rows, key=lambda k: (k[0], k[1])):
            value, updated_at = rows[(metric, date)]
            writer.writerow([metric, date, value, updated_at])


def main():
    old = load_existing(CSV_PATH)
    # 수동 지표는 그대로 보존 - 자동 지표 키만 이번에 받아온 값으로 덮어쓴다.
    rows = {k: v[0] for k, v in old.items() if k[0] in MANUAL_METRICS}

    # --- JOLTS 구인 (천 명 -> 만 명) ---
    jolts = fetch_fred_series("JTSJOL")
    for d, v in jolts.items():
        rows[("jolts", month_key(d))] = round(v / 10, 1)
    print(f"jolts {len(jolts)}개월 갱신")

    # --- 비농업고용 전월 대비 (PAYEMS 레벨의 MoM 차이, 천 명 -> 만 명) ---
    payems = fetch_fred_series("PAYEMS")
    for d in sorted(payems):
        pm = prev_month(d)
        if pm in payems:
            rows[("nfp", month_key(d))] = round((payems[d] - payems[pm]) / 10, 1)
    print(f"nfp {len(payems)}개월 원자료 수신")

    # --- 실업률 ---
    unrate = fetch_fred_series("UNRATE")
    for d, v in unrate.items():
        rows[("unemployment", month_key(d))] = v
    print(f"unemployment {len(unrate)}개월 갱신")

    # --- CPI 전년동월 대비(%) ---
    cpi = fetch_fred_series("CPIAUCNS")
    # 2025년 10월 CPI는 연방정부 셧다운으로 BLS가 발표하지 않았다(FRED에도 없음).
    # 전년동월 기준값이 빠진 달은 앞뒤 달 평균으로 보간해 2026년 10월 YoY를 계산한다.
    for d in sorted(cpi):
        py = prev_year(d)
        if py not in cpi:
            a = prev_month(py)
            nxt = f"{int(py[:4]) + (py[5:7] == '12'):04d}-{int(py[5:7]) % 12 + 1:02d}-01"
            if a in cpi and nxt in cpi and py >= "2025-10-01":
                cpi[py] = round((cpi[a] + cpi[nxt]) / 2, 3)
    for d in sorted(cpi):
        py = prev_year(d)
        if py in cpi:
            rows[("cpi_yoy", month_key(d))] = round((cpi[d] / cpi[py] - 1) * 100, 1)
    print(f"cpi_yoy {len(cpi)}개월 원자료 수신")

    # --- PPI(최종수요) 전년동월 대비(%) ---
    ppi = fetch_fred_series("PPIFIS")
    for d in sorted(ppi):
        py = prev_year(d)
        if py in ppi:
            rows[("ppi_yoy", month_key(d))] = round((ppi[d] / ppi[py] - 1) * 100, 1)
    print(f"ppi_yoy {len(ppi)}개월 원자료 수신")

    # --- 소매판매 전월 대비(%) ---
    retail = fetch_fred_series("RSAFS")
    for d in sorted(retail):
        pm = prev_month(d)
        if pm in retail:
            rows[("retail_mom", month_key(d))] = round((retail[d] / retail[pm] - 1) * 100, 1)
    print(f"retail_mom {len(retail)}개월 원자료 수신")

    # --- 미시간대 1년 기대인플레이션(%) ---
    mich = fetch_fred_series("MICH")
    for d, v in mich.items():
        rows[("mich_1y", month_key(d))] = v
    print(f"mich_1y {len(mich)}개월 갱신")

    # --- 실질 GDP 성장률(전기 대비 연율, %, 분기) -> 분기 마지막 달 칸에 넣는다 ---
    gdp = fetch_fred_series("A191RL1Q225SBEA")
    for d, v in gdp.items():
        y, m = int(d[:4]), int(d[5:7]) + 2
        rows[("gdp", f"{y}-{m:02d}-01")] = round(v, 1)
    print(f"gdp {len(gdp)}개 분기 갱신")

    # --- 뉴욕 연은 기대인플레이션 1y/3y/5y 중앙값(%) ---
    try:
        import io
        import openpyxl

        resp = requests.get(SCE_URL, headers=HEADERS, timeout=30)
        resp.raise_for_status()
        wb = openpyxl.load_workbook(io.BytesIO(resp.content), data_only=True)
        ws = wb["Inflation expectations"]
        n = 0
        for r in ws.iter_rows(min_row=5, values_only=True):
            if not r[0]:
                continue
            yyyymm = str(r[0])
            if len(yyyymm) != 6 or not yyyymm.isdigit():
                continue
            d = f"{yyyymm[:4]}-{yyyymm[4:]}-01"
            if r[1] is not None:
                rows[("nyfed_1y", d)] = round(float(r[1]), 1)
            if r[2] is not None:
                rows[("nyfed_3y", d)] = round(float(r[2]), 1)
            if r[10] is not None:
                rows[("nyfed_5y", d)] = round(float(r[10]), 1)
            n += 1
        print(f"nyfed_1y/3y/5y {n}개월 갱신")
    except Exception as e:
        print(f"뉴욕 연은 SCE 갱신 실패(무시하고 계속함): {e}")

    rows = stamp_updates(old, rows)
    today = datetime.date.today().isoformat()
    fresh = sorted(k for k, v in rows.items() if v[1] == today)
    print(f"오늘 새로 들어오거나 바뀐 값 {len(fresh)}개: " + ", ".join(f"{m} {d[:7]}" for m, d in fresh[:20]))
    save_rows(CSV_PATH, rows)
    print(f"저장 완료 -> {CSV_PATH} ({len(rows)}행)")


if __name__ == "__main__":
    main()
