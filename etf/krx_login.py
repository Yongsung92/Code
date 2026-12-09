"""
KRX 정보데이터시스템(data.krx.co.kr) 자동 로그인.

fetch_etf.py에 필요한 세션 쿠키를 브라우저 개발자도구에서 직접 복사하지 않고,
Selenium으로 실제 로그인 화면에 아이디/비밀번호를 입력해 받아온다.

주의:
  - data.krx.co.kr은 headless 크롬을 봇으로 차단하므로, 로그인 시 잠깐 실제
    브라우저 창이 뜬다(자동으로 닫힘).
  - 로그인 화면은 반드시 메인 페이지(index.cmd)에서 헤더의 로그인 링크를
    클릭해 들어가야 한다. 로그인 URL로 직접 이동하면 referer 체크에 걸려
    에러 페이지가 뜬다.

자격증명은 코드에 넣지 않는다. 우선순위:
  1. KRX_ID / KRX_PW 환경변수
  2. Windows 자격 증명 관리자 (code 폴더에서 python save_credentials.py krx 로 최초 1회 저장)
"""
import json
import os
import subprocess
import time

from selenium import webdriver
from selenium.common.exceptions import TimeoutException, UnexpectedAlertPresentException
from selenium.webdriver.chrome.service import Service
from selenium.webdriver.common.by import By
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import WebDriverWait
from webdriver_manager.chrome import ChromeDriverManager

MAIN_URL = "https://data.krx.co.kr/contents/MDC/MAIN/main/index.cmd"

COOKIE_CACHE = os.path.join(os.path.dirname(__file__), ".krx_cookies.json")


def _make_driver() -> webdriver.Chrome:
    options = webdriver.ChromeOptions()
    options.add_argument("--window-size=1400,1000")
    # data.krx.co.kr이 headless/자동화 크롬을 감지해 접근 자체를 차단하므로
    # 실제 창을 띄우고 자동화 흔적을 최대한 지운다.
    options.add_argument("--disable-blink-features=AutomationControlled")
    options.add_experimental_option("excludeSwitches", ["enable-automation"])
    options.add_experimental_option("useAutomationExtension", False)
    # 알림/위치 등 권한 요청 팝업("허용" 버튼)이 뜨면 자동화가 멈추므로
    # 애초에 프롬프트 없이 조용히 차단되도록 설정한다.
    options.add_experimental_option("prefs", {
        "profile.default_content_setting_values.notifications": 2,
        "profile.default_content_setting_values.geolocation": 2,
    })
    # chromedriver.exe 자체는 콘솔 앱이라, pythonw.exe(콘솔 없음)에서 그냥 띄우면
    # 엉뚱한 콘솔 창이 하나 더 번쩍인다 - 실제로 봐야 하는 건 아래 Chrome 창뿐이므로 숨긴다.
    service_kw = {"popen_kw": {"creation_flags": subprocess.CREATE_NO_WINDOW}} if os.name == "nt" else {}
    driver = webdriver.Chrome(service=Service(ChromeDriverManager().install(), **service_kw), options=options)
    driver.execute_cdp_cmd(
        "Page.addScriptToEvaluateOnNewDocument",
        {"source": "Object.defineProperty(navigator, 'webdriver', {get: () => undefined})"},
    )
    # KRX 로그인 화면의 키보드보안(nProtect) 모듈이 로컬 보안 프로그램과
    # 통신하려 하면서 Chrome의 "로컬 네트워크 액세스" 권한 팝업("허용"/"차단")을
    # 띄운다. 미리 권한을 승인해 팝업이 아예 안 뜨게 한다.
    driver.execute_cdp_cmd(
        "Browser.grantPermissions",
        {"origin": "https://data.krx.co.kr", "permissions": ["localNetworkAccess"]},
    )
    return driver


def _dismiss_alert(driver, timeout: float = 5) -> None:
    """nProtect 등 보안 프로그램 설치 안내 같은 네이티브 alert이 뜨면 [확인]으로 닫는다.
    연달아 여러 개 뜰 수도 있어 더 안 뜰 때까지 반복한다."""
    while True:
        try:
            WebDriverWait(driver, timeout).until(EC.alert_is_present())
            driver.switch_to.alert.accept()
            timeout = 1
        except TimeoutException:
            return


def _wait(driver, condition, timeout: float):
    """WebDriverWait이지만, nProtect 관련 alert이 대기 도중 아무 때나 튀어나올 수 있어서
    alert이 뜨면 닫고 남은 시간만큼 이어서 기다린다."""
    deadline = time.monotonic() + timeout
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return WebDriverWait(driver, 0).until(condition)
        try:
            return WebDriverWait(driver, remaining).until(condition)
        except UnexpectedAlertPresentException:
            _dismiss_alert(driver, timeout=1)


LOGIN_URL = "https://data.krx.co.kr/contents/MDC/COMS/client/MDCCOMS001.cmd"


def _enter_login_frame(driver) -> None:
    """로그인 화면(iframe)으로 들어간다.
    브라우저 프로필이 처음 방문하는 경우, KRX가 로그인 폼 대신 nProtect
    키보드보안 프로그램 설치 안내 페이지를 먼저 보여준다(설치 안 해도 되지만
    로그인 폼 자체가 안 뜬다). 그 경우 로그인 페이지를 한 번 더 열면 정상적으로
    로그인 폼이 뜬다."""
    _wait(driver, EC.frame_to_be_available_and_switch_to_it((By.ID, "COMS001_FRAME")), 25)
    try:
        _wait(driver, EC.presence_of_element_located((By.NAME, "mbrId")), 5)
        return
    except TimeoutException:
        pass

    driver.switch_to.default_content()
    driver.get(LOGIN_URL)
    _dismiss_alert(driver, timeout=3)
    _wait(driver, EC.frame_to_be_available_and_switch_to_it((By.ID, "COMS001_FRAME")), 25)


