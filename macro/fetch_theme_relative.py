"""
모니터링 탭: AI 인프라 · 인터커넥트 · 병목 진영별 상대 주가 지수 (동일가중, 100 기준 정규화).

출처: Yahoo Finance 일별 종가 (최근 ~2년).
각 그룹의 구성종목별 시작일 대비 수익률을 동일가중 평균해 100 기준 지수로 만든다.
(중간에 상장된 종목은 상장일 기준 현재 그룹 지수 수준에 합류시켜 단절이 없게 한다.)

출력: macro/theme_relative.json
"""
import datetime
import json
import os
import time

import requests

OUT_DIR = os.path.dirname(os.path.abspath(__file__))
OUT_PATH = os.path.join(OUT_DIR, "theme_relative.json")
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120 Safari/537.36"}
YAHOO_URL = "https://query1.finance.yahoo.com/v8/finance/chart/{symbol}"

# (그룹키, 그룹명, [(Yahoo심볼, 종목명)])
GROUPS = [
    ("optical", "레이저/광트랜시버", [
        ("COHR", "Coherent"), ("LITE", "Lumentum"), ("300308.SZ", "Innolight"),
        ("300502.SZ", "Eoptolink"), ("FN", "Fabrinet"), ("MTSI", "MACOM"),
    ]),
    ("aec", "AEC", [("CRDO", "Credo"), ("SMTC", "Semtech"), ("APH", "Amphenol")]),
    ("eth_switch", "이더넷 스위치", [("AVGO", "Broadcom"), ("MRVL", "Marvell"), ("ANET", "Arista"), ("CLS", "Celestica")]),
    ("pcie_switch", "PCIe/UALink 스위치", [("ALAB", "Astera Labs"), ("RMBS", "Rambus"), ("688008.SS", "Montage")]),
    ("mlcc", "MLCC", [
        ("009150.KS", "삼성전기"), ("6981.T", "Murata"), ("2327.TW", "Yageo"),
        ("6976.T", "Taiyo Yuden"), ("6762.T", "TDK"), ("2492.TW", "Walsin"),
    ]),
    ("fiber", "광섬유", [
        ("GLW", "Corning"), ("5803.T", "Fujikura"), ("5801.T", "Furukawa"),
        ("5802.T", "Sumitomo Elec"), ("6869.HK", "YOFC"),
    ]),
    ("cpu", "CPU", [("INTC", "Intel"), ("AMD", "AMD"), ("ARM", "Arm")]),
    ("hyperscaler", "하이퍼스케일러", [
        ("SPCX", "SpaceX"), ("AMZN", "Amazon"), ("MSFT", "Microsoft"),
        ("GOOGL", "Alphabet"), ("META", "Meta"), ("ORCL", "Oracle"), ("CRWV", "CoreWeave"),
    ]),
    ("memory", "메모리", [
        ("005930.KS", "삼성전자"), ("000660.KS", "SK하이닉스"), ("MU", "Micron"),
        ("285A.T", "Kioxia"), ("SNDK", "SanDisk"), ("2408.TW", "Nanya Tech"),
    ]),
    ("hdd", "HDD", [("STX", "Seagate"), ("WDC", "Western Digital")]),
    ("power_semi", "전력반도체", [
        ("VICR", "Vicor"), ("NVTS", "Navitas"), ("MPWR", "MPS"),
        ("IFX.DE", "Infineon"), ("ON", "ON Semi"),
    ]),
    ("cooling", "냉각", [
        ("VRT", "Vertiv"), ("MOD", "Modine"), ("NVT", "nVent"),
        ("3017.TW", "AVC"), ("3324.TWO", "Auras"), ("TT", "Trane"),
    ]),
]


def fetch_closes(symbol: str, start: datetime.date) -> dict:
    epoch = datetime.datetime(1970, 1, 1)
    p1 = int((datetime.datetime.combine(start, datetime.time()) - epoch).total_seconds())
    p2 = int((datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None) - epoch).total_seconds())
    r = requests.get(YAHOO_URL.format(symbol=symbol), params={"period1": p1, "period2": p2, "interval": "1d"}, headers=UA, timeout=30)
    r.raise_for_status()
    res = r.json()["chart"]["result"][0]
    offset = res["meta"].get("gmtoffset", 0)
    out = {}
    for ts, c in zip(res.get("timestamp") or [], res["indicators"]["quote"][0].get("close") or []):
        if c is not None and c > 0:
            d = (epoch + datetime.timedelta(seconds=ts + offset)).date().isoformat()
            out[d] = float(c)
    return out


