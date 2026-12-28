"""
FedWatch식 FOMC 회의별 금리 확률 (모니터링 탭 'FedWatch 금리 확률' 표).

CME FedWatch는 30일 연방기금금리 선물(ZQ) 가격으로 회의별 목표범위 확률을 계산한다.
CME 사이트는 자동 수집을 금지하므로, 월물 가격은 Yahoo Finance(ZQ{월코드}{연도}.CBT)에서 받고
계산은 CME 방식대로 여기서 직접 한다.

계산:
  - 월물 내재금리 = 100 - 선물가격 (그 달 평균 실효금리 기대치)
  - 회의가 있는 달: 회의 다음 날부터 바뀐 금리가 적용되므로
      월평균 = (회의 전 금리 × 회의일까지 일수 + 회의 후 금리 × 남은 일수) / 그 달 일수
    회의 전 금리는 직전 회의 후 금리(또는 회의 없는 달의 내재금리)로 이어 붙이고,
    다음 달에 회의가 없으면 회의 후 금리 = 다음 달 내재금리를 쓴다(회의가 월말이면 이 쪽이 안정적).
  - 회의 전후 금리 차이를 25bp 단위로 나눠 두 인접한 결과에 확률을 나눈다
    (예: +23bp -> +25bp 92%, 동결 8%). 회의마다 직전 분포에 이 이동을 곱해 누적(조건부) 분포를 만든다.
  - 출발점은 현재 목표범위(FRED DFEDTARU, fedfunds.csv) 100%.

FOMC 회의일(결정일)은 연준이 발표하는 일정이라 아래 MEETINGS에 손으로 넣는다(해마다 추가).
출력: macro/fedwatch.json
"""
import calendar
import csv
import datetime
import json
import math
import os

import requests

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "fedwatch.json")
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120 Safari/537.36"}

# FOMC 결정일(이틀 회의의 둘째 날). 출처: federalreserve.gov FOMC calendar
MEETINGS = [
    "2026-01-28", "2026-03-18", "2026-04-29", "2026-06-17", "2026-07-29", "2026-09-16", "2026-10-28", "2026-12-09",
    "2027-01-27", "2027-03-17", "2027-04-28", "2027-06-09", "2027-07-28", "2027-09-15", "2027-11-17",
    "2028-01-26",  # 2026-11-12 수정 일정(10월은 전략 회의라 결정 없음)
]
MONTH_CODE = "FGHJKMNQUVXZ"
N_MONTHS = 13  # 이번 달부터 13개 월물 (CME 표와 같은 범위)


def target_range():
    """현재 목표범위 (하단, 상단) %. fetch_macro.py가 받아 둔 fedfunds.csv(FRED 목표범위 상단)의 마지막 값 기준.

    FRED(DFEDTARU)는 FOMC 결정 다음 날(미국 시간)에야 갱신되므로, 발효일 직후 공백을
    fed_target_override.json으로 임시 보정한다(until_date 이후 자동 무시).
    """
    with open(os.path.join(HERE, "fedfunds.csv"), encoding="utf-8-sig") as f:
        rows = [r for r in csv.reader(f)][1:]
    hi = float(rows[-1][1])
    override_path = os.path.join(HERE, "fed_target_override.json")
    if os.path.exists(override_path):
        try:
            with open(override_path, encoding="utf-8") as f:
                o = json.load(f)
            today = datetime.date.today().isoformat()
            if o.get("from_date", "") <= today <= o.get("until_date", "9999-12-31"):
                hi = float(o["upper"])
        except (OSError, ValueError, KeyError, TypeError):
            pass
    return hi - 0.25, hi


