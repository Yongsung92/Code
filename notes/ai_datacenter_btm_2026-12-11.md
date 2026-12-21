# AI 데이터센터 3대 BTM 사례 비교: Nscale Monarch · Nebius Vineland · SpaceX Colossus

- 작성일: 2026-12-11
- 주제: 계통 전력을 기다리지 않고 현장 천연가스 발전(BTM)으로 AI 데이터센터를 짓는 세 사례 비교
- 원문: `AI 데이터센터 3대 BTM 사례 비교 Nscale Monarch · Nebius Vineland · SpaceX Colossus.pdf`

## 핵심 결론

세 곳 모두 천연가스 현장 발전을 쓰지만 2026년 12월 현재 결과는 갈렸습니다.

- **SpaceX Colossus**: 가동 중이고 2026-11-29 계통(TVA 500kV)에도 연결
- **Nebius Vineland**: 무허가 발전 과징금·규제에 부딪힌 뒤 Bloom 연료전지로 전환해 가동 중
- **Nscale Monarch**: 허가 환경은 가장 우호적이었지만 자금 조달 문제로 2026-12-09 공사 일시 중단

핵심은 발전 기술(엔진·터빈·연료전지)이 아니라 **허가가 쉬운 주인지**, 그리고 **자본을 나눠 지는 구조인지**였습니다.

## 3사 비교

| 구분 | Nebius Vineland | Nscale Monarch | SpaceX Colossus 1·2 |
|---|---|---|---|
| 모델 | 코로케이션(DataOne 소유, Nebius 임차) | 수직통합(땅~GPU 모두 Nscale) | 자가 소유·자가 사용 |
| 위치 | 뉴저지 Vineland 107에이커 | 웨스트버지니아 Mason County 2,250에이커 | 테네시 Memphis + 미시시피 Southaven |
| 규모 | 약 300MW(IT 315MW를 Microsoft에 약정) | 첫 건물 460MW, 부지 잠재력 8GW+ | 약 1.5GW(C1 약 0.2GW + C2 약 1.3GW) |
| 주 발전원 | Bloom 연료전지 328MW | Caterpillar 가스 왕복동 엔진 2GW 계획 | 중소형 가스터빈 + 계통 |
| 계통 | 약 5MW | 없음(오프그리드) | C1 약 300MW, C2 TVA 500kV |
| 최종 고객 | Microsoft(5년 174억 달러) | Anthropic(최대 446억 달러) | 자사 Grok + Anthropic 일부 |
| 자금 구조 | 건물·발전소·GPU를 각기 다른 자본이 분담, 고객 선급금 | Nscale 단독, 최소 300억 달러 필요 | SpaceX 계열 자본 + GPU SPV 리스 |
| 현재 상태 | 가동·확장 중 | 2026-12-09 공사 일시 중단 | 가동 중, 2026-11-29 계통 연결 |
| 핵심 리스크 | 규제(해소 중) | 자금 | 규제·소송 |

## 사업 구조

- **Vineland**: DataOne이 땅·건물·전력을 확보하고 Nebius가 GPU를 설치·운영, Microsoft가 GPU를 사용합니다. 발전 설비는 IDF(Bloom 연료전지)가 별도 소유합니다. Nebius는 건물·발전소에 직접 자본을 넣지 않습니다.
- **Monarch**: Nscale이 2026년 3월 AIPCorp를 인수해 부지와 주 인증 마이크로그리드 지위를 확보하고, 발전 자회사까지 세웠습니다. 고객 유치 전에 모든 자본을 조달해야 하는 구조입니다.
- **Colossus**: 데이터센터는 CTC Property, 발전소는 MZX Tech가 소유하며 둘 다 SpaceX 자회사입니다. SpaceX는 2026년 2월 xAI를 인수했고, 외부 고객 임대는 부수적입니다.

## 규제·위치

- **Vineland(뉴저지)**: 환경정의법상 과부담 지역으로 신규 발전 허가가 어렵습니다. Caterpillar 가스엔진 62대(약 123MW)를 무허가 가동해 2026년 9월 약 107만 달러 과징금을 받았고, 이후 Bloom 연료전지로 전환했습니다.
- **Monarch(웨스트버지니아)**: 주지사가 AI 마이크로그리드 법제화를 주도한 가장 우호적인 환경입니다. 2026년 4월 건설 허가를 신청했고, 문제는 규제가 아니라 자금입니다.
- **Colossus(테네시·미시시피)**: 멤피스 터빈 논란 뒤 미시시피 Southaven 옛 Duke Energy 부지로 발전 설비를 옮겼습니다. 미시시피는 2026년 3월 사후 대기 허가를 냈고, 임시 터빈은 2027년까지 철거하기로 합의했습니다.

## 규모와 일정

