"""
"기업 실적" 탭 데이터: companies.csv에 등록된 기업의 과거 10년 연간 실적을 만든다.

국내기업(market=KR)은 DART Open API를 쓴다.
  - 재무제표 수치: fnlttSinglAcntAll(단일회사 전체 재무제표). 연결재무제표가 있으면 연결,
    없으면(자회사가 없어 연결을 안 만든 해) 별도 재무제표를 쓴다. 각 연도 값은 그 연도
    사업보고서에 공시된 당기 금액(as-reported)이다.
  - 비용의 성격별 분류: API로 안 나오는 주석이라 사업보고서 원문(document.xml)의 주석 표를
    직접 파싱한다. 성격별 비용 합계가 매출원가+판관비와 맞는지 연도별로 검증해 같이 저장한다.
해외기업(market=US, code=티커)은 SEC EDGAR 공시로 edgar.py에서 같은 표를 만든다.

원문/응답은 접수번호 기준으로 cache/에 저장해 다시 받지 않는다(사업보고서는 정정 공시가
나오면 접수번호가 바뀌므로 자동으로 새로 받는다).

  python fetch_financials.py            # 전체
  python fetch_financials.py 100840     # 종목코드(해외는 티커)로 골라서

출력: data/<code>.json, manifest.json (대시보드가 읽음)
"""
import csv
import datetime
import io
import json
import os
import re
import sys
import threading
import time
import warnings
import zipfile
from difflib import SequenceMatcher

import requests
from bs4 import BeautifulSoup, XMLParsedAsHTMLWarning

warnings.filterwarnings("ignore", category=XMLParsedAsHTMLWarning)

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CODE_DIR = os.path.dirname(BASE_DIR)
COMPANIES_CSV = os.path.join(BASE_DIR, "companies.csv")
DATA_DIR = os.path.join(BASE_DIR, "data")
CACHE_DIR = os.path.join(BASE_DIR, "cache")
MANIFEST = os.path.join(BASE_DIR, "manifest.json")

API = "https://opendart.fss.or.kr/api"
YEARS = 10
PAST_QUARTER_FROM = 2025  # 이 연도부터는 연간이 끝난 뒤에도 1Q~4Q 열을 남긴다 (대시보드에서 연도를 누르면 펼쳐짐)
LAYOUT = 4  # 표 구성 버전. 올리면 공시가 안 바뀐 기업도 다음 배치에서 한 번 다시 만든다 (2: 지난 연도 분기 열, 3: 6-K 보도자료 분기 열, 4: 이자비용ㆍ부문별 매출 고침)
DEFAULT_TAX_RATE = 0.22  # 유효세율을 못 구할 때(적자 등) 쓰는 값

sys.modules.setdefault("fetch_financials", sys.modules[__name__])  # edgar.py가 이 모듈을 다시 import하지 않게
sys.path.insert(0, os.path.join(CODE_DIR, "dart"))
from insider_buy_tracker import get_api_key  # noqa: E402  (DART 인증키: 자격 증명 관리자)


# ---------------------------------------------------------------- DART 호출 / 캐시

def _cache_path(name: str) -> str:
    os.makedirs(CACHE_DIR, exist_ok=True)
    return os.path.join(CACHE_DIR, name)


_dart_lock = threading.Lock()
_dart_last = [0.0]


def _dart_throttle():
    """여러 스레드가 동시에 불러도 DART 요청은 전체 합쳐 초당 8회 이하로."""
    with _dart_lock:
        wait = _dart_last[0] + 0.125 - time.time()
        if wait > 0:
            time.sleep(wait)
        _dart_last[0] = time.time()


def dart_json(key: str, endpoint: str, params: dict) -> dict:
    for attempt in range(4):
        try:
            _dart_throttle()
            resp = requests.get(f"{API}/{endpoint}", params={"crtfc_key": key, **params}, timeout=60)
            return resp.json()
        except (requests.RequestException, ValueError):
            if attempt == 3:
                raise
            time.sleep(2 ** attempt)


def corp_code_of(key: str, stock_code: str) -> str:
    path = _cache_path("corp_codes.json")
    codes = {}
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            codes = json.load(f)
    if stock_code not in codes:
        resp = requests.get(f"{API}/corpCode.xml", params={"crtfc_key": key}, timeout=120)
        with zipfile.ZipFile(io.BytesIO(resp.content)) as zf:
            xml = zf.read(zf.namelist()[0]).decode("utf-8")
        codes = {m.group(2).strip(): m.group(1) for m in re.finditer(
            r"<corp_code>(\d+)</corp_code>.*?<stock_code>([^<]*)</stock_code>", xml, re.S) if m.group(2).strip()}
        with open(path, "w", encoding="utf-8") as f:
            json.dump(codes, f)
    if stock_code not in codes:
        raise RuntimeError(f"DART에서 종목코드 {stock_code}를 찾을 수 없습니다.")
    return codes[stock_code]


def annual_reports(key: str, corp_code: str) -> dict:
    """{회계연도: 접수번호}. 같은 연도에 정정 공시가 있으면 가장 최근 접수번호."""
    start = f"{datetime.date.today().year - YEARS - 2}0101"
    data = dart_json(key, "list.json", {"corp_code": corp_code, "bgn_de": start, "pblntf_detail_ty": "A001",
                                         "page_count": 100})
    reports = {}
    for f in sorted(data.get("list", []), key=lambda f: f["rcept_no"]):
        m = re.search(r"\((\d{4})\.\d{2}\)", f["report_nm"])
        if m and "첨부정정" not in f["report_nm"]:  # [첨부정정]은 감사보고서 등 첨부만 다시 낸 것 -> 본문이 없다 (유니셈 2022)
            reports[int(m.group(1))] = f["rcept_no"]
    years = sorted(reports)[-YEARS:]
    return {y: reports[y] for y in years}


QUARTER_CODES = {3: ("1Q", "11013"), 6: ("2Q", "11012"), 9: ("3Q", "11014")}


def quarterly_reports(key: str, corp_code: str, year: int) -> list:
    """year 회계연도의 1~3분기 보고서: [(열 이름 '1Q26', reprt_code, 접수번호)]. 12월 결산 기준."""
    found = {}
    for ty in ("A002", "A003"):  # 반기보고서, 분기보고서
        data = dart_json(key, "list.json", {"corp_code": corp_code, "bgn_de": f"{year}0101",
                                             "pblntf_detail_ty": ty, "page_count": 100})
        for f in sorted(data.get("list", []), key=lambda f: f["rcept_no"]):
            m = re.search(r"\((\d{4})\.(\d{2})\)", f["report_nm"])
            if m and int(m.group(1)) == year and int(m.group(2)) in QUARTER_CODES and "첨부정정" not in f["report_nm"]:
                q, code = QUARTER_CODES[int(m.group(2))]
                found[q] = (f"{q}{year % 100:02d}", code, f["rcept_no"])
    return [found[q] for q in ("1Q", "2Q", "3Q") if q in found]


def statements(key: str, corp_code: str, year: int, rcept_no: str, reprt_code: str = "11011"):
    """(재무제표 행 리스트, '연결'/'별도')"""
    for fs, basis in (("CFS", "연결"), ("OFS", "별도")):
        path = _cache_path(f"fs_{rcept_no}_{fs}.json")
        if os.path.exists(path):
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
        else:
            data = dart_json(key, "fnlttSinglAcntAll.json", {"corp_code": corp_code, "bsns_year": str(year),
                                                              "reprt_code": reprt_code, "fs_div": fs})
            if data.get("status") not in ("000", "013"):
                raise RuntimeError(f"fnlttSinglAcntAll 오류 {year} {fs}: {data.get('message')}")
            with open(path, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False)
        if data.get("status") == "000":
            return data["list"], basis
    raise RuntimeError(f"{year}년 재무제표가 DART에 없습니다.")


def report_document(key: str, rcept_no: str) -> str:
    """보고서 원문 (cache/docs/에 저장해 다시 받지 않는다)."""
    os.makedirs(_cache_path("docs"), exist_ok=True)
    path = _cache_path(f"docs/{rcept_no}.xml")
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            return f.read()
    doc = _download_document(key, rcept_no)
    with open(path, "w", encoding="utf-8") as f:
        f.write(doc)
    return doc


def _safe_document(key: str, rcept_no: str):
    """원문이 DART에서 사라진 보고서(정정 전 원본 등, status 014)는 None -> 그 해 부문ㆍ성격별 표만 비운다."""
    try:
        return report_document(key, rcept_no)
    except RuntimeError as e:
        print(f"  원문 없음 {rcept_no} -> 부문별 매출ㆍ성격별 비용 생략")
        return None


