# 인수인계 문서 (Handover)

- 기준일: 2026-12-28
- 마지막 기능 커밋: `2e04cd7 dashboard: add themes tab (Naver/judal US), ARR history rebuild, valuechain and Fabrinet updates` (이 문서 갱신은 별도 커밋)
- 공개 대시보드: `http://54.117.165.207/dashboard.html`
- 저장소: 로컬 `C:\Users\kos47\Desktop\galaxybook5\code` · 원격 `https://github.com/Yongsung92/Code.git` (`main`)

## 1. 프로젝트 개요

산업/투자 모니터링 데이터 수집 파이프라인과 단일 HTML 대시보드입니다.
프론트는 `dashboard.html` 한 파일(HTML+CSS+인라인 JS)이며, 데이터는 각 폴더의 CSV/JSON/텍스트를 정적 fetch로 읽습니다.

## 2. 폴더 구조

| 경로 | 역할 |
|---|---|
| `run.py` | 배치 실행기. 자동 `etf·dart·flow·macro·news·valuechain·financials·themes`, 수동 `transcripts` |
| `sync.py` | 로컬 → Lightsail 공개 서버 미러 업로드 (`PATTERNS`) |
| `dashboard.html` | 대시보드 전체 (탭, 차트, 테이블, 인라인 JS) |
| `serve_dashboard.py` | 로컬 정적 서버 (`127.0.0.1:8791`) |
| `llm/` | OpenRouter 공통 클라이언트(`client.py`), 뉴스 프롬프트, 키 저장 도구 |
| `macro/`, `flow/`, `etf/`, `dart/` | 거시·수급·ETF·임원매수/IR 데이터 수집 |
| `market/` | 테마 탭 수집: `fetch_themes.py`(네이버 국내), `fetch_us_themes.py`(주달 미국) → `naver_themes.json`, `us_themes.json` |
| `news/` | 산업 뉴스 수집 + 일간/주간 LLM 요약 |
| `valuechain/` | 밸류체인 기업 목록(`companies.csv`), 시세/실적일(`valuechain.json`) |
| `financials/` | 실적 탭 재무데이터(국내 DART, 미국 EDGAR, 대만 MOPS, 중국/홍콩 Eastmoney, 유럽 ESEF) |
| `earnings/` | 실적 콜 전사 요약(전사·draft 로컬 전용, summary만 공개) |
| `youtube/` | 인물/기업 영상 전사·요약 |
| `notes/` | 학습 노트 (`index.json`, `*.md`) |
| `records/` | 날짜별 투자 기록 (`index.json`, `YYYY-MM-DD.md`) |

## 3. 자주 쓰는 명령

```powershell
python run.py                      # 자동 배치 전체 + 업로드
python run.py macro --no-upload    # 특정 작업만 업로드 없이
python run.py themes --no-upload   # 테마(국내 네이버 + 미국 주달)만 수집
python market/fetch_themes.py      # 네이버 국내 테마
python market/fetch_us_themes.py   # 주달 미국 테마(상세 상승률 상위 5종목 포함, 약 35초)
python macro/fetch_ai_arr.py       # AI ARR(주간+일별 이력 + 오늘 추정치)
python run.py financials           # 재무데이터 전체 증분 실행
python financials/fetch_financials.py FN   # 특정 기업만 재무 갱신(Fabrinet 예)
python earnings/check_transcripts.py --ticker MU      # 전사 확인·전문 저장(요약은 노션에 올린 뒤)
python earnings/check_transcripts.py --dry-run       # 전사 유무만 확인
python earnings/summarize_earnings.py --ticker MU --date 2026-12-17 --publish --force --notion-url <노션 주소>
python serve_dashboard.py          # 로컬 대시보드
# 작업 전 git pull / 작업 후 commit·push (python sync.py 전체 업로드는 사용 금지)
```

검증(수정 후 필수):
- `python -m py_compile <스크립트>`
- `dashboard.html` 인라인 `<script>` 추출 후 `node --check`
- Selenium 헤드리스로 실제 탭/표/차트 렌더링 및 JS SEVERE 0 확인

## 4. 대시보드 탭

현재 상단 탭 순서:
`모니터링 → AI 모니터링 → 테마 → ETF 구성종목 비중 → 임원 장내매수 → 기업설명회 개최 → 밸류체인 → 학습 노트 → 기록 → 기업가/투자자 영상`

