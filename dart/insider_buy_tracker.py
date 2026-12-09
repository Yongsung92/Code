"""
매일 새로 올라온 "임원ㆍ주요주주특정증권등소유상황보고서"(DART pblntf_detail_ty=D002)를
전수 조사해서, 아래 두 조건을 모두 만족하는 세부변동내역만 골라 insider_buys.csv에 쌓는다.

  1) 다.세부변동내역의 보고사유가 "장내매수"일 것
  2) 증감수량 × 취득/처분단가(원) >= 100,000,000원

DART Open API(list.json)는 접수번호/회사명 같은 목록 정보만 주고, 보고사유·단가처럼
"다.세부변동내역" 표 안에 있는 값은 주지 않는다(임원ㆍ주요주주 소유보고 API인 elestock.json도
비율/증감수량까지만 주고 단가·사유는 없음). 그래서 공시서류원본파일(document.xml)을 받아
직접 표를 파싱한다. DART 원문 XML은 표준 HTML은 아니지만 TABLE/TR/TD 계열 태그로 구성돼 있어
html.parser로 관대하게 파싱할 수 있다.

주의(파서의 한계): 표 헤더는 "소유주식수" 한 칸이 실제 데이터 행에서는 변동전ㆍ증감ㆍ변동후
3칸으로 나뉘어 있어(병합 헤더), 헤더 텍스트로 열 위치를 고정할 수 없다. 그래서 각 데이터 행에서
"연속된 숫자 셀 3개"(변동전ㆍ증감ㆍ변동후)를 직접 찾아 그 앞 칸을 종류, 바로 뒤 칸을 단가로
잡는 패턴 매칭 방식을 쓴다(parse_detail_rows 참고). 실제 공시 다수로 검증했지만 100%를
보장할 수 없으므로, 결과에는 항상 원문 링크를 남겨 의심스러운 값은 클릭해서 직접 확인할 수
있게 한다.

인자 없이 실행하면 마지막으로 조회를 마친 날짜 다음날부터 "어제"까지 이어서 조회한다
(며칠 안 돌렸어도 빠진 날짜 없이 따라잡는다). DART API 인증키는 최초 1회
`python save_credentials.py dart` 로 저장해둔다.

사용법:
  python insider_buy_tracker.py                              # 마지막 저장일 다음날 ~ 어제
  python insider_buy_tracker.py --date 20260910               # 특정 하루만(자동 이어받기 없음)
  python insider_buy_tracker.py --start-date 20260701          # 과거 데이터 백필(어제까지)
  python insider_buy_tracker.py --start-date 20260701 --end-date 20260710
"""
import argparse
import csv
import datetime
import io
import os
import re
import time
import warnings
import zipfile

import requests
from bs4 import BeautifulSoup, XMLParsedAsHTMLWarning

warnings.filterwarnings("ignore", category=XMLParsedAsHTMLWarning)

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CSV_PATH = os.path.join(BASE_DIR, "insider_buys.csv")

API_BASE = "https://opendart.fss.or.kr/api"
DETAIL_TY = "D002"  # 임원ㆍ주요주주특정증권등소유상황보고서
REASON_KEYWORD = "장내매수"
MIN_AMOUNT = 100_000_000

FIELDNAMES = [
    "수집일자", "접수번호", "공시일자", "법인명", "종목코드", "보고자", "등기여부", "직위명",
    "특정증권등종류", "증감수량", "단가", "거래대금",
    "소유증권수_변동후", "증감사유", "원문링크",
]


def get_api_key() -> str:
    key = os.environ.get("DART_API_KEY", "").strip()
    if key:
        return key
    try:
        import keyring
        key = (keyring.get_password("dart_api", "api_key") or "").strip()
    except Exception:
        key = ""
    if not key:
        raise RuntimeError(
            "DART API 인증키를 찾을 수 없습니다.\n"
            "  1) code 폴더에서 python save_credentials.py dart 실행해서 Windows 자격 증명 관리자에 저장하거나\n"
            "  2) DART_API_KEY 환경변수를 설정하세요."
        )
    return key