def login_and_get_cookies(mbr_id: str, pw: str) -> dict:
    """실제 로그인 화면에 자동으로 로그인해 세션 쿠키를 받아온다."""
    driver = _make_driver()
    try:
        driver.get(MAIN_URL)
        _wait(driver, EC.element_to_be_clickable((By.CSS_SELECTOR, "a.btn_header_right1")), 15).click()

        _dismiss_alert(driver)

        _enter_login_frame(driver)
        _wait(driver, EC.presence_of_element_located((By.NAME, "mbrId")), 20).send_keys(mbr_id)
        driver.find_element(By.NAME, "pw").send_keys(pw)

        # 키보드보안(nProtect) 모듈이 로딩되는 동안 뜨는 오버레이가 사라질 때까지 대기.
        # 안 기다리면 로그인 버튼 클릭이 오버레이에 가로막혀 실패한다.
        try:
            _wait(driver, EC.invisibility_of_element_located((By.ID, "nppfs-loading-modal")), 10)
        except TimeoutException:
            pass

        login_btn = driver.find_element(By.CSS_SELECTOR, "a.jsLoginBtn")
        _wait(driver, EC.element_to_be_clickable((By.CSS_SELECTOR, "a.jsLoginBtn")), 10)
        driver.execute_script("arguments[0].click();", login_btn)
        _dismiss_alert(driver, timeout=1)

        # 같은 계정으로 다른 곳에 로그인돼 있으면 "이미 로그인된 계정입니다" 모달이 뜬다.
        # 기존 세션을 로그아웃하고 새로 로그인하도록 확인을 눌러 준다(서버처럼 IP가 바뀌면 자주 뜬다).
        try:
            _wait(driver, EC.element_to_be_clickable((By.CSS_SELECTOR, "button.btn-confirm")), 5).click()
        except TimeoutException:
            pass

        # 비밀번호를 90일 넘게 안 바꾸면 로그인 직후 "비밀번호 변경" 안내 팝업이 뜬다.
        # 로그인 자체는 이미 성공한 상태지만, 이 팝업을 닫기 전까진 페이지 URL이
        # 안 바뀌어서 로그인 실패로 오인하게 된다. "90일 뒤에 다시 알림"을 눌러 넘긴다.
        try:
            _wait(driver, EC.element_to_be_clickable((By.CSS_SELECTOR, "button.btn-cancel")), 8).click()
        except TimeoutException:
            pass

        driver.switch_to.default_content()

        try:
            _wait(driver, lambda d: "MDCCOMS001.cmd" not in d.current_url, 20)
        except TimeoutException as e:
            raise RuntimeError(
                "로그인에 실패했습니다. 아이디/비밀번호(KRX_ID, KRX_PW)를 확인하거나, "
                "추가 인증(휴대폰 인증 등)이 걸린 계정인지 확인해주세요."
            ) from e

        driver.get(MAIN_URL)
        time.sleep(1)
        return {c["name"]: c["value"] for c in driver.get_cookies()}
    finally:
        driver.quit()


def _save_cookies(cookies: dict) -> None:
    with open(COOKIE_CACHE, "w", encoding="utf-8") as f:
        json.dump(cookies, f, ensure_ascii=False)


def _load_cached_cookies() -> dict:
    if not os.path.exists(COOKIE_CACHE):
        return {}
    with open(COOKIE_CACHE, "r", encoding="utf-8") as f:
        return json.load(f)


def _get_credentials() -> tuple:
    """KRX_ID/KRX_PW 환경변수를 우선 쓰고, 없으면 Windows 자격 증명 관리자(keyring)에서 읽는다."""
    mbr_id = os.environ.get("KRX_ID", "")
    pw = os.environ.get("KRX_PW", "")
    if mbr_id and pw:
        return mbr_id, pw

    try:
        import keyring
        mbr_id = mbr_id or (keyring.get_password("etf_krx", "krx_id") or "")
        pw = pw or (keyring.get_password("etf_krx", "krx_pw") or "")
    except ImportError:
        pass
    return mbr_id, pw


def get_cookies(force_login: bool = False) -> dict:
    """캐시된 쿠키가 있으면 재사용하고, 없거나 강제 재로그인 시 자동 로그인한다."""
    if not force_login:
        cached = _load_cached_cookies()
        if cached:
            return cached

    mbr_id, pw = _get_credentials()
    if not mbr_id or not pw:
        raise RuntimeError(
            "자동 로그인을 하려면 자격증명이 필요합니다. 아래 중 하나를 해주세요.\n"
            "  1) code 폴더에서 python save_credentials.py krx 실행해서 Windows 자격 증명 관리자에 저장\n"
            '  2) $env:KRX_ID = "아이디" / $env:KRX_PW = "비밀번호" 환경변수 설정'
        )

    print("KRX 자동 로그인 중... (브라우저 창이 잠깐 뜹니다)")
    cookies = login_and_get_cookies(mbr_id, pw)
    _save_cookies(cookies)
    print("로그인 성공, 쿠키를 캐시에 저장했습니다.")
    return cookies


if __name__ == "__main__":
    # 단독 실행 시 로그인만 테스트: python krx_login.py
    result = get_cookies(force_login=True)
    print(f"쿠키 {len(result)}개 수신 완료.")