def _download_document(key: str, rcept_no: str) -> str:
    # DART가 가끔 zip 대신 오류 응답(요청 과다 등)을 돌려준다 -> 잠시 쉬고 다시 받는다
    for attempt in range(4):
        resp = requests.get(f"{API}/document.xml", params={"crtfc_key": key, "rcept_no": rcept_no}, timeout=120)
        if resp.content[:2] == b"PK":
            break
        if b"<status>014</status>" in resp.content:  # 파일이 존재하지 않음: 다시 받아도 같다
            break
        time.sleep(5 * (attempt + 1))
    if resp.content[:2] != b"PK":
        raise RuntimeError(f"DART 원문 다운로드 실패 {rcept_no}: {resp.content[:200]!r}")
    with zipfile.ZipFile(io.BytesIO(resp.content)) as zf:
        raw = zf.read(f"{rcept_no}.xml") if f"{rcept_no}.xml" in zf.namelist() else zf.read(zf.namelist()[0])
    for enc in ("utf-8", "cp949"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            pass
    return raw.decode("cp949", errors="replace")


# ---------------------------------------------------------------- 비용의 성격별 분류 (주석 파싱)

def _num(s: str):
    s = s.strip().replace(",", "")
    digits = re.sub(r"[^\d]", "", s)
    if not digits or s in ("-",):
        return None
    return -int(digits) if s.startswith(("(", "-", "△")) else int(digits)


def _cells(tr):
    return tr.find_all(["td", "th", "te", "tu"], recursive=False)


def _note_section(doc: str, basis: str) -> tuple:
    titles = [(m.start(), m.group(1).strip()) for m in re.finditer(r"<TITLE[^>]*>([^<]*)</TITLE>", doc)]
    want = "연결재무제표 주석" if basis == "연결" else "5. 재무제표 주석"
    # 최근 보고서는 주석마다 하위 TITLE이 있으므로, 끝은 다음 "상위" 제목(4. 재무제표 / 6. ... / IV. ...)으로 잡는다.
    top = re.compile(r"^([IVX]+\.|\d+\.\s*(재무제표|연결재무제표)\s*$|\d+\.\s*(배당에 관한|기타 재무에 관한))")
    for k, (pos, title) in enumerate(titles):
        if want in title and (basis == "연결" or "연결" not in title):
            end = next((p for p, t in titles[k + 1:] if top.match(t)), len(doc))
            return pos, end
    return None, None


SKIP_LABEL = re.compile(r"^(수익|매출액|영업손익|영업이익|합계|성격별비용(합계)?$|비용합계|영업비용(합계|계)?$|총계|매출원가및판매비와관리비"
                        r"|(계속영업)?소계$|중단영업$)")  # 지엔씨에너지 2022: '계속영업 소계'ㆍ'중단영업' 줄


CURRENT = re.compile(r"당\s*(분\s*|반\s*)?기|\(\s*당\s*\)\s*기")  # '제25(당)기' (유니셈 2016~2020)
PRIOR = re.compile(r"전\s*(분\s*|반\s*)?기|\(\s*전\s*\)\s*기")


def parse_expense_by_nature(doc: str, basis: str):
    """[(항목명, 금액(원))]. 못 찾으면 None. 표 형식 세 가지를 처리한다:
    A) '구분|당기|전기' 한 표 (옛 사업보고서)
    B) '당기/당분기' 캡션 표 + '항목|금액' 표 (최근 사업보고서, 1분기보고서)
    C) '당분기/당반기' 캡션 표 + '항목|3개월|누적' 표 (반기·3분기보고서) -> 3개월 열을 쓴다
    B/C의 세부항목(예: 종업원급여비용 > 임금/퇴직급여)은 ROWSPAN 묶음으로 건너뛴다."""
    a, b = _note_section(doc, basis)
    if a is None:
        return None
    i = doc.find("비용의 성격별 분류", a)
    if i < 0 or i > b:
        i = doc.find("성격별", a)
    if i < 0 or i > b:
        return None
    t = doc.rfind("<TABLE", a, i)  # 앵커가 캡션 표 안에 있으면 그 표부터 읽는다
    if t >= 0 and doc.find("</TABLE>", t, i) < 0:
        i = t
    head = doc[i:i + 4000]
    unit = 1 if re.search(r"단위\s*:\s*원", head) else 1_000_000 if "백만원" in head else 1000
    soup = BeautifulSoup(doc[i:min(b, i + 80000)], "html.parser")

    raw, mode = [], None
    for tb in soup.find_all("table")[:8]:
        trs = tb.find_all("tr")
        rows = [[c.get_text(" ", strip=True) for c in _cells(tr)] for tr in trs]
        text = tb.get_text(" ", strip=True)
        if not rows:
            continue
        # 형식 D: '(1) 당기' 문단 뒤 '구분|매출원가|판매비와관리비|합계' 표 (당기 표가 먼저 나옴) -> 합계 열
        fn = next((r for r in rows if len(r) >= 3 and (r[-1].replace(" ", "") in ("합계", "계") and any("매출원가" in c for c in r)
                   or r[-1].replace(" ", "") == "성격별비용" and any(re.search("제조원가|판매비", c) for c in r))), None)
        # ㄴ 지앤비에스 에코 2025: '구분|재고자산의 변동|판매비와관리비|제조원가|성격별비용
        if fn and not raw:  # '(당기)' 캡션 표 뒤에 와도 (지앤비에스 에코 2025)
            raw = [(r[0], _num(r[-1])) for r in rows[rows.index(fn) + 1:]
                   if len(r) == len(fn) and r[0] and _num(r[-1]) is not None]
            # 제너셈 2018: 항목 하나가 '합 계'로 잘못 적히고 진짜 합계는 이름 없는 마지막 행 -> 그 '합 계' 행을 기타로
            last = rows[-1] if rows and len(rows[-1]) == len(fn) and not rows[-1][0] else None
            sums = [k for k, (n, _) in enumerate(raw) if re.sub(r"\s", "", n) in ("합계", "계")]
            if last and _num(last[-1]) and len(sums) == 1 and \
                    sum(v for n, v in raw) == _num(last[-1]):
                raw[sums[0]] = ("기타 (공시 표에 '합계'로 표기)", raw[sums[0]][1])
            break
        hdr = next((r for r in rows if any(CURRENT.search(c) for c in r) and any(PRIOR.search(c) for c in r)), None)
        if mode is None and hdr and len(hdr) >= 3:
            ci = next(k for k, c in enumerate(hdr) if CURRENT.search(c))
            body, width = rows[rows.index(hdr) + 1:], len(hdr)
            if body and any("3개월" in c for c in body[0]):  # 형식 E: '당반기|전반기' 아래 '3개월|누적' -> 당기 3개월 열
                body, width, ci = body[1:], 1 + 2 * (len(hdr) - 1), 1 + 2 * (ci - 1)
            raw = [(r[0], _num(r[ci])) for r in body
                   if len(r) == width and r[0] and _num(r[ci]) is not None]
            break
        if mode is None and len(rows) <= 3 and CURRENT.search(text) and not PRIOR.search(text):
            mode = "B"
            continue
        if mode == "B":
            if len(rows) <= 3 and PRIOR.search(text):
                break
            ncols = 2 if any("누적" in c for r in rows for c in r) else 1  # 형식 C: 3개월|누적
            skip = 0
            for tr in trs:
                cs = _cells(tr)
                r = [c.get_text(" ", strip=True) for c in cs]
                if skip:
                    skip -= 1
                elif len(r) == ncols + 2 and re.sub(r"\s", "", r[0]) in ("성격별비용", "성격별비용합계", "비용의성격별분류") and _num(r[-1]) is not None:
                    raw.append((r[1], _num(r[2])))  # 첫 열이 '성격별 비용' 묶음 칸(세로 병합)인 표(지엔씨에너지 2025): 나머지 행은 그대로 읽는다
                elif len(r) > ncols + 1:  # 세부항목 묶음 시작 행
                    skip = int(cs[0].get("rowspan", 1) or 1) - 1
                elif len(r) == ncols + 1 and r[0] and _num(r[1]) is not None:
                    raw.append((r[0], _num(r[1])))  # 첫 숫자 열 = 당기(또는 3개월)
            if raw:
                break
    raw = [(re.sub(r"\s+", " ", k).strip(), v) for k, v in raw if not SKIP_LABEL.match(k.replace(" ", ""))]
    # '재고자산의 변동' 아래 제품ㆍ상품ㆍ기타재고자산 세부 행이 같은 열에 이어지는 표 (지앤비에스 에코) -> 세부 행은 뺀다
    inv_child = re.compile(r"^(제품|재공품|반제품|상품|원재료|저장품|기타재고자산|미착품)$")
    out, i = [], 0
    while i < len(raw):
        out.append(raw[i])
        j = i + 1
        while j < len(raw) and inv_child.match(raw[j][0].replace(" ", "")):
            j += 1
        if "재고" in raw[i][0] and j - i > 1 and abs(sum(v for _, v in raw[i + 1:j]) - raw[i][1]) <= max(abs(raw[i][1]) * 0.005, 2):
            i = j
        else:
            i += 1
    raw = out
    if len(raw) > 2 and raw[-1][1] and abs(raw[-1][1] - sum(v for _, v in raw[:-1])) <= abs(raw[-1][1]) * 0.005:
        raw = raw[:-1]  # 마지막 행이 앞 항목들의 합계 (이름이 제각각: '성격별 비용', '영업비용 합계' ...)
    raw = [(k, v) for k, v in raw if k]
    if len(raw) < 2:  # 한 줄뿐이면 합계만 읽은 것 (LG이노텍) -> 내역이 아니다
        return None
    # 비용을 음수(괄호)로 표시하는 형식이면 부호를 뒤집어 비용=양수로 맞춘다 (재고변동 등은 부호 유지)
    negative_style = sum(1 for _, v in raw if v < 0) > len(raw) / 2
    return [(k, (-v if negative_style else v) * unit) for k, v in raw]


def _num_cell(c: str):
    """숫자만 있는 칸이면 값, 아니면 None ('감가상각비 (주석 12)' 같은 이름은 숫자가 아니다)."""
    return _num(c) if re.fullmatch(r"[(\-△]?\s*\d[\d,\s]*\)?", c) else None


def cash_note_depreciation(doc: str, basis: str):
    """영업활동 현금흐름 조정 내역 주석의 감가상각비+무형자산상각비(원, 분기보고서는 연초 누적). 못 찾으면 None."""
    a, b = _note_section(doc, basis)
    if a is None:
        return None
    unit_pat = r"단위\s*[:：]?\s*(백만원|천원|원)"
    text = lambda html: re.sub(r"<[^>]+>", " ", html)
    for tm in re.finditer(r"<TABLE.*?</TABLE>", doc[a:b], re.S):
        if "상각" not in tm.group():
            continue
        rows = [[_clean(c.get_text(" ", strip=True)) for c in _cells(tr)]
                for tr in BeautifulSoup(tm.group(), "html.parser").find_all("tr")]
        rows = [r for r in rows if r]
        labels = [re.sub(r"\s", "", next((c for c in reversed(r) if c not in ("", "-") and _num_cell(c) is None), "")) for r in rows]
        before = text(doc[max(a, a + tm.start() - 3000):a + tm.start()])
        if not any(is_depreciation(x) for x in labels) \
                or not any(re.match(r"\(?(법인세비용|이자비용|금융비용|금융원가)", x) for x in labels) \
                or not re.search(r"현금", before[-600:] + tm.group()):
            continue
        # 부문정보ㆍ관계기업 요약(매출ㆍ자산 행이 있음), 이연법인세 증감, 회계추정 변경 표에도 감가상각비가 있다
        if any(re.match(r"(총?매출(액|총이익|원가)?$|수익$|영업이익|영업수익|(총|유동|비유동)?자산(총계)?$|부문)", x) for x in labels) \
                or any(re.search(r"기\s*초|일시적|변경\s*[전후]", c) for r in rows[:3] for c in r):
            continue
        hdr = next((r for r in rows[:3] if any(CURRENT.search(c) for c in r) and any(PRIOR.search(c) for c in r)), [])
        order = [bool(CURRENT.search(c)) for c in hdr if CURRENT.search(c) or PRIOR.search(c)] or [True]
        total = 0
        for r, label in zip(rows, labels):
            if not is_depreciation(label):
                continue
            cells = r[max((k for k, c in enumerate(r) if c not in ("", "-") and _num_cell(c) is None), default=-1) + 1:]
            size = len(cells) // len(order) or 1  # 기간마다 '세부 | 소계' 두 칸인 표가 있다 (알멕)
            at = order.index(True) * size
            total += next((abs(_num_cell(c)) for c in cells[at:at + size] if _num_cell(c)), 0)
        if total:
            units = re.findall(unit_pat, before + text(tm.group()[:3000])) or re.findall(unit_pat, text(doc[a:a + tm.start()]))
            return total * {"백만원": 1_000_000, "천원": 1000, "원": 1}[units[-1] if units else "원"]
    return None


def note_interest_expense(doc: str, basis: str) -> list:
    """금융상품 범주별 순손익 주석의 이자비용(금융부채 + 리스부채), 연초 누적 -> [당기, 전기] 원. 못 찾은 것은 빠진다.
    당기 표가 전기 표보다 먼저 나온다. 3개월 값은 읽지 않는다(표마다 열이 달라 누적끼리 빼는 쪽이 안전)."""
    a, b = _note_section(doc, basis)
    out = []
    if a is None:
        return out
    unit_pat = r"단위\s*[:：]?\s*(백만원|천원|원)"
    text = lambda html: re.sub(r"<[^>]+>", " ", html)
    for tm in re.finditer(r"<TABLE.*?</TABLE>", doc[a:b], re.S):
        flat = re.sub(r"\s", "", text(tm.group()))
        if "이자비용" not in flat or not re.search(r"상각후원가[^|]{0,12}금융부채", flat):
            continue
        found, by_quarter = [], "누적" in flat or "3개월" in flat
        for tr in BeautifulSoup(tm.group(), "html.parser").find_all("tr"):
            cells = [_clean(c.get_text(" ", strip=True)) for c in _cells(tr)]
            at = max((k for k, c in enumerate(cells) if c not in ("", "-") and _num_cell(c) is None), default=-1)
            label = re.sub(r"\s", "", cells[at]) if at >= 0 else ""
            values = [abs(_num_cell(c)) for c in cells[at + 1:] if _num_cell(c) is not None]
            # '상각후원가로 측정하는 금융부채의 이자비용', 또는 앞 칸에 '금융부채 | 이자비용'ㆍ'기타 | 이자비용'(리스)으로 나눠 적은 행
            if not re.search(r"(^|(금융부채|리스부채).*)이자비용$", label) or not values:
                continue
            if len(values) > 2:  # 범주별 칸: 금액이 하나뿐일 때만 ('0 | 0 | (10,943) | (10,943)')
                values = list({v for v in values if v})
                if len(values) != 1:
                    continue
            found.append((values[-1], None) if by_quarter or len(values) == 1 else tuple(values))  # 누적 / 당기 | 전기
        if not found:
            continue
        before = text(doc[max(a, a + tm.start() - 3000):a + tm.start()])
        units = re.findall(unit_pat, before + text(tm.group()[:3000])) or re.findall(unit_pat, text(doc[a:a + tm.start()]))
        scale = {"백만원": 1_000_000, "천원": 1000, "원": 1}[units[-1] if units else "원"]
        for i in (0, 1):
            col = [v[i] for v in found if v[i] is not None]
            if col:  # '금융비용 합계 | 이자비용' 행과 구성 행이 같이 있으면 합계만 (삼성전자)
                top = max(col)
                out.append((top if len(col) > 2 and abs(sum(col) - 2 * top) <= 2 else sum(col)) * scale)
        if len(out) >= 2:
            break
    return out[:2]


def use_note_interest(figs: dict, ytd9: dict, notes: dict) -> list:
    """손익계산서에 이자비용이 없고 현금 이자지급액의 분기 차이가 음수인 회사(에스디바이오센서 3Q26)는 주석의 이자비용을 쓴다.
    기준이 섞이지 않게 2025년~ 모든 열(4분기 포함)에 쓸 수 있는 값이 있을 때만 한꺼번에 바꾼다. 바꾼 열을 돌려준다."""
    quarters = [k for k in figs if not isinstance(k, int)]
    annuals = [k for k in figs if isinstance(k, int)]
    recent = quarters + [k for k in annuals if k >= PAST_QUARTER_FROM]
    in_year = lambda y, n=3: [q for q in (f"{i}Q{y % 100:02d}" for i in range(1, n + 1)) if q in figs]
    fourth = lambda y: interest_cost(figs[y]) - sum(interest_cost(figs[q]) for q in in_year(y))
    if any(figs[k].get("interest_expense") for k in recent) or not (
            any(interest_cost(figs[q]) < 0 for q in quarters) or any(len(in_year(y)) == 3 and fourth(y) < 0 for y in annuals)):
        return []
    # 금융비용은 분기로 나누면 다른 항목이 줄어 이자보다 작아질 수 있어 연초 누적끼리 견준다
    new = {y: notes[y] for y in annuals if notes.get(y) and 0 < notes[y] <= abs(figs[y].get("fin_cost") or 0)}
    for q in quarters:
        same = in_year(2000 + int(q[2:]), int(q[0]))
        before = notes.get(same[-2]) if len(same) > 1 else 0
        fin = sum(abs(figs[k].get("fin_cost") or 0) for k in same)
        if len(same) == int(q[0]) and notes.get(q) and before is not None and before < notes[q] <= fin:
            new[q] = notes[q] - before
    if not set(recent) <= set(new) or any(notes[y] <= notes[in_year(y)[-1]] for y in annuals if len(in_year(y)) == 3):
        return []
    for k, v in new.items():  # 2024년 이전 연간도 주석 값이 있으면 같이 바꾼다
        figs[k]["interest_expense"] = v
        if k in ytd9:
            ytd9[k]["interest_expense"] = notes[k]
    return list(new)


# ---------------------------------------------------------------- 부문별 매출 (사업의 내용 > 매출 및 수주상황)

FOOTMARK = r"\s*(\(\s*(\*|주)?\s*\d*\s*\)|\*+)?"  # 이름 뒤 주석 표시: '수출(*)', '내수(*1)', '합계(주1)'
SPLIT_LABEL = re.compile(r"^(수\s*출|내\s*수|소\s*계|합\s*계|계|국\s*내|해\s*외)" + FOOTMARK + "$")
SPLIT_SALES = re.compile(r"^(국\s*내|해\s*외|내\s*수|수\s*출)\s*매\s*출(액)?" + FOOTMARK + "$")  # 씨젠ㆍ에스디바이오센서 '국내 매출'
TOTAL_LABEL = re.compile(r"^(소\s*계|합\s*계|계)$")
GENERIC_LABEL = re.compile(r"^(제\s*품|상\s*품|제\s*조|용\s*역|공\s*사|서비스|기\s*타|매\s*출|재\s*료|원\s*재\s*료"
                           r"|제\s*품?\s*(및|[ㆍ·/,])?\s*상\s*품\s*([ㆍ·/,및\s]|용\s*역|서비스|기\s*타|매\s*출|등)*)$")  # '제/상품', '제ㆍ상품,용역 및 기타매출'
ADJUST_LABEL = re.compile(r"조정|내부|중단|제거|상계|연결")  # 회사가 음수로 적는 행
PERIOD = re.compile(r"제\s*(\d+)\s*(?:\(\s*[당전]+\s*\)\s*)?기|(\d{4})\s*년")
# '회사명'ㆍ'사업장' 열(예: 아모텍 '㈜ 아모텍산동아모텍전자 유한공사...')은 부문이 아니다
COMPANY_LABEL = re.compile(r"㈜|\(주\)|주식회사|유한공사|유한회사|有限公司|Co\.|Inc\.|Ltd|LLC|GmbH|Corp", re.I)


def _clean(text: str) -> str:
    return re.sub(r"\s+", " ", text.replace("&cr;", " ").replace("&cr", " ")).strip()


def segment_key(name: str) -> str:
    return re.sub(r"\s|\(.*?\)", "", (name or "").lower())


def parse_segment_revenue(doc: str, target=None):
    """사업보고서 '매출 및 수주상황'(옛 보고서는 '매출에 관한 사항 > 매출실적') 표 ->
    ([(부문 또는 None, 품목, 당기 금액(원))], 표의 합계). 못 찾으면 None.
    표는 품목마다 수출/내수/합계(소계) 행이 있고, 테크윙처럼 '부문 > 품목' 2단계일 수 있다.
    target(같은 기간 매출액)을 주면 합이 맞는 첫 표를 고르고, 맞는 표가 없으면 첫 표를 돌려준다."""
    titles = [(m.start(), m.group(1).strip()) for m in re.finditer(r"<TITLE[^>]*>([^<]*)</TITLE>", doc)]
    k = next((i for i, (_, t) in enumerate(titles) if re.match(r"\d+\.\s*매출", t)), None)
    if k is not None:
        a, b = titles[k][0], titles[k + 1][0] if k + 1 < len(titles) else len(doc)
    else:
        k = next((i for i, (_, t) in enumerate(titles) if "사업의 내용" in t), None)
        if k is None:
            return None
        a0, b = titles[k][0], titles[k + 1][0] if k + 1 < len(titles) else len(doc)
        m = re.search(r"매출에\s*관한\s*사항|매출\s*실적", doc[a0:b])
        if not m:
            return None
        a = a0 + m.start()
    section = doc[a:b]
    first = summary = None
    for tm in re.finditer(r"<TABLE", section):
        t_end = section.find("</TABLE>", tm.start())
        table = BeautifulSoup(section[tm.start():t_end + 8], "html.parser")
        trs = table.find_all("tr")
        # 금액 옆에 달러를 같이 적은 칸('2,542 ($1,679)', 엑시콘)은 원화만 남긴다
        rows = [[re.sub(r"(?<=\d)\s*\(\s*(US)?\$[^)]*\)", "", _clean(c.get_text(" ", strip=True))) for c in _cells(tr)] for tr in trs]
        spans = [[int(c.get("rowspan")) if str(c.get("rowspan") or "").isdigit() else 1 for c in _cells(tr)] for tr in trs]
        header = next((r for r in rows if sum(bool(PERIOD.search(c)) for c in r) >= 2), None)
        if not header or not any(r and TOTAL_LABEL.match(r[0].replace(" ", "")) or (r and r[0].replace(" ", "") == "합계")
                                 for r in rows):
            continue
        units = re.findall(r"단위\s*[:：]\s*([^)\s,]+)", re.sub(r"<[^>]+>", " ", section[:tm.start()]))
        unit = {"억원": 100_000_000, "백만원": 1_000_000, "천원": 1000, "원": 1}.get(units[-1] if units else "백만원", 1_000_000)
        has_company_col = any(re.sub(r"\s", "", c) in ("회사명", "사업장", "법인명", "법인", "회사") for r in rows[:rows.index(header) + 1] for c in r)
        periods = [m for m in (PERIOD.search(c) for c in header) if m]
        n_periods = len(periods)
        # 옛 연도가 왼쪽인 표(티엘비ㆍ제이엘케이)는 마지막 기간이 당기다
        ascending = any(periods[0][g] and periods[-1][g] and int(periods[0][g]) < int(periods[-1][g]) for g in (1, 2))
        items, current_seg, item, total, last_total = [], None, None, None, None
        seg_until = total_until = -1  # 부문 칸ㆍ합계 칸이 세로로 걸친 마지막 행
        # '수량|금액' 보조 헤더가 있는 표 (지앤비에스 에코 2021~2022): 수량 열을 건너뛰고 금액 열을 읽는다
        sub_hdr = rows[rows.index(header) + 1] if rows.index(header) + 1 < len(rows) else []
        amt_off = 1 if sub_hdr and re.sub(r"\s", "", sub_hdr[0]) == "수량" and "금액" in [re.sub(r"\s", "", c) for c in sub_hdr[:2]] else 0
        # '3개월 | 누적' 보조 헤더가 있으면 누적 열을 읽는다 (바디텍메드)
        sub_names = [re.sub(r"\s", "", c) for c in sub_hdr]
        if "누적" in sub_names and all(re.fullmatch(r"3개월|누적|", c) for c in sub_names):
            amt_off = sub_names.index("누적")

        def cell_of(r, base):
            """당기 금액 칸. base = 첫 금액 칸."""
            if ascending:
                n = len(r) - base
                base += (n_periods - 1) * (n // n_periods) if n % n_periods == 0 else n - max(n // n_periods, 1)
            return r[base + amt_off] if base + amt_off < len(r) else ""

        for ri, r in list(enumerate(rows))[rows.index(header) + 1:]:
            if not r or all(re.fullmatch(r"수\s*량|금\s*액|비\s*[율중]|3\s*개월|누\s*적|\(?제\s*\d+\s*기\)?|\(?\d{4}년\)?|\(연결기준\)|", c) for c in r):
                continue  # 금액/비율, (제N기) 같은 보조 헤더 행
            # 숫자 칸: 숫자·쉼표·괄호·부호만 ('V2X 솔루션' 같은 품목명 속 숫자는 제외)
            first_num = next((j for j, c in enumerate(r) if re.fullmatch(r"[(\-△]?\s*[\d,.]+\s*\)?\s*%?", c)), len(r))
            splits = [j for j in range(first_num) if SPLIT_LABEL.match(r[j]) or (SPLIT_SALES.match(r[j]) and (j or item))]
            if splits:
                i = splits[-1]
                base = i + 1
                if first_num < len(r) and base < first_num and r[base] not in ("-", ""):
                    base = first_num  # '수 출 | 테스터 및 BOARD 외 | 59,326' : 용도 칸이 사이에 낀 행 (네오셈)
                labels, value_cell, sub = r[:i], cell_of(r, base), re.sub(FOOTMARK + "$", "", r[i].replace(" ", ""))
                while len(labels) > 1 and labels[-1] == "" and TOTAL_LABEL.match(labels[0]):
                    labels = labels[:-1]  # '합 계 |  | 수 출'
            elif r and re.sub(r"\s", "", r[0]) in ("소계", "합계", "총계", "계") and len(r) > 1:
                labels, value_cell, sub = r[:1], cell_of(r, 1), "합계"  # '총계 | - | - | (9,662)' : 당기 값이 '-'인 합계 행 (GST 3Q26)
            else:  # 수출/내수 구분이 없는 표: 첫 숫자 앞까지가 이름
                while first_num > 1 and r[first_num - 1] == "-" and len(r) - first_num < n_periods:
                    first_num -= 1  # 당기 값이 '-'인 행 (예: '제품 | 증착시스템 | - | 5,425 | ...')
                labels, value_cell, sub = r[:first_num], cell_of(r, first_num) if first_num < len(r) else "", "합계"
            value = 0 if value_cell == "-" else _num(value_cell)
            if labels:
                name = labels[-1]
                seg_labels = [x for x in labels[:-1] if not GENERIC_LABEL.match(x) and not (has_company_col and COMPANY_LABEL.search(x)) and x not in ("-", "〃", "″")]
                flat = re.sub(FOOTMARK + "$", "", name.replace(" ", ""))
                if ri > seg_until and not seg_labels:
                    current_seg = None  # 앞 부문의 세로 칸이 끝난 뒤에 나온 행 (메디아나 '기타 | 혈관용 카테터')
                if flat in ("합계", "총계", "계"):
                    item = "TOTAL"
                elif ri <= total_until or any(re.fullmatch(r"합계|총계", x.replace(" ", "")) for x in labels[:-1]):
                    # '합계 | EV Components | ...' : 합계를 품목별로 다시 나눈 행 (알멕)
                    if ri > total_until:
                        total_until = ri + spans[ri][0] - 1
                    item, current_seg = "SUBTOTAL", None
                elif flat == "소계" or flat.endswith("합계") or (flat.endswith("소계") and not seg_labels):
                    # '제품 합계' (GST), '제품소계' (메디아나). '2차전지 | 제품 및 상품 등 소 계'는 그 부문의 유일한 품목 (디아이)
                    item, current_seg = "SUBTOTAL", None
                else:
                    if seg_labels:
                        current_seg = seg_labels[-1]
                        j = max(j for j, x in enumerate(labels[:-1]) if x == current_seg)
                        seg_until = ri + spans[ri][j] - 1
                    elif name == "-" and any(x != "-" for x in labels[:-1]):
                        current_seg = None  # '상품 | - | 수출' : 일반어 매출유형만 있는 행 -> 앞 부문에 붙이지 않고 '상품' 그대로 (GST)
                    if name == "-":  # 부문만 있고 품목명이 없음
                        name, seg = current_seg or next((x for x in reversed(labels[:-1]) if x != "-"), None), None
                    else:
                        seg = current_seg
                    item = [seg, name, None, 0, False]  # [부문, 품목, 소계 값, 수출+내수 합, 수출/내수 행 있음]
                    items.append(item)
            if value is None:
                continue
            if re.fullmatch(r"합계|총계|계", r[0].replace(" ", "")):
                last_total = value * unit
            if isinstance(item, list) and item[2] is None and item[4] and len(items) > 1 and not labels and TOTAL_LABEL.match(sub) \
                    and abs(value * unit - item[3]) > 2 * unit and abs(sum(x[3] if x[2] is None else x[2] for x in items) - value * unit) <= 2 * unit:
                item = "TOTAL"  # '선박 | 수출', '기타 | 내수'처럼 품목마다 한 줄뿐인 표의 마지막 합계 행 (대한조선)
            if item == "TOTAL" and TOTAL_LABEL.match(sub):
                total = value * unit
            elif isinstance(item, list) and item[2] is None and (TOTAL_LABEL.match(sub) or not splits):
                item[2] = value * unit
            elif isinstance(item, list) and item[2] is None:
                item[3] += value * unit; item[4] = True  # 소계 행 없이 수출만/내수만 있는 품목 (아모텍 '상품')
        total = last_total if total is None else total  # 수출/내수 없이 '합 계 | 금액'만 있는 마지막 행 (OCI홀딩스)
        near = lambda xs, ref: bool(xs and ref) and abs(sum(v for *_, v in xs) - ref) <= abs(ref) * 0.005

        def merged(pick):
            out = {}
            for seg, name, v, split_sum, has_split in items:
                v = pick(v, split_sum if has_split else None)
                if v is not None:
                    out[(seg, name)] = out.get((seg, name), 0) + v
            return [(seg, name, v) for (seg, name), v in out.items()]

        def without_subtotals(xs):
            """바로 앞 품목 2개 이상의 합과 같은 행은 소계다 (네오셈 '테스터 | 계')."""
            out = []
            for x in xs:
                acc, sums = 0, set()
                for n, (*_, v) in enumerate(reversed(out), 1):
                    acc += v
                    if n > 1:
                        sums.add(acc)
                if x[2] and any(abs(x[2] - t) <= 2 * unit for t in sums):
                    continue
                out.append(x)
            return out

        old = [(seg, name, v) for seg, name, v, *_ in items if v is not None]
        # 소계 없이 수출만/내수만 있는 행까지 넣고, 같은 부문ㆍ품목이 매출유형(제품/상품/용역...)별로 여러 줄이면
        # 합친 것(아모텍), 소계 칸이 잘못 적혀 수출+내수로 대신한 것(마이크로투나노), 소계 행을 뺀 것(네오셈)
        # -> 앞에서부터 표의 합계나 매출액과 맞는 것을 쓴다
        options = [old, merged(lambda v, s: s if v is None else v), merged(lambda v, s: v if s is None else s), without_subtotals(old)]
        out = next((x for ref in (total, target) for x in options if near(x, ref)), old)
        if not out:
            continue
        ties = target and abs(sum(v for *_, v in out) - target) <= abs(target) * 0.02
        if re.search(r"영업\s*(이익|손익)", " ".join(header + sub_hdr)):
            summary = summary or (out, total)  # 매출ㆍ영업이익 요약표 (ISC): 매출실적 표가 없을 때만
            continue
        if first is None:
            if ties or not target:
                return out, total
            first = (out, total)
        elif ties and len(out) > 1 and re.search(r"품\s*목|유\s*형|부\s*문|제\s*품|구\s*분", " ".join(header)) \
                and not re.search(r"판매|경로|거래처|고객|지역|국가", " ".join(header + [c for r in rows for c in r[:1]])):
            return out, total  # 첫 표는 매출액과 다르고 이 표는 맞는다
    return first or summary


def segments_usable(rows: list, total, revenue) -> bool:
    """읽은 부문 표를 믿을 수 있나: 합이 매출액이나 (별도 기준 등으로 매출액과 다르면) 표 자체의 합계와 2% 안에서 맞아야 한다.
    표의 합계와만 맞을 때는 매출액의 0.5~1.5배여야 한다 (지주회사 별도 표, 수량 표 제외)."""
    s = sum(v for *_, v in rows)
    near = lambda ref: bool(ref) and abs(s - ref) <= abs(ref) * 0.02
    return near(revenue) or (near(total) and (not revenue or 0.5 <= s / revenue <= 1.5))


def subtract_natures(cum: list, prev: list) -> list:
    """누적 성격별 비용 - 직전 분기 누적. 분기마다 항목명이 조금씩 달라서('원재료 및 부재료의 사용' vs
    '원재료와 소모품의 사용액') 이름 -> 정규화한 이름 -> (항목 수가 같으면) 같은 순서 + 같은 고정/변동 분류 순으로 맞춘다."""
    norm = lambda k: re.sub(r"\s|\(.*?\)|[·ㆍ,]", "", k)
    # 더 느슨한 이름: 조사ㆍ접속어ㆍ꼬리말을 지운다 ('원재료와 소모품의 사용액' == '원재료 및 소모품 사용')
    loose = lambda k: re.sub(r"(및|와|과|의|사용액|사용|비용|감소|증가|변동|비)", "", norm(k))
    exact, by_norm = dict(prev), {norm(k): v for k, v in prev}
    by_loose = {}
    for k, v in prev:
        by_loose.setdefault(loose(k), []).append(v)
    out = []
    for i, (k, v) in enumerate(cum):
        if k in exact:
            base = exact[k]
        elif norm(k) in by_norm:
            base = by_norm[norm(k)]
        elif len(by_loose.get(loose(k), [])) == 1:
            base = by_loose[loose(k)][0]
        elif len(prev) == len(cum) and classify(prev[i][0]) == classify(k):
            base = prev[i][1]
        else:
            base = 0
        out.append((k, v - base))
    return out


def quarter_difference(cum: list, prev: list):
    """누적 부문 매출 - 직전 분기 누적. 이름이 분기마다 바뀌면 느슨하게 맞춰 보고, 그래도 품목이 안 맞으면 부문 단위로만 뺀다.
    직전 분기 금액을 다 빼지 못했거나 큰 음수가 나오면 잘못 맞춘 것이라 None (틀린 값 대신 빈칸)."""
    def merge(items):  # 같은 이름이 여러 줄이면(제품ㆍ상품 아래 같은 품목) 합친다
        out = {}
        for a, b, v in items:
            k = (segment_key(a or ""), segment_key(b))
            out[k] = (a, b, v + (out[k][2] if k in out else 0))
        return list(out.values())

    want = sum(v for *_, v in cum) - sum(v for *_, v in prev)

    def ok(out):
        if abs(sum(v for *_, v in out) - want) > max(abs(sum(v for *_, v in cum)) * 0.002, 1):
            return False
        reported = {(a, b): v for a, b, v in merge(cum)}
        return all(v >= -abs(want) * 0.01 or ADJUST_LABEL.search(f"{a} {b}") or reported.get((a, b), 0) < 0 for a, b, v in out)

    def attempt(cum, prev, loose):
        cum, left = merge(cum), merge(prev)
        base = [None] * len(cum)
        names = [lambda a, b: (segment_key(a or ""), segment_key(b))]
        if loose:
            names += [lambda a, b: segment_key(b)]
        names += [lambda a, b: segment_key(a or b)]  # 품목이 하나뿐인 부문 ('OLED/LCD 평가장비' -> '... 광 평가시스템')
        for f in names:
            used = []
            for i, (a, b, _) in enumerate(cum):
                hit = [p for p in left if f(*p[:2]) == f(a, b)]
                mates = [j for j, c in enumerate(cum) if base[j] is None and f(*c[:2]) == f(a, b)]
                if base[i] is None and len(hit) == 1 and mates == [i]:
                    base[i] = hit[0][2]
                    left.remove(hit[0])
        if loose:  # 비슷한 이름, 남은 개수가 같으면 표의 순서
            pairs = sorted(((SequenceMatcher(None, segment_key((a or "") + b), segment_key((p[0] or "") + p[1])).ratio(), i, k)
                            for i, (a, b, _) in enumerate(cum) if base[i] is None for k, p in enumerate(left)), reverse=True)
            done = set()
            for ratio, i, k in pairs:
                if ratio >= 0.6 and base[i] is None and k not in done:
                    base[i] = left[k][2]
                    done.add(k)
            left = [p for k, p in enumerate(left) if k not in done]
            rest = [i for i in range(len(cum)) if base[i] is None]
            if left and len(left) == len(rest):
                for i, p in zip(rest, left):
                    base[i] = p[2]
                left = []
        out = [(a, b, v - (base[i] or 0)) for i, (a, b, v) in enumerate(cum)]
        # 직전 분기에 있던 품목이 이번 누적 표에서 사라지고 같은 부문의 '기타/~외' 품목에 합쳐진 경우
        # (유니셈 2Q26: 'VACUUM LINE' -> '유지보수료 외') -> 사라진 품목의 직전 누적을 그 품목에서 뺀다
        for a, _, v in left:
            j = next((j for j, (a2, b2, _) in enumerate(out)
                      if a and a2 and segment_key(a2) == segment_key(a) and re.search(r"기\s*타|외$", b2)), None)
            if j is not None:
                out[j] = (out[j][0], out[j][1], out[j][2] - v)
        return out

    top = lambda items: [(None, a or b, v) for a, b, v in items]
    for args in ((cum, prev, False), (cum, prev, True), (top(cum), top(prev), False)):
        out = attempt(*args)
        if ok(out):
            return out
    return None


def merge_combined_items(segments: dict) -> None:
    """어떤 해에 'A 및 B'로 합쳐 공시된 품목이 있고 다른 해에는 A, B가 따로 있으면(야스: 증착시스템 및 증착원),
    모든 해에서 A·B를 'A 및 B' 부문 아래 품목으로 묶어 한 줄로 이어지게 한다."""
    tops = {segment_key(n) for items in segments.values() for s, n, _ in items or [] if s is None}
    groups = {}
    for items in segments.values():
        for s, n, _ in items or []:
            parts = [segment_key(p) for p in re.split(r"\s*및\s*", n)]
            if s is None and len(parts) >= 2 and all(p in tops for p in parts):
                groups[segment_key(n)] = (re.sub(r"\s*및\s*", " 및 ", _clean(n)), set(parts))
    if not groups:
        return
    for y, items in segments.items():
        if not items:
            continue
        out = []
        for s, n, v in items:
            k = segment_key(n)
            hit = next(((label, k in parts) for gk, (label, parts) in groups.items() if s is None and (k == gk or k in parts)), None)
            out.append((hit[0], n if hit[1] else hit[0], v) if hit else (s, n, v))
        segments[y] = out


def merge_renamed_segments(segments: dict) -> None:
    """부문 이름만 바뀐 경우(LIG아큐버: '통신용 시험/계측기 및 SmallCell 솔루션' -> '...사업부문' -> '이동통신사업부문'):
    같은 해에 함께 나온 적이 없고 품목이 2개 이상(6자 이상 구체적인 품목명이면 1개) 겹치는 부문은 가장 최근 이름으로 합친다."""
    years = sorted(segments, key=lambda y: list(segments).index(y))
    seen, prods = {}, {}
    for i, y in enumerate(years):
        for s, n, _ in segments[y] or []:
            if s:
                sk = segment_key(s)
                seen.setdefault(sk, set()).add(y)
                prods.setdefault(sk, set()).add(_product_key(s, n))
    latest = {}
    for y in years:
        for s, _, _ in segments[y] or []:
            if s:
                latest[segment_key(s)] = s  # 가장 마지막 해의 표기

    def same_item(a, b):
        """구체적인 품목명 하나가 겹침. 부문 이름이 제품을 늘어놓은 것이면 이름도 비슷해야 한다
        (OCI홀딩스 '폴리실리콘,과산화수소 등'과 '태양광용 폴리실리콘 등'은 범위가 다르다)."""
        if not any(len(p) >= 6 and p != "__main__" for p in prods[a] & prods[b]):
            return False
        return "," not in a + b or SequenceMatcher(None, a, b).ratio() >= 0.6
    rename = {}
    keys = sorted(seen, key=lambda k: max(years.index(y) for y in seen[k]), reverse=True)  # 최근 부문 먼저
    for i, a in enumerate(keys):
        for b in keys[i + 1:]:
            target = rename.get(a, a)
            if b not in rename and not (seen[a] & seen[b]) and (
                    len(prods[a] & prods[b]) >= 2 or same_item(a, b)):  # 삼성전기 '모듈' -> '모듈솔루션'
                rename[b] = target
                seen[target] = seen[target] | seen[b]
    if not rename:
        return
    for y in years:
        if segments[y]:
            segments[y] = [(latest[rename[segment_key(s)]] if s and segment_key(s) in rename else s, n, v)
                           for s, n, v in segments[y]]


def _product_key(seg, name) -> str:
    """같은 품목이 해마다 이름만 바뀌는 경우를 한 줄로: 부문과 이름이 같은 대표 품목, 핸들러/Handler,
    '...솔루션' / '...제품군' 같은 꼬리말."""
    pk = re.sub(r"(제품군|솔루션)$", "", segment_key(name)) or segment_key(name)
    if seg and (pk == segment_key(seg) or re.search(r"핸들러|handler", pk, re.I)):
        return "__main__"
    return pk


def _other_names(names: set, shown: str) -> list:
    """띄어쓰기만 다른 표기는 빼고, 다른 연도에 쓰인 이름들."""
    squash = lambda x: re.sub(r"\s", "", x)
    return sorted({n for n in names if squash(n) != squash(shown)})


def segment_rows(years: list, segments: dict, source_note: str = "사업보고서 '매출 및 수주상황' 표 (수출+내수)") -> list:
    """부문별 매출 행: 부문(sub) 아래 품목(sub2). 한 해에 품목이 둘 이상인 부문만 품목 행을 펼친다."""
    order, names, products, aliases = [], {}, {}, {}
    for y in reversed(years):  # 최근 보고서의 순서·이름을 우선
        for seg, name, _ in segments.get(y) or []:
            sk = segment_key(seg) if seg else None
            top = sk or segment_key(name)
            if top not in order:
                order.append(top)
            label = _clean(seg or name)
            if len(top) <= 6 and re.fullmatch(r"[가-힣 ]+", label) and any(len(w) == 1 and w not in "및등외칩" for w in label.split()):
                label = label.replace(" ", "")  # '해 양플 랜 트', '엔 진 기 계'
            names.setdefault(top, top if len(top) <= 3 else label)  # '기 타' -> '기타'
            aliases.setdefault(top, set()).add(label)
            if sk:
                pk = _product_key(seg, name)
                products.setdefault(sk, [])
                if pk not in [p for p, _ in products[sk]]:
                    products[sk].append((pk, _clean(name)))
                aliases.setdefault((sk, pk), set()).add(_clean(name))

    def value(y, top, pk=None):
        if segments.get(y) is None:
            return None
        hit = [v for seg, name, v in segments[y]
               if (segment_key(seg) if seg else segment_key(name)) == top and (pk is None or _product_key(seg, name) == pk)]
        return sum(hit) if hit else None

    multi = {top for y in years for top in products
             if len({_product_key(seg, n) for seg, n, _ in segments.get(y) or [] if seg and segment_key(seg) == top}) > 1}
    rows = []
    for top in order:
        note = source_note
        other = _other_names(aliases[top], names[top])
        if other:
            note += " · 다른 연도 표기: " + ", ".join(other)
        if top not in multi and products.get(top):
            note += " · 품목: " + ", ".join(n for _, n in products[top])
        rows.append({"label": names[top], "values": [value(y, top) for y in years], "kind": "sub", "note": note, "tag": ""})
        if top in multi:
            for pk, pname in products[top]:
                other = _other_names(aliases[(top, pk)], pname)
                if pk == "__main__" and not other and segment_key(pname) == top:
                    continue  # 합쳐서만 공시된 해의 값: 부문 행에 이미 포함
                rows.append({"label": pname, "values": [value(y, top, pk) for y in years], "kind": "sub2",
                             "note": "다른 연도 표기: " + ", ".join(other) if other else "", "tag": ""})
    return rows


# 성격별 비용 -> 고정비/변동비 (위에서부터 먼저 맞는 규칙)
COST_RULES = [
    (r"변동|증감|증가|감소|재공품|원재료|부재료|소모품|상품|매입|^(제품|재품)", "원재료·재고변동", "변동비"),
    (r"외주", "외주비", "변동비"),
    (r"운반|운송|물류|수출", "운반·물류비", "변동비"),
    (r"판매수수료|판매보증|하자보수", "판매수수료·보증비", "변동비"),
    (r"종업원|급여|퇴직|복리", "종업원급여", "고정비"),
    (r"감가상각|상각", "감가상각비", "고정비"),
    (r"지급수수료|용역", "지급수수료", "고정비"),
    (r"임차|리스|보험|세금|공과|연구|개발", "임차·보험·세금 등", "고정비"),
    (r".", "기타비용", "고정비"),
]


def classify(label: str) -> tuple:
    for pattern, group, kind in COST_RULES:
        if re.search(pattern, label):
            return group, kind


# ---------------------------------------------------------------- 재무제표 계정 매핑

def _norm(name: str) -> str:
    return re.sub(r"\s|\(.*?\)|[·ㆍ]", "", name)


class Statement:
    def __init__(self, rows: list):
        self.rows = rows

    @staticmethod
    def _amount(r) -> int:
        s = (r.get("thstrm_amount") or "").replace(",", "").strip()
        return int(s) if re.fullmatch(r"-?\d+", s) else 0

    def find(self, sj: tuple, ids: tuple = (), names: tuple = ()):
        """account_id 접미사(ifrs/ifrs-full/dart 접두어 무시) 또는 정규화한 계정명으로 첫 행을 찾는다."""
        for r in self.rows:
            if r["sj_div"] not in sj:
                continue
            aid = r["account_id"].split("_", 1)[-1]
            if aid in ids or _norm(r["account_nm"]) in names:
                return self._amount(r)
        return None

    def matching(self, sj: tuple, predicate) -> list:
        seen, out = set(), []
        for r in self.rows:
            n = _norm(r["account_nm"])
            if r["sj_div"] in sj and n not in seen and predicate(n, r["account_id"]):
                seen.add(n)
                out.append((r["account_nm"].strip(), self._amount(r)))
        return out


IS = ("IS", "CIS")

# (묶음 이름, 부호 +1=자산/-1=부채, account_id 접미사, 정확히 일치하는 계정명, 이 접두어로 시작하는 계정명)
WC_GROUPS = [
    ("매출채권및기타채권", 1, ("TradeAndOtherCurrentReceivables", "ShortTermTradeReceivable", "CurrentTradeReceivables"),
     ("미수금",), "매출채권"),
    ("계약자산 (미청구공사)", 1, ("CurrentContractAssets", "ShortTermDueFromCustomersForContractWork"),
     ("계약자산", "미청구공사"), None),
    ("재고자산", 1, ("Inventories",), ("재고자산", "유동재고자산"), None),
    ("기타유동자산 (선급금 등)", 1, ("OtherCurrentAssets", "OtherCurrentNonfinancialAssets", "CurrentPrepayments"),
     ("기타유동자산", "선급금", "선급비용"), None),
    ("매입채무및기타채무", -1, ("TradeAndOtherCurrentPayables", "ShortTermTradePayables", "CurrentTradePayables"),
     ("미지급금", "미지급비용"), "매입채무"),
    ("계약부채 (초과청구공사·선수금)", -1, ("CurrentContractLiabilities", "ShortTermDueToCustomersForContractWork"),
     ("계약부채", "초과청구공사", "선수금"), None),
    ("기타유동부채", -1, ("OtherCurrentLiabilities", "OtherCurrentNonfinancialLiabilities"), ("기타유동부채",), None),
]

DEBT_GROUPS = ["단기차입금", "유동성장기차입금·사채", "사채 (전환·교환사채 포함)", "장기차입금", "리스부채"]


def debt_group(n: str, aid: str):
    """차입 계정을 성격별 묶음으로. 회사·연도마다 계정명이 제각각이라(예: '유동 차입금(사채 포함)',
    '비유동차입금의 유동성 대체 부분') 이름 패턴으로 묶는다. 차입 계정이 아니면 None."""
    if "리스부채" in n:
        return "리스부채"
    if not ("차입금" in n or "사채" in n) or re.search(r"할인|대여|파생", n):
        return None
    if "유동성" in n or "대체" in n or aid.endswith("CurrentPortionOfLongtermBorrowings"):
        return "유동성장기차입금·사채"
    if n.startswith(("장기", "비유동")):
        return "장기차입금"
    if "사채" in n and "차입금" not in n:
        return "사채 (전환·교환사채 포함)"
    return "단기차입금"


def year_figures(st: Statement) -> dict:
    v = {}
    v["revenue"] = st.find(IS, ("Revenue",), ("매출액", "수익", "영업수익", "매출", "매출수익"))
    v["cogs"] = st.find(IS, ("CostOfSales",), ("매출원가", "영업비용"))
    v["gross_profit"] = st.find(IS, ("GrossProfit",), ("매출총이익",))
    v["op_income"] = st.find(IS, ("OperatingIncomeLoss",), ("영업이익",))
    v["net_income_owner"] = st.find(IS, ("ProfitLossAttributableToOwnersOfParent",))
    v["net_income"] = st.find(IS, ("ProfitLoss",), ("당기순이익",))
    if v["net_income_owner"] is None:
        v["net_income_owner"] = v["net_income"]  # 비지배지분이 없는 별도재무제표
    elif v["net_income"] is None:  # 당기순이익 줄에 표준 계정이 없는 보고서 -> 지배 + 비지배
        v["net_income"] = v["net_income_owner"] + (st.find(IS, ("ProfitLossAttributableToNoncontrollingInterests",)) or 0)
    if v["gross_profit"] is None and v["revenue"] is not None and v["cogs"] is not None:
        v["gross_profit"] = v["revenue"] - v["cogs"]
    v["sga"] = st.find(IS, ("TotalSellingGeneralAdministrativeExpenses",), ("판매비와관리비",))
    if v["sga"] is None and v["gross_profit"] is not None and v["op_income"] is not None:
        v["sga"] = v["gross_profit"] - v["op_income"]
    # 매출원가 없이 영업비용 총액만 공시(안랩 2024~, 이글루ㆍ네이버ㆍ카카오): 매출 - 영업비용 = 영업이익이면 매출총이익을 알 수 없으므로 비운다.
    # 영업비용을 음수로 적거나(네이버 2017~2022), 판관비ㆍ매출총이익 계정으로 겹쳐 태깅한(카카오 2016~2022) 보고서도 여기서 걸린다
    if v["cogs"] and v["revenue"] is not None and v["op_income"] is not None \
            and abs(v["revenue"] - abs(v["cogs"]) - v["op_income"]) <= 2_000_000:
        v["cogs"], v["gross_profit"], v["sga"] = abs(v["cogs"]), None, 0
    pretax = st.find(IS, ("ProfitLossBeforeTax",), ("법인세비용차감전순이익",))
    tax = st.find(IS, ("IncomeTaxExpenseContinuingOperations",), ("법인세비용",))
    v["discontinued"] = st.find(IS, ("ProfitLossFromDiscontinuedOperations",), ("중단영업손익", "중단영업이익")) or 0
    if pretax is not None and v["net_income"] is not None:
        tax = pretax + v["discontinued"] - v["net_income"]  # 공시 부호가 뒤집힌 보고서가 있어 손익으로 역산
    rate = tax / pretax if pretax and tax is not None and pretax > 0 else None
    v["pretax"], v["tax"] = pretax, tax

    # 영업이익 -> 세전이익 -> 당기순이익 -> 지배주주순이익 브리지
    v["fin_income"] = st.find(IS, ("FinanceIncome",), ("금융수익",)) or 0
    v["fin_cost"] = st.find(IS, ("FinanceCosts",), ("금융비용", "금융원가")) or 0
    v["other_income"] = st.find(IS, ("OtherGains", "OtherIncome", "NonOperatingIncome"),
                                ("기타수익", "영업외수익", "기타영업외수익")) or 0
    v["other_expense"] = st.find(IS, ("OtherLosses", "OtherExpense", "OtherExpenses", "NonOperatingExpense"),
                                 ("기타비용", "영업외비용", "기타영업외비용")) or 0
    v["equity_method"] = sum(a for _, a in st.matching(IS, lambda n, aid: (
        aid.endswith(("ShareOfProfitLossOfAssociatesAndJointVenturesAccountedForUsingEquityMethod",
                      "OtherIncomeExpenseFromSubsidiariesJointlyControlledEntitiesAndAssociates"))
        or (re.search(r"관계기업|공동기업|지분법", n) and re.search(r"손익|이익|손실", n)))
        and not re.search(r"자본변동|포괄", n)))
    v["nci_income"] = st.find(IS, ("ProfitLossAttributableToNoncontrollingInterests",)) or 0
    v["tax_rate"] = rate if rate is not None and 0 <= rate <= 0.5 else DEFAULT_TAX_RATE
    v["tax_rate_is_default"] = not (rate is not None and 0 <= rate <= 0.5)

    # 현금흐름표 (세부 유출 항목은 양수로 공시되므로 절댓값 후 의미대로 부호를 붙인다)
    CF = ("CF",)
    v["cfo"] = st.find(CF, ("CashFlowsFromUsedInOperatingActivities",), ("영업활동현금흐름", "영업활동으로인한현금흐름"))
    ppe = st.find(CF, ("PurchaseOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities",), ("유형자산의취득", "유형자산취득"))
    intang = st.find(CF, ("PurchaseOfIntangibleAssetsClassifiedAsInvestingActivities",), ("무형자산의취득", "무형자산취득"))
    disp = st.find(CF, ("ProceedsFromSalesOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities",), ("유형자산의처분", "유형자산처분"))
    # 합계 줄 없이 자산 종류별로 나눠 적은 회사(인텍플러스ㆍ디티에스: '기계장치의 취득', '집기의 취득' ...) -> 항목을 더한다
    PPE_ITEMS = r"(토지|건물|구축물|기계장치|차량운반구|공기구|공구와기구|비품|집기|시설장치|건설중인자산|금형|기타유형자산|사용권자산|선박|항공기)"
    INT_ITEMS = r"(산업재산권|특허권|상표권|저작권|소프트웨어|개발비|회원권|기타무형자산|영업권|라이선스|건설중인무형자산)"

    def item_sum(items, verb):
        tot, hit = 0, False
        for r in st.rows:
            if r["sj_div"] != "CF":
                continue
            n = _norm(r["account_nm"])
            if re.search(items, n) and re.search(verb + r"(으로인한현금유출|으로인한현금유입)?$", n):
                tot += abs(Statement._amount(r)); hit = True
        return tot if hit else None
    if ppe is None:
        ppe = item_sum(PPE_ITEMS, "의?취득")
    if intang is None:
        intang = item_sum(INT_ITEMS, "의?취득")
    if disp is None:
        disp = item_sum(PPE_ITEMS, "의?처분")
    v["capex_ppe"], v["capex_intangible"], v["ppe_disposal"] = abs(ppe or 0), abs(intang or 0), abs(disp or 0)
    # 이자지급/수취가 어느 활동으로 분류됐는지는 account_id로 판단한다(...ClassifiedAsFinancing 등).
    # 표준 id가 없는 비표준 계정은 국내 대부분 기업의 관행대로 영업활동으로 본다.
    v["interest_paid_op"] = v["interest_paid_fin"] = v["interest_recv_op"] = v["interest_recv_inv"] = 0
    for r in st.rows:
        if r["sj_div"] != "CF":
            continue
        n, aid, amt = _norm(r["account_nm"]), r["account_id"], abs(Statement._amount(r))
        # 이름이 '영업활동으로 분류된 이자지급'처럼 바뀌어도(에스디바이오센서 2026) 표준 계정 id로 알아본다
        if re.match(r"이자(의)?(지급|납부)", n) or ("이자" in n and "_InterestPaidClassifiedAs" in aid):
            v["interest_paid_fin" if "Financing" in aid else "interest_paid_op"] += amt
        elif re.match(r"이자(의)?수취", n) or ("이자" in n and "_InterestReceivedClassifiedAs" in aid):
            v["interest_recv_inv" if "Investing" in aid else "interest_recv_op"] += amt

    # 감가상각비: 현금흐름표에 조정 항목을 펼쳐 적은 회사만 있다 (나머지는 build_kr이 주석에서 찾는다)
    v["dep_amort"] = sum(abs(a) for _, a in st.matching(CF, lambda n, _: is_depreciation(n) and re.search(
        r"상각비?(에대한)?(조정)?$", n))) or None
    v["interest_expense"] = st.find(IS, ("InterestExpense",), ("이자비용",))

    def debt_flow(n, aid):
        return ("차입" in n or "사채" in n) and "대여" not in n and "리스" not in n
    proceeds = repay = 0
    for name, amt in st.matching(CF, debt_flow):
        n = _norm(name)
        if "순증감" in n or "순증가" in n:
            proceeds += amt
        elif "상환" in n or "감소" in n:
            repay += abs(amt)
        else:
            proceeds += abs(amt)
    v["borrow_in"], v["borrow_out"] = proceeds, repay
    lease = st.matching(CF, lambda n, _: "리스" in n and "상환" in n)
    if not lease:  # '리스부채의 지급'ㆍ'리스부채의 감소'처럼 상환이라는 말이 없는 회사 (상환 행이 따로 있으면 겹치지 않게 그것만 쓴다)
        lease = st.matching(CF, lambda n, aid: "이자" not in n and (
            re.search(r"리스부채.*(지급|감소)", n) or re.search(r"PaymentsOf\w*LeaseLiabilities", aid)))
    v["lease_repay"] = sum(abs(a) for _, a in lease)

    # 재무상태표 (순현금)
    BS = ("BS",)
    v["cash"] = st.find(BS, ("CashAndCashEquivalents",), ("현금및현금성자산",)) or 0
    v["st_financial"] = st.matching(BS, lambda n, _: n in (
        "단기금융상품", "단기금융자산", "단기투자자산", "단기매매금융자산", "유동당기손익-공정가치측정금융자산"))
    debt, debt_src = {}, {}
    for r in st.rows:
        if r["sj_div"] != "BS":
            continue
        g = debt_group(_norm(r["account_nm"]), r["account_id"])
        if g and r["account_nm"].strip() not in debt_src.get(g, []):
            debt[g] = debt.get(g, 0) + Statement._amount(r)
            debt_src.setdefault(g, []).append(r["account_nm"].strip())
    v["debt"] = [(g, debt[g]) for g in DEBT_GROUPS if g in debt]
    v["debt_src"] = debt_src

    # 운전자본 (영업 관련 유동자산 − 유동부채). 옛 수주산업 계정(미청구공사/초과청구공사)도 같은 묶음으로 본다.
    v["wc"] = {group: sum(a for _, a in st.matching(BS, lambda n, aid, ids=ids, names=names, prefix=prefix: (
                   aid.split("_", 1)[-1] in ids or n in names or (prefix and n.startswith(prefix)))
                   and not n.startswith(("장기", "비유동"))))
               for group, _, ids, names, prefix in WC_GROUPS}
    return v


# ---------------------------------------------------------------- FCFF / FCFE 공통 (순이익에서 출발)

INTEREST_NOTE = "손익계산서 이자비용. 이자비용만 따로 공시하지 않으면(금융비용에 환차손 등이 섞임) 현금흐름표 이자지급액으로 대신함. 이자지급액의 분기 값이 음수면 금융상품 주석의 이자비용을 씀"
FCF_NOTES = [
    "FCFF = 당기순이익 + 이자비용×(1−t) + 감가상각비(무형자산상각 포함) − 유·무형자산 취득 − 운전자본 증가.",
    "FCFE = 당기순이익 + 감가상각비 − 유·무형자산 취득 − 운전자본 증가 + 차입 − 상환(리스부채 상환 포함).",
    "주식보상비용·이연법인세·평가손익 같은 다른 비현금 항목은 FCFF·FCFE에서 조정하지 않음. 감가상각비를 공시에서 못 찾은 기간은 비움.",
]


def interest_cost(f: dict):
    """이자비용: 손익계산서 값, 없으면 현금흐름표 이자지급액."""
    v = f.get("interest_expense")
    return abs(v) if v else (f.get("interest_paid_op") or 0) + (f.get("interest_paid_fin") or 0)


def is_depreciation(label: str) -> bool:
    """감가상각비ㆍ무형자산상각비 계정인가 (대손상각비, 사채할인차금상각 등은 아님)."""
    n = re.sub(r"\s", "", label)
    if "감가상각" in n:  # '감가상각, 대손상각 및 손상차손'처럼 한 줄로 합친 항목도 받는다
        return not re.search(r"누계|보조금", n)
    return "상각" in n and not re.search(
        r"대손|차금|사채|차입|이자|보조금|환입|상각후|누계|손실충당|채권", n)


def quarter_value(key: str, cum: dict, prev: dict):
    """연초 누적 -> 3개월 값. 감가상각비는 한쪽이라도 없으면 비운다(0으로 치면 누적값이 한 분기에 몰린다)."""
    if key == "dep_amort" and (cum.get(key) is None or prev.get(key) is None):
        return None
    return (cum.get(key) or 0) - (prev.get(key) or 0)


# ---------------------------------------------------------------- 지난 연도 분기 (1Q~4Q)
# 열 순서는 [2024, 2025, 1Q25, 2Q25, 3Q25, 4Q25, 1Q26 ...]: 연간 열 바로 뒤에 그 해 분기를 둔다.
# past = {"1Q25": "2025", ...} (지난 연도 분기 열 -> 그 연도 열)

FLOW_KEYS = ("revenue", "cogs", "gross_profit", "op_income", "net_income", "net_income_owner", "nci_income",
             "selling", "admin", "rnd", "sga", "sga_combined", "op_other_income", "op_other_expense", "pretax", "tax",
             "discontinued", "fin_income", "fin_cost", "other_income", "other_expense", "equity_method", "interest_expense")


PAST_QUARTER_NOTE = "4Q = 연간 − 3분기 누적 (4분기만 따로 공시하지 않음), 세율은 연간 기준."


def fourth_quarter(annual: dict, ytd: dict, cf_cum: dict) -> dict:
    """4분기 값 = 연간 - 3분기 누적 (4분기만 따로 공시하지 않으므로). 잔액은 연말 그대로, 세율은 연간 기준.
    한쪽에만 있는 항목은 비운다(0으로 치면 1년치가 한 분기에 몰린다)."""
    f = dict(annual)
    for k in FLOW_KEYS:
        if k in annual:
            a, b = annual[k], ytd.get(k)
            f[k] = a - b if a is not None and b is not None else None
    for k in CF_KEYS:
        f[k] = quarter_value(k, annual, cf_cum)
    # 지출ㆍ수입 총액은 음수가 될 수 없다 -> 연간과 분기 보고서의 계정이 다른 것이므로 틀린 값 대신 비운다
    wrong = {k for k in ("capex_ppe", "capex_intangible", "borrow_in", "borrow_out", "lease_repay", "dep_amort")
             if f[k] is not None and f[k] < -0.02 * abs(cf_cum.get(k) or 0)}
    if wrong & {"borrow_in", "borrow_out"}:
        wrong |= {"borrow_in", "borrow_out"}
    f.update(dict.fromkeys(wrong))
    # 연간 보고서는 합계만, 분기보고서는 세부만 공시하는 등 계정이 달라 빈 손익 보조 항목은 0으로 (차이는 '기타' 행에 잡힌다)
    for k in ("nci_income", "discontinued", "fin_income", "fin_cost", "other_income", "other_expense", "equity_method",
              "op_other_income", "op_other_expense"):
        if k in f and f[k] is None:
            f[k] = 0
    return f


def previous_columns(cols: list, quarters: tuple, past: dict) -> list:
    """열마다 증감을 비교할 직전 열의 위치. 연간은 직전 연간, 1Q는 직전 연간(전년 말), 나머지 분기는 직전 분기. 없으면 None."""
    out, last_annual, last = [], None, None
    for i, c in enumerate(cols):
        if c in past:
            first = i == 0 or past.get(cols[i - 1]) != past[c]
            parent = cols.index(past[c])
            before = next((j for j in range(parent - 1, -1, -1) if cols[j] not in quarters), None)
            out.append((before if c.startswith("1Q") else None) if first else i - 1)
        elif c in quarters:
            out.append(last)
            last = i
        else:
            out.append(last_annual)
            last_annual = last = i
    return out


# ---------------------------------------------------------------- 표 구성

def valuation_table(cols: list, figs: dict, quarters: tuple, price_unit: str = "원") -> dict:
    """재무지표 (연간만). 분기 열은 자리만 둔다."""
    def get(key):
        return [None if y in quarters else figs[y].get(key) for y in cols]

    def div(a, b, positive_denominator=True):
        return [x / y if x is not None and y and (y > 0 or not positive_denominator) else None for x, y in zip(a, b)]

    mcap, equity = get("prior_mcap"), get("prior_equity")
    ni, rev = get("net_income_owner"), get("revenue")
    prior_rev, prior_ni = get("prior_revenue"), get("prior_net_income_owner")
    dates = [figs[y].get("prior_close_date") for y in cols if y not in quarters and figs[y].get("prior_close_date")]

    def row(label, values, kind="item", note=""):
        return {"label": label, "values": values, "kind": kind, "note": note, "tag": ""}
    rows = [
        row(f"직전연도 말 주가 ({price_unit})", get("prior_close"), "price",
            "직전연도 마지막 거래일 종가 (무상증자·주식배당 수정 전 실제 가격). 예: " + ", ".join(dates[-3:])),
        row("직전연도 말 발행주식수 (주)", get("prior_shares"), "won", "보통주 발행주식총수, 자기주식 포함"),
        row("직전연도 말 시가총액", mcap, "total",
            "직전연도 마지막 거래일 종가(무상증자·주식배당 수정 전 실제 가격) × 보통주 발행주식총수(자기주식 포함). "
            "기준일 예: " + ", ".join(dates[-3:])),
        row("직전연도 말 지배주주자본", equity),
        row("지배주주 ROE", div(ni, equity), "ratio", "해당 연도 지배주주순이익 ÷ 직전연도 말 지배주주자본"),
        row("PBR", div(mcap, equity), "multiple", "직전연도 말 시가총액 ÷ 직전연도 말 지배주주자본"),
        row("PER", div(mcap, ni), "multiple", "직전연도 말 시가총액 ÷ 해당 연도 지배주주순이익 (적자면 표시 안 함)"),
        row("매출액 성장률", [r / p - 1 if r is not None and p else None for r, p in zip(rev, prior_rev)], "ratio"),
        row("지배주주순이익 성장률", [n / p - 1 if n is not None and p and p > 0 else None for n, p in zip(ni, prior_ni)],
            "ratio", "직전연도가 적자면 표시 안 함"),
    ]
    return {"title": "재무지표", "rows": rows, "annual_only": True}


def build_tables(years: list, figs: dict, natures: dict, quarters: tuple = (), segments: dict = None,
                 segment_note: str = None, past: dict = None) -> list:
    """대시보드가 그대로 그리는 표 목록. 행: {label, values[], kind}  kind: item|sub|total|ratio|note"""
    def row(label, values, kind="item", note="", tag=""):
        return {"label": label, "values": values, "kind": kind, "note": note, "tag": tag}

    def where(op_key, other_key, other_name):
        """이자 계정이 어느 현금흐름에 있는지 요약: '영업CF' / '재무CF' / 연도별로 섞이면 연도 표시."""
        op_years = [y for y in years if figs[y][op_key]]
        ot_years = [y for y in years if figs[y][other_key]]
        span = lambda ys: f"{ys[0]}" if len(ys) == 1 else f"{ys[0]}–{ys[-1]}"
        if op_years and ot_years:
            return f"영업CF {span(op_years)} · {other_name} {span(ot_years)}"
        if ot_years:
            return f"{other_name}에 있음"
        if op_years:
            return "영업CF에 있음"
        return "해당 없음"

    def col(key):
        return [figs[y].get(key) for y in years]

    def pct(a, b):
        return [x / y if x is not None and y else None for x, y in zip(a, b)]

    rev, gp, op, ni = col("revenue"), col("gross_profit"), col("op_income"), col("net_income_owner")
    income = [
        row("매출액", rev, "total"),
        *(segment_rows(years, segments, *([segment_note] if segment_note else [])) if segments and any(segments.values()) else []),
        row("매출총이익", gp),
        row("매출총이익률", pct(gp, rev), "ratio"),
        row("영업이익", op),
        row("영업이익률", pct(op, rev), "ratio"),
    ]
    # 영업이익 -> 지배주주순이익 브리지. 표준 계정으로 못 잡은 금액은 '기타'(세전이익과의 차이)로 맞춘다.
    known = ("fin_income", "fin_cost", "other_income", "other_expense", "equity_method")
    residual = [figs[y]["pretax"] - (figs[y]["op_income"] + figs[y]["fin_income"] - figs[y]["fin_cost"]
                                      + figs[y]["other_income"] - figs[y]["other_expense"] + figs[y]["equity_method"])
                if figs[y]["pretax"] is not None and figs[y]["op_income"] is not None else None for y in years]
    bridge = [
        ("(+) 금융수익", col("fin_income"), ""),
        ("(−) 금융비용", [-x for x in col("fin_cost")], ""),
        ("(+) 기타수익 (영업외수익)", col("other_income"), ""),
        ("(−) 기타비용 (영업외비용)", [-x for x in col("other_expense")], ""),
        ("(±) 지분법손익", col("equity_method"), "관계기업·공동기업 투자손익"),
        ("(±) 기타 영업외손익", residual, "세전이익과 위 항목 합계의 차이 (별도 표시된 기타 계정)"),
    ]
    for label, values, note in bridge:
        if any(v for v in values if v is not None):  # 10년 내내 0인 항목은 숨긴다
            income.append(row(label, values, "sub", note))
    income.append(row("법인세비용차감전순이익", col("pretax")))
    income.append(row("(−) 법인세비용", [-x if x is not None else None for x in col("tax")], "sub"))
    if any(col("discontinued")):
        income.append(row("(±) 중단영업손익", col("discontinued"), "sub"))
    income.append(row("당기순이익", col("net_income")))
    if any(col("nci_income")):
        income.append(row("(−) 비지배지분순이익", [-x for x in col("nci_income")], "sub"))
    income += [
        row("지배주주순이익", ni, "total"),
        row("순이익률", pct(ni, rev), "ratio"),
    ]

    # 비용의 성격별 분류 -> 그룹별 합산, 고정/변동
    groups = {}
    for y in years:
        for label, amount in natures.get(y) or []:
            group, kind = classify(label)
            g = groups.setdefault(group, {"kind": kind, "values": {}, "labels": set()})
            g["values"][y] = g["values"].get(y, 0) + amount
            g["labels"].add(label)
    nature = []
    for kind in ("변동비", "고정비"):
        members = [(name, g) for name, g in groups.items() if g["kind"] == kind]
        total = [sum(g["values"].get(y, 0) for _, g in members) if natures.get(y) else None for y in years]
        nature.append(row(kind, total, "total"))
        for name, g in members:
            nature.append(row(name, [g["values"].get(y) if natures.get(y) else None for y in years], "sub",
                              "공시 항목: " + ", ".join(sorted(g["labels"]))))
    var_total, fix_total = nature[0]["values"], next(r for r in nature if r["label"] == "고정비")["values"]
    nature_sum = [a + b if a is not None and b is not None else None for a, b in zip(var_total, fix_total)]
    reported = [c + s if c is not None and s is not None else None for c, s in zip(col("cogs"), col("sga"))]
    nature += [
        row("성격별 비용 합계", nature_sum, "total"),
        row("검증: 매출원가+판관비", reported, "check"),
        row("변동비율 (변동비/매출)", pct(var_total, rev), "ratio"),
        row("고정비/매출", pct(fix_total, rev), "ratio"),
    ]

    # 운전자본 증감: 아래 '운전자본' 표의 직전 열 대비 차이 (첫 열은 직전 기말 잔액을 따로 구한 경우만)
    def wc_net(wc):
        return sum(sign * wc[group] for group, sign, *_ in WC_GROUPS) if wc and any(wc.values()) else None

    wc_level = [None if figs[y].get("bs_missing") else wc_net(figs[y]["wc"]) for y in years]
    wc_prior = [wc_net(figs[y].get("prior_wc")) if i == 0 else wc_level[j] if j is not None else None
                for i, (y, j) in enumerate(zip(years, previous_columns(years, quarters, past or {})))]
    wc_change = [x - p if x is not None and p is not None else None for x, p in zip(wc_level, wc_prior)]

    # FCFF / FCFE: 순이익에서 출발 (2026-12-30~). 항목 하나라도 없으면 합계를 비운다
    neg = lambda xs: [-x if x is not None else None for x in xs]
    total = lambda *cols: [None if any(x is None for x in xs) else sum(xs) for xs in zip(*cols)]
    t, dep = col("tax_rate"), col("dep_amort")
    net_income = [a if a is not None else b for a, b in zip(col("net_income"), col("net_income_owner"))]
    interest = [interest_cost(figs[y]) for y in years]
    int_after = [i * (1 - r) for i, r in zip(interest, t)]
    capex_ppe, capex_int = col("capex_ppe"), col("capex_intangible")
    common = [
        row("(+) 감가상각비 (무형자산상각 포함)", dep, note="공시에서 못 찾은 기간은 비우고 FCFF·FCFE도 계산하지 않음"),
        row("(−) 유형자산 취득", neg(capex_ppe)),
        row("(−) 무형자산 취득", neg(capex_int)),
        row("(−) 운전자본 증가", neg(wc_change), note="'운전자본' 표의 직전 열 대비 증감 (줄었으면 더해짐)"),
    ]
    common_values = [r["values"] for r in common]
    ni_note = "비지배지분을 포함한 당기순이익 (다른 항목이 모두 연결 전체 기준이라 맞춤)"
    fcff_rows = [
        row("당기순이익", net_income, note=ni_note),
        row("(+) 이자비용 × (1 − t)", int_after),
        row("이자비용", interest, "sub", INTEREST_NOTE),
        row("유효법인세율 t", t, "ratio", "법인세비용 ÷ 세전이익 (적자 등으로 못 구하면 22%)"),
        *[dict(r) for r in common],
        row("FCFF", total(net_income, int_after, *common_values), "total"),
    ]
    b_in, b_out, lease = col("borrow_in"), col("borrow_out"), col("lease_repay")
    fcfe_rows = [
        row("당기순이익", net_income, note=ni_note),
        *[dict(r) for r in common],
        row("(+) 차입금 차입·사채 발행", b_in),
        row("(−) 차입금·사채 상환", neg(b_out)),
        row("(−) 리스부채 상환", neg(lease), note="순현금 표에서 리스부채를 차입금으로 보므로 상환에 포함"),
        row("FCFE", total(net_income, *common_values, b_in, neg(b_out), neg(lease)), "total"),
    ]

    def by_name(key):
        names = []
        for y in years:
            for n, _ in figs[y][key]:
                if n not in names:
                    names.append(n)
        rows = [(n, [dict(figs[y][key]).get(n, 0) for y in years]) for n in names]
        return [(n, v) for n, v in rows if any(v)]  # 10년 내내 0인 계정은 숨긴다

    cash = col("cash")
    st_items, debt_items = by_name("st_financial"), by_name("debt")
    cash_total = [c + sum(v[k] for _, v in st_items) for k, c in enumerate(cash)]
    debt_total = [sum(v[k] for _, v in debt_items) for k in range(len(years))]
    netcash_rows = [row("현금및현금성자산", cash)]
    netcash_rows += [row(n, v) for n, v in st_items]
    netcash_rows.append(row("현금성자산 합계", cash_total, "total"))
    for g, values in debt_items:
        src = []
        for y in years:
            src += [n for n in figs[y]["debt_src"].get(g, []) if n not in src]
        netcash_rows.append(row(g, values, note="공시 계정: " + ", ".join(src)))
    if not any(g == "리스부채" for g, _ in debt_items):
        netcash_rows.append(row("리스부채", [None] * len(years), note="재무상태표에 별도 표시되지 않음 (기타채무에 포함)"))
    netcash_rows.append(row("차입금 합계", debt_total, "total"))
    netcash_rows.append(row("순현금 (현금성자산 − 차입금)", [a - b for a, b in zip(cash_total, debt_total)], "total"))

    # 직전 분기 보고서가 없어 3개월 현금흐름을 못 구한 분기는 비운다
    for r in fcff_rows + fcfe_rows:
        r["values"] = [None if figs[y].get("cf_missing") else v for y, v in zip(years, r["values"])]

    # 운전자본 (기말 잔액 기준)
    wc_rows, assets, liabs = [], [0] * len(years), [0] * len(years)
    for sign in (1, -1):
        for group, g_sign, _, _, _ in WC_GROUPS:
            if g_sign != sign:
                continue
            values = [figs[y]["wc"][group] for y in years]
            if not any(values):
                continue
            note = ("옛 보고서는 미청구공사·초과청구공사를 기타유동자산·기타유동부채에 포함해 공시하기도 함 "
                    "(운전자본 합계는 동일)") if group.startswith("기타유동") else ""
            wc_rows.append(row(group, values, note=note))
            target = assets if sign == 1 else liabs
            for k, x in enumerate(values):
                target[k] += x
        wc_rows.append(row("영업자산 합계" if sign == 1 else "영업부채 합계", list(assets if sign == 1 else liabs), "total"))
    wc = [a - b for a, b in zip(assets, liabs)]
    wc_rows.append(row("운전자본 (영업자산 − 영업부채)", wc, "total"))
    wc_rows.append(row("운전자본 증감 (직전 열 대비)", wc_change, "sub",
                       "늘면 그만큼 현금이 묶임 (FCFF·FCFE에서 빼는 값)"))

    return [
        {"title": "손익", "rows": income},
        {"title": "비용의 성격별 분류 (고정비 / 변동비)", "rows": nature},
        {"title": "운전자본", "point_in_time": True, "rows": wc_rows},
        {"title": "순현금", "point_in_time": True, "rows": netcash_rows},
        {"title": "FCFF", "rows": fcff_rows},
        {"title": "FCFE", "rows": fcfe_rows},
    ]


# ---------------------------------------------------------------- 실행

CF_KEYS = ("cfo", "capex_ppe", "capex_intangible", "ppe_disposal", "interest_paid_op", "interest_paid_fin",
           "interest_recv_op", "interest_recv_inv", "borrow_in", "borrow_out", "lease_repay", "dep_amort")


class CumulativeStatement(Statement):
    """손익계산서의 연초 누적값(thstrm_add_amount)을 읽는다 (분기 유효세율용)."""
    @staticmethod
    def _amount(r) -> int:
        s = (r.get("thstrm_add_amount") or r.get("thstrm_amount") or "").replace(",", "").strip()
        return int(s) if re.fullmatch(r"-?\d+", s) else 0


def to_quarterly_cash_flow(figs: dict, q: str, st: Statement, prev_q):
    """분기보고서 현금흐름표는 연초부터 누적이므로 직전 분기 누적을 빼서 3개월 값으로 바꾼다.
    직전 분기 보고서가 없으면(1Q 제외) 3개월 값을 구할 수 없어 비운다.
    세율은 분기 하나만 보면 들쭉날쭉하므로(적자 분기 등) 연초 누적 손익으로 구한다."""
    cum = {k: figs[q][k] for k in CF_KEYS}
    if prev_q and not cum["lease_repay"] and (figs[prev_q].get("_cf_cum") or {}).get("lease_repay"):
        cum["lease_repay"] = None  # 누적 금액이 빈 보고서 (케이씨텍 2Q25) -> 0이 아니라 모르는 값
    figs[q]["_cf_cum"] = cum
    if q.startswith("1Q"):
        pass
    elif prev_q and "_cf_cum" in figs[prev_q]:
        for k in CF_KEYS:
            figs[q][k] = quarter_value(k, cum, figs[prev_q]["_cf_cum"])
        if cum["lease_repay"] is None or figs[prev_q]["_cf_cum"]["lease_repay"] is None:
            figs[q]["lease_repay"] = None
    else:
        figs[q]["cf_missing"] = True
    ytd = year_figures(CumulativeStatement(st.rows))
    figs[q]["tax_rate"], figs[q]["tax_rate_is_default"] = ytd["tax_rate"], ytd["tax_rate_is_default"]


class PriorStatement(Statement):
    """보고서의 전기(직전연도) 금액(frmtrm_amount)을 읽는다. 재작성된 비교 수치라 성장률이 같은 기준으로 계산된다."""
    @staticmethod
    def _amount(r) -> int:
        s = (r.get("frmtrm_amount") or "").replace(",", "").strip()
        return int(s) if re.fullmatch(r"-?\d+", s) else 0


class PriorQuarterStatement(Statement):
    """분기보고서 손익계산서의 전년 동기 3개월 금액(frmtrm_q_amount)을 읽는다."""
    @staticmethod
    def _amount(r) -> int:
        s = (r.get("frmtrm_q_amount") or "").replace(",", "").strip()
        return int(s) if re.fullmatch(r"-?\d+", s) else 0


def restate_quarters(year: int, figs: dict, ytd: dict, prior_quarter: dict) -> list:
    """앞 분기 손익이 나중에 재작성돼 1~3Q 합이 3분기 누적과 2% 넘게 다르면(동진쎄미켐ㆍ네패스 2025) 이듬해 분기보고서의
    전년 동기 금액으로 바꾼다. 바꿔서 누적에 맞을 때만 쓰고, 바꾼 분기 이름을 돌려준다.
    prior_quarter: {분기 이름: 이듬해 보고서로 읽은 year_figures}"""
    ks = [f"{n}Q{year % 100:02d}" for n in (1, 2, 3)]
    keys = ("revenue", "op_income", "net_income")

    def fits(columns):
        return all(ytd.get(n) is None or all(c.get(n) is not None for c in columns)
                   and abs(sum(c[n] for c in columns) - ytd[n]) <= abs(ytd[n]) * 0.02 for n in keys)
    if not all(k in figs and k in prior_quarter for k in ks) or fits([figs[k] for k in ks]) \
            or not fits([prior_quarter[k] for k in ks]):
        return []
    changed = [k for k in ks if any(figs[k].get(n) != prior_quarter[k].get(n) for n in keys)]
    for k in changed:
        figs[k].update({n: prior_quarter[k][n] for n in FLOW_KEYS if n in prior_quarter[k]})
    return changed


def owner_equity(st: Statement):
    return st.find(("BS",), ("EquityAttributableToOwnersOfParent",)) or st.find(("BS",), ("Equity",), ("자본총계",))


def owner_net_income(st: Statement):
    v = st.find(IS, ("ProfitLossAttributableToOwnersOfParent",))
    return v if v is not None else st.find(IS, ("ProfitLoss",), ("당기순이익",))


def shares_outstanding(key: str, corp_code: str, year: int, reprt_code: str = "11011"):
    """보고서 기준일의 보통주 발행주식총수 (DART 주식의 총수 현황). 기본은 사업보고서(연말)."""
    suffix = "" if reprt_code == "11011" else f"_{reprt_code}"
    path = _cache_path(f"shares_{corp_code}_{year}{suffix}.json")
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    else:
        data = dart_json(key, "stockTotqySttus.json", {"corp_code": corp_code, "bsns_year": str(year), "reprt_code": reprt_code})
        if data.get("status") == "000":  # 아직 공시 전(013)이면 캐시하지 않고 다음에 다시 조회
            with open(path, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False)
    for r in data.get("list", []):
        if re.match(r"보통주|의결권\s*있는", r.get("se") or ""):
            n = (r.get("istc_totqy") or "").replace(",", "")
            return int(n) if n.isdigit() else None
    return None


def daily_closes(key: str, corp_code: str, stock_code: str) -> dict:
    """{날짜: 실제 종가}. Yahoo 일별 종가는 무상증자·주식배당만큼 수정돼 있으므로
    그 이후 분할 비율을 곱해 당시 실제 체결가로 되돌린다."""
    info = dart_json(key, "company.json", {"corp_code": corp_code})
    suffix = {"Y": ".KS", "K": ".KQ"}.get(info.get("corp_cls"), ".KS")
    resp = requests.get(f"https://query1.finance.yahoo.com/v8/finance/chart/{stock_code}{suffix}",
                        params={"period1": int(datetime.datetime(datetime.date.today().year - YEARS - 2, 1, 1).timestamp()),
                                "period2": int(datetime.datetime.now().timestamp()), "interval": "1d", "events": "split"},
                        headers={"User-Agent": "Mozilla/5.0"}, timeout=30)
    resp.raise_for_status()
    res = resp.json()["chart"]["result"][0]
    splits = [(int(e["date"]), e["numerator"] / e["denominator"]) for e in (res.get("events", {}).get("splits") or {}).values()]
    closes = {}
    for ts, close in zip(res["timestamp"], res["indicators"]["quote"][0]["close"]):
        if close is None:
            continue
        factor = 1.0
        for split_ts, ratio in splits:
            if split_ts > ts:
                factor *= ratio
        d = datetime.datetime.utcfromtimestamp(ts + 9 * 3600).date()  # KST
        closes[d] = round(close * factor)
    return closes


def current_shares(key: str, corp_code: str, latest_annual_year: int):
    """가장 최근 보고서 기준 발행주식총수: 올해 3분기 -> 반기 -> 1분기 -> 최근 사업보고서 순으로 찾는다."""
    for code in ("11014", "11012", "11013"):
        n = shares_outstanding(key, corp_code, latest_annual_year + 1, code)
        if n:
            return n
    return shares_outstanding(key, corp_code, latest_annual_year)


# 매출 표 구조가 해마다 달라 부문별 매출을 제대로 못 읽는 회사 -> 부문 행을 만들지 않는다
NO_SEGMENTS = {"119850", "217190"}  # 지엔씨에너지, 제너셈(품목이 "반도체 후공정 장비" 하나뿐, 표는 옛 연도부터)
# '제품/용역' 같은 묶음 부문 아래로 품목이 해마다(3Q26엔 분기 중에도) 옮겨 다니는 회사 -> 부문 없이 품목만
FLAT_SEGMENTS = {"383310"}  # 에코프로에이치엔


def build_kr(key: str, company: dict) -> dict:
    corp_code = corp_code_of(key, company["code"])
    reports = annual_reports(key, corp_code)
    years = sorted(reports)
    # 올해 상장해 사업보고서가 아직 없으면(디티에스 등) 올해 분기보고서 열만으로 만든다
    base_year = years[-1] if years else datetime.date.today().year - 1
    # 최근 사업보고서 다음 해의 1~3분기 (분기 3개월 값)
    quarters = quarterly_reports(key, corp_code, base_year + 1)
    if not years and not quarters:
        # 해가 바뀌고 첫 사업보고서가 나오기 전(1~3월)에는 작년 분기보고서로 (마키나락스)
        base_year -= 1
        quarters = quarterly_reports(key, corp_code, base_year + 1)
    if not years and not quarters:
        raise RuntimeError("XBRL 연차보고서가 없습니다 (사업보고서ㆍ분기보고서 없음)")
    if not years:
        print(f"  사업보고서 없음(신규 상장) -> {base_year + 1}년 분기보고서 {len(quarters)}개로 작성")
    past, periods = {}, []  # past: 지난 연도 분기 열 -> 그 연도 열
    for y in years:
        periods.append((y, y, "11011", reports[y]))
        if y >= PAST_QUARTER_FROM:
            for q, code, rc in quarterly_reports(key, corp_code, y):
                periods.append((q, y, code, rc))
                past[q] = y
    periods += [(q, base_year + 1, code, rc) for q, code, rc in quarters]
    figs, natures, basis, sources, segments = {}, {}, {}, {}, {}
    prev_q, seg_cum, prev_q_seg, seg_off = None, {}, None, []
    dep_cum = None  # 분기 감가상각비의 연초 누적
    prior_quarter = {}  # 이듬해 분기보고서에 실린 전년 동기 손익 (재작성된 분기를 바로잡을 때 씀)
    note_int, note_prior = {}, {}  # 주석의 이자비용 (연초 누적): 그 기간 보고서 / 이듬해 보고서의 전기 표
    ytd9 = {}  # 3분기보고서의 연초 누적 손익 (4분기 = 연간 - 누적)
    nat_cum, exp_cum, prev_q_nat = {}, {}, None  # 분기 성격별 비용: 연초부터 누적값 / 누적 매출원가+판관비
    # 상장 전이라 재무제표가 없는 앞쪽 연도는 건너뛴다 (와이씨 2016)
    while len(years) > 1:
        try:
            statements(key, corp_code, years[0], reports[years[0]])
            break
        except RuntimeError as e:
            if "DART에 없습니다" not in str(e):
                raise
            print(f"  {years[0]}년 재무제표 없음 -> 제외")
            periods = [p for p in periods if p[0] != years[0]]
            years = years[1:]
    chain_year, dropped = None, set()
    for y, fiscal_year, reprt_code, rcept_no in periods:
        if reprt_code != "11011" and fiscal_year != chain_year:  # 연도가 바뀌면 누적을 처음부터
            chain_year, prev_q, prev_q_seg, prev_q_nat, dep_cum = fiscal_year, None, None, None, None
        try:
            rows, basis[y] = statements(key, corp_code, fiscal_year, rcept_no, reprt_code)
        except RuntimeError as e:
            if y not in past or "DART에 없습니다" not in str(e):
                raise
            print(f"  {y} 재무제표 없음 -> 제외")  # 상장 첫해의 분기보고서 등
            del past[y]
            dropped.add(y)
            continue
        if reprt_code == "11011" and not any((r.get("thstrm_amount") or "").strip() for r in rows if r.get("sj_div") == "BS"):
            # 사업보고서 XBRL의 재무상태표 금액이 통째로 빈 경우 (제너셈 2025) -> 다음 보고서의 '전기말' 금액으로
            nxt = next(((y + 1, "11011", reports[y + 1]) for _ in [0] if y + 1 in reports), None) or \
                next(((y + 1, c, r) for q, c, r in quarters if q.startswith("1Q") and y == base_year), None)
            if nxt:
                n_rows, n_basis = statements(key, corp_code, *nxt[:1], nxt[2], nxt[1])
                if n_basis == basis[y]:
                    bs = [dict(r, thstrm_amount=r.get("frmtrm_amount") or "", frmtrm_amount="") for r in n_rows if r.get("sj_div") == "BS"]
                    rows = [r for r in rows if r.get("sj_div") != "BS"] + bs
                    print(f"  {y} 재무상태표 금액 없음 -> 다음 보고서({nxt[2]})의 전기말 금액 사용")
        figs[y] = year_figures(Statement(rows))
        doc = _safe_document(key, rcept_no)
        note_dep = cash_note_depreciation(doc, basis[y]) if doc else None
        notes = note_interest_expense(doc, basis[y]) if doc else []
        if notes:
            note_int[y] = notes[0]
        if len(notes) == 2:  # 전기 표: 작년 보고서는 표 모양이 달라 못 읽는 회사(에스디바이오센서 2025 분기)를 채운다
            note_prior[y - 1 if isinstance(y, int) else f"{y[:2]}{(fiscal_year - 1) % 100:02d}"] = notes[1]
        if note_dep and 0 < note_dep < (figs[y]["revenue"] or 0) * 1e-4:
            note_dep *= 1000  # 표에 '단위: 원'이라고 적혀 있지만 실제 숫자는 천원인 경우 (덕산하이메탈 2018)
        # 둘 중 하나가 일부 상각비를 빠뜨린 회사가 있어 큰 값을 쓴다 (SK하이닉스 2016 주석은 유형자산 상각 행을 못 읽음)
        figs[y]["dep_amort"] = max(figs[y]["dep_amort"] or 0, note_dep or 0) or None
        if reprt_code != "11011":
            prior_quarter[f"{y[:2]}{(fiscal_year - 1) % 100:02d}"] = {**year_figures(PriorQuarterStatement(rows)), "_rcept": rcept_no}
        if reprt_code == "11014":
            ytd9[y] = year_figures(CumulativeStatement(rows))
        if reprt_code == "11011":
            prior = PriorStatement(rows)
            figs[y]["prior_equity"] = owner_equity(prior)
            figs[y]["prior_wc"] = year_figures(prior)["wc"]
            figs[y]["prior_revenue"] = prior.find(IS, ("Revenue",), ("매출액", "수익", "영업수익", "매출", "매출수익"))
            figs[y]["prior_net_income_owner"] = owner_net_income(prior)
            figs[y]["_owner_equity"] = owner_equity(Statement(rows))
            p = figs.get(y - 1)
            if p and not (figs[y]["prior_equity"] or figs[y]["prior_revenue"]):
                # XBRL에 전기 비교 금액이 비어 있는 보고서 (제너셈 2025) -> 직전 사업보고서의 당기 금액으로
                figs[y]["prior_equity"] = p.get("_owner_equity")
                figs[y]["prior_revenue"] = p.get("revenue")
                figs[y]["prior_net_income_owner"] = p.get("net_income_owner")
        if reprt_code != "11011":
            to_quarterly_cash_flow(figs, y, Statement(rows), prev_q)
            prev_q = y
        sources[y] = f"https://dart.fss.or.kr/dsaf001/main.do?rcpNo={rcept_no}"

        cache = _cache_path(f"nature3_{rcept_no}_{basis[y]}.json")  # 3: 소계ㆍ묶음 칸 처리 (2026-11-26)
        if os.path.exists(cache):
            with open(cache, encoding="utf-8") as f:
                natures[y] = json.load(f)
        else:
            doc = _safe_document(key, rcept_no)
            natures[y] = parse_expense_by_nature(doc, basis[y]) if doc else None
            with open(cache, "w", encoding="utf-8") as f:
                json.dump(natures[y], f, ensure_ascii=False)
        doc = _safe_document(key, rcept_no)
        # 분기보고서 표는 연초 누적이라 같은 해 분기 매출을 더한 값과 견준다
        same_year = [q for q in figs if not isinstance(q, int) and q[2:] == str(y)[2:]] if reprt_code != "11011" else [y]
        full = reprt_code == "11011" or len(same_year) == int(y[0])
        rev_cum = sum(figs[q]["revenue"] or 0 for q in same_year) if full else None
        seg = parse_segment_revenue(doc, rev_cum) if doc else None
        # 품목명 자리에 금액('$13,779')이나 빈칸이 들어온 행은 표를 잘못 읽은 것 -> 버린다 (인텍플러스)
        money = re.compile(r"^(US\$|USD|\$)?[\$\d,.\s()\-]*$")  # 'US$1,357,221' 같은 금액이 이름 자리에 온 경우도
        if company["code"] in NO_SEGMENTS:
            seg = None
        rows = [(None if a is not None and money.match(a) else a, b, v) for a, b, v in (seg[0] if seg else [])
                if b and not money.match(b)]
        if company["code"] in FLAT_SEGMENTS:  # 부문 묶음이 해마다 바뀌는 회사 -> 품목 기준 한 줄씩 ('기 타'처럼 이름이 일반어면 부문명)
            rows = [(None, a if a and GENERIC_LABEL.match(b.replace(" ", "")) else b, v) for a, b, v in rows]
        if rows and not segments_usable(rows, seg[1], rev_cum):
            print(f"  {y:>4} 부문별 매출 버림 (표 합 {sum(v for *_, v in rows):,.0f}, 표의 합계 {seg[1] or 0:,.0f}, 매출 {rev_cum or 0:,.0f})")
            rows = []
        if rows and rev_cum and abs(sum(v for *_, v in rows) / rev_cum - 1) > 0.02:
            seg_off.append(y)
        segments[y] = rows or None
        if reprt_code != "11011" and segments[y] is not None:  # 분기보고서는 연초부터 누적 -> 3개월 값
            seg_cum[y] = segments[y]
            if not y.startswith("1Q"):
                prev = seg_cum.get(prev_q_seg) if prev_q_seg else None
                if prev is None:
                    segments[y] = None
                else:
                    segments[y] = quarter_difference(segments[y], prev)
                    if segments[y] is None:
                        print(f"  {y:>4} 부문별 매출 버림 (직전 분기와 품목이 안 맞음)")
        prev_seg = prev_q_seg if reprt_code != "11011" and not y.startswith("1Q") else None
        if reprt_code != "11011":
            prev_q_seg = y
        s_sum = sum(v for *_, v in segments[y] or [])
        rev = figs[y]["revenue"] or 0
        print(f"  {y:>4} 부문별 매출 " + ("없음" if segments[y] is None else
              f"{'일치' if abs(s_sum - rev) <= max(abs(rev) * 0.005, 2_000_000) else '불일치'} ({s_sum:,.0f} vs {rev:,})"))
        off = seg_off and not {y, prev_seg}.isdisjoint(seg_off)
        if segments[y] is not None and rev and abs(s_sum / rev - 1) > (0.5 if off else 0.05):
            print(f"  {y:>4} 부문별 매출 버림 (매출액의 {s_sum / rev:.1%})")
            segments[y] = None
        n_sum = sum(v for _, v in natures[y] or [])
        expected = (figs[y]["cogs"] or 0) + (figs[y]["sga"] or 0)
        if n_sum and expected and 0.99 <= n_sum * 1000 / expected <= 1.01:
            # 표 단위가 '원'이라고 적혀 있지만 실제 숫자는 천원인 경우 (넥스틴) -> 1,000배로 맞춘다
            natures[y] = [(k, v * 1000) for k, v in natures[y]]
            n_sum *= 1000
        if reprt_code != "11011":
            # 반기ㆍ3분기 주석에서 3개월 열 대신 누적 열을 읽은 경우(아모텍ㆍ하나마이크론 등) -> 직전 분기 누적을 뺀다
            prev = prev_q_nat if prev_q_nat in nat_cum else None
            exp_cum[y] = expected + (exp_cum[prev] if prev else 0)
            if natures[y] and prev and nat_cum[prev] is not None and expected and                     abs(n_sum / exp_cum[y] - 1) <= 0.02 < abs(n_sum / expected - 1):
                nat_cum[y] = natures[y]
                natures[y] = subtract_natures(natures[y], nat_cum[prev])
                n_sum = sum(v for _, v in natures[y])
                print(f"  {y:>4} 성격별 비용: 누적값 -> 직전 분기 누적을 빼 3개월 값으로")
            elif natures[y] and prev and nat_cum[prev] is not None:
                acc = dict(nat_cum[prev])
                for k, v in natures[y]:
                    acc[k] = acc.get(k, 0) + v
                nat_cum[y] = list(acc.items())
            else:
                nat_cum[y] = natures[y] if y.startswith("1Q") else None
            prev_q_nat = y
        # 성격별 비용 주석의 상각비(분기는 이미 3개월 값)도 같이 본다
        nature_dep = sum(v for k, v in natures[y] or [] if is_depreciation(k))
        figs[y]["dep_amort"] = max(figs[y]["dep_amort"] or 0, nature_dep) or None
        if reprt_code != "11011" and figs[y]["_cf_cum"]["dep_amort"] is None and figs[y]["dep_amort"]:
            # 다음 분기에서 누적 차분을 할 수 있게 연초 누적을 채워 둔다
            before = 0 if y.startswith("1Q") else dep_cum
            figs[y]["_cf_cum"]["dep_amort"] = before + figs[y]["dep_amort"] if before is not None else None
        dep_cum = figs[y]["_cf_cum"]["dep_amort"] if reprt_code != "11011" else None
        status = "주석 없음" if not natures[y] else "일치" if abs(n_sum - expected) <= max(expected * 0.005, 2_000_000) else "불일치"
        print(f"  {y:>4} {basis[y]}  매출 {figs[y]['revenue']:,}  성격별비용 {status} ({n_sum:,} vs {expected:,})")

    changed = use_note_interest(figs, ytd9, {**note_prior, **note_int})
    if changed:
        print("  이자비용: 현금 이자지급액의 분기 값이 음수 -> 주석의 이자비용으로 바꿈 ("
              + ", ".join(f"{k} {interest_cost(figs[k]):,}" for k in changed) + ")")

    # 4분기 = 연간 - 3분기 누적
    keys = []
    for y, fiscal_year, *_ in [p for p in periods if p[0] not in dropped]:
        keys.append(y)
        if y not in past or not y.startswith("3Q"):
            continue
        year, k = past[y], f"4Q{past[y] % 100:02d}"
        if basis[y] != basis[year]:
            print(f"  {k}: 연간({basis[year]})과 3분기({basis[y]}) 기준이 달라 만들지 않음")
            continue
        qs3 = [figs[q] for q in (f"{n}Q{year % 100:02d}" for n in (1, 2, 3)) if q in figs]
        if len(qs3) == 3 and ytd9[y]["revenue"] == figs[y]["revenue"]:  # 3분기보고서에 누적 금액이 비어 3개월 값이 읽힌 경우
            ytd9[y] = {n: sum(q[n] for q in qs3) if all(q.get(n) is not None for q in qs3) else None for n in FLOW_KEYS}
        old_revenue = {q: figs[q]["revenue"] for q in figs}
        for q in restate_quarters(year, figs, ytd9[y], prior_quarter):
            print(f"  {q} 재작성된 전년 동기 금액으로 바꿈 (매출 {old_revenue[q] or 0:,} -> {figs[q]['revenue'] or 0:,})")
            basis[q] += "·재작성"
            sources[q] = f"https://dart.fss.or.kr/dsaf001/main.do?rcpNo={prior_quarter[q]['_rcept']}"
            if abs((figs[q]["revenue"] or 0) - (old_revenue[q] or 0)) > abs(old_revenue[q] or 0) * 0.02:
                segments[q] = natures[q] = None  # 부문ㆍ성격별 표는 재작성 전 값뿐이라 비운다
        cf_cum = dict(figs[y]["_cf_cum"])
        if len(qs3) == 3:  # 분기 감가상각비는 주석 값으로 보완돼 있어 분기 합으로 빼야 연간과 맞는다
            deps = [q.get("dep_amort") for q in qs3]
            cf_cum["dep_amort"] = sum(deps) if all(d is not None for d in deps) else None
        figs[k] = fourth_quarter(figs[year], ytd9[y], cf_cum)
        natures[k] = subtract_natures(natures[year], nat_cum[y]) if natures[year] and nat_cum.get(y) else None
        segments[k] = quarter_difference(segments[year], seg_cum[y]) if segments[year] and seg_cum.get(y) else None
        if segments[year] and seg_cum.get(y) and segments[k] is None:
            print(f"  {k} 부문별 매출 버림 (3분기 누적과 품목이 안 맞음)")
        rev, s_sum = figs[k]["revenue"] or 0, sum(v for *_, v in segments[k] or [])
        if segments[k] and abs(s_sum - rev) > abs(rev) * 0.02:
            print(f"  {k} 부문별 매출 버림 (합계 {s_sum:,.0f} vs 매출 {rev:,.0f})")
            segments[k] = None
        n_sum, expected = sum(v for _, v in natures[k] or []), (figs[k]["cogs"] or 0) + (figs[k]["sga"] or 0)
        if natures[k] and abs(n_sum - expected) > abs(expected) * 0.02:
            print(f"  {k} 성격별 비용 버림 (합계 {n_sum:,.0f} vs {expected:,.0f})")
            natures[k] = None
        basis[k], sources[k], past[k] = basis[year], sources[year], year
        keys.append(k)
        print(f"  {k} (연간 - 3분기 누적) 매출 {rev:,}  영업이익 {figs[k]['op_income'] or 0:,}")
    qkeys = tuple(k for k in keys if k in past) + tuple(q for q, _, _ in quarters)
    segments = {k: segments[k] for k in keys}  # 아래 이름 정리는 열 순서를 따른다
    merge_combined_items(segments)
    merge_renamed_segments(segments)
    seg_note = "사업보고서 '매출 및 수주상황' 표 (수출+내수)"
    off = [str(y) for y in seg_off if segments.get(y)]
    if off:
        seg_note += f" · {', '.join(off)}은 회사 표가 연결 매출액과 다른 기준(별도 기준, 내부거래 제거 전 등)이라 합계가 매출액과 다름"
    try:
        daily = daily_closes(key, corp_code, company["code"])
    except Exception as e:
        print(f"  주가 조회 실패 (시가총액 비움): {e}")
        daily = {}
    closes = {d.year: (d.isoformat(), p) for d, p in sorted(daily.items())}  # 연도별 마지막 거래일
    # 전일종가 기준 시가총액 (오늘 장중 가격은 쓰지 않는다)
    today = datetime.date.today()
    last_day = max((d for d in daily if d < today), default=None)
    market_cap = None
    if last_day:
        shares_now = current_shares(key, corp_code, base_year)
        if not shares_now:  # DART 주식총수 공시를 못 읽으면(삼성전기 등) Yahoo 발행주식수로 대신
            import edgar
            for sfx in (".KS", ".KQ"):
                try:
                    shares_now = int(edgar.yahoo_shares(company["code"] + sfx) or 0) or None
                except Exception:
                    shares_now = None
                if shares_now:
                    print(f"  DART 주식수 없음 -> Yahoo 발행주식수 {shares_now:,}주")
                    break
        if shares_now:
            market_cap = {"value": daily[last_day] * shares_now, "date": last_day.isoformat(),
                          "price": daily[last_day], "shares": shares_now}
            print(f"  시가총액 {market_cap['value']:,} ({last_day} 종가 {daily[last_day]:,} × {shares_now:,}주)")
    for y in years:
        date, price = closes.get(y - 1, (None, None))
        shares = shares_outstanding(key, corp_code, y - 1)
        figs[y].update(prior_close_date=date, prior_close=price, prior_shares=shares,
                       prior_mcap=price * shares if price and shares else None)
    return {
        "name": company["name"], "code": company["code"], "market": "KR", "source": "DART",
        "unit": 1_000_000_000, "unit_label": "10억원", "decimals": 1,
        "updated_at": datetime.date.today().isoformat(),
        "market_cap": market_cap,
        "columns": [{"label": str(y), "basis": basis[y], "source": sources[y], "kind": "quarter" if y in qkeys else "annual",
                     **({"parent": str(past[y])} if y in past else {})} for y in keys],
        "tables": [valuation_table(keys, figs, qkeys)] + build_tables(keys, figs, natures, qkeys, segments, seg_note, past=past),
        "notes": [
            "금액 단위: 10억원. 각 연도는 그 연도 사업보고서의 당기 금액(as-reported).",
            "분기 열(1Q·2Q·3Q)은 3개월 값, 순현금은 분기말 잔액. 분기 현금흐름은 누적 공시값에서 직전 분기 누적을 빼서 구함. "
            "분기 세율 t는 연초 누적 손익 기준.",
            *([PAST_QUARTER_NOTE] if past else []),
            "연결재무제표가 없는 해(자회사 없음)는 별도재무제표 기준.",
            "부문별 매출: 사업보고서 'II. 사업의 내용 > 매출 및 수주상황'(옛 보고서는 '매출에 관한 사항')의 품목별 매출(수출+내수). "
            "회사가 해마다 공시한 품목 구분을 그대로 써서 연도마다 행이 바뀔 수 있음. 분기 열은 누적 공시값에서 직전 분기 누적을 뺀 3개월 값.",
            "고정비/변동비 분류 규칙: 원재료·재고변동·외주비·운반비·판매수수료 = 변동비, "
            "종업원급여·감가상각비·지급수수료·임차료·보험료·세금·기타비용 = 고정비.",
            "재무지표: 시가총액 = 직전연도 마지막 거래일 종가 × 직전연도 말 보통주 발행주식총수(자기주식 포함, KRX 시가총액 기준). "
            "ROE·PBR은 직전연도 말 지배주주자본, PER은 직전연도 말 시가총액 ÷ 해당 연도 지배주주순이익. "
            "성장률은 해당 연도 보고서의 전기 비교 수치 대비.",
            "운전자본 = (매출채권 + 계약자산 + 재고자산 + 기타유동자산) − (매입채무 + 계약부채 + 기타유동부채), 기말 잔액 기준.",
            *FCF_NOTES,
        ],
    }


# ---------------------------------------------------------------- 증분 갱신
# 배치 때마다 140여 곳을 전부 다시 받으면 8분 가까이 걸린다. 공시가 바뀌지 않은 기업은 표를 그대로 두고
# 시가총액만 최근 종가로 고친다. (python fetch_financials.py --full 이면 전부 다시 만든다)

def filing_key(c: dict, key_getter):
    """기업의 최신 정기공시 식별자. 바뀌면 다시 만든다. 싸게 확인할 방법이 없는 시장은 None(기간 기준)."""
    try:
        if c["market"] == "KR":
            k = key_getter()
            corp = corp_code_of(k, c["code"])
            bgn = (datetime.date.today() - datetime.timedelta(days=500)).strftime("%Y%m%d")
            lst = dart_json(k, "list.json", {"corp_code": corp, "bgn_de": bgn, "pblntf_ty": "A", "page_count": 20}).get("list") or []
            return max((f["rcept_no"] for f in lst), default="none")
        if c["market"] == "US":
            import edgar
            subs = edgar.submissions(edgar.cik_of(c["code"]))
            forms = edgar.ANNUAL_FORMS + ("10-Q", "10-Q/A", "6-K")
            return max((f["accession"] for f in subs if f["form"] in forms), default="none")
    except Exception as e:
        print(f"  공시 확인 실패({e}) -> 다시 만듦")
        return "error"
    return None


def yahoo_symbols_for(c: dict) -> list:
    code, m = c["code"], c["market"]
    if m == "KR":
        return [code + ".KS", code + ".KQ"]
    if m == "TW":
        return [code + ".TW", code + ".TWO"]
    if m == "CN":
        return [code + (".SS" if code.startswith("6") else ".SZ")]
    if m == "HK":
        return [code + ".HK"]
    if m == "EU":
        import intl_eu
        y = intl_eu.KNOWN.get(code, {}).get("yahoo")
        return [y] if y else []
    return [code]


def refresh_market_cap(data: dict, c: dict) -> bool:
    """표는 그대로 두고 시가총액만 최근 종가 × 기존 주식수로 고친다(환산 비율은 지난번 값을 유지)."""
    import edgar
    mc = data.get("market_cap")
    if not mc or not mc.get("shares"):
        return False
    for sym in yahoo_symbols_for(c):
        try:
            prices, _ = edgar.yahoo_daily(sym, datetime.date.today().year - 1)
        except Exception:
            continue
        if not prices:
            continue
        day = max(prices)
        local = prices[day] * mc["shares"]
        if mc.get("value_local"):
            mc["value"] = local * (mc["value"] / mc["value_local"])
            mc["value_local"] = local
        else:
            mc["value"] = local
        mc["price"], mc["date"] = round(prices[day], 4), day.isoformat()
        return True
    return False


def has_legacy_manual_rows(data: dict) -> bool:
    """예전 manual_segments.json(제거됨)으로 붙인 '수동 입력' 행이 남아 있나. 있으면 공시 그대로 다시 만든다."""
    return any(str(r.get("note", "")).startswith("수동 입력")
               for t in data.get("tables", []) for r in t.get("rows", []))


def has_old_fcf(data: dict) -> bool:
    """FCFF 표가 예전 식(영업활동현금흐름에서 출발)인가. 공시가 안 바뀌었어도 순이익 식으로 다시 만든다."""
    return any(t.get("title") == "FCFF" and t.get("rows") and t["rows"][0]["label"] != "당기순이익"
               for t in data.get("tables", []))


def momentum(code: str):
    """최근 분기 매출ㆍ영업이익이 그 직전 4개 분기 최고치를 넘었나 (밸류체인 표의 모멘텀 열). 5개 분기가 이어져 있지 않으면 None."""
    with open(os.path.join(DATA_DIR, f"{code}.json"), encoding="utf-8") as f:
        d = json.load(f)
    quarters = [(i, c["label"]) for i, c in enumerate(d["columns"])
                if c["kind"] == "quarter" and not c.get("span") and re.fullmatch(r"[1-4]Q\d\d", c["label"])][-5:]
    order = [int(label[2:]) * 4 + int(label[0]) for _, label in quarters]
    if len(order) < 5 or order != list(range(order[0], order[0] + 5)):
        return None
    rows = {r["label"]: r["values"] for t in d["tables"] if t["title"] == "손익" for r in reversed(t["rows"])}
    out = {"quarter": quarters[-1][1], "unit": d.get("unit") or 1e8, "decimals": d.get("decimals") or 0,
           "unit_label": d.get("unit_label") or "억원"}
    for key, label in (("revenue", "매출액"), ("op_income", "영업이익")):
        values = [rows[label][i] if label in rows else None for i, _ in quarters]
        if None in values:
            out[key] = None
            continue
        top = max(range(4), key=lambda n: values[n])
        out[key] = {"up": values[4] > values[top], "latest": values[4], "prior_max": values[top],
                    "prior_max_quarter": quarters[top][1]}
    return out


def main() -> int:
    with open(COMPANIES_CSV, encoding="utf-8-sig") as f:
        companies = [r for r in csv.DictReader(f) if r.get("code")]
    full = "--full" in sys.argv
    wanted = set(a for a in sys.argv[1:] if not a.startswith("--"))
    api_key = {}

    def key_getter():
        if "k" not in api_key:
            api_key["k"] = get_api_key()
        return api_key["k"]
    skipped = rebuilt = 0
    key = None
    os.makedirs(DATA_DIR, exist_ok=True)

    failed = []
    targets = [c for c in companies if not wanted or c["code"] in wanted]

    def check(c):
        """1단계(동시 8개): 최신 공시 식별자 확인 -> 그대로면 시가총액만 갱신. 반환 (기업, fkey, 갱신했나, 메시지)."""
        path = os.path.join(DATA_DIR, f"{c['code']}.json")
        if wanted or full:
            return c, None, False, ""
        try:
            fkey = filing_key(c, key_getter)
            if not os.path.exists(path):
                return c, fkey, False, ""
            with open(path, encoding="utf-8") as f:
                old_data = json.load(f)
            age = (time.time() - os.path.getmtime(path)) / 86400
            stored = old_data.get("source_key")
            if has_legacy_manual_rows(old_data):
                return c, fkey, False, "  예전 수동 부문 행 정리 -> 다시 만듦"
            if has_old_fcf(old_data):
                return c, fkey, False, "  예전 FCFF·FCFE 계산식 -> 순이익 기준으로 다시 만듦"
            if old_data.get("layout") != LAYOUT:
                return c, fkey, False, "  표 구성이 바뀜 -> 다시 만듦"
            if fkey is None:
                # 날짜 기준으로 매일 한 번 다시 만든다(파일 시각 기준 age<1일 때 다음 배치에서 건너뛰는 문제 방지)
                unchanged = old_data.get("updated_at") == datetime.date.today().isoformat()
            else:
                unchanged = fkey not in ("error",) and (stored == fkey or (stored is None and age < 3))
            if not unchanged:
                return c, fkey, False, ""
            ok = refresh_market_cap(old_data, c)
            old_data["source_key"] = fkey
            with open(path, "w", encoding="utf-8") as f:
                json.dump(old_data, f, ensure_ascii=False)
            return c, fkey, True, f"  공시 변경 없음 -> 시가총액만 갱신{'' if ok else ' (주가 조회 실패, 그대로 둠)'}"
        except Exception as e:
            return c, "error", False, f"  확인 실패({e}) -> 다시 만듦"

    if targets and not (wanted or full):
        if any(c["market"] == "KR" for c in targets):
            key_getter()  # 키ㆍ기업코드 목록을 미리 (스레드마다 따로 받지 않게)
        if any(c["market"] == "US" for c in targets):
            import edgar
            edgar.cik_of(next(c["code"] for c in targets if c["market"] == "US"))
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=8) as pool:
        checked = list(pool.map(check, targets))  # 결과는 companies.csv 순서 그대로
    for c, fkey, done, msg in checked:
        print(f"[{c['name']} {c['code']}]")
        if msg:
            print(msg)
        if done:
            skipped += 1
            continue
        path = os.path.join(DATA_DIR, f"{c['code']}.json")
        try:
            if c["market"] == "US":
                import edgar
                data = edgar.build_us(c)
            elif c["market"] == "TW":
                import intl_tw
                data = intl_tw.build_tw(c)
            elif c["market"] in ("CN", "HK"):
                import intl_cn
                data = intl_cn.build_cn(c, hk=c["market"] == "HK")
            elif c["market"] == "EU":
                import intl_eu
                data = intl_eu.build_eu({**c, **intl_eu.KNOWN.get(c["code"], {})})
            else:
                data = build_kr(key_getter(), c)
        except Exception as e:
            if "XBRL 연차보고서가 없습니다" in str(e):
                # 막 상장해 첫 연차보고서(10-Kㆍ사업보고서)가 아직 없는 기업(SpaceXㆍAnthropicㆍCerebrasㆍ디티에스 등)은 실패로 치지 않는다
                print(f"  건너뜀: {c['name']}({c['code']}) 첫 연차보고서가 아직 없음")
                continue
            print(f"  실패: {c['name']}({c['code']}) {e}")
            failed.append(c["code"])
            continue
        if fkey is None and c["market"] in ("KR", "US"):
            fkey = filing_key(c, key_getter)
        data["source_key"] = fkey
        data["layout"] = LAYOUT
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
        rebuilt += 1

    manifest = [{"name": c["name"], "code": c["code"], "market": c["market"], "momentum": momentum(c["code"])} for c in companies
                if os.path.exists(os.path.join(DATA_DIR, f"{c['code']}.json"))]
    with open(MANIFEST, "w", encoding="utf-8") as f:
        json.dump(manifest, f, ensure_ascii=False, indent=1)
    print(f"완료: {len(manifest)}개 기업 -> {MANIFEST} (이번에 다시 만듦 {rebuilt}, 시가총액만 갱신 {skipped})")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