def _get_with_retry(url: str, params: dict, timeout: float, tries: int = 4):
    """일시적인 네트워크 끊김(DNS 실패 등)으로 몇 시간짜리 백필이 통째로 죽는 걸 막기 위한
    재시도 래퍼. 지수 백오프로 잠깐 기다렸다 다시 시도한다."""
    last_err = None
    for attempt in range(tries):
        try:
            return requests.get(url, params=params, timeout=timeout)
        except requests.exceptions.RequestException as e:
            last_err = e
            if attempt < tries - 1:
                time.sleep(2 ** attempt)
    raise last_err


def fetch_disclosure_list(api_key: str, date_str: str) -> list:
    """list.json으로 해당 날짜의 D002(임원ㆍ주요주주특정증권등소유상황보고서) 목록을 전부 가져온다."""
    results = []
    page_no = 1
    while True:
        params = {
            "crtfc_key": api_key,
            "bgn_de": date_str,
            "end_de": date_str,
            "pblntf_detail_ty": DETAIL_TY,
            "page_no": page_no,
            "page_count": 100,
        }
        res = _get_with_retry(f"{API_BASE}/list.json", params, timeout=20)
        data = res.json()
        status = data.get("status")
        if status == "013":  # 조회된 데이터가 없습니다
            break
        if status != "000":
            raise RuntimeError(f"list.json 오류: {status} {data.get('message')}")
        results.extend(data.get("list", []))
        total_page = int(data.get("total_page", 1) or 1)
        if page_no >= total_page:
            break
        page_no += 1
        time.sleep(0.15)
    return [f for f in results if "특정증권" in (f.get("report_nm") or "")]


def fetch_document_xmls(api_key: str, rcept_no: str) -> list:
    """document.xml로 원문 zip을 받아 안의 xml 텍스트들을 전부 반환한다."""
    params = {"crtfc_key": api_key, "rcept_no": rcept_no}
    res = _get_with_retry(f"{API_BASE}/document.xml", params, timeout=30)
    content = res.content
    if not content.startswith(b"PK"):
        try:
            data = res.json()
            raise RuntimeError(f"document.xml 오류({rcept_no}): {data.get('status')} {data.get('message')}")
        except ValueError:
            raise RuntimeError(f"document.xml 오류({rcept_no}): zip이 아닌 응답")

    texts = []
    with zipfile.ZipFile(io.BytesIO(content)) as zf:
        for name in zf.namelist():
            if not name.lower().endswith(".xml"):
                continue
            raw = zf.read(name)
            encoding = "utf-8"
            m = re.search(rb'encoding=["\']([\w-]+)["\']', raw[:200])
            if m:
                encoding = m.group(1).decode("ascii", errors="ignore")
            try:
                texts.append(raw.decode(encoding, errors="replace"))
            except LookupError:
                texts.append(raw.decode("utf-8", errors="replace"))
    return texts


def parse_num(s) -> int:
    if s is None:
        return 0
    s = str(s).strip().replace(",", "").replace("주", "").replace("원", "").strip()
    if s in ("", "-", "‐", "－"):
        return 0
    neg = s.startswith("-") or s.startswith("(")
    digits = re.sub(r"[^0-9]", "", s)
    if not digits:
        return 0
    val = int(digits)
    return -val if neg else val


_PLAIN_NUM_RE = re.compile(r"^-?[\d,]+$")
_PRICE_WITH_AVG_RE = re.compile(r"^\s*([\d,]+)\s*\(([^)]*)\)\s*$")
_LABEL_THEN_PAREN_PRICE_RE = re.compile(r"^[^\d(]*\(\s*([\d,]+)[^\d)]*\)\s*$")
_LABEL_THEN_PLAIN_PRICE_RE = re.compile(r"^[^\d]*([\d,]+)\s*$")