def build_group_index(dates: list, series_list: list) -> list:
    """일별 동일가중 체인 지수 (첫 유효일 = 100). 중간 신규 상장 종목은 자연스럽게 합류."""
    idx_val = 100.0
    out = []
    prev_px = {}
    started = False
    for d in dates:
        rets = []
        for sym, px_map in series_list:
            cur = px_map.get(d)
            if cur is None:
                continue
            if sym in prev_px and prev_px[sym] > 0:
                rets.append(cur / prev_px[sym] - 1.0)
            prev_px[sym] = cur
        if not started:
            if prev_px:
                started = True
                out.append(round(idx_val, 2))
            else:
                out.append(None)
        else:
            if rets:
                idx_val *= (1.0 + sum(rets) / len(rets))
            out.append(round(idx_val, 2))
    return out


def main() -> int:
    start = datetime.date.today() - datetime.timedelta(days=760)
    all_px = {}
    failed = []
    for _, _, members in GROUPS:
        for sym, _ in members:
            if sym in all_px:
                continue
            try:
                all_px[sym] = fetch_closes(sym, start)
            except Exception as e:
                print(f"  {sym} 시세 실패: {e}")
                failed.append(sym)
                all_px[sym] = {}
            time.sleep(0.15)

    # 공통 거래일(미국장 기준: AMZN/MSFT 날짜가 있으면 우선, 없으면 합집합)
    us_dates = sorted(set(all_px.get("MSFT") or {}) | set(all_px.get("AMZN") or {}))
    all_dates = us_dates or sorted({d for mp in all_px.values() for d in mp})

    # 각 종목 시계열을 거래일에 맞춰 전일 종가 보간(한국·일본·대만 휴장일 보정)
    filled = {}
    for sym, mp in all_px.items():
        if not mp:
            filled[sym] = {}
            continue
        src_dates = sorted(mp)
        fmap = {}
        j = 0
        last_v = None
        for d in all_dates:
            while j < len(src_dates) and src_dates[j] <= d:
                last_v = mp[src_dates[j]]
                j += 1
            if last_v is not None:
                fmap[d] = last_v
        filled[sym] = fmap

    # 기간별 개별 종목 수익률 계산 (대시보드 기간 버튼 30/90/180/365/760일과 동일 기준)
    period_days = (30, 90, 180, 365, 760)
    last_date_obj = datetime.date.fromisoformat(all_dates[-1]) if all_dates else datetime.date.today()
    period_starts = {}
    for pdays in period_days:
        cut = (last_date_obj - datetime.timedelta(days=pdays)).isoformat()
        sidx = 0
        for i, d in enumerate(all_dates):
            if d >= cut:
                sidx = i
                break
        period_starts[str(pdays)] = sidx

    def member_returns(sym: str) -> dict:
        fmap = filled.get(sym) or {}
        out = {}
        for pkey, sidx in period_starts.items():
            base = None
            end = None
            for d in all_dates[sidx:]:
                v = fmap.get(d)
                if v is None:
                    continue
                if base is None:
                    base = v
                end = v
            out[pkey] = round((end / base - 1.0) * 100.0, 1) if (base and end) else None
        return out

    groups_out = []
    for key, label, members in GROUPS:
        slist = [(sym, filled[sym]) for sym, _ in members if filled.get(sym)]
        vals = build_group_index(all_dates, slist)
        groups_out.append({
            "key": key,
            "label": label,
            "members": [{"symbol": sym, "name": nm, "ret": member_returns(sym)} for sym, nm in members],
            "values": vals,
        })

    payload = {
        "updated_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M"),
        "dates": all_dates,
        "groups": groups_out,
    }
    with open(OUT_PATH, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False)

    print(f"테마 상대 주가: {len(groups_out)}개 그룹, {len(all_dates)}거래일 -> {OUT_PATH}" + (f" (실패: {', '.join(failed)})" if failed else ""))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
