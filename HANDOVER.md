# 인수인계 문서 (Handover)

- 기준일: 2026-12-18
- 마지막 커밋: `2552557 dashboard: add records tab, AI/bio valuechain updates, earnings automation and financials refresh`
- 공개 대시보드: `http://54.117.165.207/dashboard.html`
- 저장소: 로컬 `C:\Users\kos47\Desktop\galaxybook5\code`

## 1. 프로젝트 개요

산업/투자 모니터링 데이터 수집 파이프라인과 단일 HTML 대시보드입니다.
프론트는 `dashboard.html` 한 파일(HTML+CSS+인라인 JS)이며, 데이터는 각 폴더의 CSV/JSON/텍스트를 정적 fetch로 읽습니다.

## 2. 폴더 구조

| 경로 | 역할 |
|---|---|
| `run.py` | 배치 실행기. 자동 `etf·dart·flow·macro·news·valuechain·financials`, 수동 `transcripts` |
| `sync.py` | 로컬 → Lightsail 공개 서버 미러 업로드 (`PATTERNS`) |
| `dashboard.html` | 대시보드 전체 (탭, 차트, 테이블, 인라인 JS) |
| `serve_dashboard.py` | 로컬 정적 서버 (`127.0.0.1:8791`) |
| `llm/` | OpenRouter 공통 클라이언트(`client.py`), 뉴스 프롬프트, 키 저장 도구 |
| `macro/`, `flow/`, `etf/`, `dart/` | 거시·수급·ETF·임원매수/IR 데이터 수집 |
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
python run.py financials           # 재무데이터 전체 증분 실행
python earnings/check_transcripts.py --ticker MU      # 전사 확인·재요약
python earnings/check_transcripts.py --dry-run       # 전사 유무만 확인
python earnings/summarize_earnings.py --ticker MU --date 2026-12-17 --publish --force
python serve_dashboard.py          # 로컬 대시보드
python sync.py                     # 로컬 상태 공개 반영
```

검증(수정 후 필수):
- `python -m py_compile <스크립트>`
- `dashboard.html` 인라인 `<script>` 추출 후 `node --check`
- Selenium 헤드리스로 실제 탭/표/차트 렌더링 및 JS SEVERE 0 확인

## 4. 대시보드 탭

현재 상단 탭 순서:
`모니터링 → AI 모니터링 → ETF 구성종목 비중 → 임원 장내매수 → 기업설명회 개최 → 밸류체인 → 학습 노트 → 기록 → 기업가/투자자 영상`

- **기업/산업 영상 탭은 제거됨**. 기업 영상 요약은 `youtube/companies/*/summary`에 두고 밸류체인 스크립트 열에 `YYYY-MM-DD · 영상` 탭으로 자동 병합된다.
- **기록 탭**: `records/index.json` 날짜 목록 + `records/YYYY-MM-DD.md` 본문. 새 기록은 날짜 파일에 추가하고 index에 등록.
- **AI 모니터링**: CAPEX, ARR(Anthropic+OpenAI 2사 합산, SpaceX 별도), RPO, OpenRouter.
- 모니터링의 **테마별 상대 주가 지수** 기본값: `1개월`, 12개 테마 모두 선택 상태.

## 5. 자동 배치 (서버 cron 06:00 KST)

서버 `/home/ubuntu/dashboard-batch/run_daily.sh` → `run.py --no-upload` → `news/summarize_daily.py` → 월요일 `news/summarize_weekly.py` → `publish_dashboard.py`.

자동 작업:
- `etf`, `dart`, `flow`, `macro`, `news`, `valuechain`, **`financials`**

### 실적/재무 자동 업데이트
- `valuechain/fetch_valuechain.py` → 시세·최근/다음 실적일 갱신.
- `earnings/fetch_transcript_status.py` → Motley Fool/BigGo에 전사 전문이 올라온 기업만 `earnings/transcript_status.json`에 `available:true` 기록. 대시보드 `요약 대기`는 이 파일 기준.
- `financials/fetch_financials.py` → 증분 갱신. 한국/미국은 최신 공시 식별자 변경 시, 대만/중국/홍콩/유럽은 `updated_at` 날짜가 오늘이 아니면 매일 재확인.
- 재무 숫자는 정기공시(10-Q/분기·사업보고서/MOPS/Eastmoney/ESEF) 공개 시점에 반영됨(보도자료 시점 아님).
- 실적 전사 요약은 완전 자동이 아님: 전사 게시 감지 후 `check_transcripts.py` 실행 시 다운로드·재요약. 임시요약(provisional) 로직은 폐기됨.

## 6. 데이터 소스 요약

### 밸류체인
- 체인: 테크 소프트웨어, 테크 하드웨어, 반도체 소부장, 반도체 후공정, 에너지, 우주/로봇/바이오, **바이오** 등.
- 바이오 체인 종목: DaVita, 나테라, 프로티나, 씨어스, 쓰리빌리언, 큐리오시스, 레비티.
- 중국 기업 16개는 유지(제거 후 복원).
- 실적 캘린더는 `티커+날짜` 기준 중복 제거. 같은 종목이 여러 분야에 중복 등록되어 있어도 하루 한 번만 표시.
- 52주 신저가 분류: 52주 최저가 대비 **20% 미만** 상승이면 `신저가`, 20~50% 미만은 `+xx.x%`, **50% 이상은 `–`로 숨김**.

### 재무데이터 (실적 탭)
- 한국 DART, 미국 SEC EDGAR, 대만 MOPS, 중국 A주/홍콩 Eastmoney, 유럽 ESEF(filings.xbrl.org).
- 일본 EDINET은 미구현.
- 미수집: 일본 24개(고유 티커), 독일 IFX/SMHN/LPK(ESEF 없음), ANT(첫 연차보고서 없음).
- 최근 보정: BKNG 당기순이익(대체 XBRL 태그), ETN/COHR/KLAC 영업이익(매출총이익−판관비·R&D) fallback.
- 남은 이슈: 부문별 매출 최신값 누락 11개, 부문 합계-매출 불일치 6개, 부문 정보 미보유 50개(대만·중국·홍콩·유럽 다수).

### 뉴스
- 테크: 하이퍼스케일러, 반도체, 메모리·HBM, 후공정·패키징, 전기부품, 소부장, 기판, 광통신, 통신장비, **클라우드·SaaS, 소프트웨어·플랫폼, 사이버보안, 핀테크·결제, 인터넷·커머스**, AI랩.
- 에너지, 우주/로봇/바이오(바이오: AI 신약개발, AI 의료진단, AI 헬스케어 모니터링, 디지털 헬스케어).
- 일간/주간 요약은 LLM(`llm/client.py`) 사용, 파일은 `news/summary/`.

## 7. 서버/배포 주의사항

- 서버 배치 코드: `/home/ubuntu/dashboard-batch`
- 공개 웹 루트: `/var/www/etf-dashboard`
- SSH 키: `.\\LightsailDefaultKey-ap-northeast-2.pem` (**커밋 금지**)
- 서버 `publish_dashboard.py`는 `sync.collect_files()` 패턴 기준으로 공개 미러링.
- `dashboard.html` 변경 시 로컬-공개 서버 SHA-256 일치 확인.
- `sync.py` 전체 업로드 전 `git status`/`git diff`로 범위 확인(무관한 변경 섞임 방지).
- BigGo Finance는 로컬에서는 접근되지만 서버 IP에서는 403 → 서버 배치의 전사 감지는 사실상 Motley Fool 중심, 로컬 `check_transcripts.py`에서 BigGo 보완.

## 8. 다음 작업 후보

1. 일본 EDINET 재무 수집 구현 (`financials/intl_jp.py`, companies.csv market=JP, EDINET API v2 키 필요).
2. 독일 3개사(IFX/SMHN/LPK) 및 ANT 재무 데이터 확보 방안 검토.
3. 부문별 매출 누락/불일치 17개사 원문 대조 보정.
4. BigGo 서버 접근 우회 또는 대체 전사 소스 확보.
5. `records` 새 기록 추가 시 날짜 파일 + index.json 갱신 프로세스 유지.