def parse_price_cell(raw: str):
    """단가 칸을 해석한다. 형태가 회사마다 제각각이라 순서대로 시도한다.

    1) "1,520" — 단순 주당 단가.
    2) "19,414,990(2,157)" / "20,215,950(9,295원)" — 여러 건을 묶어 보고할 때 쓰는
       "총 거래금액(평균단가)" 형태. 숫자로 시작해서 괄호가 뒤따르는 게 특징이다.
       괄호 앞 숫자를 실제 거래금액으로, 괄호 안을 평균단가로 뗀다.
    3) "장내취득(2,845)" — 방법 라벨이 숫자 앞에 붙고 괄호 안에 단가만 있는 형태.
       (2)와 달리 숫자가 아니라 글자로 시작하므로 구분된다. 괄호 안 숫자를 단가로 쓴다.
    4) "취득 1,022" — 라벨 + 괄호 없는 단가.

    아주 드물게 "보통주 254,674(원)우선주 191,000(원)"처럼 두 증권종류 가격이 한 칸에
    섞여 나오는 등 위 패턴에 안 맞는 경우도 있는데, 이런 건 섣불리 숫자만 이어붙이면
    조 단위 괴물 숫자가 나올 수 있어(과거 버그) 아예 (None, None)을 돌려주고 호출자가
    그 행을 건너뛰게 한다 — 틀린 금액을 보여주는 것보다 몇 건 놓치는 게 안전하다.

    반환값: (표시용 단가, 명시적 거래금액 또는 None). 파싱 불가 시 (None, None)."""
    raw = (raw or "").strip()
    if raw in ("", "-", "‐", "－"):
        return 0, None
    if _PLAIN_NUM_RE.match(raw):
        return parse_num(raw), None
    m = _PRICE_WITH_AVG_RE.match(raw)
    if m:
        if re.search(r"\d", m.group(2)):
            total_amount = parse_num(m.group(1))
            avg_price = parse_num(m.group(2))
            return avg_price, total_amount
        # 괄호 안이 "-"나 "원"처럼 자리표시일 뿐 실제 숫자가 아니면, 앞 숫자는
        # 총액이 아니라 그냥 주당 단가다 (예: "13,830( - )", "1,470(원)").
        return parse_num(m.group(1)), None
    m = _LABEL_THEN_PAREN_PRICE_RE.match(raw)
    if m:
        return parse_num(m.group(1)), None
    m = _LABEL_THEN_PLAIN_PRICE_RE.match(raw)
    if m:
        return parse_num(m.group(1)), None
    return None, None


def _row_cells(tr) -> list:
    return [c.get_text(" ", strip=True) for c in tr.find_all(recursive=False)]


_NUM_CELL_RE = re.compile(r"^-?[\d,]+$")


def _is_numeric_cell(text: str) -> bool:
    t = text.strip()
    return t == "-" or bool(_NUM_CELL_RE.match(t))


def parse_reporter_info(xml_text: str) -> dict:
    """'2.보고자에 관한 사항' 표에서 임원(등기여부)/직위명을 뽑아낸다.
    이 값은 "발행회사와의 관계 | 임원(등기여부) | 등기임원 | 직위명 | 대표이사" 같은 행에
    레이블-값이 번갈아 나오는 형태라서, 레이블 셀을 찾아 바로 다음 셀을 값으로 읽는다.
    보고자가 임원이 아니라 주요주주뿐이면 이 레이블 자체가 없어 빈 값이 된다."""
    soup = BeautifulSoup(xml_text, "html.parser")
    info = {"등기여부": "", "직위명": ""}
    for table in soup.find_all("table"):
        for tr in table.find_all("tr"):
            cells = _row_cells(tr)
            for i, c in enumerate(cells):
                label = c.replace(" ", "")
                if not info["등기여부"] and "임원" in label and "등기여부" in label and i + 1 < len(cells):
                    info["등기여부"] = cells[i + 1].strip()
                elif not info["직위명"] and label == "직위명" and i + 1 < len(cells):
                    info["직위명"] = cells[i + 1].strip()
        if info["등기여부"] or info["직위명"]:
            break
    return info


