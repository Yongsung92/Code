"""
code/ 폴더를 http://localhost:8791/dashboard.html 로 서빙하는 로컬 정적 서버.
(file:// 로 열면 브라우저가 로컬 CSV fetch를 막기 때문에 필요하다)

Windows 시작 프로그램("ETF Dashboard Server" 바로가기, pythonw.exe)으로 로그온 시 자동 실행된다.
이미 떠 있으면(포트 사용 중) 조용히 종료하므로 중복 실행해도 안전하다.
"""
import functools
import http.server
import os

PORT = 8791
BASE_DIR = os.path.dirname(os.path.abspath(__file__))


class Handler(http.server.SimpleHTTPRequestHandler):
    def end_headers(self):
        # 데이터가 수시로 갱신되므로 브라우저가 옛 버전을 캐시하지 않게 한다.
        self.send_header("Cache-Control", "no-cache")
        super().end_headers()

    def log_message(self, format, *args):
        # pythonw.exe에는 stderr가 없어 기본 요청 로그를 쓰다 죽는다 - 로그를 남기지 않는다.
        pass


def main():
    try:
        httpd = http.server.ThreadingHTTPServer(
            ("127.0.0.1", PORT), functools.partial(Handler, directory=BASE_DIR))
    except OSError:
        return  # 이미 실행 중
    with httpd:
        httpd.serve_forever()


if __name__ == "__main__":
    main()