def futures(today: datetime.date) -> list:
    """[(월물 첫날, 심볼, 가격)] 이번 달부터 N_MONTHS개. 못 받은 달은 건너뛴다."""
    out = []
    y, m = today.year, today.month
    for _ in range(N_MONTHS):
        sym = f"ZQ{MONTH_CODE[m - 1]}{y % 100:02d}.CBT"
        try:
            r = requests.get(f"https://query1.finance.yahoo.com/v8/finance/chart/{sym}",
                             params={"range": "5d", "interval": "1d"}, headers=UA, timeout=20)
            meta = r.json()["chart"]["result"][0]["meta"]
            price = meta.get("regularMarketPrice")
            if price:
                out.append((datetime.date(y, m, 1), sym, float(price)))
        except Exception as e:
            print(f"  {sym} 조회 실패: {e}")
        m += 1
        if m > 12:
            y, m = y + 1, 1
    return out


def prev_month_rate(today: datetime.date):
    """지난달 월물(만기됨) 내재금리 = 지난달 평균 실효금리. 이번 달과 다음 달에 모두 회의가 있으면
    이번 달 회의 전 금리를 월물만으로 풀 수 없어서, 지난달에 회의가 없었다면 이 값을 출발 금리로 쓴다."""
    y, m = (today.year, today.month - 1) if today.month > 1 else (today.year - 1, 12)
    if any(s.startswith(f"{y}-{m:02d}") for s in MEETINGS):
        return None
    sym = f"ZQ{MONTH_CODE[m - 1]}{y % 100:02d}.CBT"
    try:
        r = requests.get(f"https://query1.finance.yahoo.com/v8/finance/chart/{sym}",
                         params={"range": "1mo", "interval": "1d"}, headers=UA, timeout=20)
        price = r.json()["chart"]["result"][0]["meta"].get("regularMarketPrice")
        return 100 - float(price) if price else None
    except Exception as e:
        print(f"  {sym} 조회 실패: {e}")
        return None


_effr = {}


def effr_series() -> dict:
    """FRED EFFR(실효 연방기금금리) {날짜: %}. 만기된 지난달 월물을 Yahoo가 더 이상 주지 않을 때
    회의 전 금리로 쓴다(회의 전에는 실효금리가 그대로 유지되므로)."""
    if not _effr:
        try:  # 뉴욕 연은(발표 기관) API 우선
            r = requests.get("https://markets.newyorkfed.org/api/rates/unsecured/effr/last/120.json", headers=UA, timeout=30)
            for x in r.json()["refRates"]:
                _effr[datetime.date.fromisoformat(x["effectiveDate"])] = float(x["percentRate"])
        except Exception as e:
            print(f"  EFFR(뉴욕 연은) 조회 실패: {e}")
    if not _effr:
        try:
            r = requests.get("https://fred.stlouisfed.org/graph/fredgraph.csv?id=EFFR", headers=UA, timeout=30)
            for line in r.text.strip().splitlines()[1:]:
                d, v = line.split(",", 1)
                if v.strip() not in (".", ""):
                    _effr[datetime.date.fromisoformat(d)] = float(v)
        except Exception as e:
            print(f"  EFFR 조회 실패: {e}")
    return _effr


def effr_on(day: datetime.date):
    s = effr_series()
    prev = [d for d in s if d <= day]
    return s[max(prev)] if prev else None


def _month_add(y: int, m: int, k: int):
    m += k
    while m > 12:
        y, m = y + 1, m - 12
    while m < 1:
        y, m = y - 1, m + 12
    return y, m


def daily_closes(y: int, m: int, start: datetime.date) -> dict:
    """{날짜: 종가} 해당 월물의 일별 종가 (만기된 월물도 Yahoo에 남아 있다)."""
    sym = f"ZQ{MONTH_CODE[m - 1]}{y % 100:02d}.CBT"
    r = requests.get(f"https://query1.finance.yahoo.com/v8/finance/chart/{sym}",
                     params={"period1": int(datetime.datetime.combine(start, datetime.time()).timestamp()),
                             "period2": int(datetime.datetime.now().timestamp()), "interval": "1d"},
                     headers=UA, timeout=20)
    res = r.json()["chart"]["result"][0]
    out = {}
    for ts, c in zip(res.get("timestamp") or [], res["indicators"]["quote"][0].get("close") or []):
        if c:
            out[datetime.datetime.utcfromtimestamp(ts + res["meta"].get("gmtoffset", 0)).date()] = float(c)
    return out