def parse_detail_rows(xml_text: str) -> list:
    """'다.특정증권등의 소유상황 및 그 변동내역' 표에서 세부변동 행들을 뽑아낸다.

    실제 원문 표는 헤더가 "보고사유 | 변동일 | 특정증권등의종류 | 소유주식수(변동전ㆍ증감ㆍ변동후,
    3칸 병합) | 취득/처분단가 | 비고 | 거래계획보고일자" 형태라서, 데이터 행의 셀 개수가 헤더 셀
    개수보다 많다(병합된 헤더 한 칸이 데이터 행에서는 3칸이 되므로). 그래서 헤더 텍스트로 열
    인덱스를 고정하는 대신, 각 데이터 행에서 "변동전ㆍ증감ㆍ변동후" 3칸(연속된 숫자 셀)을 직접
    찾아서 그 앞 칸을 종류, 바로 뒤 칸을 단가로 잡는다. 이 표의 첫 칸은 항상 보고사유이고, 마지막
    행은 "합계" 요약행이라 보고사유가 아니므로 건너뛴다.
    """
    soup = BeautifulSoup(xml_text, "html.parser")
    out = []
    for table in soup.find_all("table"):
        trs = table.find_all("tr")
        header_idx = None
        for i, tr in enumerate(trs):
            cells = _row_cells(tr)
            joined = "".join(cells)
            if "사유" in joined and "종류" in joined and ("단가" in joined or "취득" in joined):
                header_idx = i
                break
        if header_idx is None:
            continue

        for tr in trs[header_idx + 1:]:
            cells = _row_cells(tr)
            if len(cells) < 5:
                continue

            reason = cells[0].strip()
            if not reason or reason.replace(" ", "").startswith("합") or _is_numeric_cell(reason):
                continue

            match_start = None
            for idx in range(1, len(cells) - 2):
                if _is_numeric_cell(cells[idx]) and _is_numeric_cell(cells[idx + 1]) and _is_numeric_cell(cells[idx + 2]):
                    match_start = idx
                    break
            if match_start is None:
                continue

            change_qty = cells[match_start + 1]
            price = cells[match_start + 3] if match_start + 3 < len(cells) else ""
            after = cells[match_start + 2]
            type_ = cells[match_start - 1] if match_start >= 1 else ""

            out.append({
                "type": type_,
                "reason": reason,
                "change_qty": change_qty,
                "price": price,
                "after": after,
            })
    return out


def collect(api_key: str, date_str: str) -> list:
    filings = fetch_disclosure_list(api_key, date_str)
    matched = []
    now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    for f in filings:
        rcept_no = f.get("rcept_no")
        try:
            xmls = fetch_document_xmls(api_key, rcept_no)
        except (RuntimeError, requests.exceptions.RequestException) as e:
            print(f"  [경고] {e}")
            continue
        time.sleep(0.2)

        rows = []
        reporter_info = {"등기여부": "", "직위명": ""}
        for xml_text in xmls:
            rows.extend(parse_detail_rows(xml_text))
            if not (reporter_info["등기여부"] or reporter_info["직위명"]):
                reporter_info = parse_reporter_info(xml_text)

        for row in rows:
            if REASON_KEYWORD not in row["reason"]:
                continue
            qty = abs(parse_num(row["change_qty"]))
            price, explicit_amount = parse_price_cell(row["price"])
            if price is None:
                print(f"  [경고] {rcept_no}: 단가 칸 형식을 해석할 수 없어 건너뜀: {row['price']!r}")
                continue
            price = abs(price)
            amount = explicit_amount if explicit_amount is not None else qty * price
            if amount < MIN_AMOUNT:
                continue
            matched.append({
                "수집일자": now,
                "접수번호": rcept_no,
                "공시일자": f.get("rcept_dt", ""),
                "법인명": f.get("corp_name", ""),
                "종목코드": f.get("stock_code", ""),
                "보고자": f.get("flr_nm", ""),
                "등기여부": reporter_info["등기여부"],
                "직위명": reporter_info["직위명"],
                "특정증권등종류": row["type"],
                "증감수량": qty,
                "단가": price,
                "거래대금": amount,
                "소유증권수_변동후": parse_num(row["after"]),
                "증감사유": row["reason"],
                "원문링크": f"https://dart.fss.or.kr/dsaf001/main.do?rcpNo={rcept_no}",
            })

    return matched


def save_to_csv(rows: list) -> int:
    if not rows:
        return 0

    existing_keys = set()
    file_exists = os.path.exists(CSV_PATH)
    if file_exists:
        with open(CSV_PATH, newline="", encoding="utf-8-sig") as f:
            for r in csv.DictReader(f):
                existing_keys.add((r.get("접수번호"), r.get("증감수량"), r.get("단가"), r.get("증감사유")))

    new_rows = [
        r for r in rows
        if (r["접수번호"], str(r["증감수량"]), str(r["단가"]), r["증감사유"]) not in existing_keys
    ]
    if not new_rows:
        return 0

    with open(CSV_PATH, "a", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=FIELDNAMES)
        if not file_exists:
            writer.writeheader()
        for r in new_rows:
            writer.writerow(r)
    return len(new_rows)


