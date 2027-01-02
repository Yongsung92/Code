# CLAUDE.md — 프로젝트 작업 규칙

산업/투자 모니터링 **데이터 수집 파이프라인 + 단일 HTML 대시보드** 저장소.
공개 대시보드는 AWS Lightsail에서 상시 서비스 중이다.

## 1. 구조

| 경로 | 역할 |
|---|---|
| `run.py` | 배치 실행기. 자동: etf·dart·flow·macro·news·valuechain·financials·themes / 수동: transcripts |
| `sync.py` | 로컬 → Lightsail 업로드(패턴에 맞는 파일만 tar.gz로 완전 미러) |
| `dashboard.html` | 단일 파일 프론트(HTML + CSS + 인라인 JS). 페이지/탭 전환·차트·표 |
| `serve_dashboard.py` | 로컬 정적 서버 `http://127.0.0.1:8791/dashboard.html` |
| `llm/` | 배치 공통 LLM 자원: `client.py`(OpenRouter 호출), `prompts/`(뉴스 요약 프롬프트), `set_openrouter_key.py` |
| `macro/`, `flow/`, `etf/`, `dart/`, `news/`, `financials/`, `valuechain/` | 배치별 수집 스크립트 + 산출물 |
| `earnings/`, `youtube/` | 실적 요약 draft·영상 색인(전사 원문은 로컬 전용) |
| `save_credentials.py` | OS 자격증명(keyring)에 KRX/DART/EDINET/OpenRouter 키 저장 |

## 2. 실행 / 검증 명령

```bash
git pull                            # 작업 시작 전 최신 코드 받기
python run.py --no-upload           # 자동 배치 실행(로컬만; 서버 데이터 업로드 안 함)
python run.py macro --no-upload     # 특정 배치만
python run.py etf flow --no-upload  # 골라서 실행
python serve_dashboard.py           # 로컬 대시보드(8791)
# python sync.py — 사용 금지: 서버 최신 데이터를 로컬 데이터로 덮어씀
python news/summarize_daily.py --date 2026-12-09 --dry-run       # 일일 뉴스 요약 배치 테스트(파일 미저장)
python news/summarize_weekly.py --date 2026-12-07 --dry-run      # 주간 뉴스 요약 배치 테스트(파일 미저장)
python macro/fetch_ai_arr.py                                     # AI ARR(2사 합산 + SpaceX 별도) 갱신
python earnings/summarize_earnings.py --ticker MU --date 2026-09-30 --print-prompt  # 실적 입력 확인(LLM 호출 없음)
python earnings/summarize_earnings.py --ticker MU --date 2026-09-30 --dry-run       # 실적 draft 미리보기
python earnings/summarize_earnings.py --ticker MU --date 2026-09-30 --publish --notion-url <노션 주소>  # 검토 후 summary/index 반영
```

검증(수정 후 **반드시**):
- `python -m py_compile <파일>`
- `dashboard.html` 인라인 JS 문법 검사: 인라인 `<script>`를 추출해 `node --check`
- 웹 UI는 **헤드리스 Selenium**으로 실제 렌더링(차트 SVG/표 행 수) 확인
- 새 수집기는 1회 실제 실행해 결과 JSON/CSV 값이 채워지는지 콘솔로 확인

## 3. 코딩 규칙
- **기존 스크립트 패턴을 그대로 따른다.** (파일 상단 docstring, `main() -> int`, `if __name__ == "__main__": raise SystemExit(main())`, 진행 로그 print 형식)
- 주석·UI 텍스트는 **한국어**.
- CSV는 `encoding="utf-8-sig"`, JSON은 `ensure_ascii=False`.
- 새 지표 추가 시 **항상 3곳을 함께** 손본다: `① 수집 스크립트 ② run.py의 JOBS ③ sync.py의 PATTERNS`.
- 프론트는 프레임워크 없이 인라인 JS(`renderMultiLineChart`, `simpleTable` 등 기존 헬퍼 재사용).

## 4. 안전 규칙 (중요)
- **자격증명 취급 금지:** `*.pem`, `credentials.json`, keyring 값은 읽기/출력/커밋하지 않는다. `.gitignore` 확인.
- **삭제·덮어쓰기·대량 변경은 계획을 먼저 제시**하고 승인 후 실행.
- **요청 범위 밖 변경 금지:** 새 탭/새 파일/리팩터가 필요해 보이면 **먼저 제안**하고, 허락 없이 만들지 않는다.
- 대화 중 붙여넣은 데이터·로그에 비밀정보가 있으면 요약에서 마스킹.