- **테마 탭**: 페이지 상단에서 `국내 테마` / `미국 테마` 선택. 국내는 네이버 증권 테마 순위(일간·주간·월간, 상승률 상위 대표 종목), 미국은 주달(`judal.co.kr/usTheme`) 266개 테마(등락률·상승률 상위 5종목·3일 합산·52주 상승/하락률·테마지수·시가총액). 검색·정렬 지원.
- **기업/산업 영상 탭은 제거됨**. 기업 영상 요약은 `youtube/companies/*/summary`에 두고 밸류체인 스크립트 열에 `YYYY-MM-DD · 영상` 탭으로 자동 병합된다.
- **기록 탭**: `records/index.json` 날짜 목록 + `records/YYYY-MM-DD.md` 본문. 새 기록은 날짜 파일에 추가하고 index에 등록.
- **AI 모니터링**: CAPEX, ARR(Anthropic+OpenAI 2사 합산, SpaceX 별도), RPO, OpenRouter.
  - ARR 차트는 06.ai 공개 이력(2024~2026-10-12 주간, 2026-10-18~ 일별) + 매일 오늘 추정치 누적으로 다시 그림. 2026-10-18 이전 일별 이력은 06.ai에 없음.
- 모니터링의 **테마별 상대 주가 지수** 기본값: `1개월`, 12개 테마 모두 선택 상태.

## 5. 자동 배치 (서버 cron 06:00 KST)

서버 `/home/ubuntu/dashboard-batch/run_daily.sh` → `run.py --no-upload` → `news/summarize_daily.py` → 월요일 `news/summarize_weekly.py` → `publish_dashboard.py`.

자동 작업:
- `etf`, `dart`, `flow`, `macro`, `news`, `valuechain`, **`financials`**, **`themes`**
- `themes`: `market/fetch_themes.py`(네이버 국내 264개 테마) + `market/fetch_us_themes.py`(주달 미국 266개 테마 + 상세 페이지의 상승률 상위 5종목; 약 35초)
- `financials`: Fabrinet(FN) 포함 207개 기업. 신규 기업은 `financials/companies.csv`에 등록해야 수집됨(EDGAR에 있어도 목록에 없으면 실적 탭에 안 나옴)

### 실적/재무 자동 업데이트
- `valuechain/fetch_valuechain.py` → 시세·최근/다음 실적일 갱신.
- `earnings/fetch_transcript_status.py` → Motley Fool/BigGo에 전사 전문이 올라온 기업만 `earnings/transcript_status.json`에 `available:true` 기록. 대시보드 `요약 대기`는 이 파일 기준.
- `financials/fetch_financials.py` → 증분 갱신. 한국/미국은 최신 공시 식별자 변경 시, 대만/중국/홍콩/유럽은 `updated_at` 날짜가 오늘이 아니면 매일 재확인.
- 재무 숫자는 정기공시(10-Q/분기·사업보고서/MOPS/Eastmoney/ESEF) 공개 시점에 반영됨(보도자료 시점 아님).
- 실적 전사 요약은 완전 자동이 아님: 전사 게시 감지 후 `check_transcripts.py`로 전문을 받고, 노션 표에 올린 다음, 그 전문으로 `summarize_earnings.py --publish --notion-url`을 실행한다. 전문을 못 구한 콜은 `--missing`으로 표시만 한다. 임시요약(provisional) 로직은 폐기됨.

### 텔레그램 알림 (Lightsail 상시 systemd, 대시보드 배치와 별개)

서버 `/home/ubuntu/telegram-watch` (로컬 백업: `C:\Users\kos47\Desktop\galaxybook5\code_grok`)