def get_last_date() -> str:
    """CSV에 이미 저장된 공시일자 중 가장 최근 값. 파일이 없으면 None.
    주의: 조건에 맞는 공시가 0건인 날은 애초에 행이 생기지 않으므로, 이 값은
    "실제로 마지막까지 조회를 마친 날짜"가 아니라 "매칭된 게 있었던 마지막 날짜"다.
    조회 진행 상황 자체는 LAST_CHECKED_PATH에 따로 기록한다."""
    if not os.path.exists(CSV_PATH):
        return None
    last = None
    with open(CSV_PATH, newline="", encoding="utf-8-sig") as f:
        for r in csv.DictReader(f):
            d = r.get("공시일자", "")
            if d and (last is None or d > last):
                last = d
    return last


LAST_CHECKED_PATH = os.path.join(BASE_DIR, ".last_checked_date.txt")


def get_last_checked_date() -> str:
    """마지막으로 조회를 마친 날짜(매칭 0건이었던 날도 포함). 기록이 없으면(처음
    실행) CSV의 마지막 매칭 날짜로 대신하고, 그마저 없으면 None을 돌려준다."""
    if os.path.exists(LAST_CHECKED_PATH):
        with open(LAST_CHECKED_PATH, "r", encoding="utf-8") as f:
            d = f.read().strip()
            if d:
                return d
    return get_last_date()


def set_last_checked_date(date_str: str) -> None:
    with open(LAST_CHECKED_PATH, "w", encoding="utf-8") as f:
        f.write(date_str)


def run_range(api_key: str, start: datetime.datetime, end: datetime.datetime, track_progress: bool) -> None:
    total_matched = total_new = 0
    d = start
    while d <= end:
        date_str = d.strftime("%Y%m%d")
        d += datetime.timedelta(days=1)
        print(f"[{date_str}] 조회 중...")
        try:
            matched = collect(api_key, date_str)
        except (RuntimeError, requests.exceptions.RequestException) as e:
            print(f"  -> [경고] {date_str} 조회 실패, 건너뜀: {e}")
            continue
        n_new = save_to_csv(matched)
        print(f"  -> 조건 충족 {len(matched)}건 중 신규 {n_new}건 저장")
        total_matched += len(matched)
        total_new += n_new
        if track_progress:
            set_last_checked_date(date_str)
    print(f"완료: {start:%Y%m%d} ~ {end:%Y%m%d}, 조건 충족 {total_matched}건 중 신규 {total_new}건 -> {CSV_PATH}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--date", help="조회할 날짜(YYYYMMDD). 생략하면 어제.")
    parser.add_argument("--start-date", help="과거 데이터 백필용 조회 시작일(YYYYMMDD). --end-date와 함께 사용.")
    parser.add_argument("--end-date", help="과거 데이터 백필용 조회 종료일(YYYYMMDD, 포함). 생략하면 어제.")
    args = parser.parse_args()

    api_key = get_api_key()
    yesterday = datetime.datetime.now() - datetime.timedelta(days=1)
    parse = lambda s: datetime.datetime.strptime(s, "%Y%m%d")

    if args.date:
        run_range(api_key, parse(args.date), parse(args.date), track_progress=False)
    elif args.start_date:
        end = parse(args.end_date) if args.end_date else yesterday
        run_range(api_key, parse(args.start_date), end, track_progress=True)
    else:
        # 기본 실행: 마지막으로 조회를 마친 날짜(.last_checked_date.txt) 다음날부터 어제까지 따라잡는다.
        last_checked = get_last_checked_date()
        start = parse(last_checked) + datetime.timedelta(days=1) if last_checked else yesterday
        if start > yesterday:
            print("이미 최신 상태입니다 (조회할 새 날짜 없음).")
            return
        run_range(api_key, start, yesterday, track_progress=True)


if __name__ == "__main__":
    main()