- **Vineland**: 1동 IT 약 50MW가 2026년 초 가동된 것으로 추정됩니다. 나머지는 Bloom 연료전지 블록 단위로 올라오며 첫 블록은 2026년 10월 준비됐습니다.
- **Monarch**: 첫 460MW 건물은 2027년 말 가동 목표였으나, 최소 300억 달러 조달이 필요해 2026-12-09 공사가 멈췄습니다. Anthropic과 GPU 서비스 계약 4건(2033년까지 최대 446억 달러)이 있지만 공개된 최소 선급 조건은 없습니다.
- **Colossus**: C1은 2024년 가동(GPU 약 20만 개), C2는 2026년 1월 가동했습니다. C1은 4개월, C2는 91일 만에 첫 클러스터를 올렸습니다. 기존 공장·창고 개조가 속도의 핵심이었습니다.

## 발전원과 전력 구조

| 구분 | Vineland | Monarch | Colossus |
|---|---|---|---|
| 주 전원 | Bloom 고체산화물 연료전지 328MW(보장 약 250MW) | Caterpillar G3500 계열 왕복동 엔진, 2028년 상반기까지 2GW | 계통 300MW + Southaven 가스터빈(최대 약 1.24GW) + TVA 500kV |
| 임시 전원 | 무허가 Caterpillar 가스발전기 62대(약 123MW) | 없음 | Solar SMT-130 이동식 터빈(C1 최대 35대, C2 무허가 최대 27대) |
| 계통 연결 | Atlantic City Electric 약 5MW | 없음(오프그리드) | C1 MLGW·TVA 8MW→150MW→약 300MW, C2 2026-11-29 TVA 500kV |
| 백업 | 공개된 최종 설계 없음 | 배터리 저장 계획 | Megapack 150MW + SMT-130 15대, C2 Megapack 720대(약 2.8GWh) 추정 |
| 연료 | 기존 가스관 + LNG 저장탱크 | Marcellus 셰일가스 전용 배관 | 시 가스망 + Southaven 옛 발전소 가스 인프라 |

## 자금 조달

- **Vineland**: DataOne이 건물·부지, IDF가 17억 달러에 Bloom 발전소를 매입하고 Nebius에 10년 단위로 전력을 판매합니다. Nebius는 GPU를 자체 조달하고, Microsoft가 174억 달러 계약의 약 40%(약 70억 달러)를 선지급했습니다. Nebius는 전환사채·유상증자도 여러 차례 성공했습니다.
- **Monarch**: Nscale이 땅·전력·건물·GPU를 모두 부담합니다. 2026년 6월 말 부채 1.37억 달러가 9월 말 55억 달러로 늘었고, 1~9월 매출 3.08억 달러에 순손실 16.9억 달러를 기록했습니다. Nvidia의 잔존가치 보증은 협의 중이며 확정되지 않았습니다.
- **Colossus**: 2025년 약 200억 달러 조달 중 125억 달러 부채는 SPV가 지고, SPV가 Nvidia GPU를 사서 xAI에 5년간 리스하는 구조였습니다. SpaceX가 xAI를 인수한 뒤에는 SpaceX 계열 자본이 핵심입니다.

## 시사점

1. 왕복동 엔진 자체가 문제는 아닙니다. Enverus는 2026~2030년 미국 가스 BTM 신규 용량에서 엔진이 7.1GW로 가장 클 것으로 봅니다. Vineland는 허가 없는 가동이, Monarch는 자본이 문제였습니다.
2. **허가가 빠른 주가 경쟁력**입니다. 웨스트버지니아·미시시피는 자가발전을 받아들였고, 뉴저지는 연소 발전을 사실상 막았습니다.
3. **고객 계약보다 선급금이 중요**합니다. Vineland는 Microsoft 선급금이 있었지만, Monarch는 446억 달러 계약에도 선급 조건이 없어 은행을 설득하지 못했습니다.
4. **자본을 잘게 나눌수록 안전**합니다. 발전소는 인프라 펀드, 건물은 개발사, GPU는 클라우드 회사나 SPV가 맡는 구조가 유리합니다.
5. **계통은 결국 필요**합니다. Colossus는 브리지 전력으로 먼저 가동한 뒤 계통에 연결해 터빈을 줄이고 배터리 백업으로 바꿨습니다. 완전 오프그리드인 Vineland·Monarch는 발전 설비 고장·연료 공급 리스크를 스스로 집니다.

## 열린 질문

- Monarch가 2027년 1분기에 자금을 확보할 수 있는지
- Anthropic이 계약 해지권을 행사하는지
- Colossus 2가 임시 터빈 철거 뒤 어떤 설비로 백업을 유지하는지

## 출처

- 원문 PDF: `AI 데이터센터 3대 BTM 사례 비교 Nscale Monarch · Nebius Vineland · SpaceX Colossus.pdf`
- Nebius, Bloom, Measured AI, Cleanview, ENR, Earthjustice, WHYY, Blockspace, Epoch AI, Bloomberg, DCD
- PR Newswire(AAP), Power Engineering, The Next Web, TechCrunch, Mediapresser, explainx, Bloomberg Law, SiliconANGLE
- Tom's Hardware, The Register, Yahoo/WREG, Canary Media, Crypto Briefing, WSMV, E&E News, Gizmodo, Yahoo/Quartz, Argos Atlas, Enverus
