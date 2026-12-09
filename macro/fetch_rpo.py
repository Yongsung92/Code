"""
하이퍼스케일러ㆍ네오클라우드 RPO(잔여이행의무 = 계약됐지만 아직 매출로 인식 안 된 금액, 사실상 수주잔고) 분기별 추이.
모니터링 탭 'RPO 분기별 추이' 표.

SEC 10-Q/10-K XBRL의 RevenueRemainingPerformanceObligation(기말 잔액)을 보고서마다 읽는다.
Microsoft는 상업용(Commercial, MajorCustomersAxis) RPO를 따로 공시해 그 값을 쓴다.
열은 달력 분기(기말일이 속한 분기)로 맞춘다 - 오라클은 회계분기 말(2·5·8·11월)이 속한 달력 분기.
SEC 파일은 financials/cache에 캐시되므로 새 보고서가 없으면 빠르다.
출력: macro/rpo.json
"""
import datetime
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "financials"))
import edgar  # noqa: E402

OUT = os.path.join(HERE, "rpo.json")
COMPANIES = [  # (표시 이름, 티커, 상업용 멤버)
    ("마이크로소프트 (상업용)", "MSFT", "CommercialCustomersMember"),
    ("아마존", "AMZN", None),
    ("알파벳", "GOOGL", None),
    ("오라클", "ORCL", None),
    ("메타", "META", None),
    ("코어위브", "CRWV", None),
]
N = 12  # 최근 12개 분기


def qlabel(day: str) -> str:
    d = datetime.date.fromisoformat(day)
    return f"{(d.month - 1) // 3 + 1}Q{d.year % 100:02d}"


def series(ticker: str, member):
    cik = edgar.cik_of(ticker)
    subs = edgar.submissions(cik)
    fs = [f for f in subs if f["form"] in ("10-Q", "10-K", "10-Q/A", "10-K/A") and f["xbrl"]]
    seen, out = set(), {}
    for f in sorted(fs, key=lambda f: f["date"], reverse=True):
        if f["report_date"] in seen:
            continue
        seen.add(f["report_date"])
        F = edgar.Filing(cik, f)
        end = f["report_date"]
        tag = "RevenueRemainingPerformanceObligation"
        v = None
        if member:
            d = F.dim_facts.get(tag, {}).get(end, {})
            v = next((x for dims, x in d.items() if len(dims) == 1 and dims[0][1] == member), None)
        if v is None:
            v = F.facts.get(tag, {}).get(end)
        if v is not None:
            out[qlabel(end)] = (end, v)
        if len(seen) >= N + 4:
            break
    return out


def main() -> int:
    data, labels = [], set()
    for name, t, m in COMPANIES:
        try:
            s = series(t, m)
        except Exception as e:
            print(f"  {name} 실패: {e}")
            continue
        if not s:
            print(f"  {name}: RPO 공시 없음 -> 제외")
            continue
        data.append((name, t, s))
        labels |= set(s)
        last = max(s, key=lambda k: s[k][0])
        print(f"  {name:<14} {len(s)}개 분기, 최근 {last} {s[last][1] / 1e9:,.1f}B")

    def key(lb):
        return (int(lb[2:]), int(lb[0]))
    cols = sorted(labels, key=key)[-N:]
    rows = []
    for name, t, s in data:
        vals = [round(s[c][1] / 1e9, 1) if c in s else None for c in cols]
        yoy = []
        for c in cols:
            q, y = int(c[0]), int(c[2:])
            prev = f"{q}Q{y - 1:02d}"
            yoy.append(round((s[c][1] / s[prev][1] - 1) * 100) if c in s and prev in s and s[prev][1] else None)
        rows.append({"name": name, "ticker": t, "values": vals, "yoy": yoy,
                     "ends": [s[c][0] if c in s else None for c in cols]})
    json.dump({"updated_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M"), "unit": "십억달러",
               "columns": cols, "rows": rows}, open(OUT, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print(f"RPO {len(rows)}개 기업, {len(cols)}개 분기 -> {OUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