def nearest_history(today: datetime.date, upcoming: list, lo: float, hi: float):
    """가장 가까운 회의의 날짜별 확률 추이. 직전 회의 다음 날부터(그 사이 목표범위가 지금과 같다).
    날마다 그날 종가로 지난달·회의달·다음 달(+그다음 달) 월물을 이어 붙여 같은 방식으로 계산한다."""
    if not upcoming:
        return None
    mtg = datetime.date.fromisoformat(upcoming[0])
    past = [s for s in MEETINGS if s < today.isoformat()]
    start = datetime.date.fromisoformat(past[-1]) + datetime.timedelta(days=1) if past else today - datetime.timedelta(days=60)
    months = [_month_add(mtg.year, mtg.month, k) for k in (-1, 0, 1, 2)]
    closes = {}
    for y, m in months:
        try:
            closes[(y, m)] = daily_closes(y, m, start)
        except Exception as e:
            print(f"  {y}-{m:02d} 월물 일별 종가 실패: {e}")
            closes[(y, m)] = {}
    prev_key = months[0]
    prev_has_mtg = any(s.startswith(f"{prev_key[0]}-{prev_key[1]:02d}") for s in MEETINGS)
    days = sorted(set(closes[months[1]]) & set(closes[months[2]]))
    out = []
    for day in days:
        if day < start:
            continue
        fut = [(datetime.date(y, m, 1), "", closes[(y, m)][day]) for y, m in months[1:] if day in closes[(y, m)]]
        sr = 100 - closes[prev_key][day] if not prev_has_mtg and day in closes[prev_key] else None
        if sr is None and not prev_has_mtg and (day.year, day.month) == (mtg.year, mtg.month):
            sr = effr_on(day)  # 지난달 월물이 없으면 그날 실효금리
        moves = meeting_moves(fut, upcoming[:3], sr)
        if not moves or moves[0][0] != mtg:
            continue
        dist = distributions(moves[:1], lo, hi)[0][1]
        out.append((day, dist))
    return (mtg, out) if out else None


def meeting_moves(fut: list, meetings: list, start_rate=None):
    """회의별 (회의일, 회의 전 금리, 회의 후 금리) - 월물 내재금리로 이어 붙인다.
    start_rate: 첫 월물 달의 회의 전 금리를 따로 알 때(지난달 월물) 넘긴다."""
    implied = {d: 100 - p for d, _, p in fut}
    mtg_by_month = {}
    for s in meetings:
        d = datetime.date.fromisoformat(s)
        mtg_by_month[(d.year, d.month)] = d
    months = sorted(implied)
    # 출발 금리: 첫 월물 달에 회의가 없으면 그 달 내재금리, 있으면 그 전 달을 모르니 첫 달 공식에서 역산하지 않고
    # 다음 회의 없는 달까지 뒤에서부터 풀 수 없으므로, 첫 달 회의는 회의 후 금리 = 다음 달 내재금리로 잡는다.
    out = []
    pre = start_rate
    for i, mon in enumerate(months):
        avg = implied[mon]
        mtg = mtg_by_month.get((mon.year, mon.month))
        if not mtg:
            pre = avg  # 회의 없는 달: 그 달 내내 같은 금리
            continue
        n = calendar.monthrange(mon.year, mon.month)[1]
        d = mtg.day  # 회의일까지는 이전 금리, 다음 날부터 새 금리
        nxt = months[i + 1] if i + 1 < len(months) else None
        next_has_mtg = nxt is not None and (nxt.year, nxt.month) in mtg_by_month
        if nxt is not None and not next_has_mtg:
            post = implied[nxt]
            if pre is None:
                pre = (avg * n - post * (n - d)) / d
        else:
            if pre is None:
                continue  # 출발 금리를 모르면 이 회의는 계산 못 함
            post = (avg * n - pre * d) / (n - d)
        out.append((mtg, pre, post))
        pre = post
    return out