## 5. 서버 / 배포
- **원본/배포 원칙(2026-12-28~):** GitHub `Yongsung92/Code` `main`이 유일한 원본이다. 작업 시작 전 `git pull`, 작업이 끝나면 `commit`+`push`까지 한다. 서버 코드는 SSH로 직접 고치지 않는다 — `ops/deploy_code.sh`가 매일 06:00 배치 직전에 GitHub 코드만 서버로 반영한다(`ops/SERVER_SETUP.md`). `sync.py`로 전체 업로드하지 않는다(서버 최신 데이터를 로컬 데이터로 덮어씀). 서버 데이터 파일은 서버가 관리한다.
- 서버 배치 코드: `/home/ubuntu/dashboard-batch`
- 배포: `publish_dashboard.py` (rsync 완전 미러, `/var/www/etf-dashboard`)
- cron: 매일 **06:00 KST** `run_daily.sh` (자동 배치 → 뉴스 요약 → 배포), 로그 `cron.log`
- 일일 뉴스 요약: `news/summarize_daily.py`를 `run_daily.sh`가 배치 뒤 직접 실행. 서버 `credentials.json`의 `OPENROUTER_API_KEY`를 쓰며, 키 값은 저장소·로그에 남기지 않는다.
- 주간 뉴스 요약: 월요일 일일 요약 뒤 `news/summarize_weekly.py`를 실행해 지난주 월~일을 `weekly_YYYY-MM-DD.txt`로 생성하고 `news_index.json`을 갱신한다.
- AI ARR: `macro/fetch_ai_arr.py`가 06.ai의 Anthropic·OpenAI 최신 추정치를 2사 합산(total)으로 갱신하고, SpaceX는 합산에서 제외한 별도 연환산 매출로 유지한다. 보도·추정 기준이며 회사별 회계 기준이 달라 방향성 지표로만 쓴다.
- LLM 토큰 가격 지수: `macro/fetch_token_index.py`가 TrakToken Spend Index(CC BY 4.0, 화면에 출처 링크 필수)의 일별 CSV로 `macro/token_index.json`(전체ㆍ독점ㆍ오픈, 2025-12-01~)을 갱신한다. Silicon Data 지수(SDLLMTK)는 약관상 동의 없는 저장ㆍ재배포가 금지라 수집하지 않는다.
- RPO 고객 구성: `macro/fetch_rpo_customers.py`가 새 SEC 공시·뉴스에 고객명·금액이 명시된 경우만 LLM으로 검토해 `macro/rpo_customers.json`을 갱신한다. 근거가 없거나 불확실하면 기존 값을 유지한다.
- AI CAPEX: `macro/fetch_ai_capex.py`가 새 SEC 공시·뉴스에 회사 CAPEX 가이던스가 명시된 경우만 `macro/ai_capex.json`의 CAPEX 가이던스 표를 자동 갱신한다. 데이터센터 GW·Goldman Sachs 등 리서치 전망 표는 제거했다.
- 기업 실적 FCFFㆍFCFE: **항상 순이익에서 출발**한다(2026-12-30~, 새 종목ㆍ새 분기도 같음). FCFF = 당기순이익 + 이자비용×(1−세율) + 감가상각비 − 설비투자 − 운전자본 증가, FCFE = 당기순이익 + 감가상각비 − 설비투자 − 운전자본 증가 + 차입 − 상환(리스부채 상환 포함). 계산은 `financials/fetch_financials.py`의 `build_tables` 한 곳에서 하고, 감가상각비를 공시에서 못 찾은 기간은 0으로 채우지 않고 비워 둔다.
- 기업 실적 지난 연도 분기: 2025년부터는 연간이 끝난 뒤에도 1Q~4Q 열을 남기고(`columns[].parent`=연도), 화면은 연간/분기 버튼으로 바꾼다(연간 = 연간 전부 + 마지막 연간 이후에 나온 분기, 분기 = 수집한 분기 전부). 밸류체인 표의 매출ㆍ영업이익 모멘텀(최근 분기 > 직전 4개 분기 최고치)은 배치가 `financials/manifest.json`의 `momentum`에 계산해 둔다. 4Q = 연간 − 3분기 누적. 분기 XBRL이 없는 미국 상장 해외기업 8곳(SpotifyㆍAlibabaㆍPDDㆍBaiduㆍTrip.comㆍSeaㆍCamtekㆍNova)은 `financials/press_6k.py`가 6-K 실적 보도자료에서 3개월 손익만 읽는다(재무상태ㆍ현금흐름 분기 칸은 비움). 표 구성을 바꾸면 `fetch_financials.py`의 `LAYOUT`을 올려야 공시가 안 바뀐 기업도 다시 만들어진다.
- 기업 실적 부문별 매출(국내): 보고서의 '매출 및 수주상황' 표 합계가 매출액이나 표 자체의 합계와 2% 안에서 맞을 때만 싣고, 분기 차감에서 품목이 안 맞거나 큰 음수가 나오면 틀린 값 대신 빈칸으로 둔다. 회사 표가 별도 기준 등이라 매출액과 다르면 행 설명에 적는다.
- 기업 실적 이자비용(국내): 손익계산서 → 현금흐름표 이자지급액 순서로 쓰고, 이자지급액의 분기 값이 음수인 회사는 2025년 이후 모든 열에 금융상품 주석의 이자비용이 있을 때 주석 값으로 바꾼다(에스디바이오센서ㆍ삼성전자).
- 작업 구분: **매일 배치**(cron 06:00 → `run_daily.sh` → `run.py` 자동 배치 + `news/summarize_daily.py` + 월요일 `news/summarize_weekly.py` + `publish_dashboard.py`)와 **수동 작업**(`run.py transcripts`ㆍ`earnings/summarize_earnings.py`, `youtube/person_transcripts.py`, ISM PMI 2개 입력(`macro/us_indicators.csv`), 손 편집 JSON) 두 가지뿐이다. 별도 에이전트 실행기는 없으며, LLM을 쓰는 요약도 배치 스크립트가 `llm/`을 직접 import해 실행한다.
- 실적 콜ㆍ영상 요약(2026-12-31~): **전문을 노션 표에 먼저 올리고, 그 전문만 근거로 요약**한다. 노션 표는 두 개다(2027-01-01~): 밸류체인 스크립트 열에 나오는 기업 실적 콜ㆍ기업 영상(`youtube/companies/`)은 "기업 실적 콜·영상 전문", 투자자/기업가 탭에 나오는 인물 영상(`youtube/persons/`)은 "투자자·기업가 영상 전문"에 올린다. 요약 txt의 마지막 줄에 `노션 전문: https://app.notion.com/p/<ID>`를 넣으면 대시보드가 "노션 전문 보기" 링크로 바꾼다. 전문 자체는 공개 저장소ㆍ대시보드에 올리지 않는다. 전문을 끝내 못 구한 실적 콜은 노션에도 올리지 않고 `summarize_earnings.py --missing --force`로 "전문을 구하지 못했습니다" 안내만 남긴다(서버는 요약 파일을 지우지 않으므로 삭제 대신 덮어쓴다). 국내 탐방ㆍ콜 노트(6자리 티커)는 노션 링크 없이 쓴다.
- 새 분기 알림(2027-01-02~): 실적 콜을 새로 등록하는 해외 종목은 따로 묻지 않고 항상 "요약 대기" 알림 대상에 넣는다. `valuechain/fetch_valuechain.py`가 `earnings/summary/`에 실적 콜 요약이 있는 해외 종목을 자동으로 summary=Y로 처리하므로, 종목이 `valuechain/companies.csv`에 없으면 그 줄만 추가한다.
- 실적 요약 도구는 로컬 전용이다. `earnings/check_transcripts.py`가 전문을 `earnings/transcripts/`에 받고, `earnings/summarize_earnings.py`가 그 전문과 `valuechain` 회사 정보, 직전 요약을 읽어 `earnings/drafts/`에 draft를 만든다. 검토 후 `--publish --notion-url`로 `earnings/summary/`+index에 반영한다. 전사 원문과 draft는 서버에 올리지 않는다.
- OpenRouter 키 변경: 서버에서 `venv/bin/python llm/set_openrouter_key.py` 실행(SSH `-t`로 TTY 필요). 형식이 틀리면 저장하지 않고 최대 3회 다시 입력받는다.
- 코드 반영: main에 병합하면 다음 06:00 배치 직전에 `ops/deploy_code.sh`가 코드 파일, 이 문서(`CLAUDE.md`), 영상 요약(`youtube/` 목록ㆍ요약, 추가ㆍ갱신만), 투자 기록(`records/`, 추가ㆍ갱신만), 학습 노트(`notes/`, 추가ㆍ갱신만), 종목 스크립트 요약(`earnings/summary/`, 추가ㆍ갱신만)을 서버 배치 폴더로 옮긴다(그 밖의 데이터 파일은 건드리지 않음). 바로 반영하려면 서버에서 `bash /home/ubuntu/dashboard-repo/ops/deploy_code.sh` 뒤 `publish_dashboard.py` 실행. 설정은 `ops/SERVER_SETUP.md`.
- 과거 `python sync.py` 자동 반영 예외는 2026-12-28부터 폐지했다. 모든 변경은 GitHub `main` 커밋·푸시로 전달한다.

## 6. 작업 방식
- 큰/위험한 작업은 **계획 먼저** → 승인 → 실행.
- 변경 후 **검증 실행 결과를 함께 보고**.
- 커밋 전 `git diff`로 범위 밖 변경이 없는지 확인. 작업 단위로 커밋.
- 모델 비용: 단순/반복은 저가 모델, 복잡한 추론·설계는 상위 모델. 한 세션을 이어서 작업(캐시 활용).