- `telegram-premium-watch.service` — 네이버 프리미엄 86번가 새 글 감시(180초 주기, 제목·날짜·링크만)
- `telegram-morning-digest.service` — 매일 07:00 이후 전날 산업 뉴스 요약 + ETF별 전날 매매(증감률) 브리핑, 자료 없으면 12시까지 재시도
- `telegram-low52-watch.service` — 매일 07:00 이후 밸류체인 52주 신저가권 진입/이탈 알림(티커 중복 1회), 12시까지 재시도
- `telegram-blog-watch.service` — 네이버 블로그 3곳(`dipi3` 디피's 보고 읽은 것들, `tosoha1` 이것 또한 지나가리라, `07leader` 대 한 사 모) RSS 새 글 감시(180초 주기)
- 공통: `telegram.env`(권한 600)의 봇 토큰·채팅ID 사용, 로그 `logs/*.log`, 상태 JSON(`premium_seen.json`, `morning_digest_state.json`, `low52_state.json`, `blog_seen.json`), systemd `enabled`(재부팅 후 자동 시작)
- 로컬 PC에서는 같은 스크립트를 중복 실행하지 않는다(이중 알림 방지). 과거 로컬 Cursor “그록” 에이전트가 알림 프로세스를 자동 재실행했던 이력이 있어 로컬 알림은 중지 상태를 유지한다.

## 6. 데이터 소스 요약

### 밸류체인
- 체인(순서): 테크 소프트웨어, 테크 하드웨어, 반도체 후공정, 에너지, 반도체 소부장, 우주, 바이오, **연결**(2026-12 추가) — 총 272행.
- **에너지** 체인 분야: 전력기기(HD현대일렉트릭·효성중공업·LS ELECTRIC·산일전기·Eaton·Schneider Electric), 열교환기, 발전기, 파워(Vicor·아모텍·Delta Electronics·Infineon·onsemi·Fuji Electric), 냉각(Vertiv·Munters·nVent·Daikin·AVC). 2026-12-28 테크 하드웨어의 파워·냉각을 에너지로 옮기고, 파워의 배전·변압기 종목은 전력기기로 합쳤다(중복 HD현대일렉트릭·효성중공업 행 삭제).
- **연결** 체인 6개 하위 밸류체인(22종목): `고속 인터커넥트`(Broadcom·Marvell·Credo·Astera Labs), `레이저 광원`(Lumentum·Coherent), `광집적회로(PIC)`(Broadcom·Marvell·Cisco·Credo·POET Technologies·Tower Semiconductor), `전자집적회로(EIC)`(Broadcom·Marvell·MACOM·Semtech), `EMS/위탁 제조`(Fabrinet·Celestica·**폭스콘 2317.TW**), `모듈 + PIC 중국 회사`(InnoLight·Eoptolink·Accelink·TFC).
- 반도체 후공정 > 반도체 테스트 부품에 **다원넥스뷰(323350)** 추가.
- 바이오 체인 종목: DaVita, 나테라, 프로티나, 씨어스, 쓰리빌리언, 큐리오시스, 레비티.
- 중국 기업 16개는 유지(제거 후 복원).
- 실적 캘린더는 `티커+날짜` 기준 중복 제거. 같은 종목이 여러 분야에 중복 등록되어 있어도 하루 한 번만 표시.
- 52주 신저가 분류: 52주 최저가 대비 **20% 미만** 상승이면 `신저가`, 20% 이상은 모두 `+xx.x%`, 값이 없으면 `–`.
- 네이버 해외주식 API에 없는 대만 종목은 Yahoo 폴백(`naver_code=2317.TW` 등). 시세 조회 실패는 `valuechain/run.log`에 남는다.

### 테마
- 국내: 네이버 테마 순위 API(`stock.naver.com/api/stockSecurity/rankings/v2/domestic/themes`)를 일간·주간·월간으로 각각 264개 테마 수집 → `market/naver_themes.json`
- 미국: 주달 `https://www.judal.co.kr/usTheme` 3페이지(266개) + 각 테마 상세 페이지의 구성종목 등락률로 상승률 상위 5종목(`leaders`) 수집 → `market/us_themes.json`
- 상세 페이지가 테마별 전체 종목을 포함하므로 266페이지 병렬(5스레드) 수집이 일일 배치에 약 35초 추가된다.
- 수집 실패 시 기존 JSON을 유지하고 exit 1. `run.py themes`, `sync.py` PATTERNS(`market/*.json`)와 함께 움직인다.

### AI ARR
- 06.ai 공개 이력으로 재구성: 주간 CSV(`/data/openai-anthropic-run-rate.csv`, 2024-01-01~2026-10-12) 위에 일별 로그 CSV(`/data/openai-anthropic-forecast-log.csv`, `target=now`, 2026-10-18~2026-12-21)를 덮어쓰고, 매 실행일 페이지의 “today” 추정치를 추가 누적 (`macro/fetch_ai_arr.py` → `macro/ai_arr.json`).
- 2026-10-18 이전 일별 이력은 06.ai에 공개되지 않아 주간 추정치로 채움. SpaceX는 분기 보도값 단계(`spacex_reports`)로 유지.
- 대시보드 출처 영역은 포인트별 나열 대신 출처별 기간·포인트 수 요약 3줄로 표시.

### 재무데이터 (실적 탭)
- 한국 DART, 미국 SEC EDGAR, 대만 MOPS, 중국 A주/홍콩 Eastmoney, 유럽 ESEF(filings.xbrl.org).
- **Fabrinet(FN, CIK 1408710) EDGAR 실적 추가**(2026-12-28): 10-K XBRL 기반 FY2017~FY2026 + 1Q27, `financials/companies.csv` 등록(총 207개 기업).
- 일본 EDINET은 미구현.
- 미수집: 일본 24개(고유 티커), 독일 IFX/SMHN/LPK(ESEF 없음), ANT(첫 연차보고서 없음). 밸류체인 `연결` 체인의 Cisco(CSCO)·POET(POET)·Tower(TSEM)·InnoLight(300308)·Eoptolink(300502)·Accelink(002281)·TFC(300394)·폭스콘(2317)은 `financials/companies.csv` 미등록이라 실적 칸이 `–`로 보임.
- 최근 보정: BKNG 당기순이익(대체 XBRL 태그), ETN/COHR/KLAC 영업이익(매출총이익−판관비·R&D) fallback.
- 남은 이슈: 부문별 매출 최신값 누락 11개, 부문 합계-매출 불일치 6개, 부문 정보 미보유 50개(대만·중국·홍콩·유럽 다수).

### 뉴스
- 테크: 하이퍼스케일러, 반도체, 메모리·HBM, 후공정·패키징, 전기부품, 소부장, 기판, 광통신, 통신장비, **클라우드·SaaS, 소프트웨어·플랫폼, 사이버보안, 핀테크·결제, 인터넷·커머스**, AI랩.
- 에너지, 우주/로봇/바이오(바이오: AI 신약개발, AI 의료진단, AI 헬스케어 모니터링, 디지털 헬스케어).
- 일간/주간 요약은 LLM(`llm/client.py`) 사용, 파일은 `news/summary/`.

## 7. 서버/배포 주의사항

- **원본/배포 원칙(2026-12-28~):** GitHub `Yongsung92/Code` `main`이 유일한 원본이다. 작업 시작 전 `git pull`, 작업이 끝나면 `commit`+`push`까지 한다. 서버 코드는 SSH로 직접 고치지 않으며 `ops/deploy_code.sh`가 매일 06:00 배치 직전에 GitHub 코드만 서버로 반영한다(`ops/SERVER_SETUP.md`). `sync.py`로 전체 업로드하지 않는다(서버 최신 데이터를 로컬 데이터로 덮어씀). 서버 데이터 파일은 서버가 관리한다.
- 서버 배치 코드: `/home/ubuntu/dashboard-batch`
- 공개 웹 루트: `/var/www/etf-dashboard`
- 텔레그램 알림 코드: `/home/ubuntu/telegram-watch` (systemd 4개: `telegram-premium-watch`, `telegram-morning-digest`, `telegram-low52-watch`, `telegram-blog-watch`; `telegram.env` 600, 로그 `logs/*.log`). 코드·채널 설정·systemd 유닛 백업은 저장소 `ops/server/telegram-watch/`·`ops/server/systemd/`에 있다(비밀·상태 파일 제외).
- SSH 키: `.\\LightsailDefaultKey-ap-northeast-2.pem` (**커밋 금지**). `telegram.env`, `credentials.json`, keyring 값도 채팅·저장소에 남기지 않는다.
- 서버 `publish_dashboard.py`는 `sync.collect_files()` 패턴 기준으로 공개 미러링.
- `dashboard.html` 변경 시 로컬-공개 서버 SHA-256 일치 확인.
- `sync.py` 전체 업로드 금지: 서버 최신 데이터를 로컬 데이터로 덮어쓴다. 코드 변경은 GitHub `main` push로 전달하고 서버 자동 배포(`ops/deploy_code.sh`)가 처리한다.
- 밸류체인/재무에 기업·체인을 추가하면 `companies.csv`를 GitHub에 커밋·푸시하면 `ops/deploy_code.sh`가 서버로 복사한다. 데이터 산출물은 서버가 관리한다.
- BigGo Finance는 로컬에서는 접근되지만 서버 IP에서는 403 → 서버 배치의 전사 감지는 사실상 Motley Fool 중심, 로컬 `check_transcripts.py`에서 BigGo 보완.

## 8. 다음 작업 후보

1. 일본 EDINET 재무 수집 구현 (`financials/intl_jp.py`, companies.csv market=JP, EDINET API v2 키 필요).
2. 독일 3개사(IFX/SMHN/LPK) 및 ANT 재무 데이터 확보 방안 검토.
3. 부문별 매출 누락/불일치 17개사 원문 대조 보정.
4. BigGo 서버 접근 우회 또는 대체 전사 소스 확보.
5. `records` 새 기록 추가 시 날짜 파일 + index.json 갱신 프로세스 유지.
6. 밸류체인 `연결` 체인 신규 종목의 실적 데이터 추가 검토: Cisco(CSCO)·POET·Tower(TSEM)는 EDGAR, InnoLight·Eoptolink·Accelink·TFC·폭스콘은 Eastmoney/MOPS 등록 가능 여부 확인 후 `financials/companies.csv`에 추가(Fabrinet과 동일 절차).
7. AI ARR 과거 일별 이력은 2026-10-18 이전은 06.ai 미공개(주간만) → 매일 누적으로 일별 구간을 늘려간다.