def distributions(moves: list, lo: float, hi: float):
    """회의별 목표범위 확률 분포. 키 = 현재 범위에서 몇 칸(25bp) 이동했나."""
    dist = {0: 1.0}
    rows = []
    for mtg, pre, post in moves:
        x = (post - pre) / 0.25
        f = math.floor(x)
        p = x - f
        new = {}
        for k, v in dist.items():
            new[k + f] = new.get(k + f, 0) + v * (1 - p)
            new[k + f + 1] = new.get(k + f + 1, 0) + v * p
        dist = {k: v for k, v in new.items() if v > 1e-9}
        rows.append((mtg, dict(dist), pre, post))
    return rows


def main() -> int:
    today = datetime.date.today()
    lo, hi = target_range()
    fut = futures(today)
    if len(fut) < 3:
        print("ZQ 선물 가격을 충분히 받지 못했습니다.")
        return 1
    upcoming = [m for m in MEETINGS if m >= today.isoformat()]
    start = None
    if upcoming and upcoming[0][:7] == today.strftime("%Y-%m"):
        start = prev_month_rate(today)
        if start is None:
            start = effr_on(today)
            print(f"  출발 금리: 지난달 월물 대신 실효금리(EFFR) {start}%")
    rows = distributions(meeting_moves(fut, upcoming, start), lo, hi)
    steps = sorted({k for _, dist, _, _ in rows for k in dist} | {0})
    steps = list(range(min(steps), max(steps) + 1))

    def label(k):
        a, b = round((lo + 0.25 * k) * 100), round((hi + 0.25 * k) * 100)
        return f"{a}-{b}"
    data = {
        "updated_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M"),
        "current_range": label(0),
        "futures": [{"symbol": s.replace(".CBT", ""), "month": d.strftime("%Y-%m"), "price": p} for d, s, p in fut],
        "ranges": [label(k) for k in steps],
        "rows": [{"meeting": m.isoformat(), "pre": round(pre, 4), "post": round(post, 4),
                  "probs": [round(dist.get(k, 0) * 100, 1) for k in steps]} for m, dist, pre, post in rows],
    }
    hist = nearest_history(today, upcoming, lo, hi)
    if hist and rows and rows[0][0] == hist[0] and hist[1][-1][0] < today:
        hist[1].append((today, rows[0][1]))  # 오늘 일별 종가가 아직 없으면 지금 가격으로 계산한 값을 마지막 점으로
    # 지난번에 계산해 둔 같은 회의의 날짜별 확률은 남긴다 (만기된 월물을 Yahoo가 지우면 다시 계산할 수 없어서)
    old = {}
    try:
        with open(OUT, encoding="utf-8") as f:
            oh = json.load(f).get("history") or {}
        if hist and oh.get("meeting") == hist[0].isoformat():
            for r in oh["rows"]:
                dd = {}
                for lab, p in zip(oh["ranges"], r["probs"]):
                    k = round((int(lab.split("-")[0]) / 100 - lo) / 0.25)
                    dd[k] = p / 100
                old[datetime.date.fromisoformat(r["date"])] = dd
    except (OSError, ValueError, KeyError):
        pass
    if hist:
        merged = dict(old)
        merged.update(dict(hist[1]))
        series = sorted(merged.items())
        hs = sorted({k for _, dd in series for k in dd if dd[k] >= 0.0005} | {0})
        data["history"] = {"meeting": hist[0].isoformat(), "ranges": [label(k) for k in hs],
                           "rows": [{"date": d.isoformat(), "probs": [round(dd.get(k, 0) * 100, 1) for k in hs]} for d, dd in series]}
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    print(f"FedWatch 확률: 현재 {label(0)}, 회의 {len(rows)}개 -> {OUT}")
    for r in data["rows"]:
        top = max(range(len(steps)), key=lambda i: r["probs"][i])
        print(f"  {r['meeting']}  최다 {data['ranges'][top]} {r['probs'][top]}%")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
