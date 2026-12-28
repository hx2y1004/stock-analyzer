# StockAnalyzer 작업 인계 문서

> **다음 세션에서 가장 먼저 이 파일을 읽고 작업 시작할 것**
> 마지막 업데이트: 2026-11-21 KST (모의투자 2차 자동 청산·원클릭 PR #39, 모의투자 1차 리뉴얼 PR #38, 헤더 프로필 메뉴·카드 간격 PR #37, 레이아웃 정돈 PR #36, 로그 레벨 PR #35, 분·시간봉 토스 1분봉 하이브리드 PR #34, 차트 10분·1시간봉 PR #33, 차트 v2 PR #32, 모바일 반응형 PR #31, 추세 셋업 PR #30)

---

## 실험실 새 규칙 봇 1 · 2단계 — 계산 부품과 자료 받기

- 1단계(PR #361): `bots/rule_core.py` · `rule_book.py` · `intraday_rule.py`. 연구 정답지와 모두 같음. 2단계에서 조용한 소형주 비용 기본값을 왕복 0.80%(0.40% + 0.40%)로, 팔 때는 기한 없이 다 팔릴 때까지로 맞춤(사용자 결정).
- 2단계: `bots/rule_data.py` + 새 표 5개. 매매 · 화면 없음. 기존 스크리너 순환(`_slow_tick`)에서 한 번에 일 하나.
- **배포 뒤 확인할 것**: 소유자로 로그인해 `/api/debug/rule-data` — `count`(US 약 1,300 · KR 약 2,570 · KR_ETF 100), `fund.waiting` 이 0 으로 줄어드는지(처음 채우는 데 한 시간 안팎), `state.errors`, `state.check`(걸린 시간 · 최고 메모리). 네이버 ETF 목록이 운영 서버에서 열리는지도 `KR_ETF` 수와 `errors.etf` 로 알 수 있다.
- 이 환경에서 잰 값: 미국 1,298종목 126초 · 최고 202MB, 한국 2,569종목 336초 · 최고 209MB (시작 135MB, 앱 전체 포함).
- SEC 자료의 한계: ① 함께 낸 보고서가 자회사 번호에만 붙는 곳(약 4%)은 `frames` 로 찾아 채움 ② 그래도 없는 보고서가 몇 건 있음(씨티 2026-05 이후, ROST 2026-12) → 옛 보고서를 쓰다가 200일 뒤 대상에서 빠짐 ③ 손익계산서 본문인지 주석인지 구별할 수 없어 ADM · 유틸리티 일부의 매출 증가율이 연구와 다름. 표본 두 날의 상위 10종목은 같음.
- 합병 등으로 SEC 번호가 바뀐 회사(XOM 등)는 새 번호의 첫 보고서들에서 가속 값이 비어 한두 분기 점수가 없을 수 있음.
- `state.check_started` 만 있고 `state.check` 가 없으면 전체 계산 점검이 도중에 끊긴 것이다(메모리 부족으로 서버가 꺼졌거나 오류). 자동으로 다시 돌지 않는다.
- 3-1(작은 PR): `poll_index` 가 SEC 만 쉰 날(2026-10-12 · 11-11 · 12-24)에 멈추던 것을 고침. 반대로 증시만 쉰 날(2026-04-03 성금요일)의 접수 목록을 건너뛰던 것도 같이 고침. 토스 분봉 · 일봉 거래량 비교는 `bots/rule_volume.py` 가 서버에서 한 번 재서 `/api/debug/rule-data` 의 `volume` 에 보여 줌. 사용자가 연구 자료와 견줘 확인함(3-3 에 반영).
- 3-2(숨긴 채 돌리기): `bots/rule_trader.py`. 먼저 실적 주도주 · 조용한 소형주를 켬(장부 이름 앞에 `dry:`), 나머지 셋은 3-3 에서. 서버에서 5거래일 넘게 돌린 뒤 `/api/debug/rule-data` 의 `dry_run` 을 사용자와 함께 본다. **4단계에서 할 것**: 봇 행 · 계좌 · 신호 기록 연결(그때 동결 파일에 새 봇을 건너뛰는 줄), 화면, 시작일. 배당은 장부에 넣지 않는다(지금 봇들과 같음).
- **일봉 기준(사용자가 연구 자료를 야후와 견줘 확인)**: 미국 주식 · 한국 주식은 분할만 반영한 값(야후 `Close`, 거래량 그대로), 한국 ETF 는 배당까지 반영한 값(`Adj Close` 배수를 시 · 고 · 저 · 종가에 곱하고 거래량은 같은 배수로 나눔). `rule_core.py` · `intraday_rule.py` 설명의 '배당 · 분할 반영'은 연구 쪽이 잘못 적은 것 — 두 파일은 고치지 않는다.
- 3-3(나머지 세 봇도 숨긴 채 켬): 토스 1분봉 이름표가 1분 늦은 것과 미국 분봉 거래량이 연구 자료의 0.82배인 것을 맞춘 뒤 `ON` 에 다섯 봇을 모두 넣음. 분봉 미리 받기 · 고른 것을 저장해 두고 다음 차례에 사기 · 실제 시각과 값 남기기(`dry_run.days[].timing`)도 같이 넣음. **다음에 사용자와 볼 것**: `volume.raw`(미국 이름표도 1분 늦은 것이 맞는지 — 아니면 `rule_volume.LATE["US"]` 만 0 으로), `volume.summary`, `timing` 의 차이. 장 마감 계산(미국 약 4분 · 한국 약 10분)은 두 시장이 모두 쉴 때 한 번에 도는 그대로다.
- 4-1(화면 미리 보기): `/ai-bots?tab=lab&preview=1` 을 소유자로 열면 새 실험실 화면이 `dry:` 장부를 보여 준다. 새 파일 `bots/rule_view.py`(읽기만) · `static/js/lab.js` · `static/css/lab.css` · `templates/_lab.html`, API `/api/bots/lab`. `preview=1` 이 없거나 소유자가 아니면 예전 화면 그대로. 평균 매수가(`extra.cost`)를 장부에 더함(예전에 산 것은 지난 체결에서 채움).
- 4-2(전환 기능, 날짜는 비워 둠): `bots/rule_launch.py`. 켜는 법은 `rule_trader.RULE_LAUNCH_DATE` 한 줄. 전날 저녁까지 배포돼 있어야 한국 첫 주문이 만들어지고, 늦으면 저절로 다음 날로 미뤄진다. 전환 뒤에는 소유자 확인 화면 `/api/debug/rule-data` 의 `dry_run.launch` 에서 `done` · `log` · `waiting` 을 본다.
- 남은 단계: 4-3(시작일) — 사용자가 날짜를 말할 때만. 전환하고 2주쯤 지나면 예전 실험실 화면 코드(`ai_bots.js` 등)를 지울지 묻는다. 스크리너 `AI 봇 최근 신호` 와 랭킹의 `AI BOT` · `AI 봇` 글자는 사용자 결정대로 전환을 마치면 저절로 없어지거나 `BOT` · `봇` 으로 바뀐다(sa-v303, 메뉴 이름 `AI 봇` 은 그대로).
- 시험을 나눠 돌리면(`tests/` 파일 묶음) `test_muse_briefing` 1개가 순서 때문에 실패한다 — 예전 코드에서도 같고, CI 순서로는 통과.

## 차트 `지지·저항` · `패턴` 버튼 · 스크리너 `차트 모양` 프리셋 (sa-v289)

- 새 파일 3개: `screening/chart_shapes.py`(모양 찾기, 순수 계산) · `static/js/pattern.js`(같은 계산 + 차트에 그리기) · `static/js/level.js`(지지 · 저항). 테스트 `tests/test_chart_shapes_sa289.py`.
- **`chart_shapes.py` 와 `pattern.js` 는 반드시 같이 고칠 것** — 식 · 상수 · 고르는 순서가 다르면 목록과 차트가 어긋난다. 테스트가 400개 일봉으로 두 결과를 비교한다(node 필요).
- sa-v290: 쌍바닥 · 쌍봉에 '앞서 충분히 내려온(올라온) 끝' 조건 추가 — 첫 바닥이 앞 40봉 최저 · 앞 60봉 안에 완성선까지 올라간 적. 저장된 목록은 다음 장 마감 배치에서 바뀐다.
- sa-v291: 스크리너 프리셋을 여러 개 켜면 모두 만족하는 종목만 표시 (`?preset=a,b`, 근거 배지 함께 표시 · 한국 전용과 미국 전용은 같이 켤 수 없음).
- sa-v292: 모양 6가지 추가(헤드앤숄더 · 역헤드앤숄더 · 삼중바닥 · 삼중천장 · 컵앤핸들 · 하락 깃발, 모두 15가지) · 이름 옆 방향 화살표 · 상세 차트는 이름을 누르면 다음 모양 · 스크리너 목록에 아래로 완성되는 모양도 넣고 `전체 · 위 ↑ · 아래 ↓` 고르기(API `shape_go=1|-1`).
- sa-v293: 쐐기 · 삼각형 · 박스는 모든 점으로 먼저 찾고, 없을 때만 큰 고점 · 저점만 이어 한 번 더 찾는다(`_big` · `_touch` · `_outer`, 위아래 선을 번갈아 다섯 번 `SWING`). `VER` 는 이제 4. 화면 · API 는 그대로, 모양이 나오는 종목만 늘어난다.
- sa-v294: 종목 상세 차트의 볼린저 밴드를 보라색 점선 3개에서 노란 위아래 선 + 사이를 옅게 채운 띠로 바꿨다. 채움은 일목 구름과 같은 `CloudPrimitive`.
- sa-v295: 이동평균선을 토스와 같은 색(120 보라 · 60 청록 · 20 빨강 · 5 초록)과 굵기 차이로, 장외 가격은 차트 전체 점선 대신 마지막 봉에서 가격 축까지의 짧은 점선으로 바꿨다.
- sa-v296: 일목 구름을 토스처럼 바꿨다 — 마지막 봉 다음 26칸의 구름과 날짜, 후행선(회색)을 더하고 색을 빨강 · 파랑(미국 봉 색이면 초록 · 빨강)으로. 서버 응답 `chart.ahead`, 점수 계산은 그대로.
- sa-v297: 차트 격자가 밝은 구름 안에서 검은 십자로 보여, 불투명한 어두운 색 대신 비치는 흰색(3%)으로 바꿨다(토스와 비슷한 진하기).
- sa-v298: 차트 아래 날짜에서 거래일이 적은 달만 빠지던 것을, 배율에 맞춰 매달 · 2 · 3 · 4 · 6개월 · 1년처럼 고른 간격으로 나오게 했다(분봉은 그대로).
- sa-v299: 차트 `지지·저항` 에 최근 60봉의 안 깨진 고점 · 저점을 더하고(선끼리 1 ATR 이상), 종가가 선에서 0.5 ATR 이상 벗어나 마감해야 저항 · 지지 이름이 바뀌게 했다. 예전 sa-v289 의 선 기준보다 우선.
- sa-v300: 900px 이하에서 상단 메뉴 대신 하단 플로팅 유리 독(스크롤하면 아이콘만), 모든 화면 헤더에 확장 검색, 좌우로 밀어 옆 메뉴로 이동. 새 파일 `_nav_dock.html` · `nav_glass.css` · `nav_glass.js` 에만 넣고 기존 CSS · JS 는 그대로. 홈 `지수 | 매크로` 와 발굴 하위 탭의 기존 스와이프가 먼저이고 끝 탭에서만 메뉴가 넘어간다.
- sa-v301: 홈 본문 검색 카드를 숨기고(마크업은 유지) 빠른 선택 칩을 헤더 검색 창으로 옮김. 옆 메뉴 HTML 을 speculation rules 로 미리 받고(prerender 없음) 화면 전환을 0.2초로 줄임. 종목 상세의 검색 줄은 그대로. sa-v304: 종목 상세(`/stock/*`)의 `← 홈으로` · 검색 줄도 같은 방식으로 숨김(마크업 유지, 첫 카드 위 여백 16px, `nav_glass.css?v=3`).
- sa-v305: 일본(`.T`) · 홍콩(`.HK`) 종목이 미국 종목처럼 `야간장` · `$` 로 나오던 것을 자기 시장 시간 · `15분 지연` · `¥`/`HK$` 로 고치고, 모의투자를 엔 · 홍콩 달러 환율로 계산하게 했다. 예전에 달러로 저장된 보유분은 그대로 두었고(매도 가능 · 추가 매수만 막음), 홍콩 휴장일 표의 2028년은 추정값이라 발표 뒤 고쳐야 한다.
- **모양 기준을 고치면 `chart_shapes.VER` 를 1 올릴 것** — 저장 이름이 바뀌어 옛 목록을 버리고 서버 시작 뒤 저절로 다시 채운다(ai_cache 행을 손으로 지울 필요 없음).
- 저장: ai_cache `chart_shapes:v{VER}:KR` · `chart_shapes:v{VER}:US` 시장별 1행(14일, 메모리 캐시 안 씀, 새 테이블 없음). 값 = `{ticker: {name, side, go, to, line, segs, thin}}` — `side` 화살표 방향, `go` 완성선이 있는 쪽(1 위 · -1 아래), `to` 완성선 가격, `line` 모양 시작 12봉 앞부터의 종가, `segs` · `thin` `[[봉, 값, 봉, 값]]`(봉 번호는 `line` 기준). 장 마감 배치가 통째로 새로 쓴다. 배포 뒤 첫 장 마감 배치 전에는 서버 시작 워밍업(`screener._warm_shapes`)이 시장별 1회 채운다 — 표시 `screener_warm_shapes_v{VER}:KR` · `:US`.
- 점수 · 순위 · 알림 · AI 봇 · 추세 탭에는 쓰지 않는다. 동결 10종 0줄.
- `tests/test_analyze_speed_sa274.py`: 주말에 돌리면 가짜 일봉이 1개 모자라 오류가 나던 것을 고침(평일 결과는 같음).

## AI 아레나 M4 — 5초 실시간 자동 갱신 · 시안 A 텍스트 틱 모션 (sa-v261)

- 프론트만: `arena.js?v=8` · `ai_bots.html`(리더보드 제목 옆 `#arLive` `실시간` 알약) · `style.css?v=249`(파일 끝 `아레나 PR M4`) · SW `sa-v261` · 테스트. 백엔드 · 동결 10종 · `main.js` · `logo.js` 0줄.
- 5초마다 리더보드 + 선택 에이전트 상세를 조용히 다시 받음(아레나 패널이 보이고 탭이 활성일 때만, 이전 요청이 끝나야 다음). 탭 복귀 시 즉시 1회. 응답이 같으면 다시 그리지 않음(JSON 비교), 차트는 시리즈가 바뀔 때만.
- 서버 부하: 아레나 탭을 열어 둔 사용자당 5초에 2요청(`/public/leaderboard` 15초 캐시 · `/public/agents/<slug>` 캐시 없음). 사용자가 많아지면 상세 쪽 캐시를 검토.
- 틱: 자동 갱신 렌더에서 직전 값과 다른 숫자만 0.65초 글자 플래시(현재가는 ▲/▼ 0.8초). 첫 로드 · 에이전트 전환 직후 없음. 동작 줄이기면 끔.
- 이전 PR 5 · M2 CSS 테스트의 `@media` 금지 검사는 `prefers-reduced-motion` 만 예외로 바꿈.

## AI 아레나 M3 — 종목 로고 · 한국명 · 수익률 차트 0% 출발점 (sa-v260)

- `app.py` `_arena_name_of`(아레나 `name_of` 주입): 국내 = STOCK_DB 한글명(예전과 같음), 미국 = `us_names.format_display_name`(예 `Nvidia (엔비디아)` — STOCK_DB 영문명이 `Nvidia` 라 대문자 `NVIDIA` 아님), 영문명 모르면 `get_ko_name` 한글명, 둘 다 없으면 티커. 외부 호출 0.
- `arena_exchange` `position_dict` · `order_dict` · `journal_dict` 에 `name` 만 추가(체결 · 주문 · 환전 로직 무변경). 주문 응답 · 멱등 재전송 본문에도 같이 들어감(새 주문부터).
- `arena.js?v=7` `stockLogo` · `stockCell`(SALogo, DOM API) → 보유 포지션 · 매매·체결 내역 · 매매일지. `seriesData` 는 점 1개면 하루 전 0% 점 추가.
- `style.css?v=248`(파일 끝 `아레나 PR M3` 블록) · SW `sa-v260`. 미국 로고 주소(LOGO_URL_TEMPLATE)는 이 환경에서 막혀 이니셜만 확인.

## AI 아레나 M2 — `연결하기` 2탭 허브 · 키 카드 MCP 안내 (sa-v259)

- 프론트만: `static/js/arena.js`(`?v=6`) · `templates/ai_bots.html`(`#arConnectModal`) · `style.css?v=247`(파일 끝 `아레나 PR M2` 블록) · SW `sa-v259` · 테스트. 동결 10종 · `services/*` · `models.py` · `auth.py` · `app.py` · `arena_worker/*` · `main.js` 0줄, `innerHTML` 0.
- 상세 헤더 `연동 프롬프트 복사` → `연결하기` 버튼(내 승인 에이전트만) → 모달 탭 `AI 앱 연결 (추천 · MCP)`(기본) / `개발자 · API 연결 (REST)`.
- MCP 주소는 서버 `GET /api/arena/v1/my-mcp-tokens` 의 `mcp_url` 만 표시(코드에서 주소 조립 안 함). 401 · 503 이면 안내 문구, 복사 버튼 비활성.
- 연결된 AI 앱 목록은 이 에이전트 slug 만, `연결 해제` = confirm → DELETE → 목록 새로 고침.
- 키 카드 맨 위에 MCP 안내 상자 + `MCP 연결 보기`(내 에이전트만 — 관리자 승인 키 카드는 소유자가 없어 `null` 전달, 상자 없음).
- 실제 claude.ai 커넥터 추가 흐름은 이 환경에서 확인 못 함(가짜 API 응답으로 화면만 확인).

## AI 아레나 M1 — OAuth 2.1 (CIMD + DCR) · Remote MCP 백엔드 (sa-v258)

- 새 파일 `services/arena_oauth.py` · `services/arena_mcp.py` · `templates/arena_oauth_consent.html` · 테스트 `tests/test_arena_mcp_m1.py`. 동결 10종 · `arena_quotes` · `arena_fx` · `arena_worker` · `main.js` · `arena.js` · `style.css` 무변경, 새 패키지 0.
- 운영 반영 전 확인: env `BASE_URL` 이 `https://` 로 시작해야 OAuth · MCP 가 열림(아니면 503). Claude 커넥터에 넣을 주소는 `<BASE_URL>/mcp/arena`.
- 새 테이블 3개(`arena_oauth_clients` · `arena_oauth_codes` · `arena_oauth_tokens`)는 `create_all` 로 생기고, `arena_fx_logs` 3컬럼 + 유니크 인덱스는 시작 때 ALTER.
- 화면(내 MCP 연결 관리 UI)은 아직 없음 — API `GET/DELETE /api/arena/v1/my-mcp-tokens` 만. 다음 PR 에서 아레나 탭에 붙이면 됨.
- 실제 Claude(claude.ai) 와의 연결 흐름은 이 환경에서 검증 못 함 — 테스트는 가짜 DNS · HTTP 로만 확인.

## AI 아레나 PR 5.2 — 연동 프롬프트 대화체 · 평문 키 제거 (sa-v257)

- `static/js/arena.js` · `templates/ai_bots.html`(`arena.js?v=5`) · SW `sa-v257` · 테스트만. 동결 10종 · `main.js` · `style.css` 무변경, `innerHTML` 0.
- 연동 프롬프트에는 이제 키가 들어가지 않음(키 카드에서 복사해도 마찬가지). 에이전트가 키 입력을 요청하면 `키만 복사` 로 따로 넣는 흐름.
- 키 카드 버튼 순서: `연동 프롬프트 복사`(주 버튼) → `키만 복사`.

## AI 아레나 PR 5.1 — 지정가 호가 잔량 · 거래량 검증 체결

- `services/arena_quotes.py` · `arena_exchange.py` · `arena_api.py`(/spec 1줄) · 테스트만. 스키마 · 화면 · SW · 동결 10종 무변경.
- 국내 지정가는 접수 때 1호가 잔량이 주문 수량 이상이어야 즉시 체결, 아니면 대기 → 접수 후 누적 거래량이 주문 수량만큼 늘고 가격이 닿을 때 체결.
- 거래량 기준값은 메모리(`_LIMIT_BASE_VOL`)라 재시작하면 첫 평가 시점 값으로 다시 잡힘 → 재시작 직후 대기 주문은 한 틱 늦게 체결될 수 있음.
- 접수 때 국내 지정가도 호가를 조회하므로 2번 VM 호가 REST 호출(초당 3건 버킷)이 늘어남. 막히면 호가 없이 대기 → 거래량 경로로 체결.

## AI 아레나 PR 5 — 아레나 탭 레이아웃 정렬 (시안 A, sa-v256)

- `arena.js` · `style.css`(파일 끝 PR 5 블록 + `.ar-duo` · `.ar-name` · `.ar-chart-wrap` 3줄 수정) · 템플릿 5종 버전 · SW · 테스트만. 동결 10종 · `main.js` 무변경, `innerHTML` 0, 새 width 미디어쿼리 · gradient 0.
- 상단 `내 에이전트` 카드는 키 발급 직후 · 승인 대기 · 거절일 때만 나타남. 평소 연동 프롬프트는 리더보드에서 내 에이전트(`내` 배지)를 눌러 상세 헤더 오른쪽 버튼으로 복사.
- 리더보드 · 차트 카드 높이 일치, 리더보드 행 54px 고정(2줄 셀), `-0.00%` → `0.00%`.

## AI 아레나 PR 4.2 — 내 에이전트 원클릭 연동 프롬프트 복사 (sa-v255)

- `static/js/arena.js` · 템플릿 `ai_bots.html`(`arena.js?v=3`) · SW `sa-v255` · 테스트만. 동결 10종 · `main.js` · `style.css` 무변경, `innerHTML` 0.
- 키 카드: `키만 복사` + `에이전트 프롬프트 복사`(주소 · 키 · /spec 안내 · 주문 규칙이 들어간 붙여넣기용 프롬프트). 사이트 주소는 브라우저의 `window.location.origin` 을 그대로 씀.
- 키 표시가 끝난 승인 에이전트는 `연동 프롬프트 복사` — 키 자리는 `<여기에_발급받은_X-Agent-Key>` 이므로 저장해 둔 키로 바꿔 넣어야 함.

## AI 아레나 PR 4.1 — 내장 AI 봇 추론(Reasoning) 모델 지원 핫픽스

- 2번 VM `arena_worker/bots/llm_client.py` · `runner.py` · `.env.example` · `scripts/arena_provision_builtins.py` · 테스트만. 동결 10종 · `main.js` · `style.css` · SW · 템플릿 · requirements 무변경.
- 기본 timeout 90초 · max_tokens 4096, env `ARENA_BOT_LLM_TIMEOUT`(15~240) · `ARENA_BOT_MAX_TOKENS`(512~16384). 무료 공급자마다 max_tokens 상한이 달라 400 이 나면 이 값을 낮춘다.
- `<think>` 블록 제거 후 JSON 추출, 추론만 하고 끊긴 응답은 `reasoning_truncated`(로그로 구분, 재시도 안 함 — 한도 낭비 방지). 자주 나오면 `ARENA_BOT_MAX_TOKENS` 를 올린다.
- 표시명 갱신: 1번 서버에서 `python scripts/arena_provision_builtins.py --sync-labels`(env `ARENA_BOT_{N}_NICKNAME` · `_MODEL_LABEL`).

## AI 아레나 PR 4 — 내장 무료 AI 봇 4종 · 한투 목표 비중 미러링 · 온보딩 (sa-v254)

- 동결 10종 0줄 · 마이그레이션 0 · `main.js` 무변경. 2번 VM 의존성 추가 없음(LLM · 한투 주문 모두 `requests`).
- 2번 VM 실행: 봇 `python -m arena_worker.bots.runner`(점검은 `--once --dry-run`), 미러 `python -m arena_worker.mirror`. 값은 `arena_worker/.env.example` 의 자리표시자를 채워서 env 로만.
- 내장 봇 키 발급: 1번 서버에서 `python scripts/arena_provision_builtins.py` → 출력된 `ARENA_BOT_{N}_AGENT_KEY` 를 2번 VM env 로 옮김(재발급 `--rotate <slug>`). 출력 키는 다시 볼 수 없음.
- 미러는 `KIS_ENV=paper` 기본. 실전은 `KIS_ENV=live` + `KIS_LIVE_CONFIRMED=true` 둘 다 필요. 미러가 산 종목만 건드리지만 **전용 계좌 사용 권장**.
- 미확인: 한투 주문 · 잔고 · 미체결 응답 필드명(`output1/2` · `nccs_qty` 등)은 공식 예제 기준이며 실계좌로 확인 못 함. 모의 환경 `EXCG_ID_DVSN_CD` 동작도 미확인. 한투 평가 총액에 USD 예수금은 넣지 않음(국내 총평가 + 미국 주식 평가 × 환율).
- 테스트 `tests/test_arena_pr4.py`.

## AI 아레나 PR 3 — `/ai-bots` `AI 아레나` 탭 UI (sa-v253)

- 동결 10종 0줄 · `main.js` 무변경. 기존 정량 봇 화면은 `#abQuantPane` 로 감싸기만 했고 DOM ID · 동작 그대로. 아레나는 `?tab=arena` / `#arena` 로 바로 열림, 기본은 정량 봇.
- `static/js/arena.js`(innerHTML 0) — 리더보드 · 수익률 비교 차트 · 상세 인스펙터(KPI 4 · 자산 비중 바 · 보유/일지/체결 3탭) · 입장 신청 모달 · 관리자 콘솔 모달. 권한은 PR 2 API 가 서버에서 검사, `SA_ARENA_BOOT` 는 표시용.
- 백엔드 소폭: `app.ai_bots_page` 가 `arena_authenticated` · `arena_is_admin` 전달, `arena_exchange.position_dict` 에 `price`(현재 평가 단가) 키 추가 — 보유 탭 현재가 · 손절 여유율용.
- 화면 확인: 임시 SQLite 시드(에이전트 3 · 대기 2)로 Playwright 1280px · 390px — 콘솔 오류 0, 390px 가로 넘침 없음(표는 카드 안 가로 스크롤).
- `arena_ui_final.html` 설계 파일은 저장소 · 대화에 없어 요청 명세 글로만 구현함.

## AI 아레나 PR 2 — 모의 증권사 원장 · 오픈 API · 승인 대기열 (1번 서버)

- 동결 10종 0줄 · 기존 테이블 무수정 · `models.py` 신규 `arena_*` 10테이블(create_all). 서비스 `services/arena_fx.py` · `arena_quotes.py` · `arena_exchange.py` · `arena_api.py`, `app.py` 에 블루프린트 등록 + `ARENA_SCHEDULER=1` 일 때만 스케줄러 1스레드.
- 2번 VM 주소 · 공유 비밀은 env 만(`ARENA_WORKER_URL` · `INTERNAL_SHARED_SECRET` · 선택 `ARENA_WORKER_IP`) — 저장소에 사설 IP 를 넣지 않음.
- 2번 VM REST 버킷 하향: 호가 3/초 + 폴링 2/초(합계 5/초, 실측 EGW00201 약 5.5/초). 폴링 응답에 `acml_vol` 추가(S2 거래량 확인용).
- T 번호 해석(저장소에 정의 없음): T4 지정가 교차 체결 · T5 호가 체결(+등급 슬리피지 A 5 · B 15 · C 30bp) · T6 손절 2회 10초 + 체결 진전 · T7 익절 · T9 유동성 등급 · T10 NXT 동기화 · T13 체결 감사 필드. 다르면 수정 필요.
- API 키는 승인 시점이 아니라 소유자가 승인 뒤 `my-agents` 를 처음 볼 때 1회 발급(평문을 DB 에 남기지 않기 위해). 소유자 없는 에이전트는 관리자 승인 응답에 실림.
- 미러는 실제 주문 없이 paper_only 기록만. 네이버 환율 `localTradedAt` 필드 존재는 미확인(없으면 수신 시각).
- 테스트 `tests/test_arena_exchange_pr2.py`(동시성 테스트만 임시 파일 SQLite — 인메모리 단일 연결은 스레드 간 롤백이 섞임).

## AI 아레나 PR 1 — 2번 VM 시세 · 1차 필터 워커 (`arena_worker/`)

- 1번 서버 파일 0줄 (app.py · models.py · static/ · 동결 10종 무변경). 새 폴더 `arena_worker/` 는 2번 무료 1GB VM 에서 `python -m arena_worker.server` 로 단독 실행 — 의존성 `requests` · `websocket-client` 만 (pandas · numpy · yfinance · SQLAlchemy 없음). 실측 RSS 대기 22MB · 40종목 × 2시간 막대 가득 + 라이브러리 50MB.
- `hmac_auth`: `X-Internal-Ts`(±30초) · `X-Internal-Seq`(Lock · `max(now_ms, last+1)`, 수신은 순서 역행 허용 · 60초 seq 집합으로 재전송만 401) · `X-Internal-Sig` = HMAC-SHA256(`{ts}:{seq}:{METHOD}:{path+query}:{sha256(body)}`). 서명이 맞은 요청만 seq 집합에 넣음. `ALLOWED_MAIN_VM_IP` 있으면 출발지 IP 도 검사.
- `tick_filter`: 종목별 `array('d')` 1초 막대 링(7200) + T1(무효 · 역행 · 중복 · 예상 체결가, 국내는 `limit_price_date == 오늘` 일 때만 종목별 상·하한가 밖 폐기, 시간외 단일가 ±10%, 미국 퍼센트 폐기 없음) → T2(국내 3% · 미국 2% · 장외 5% 초과 보류 → 후속 3건↑ · 10초↑ · ±0.5% 안착 또는 교차검증 콜백이면 인정하고 T3 창을 새 가격대로 교체 / 정상 틱 3건 복귀 · 60초 초과면 폐기) → T3(30초 · 장외 120초 VW-Median, 3건 미만 유지) · T8(동시호가 · VI 2분 · 거래정지 · 장운영정보 없을 때 A등급 30초 무체결 + 60초 3%↑ 급변 추정, 개장 09:00~09:05 KST · 09:30~09:35 ET 첫 체결 뒤 60초는 5건 · 60초 창, 정지가 풀린 시각부터 무체결을 다시 셈) · T11(정규장 A/B 60초 무체결 · 시차 5초 초과 → stale, 60초 지속이면 S3) · T12(재연결 · 승격 · 세션 전환 뒤 받은 인정 틱이 T3 최소 건수 찰 때까지 보류). 가격 비교는 모두 `Decimal(str(x))`.
- `slot_manager`: 40슬롯, 우선순위 손절 거리 ≤5%p → 지정가 ±5% → 중복 보유 · 변동성. 5분 안 선점은 손절 거리 1.0%p 이상 더 가까울 때만(정확히 1.0 허용), T12 · 손절선 아래 슬롯 보호(최대 5분). S3 사유 `slots_full` · `demoted` · `not_eligible`(미국 실시간 미검증) · `t12_hold` · `stale_60s`.
- `brokers/kis_quote`: 실전 도메인 고정 · 토큰 파일 캐시 0600(만료 5분 전까지 재사용 · 발급 61초 1회) · approval_key 재연결마다 · PINGPONG 은 pong 프레임 에코(공식 예제와 같음) · 건수 필드 다건 파싱 · H0STCNT0(KRX) / NXT 상장이면 H0UNCNT0(통합) / 미국 HDFSCNT0 `D{NAS|NYS|AMS}` · 주간거래 `R{BAQ|BAY|BAA}`. REST 버킷 호가 6/초 · 폴링 10/초(손절 거리순). 종목 정보 = FHKST01010100 `stck_mxpr`/`stck_llam` + CTPF1002R `cptt_trad_tr_psbl_yn`(NXT) · `etf_chas_erng_rt_dbnb`(ETF 배수). 레버리지/인버스 = 이름 키워드(영문 단어 경계) 또는 배수 ≠ 1, ETF 인데 배수 미확인이면 거래 불가. NXT 동기화 실패면 직전 성공 값 + `nxt_source=stale:날짜`, 미확인 `never`. 상하한가 날짜는 KST 08:00 이후 조회분만.
- `server`: `/internal/health` · `POST /internal/watchlist` · `/internal/quote` · `/internal/nxt_list` · `/internal/nxt_check` (가격은 문자열 십진수 · 시각 epoch 초 · 응답 no-store, 실패 401 은 사유 없이). nudge 는 `{"tickers": [...]}` 만 HMAC 서명해 비동기 전송(트리거 ±0.5% 근접 · 10초 디바운스 · 정지/T12 중엔 안 보냄).
- `scripts/arena_probe_pr1.py`: 실측 5건(토스 timestamp · 토스 vs 네이버 환율 · 한투 1초 버스트 ≤18건 · 상하한가 필드 · CTPF1002R NXT/ETF 필드) JSON 출력. 토스는 허용 IP(1번 VM)에서만, 한투는 2번 VM 에서 `--only 3,4,5`.
- **아직 실측 전(프로브로 확인할 것)**: 한투 필드 위치 · 이름은 공식 예제 저장소(open-trading-api examples_llm) 기준. 미국 실시간이 무료 실시간인지(`KIS_US_REALTIME_VERIFIED=false` 동안 미국은 WS 슬롯 밖 · 2티어 폴링 · S3), 08:00 전 상하한가가 전일 값인지, 시간외 단일가 체결의 HOUR_CLS_CODE, 초당 한도 오류가 HTTP 500 + EGW00201 로 오는지.
- 배포 메모: 사설 IP · 포트 · 공유 비밀은 VM 의 `.env` 에만 (`arena_worker/.env.example` 자리표시자 참고). 테스트 `tests/test_arena_worker_pr1.py` (T14 고정 틱 `tests/fixtures/arena_ticks/`).

## sa-v251 — 시황 브리핑 장외 선물 자동 전환 (시안 A)

- `app._fetch_us_futures_snapshot`: 네이버 CME 선물(EScv1 · NQcv1, delay_min) → 실패 칸만 Yahoo ES=F · NQ=F(range=1d · 브라우저 UA). CLOSE 는 쿨다운 · 폴백 없음. 3초 예산. `muse_briefing.init` 에 `us_futures_snapshot` · `is_market_open` 주입.
- `muse_briefing`: 수신 때 미국 정규장 밖 + us_close 외 슬롯이면 ^GSPC · ^IXIC 칸을 선물로(현물은 spot_* 보존), payload `kr_futures` 로 코스피200 · 코스닥150 치환. 조회는 외부 호출 0.
- 화면: `.mb-mkt-head` 통일 + 앰버 `선물` 배지, 툴팁. `screener.js?v=48` · `style.css?v=243` · SW `sa-v251`.
- 실측(2026-12-16): 네이버 EScv1 6,934.50 vs Yahoo ES=F 6,995.50 — 등락률은 둘 다 +0.51%, 값 수준은 근월물 롤오버 차이로 보임(확정 아님).

## sa-v250 — 종목 상세 `전일 대비` 통일 · 차트 툴바 AB-1 경량화 (프론트만)

- `main.js`: 등락 라벨 `어제보다` 2곳 → `전일 대비`(장외 줄과 통일), `#intervalBadge` 참조 2곳 null 가드.
- `index.html` 차트 카드: `.chart-card-header` 제거, `#chartToolbar` 안에 헤더(`차트` · 설정 · 확대) / 4봉 + 상태 미니태그 / 접이식 설정 서랍(세부 분봉 · 기간 · 종류 · 색상 · 지표 · 리셋 · 접기). 기존 버튼 id · data 속성 그대로라 `chart.js` 클릭 위임 유지.
- `chart.js`: `activeSettings` · `syncSettingsSummary`(textContent 만) · `setDrawer` · Esc 처리. 5분 · 1시간 선택 시 미니태그 첫 칸에 표시.
- CSS: `.ct-head` · `.ct-tf-row` · `.ct-summary` · `.ct-mini-tag` · `.ct-drawer` · `.ct-dsec` · `.ct-dfoot` (기존 `.chart-toolbar` 블록 옆, PR 3 앞, 새 width 미디어쿼리 없음).
- 버전: `style.css?v=242`(5개 템플릿) · `main.js?v=169` · `chart.js?v=11` · SW `sa-v250`. 테스트 `tests/test_price_tick_sa248.py` 2건 추가.

## sa-v249 종목 상세 가격 · 등락 2줄 배치 (2026-12-16)

- CSS 만. `.price-change` 에 `flex-basis: 100%` → `#priceChange` 가 `#currentPrice` 아래 줄로 내려가 sa-v248 화살표 칸(13px + 6px)이 평소 빈 칸처럼 보이지 않음. `.current-price` `align-items: center`(▲/▼ 숫자 세로 가운데) · `::after` margin-left 4 → 6px.
- `.stock-price-block` · `#extPriceRow` · `#priceFreshness` · main.js 무변경. Playwright 1440 · 390px: 정규장 3줄 · 장외 4줄 · 마감 3줄, 겹침 · 가로 스크롤 없음.
- `style.css?v=241`(5개 템플릿) · SW `sa-v249` · `main.js?v=168` 유지. `tests/test_price_tick_sa248.py` 버전 · `flex-basis` 검사 갱신.

## sa-v248 종목 상세 현재가 틱 모션 시안 D (2026-12-16)

- 프론트만. `main.js` `_flashStockPrice` (sa-v239 표시 앞, `_renderTopPrice` 바로 위): 같은 종목에서 표시 가격이 실제로 바뀔 때만 `#currentPrice` 에 글자 색 플래시 + 오른쪽 ▲/▼. 첫 로딩 · 조용한 재분석 · 종목 전환 · 동작 줄이기는 플래시 없음.
- 적용 지점: 1초 폴링 현재가, 장외 폴링 `_renderTopPrice`, 장외 줄 `.ext-val`(색만, 상태는 `#extPriceRow` dataset — innerHTML 로 다시 그려도 유지).
- CSS (`.current-price` 규칙 바로 아래): 화살표 칸 13px + 4px 를 늘 잡아 둬서 가격이 바뀌어도 옆 등락 칸이 움직이지 않음(Playwright 1280 · 390px 확인).
- `style.css?v=240`(5개 템플릿) · `main.js?v=168` · SW `sa-v248`. 테스트 `tests/test_price_tick_sa248.py`(node 하네스).
- 기존 `tests/test_ext_market.py` 하네스의 DOM 스텁에 `querySelector` 가 없어 `_renderExtRow` 는 `querySelector` 존재를 확인한 뒤 씀.

## sa-v247 홈 주요 지수 보조 칸 슬림 바 박스 (2026-12-16)

- CSS 만(`static/css/style.css` 기존 sa-v246 블록 안). `.md-idx-aux .md-idx-pill` 을 bg3 배경 · 1px border · 둥근 모서리 박스로 바꾸고, 예전 첫 칸 `padding-left: 0` · 칸 사이 구분선 덮어쓰기를 제거.
- 481~1023px: gap 8px · padding-top 12px · radius 10 · 9px 13px. ≥1024px: 오른쪽 세로 스택 gap 6px · radius 8 · 7px 11px · 이름 11.5px · 값 13.5px · 등락 11.5px. ≤480px: 1열 gap 7px · radius 10 · 9px 12px.
- `style.css?v=239`(5개 템플릿) · SW `sa-v247`. Playwright 1280 · 720 · 390px 에서 박스 2개 배치 · 가로 스크롤 없음 확인.

## sa-v246 홈 주요 지수 개편 · 열린 장 15초 경량 갱신 (2026-12-16)

- 순서: KOSPI · KOSDAQ · S&P 500 · 나스닥(지수 4) + USD/KRW · VIX(보조 알약). PC 4열 + 오른쪽 250px 세로 2줄 / 태블릿 · 폴드8 2×2 + 아래 2열 / 모바일 2×2 + 아래 1열 2줄.
- 백엔드: `toss_api.get_market_indicator_prices`(토스 지수 — 응답 스키마는 공식 문서 · 운영에서 확인 못 해 흔한 필드명으로 방어 파싱, 운영 로그로 확인 필요) · 네이버 한국 지수 / 해외 지수(.INX · .IXIC, 2026-12-16 응답 형식 확인 — delayTime 0 · 등락률 부호 있음) / 환율 FX_USDKRW. 소스별 60초 쿨다운, live 캐시 15초 + non-blocking 락. `GET /api/market/indices-live` 는 열린 장만 갱신, 둘 다 마감이면 외부 호출 0.
- AI 봇 보호: overview `trend` 에 실시간 값은 한국만 넣고 미국 지수는 Yahoo 일봉만(장 시작 전 네이버 값이 '오늘' 봉으로 들어가 MA20 · 5일 수익률이 바뀌는 것 방지). 공유 캐시는 제자리 수정하지 않고, overview 응답 복사본에만 더 최신 live 값을 덮음.
- overview 재구성 때 네이버 해외 지수 · 환율 조회가 추가돼 1분 캐시 만료마다 최대 5건(30초 안 live 값은 재사용). Yahoo 폴백은 overview 에서만.
- 프론트: 제자리 패치(첫 렌더만 innerHTML) · 바뀐 항목만 0.7초 색 플래시 · 15초 폴링(열린 장 · 보이는 탭) · 탭 복귀 즉시 갱신. ≤640px 탭 전환 유지.
- 브라우저 확인(가짜 응답): 1280px 지수 4열 + 보조 250px 2줄 / 720px 2×2 + 2열 / 390px 2×2 + 1열 2줄, 가로 스크롤 없음, 15초 갱신 때 같은 DOM 노드 유지 · 플래시 클래스 적용.
- 테스트 `tests/test_indices_live_sa246.py` 15건, `test_macro_force_refresh.py` 는 `_live_fetch` 차단 · live 캐시 · 쿨다운 초기화. `style.css?v=238` · `main.js?v=167` · SW `sa-v246`.
- 이 세션 클라우드 환경 네트워크 허용 목록에 `api.stock.naver.com` 추가(해외 지수 응답 확인용).

## sa-v245 홈 뉴스 바 드롭다운 전체 폭 · PC 2열 (2026-12-15)

- 문제: PC · Fold 8 펼침(641px↑)에서 드롭다운이 `max-width: 720px` 로 왼쪽만 열려 뒤쪽 `시장 현황` 카드와 어정쩡하게 겹쳐 보임.
- `static/css/style.css` 만: 720px 제한 제거 → 패널은 늘 바 전체 폭. ≥900px 목록 2열 그리드(간격 14px, 빈 안내는 두 칸 차지), 641~899px 1열, ≤640px 기존 카드형 그대로. ≥641px 바 메타(언론사 · 시각)는 `margin-left: auto` 로 펼침 버튼 옆 오른쪽 끝.
- 브라우저 확인(가짜 피드 10건): 390px 바 370 = 패널 370 · 1열 / 720px 688 = 688 · 1열 / 1024px 976 = 976 · 2열, 가로 스크롤 없음.
- 기존 테스트의 미디어 쿼리 허용 목록에 `min-width: 900px` 추가 + sa245 테스트 1건. `style.css?v=237` · SW `sa-v245`, JS · 동결 봇 파일 무변경.

## sa-v244 홈 뉴스 바 홍보 키워드 보강 (2026-12-15)

- `analysis/breaking_news.py` `PROMO_KW` 에 수상 · 감사인상 · 최우수상 · 우수상 · 공로상 · 훈장 · 포상 · 위촉 · 기탁 · 타운홀 추가(-35 감점 1회 규칙 그대로). `선정` 은 국책과제 · 우선협상대상자 호재 오탐 때문에 넣지 않음.
- 부분 문자열 매칭이라 `수상` 은 `수상한` 같은 단어에도 걸릴 수 있음(감점일 뿐 삭제는 아님).
- 테스트 1건 추가. 프론트 · 동결 봇 파일 무변경.

## sa-v243 홈 뉴스 바 긴 제목 최소 6초 (2026-12-15)

- 문제: 넘침 10~125px 제목은 1.2 + 스크롤 + 1.1초 = 2.6~5.9초라 짧은 제목(6초)보다 빨리 넘어감. 또 말줄임 상태에서 넘침 폭을 재 일부 브라우저에서 작게 잡힐 수 있음.
- `static/js/main.js`: 30px/s · 앞뒤 정지 1.5초, `dur = max(6000, 앞 + 스크롤 + 끝)`(남는 시간은 끝 정지). `hbPlan` 은 `is-scroll` 켠 뒤 측정 → 넘침 없으면 제거.
- 브라우저 확인(가짜 피드): 390px 넘침 117px → 6.9초, 712px → 26.7초 / 1024px 넘침 246px → 11.2초, 제목 칸은 804px 로 고정(측정 중 늘어나지 않음).
- `main.js?v=166` · SW `sa-v243`(CSS 무변경). 동결 봇 파일 무변경.

## sa-v242 홈 뉴스 바 티커 통합 점수 (2026-12-15)

- 문제: `ticker = (brk + hot)[:6]` 이라 속보가 6건↑이면 화제가 안 나오고, 기부 · 캠프 같은 홍보 기사가 상단에 노출.
- `analysis/breaking_news.py`: `ticker_score`(최신성 + 화제 순위 + 촉매 +14 1회 − 홍보 35 1회) · `pick_ticker`(상위 6, 동점 최신, 두 종류가 다 있으면 최소 1건씩) · `is_promo` · `has_catalyst`. `items` 구성 유지, 그룹 안 홍보 기사만 뒤로.
- 프론트 · 동결 봇 파일 무변경. 캐시 버전 변경 없음(응답 순서만 바뀜).
- 테스트: 점수 구간 · 촉매 상승 · 홍보 하락 · 혼합 안전장치 3건 추가, 기존 "속보 먼저" 단언은 "속보 · 화제 혼합" 으로 교체.

## sa-v241 홈 뉴스 바: 드롭다운 열고 닫으면 순환이 멈추는 버그

- 프론트만(`main.js`). 백엔드 · CSS · 동결 봇 파일 0줄. 화제 순번 제거 · 칸나눔 제거 · 긴 제목 스크롤은 sa-v240(#269)에 이미 반영.
- 원인: sa-v240 의 `HB.hold.focus` 가 마우스 · 터치 클릭 포커스에도 켜졌고, `▾` 로 닫으면 포커스가 `#hbNewsToggle` 에 남아 `focusout` 이 안 나서 영구 정지(운영 sa-v240 에서 재현 — 닫은 뒤 6.5초 동안 전환 0).
- 수정: 정지 사유 = 플래그 `HB.hold`(누름) · `HB.hover`(마우스) · `HB.kbdFocus`(키보드), 판정 `hbPaused()` = `HB.open || HB.hold || HB.hover || HB.kbdFocus || document.hidden`. `focusin` 은 `e.target.matches(':focus-visible')` 일 때만 `kbdFocus`. 누름 `hbPress(on)` — 떼면 타이머 하나(`HB.resume`)로 1.5초 뒤 해제(연타해도 쌓이지 않음). `hbToggle(false, restoreFocus)` 닫기 = `clearTimeout(HB.resume)` · `hold`/`kbdFocus` false · Esc 면 토글에 포커스 복귀, 아니면 `btn.blur()` → 즉시 `hbSchedule()`.
- Playwright 390px 마우스 · 터치: 열고 닫은 직후 재생 · 6.5초 안 다음 기사. 1024px 키보드: Tab 으로 토글(kbdFocus 정지) → Enter 열기 → Esc 닫기(토글 포커스 · 정지 유지) → Tab 으로 벗어나면 재생, 바깥 클릭 닫기 재생, 5연타 뒤 1.7초 재생.
- 운영 sa-v240 이 이미 `main.js?v=164` · `sa-v240` 이라 캐시된 화면도 받도록 `main.js?v=165` · SW `sa-v241`(style.css 는 변경 없어 `v=236` 유지). 테스트 `tests/test_breaking_news_sa239.py`(플래그 정적 검사 + node 로 열기 · 닫기 · 연타 · Esc 재현).

## sa-v240 홈 뉴스 바 실화면 마무리 (화제 순번 · 칸나눔 · 긴 제목 슬로우 스크롤)

- 프론트만(`index.html` · `style.css` · `main.js`). 백엔드(`analysis/breaking_news.py` · `app.py`) · 동결 봇 파일 0줄. 응답의 `rank` 필드는 그대로 둠(화면에서만 안 씀).
- ① 드롭다운 배지는 상단 바와 같은 `hbKindLabel` (`속보` / `화제`, 순번 없음), `.hb-news-row .hb-news-kind` 가운데 정렬 · 최소 40px 로 제목 시작선 통일.
- ② `.hb-news-toggle` 왼쪽 세로 구분선 제거(44×44 · 호버 배경 유지), `.hb-news-progress` `right: 0` → 진행바 바 전체 폭.
- ③ `#hbNewsTitle` 안 `#hbNewsTrack`. `track.scrollWidth − title.clientWidth > 4` 일 때만 스크롤: 1.2초 정지 → 초당 34px → 끝 1.1초 정지 → 다음 기사(표시 시간 = 1200 + 넘친 px ÷ 34 × 1000 + 1100ms, 아니면 6초, `hbTimeline`). 트랙 이동과 진행바는 Web Animations 두 개 + 전환 타이머 하나를 한 타임라인으로 묶어 `hbStop`(지난 시간 기록 · 일시정지) / `hbSchedule`(남은 시간만큼 재개). 정지 사유는 `HB.hold{hover, press, focus}` 각각 따로 둬 서로의 해제를 지우지 않음(예전 카운터는 누름 1.5초 재개 대기 중 focusout 이 그 대기를 지워 멈춘 채로 남을 수 있었음). 마우스 호버(pointerType mouse) · 누름 · 포커스 · 드롭다운 열림 · `document.hidden` 에서 함께 멈춤, 동작 줄이기 · Web Animations 없음이면 스크롤 없이 말줄임표. resize 200ms 뒤 현재 기사 타임라인 다시 계산. 3분 폴링 때 보던 기사가 그대로면 스크롤을 끊지 않고 상대 시각만 갱신. 1건뿐이어도 긴 제목이면 스크롤 반복.
- Playwright: 390px 긴 제목 ov 572px · 19.1초, 1.2초 뒤 이동 시작 · 2.7초 -53px(34px/s) · 호버 1초 동안 위치 · 진행바 고정 → 떠나면 이어서 재개. 1024px ov 417px · 14.6초, 끝 정지 구간 -417px · 14.98초 다음 기사. 1440px 은 제목이 다 들어가 6초. 동작 줄이기 390px 이동 0 · ellipsis. 토글 border-left 0 · 진행바 = 바 안쪽 폭, 가로 넘침 0, 콘솔 오류 0.
- `main.js?v=164` · 전 템플릿 `style.css?v=236` · SW `sa-v240`. 테스트 `tests/test_breaking_news_sa239.py` 보강(마크업 · CSS · 순번 미표시 · `hbTimeline` node).

## sa-v239 홈 실시간 속보 · 화제 뉴스 바

- 새 모듈 `analysis/breaking_news.py` + `GET /api/market/breaking-news`(Cache-Control no-cache). 동결 봇 파일 · DB · 새 패키지 · 새 스레드 · 유료 API 0. 출처 = 네이버 모바일 증권 뉴스 JSON `m.stock.naver.com/api/news/list?category=flashnews|mainnews|ranknews`(키 없음, 실측 기준 항목 `oid` · `aid` · `tit` · `ohnm` · `dt` YYYYMMDDHHMMSS KST). ranknews 는 `dt` 정렬이 아니라 목록 순서가 순위.
- 갱신은 요청 시점에만(새 스레드 없음): 캐시 120초가 지났고 실패 쿨다운이 아니면 `refresh` — `_REFRESH_LOCK.acquire(blocking=False)` + try/finally, 네트워크는 데이터 락 밖 · 캐시 교체만 `_DATA_LOCK` 안. `timeout=(3, 4)` · 피드별 소요 ms · 실패 warning. 일부 피드 실패면 나머지로, 전부 실패면 60초 쿨다운 + 기존 캐시를 30분까지 `stale: true` 로 제공, 그 뒤 `available: false`.
- 필터 순서: ① 원 제목 `html.unescape` + 공백 정리 → 12자(공백 포함) 미만 · `[포토]` `[사진]` `[인사]` `[부고]` `[영상]` 제외 ② `theme_news.norm_title` 앞 16자 또는 토큰 겹침 0.7↑ 중복 제거(flash → main → rank 우선). 화제 `rank` 는 필터 전 원래 순위 유지. 링크는 서버가 `https://n.news.naver.com/mnews/article/{oid}/{aid}`(숫자만)로 만들고, `published_at` 은 `+09:00` ISO.
- 캐시엔 필터 통과 후보 전체를 두고, 응답마다 신선도 컷(속보 6시간 · 화제 24시간) → `ticker_items` 6 · `items` 10(속보 최신순 최소 5 + 화제 순위순) 선택.
- 화면: `#marketDashboard` 안 `#mdCardMain` 바로 위 `#hbNews`. 46px 바(border-box, bg2 · border · radius) = 종류 필(속보 빨강 · 화제 앰버) · 제목 1줄 말줄임 · 출처/상대시각 · 44px 펼침 토글, 2px 진행바는 바 아래 끝(토글 폭 45px 제외). 6초 순환(href · 텍스트 · aria-label 함께 교체), pointerdown 정지 → pointerup/cancel 1.5초 뒤 재개, focusin/focusout 정지/재개, reduced-motion 이면 슬라이드 애니메이션 없음. 드롭다운 = `role="tab"` 3탭(전체 · 속보 · 화제, ←/→ · Home/End) + 목록, Esc 닫고 토글로 포커스, 바깥 클릭 닫힘. 3분 폴링 · 탭 복귀 시 재조회. 클라이언트가 `published_at` 으로 6/24시간 컷 · URL 정규식을 다시 적용, 0건 · `available: false` · 실패면 바 숨김. 음수 경과는 '방금 전'. 렌더는 textContent/createElement 만.
- ≤640px: 제목 · 메타 2줄, 바깥 여백 없음(시장 현황 카드와 좌우 정렬). 641px↑ 드롭다운 최대 720px.
- Playwright 1440 · 1024 · 720 · 390: 바 46px · 토글 44px · 진행바 오른쪽 끝 < 토글 왼쪽, 바 좌우 = `#mdCardMain`, 가로 넘침 0, 6초 뒤 순환 확인, 탭 화살표 · Esc 포커스 복귀 확인. 로컬 실측 후보 64건(약 2.8초), 속보 5 + 화제 5.
- `main.js?v=163` · 전 템플릿 `style.css?v=235` · SW `sa-v239`. 테스트 `tests/test_breaking_news_sa239.py`.

## sa-v238 멀티뷰포트 UI 결함 일괄 개선 (PC 1440 · 1024 · 태블릿 768 · Fold 8 720 · 모바일 390)

- 프론트만(`style.css` · `main.js` 1줄). 백엔드 · API · DB · 새 패키지 · 동결 봇 파일 0줄. 기준(안 A): Fold 8 펼침 720px 은 '작은 태블릿' — 표 · 2열 카드 · 지수 3열 유지, 1열 리스트 · 탭 접기는 ≤640px 만.
- ① 스크리너: 641~900px 표 콤팩트(`.sc-add` 글자 숨김 · 32×30 아이콘 · 셀 좌우 6px, aria-label 유지) + 641~767px 은 `PER (TTM)`(6번째 열) 숨김. 요청 범위는 641~767 이었으나 768px 에서도 `+ 비교 담기` 잘림이 측정되어 900px 까지 넓혔고, 641~700px 은 아이콘만으로도 표가 655px 이라 넘쳐 PER 열을 숨김. ≤640 카드 무변경.
- ② AI 봇 카드: `.pg-aibots .ab-card::before` 왼쪽 3px 색 막대 제거 · 8px 원형 `.ab-swatch` 복원, 선택 = `border-color: accent` + `bg3` 면 + `inset 0 0 0 1px rgba(59,130,246,.35)`(선택 카드 안 지표 칸은 bg2). 1열 리스트 · 컴팩트(스와치 · 칩 · 태그 숨김) · 상세 봇 칩 5등분 · 보조 줄 규칙을 ≤767 → ≤640. 5번째(홀수 마지막) 풀폭 카드는 641~1099px 에서 이름 · 점 · 태그 · 칩 위계를 다른 4장과 같게(그라데이션 배경 · 칩 숨김 제거, 지표 4칸만 가로).
- ③ 홈 시장 현황 `지수 | 매크로` 탭 접기 · 2열 지수 · 스와이프(`main.js` `bindMdSwipe` matchMedia)를 ≤767 → ≤640. 720px 은 지수 3열 + 매크로 + 선행지표 한 화면. 수급 차트 짧은 라벨(`.kf-x-*`)은 ≤767 유지.
- ④ 매크로 국면 설명(`.md-mac-regime .md-mac-why`) 2줄 clamp, 섹터맵 칸(`.hm-abs` · `.hm-in` · 이름/등락/breadth) `min-width: 0` · 말줄임, 좁은 칸 10.5/11px · 5px 6px.
- ⑤ ≤480px 네비 `.nav-link` 36×36 이상(inline-flex, 400px 5px · 350px 3px 여백), `.login-btn` 32px, 차트 `.ct-row.ct-scroll::after` 오른쪽 24px sticky 흐림(bg2, ≤640).
- ⑥ `.modal-box` · `.notify-panel` · `.sc-basket` · `.profile-dropdown` 면 bg3 · `1px border-strong` · `0 6px 18px rgba(0,0,0,.36)`(알림 서랍은 붙은 변만 테두리, 안쪽 호버는 흰 6%). `transition: all` → 색 3속성(`.nav-link` · `.ind-chip` · `.chart-btn` · `.interval-btn` · `.logout-btn` · `.quick-btn` · `.analysis-tab` · `.market-btn`).
- Playwright 5폭 × 5화면(홈 · 스크리너 · AI 봇 · 공시 · 종목 상세): 문서 가로 넘침 0, 641 · 680 · 720 · 767 · 768 · 820 · 900px 스크리너 표 scrollWidth = clientWidth, 720 · 768 AI 봇 2열, 720 홈 탭 숨김(지수 3열), 390 네비 36px · 로그인 32px. 로그인 모달은 이 환경에서 Google OAuth 로 바로 이동해 화면 확인 못 함(규칙만).
- `main.js?v=162` · 전 템플릿 `style.css?v=234` · SW `sa-v238`. 테스트 `tests/test_multiviewport_sa238.py`(규칙 정적 검사). `tests/test_ai_bots_pr3_ui.py` 가 'PR 3 CSS' 이후 gradient 금지라 차트 흐림 규칙은 `.ct-row` 모바일 블록 안에 둠.

## sa-v237 발굴 > 공시·수주 레이아웃 개편 (시안 F · 리스트 행 + 전체 폭 AI 해설 아코디언)

- 프론트만(`screener.js` · `style.css`). 백엔드 · DB · `disc_explain.js` · 동결 봇 파일 0줄. 종목 상세 `.disc-list` 무변경.
- 문제: 2열 카드 그리드에서 AI 해설을 펼치면 옆 카드가 stretch 로 같이 늘어 빈 공간이 생기고 해설 2열이 좁았다.
- `.ds-list` 단일 컬럼(외곽 카드 · 행 구분선). 행 = `.ds-row` + 아래 `${dx.panel}`(가로 전체 폭). 열린 행 틴트는 CSS `:has(.dx-btn[aria-expanded="true"])` 만(JS 변경 없음).
- 641px↑: 3열 그리드 [로고 · 이름 · 티커·출처 | 배지 · 제목 1줄(title 툴팁) · 요약 1줄 | 접수시각 · ★ · AI 해설 · 원문]. ≤640px: 4줄 스택, `.ds-side` 를 `display: contents` 로 풀어 ★ 는 1줄 오른쪽, 시각 · 상대시각 · 해설 · 원문은 구분선 아래 푸터. 열은 `auto 1fr auto`(★ 열이 푸터 폭에 끌려 이름이 눌리던 문제 방지). 배지는 PC/모바일 위치가 달라 2개를 두고 하나만 표시.
- 브라우저(가짜 API 응답) 1100 · 720 · 390 · 360px: 해설 펼침 후 다음 행까지 빈 공간 없음(패널 아래 여백 13px), 해설 2열(1100: 494px × 2 · 720: 312px × 2) · 모바일 1열, 가로 넘침 없음, ★ 클릭(비로그인 안내), 이름 링크 `/stock/<t>`, 원문 새 창 확인. 720px 은 가운데 칸이 좁아 제목 · 요약이 1줄 말줄임(툴팁 · 해설로 확인).
- `screener.js?v=47` · 전 템플릿 `style.css?v=233` · SW `sa-v237`. 테스트 `tests/test_disclosure_layout_sa237.py`.

## sa-v236 장외시세 헤더 세션명 중복 해소 (시안 A · 배지 승격형)

- 프론트만(`main.js` · `style.css`). 백엔드 · DB · 동결 봇 파일 0줄. `trading.js` 는 모달에 장외 줄이 없어 같은 중복 패턴이 없으므로 변경 없음.
- `#extPriceRow` 의 `● 프리마켓/애프터마켓/야간장` 글자 라벨 → 기존 소프트 필 배지 `.s-badge.ses-*`(+ `.ext-badge` 컴팩트: 20px · 11.5px · nowrap, ≤480px 11px). 장외 체결이 끝났으면 `ses-off` `시간외 마감`. 장외가 · `정규장 대비`/`전일 대비` · `· HH:MM` 유지.
- 장외 줄이 보이면(`_hasExtRow`) `_freshnessHtml` 이 배지 없이 메타만(`KST 15:40~20:00 · 30초 갱신`, 체결 끝났으면 `M/D 기준 · 주기`) + `#priceFreshness.fx-quiet`(11.5px · text3). 장외 줄이 숨으면(정규장 · 마감 · ETF · 장외 체결 없음) 기존 배지 그대로.
- 실데이터 확인(2026-12-14 19:34 KST 애프터마켓): 삼성전자 · 카카오 390px 1줄(카카오 360px 은 시각만 다음 줄) · 1100px, 세션명 1번(`#priceFreshness .s-badge` 0개) · 가로 넘침 없음. NVDA(장외 체결 없음 → 줄 숨김) · KODEX 200(ETF) 은 배지 유지.
- `main.js?v=161` · 전 템플릿 `style.css?v=232` · SW `sa-v236`. 테스트 `tests/test_ext_market.py::test_session_badge_not_duplicated_sa236`(node 로 실제 함수 실행).

## sa-v235 한·미 장외시세 통합 표시 (시안 D · 초슬림 1줄)

- 종목 상세 상단은 장외(프리 · 애프터 · 마감)에 **확정 정규장 종가 + 전일 대비 정규장 등락**, 장외 체결은 바로 아래 1줄 `#extPriceRow`(`● 애프터마켓 176,100원 전일 대비 +200원 (+0.11%) · 19:11`). 미국은 `정규장 대비`.
- 동결 봇 파일 6개 · `screening/trends_scanner.py` · `market/krx_ref.py` · `app._fetch_current_price_uncached` · `market_hours.us_session` 0줄(테스트가 함수 소스 해시로 확인). 마이그레이션 · 새 패키지 · 새 스레드 · 유료 API 0.
- `market_hours`: `kr_session`(프리 08:00~08:50 · 정규 · 애프터 마감+10분~20:00) · `kr_session_window` · `session_start_dt` · `kr_krx_after_start_dt`(마감+30분) · `next_session_info`(2시간 안 전환만) · `_us_session_bounds`(us_session_window 가 공용으로 씀, 결과 동일).
- 네이버 폴링 응답(2026-12-14 19:00 KST 실제 확인): `marketSessionType`(regularMarket · afterMarket) · `localTradedAt` · `overMarketPriceInfo`(NXT, 없으면 null) — 장후 `closePrice` 는 KRX 시간외 단일가, 등락 기준은 **전일 종가**. `fetch_naver_realtime_price` 는 기존 4키 그대로 + 3키 추가.
- 확정 종가 `_kr_regular_close`: 15:30(수능일 16:30) 그 1분은 None, 15:31~15:59 네이버 `CLOSE` + 당일 체결이면 채택, 그 외 Yahoo 5일 봉(NaN · 0 제거, 직전 거래일 일치만). TTL 마감 직후~+60분 10분 · 그 뒤 24시간 · 실패 60초. 네트워크는 락 밖.
- 체결 근거 `_ext_quote`: 한국 NXT(체결 시각 ≥ 세션 시작) → KRX 시간외 단일가(16:00↑, 수능일 17:00↑) / 미국 토스 timestamp ≥ 세션 시작(없으면 `ref` 정규장 종가와 0.05%↑ 차이). 전날 체결 · 파싱 실패는 버림.
- 분석 캐시: `_ANALYZE_VER` v17, 메모리 5칸 `(ts, body, ctx, ses, open)` · DB `_packed` 에 `ses` · `open`. 세션 · 개장 여부가 바뀌면 `/api/analyze` 읽기에서만 무시(extras 무영향). 장외인데 확정 종가 미확정 본문은 60초(정규장 중에는 기존 5분 유지 — 스펙의 '미확정 60초'를 장외에만 적용).
- `/api/realtime-price`: `market_open` = `_is_market_open`, `ref`(유효 양수만) · `kr_session` · `ext_price` · `ext_base_price` · `ext_session` · `ext_source` · `ext_as_of` · `next_session_at/in`.
- 화면: 폴링 정규장 1초 · 미국 장외 10초 · 한국 장외 30초(체결 줄 있음)/60초, 마감이면 다음 전환 1회 예약, 401 이면 폴링 중지(모의투자 모달 포함), 정규장 ↔ 장외 전환 · 탭 복귀 10분↑이면 조용한 재분석(429 하루 한도면 중단, 5xx 지수 백오프).
- 한국 종목 `stock.currency` 는 Yahoo info 가 비어도 `KRW`(이 환경에서 삼성전자 info 가 비어 `175,500.00` 으로 보이던 문제).
- 자산: `style.css?v=231` · `main.js?v=160` · `trading.js?v=75` · SW `sa-v235`. 테스트 `tests/test_ext_market.py`. 기존 `test_disclosure_explain.py` 의 SW · 스크립트 버전 고정 검사를 '이상'으로 완화.
- 미확인: 토스 시세 `timestamp` 실제 형식(이 환경은 토스 키 없음 — ISO · epoch 모두 파싱), 네이버 프리마켓(08:00~08:50) `marketSessionType` 실제 값(애프터만 확인).

## sa-v234 공시 AI 해설 (시안 A · 인라인 아코디언)

- 새 모듈 `analysis/disclosure_explain.py` + 라우트 `POST /api/disclosures/<id>/explain` + 공용 프론트 `static/js/disc_explain.js`. 동결 봇 파일 6개 · `trends_scanner.rs_score_of` 0줄, 마이그레이션 · 새 패키지 · 새 스레드 0.
- 쿼터: `DISC_EXPLAIN_DAILY_CAP`(기본 20 = 일반 15 + 소유자 예비 5, 0 이하 킬스위치 — 캐시 보기만). 로그인 일반 사용자 계정당 분 5 · 일 8. 캐시 히트는 비로그인도 무제한.
- 캐시: 원문 기반 + 수치 대조 통과 30일, 원문 실패 · 수치 미통과 6시간, 실패 · 한도 · busy 는 저장 안 함.
- 생성 1건당 `ai_json` 의 JSON 재시도 · 모델 폴백으로 실제 모델 호출은 여러 번 나갈 수 있다(하루 상한은 '해설 건수' 기준).
- DART `document.xml` · SEC 본문 실제 응답 형식은 이 클라우드 환경에서 접속할 수 없어 확인하지 못함 — 실패하면 `metadata_only`(제목 · 요약 기반 해설)로 폴백. 운영 로그 `[DISC-EXPLAIN]` 확인 필요.
- 기존 `tests/test_security_hardening.py` 의 SW 버전 검사를 `sa-v233 이상` 으로 완화.

## sa-v233 보안 하드닝 (2026-12-14 보안 점검 반영)

- 동결 봇 파일 6개 0줄, 마이그레이션 · 새 pip 패키지 · 새 스레드 0. 운영 `.env` 무변경으로 동작.
- OAuth: 신규 가입 때만 공급자가 인증했다고 표시한 이메일을 저장(`auth._verified_email`). 기존 사용자 email 갱신 코드는 원래 없음 → 소유자 이메일 매칭 그대로.
- 웹 푸시: 브라우저 공식 푸시 서버 호스트만 새 구독 허용(SSRF 차단). 기존 DB 구독은 그대로 발송.
- 속도 제한: 운영에서 `ProxyFix` 적용 후 `remote_addr` 기준(위조 가능한 X-Forwarded-For 직접 신뢰 제거). **운영 프록시 단수는 이 세션에서 확인 불가** — 프록시가 2단 이상이면 모든 요청이 같은 IP 로 묶이므로 `PROXY_FIX_HOPS` 환경변수로 조정. 로그인 사용자도 계정당 한도(소유자 면제).
- 요청 본문 12MB 상한, 매수 · 매도 · 보유 종목 수량/가격 NaN · Infinity 거부, 보안 헤더 3종.
- SW `sa-v233` (개인 응답 경로 2개 추가). 테스트 `tests/test_security_hardening.py`, 기존 `tests/test_security_sa223.py` 는 IP 기준 변경에 맞춰 `REMOTE_ADDR` 로 수정.

## sa-v232 (3차 PR): 시장경보 배지(D7 · S6 · B7 섀도우) + 한국 Skip-5 RS 섀도우(D3) + 상세 종합판정 전진 기록(S1)

- 새 모듈 `market/kr_warnings.py` · `analysis/verdict_forward.py`. 동결 봇 파일 6개 0줄, 마이그레이션 · 새 패키지 · 새 스레드 · LLM 호출 0, 새 AiCache 키 4종 모두 `use_mem=False`.
- 외부 호출은 `app._on_roi_batch` 에서만(경보 수집 → ROI → 경보 섀도우 → 지수 초과수익 → 판정 정산). `trend_setups.on_batch` 에는 순수 계산(RS 섀도우)만.
- 네이버 구 페이지(`finance.naver.com/sise/investment_alert.naver` · `management.naver`)는 2026-12-13 확인 결과 `stock.naver.com` 새 화면으로 302 이동해 정규식 0건 → 새 화면 공개 JSON 을 1순위, 구 HTML 정규식은 예비. 이 환경에서 실제 응답 확인: 투자위험 1 · 투자경고 32 · 관리종목 195. 운영 서버에서 `stock.naver.com` 접속 여부는 미확인 — 실패면 캐시 유지 · 경고 로그 `[KRWARN]`.
- 종합 판정 기록은 분석 캐시가 비어 새로 계산할 때만(일봉) 남는다. 정산은 봇 배치 일봉에 있는 종목만.
- 캐시: `style.css?v=229` · `main.js?v=158` · `screener.js?v=45` · SW `sa-v232`.

## 📐 매매봇 90일 실증 검증력 고도화 B1 · B2 · B3 · B4 · B5 + AI 실증 리포트 시안 A (2026-12-13, sa-v231)
- `bots/bot_report.py`만 확장, v2.3 동결 봇 파일 6개는 0줄 변경. `app.py`는 `bot_report.init`에 읽기 전용 의존성 5개(`AssetSnapshot` · `BotPosition` · `bot_users` · `fetch_benchmark` · `freeze_start_date`)만 추가.
- B1 지수 대비 초과수익(KOSPI · 원화 S&P · 실제비중 근사) + 3일 블록 부트스트랩 95% CI, B2 Deflated Sharpe(N=5/10/20), B4 보유 중 MAE · MFE · 반납폭(진입 · 청산 당일 봉 제외), B3 버린 신호(계좌 SKIPPED 리스크 · 슬롯, CANCELLED 5 · 20일), B5 Veto 90일 사전 등록 판정(`preregistered`).
- 외부 조회는 장 마감 `on_batch`에서만 한다(지수 · 환율 → `bot_bm_history`). overview · 즉석 폴백은 캐시만 읽는다. 마이그레이션 · 패키지 · 스레드 · LLM 호출 추가는 없다.
- 화면: 봇 대결(Δr CI + 벤치 블록) · 기각 성적(사전 등록 게이지) · ROI 실증(아코디언 2개). `ai_bots.js?v=69`, 전 템플릿 `style.css?v=228`, SW `sa-v231`.
- 주의: 봇 수익률은 AssetSnapshot 일별 총자산 기준이라 스냅샷이 빠진 날은 다음 스냅샷과 합쳐 하루로 계산된다. 실제비중 벤치는 원가 비중으로 근사한다(시가 비중 아님).
- 테스트 `tests/test_bot_benchmark_ci.py`(42) · `tests/test_bot_mae_mfe.py`(19) · `tests/test_veto_scorecard.py`(64) · `tests/test_ai_bots_pr3_ui.py`(82).

## 🧪 발굴 전진검증 고도화(D1 · B12 · D2) + AI 인사이트 수치 검증기(S7) (2026-12-13, sa-v230)
- `screening/trend_setups.py`: 신호 비용 현실화 — 포착일 2026-12-13↑ KR 0.43% · US 0.40% · 한국 ETF 0.23%, 그 전 기록은 예전 0.25% · 0.10% 유지. 신규 기록 메타(적용 비용 · 점수 구성)는 월별 AiCache `trend_sig_meta:{YYYY-MM}`(`use_mem=False`, 마이그레이션 0). 요약 `avg_ret_pct_v2_fee`.
- 지수 대비 초과 수익: `app._on_roi_batch` 래퍼에서만 지수 일봉 1회 조회 → `update_signal_benchmarks`(예외 격리, `on_batch` 는 외부 호출 0 유지). 화면 KPI `지수 대비 +X.X%p`(표본 0이면 숨김).
- `analysis/insight_guard.py` + `get_stock_insight`: 새로 생성한 등락 사유 · DCF 해설 수치를 프롬프트 수치와 대조, `INSIGHT_GUARD_ENFORCE = False`(로그 `[AI-GUARD]` · 플래그만). 화면은 `false` 일 때만 작은 안내.
- v2.3 동결 6개 봇 파일 0줄 변경. 자산: 전 템플릿 `style.css?v=227`, `screener.js?v=44`, `main.js?v=157`, SW `sa-v230`.
- 측정 후 할 일: `[AI-GUARD]` 로그 빈도 확인 뒤 ENFORCE 전환 여부 결정(현재가가 프롬프트에 없어 가격 언급은 미확인으로 잡힘).
- 테스트 `tests/test_trend_signal_logs.py`(78) · `tests/test_insight_guard.py`.

## 📌 시황 브리핑 품질 2단계: 지표 박제 · 신선도 · 정정 표시 (2026-12-13, sa-v229)
- `analysis/muse_briefing.py`: 수신(`ingest`) 때만 홈 시황 6대 지표(KOSPI · KOSDAQ · S&P 500 · 나스닥 · USD/KRW · VIX)를 `market_snapshot` 으로 박제(app 주입 콜백, 실패해도 저장 계속). 같은 날짜 + 슬롯 재전송은 `first_received_at` 유지 · `revision` · `corrected_at`. `published_at` 이 브리핑 수신 시각 기준 48시간↑ 전이면 `is_stale`.
- 화면: 요약 카드 지표 스트립(PC 6열 · 모바일 3×2) · `수정됨 · HH:MM` · 카드 `이전 기사` 배지. 자산 `screener.js?v=43` · 전 템플릿 `style.css?v=226` · SW `sa-v229`.
- 주의: 콜백은 홈 시황 캐시(1분)가 만료면 수신 요청 안에서 yfinance 를 1회 받는다(조회 때는 0회). DB · 패키지 · 스레드 · AI 봇 · 3층 검증 무변경.
- 테스트 `tests/test_muse_briefing.py` `test_quality_v229`.

## 🛡️ 시황 브리핑 공식 확인(s3) 3층 하이브리드 검증 (2026-12-12, sa-v228)
- `analysis/muse_briefing.py`: 수신(POST) 때만 L1 URL 허용 목록(`OFFICIAL_SOURCES` · `OFFICIAL_DENY` · `_official_source`) → L2 공시 DB 대조(news 까지 확장, 최대 8) → L3 news 1차 공식 행위 LLM 분류(최대 10, 키워드 사전/사후 차단, 행위자-사건 조합 검사). LLM 은 L2+L3 합쳐 1회. 조회는 외부 호출 0. sns_rumor 는 L1/L2 로만 s3.
- `_clean_item` 이 위조된 서버 전용 키 제거, `_enrich` 가 `official_meta`(direct · db_disclosure · reported) 생성. `_verify_disclosures` 는 하위 호환 별칭.
- 화면: `보도 인용` 배지 · `공식 행위/공식 출처` 근거 줄. 자산 `screener.js?v=42` · 전 템플릿 `style.css?v=225` · SW `sa-v228`. DB · 패키지 · 스레드 · AI 봇 무변경.
- 테스트 `tests/test_muse_briefing.py` (3층 시나리오 19종 + 예전 캐시 호환).

## 🧾 /ai-bots AI 실증 리포트 시안 B (2026-12-11, sa-v227, 프론트만)
- `AI 검증 효과` · `AI 기각(Veto)` · `AI ROI 실증`을 `#abCompare` 한 카드 3탭(봇 대결 · 기각 성적 · ROI 실증)으로 통합. `#abRoi` 섹션 · `renderRoi` 제거. API · DB · v2.3 동결 무변경.
- `vetoHtml` · `wireVeto` 그대로 재사용(문구 · 클래스 하위 호환). 새 순수 함수 `compareHtml` · `roiHtml` · `verifyReportHtml` 을 `window.__abPr3` 로 노출.
- 자산: 전 템플릿 `style.css?v=224`, `ai_bots.js?v=68`, SW `sa-v227`. 테스트 `tests/test_ai_bots_pr3_ui.py` 67건.

## 🕘 시황 브리핑 미국 슬롯 22:50 · 서머타임 자동 전환 (2026-12-11, sa-v226)
- `analysis/muse_briefing.py`: `SLOTS` us_pre 기본값 22:30 → 22:50, `slot_time` · `slot_meta`(표준 라이브러리 `zoneinfo`) 추가 — us_pre 08:50 ET · us_close 전날 16:30 ET 를 KST 로 변환(EST 22:50/06:30 · EDT 21:50/05:30), 실패 시 기본값. `slots_status` · `get_briefing` 이 날짜 기준 시각 사용.
- `static/js/screener.js`(`?v=41`): 미수신 안내 시각을 응답 슬롯 시각으로 조합(비면 기본 문자열). SW `sa-v226`.
- 테스트: `tests/test_muse_briefing.py` 동절기 · 서머타임 · 전환 경계(3/9 · 11/2) · 폴백. AI 봇 · DB 무변경.

## 🩹 핫픽스: 섹터 롱숏 거래대금 청산 방지 · rollback · Veto 180일 (2026-12-11, 백엔드만)

- `bot_regime_ls`: 거래대금 하한은 신규 진입 후보에만. 보유 롱 섹터 `RS_EXIT` 는 일봉(65일↑) 있는 전체 롱 풀 RS 순위(`long_ranking(min_turnover=False)`)로 판정, 일봉이 아예 없는 날은 판정 없이 유지(대기 신호도 취소 안 함). status `long_rank` 표시는 예전처럼 신규 후보 순위.
- `bot_engine.run_market`: 섹터 롱숏 예외 시 `db.session.rollback()`.
- `bot_report.build_veto_scorecard`: 최근 180일(KST) 평가 · 기준선 신호만 조회. 테스트는 기준일 `today` 고정.
- 버전 상수 · 프론트 · SW 변경 없음.

## 🧊 PR 3: AI 봇 UI 통합 + v2.3 규칙 동결 확정 (2026-12-11)

- 버전: `STRATEGY_VERSION` `v2.3` · `STRATEGY_VERSION_NUM` 230 · `FREEZE_START_DATE` `2026-12-12`. 수수료 분리 기준(`FEE_SPLIT_MIN_VERSION`)은 229 그대로라 PR 1 이후 신호 계산은 변함없음. 동결 기간(90일) 동안 전략 규칙 · 파라미터 변경 금지.
- 자산 버전: `style.css?v=223`(ai_bots.html 만) · `ai_bots.js?v=67` · `notify.js?v=17`(5개 템플릿) · SW `sa-v225`. 마이그레이션 · 패키지 · 스레드 0.
- 백엔드 변경은 상세 보유 행 `leg_type` · `weight`(`app._regime_ls_pos_meta`, evidence 만) 하나.
- 사양 해석: 카드 레짐 배지는 한 시장만 기록이 있을 때 그 시장 기준(BULL 이면 `BULL 섹터`). 동결 시작 전(12-11)은 '1일차'(최소 1). Veto 각주는 백엔드 `basis` 문자열 그대로 표시(사양 예시 문구와 다름).
- 기존 테스트 변경: `test_trade_exit_badge` 자산 버전 고정 비교 → '이 버전 이상' 비교. `test_veto_scorecard` · `test_regime_longshort` 버전 기대값.
- 브라우저 확인(Playwright, 데이터는 가짜 응답 주입): 360 · 390 · 424 · 1280px 가로 스크롤 없음, 모바일 카드 65 → 47px, 콘솔 오류 없음. 실제 운영 데이터(레짐 · LLM 심사 · Veto 표본)로는 확인 못 함 — 첫 배치 뒤 화면 확인 필요.

## 🔄 PR 2: 코어-위성 안정형 은퇴 + 섹터 롱숏 (AI) 전략 엔진 (2026-12-11, 백엔드만)

- 범위: 백엔드만 (화면 · 정적 파일 · SW 버전 변경 없음 — UI 는 PR 3). DB 마이그레이션 0 · 새 패키지 · 스레드 · 유료 API 0. 버전 태그 `v2.3-pre` / 229 유지.
- `balanced_swing` 은퇴: 시작 때 `seed_strategies` 가 `enabled=False` 로 바꿈. 남은 보유는 예전 RS 15위 · 120일선 규칙으로만 청산(신규 없음). 목록 · 상세 API 에서 숨김.
- `regime_longshort` 등록: 시작 때 전략 행 · 봇 계좌(1억)가 자동 생성됨. 첫 장 마감 배치부터 레짐 판정 · 신호 생성. 규칙 요약은 CLAUDE.md 표 참고.
- 사양 해석: 레짐 판정 지수는 한국 KOSPI(^KS11) · 미국 S&P 500(^GSPC). 114800 기초지수는 ^KS200 이 있으면 그것, 없으면 ^KS11. 롱 RS 는 t-60 → t-5 · t-20 → t-5 수익률(최근 5일 제외). 슬롯 = min(시장별 슬롯 − 그 시장 진행 중, 전체 4 − 진행 중, 하루 4). 인버스 15거래일은 체결 뒤 `holding_days` 기준. LLM 은 BEAR 에서 인버스 후보가 있을 때만 호출(BULL · NEUTRAL 은 AI 0회).
- 고변동 차단 · 과매도 가드에 걸리면 status `why` 에 사유. 대표 지수 일봉이 123일 미만이면 판정 보류(청산 · 신규 없음).
- SQLite 참고: `ai_cache.put` 은 별도 세션이라 배치 세션에 미커밋 쓰기가 있으면 잠김 → `run_market` 이 섹터 롱숏 직전 1번 커밋하고, `run` 은 ai_cache 저장 뒤 청산을 반영. PostgreSQL 운영은 영향 없음.
- 기존 테스트 기대값 변경(은퇴 반영): `test_bot_v2_pr3`(코어-위성 정의를 RETIRED 에서 · overview 5봇에 섹터 롱숏) · `test_bot_killswitch_and_freshness`(overview 킬 스위치 키) · `test_bot_pnl_fields`(상세 API 키).
- 테스트 `tests/test_regime_longshort.py` 62건. 로컬 52 passed · 로컬 DB 없는 새 사본(CI 재현) 52 passed.
- 확인 못 한 것: 실제 yfinance 에서 한국 ETF(466920 · 487240 등 최근 상장) 일봉 길이 · ^KS200 심볼 제공 여부는 이 환경에서 조회 불가 — 65일 미만이거나 없으면 조용히 빠지고 114800 은 ^KS11 로 대체됨.

## 📏 PR 1: AI 봇 측정 인프라 · 공통 리스크 고도화 · AI Veto 짝 비교 API (2026-12-11, 백엔드만)

- 범위: 백엔드만 (화면 · 정적 파일 · SW 버전 변경 없음). DB 마이그레이션 0 · 새 패키지 · 스레드 · 유료 API 0. 새 값은 전부 `AiSignal.evidence_json`.
- 버전 태그 `v2.3-pre` / 229 (`FREEZE_START_DATE` None). 새 신호 evidence 에 버전 · 매수/매도 수수료 · `vol_20d` · `model_used`(AI 사용 시). 버전 비교는 정수.
- 수수료 분리(버전 229↑만): 한국 개별주 0.115/0.315 · 한국 ETF 0.115/0.115 · 미국 0.20/0.20. 예전 신호(버전 없음 · 229 미만)는 전략 `fee_pct` 그대로 — 완료 거래 손익 소급 변경 없음. `_sync` 매도 원가를 `buy_fee_rate` 로(예전 신호는 매수 = 매도라 결과 동일).
- 한국 ETF 판별은 이름 · 코드 기반 추정(`is_kr_etf`): 코어 ETF 역할 · 알려진 지수 ETF 코드 · KODEX/TIGER/RISE/ACE/SOL 등 브랜드 접두. stock_db 에 ETF 가 없어서 이 방법을 씀 — 브랜드 목록 밖 ETF 는 개별주 수수료로 계산될 수 있음.
- 초단기 봇도 새 신호부터 매수/매도 수수료 분리(사양 '모든 새 AiSignal' 해석). 예전 초단기 신호는 `fee_pct` 그대로. 1회성 정리 함수(`rebalance_half_125` · `b3_rebalance`)는 예전 신호 대상이라 건드리지 않음.
- 비중: `vol_20d` 있으면 변동성 비중 5~12% × 기존 배수 → 최종 12% 상한, 없으면 예전 비중. 공격형 · 기준선만 시장별 비중 50% 상한(시작 때 `_fill_missing` 이 DB params 에 키 추가). 미국 B4 후보 정렬을 RS 순위 → 정량 점수로 통일.
- 킬 스위치 3-tuple · WARN(-10% 이하) 신규 0.5x · overview `stage` · `drawdown_pct`(계좌 평가는 `_bot_account` 60초 캐시 재사용).
- Veto 스코어카드: overview `veto_scorecard`. 기존 테스트 1건 기대값 변경 — `tests/test_bot_b3.py` 한국 배치 신호 비중이 고정 10% → 변동성 비중(새 신호에 vol_20d 가 생겨서).
- 테스트 `tests/test_veto_scorecard.py` 45건. 로컬 51 passed · 로컬 DB 없는 새 사본(CI 재현) 51 passed. 참고: 새 DB 를 `DATABASE_URL` 로 흉내 내면 `IS_PRODUCTION` 이 켜져 `test_bot_killswitch_and_freshness` 소유자 검사 2건이 실패함(기존 코드도 동일) — CI 재현은 `instance/` 없는 사본으로 할 것.

## 🏷️ 매매 이력 ↔ 신호 사후 검증 청산 배지 1:1 통일 (2026-12-11, `sa-v224`)

- 문제: 초단기 한국 오버나잇 가드 청산(`EOD_LOSS_CUT` · `AI_EOD_EXIT` · `BREAKEVEN_STOP`)이 신호 사후 검증에서는 세부 이름인데 매매 이력에서는 상위 상태(`AI_RISK_EXIT`)만 보고 'AI 악재 매도'로 표시 · 클릭 불가.
- `app.py` 매매 이력 매도 항목에 `scalp_exit_reason`(기존 `_scalp_exit_reason`, 초단기만). `signal_id` · `exit_reason` 은 원래 있던 그대로.
- `ai_bots.js` `tradeExitBadge` — PC 표 · 모바일 행 공통, SCALP_EXIT 우선 · 나머지는 기존 EXIT/손익 부호 색. 신호가 연결돼 있고 세부 사유 · AI_RISK_EXIT · 상태 사유 문구 중 하나가 있으면 ⓘ 버튼 → 기존 근거 모달 `openWhy`(15:10 심사 · 08:50 장전 정책 줄 포함). CSS `.ab-tr-exit` nowrap. ai_bots.js v66 · style.css v222 · SW `sa-v224`.
- 참고: REDUCE_50 절반 매도 거래 행도 같은 신호라 최종 청산 뒤에는 최종 사유 배지가 붙음(기존 `exit_status` 표시와 같은 방식).
- 테스트 `tests/test_trade_exit_badge.py` 17건(API 응답 + node 로 배지 함수 실행). 실제 화면(폴드 424px) 브라우저 확인은 못 함.

## 🔒 보안 · 개인 캐시 차단 · 비로그인 속도 제한 · CI (2026-12-11, `sa-v223`)

- 서비스 워커: 개인 데이터 API 8개 접두사(`PRIVATE_PREFIXES`)는 캐시 저장 · 오프라인 폴백 없이 네트워크만. 런타임 캐시는 최대 50개(오래된 것부터 삭제). 마지막 cache-first 분기도 정상(basic · ok) 응답만 저장하도록 같이 정리. `sa-v223`.
- 로그아웃 `Clear-Site-Data: "cache"`. OAuth state(CSRF): 시작 때 세션 저장 · 콜백에서 1회용 상수 시간 비교, 없거나 다르면 토큰 교환 없이 400 안내 페이지.
- 쿠키 HttpOnly · SameSite=Lax, 운영 Secure(BASE_URL 이 `http://` 로 설정된 운영이면 로그인 끊김 방지로 Secure 생략). CORS 는 BASE_URL 출처만(화면은 같은 출처 · 웹훅은 서버 간 호출이라 영향 없음). debug 는 `FLASK_DEBUG=1` 일 때만.
- 비로그인 속도 제한(메모리, 워커 1개 전제): 무거운 API 분당 20 · `/api/analyze/extra` 분당 6 + 하루 30. IP 는 `X-Forwarded-For` 첫 값(사양) — 운영 앞단에 XFF 를 덮어쓰는 프록시가 없으면 클라이언트가 값을 바꿔 우회할 수 있음(운영 구성은 이 환경에서 확인 불가). 재시작하면 카운트 초기화.
- `/api/analyze` 비정상 티커 400(외부 조회 · 캐시 기록 전). `005930.KS` · `0023A0.KS` · `8058.T` · `0700.HK` · `BRK-B` · `^KS11` · `KRW=X` 통과 확인.
- CI `.github/workflows/ci.yml`(3.11 · pip 캐시 · compileall → import app → pytest). 로컬 DB 없는 새 작업 사본에서 같은 단계 재현. 새 DB 에서 실패하던 테스트 2건은 테스트 전제만 고침: `test_bot_phase1` 은퇴 전략(`conservative_value`) 계좌가 없으면 그 검사 동안만 임시 생성 후 삭제, `test_snapshot_warm_fill` 스냅샷이 없으면 sector 코드 비교를 건너뛰고 sector_universe 키 형식만 확인. 새 사본 3회 · 기존 로컬 DB 모두 49 passed.
- 정리: `tests/test_bot_scalp.py` 연쇄 비교(`< 1e-6 is False`, SyntaxWarning) 의도대로 수정, `ai_analysis.py` 미사용 `fund_score` 제거, lightweight-charts SRI.
- 확인 못 한 것: iOS PWA(standalone)에서 OAuth 왕복 시 세션 쿠키가 유지되는지 실제 기기 확인은 못 함 — 지금까지 PWA 로그인(remember 쿠키)이 되었다면 같은 쿠키 저장소라 state 도 유지될 것으로 봄. 문제가 생기면 콜백이 400 안내 페이지를 보여 줌.

## 🌙 초단기 모멘텀 한국 2-Stage AI 오버나잇 가드 (2026-12-11, `sa-v222`)

- 배경: 초단기 봇이 -3% 고정 손절인데 한국 종목을 최대 5거래일 오버나잇 → 미국장 충격 다음 날 09:00 동시호가 -8%~-9% 갭하락 손절 누적.
- Stage 1 (15:10~15:25 KST, 거래일 1회): 하드 룰 수익률 ≤ -1% 즉시 종가 청산(`EOD_LOSS_CUT`, AI 0회) → 나머지 AI 배치 1회(HOLD / REDUCE_50 / EXIT_EOD, 수익률 구간 가이드 -1~+2% 기본 청산 · +2%↑ 기본 보유). 코드 가드레일: AI HOLD 라도 risk ≥ 70 또는 NQ=F ≤ -1.2% + 같은 섹터 2종목↑면 REDUCE_50. REDUCE_50 은 포지션 · 보유 · 현금 · 거래 기록을 직접 절반 매도(rebalance_half_125 · B3 부분 매도와 같은 장부 처리, evidence rebalance 누적) + 본전 스탑. AI 장애 fail-safe +1.5% 미만 청산. 15:10 이후 한국 신규 진입은 막음(심사 없이 오버나잇 방지 — 사양 외 추가).
- Stage 2 (08:45~08:58 KST, 거래일 1회): 전일 오버나잇 종목만 AI 1회 → `preopen_ai` 기록. 09:00~09:05: -12% 이하 서킷브레이커 즉시 청산 · WAIT_5M 은 5분 유예 + 저점 기록 → 09:05 뒤 손절선 아래 또는 저점 이탈 청산(`WAIT_5M_FAILED`) · EXIT_NOW/정책 없음은 기존 즉시 손절.
- 한국 정규장은 `intraday_bars` 기준 15:20 까지라 15:20~15:25 심사는 `_run_tick` 시간외 경로에서 돌고 끝나면 `bot_trader.sync()` 를 부른다. 08:45~08:58 도 같은 경로(프리 08:00~08:50 · 그 뒤 closed).
- 화면: 전략 설명(rule · exit · data) 문구, 매매 이력 배지 `마감 손실 컷 · AI 마감 청산 · 본전 스탑 · 갭 서킷브레이커 · 5분 쿨다운 청산`(`_signal_dict.exit_reason`), 근거 모달에 15:10 심사 · 08:50 장전 정책 줄. ai_bots.js v65 · SW `sa-v222`.
- 테스트: `tests/test_bot_scalp_overnight_ai.py` 32건(메모리 DB · 가짜 AI · 가짜 컨텍스트), 기존 `tests/test_bot_scalp.py` 105건 — 15:19 · 15:11 틱이 새 심사에 걸려 AI 키 없는 fail-safe 로 청산되므로 이 파일만 `SC._FLAGS` 로 그날 심사를 끔(동작 기대값은 그대로).
- 확인 못 한 것: 실제 AI 응답 품질 · 운영 시각 실제 동작(이 환경엔 AI 키 · 토스 시세 없음). `daily_candle` · `us_leading` 은 yfinance(4초) — 장중 한국 일봉 당일 고가 · 저가가 실시간과 다를 수 있음.

## 🔢 잔고 가져오기 영숫자 국내 ETF 코드 · 네이버 안정화 · 동명이인 ETF 주가 구분 (2026-12-10, `sa-v221`)

- 배경: 운영 테스트에서 평단 역산은 정확했으나 ① 신규 국내 ETF 영숫자 코드(`0023A0` · `0173Y0` · `0180V0`)가 `\d{6}` 에 막힘 ② 네이버 3초 · 짧은 UA · 실패도 6시간 캐시라 `TIGER 글로벌AI사이버보안(418670)` 같은 종목이 계속 미확인 ③ 일본 상장 `GX ROBOTICS & AI ETF`(2638.T, 약 2,280엔)가 미국 BOTZ(약 $30)로 매핑.
- ① `_IMP_KR_CODE_RE = ^(?=.*\d)[0-9A-Z]{6}$` — 네이버 파싱 · `_imp_resolve` 힌트 · 텍스트 코드 토큰 · `_toss_symbol_to_ticker`(숫자로 시작할 때만, 미국 티커 오인 방지).
- ② 네이버 `_imp_naver_ac` → `_imp_naver_ac_once` 6초 · 브라우저 UA · 실패 warning 로그(`[IMPORT] naver ac fail q=… status=…`) · 빈 결과면 공백 뺀 질의로 1번 더. `_imp_remote_cached` 예외 미캐시 · None 300초 · 성공 6시간.
- ③ `_imp_pick_by_price`: 1주 평가액(원화)과 후보 현재가(원화) 비교 — 지금 티커가 40%↑ 다르거나 야후 후보 2개↑면 35% 안 가장 가까운 후보. 후보 검색 `_imp_yahoo_search_candidates`(`GX ` 이름은 `Global X ` · `Global X Japan ` 질의 추가 — 실제 야후에서 `GX ROBOTICS & AI ETF` · `Global X ROBOTICS & AI ETF` 질의는 2638.T 를 안 돌려주고 `Global X Japan …` 질의에서만 나옴), 시세 `_imp_quote_px`(야후 v8 차트 메타 `regularMarketPrice` · `currency`, 4초 · 30분 메모). 이 환경에서 실제 호출로 16주 · 298,931원 → 2638.T(2,280엔 × 실시간 약 8.21원) 확인. 프롬프트에 GX ETF 일본 상장 안내 1줄(예시의 `GX → BOTZ` 는 제거).
- ④ `_fx_to_krw` 실패 시 직전 성공 환율 → 기본값(JPY 9.2 · HKD 180, 사양값) · 실패 값은 5분만 캐시. 참고: 2026-12-10 실시간 JPY/KRW 약 8.21 이라 기본값 9.2 는 약 12% 높음(성공 기록이 한 번도 없을 때만 쓰임).
- SW `sa-v221`. 테스트 `tests/test_portfolio_import.py` 77건(영숫자 코드 3종 · 네이버 6초/공백 재시도 · 원격 캐시 예외/TTL · GX → 2638.T JPY + 엔 평단 · TSLA 유지 · 국내 코드 생략 · 환율 폴백). **네이버 자동완성 실제 응답 형식은 여전히 이 환경에서 확인 불가.**

## 🧮 잔고 가져오기 평단가 역산 · 신규 ETF/일본주식 매핑 · JPY 원화 환산 (2026-12-10, `sa-v220`)

- 배경: 삼성증권 '종합잔고' 캡처는 평단가 없이 수량 · 평가금액 · 평가손익만 보여 평단 0 · 신규 국내 ETF/해외 ETF/일본주식 미매핑 · 예수금 행 혼입 · JPY 종목을 달러 환율로 환산해 평가금액이 부풀려짐.
- 통화: `_currency_for_ticker(ticker, fallback)` 로 통일(.KS/.KQ KRW · .T JPY · .HK HKD). `_krw_rate(cur)` 보조. `_portfolio_summary` 통화별 환율 + `fx_rates`, 화면 `rateOf` · `money`(¥ 소수 1자리 · HK$) · `mkOf` 배지(국내 · 미국 · 일본 · 홍콩) · 통화 바 `.pa-c-oth`(엔화 등).
- 이미지 프롬프트 보강(평가금액 · 평가손익 · 표시 통화 · 현금성 제외 · Yahoo 티커 적극 추론 예시). 서버 이중 필터 `_IMP_SKIP_WORDS` + `_imp_is_cash`.
- 평단가 역산 `_imp_estimate_price(qty, eval, pnl, display_cur, cur)`: 원가 = 평가금액 − 손익(> 0 일 때만) ÷ 수량, 통화가 다르면 **현재** 환율로 환산(매입 당시 환율 아님 → 근사치), 반올림 KRW 정수 · JPY 0.1 · USD 0.01. 응답 `price_estimated: true` → 검수 `역산됨` 배지(툴팁, 값을 고치면 제거).
- 매핑 3단: 로컬(+ 일본 `\d{4}.T`) → 네이버 자동완성(`ac.stock.naver.com/ac`, 한글 이름 · KRW) → 야후 검색(`query1.finance.yahoo.com/v1/finance/search`, 영문/일본 티커 · 해외 종목명). 요청당 원격 12회 · 3초 · 6시간 메모. 야후 응답 형식은 확인(BOTZ ETF · 8058.T EQUITY). **네이버 자동완성은 이 클라우드 환경에서 접속이 막혀 실제 응답 형식을 확인하지 못함** — `items[].code` · `typeCode`(KOSPI/KOSDAQ) · `nationCode` 를 방어적으로 읽고, 시장을 모르면 `_toss_symbol_to_ticker`(STOCK_DB 에 없으면 .KS). 운영에서 신규 ETF 매핑이 안 되면 이 파싱부터 확인.
- 캐시 style 225 · portfolio.js 4 · SW `sa-v220`. 테스트 `tests/test_portfolio_import.py` 59건(역산 국내 17,900 · 원화 표시 해외 → 달러 · 일본 → 엔 · 현금성 제외 · 네이버/야후 가짜 폴백 · 메모 · JPY 원화 합산 · fx_rates), 원격 · 환율은 가짜로 바꾸고 끝나면 원복. 로컬 서버(가짜 시세 · 환율 · AI) 1280px · 424px: JPY 종목 원화 합산 정확 · 역산됨 배지 · 가로 넘침 없음.

## 📥 내 자산 증권사 무관 잔고 가져오기 시안 C (2026-12-10, `sa-v219`)

- 모델: `Holding.source` VARCHAR(20) 기본 'manual'(`manual` · `import` · `toss`), `to_dict` 에 `source`(NULL → manual). 앱 시작 때 `ensure_holdings_source(db.engine)` 가 컬럼 없을 때만 추가 + 기존 행 manual 채움(PostgreSQL · SQLite 공통, 멱등).
- 토스 동기화: 예전엔 사용자 보유 종목 **전체 삭제** 후 토스 잔고로 교체 → 이제 `_sync_toss_holdings` 가 `source='toss'` 행만 교체. 같은 티커의 manual 행은 토스 값으로 갱신 + toss 전환, import 행은 절대 건드리지 않음(같은 티커면 별도 toss 행 — 다른 증권사로 간주, 화면은 행 id 기준이라 문제 없음).
- `POST /api/portfolio/parse-import`(로그인 · DB 쓰기 없음): `mode=image` 는 Gemini REST 1회(`_ai_models("gemini", key, "fast")` 순서 · 쿨다운 모델 건너뜀 · 최대 2모델 · 45초 · temperature 0 · `responseMimeType=application/json`, 키 없음 503 · base64 디코딩 4MB 초과 400 · 실패 502). 이미지 바이트는 디스크 · DB · 로그에 남기지 않고 응답 파싱 직후 참조 해제(`_ai_log` 엔 모델 · 상태만). `mode=text` 는 AI 0회 로컬 파싱(64KB). 응답 항목 `ticker · name · raw_name · currency · resolved · match · quantity · purchase_price · existing{id, quantity, purchase_price, currency, source}`.
- `POST /api/portfolio/bulk-import`: overwrite(기본) · sum(수량 합 · 가중평균 `round(…, 6)`), 빈 티커 · 형식 오류 · 수량/평단 ≤ 0 은 `skipped`. 신규 `source='import'`, 기존 행은 toss 면 source 유지(다음 토스 동기화 때 덮어써짐 — 검수 행에 안내), 아니면 import.
- 화면: `.pa-acts` `+ 잔고 가져오기`(primary) · `+ 직접 입력`, 메인 화면 `#paToss` 제거(토스는 모달 3번째 탭, `can_import_toss` 일 때만). `#importModal`(`.im-*`): 개인정보 안내 · 파일/드래그/붙여넣기 · canvas 상단 가림(체크 기본 ON · 슬라이더 0~40%, 기본 18%) · 검수(덮어쓰기/합산 라디오 카드 · 행별 체크 · 배지 신규 추가/갱신 예정/합산 예정/종목 미확인 · 수량 · 평단 인라인 · 실시간 미리보기 · 미확인 행은 티커 직접 입력) → `선택한 N개 종목 반영하기` → 모달 닫기 · `loadPortfolio()` · 토스트.
- 캐시 portfolio.html 의 style 224 · portfolio.js 3 · SW `sa-v219`. 테스트 `tests/test_portfolio_import.py` 41건(마이그레이션 · 텍스트 파싱 · 이미지 가드(가짜 AI) · overwrite/sum · 토스 동기화 import 보존), 로컬 서버 1280px · 424px 가로 넘침 없음 확인.
- 확인 못 한 것: 실제 Gemini 이미지 인식 정확도(이 환경엔 키 · 외부 호출 없음) · 실제 토스 계좌 동기화(운영 전용).

## 🔎 시황 브리핑 SNS 루머 ↔ 공시 2단계 검증 (2026-12-10, `sa-v218`)

- 문제: sa-v217 은 sns_rumor 티커에 48시간 안 공시가 하나라도 있으면 내용과 무관하게 s3 '공식 확인'(예: 임원 지분 보고 때문에 자사주 종료설이 공식 확인 처리 · SNS 선행에서 빠짐).
- `muse_briefing._verify_disclosures(items, now)`: `ingest` 저장 직전, sns_rumor · 티커 있는 항목 → 공시 DB 1회 조회(48시간, 루머당 최신 6건) → 겹치는 것만 `ai_json` 배치 **1회**(tier fast · temperature 0.0 · max_tokens 500 · label `muse_disc_verify`, 엄격 판정 프롬프트 `VERIFY_SYSTEM`). match True + 후보 id 일 때만 `verified_disclosure` 저장. 겹침 0 · `ai_json` 없음 · None · 예외 · 후보 밖 id 면 판정 없이 저장(POST 는 실패하지 않음, 로그 `[MUSE] verify …`).
- `_enrich`: 티커 단순 일치 승격(`_disclosed`) 제거 → `verified_disclosure` 있을 때만 s3 · `matched_disclosure` = 그 객체(없으면 None). 판정 없는 예전 캐시는 재전송 없이 s1. 조회 때 외부 호출 0 그대로.
- 주의: LLM 판정은 Webhook 요청 안에서 동기로 돈다(후보가 있을 때만). 응답 시간이 그만큼 길어질 수 있음.
- 화면: 카드 요약 아래 `.mb-disc-link` `공시 확인 · SEC: 제목 ↗`(링크 있으면 새 탭, `reason` 툴팁). 캐시 style 223 · screener.js 40 · SW `sa-v218`.
- 테스트 `tests/test_muse_briefing.py` 49건(match false → s1 · SNS 피드 노출 / match true → s3 + 제목 · 링크 / None · 예외 · 후보 밖 id → 저장 성공 · s1 / 겹침 없으면 LLM 0회 / payload 주입 무시 / 예전 캐시 s1 / 미주입), 로컬 서버 + 가짜 판정기로 iPhone 13 · 1280px 확인.

## 📰 발굴 '시황 · 뉴스' 탭 통합 · 시황 브리핑 Webhook (2026-12-10, `sa-v217`)

- 탭: `테마 뉴스`(모바일 `테마`) → `시황 · 뉴스`(모바일 `뉴스`), URL `?tab=theme-news` 유지. 세그먼트 `[시황 브리핑 | SNS 선행 | 테마 급증]`(`data-v` brief · sns · buzz, URL `view=sns|buzz`, 기본 brief — 예전 `view=premarket` 은 brief, `market`/`sort` 만 있는 예전 링크는 buzz).
- 장전 뉴스: 화면에서 제거. `theme_news.tick()` 의 `_premarket_step` 자동 호출은 env `ENABLE_LEGACY_PREMARKET=1` 일 때만. 파일 · ai_cache · `/api/screener/premarket-news` 라우트는 그대로.
- 새 모듈 `analysis/muse_briefing.py`(새 스레드 · 외부 호출 0, 저장은 AiCache): 슬롯 6개 kr_pre 08:20 · kr_noon 12:00 · kr_close 15:45 · kr_eve 20:00 · us_pre 22:30 · us_close 06:30. `ingest` 검증(summary_lines 1~5 · items ≤ 30 · tickers ≤ 5 · source_url http(s)만 · 6자리 한국 티커는 스냅샷의 .KS/.KQ) → `_is_spam`(리딩방 · 광고 단어 16개 · URL 6종) 제거 → `muse_briefing:{date}:{slot}`(14일, 같은 날짜 + 슬롯 덮어쓰기) · `:day:{date}`(14일) · `:latest`(30일).
- 조회 때 단계: sns_rumor s1 · news s2 · official s3. s1 은 48시간 안 `DisclosureEvent` 있으면 s3(`matched_disclosure`), 아니면 theme_news 평소 1.5배↑ 테마와 종목/이름 겹치면 s2(`matched_theme`). `enriched_tickers` = 스냅샷 name · change_pct · vol_ratio · above_ma20 + 태그 `수급 동반`(1.5배↑) · `관심만 과열`(1.2배 미만 · s1) · `변동성 주의`(-3%↓).
- API: `POST /api/screener/muse-briefing`(`Authorization: Bearer` = env `MUSE_WEBHOOK_TOKEN`, `hmac.compare_digest`, 미설정 503 · 불일치 401 · 형식 오류 400 · 256KB 초과 413) · `GET …?date&slot&view=brief|sns`(공개, 캐시 · DB 만). `/api/screener/theme-news` 각 테마에 `sns_badge`(최근 24시간 SNS 발 항목과 겹치면 테마 1.5배↑ 'SNS 동시 화제' / 아니면 'SNS 선행 포착'). 응답 키는 기존대로 `themes`.
- 캐시 screener.html 의 style 222 · screener.js 39 · SW `sa-v217`. 테스트 `tests/test_muse_briefing.py` 36건, 전체 pytest 46 통과, 로컬 서버 + 샘플 POST 로 1280px · iPhone 13 확인.
- 운영 반영 뒤 할 일: 서버 `.env` 에 `MUSE_WEBHOOK_TOKEN` 을 넣고 재시작해야 Webhook 이 열린다(비워 두면 503).

## 🟨 AI 봇 계좌 미체결 신호 UI 시안 1 · 청산 알림 제외 A안 (2026-12-10, `sa-v216`)

- 백엔드: `bot_engine._notify` → `_drop_unfilled_exits(closed)` — `BotPosition.status == "SKIPPED"` 인 신호가 `FINAL_STATUSES` 로 끝나면 청산 알림 제외(쿼리 1회, `BotPosition` 미주입 · 조회 실패면 원래 목록). 실제 매수 · 포지션 행 없음 · `CANCELLED`/`SKIPPED_GAP` 알림, 신호 사후 추적 · DB · 매매 로직 불변.
- API: `/api/bots/signals/<id>` 에 `account: {status, skip_reason}`(포지션 없으면 null).
- 화면: 신호 사후 검증 모바일 `.ab-mrow.is-unfilled`(주 배지 `계좌 미체결` · `신호 손절` 등 · `사유: …` 줄 · `신호 추적` 톤다운 수익률) / PC `tr.ab-sig-unfilled`(종목 아래 사유 · 결과 칸 배지 + `신호 {상태}` · 수익률 라벨) / 근거 모달 `.ab-why-unfilled` `계좌 미체결 · 실제 손실 0원`. 일반 체결 신호 마크업 불변.
- 톤다운 색은 공통 한국식 손익 색 규칙(특이도 0,4,0)보다 높게 `.ab-pnl-muted.ab-pnl-muted.up/down`.
- 캐시 style 221 · ai_bots.js 64 · SW `sa-v216`. 테스트 `tests/test_unfilled_notify.py` 6건, 전체 pytest 45 통과, 로컬 DB 복사본에서 실제 쿼리 · API · 390/1280px · 모달 확인.

## 🩹 홈 '오늘의 시장 랭킹' 장중 전일 종가 기준 수정 (2026-12-09, 백엔드만)

- 원인: `market_movers._calc` 가 `Close.iloc[-2]` 를 무조건 전일 종가로 저장 → 미국 장중 yfinance 에 오늘 봉이 아직 없으면 이틀 전 종가가 되어 `_movers_live` 실시간 등락률이 2일 누적(예: -2.31% 대신 -13%대)으로 표시.
- 수정: `_calc` 행에 `last_bar_date` · `last_close` 추가. 급등락 기준가 `_movers_prev` = 한국 KRX 공식 전일 종가 → 토스 `prev_close` → yfinance(마지막 봉 날짜 < 시장 현지 오늘이면 `last_close`, 아니면 `prev_close`). 거래대금 Top 8 은 KRX → 토스 → 스냅샷 `prev_close` → 역산. `_live_row` 응답 `prev_close` = 실제 쓴 기준가. 장 마감 상태는 기존 그대로.
- 테스트 `tests/test_movers_prev.py` 7건(장중 오늘 봉 없음 · 포함 · 장 마감 · 토스 우선 · 예전 캐시 · 한국 KRX · 토스 0 무시). 봇 · DB · 프론트 무변경.

## 📱 /ai-bots 모바일 보유 행 수평 기준선 정렬 (2026-12-09, `sa-v215`, 프론트만)

- `ai_bots.js` `posItems`: `mItem` 대신 보유 전용 `.ab-mrow.ab-pos-mrow` — 상단 `.ab-mr1.ab-pm-top`(로고 · `.ab-pm-mid`[이름 / 가격 → 현재가 · 보유일 / 배지] · `.ab-mr-val` `posRight`), 하단 `.ab-mr2.ab-pm-bot`(`.ab-mcond` 청산 기준 · 따라사기). 헤더 `종목 · 가격`.
- CSS(767px 이하): `.ab-pm-top` flex-start · 이름 13.8px 말줄임 · 하단 padding-left 33px.
- 캐시 style 220 · ai_bots.js 63 · SW `sa-v215`. PC 표 · 매매 이력 · 신호 사후 검증 · `더보기` 동작 불변.
- 검증: 390 · 360 · 344px 에서 이름/평가금 상단 차 0px · 가격 줄/손익 줄 상단 차 0px · 가로 넘침 없음 · `더보기 (N건 남음)` 유지 · 다른 탭 `mItem` 행 그대로.

## 📅 /ai-bots 상세 보유일수 표시 통일 (2026-12-09, 백엔드 표시만)

- `app._display_holding_days(sig, pos)`: 상세 API `positions[].holding_days` 를 체결일 포함 그 시장 현지 오늘까지의 거래일 수로 실시간 계산(진입 당일 = 1). 초단기는 evidence `scalp_day` 를 써서 `scalp.held_days` 와 같다. 체결일이 없거나 예외면 DB `holding_days`.
- `bot_scalp.trading_days_held(market, entry_day, today, cap=60)`: `cap` 인자 추가(기본 60 → 기존 동작 동일), 표시용은 `cap=2000` 이라 60일 넘는 보유도 잘리지 않음.
- DB `holding_days`(배치 갱신) · `max_days` · `TIME_STOP` · `bot_engine` · `bot_trader` · 프론트 무변경.
- 검증: 미국 12/08 체결 → 미국 현지 12/09 에 2, 12/09 체결 → 1, 120일 전 → 131(캡 없음), 초단기 `holding_days == scalp.held_days`, 로컬 API 실데이터 확인, `test_bot_scalp` · `test_bot_b3` · `test_bot_v2_pr3` 통과.

## 💰 /ai-bots 상세 1원 단위 · PC 평가금 열 · 모바일 잔고형 3줄 (2026-12-09, `sa-v214`, 프론트만)

- `ai_bots.js`: `krwExact(n)`(부호 없는 1원 단위) → 상세 `.ab-sumbar` 총 자산 · 현금, 보유 배너 `보유 평가금`. 상단 5개 카드는 `krw()` 축약 그대로.
- PC 보유 표: `종목` 다음 `평가금 / 비중` 열(`posRows(list, b, totalKrw)` — `paintPos` 가 `a.total_krw || posVal` 전달, 비중 소수 1자리), 종목 칸은 이름 + `티커 · 수량`(+ 배지) 2줄(평가 문구 제거).
- 모바일 보유 목록: 헤더 `평가금 · 손익`, 오른쪽 `posRight` = `.ab-mval` 평가금 / `.ab-pnl2` 손익 `(수익률)` + 아래 `따라사기`, 왼쪽 보조 = 배지(있을 때) / `.ab-mpx` 진입가 → 현재가 / `.ab-mcond` 청산 기준.
- CSS: `.ab-valcell` · `.ab-mval` · `.ab-pnl2 em` · `.ab-mpx` · `.ab-mcond`, 480px 이하 `(N종목)` 숨김(sa-v213 은 400px) · 상세 요약 숫자 12.5px. 명세 밖 추가 — 360px 폰에서 `보유 평가금 61,360,501원` 이 말줄임되어 380px 이하 배너 11.5px · 여백 축소 · 라벨 `보유 ` · `평가` 숨김(`.ab-tot-x` → `평가금` · `손익`). 캐시 `style.css?v=219` · `ai_bots.js?v=62` · SW `sa-v214`.
- 확인: node --check · import app. Playwright 360 · 390 · 450 · 620 · 1280(총 자산 100,700,621원 · 현금 39,340,120원 · 보유 5종목 합 61,360,501원 가짜 응답): 합계 일치, PC 열 순서 `종목 · 평가금/비중 · 진입가`, 비중 16.9% 등, 모바일 3줄 · 넘침 없음, 배너 1줄 · 숫자 잘림 없음, 정렬 · 0종목 정렬 줄 없음 회귀 없음, 콘솔 오류 0.

---

## 📏 /ai-bots 보유 합계 배너 1줄 고정 · 슬림 정렬 줄 (2026-12-09, `sa-v213`, 프론트만)

- `ai_bots.js`: `.ab-tot-r` 는 평가손익만, `#abSortPos` 는 `.ab-tot` 바로 아래 `.ab-panel-bar.ab-pos-sort`(보유 1종목↑일 때만, ID · `paintPos` 바인딩 · null 가드 그대로).
- CSS: sa-v212 의 `.ab-tot-r` inline-flex · 작은 select 규칙 제거(`margin-left: auto` 만), `.ab-pos-sort` 오른쪽 정렬 26px. 명세 밖 추가 1건 — 명세 CSS 만으로는 360 · 390px 에서 실제 크기 금액(`-1,266,169원 (-3.42%)`)도 2줄이라, 480px 이하 `#abPanel-pos .ab-tot` nowrap · 12px · 왼쪽 말줄임, 400px 이하 `(N종목)` 숨김(탭 배지와 중복). 캐시 `style.css?v=218` · `ai_bots.js?v=61` · SW `sa-v213`.
- 확인: node --check. Playwright 360 · 390 · 450 · 620 · 1280 모두 배너 1줄(높이 35~36px), `#abSortPos` 1개 · 보유일순 정렬 시 PC 표 · 모바일 목록 순서 변경, 보유 0종목 봇은 정렬 줄 없음, 가로 넘침 · 콘솔 오류 0.

---

## 📱 /ai-bots 상세 폴드 · 모바일 균형 (2026-12-09, `sa-v212`, 프론트만)

- `ai_bots.js`: `#abRulesBtn` 을 `.ab-det-title` 오른쪽으로(`.ab-kline` 에는 `.ab-sumbar` 만), `.ab-payoff` 제거 → 손익비는 상태 스트립 `.ab-us-rule` 맨 앞(`payoffTxt(b)` — OV stats 우선, `repaintScalp` 는 `{...SCALP}` 로 다시 그려 유지). 보유 탭의 정렬 전용 `.ab-panel-bar` 제거 → `#abSortPos` 는 `.ab-tot-r` 안(1개, 보유 0종목이면 없음 → 이벤트 바인딩 null 가드). 칩 안쪽 `.ab-us-chip-l`(점 · 시장 · 라벨) / `.ab-us-chip-r`(슬롯 · 대기). 모바일 보유 행 배지(`scBadges` · `ibBadge`)는 `posBadges` → `.ab-mi-badges` 별도 줄.
- CSS: `.ab-det-title` flex, `.ab-tot-r` inline-flex + 작은 select, `.ab-mi-badges`, 767px 이하 스트립 세로 배치 · 칩 2등분 그리드 · 규칙 줄 위 구분선 · 레이더 버튼 오른쪽 컴팩트(예전 640px 100% 폭 규칙 제거), 360px 이하 칩 11.5px. 캐시 `style.css?v=217` · `ai_bots.js?v=60` · SW `sa-v212`.
- 확인: node --check · import app. Playwright 390 · 450 · 620 · 1280 — 칩 2개 같은 폭, 전략 규칙 버튼 타이틀 오른쪽, `#abSortPos` 1개 · 수익률/평가금액/보유일 정렬 동작(PC 표 · 모바일 목록), 배지 줄 분리, 초단기 KR/US 전환 뒤에도 손익비 유지, 가로 넘침 · 콘솔 오류 0.

---

## 🧩 /ai-bots 상세 패널 공통 상태 스트립 · 시안 B (2026-12-09, `sa-v211`)

- **범위**: 화면 + API 필드 추가만. `bots/*` 매매 로직 · DB 스키마 · 스레드 · `/api/realtime-price` 무변경.
- **API** (`app._market_slots`, `_b3_slots` 는 호환 별칭): 5봇 모두 overview · 상세에 `active_by_market`(봇 계좌 BotPosition OPEN 수, currency USD → US · 나머지 KR — 상세 `positions` 길이와 합이 같음) · `pending_by_market`(AiSignal PENDING) · `open_by_market`(보유 + 대기) · `market_max_positions`(params 우선, 없으면 b4 5/5 · scalp 4/4 · core · leader 3/3). 주의: sa-v210 의 `open_by_market` 은 PENDING + ACTIVE 신호 수였는데, 이제 계좌 보유 + 대기로 바뀜.
- **화면** (`ai_bots.js` `botStatusStrip`): 탭바 바로 위 `#abStatusStrip` 한 줄 — 왼쪽 KR(`#38bdf8`) · US(`#a78bfa`) 칩(라벨: 공격형 · 기준선 `단기RS`/`B4돌파`, 코어-위성 `코어·위성`, 중장기 `중장기 RS`) 굵게 `보유/상한` + 대기 있으면 주황 `(+대기 N)`, 오른쪽 규칙 요약(`US_META`). 초단기는 칩이 시장 토글 버튼(점 = 세션 상태) · 오른쪽 누적 MDD · 킬 스위치 배지 · 감시 레이더 버튼, `#abRadar` 는 스트립 안. 1분 자동 갱신 · 포커스 유지 · 전략 규칙 ▾ · 사후 검증 `scalpStrip` 그대로.
- 제거: `b3Ribbon` · `scalpBar` · `scalpMktToggle`(→ `scalpStatusStrip` · `scalpRadar`), CSS `.ab-b3-*` · `.ab-sc-mkt*` · `.ab-scalp`. 새 CSS `.ab-ustrip*` · `.ab-us-*`(640px 이하 패딩 7px 10px · 12px, 레이더 버튼 전체 폭). 캐시 `style.css?v=216` · `ai_bots.js?v=59` · SW `sa-v211`.
- 확인: py_compile · node --check · `import app` · pytest 43 통과. 로컬 API 5봇 모두 4필드 · `KR+US == positions.length`. Playwright 1280 에서 5봇 전환 시 탭바 위치 동일(209px), 360 가로 넘침 없음, 초단기 KR/US 클릭 → aria-pressed · 포커스 · 레이더 전환, 가짜 감시 목록으로 레이더 펼침 · 정규장 펄스 · 킬 스위치 배지 확인, 콘솔 오류 0.

---

## 🔀 B3 변형 — 공격형 모멘텀 (AI) · 기준선 정량 한 · 미 분리 + 무리셋 재판단 + 시안 A (2026-12-09, `sa-v210`)

- **범위**: `aggressive_momentum` · `baseline_quant` 만. 코어-위성 · 중장기 주도주 · 초단기 · 종목 상세(main.js · `/api/stock-bots/<t>`)는 변경 없음. 마이그레이션 · 새 스레드 없음(params_json · evidence_json · ai_cache 만).
- **파라미터** (`bot_engine.B4_PARAMS`): 종목당 10% · 최대 10종목(시장별 KR 5 · US 5 `market_max_positions`) · 하루 신규 시장별 3(`market_max_new` — 있으면 `market_slots` 가 한 · 미 독립) · `entry.kr_short_rs`(20일 60% + 5일 40%, 20일 평균 거래대금 100억↑, 6위 안) · `exit.kr_rs_exit_rank` 20 · `regime_exit`. 앱 시작 `sync_b3_params` 가 ai_cache `bot_v3_b3_params_202612` 로 1회 DB params(entry · exit · risk · horizon)를 덮어씀(다른 키 유지, 이후 튜닝 존중).
- **한국 진입**(`kr_short_rs`): `local_short_rs`(배치 일봉만) → KOSPI > 120일선(`regime is True`)일 때만 단기 RS 6위 안, 순위 순. 손절 · 목표가 · 손익비 None(`plan_levels`) → `_bar_exit` · 장중 5분 체크 손절 없음. 공격형은 AI Veto + 촉매 7.5/10/12.5%, 기준선 10%. evidence 최상위 `path` · `short_rs_rank/pct/score` · `turnover20` · `regime{index: KOSPI}`. 마지막 한국 배치 순위는 ai_cache `bot_b3_short_rs:KR`(7일, `short_rs_ranks()`). AI 프롬프트 사실에 `단기RS순위`.
- **미국 진입**(`b4_breakout`): S&P 500 > 120일선일 때만 기존 B4(20일 돌파 + RS 15%) + 손절 -7%, evidence `regime{index: S&P 500}`. 국면 자료 없음(None)이면 두 시장 모두 신규 보류.
- **청산**: `b4_market_exits`(장 마감, 체결 당일 제외) — 지수 120일선 아래 `REGIME_EXIT`(한 · 미) · 한국 단기 RS 20위 밖 · 순위 밖 `RS_EXIT`(단기 RS 10종목 미만이면 생략). 한국 B4 신호는 `track_signals` 20일선 청산 제외(`is_kr_short_rs`), 미국은 손절 · 트레일링 · `MA20_EXIT` 그대로. 장중 돌파(`bot_intraday._run`)는 한국 즉시 건너뜀.
- **1회 무리셋 재판단** `b3_rebalance`(시장별 첫 배치, 휴장 판정 뒤 · ai_cache `bot_v3_b3_rebalance_202612_{시장}`): PENDING 중 국면 · 한국 6위 · 시장 5슬롯 불충족 → CANCELLED `B3 전략 개편 재판단 취소 (…)`. ACTIVE 한국 → 120일선 아래 `REGIME_EXIT` / 단기 RS 순위 밖 · 20위 밖 `RS_EXIT`, 나머지 보유는 stop · target · rr None + evidence `path kr_short_rs` · `migrated_from b4_breakout`. ACTIVE 미국 → 120일선 아래 `REGIME_EXIT` / 종가 < 20일선 `MA20_EXIT`. 청산분은 `bot_trader.sync` 로 매도, 남은 보유 중 평가 비중 > 목표(10% × 촉매 배수) × 1.15 면 목표 수량(`max(1, int(총자산 × 목표 ÷ 종가))`)까지 부분 매도(수수료 0.15% · 환율, 거래 메모 `B3 비중 조절 부분 매도 (신호 #N)`, evidence `rebalance` 누적 → `bot_trader._rebal` 이 이제 모든 봇의 최종 청산 실현손익에 합산). 국면 자료 없음 · 한국 단기 RS 10종목 미만이면 표시 없이 다음 배치에서 재시도.
- **API**: `_v2_pos_meta` b4 → 한국 `role kr_short_rs` · `short_rs_rank`(현재 → 순위표 없으면 진입 순위, 순위표에 없으면 None) / 미국 `role b4_breakout` · `to_ma20_pct`. overview · 상세에 `open_by_market` · `market_max_positions`(`_b3_slots`). `_bot_summary` b4 = `kr` · `us` 문구 + 기본 10%(AI 7.5~12.5%). `bot_report.TAG_LABEL.kr_short_rs`.
- **화면** (`ai_bots.js` · CSS `.ab-b3-*`): 칩 `KR 단기RS · US 돌파` + `AI 검증`/`AI 미적용`, 보유 탭 위 리본 2카드(한국 `#38bdf8` · 미국 `#a78bfa`, `N / 5 슬롯` 막대 · 진입/청산 요약, 640px 이하 1열), 보유 표 열 `청산 기준`(한국 `단기RS N위` · `20위 이탈 · KOSPI 120일선` / 미국 `20일선 ±x%` · `손절 -7% · S&P500 120일선`). 진입 근거 모달: `WHY_PATH.kr_short_rs`, 칩 `단기RS N위 · 20일 거래대금 N억 · KOSPI > 120일선`(미국 `S&P 500 > 120일선`), 비중 공식 기본값 = 신호 당시 `params.risk.max_weight`(소수 1자리, 예전 16% 신호는 16%), 청산 칸 한국 `규칙 청산` · 미국 `트레일링 청산` 문구 갱신. 캐시 `style.css?v=215` · `ai_bots.js?v=58` · SW `sa-v210`.
- 테스트: 새 `tests/test_bot_b3.py` 45(파라미터 · 동기화 · 단기 RS 식/100억 · 한국 배치 통합(6위 · 시장별 3 · 5슬롯 · 120일선 아래/자료 없음) · 청산 · 한국 20일선 미청산 · 재판단(청산 · 보유 이관 · 대기 취소 · 부분 매도 · 멱등) · API 헬퍼). `test_bot_v2_pr3` 리스크 값 갱신, `test_bot_phase2` 는 `regime=True` · 재판단 스텁. pytest 43 통과. Playwright 360 · 1280 리본 · 보유 표 · 모달 확인(가로 넘침 · 콘솔 오류 0).
- 운영 첫 배치 때 로그 `[B3] KR 1회 재판단: 청산 N · 보유 N · 대기 취소 N · 부분 매도 N` 확인 권장. 미국 보유 중 120일선 · 20일선 판정은 미국 첫 배치에서.

---

## 🧭 /ai-bots 진입 근거 모달 시안 B · 세로 의사결정 타임라인 (2026-12-09, `sa-v209`, 프론트만)

- `static/js/ai_bots.js` `openWhy` → 헤더 아래 `.ab-tl-sub`(`AI 검증 적용` 파랑 칩 / `순수 정량 · AI 미사용` 슬레이트 칩 — AI 봇의 갭 보류처럼 AI 기록이 없으면 `정량 단계 · AI 검증 전` + 진입 경로) + 상태 사유 + 타임라인.
- `ai` 있음 → `tlAi` 4단계: ① 정량 1차 필터(`정량 N점`, 칩 `tlChips` = 경로 · 20일 돌파폭(`quant.breakout_pct` 또는 close/high20) · 시장 강세 N위(상위 X%) · 거래량 · 펀더멘털 · 목표 비중(회전형 `weight`) · RSI 참고) ② 4대 함정 2×2 바로 노출(`4개 항목 모두 통과` / `함정 적발 · 즉시 기각` / 구형 평가 `항목별 기록 없음`) + 검토 자료 줄 ③ 호재 등급 배지(strong/normal/none/Veto/구형 `AI 판정 …`) · `ai.summary` · Bull/Bear · 접힘 뉴스/공시/긍정·위험(데이터 없으면 생략) ④ `비중 N%` · 공식 `기본 16% × 배수 = N%`(Veto `0% (매수 차단)`) · 진입가/손절 · 청산 규칙(목표가 있으면 목표가 · 손익비 + 규칙 줄).
- `ai` 없음 → `tlQuant` 2단계: 정량 칩 + `noAiNote` → `규칙 진입` 진입가/손절 · 청산 규칙. 예전 `whyBanner` · `whyFold` · `whyStrengthCell` · `whyScoreCell` · `multTxt` 제거.
- CSS `.ab-tl*`(번호 노드 + 세로선, 상태 `is-ok/warn/bad/info`), 480px 이하 노드 24px · 함정/Bull-Bear/진입 칸 1열. 캐시 `style.css?v=214`(ai_bots.html) · `ai_bots.js?v=57` · SW `sa-v209`.
- 확인: Playwright 360 · 1280 에서 신호 API 를 가짜 응답 7종(AI 강한 호재 · Veto · 구형 평가 · 코어 ETF · 주도주 · 초단기 · 기준선)으로 바꿔 열어 봄 — 4/2단계, 배지 문구, 모달 가로 넘침 없음, 콘솔 오류 0.

---

## 🇺🇸 미국 종목 한글명 전 종목 569개 + 전 페이지 API 응답 일괄 적용 (2026-12-08, `sa-v208`)

- **데이터**: `data/us_name_ko.json` 282 → 569종목(sector_universe US 569 ∪ stock_db 미국 542 = 569, 누락 · 빈 값 0). 약어만 있던 28종목은 한글 읽기로(ADP 에이디피 · IBM 아이비엠 · MMM 쓰리엠 · PG 피앤지 · T 에이티앤티 · TJX 티제이엑스 등) — 모든 값에 한글 포함, 괄호 없음.
- **표시명 정리**: `us_names._clean_en` — S&P 500 표기 괄호를 풀어 겹괄호 방지(`Lilly (Eli)` → `Eli Lilly (일라이 릴리)`, `Home Depot (The)` → `The Home Depot (홈디포)`, `Alphabet Inc. (Class A)` → `Alphabet Inc. Class A (알파벳)`).
- **응답 직렬화 훅** `app._us_display_names`(after_request · DB UPDATE · 마이그레이션 없음): AI 봇(`/api/ai-bots/*` · `/api/bots/*` · `/api/stock-bots/*`), 모의투자(`/api/trading/*` · `/api/leaderboard`), 내 자산(`/api/portfolio*`), 발굴(`/api/screener*` · `/api/trends*`), 관심종목 · 알림(`/api/watchlist*` · `/api/alerts/*`)의 200 JSON 에서 `ticker`/`symbol` 이 있는 dict 의 `name` · `stock_name` 만 변환. 바뀐 게 없으면 원문 그대로, gzip 훅보다 먼저 실행(등록 역순). ticker · 봇 매매 로직 · 외부 호출 변화 0. 화면에서 이름을 되돌려 보내는 경우(알림 규칙 `stock_name` 등) 표시명이 그대로 저장될 수 있으나 표시용 필드라 동작 영향 없음.
- **화면**: 긴 이름 말줄임은 기존 CSS 로 이미 적용(360 · 1280 가로 스크롤 없음 확인), 전체 이름 `title` 툴팁만 추가 — AI 봇 보유/신호/매매 이력(`logoId` · `mItem` · 레이더), 내 자산(`pa-nm-t` · `pa-wname`), 모의투자 보유(`pft-name`), 발굴 표(`sc-name`) · 추세 카드(`tr-nm strong`). 캐시 `ai_bots.js?v=56` · `portfolio.js?v=2` · `screener.js?v=38` · `trading.js?v=74` · SW `sa-v208`.
- 테스트: `tests/test_us_names.py` 24(569 커버리지 · 한글 포함 · 겹괄호 0 · 괄호 정리) · 새 `tests/test_us_display_hook.py` 20(경로별 적용 · 국내/미매핑/이미 한글 그대로 · 경로 밖 미적용 · gzip 순서). pytest 42 통과. 복사 DB 에 CHTR · RBLX · REGN · LLY · NET · SNDK 를 넣어 `/api/ai-bots/aggressive_momentum` · `/api/bots/signals` · `/api/portfolio` · `/api/trading/dashboard` · `/api/trading/transactions` · `/api/watchlist` · `/api/screener` 응답 확인(`/api/trends/setups` 는 로컬 데이터에 6종목이 없어 다른 미국 종목으로 확인).

---

## 🏷️ 미국 종목 `영문 (한글)` 표시 · 한글 검색 + 홈 '오늘의 시장 랭킹' 시안 B (2026-12-08, `sa-v207`)

- **한글명**: 새 `data/us_name_ko.json`({티커: 한글명}, 282종목 — 급등락 대표주 30 · 미국 세부 테마 12개 구성 종목 전부 · S&P 500/나스닥 대형주) + `market/us_names.py`(`get_ko_name` · `format_display_name` · `search_ko`, 표준 라이브러리만). `format_display_name` 은 미국 티커 · 매핑 있음 · 이름에 한글 없음일 때만 `'Nvidia (엔비디아)'`(겹괄호 방지, 영문 = 한글이면 생략). `stock_db.json` · `scripts/build_stock_db.py` 의 sa-v205 5종목 이름은 영문 정식명으로 되돌림(한글은 매핑 파일 한 곳).
- 적용: `search_local`(한글 질의면 `search_ko` 결과를 정확 일치 바로 뒤에 섞음 — stock_db 에 없는 테마 대표주(IONQ 등)는 sector_universe 이름으로 결과 생성, 반환 `name` 은 복사본에 표시명) · `/api/search` 원격(yfinance) 결과 · `market_movers` 미국 이름 · `sector_map.universe()` 미국 이름(섹터맵 · 테마 모달 · 스크리너 시드) · `/api/analyze` `stock.name`(종목 상세 헤더, 360px 에서 2줄로 정상 줄바꿈). 섹터맵 저장 스냅샷의 예전 이름은 다음 전체 갱신 때 바뀜(`_turnover_top` 은 출력 때 다시 적용).
- **시장 랭킹 백엔드** (`/api/market/movers`, 외부 호출 추가 0): `_calc` 가 같은 `yf.download` 의 `Volume`(`_last_volume` — 마지막 봉 NaN/0 이면 직전 유효 봉)으로 행에 `volume` · `turnover`(KR 원 · US 달러). `_movers_live` 가 시장별 `turnover` Top 8 을 매번 `_turnover_top`(섹터맵 스냅샷 `price × volume`, 한국 350 · 미국 569 — 없으면 대표주 30 폴백)으로 붙이고, 장중엔 토스 `get_prices_cached` 로 가격 · 등락률 · 거래대금(가격 × 스냅샷 거래량) 갱신(`_live_row`, 미국 전일 종가는 등락률로 역산). 급등 · 급락 행도 `volume` · `turnover` 유지.
- **화면** (`index.html` · `main.js` `renderMovers` · CSS `.mv-*`): 제목 '오늘의 시장 랭킹', 세그먼트 탭 `거래대금(골드 점, 기본) | 급등 | 급락`(하락장 '상대 강세' / 상승장 '상대 약세' 유지, 좌우 화살표 이동), PC = `# | 종목명 | 현재가 | 등락률 | 거래대금 + 상대 막대`, 640px 이하 = `순위 | 이름 | 우측 2줄`(거래대금 탭: 거래대금/등락률, 급등·급락 탭: 등락률/거래대금). `_fmtTurnover`(1.82조 · 7,420억 · 8,500만 / $28.4B · $840M · $520K) · `_fmtMoverName`(괄호 한글 보조 톤). 예전 `.md-movers` 2열 CSS 제거.
- 캐시: `style.css?v=213` · `main.js?v=156` · SW `sa-v207`. 테스트 `tests/test_us_names.py`(16). 확인: pytest 41 통과, Playwright 360 · 390 · 1280 한국 · 미국 × 탭 전환 · 가로 스크롤 없음 · 검색 '엔비디아/팔란티어/브로드컴' 1순위.

---

## 🔥 홈 테마맵(당일) ↔ 종목 상세 주도 배지(20일) 기준 동기화 · 슬림 배지 + 팝오버 (2026-12-08, `sa-v206`)

- 문제: 홈 '테마' 버블맵은 당일 등락률, 종목 상세 `🔥 강세 테마` 배지는 20일 주도 Top 2 기준이라 주도 테마가 당일 조정되면 두 화면이 모순돼 보임 + 배지가 `title` 툴팁뿐이라 모바일에서 설명을 못 봄.
- 백엔드(표시 전용): `market_regime.leading_themes` 항목에 이미 계산된 `change_pct` · `adv_count` · `total_count` · `adv20_count` · `ret20_count` 추가(기존 키 · 선정 기준 · `combined_bonus` 불변). `/api/market/sectormap` 에 `leading_themes`(id · rank · name · ret20, 같은 응답의 `themes` 로 메모리 계산, 추가 조회 0).
- 종목 상세: `#leadBadge` 를 `<button>` 으로, 라벨 `🔥 20일 주도 · {테마} ▾` / `주도 섹터 N위 ▾`(긴 이름은 말줄임, 360px 1줄). 탭/클릭 → `#leadPopover`(`main.js` `_renderLeadBadge` · `_placeLeadPop` · `_closeLeadPop`): 테마는 `최근 20일 | 오늘` 2칸 비교(상승 종목 수) + 안내 1줄, 섹터는 시총가중 수익률. 바깥 클릭 · Esc · 다른 종목 렌더 때 닫힘, 폭 `min(280px, 100vw-32px)` + 뷰포트 16px 안쪽 좌우 보정.
- 홈 테마 버블: 20일 주도 Top 2 골드 링 `.hm-bub-lead-ring`(r-1, 채움 r-4 · 뉴스 급증과 겹치면 흰 링 r-3.6 · 채움 r-6), title/aria `· 20일 주도 N위`, 범례 `20일 주도 Top 2`(있을 때만), 안내 `당일 등락률 기준 · …`. 테마 모달 요약에 `🔥 20일 주도 N위` 칩 `.sm-lead-chip`.
- 캐시: `style.css?v=212` · `main.js?v=155` · SW `sa-v206`. 확인: pytest 40 통과, Playwright 360 · 1280(가짜 sectormap · leading_theme 주입) — 배지 1줄 · 팝오버 화면 안(360px 에서 64~344px) · Esc/바깥 닫힘 · 골드 링 2개 · 모달 칩 · 콘솔 오류 0.

---

## 🧠 미국 신규 대형주 · 나스닥 성장주 보강 + 'AI 소프트웨어·클라우드' 테마 (2026-12-08, `sa-v205`, 데이터만)

- `data/sector_universe.json` `US` +20종목(549 → 569, 발행주식수 = yfinance `fast_info.shares` 2026-12-08, `name` 포함): semi SKHY(SK hynix ADR) · TSM · ALAB · CRDO / tech ANT(Anthropic) · CRWV · NBIS · MDB · TEAM / industrials SPCX(SpaceX) · AVAV · KTOS · JOBY · ACHR / health NVO · HIMS / comm RDDT / discretionary DUOL · CPNG / finance AFRM. SKHY · SPCX · ANT 는 yfinance `history_metadata` 로 실체 확인(NasdaqGS, 첫 봉 각각 2026-07-10 · 2026-06-12 · 2026-11-19).
- `data/theme_universe.json` 32개(한국 20 · 미국 12): 신규 `us_ai_software` 'AI 소프트웨어·클라우드'(ANT · CRWV · PLTR · MSFT · NOW · CRM · SNOW · DDOG · MDB · TEAM, 미국 테마 맨 뒤) · 교체 `us_ai_chip`(NVDA · TSM · SKHY · AMD · AVGO · MU · ARM · MRVL · ALAB · CRDO — QCOM · INTC 빠짐) · `us_space`(SPCX 맨 앞) · `us_glp1`(NVO 추가) · `us_defense`(AVAV · KTOS 추가, TXT 빠짐). 한 종목 최대 3개 테마 유지(PLTR = 방산 · AI SW 등).
- `data/stock_db.json` +5(TSM · NVO · SKHY · SPCX · ANT, 형식은 기존 미국 추가 종목과 같은 NASDAQ/NASDAQ/EQUITY, 검색용 한글 병기 이름 예: `Anthropic (앤트로픽)`) + `scripts/build_stock_db.py` `extra` 목록에도 추가(재생성 때 유지). 나머지 15종목은 sector_universe 에만 둠.
- 영향: 5종목은 stock_db 에 들어가 **AI 봇 유니버스 · 추세 셋업 후보**(`bot_engine.universe`)에도 포함 — ANT 는 일봉 70개 미만(`download_daily` `min_rows=70`)이라 2027-03 무렵까지 자동 제외. 섹터맵 미국 다운로드 +20, 스크리너 빈 행 +20, SEC 공시 대상 +20. 매매 로직 · DB 스키마 · 프론트 무변경.
- 확인: test_theme_map 66/66, `/api/search` SKHY · SPCX · ANT · TSM · NVO 1순위 + 한글(앤트로픽 · 스페이스X · 대만반도체 · 노보 · 하이닉스) 검색, `/api/analyze?ticker=ANT` · `SKHY` 200.

---

## 🧪 미국 세부 테마 4종 순수 대표주 현실화 (2026-12-08, `sa-v204`, 데이터 + 이름 폴백 1줄)

- `data/sector_universe.json` `US` 에 S&P 500 밖 순수 테마주 12종목 추가(537 → 549, 발행주식수 = yfinance `fast_info.shares` 2026-12-08, 항목에 `name` 추가): 양자 IONQ · RGTI · QBTS · QUBT(`tech`) / SMR OKLO · SMR(`utilities`) · CCJ(`energy`) / 우주 RKLB · ASTS · LUNR(`industrials`) / 전고체 QS · SLDP(`discretionary`). `gics` 칸은 실제 분류(NuScale = Industrials, AST SpaceMobile = Communication Services) — 섹터맵 묶음 키는 요청 분류대로.
- `data/theme_universe.json`(id · name · market · sector · query 유지): `us_quantum` IONQ · RGTI · QBTS · QUBT · IBM · HON · **GOOGL** / `us_smr` OKLO · SMR · CCJ · CEG · GEV · VST / `us_space` RKLB · ASTS · LUNR · LMT · NOC · LHX · SATS / `us_ssb` QS · SLDP · ALB · TSLA · F. 양자에 GOOGL(기존 구성원 · Google Quantum AI)을 남긴 이유: 요청 목록 그대로면 7종목↑ 테마가 19개로 줄어 `tests/test_theme_map.py` [6] '20개↑ 테마 7종목 이상(절사평균)' 규칙이 깨짐.
- `market/sector_map.py` `universe()`: 이름 = `stock_db` → (없으면) `sector_universe` 의 `name` → 티커. 신규 12종목은 `stock_db.json` 에 없어 이름이 티커로 보이던 것 보완 — `stock_db` 는 안 건드려 AI 봇 유니버스(`bot_engine.universe` = stock_db) · 추세 셋업 · 종목 검색은 불변.
- 영향: 섹터맵 미국 다운로드 +12종목(40개 묶음 1개 추가), 스크리너 스냅샷 빈 행 12개(`seed_rows`), 미국 공시(SEC) 대상 +12. 매매 로직 · DB 스키마 · 프론트 무변경.
- 확인: test_theme_map 66/66, 로컬에서 `fetch_us` 같은 경로로 12종목 시세 · 시총 정상(예: IONQ $31.11 · 시총 $14.4B) → `build_theme_map` 'US 양자컴퓨팅' 구성에 IONQ · RGTI · QBTS · QUBT 표시. 운영 반영은 배포 후 섹터맵 다음 전체 갱신(15분 슬롯 · 장중 토스 경량 갱신이면 1시간 안 전체 받기) 때.

---

## 📈 AI 봇 누적 수익률 차트 기준일 왜곡 수정 (2026-12-08, `sa-v203`, `app.py` 만 · 정적 파일 · SW 무변경)

- 원인: `ai_bots_chart()` 가 시작일을 봇 유저 `created_at`(v1 생성일)으로 잡음 → v2 리셋으로 스냅샷은 지워졌는데 `start` 가 리셋 전(예: 12/2)이라 봇은 0% 평선, KOSPI · S&P 500 만 리셋 전 등락이 누적.
- 수정: 살아 있는 봇들의 `AssetSnapshot` 을 먼저 읽어 `first = 최초 스냅샷일`(없으면 오늘), `start = max(first, 오늘 - 기간)`. 봇 점은 스냅샷만(예전 `created_at: init` 점 제거), `first` 에 스냅샷이 없는 봇만 `pts[first] = init` 으로 같이 출발. 마지막 점 · `base` 계산은 그대로. 지수는 `_normalize_benchmark(hist, start)` 에 시작일을 그대로 넘겨 — 기준 = 시작일(휴장이면 직전 거래일) 종가, 기준이 시작일보다 앞이면 `start` 에 0% 점을 넣고 그 이후 점만 반환(예전엔 직전 거래일 날짜를 넘겨 X축이 리셋일 이전으로 늘어남).
- 매매 로직 · DB 스키마 · 스냅샷 데이터 무변경. 테스트 `tests/test_ai_bots_chart_start.py`(24 checks: created_at 3개월 전 + 스냅샷 12/07 시작 → 7D · 30D · ALL `start` 12/07, 봇 2개(늦게 시작한 봇 포함) · KOSPI · S&P 500 모두 12/07 0% 출발 · 리셋 전 점 없음, 주말 리셋 시 지수 첫 점 = 리셋일 0%). 수정 전 코드에서는 `start` 12/03 · 11/10 등으로 실패하는 것 확인.

---

## 📝 애널리스트 의견 최신순 · 목표가 미제시 하향 포함 · 한·미 통일 리스트 (2026-12-08, `sa-v202`)

- `app.py` `fetch_analysts`(미국 하단 리스트만, 상단 `summary` 컨센서스 계산 · 펀더멘탈 · AI 봇 무변경): 예전 '목표가 있는 것만 · 등급 점수순 5건' → 최근 90일(없으면 최근 20건)에서 `ToGrade` 또는 양수 목표가가 있는 행 → 날짜(일) 내림차순 · 같은 날은 `down`/`up` 먼저 · 시각 내림차순 → `Firm` 중복 제거(keep first) → **최근 8건**. 항목에 `from_grade` 추가, `target` · `prior_target` 은 양수일 때만 숫자(아니면 None), `action` 소문자. 한국 `fetch_kr_analysts` 는 무변경(이미 최신순 · 최대 6).
- `static/js/main.js` `renderAnalysts`: 카드 헤더 오른쪽 `최신 리포트순 · 최근 N건`, 행은 `_anRow`(시안 A) — 미국 영문 등급을 한글 뱃지(`_AN_GRADE_KO`: 매수 · 중립 · 매도, 목록 밖은 원문, 원문은 title 툴팁), `down` 파란 `하향` 칩 + 좌측 2px `--down` 라인 / `up` 빨간 `상향` 칩 + `--up` 라인(이전 등급이 다르면 `Buy → Neutral` 보조 텍스트) / `init` 회색 `신규` 칩 / `main` · `reit` · 한국은 칩 · 라인 없음. 목표가 없거나 0 이하 → muted `목표가 —`(NaN 없음), 이전 목표가와 다를 때만 ▲/▼ · `(이전 …)`.
- `static/css/style.css` 끝 `.an-*`: 기본 4열(증권사 | 의견·변동 | 목표가 | 날짜), 목록 폭 560px 이하(컨테이너 쿼리 — PC 1280 의 좁은 왼쪽 열 포함) · 화면 680px 이하는 2줄(증권사 · 목표가 / 의견·변동 · 날짜). `main.js?v=154` · `style.css?v=211`(index.html) · SW `sa-v202`.
- 확인: 합성 `upgrades_downgrades` 로 정렬 · 중복 제거 · 목표가 None · from_grade 검증(클라우드 세션은 Yahoo 429 로 실데이터 불가), Playwright GEV(합성 analysts 주입) · 005930.KS(네이버 실데이터) 1280 · 390px — 콘솔 오류 0 · 가로 넘침 0 · NaN 없음.

---

## 🧹 종목 상세 기술적 분석 탭 구버전 돈치안 카드 제거 (2026-12-08, `sa-v201`, 프론트 전용)

- `static/js/main.js`: 기술적 분석 탭 6개 지표 그리드 아래 '최근 55일 가격 위치' 카드(`_taDonchianBar`, `#taCardDc` · `#taHelpDc`) 호출과 함수 정의 삭제. `static/css/style.css`: 전용 `.tc-dc` · `.tc-dc .dc-track` 블록 삭제. 백엔드 `trend_long_plan`(high55 · low20 등) 응답 · 6축 점수 · 차트 `20일 돌파` 오버레이 · 매매 전략 탭은 그대로.
- `main.js?v=153` · `style.css?v=210`(index.html) · SW `sa-v201`. 확인: Playwright /stock/AAPL 1280px 3×2 · 390px 1×6, 55일 카드 없음, 콘솔 오류 0 · 가로 넘침 0.

---

## 🧾 AI 봇 진입 근거 모달 v2 (2026-12-08, `sa-v200`, DB · 매매 로직 · LLM 호출 변경 없음)

- API `GET /api/bots/signals/<id>` 의 `ai` 에 `a.payload_json` 에서 `veto`(없으면 `verdict == reject` 또는 `fatal_risk` 폴백) · `veto_code` · `catalyst_grade` · `size_mult` · `bull_case` · `bear_case` · `news`(헤드라인 `t` 최대 6) · `disclosures`(최대 5) 추가. payload 가 깨져도 기본값(`veto` 폴백 · 빈 목록)으로 응답.
- 모달 `openWhy`(`static/js/ai_bots.js`): ① 상단 배너 — Veto 빨강 `AI 진입 차단 (Veto)` 0.0x (0%) / strong 초록 1.25x (20%) / normal 파랑 1.0x (16%) / none 회색 `재료 없음` 0.75x (12%) / 개편 전 평가는 `AI 판정 {통과·주의·제외}` + AI 확신도 / AI 미사용 봇은 `정량 규칙 진입` + 기존 안내. 본문은 AI 요약, `reason` 끝 AI 요약 중복은 제거. ② 진입 경로 한국어(`WHY_PATH`: b4_breakout `20일 돌파 모멘텀 (B4)` · rs_leader `주도주 Top 6 (B2)` · core_etf/rs_satellite `코어-위성` · 초단기는 `scalp_track`). ③ 2×2 칸(진입가 · 손절선 % / 목표가 · 손익비 또는 `트레일링 청산`·`규칙 청산` + 봇별 청산 규칙 / 시장 강세 N위 · 거래량 · RSI / 신뢰도 · 정량 · 펀더멘탈). ④ Bull / Bear 카드(Veto 면 `치명적 차단 사유` 빨강, 모바일 1열). ⑤ 접이식 `<details>`(기본 닫힘) — 4대 함정 2×2(해당 코드만 `차단 사유`), 긍정 · 위험, 참고 뉴스 · 공시(있을 때만), `모델 · 판단일`.
- CSS `.ab-wb*` · `.ab-wg`/`.ab-wc*` · `.ab-wcase*` · `.ab-wf*` · `.ab-wv*`(style.css 끝). `ai_bots.js?v=55` · `style.css?v=209`(ai_bots.html) · SW `sa-v200`.
- 확인: Playwright 1280 · 390px 에서 v2 AI(강한 호재) · Veto · 개편 전 평가 · 기준선 정량 · 중장기 주도주 5종(테스트 데이터 주입) — 콘솔 오류 0 · 가로 넘침 0 · 접이식 열기/닫기 정상.

---

## 🧭 발굴 추세 셋업 카드 시안 A · 용어 · 정렬 직관화 (2026-12-08, `sa-v199`, 프론트 전용)

- 라벨만 교체(내부 키 · API 불변): 상승 임박 → **진입 대기** · 상승 지속 → **추세 진행** · 하락 임박 → **이탈 임박**, RS → **강세**(`trRsWord` 로 `trend_note` 표시 치환). 정렬 `시장 강세순`(rs) · `진입 임박순`(early: 진입 대기 |20일 고가 거리| → 추세 진행 경과일) · **`이탈 위험순`**(risk 신규: 이탈 임박 → 추세 진행, 20일선 여유 적은 순) · `진입 후 수익률순` · `점수순`, URL `sort=risk`. `점수 기준` → `매매 기준 안내`(v2 3단계 · 강세 순위 · 보조 배지 설명, 실제 기준 값 그대로 — 진입 대기는 강세 상위 20% 또는 15위 안 · 20일 고가 -3% 이내).
- 카드 `trendCard`: 강세 칩(`강세 N위` Top 6 강조 · `강세 상위 N%`), `RS +xx` 꼬리 제거, 추세 진행 보조 배지 `trSubBadge`(꺾임 직전 = 20일선 여유 ≤ 2.5% 또는 +15% 뒤 고점 -7%↓ / 진입 적기 = D+5 이내 또는 여유 2.5~5%), 하단 액션 존 `trActZone`(1줄 핵심 수치 · 기준선 게이지 `.tr-gauge` · 2줄 메타 — 진입 대기 20일 고가까지(-4~0% → 12~96%) / 추세 진행 `MM.DD 진입 → 수익률` · 매도선 여유(0~12% → 15~95%) / 이탈 임박 사유 · 20일선 아래면 100%, 상태 없음은 같은 틀 · 게이지 없음). 20일선 여유는 `price / ma20` (장중 실시간가, 없으면 `ma20_gap`). 스파크라인 색 `#22c55e` · `#f59e0b` · `#f04452`. `screener.js?v=37` · `style.css?v=208`(screener.html) · SW `sa-v199`.

## 📈 차트 전략 오버레이 정리: 돈치안 → 20일 돌파 (2026-12-08, `sa-v198`)

- 종목 상세 차트 지표 바: `돈치안` 칩을 `MA · BB · 일목` 그룹에서 빼 `VWAP · ORB` 옆 전략 오버레이 자리로(`#chartBreakoutBtn` '20일 돌파', `data-ind="donchian"` 저장 키 유지). `chart.js` `brkAvail`(일봉만) · `ovAvail`(5분 · 10분 · 1시간) → 분봉 = VWAP · ORB / 일봉 = 20일 돌파 / 주봉 · 월봉 = 둘 다 숨김, 둘 다 숨으면 앞 구분선 `#chartStratSep` 도 숨김. 20일 고가 · 20일선은 일봉에서만 그림. 1시간봉은 VWAP 만(ORB · HOD 는 15분 구간이라 1시간 봉으로 계산 불가 → `orb` null). `chart.js?v=10` · SW `sa-v198`.

## ⚡ 초단기 모멘텀 부분 리밸런싱 실현손익 즉시 반영 (2026-12-08, `sa-v197`)

- `bot_trader.stats` 의 `realized_pnl_krw` = CLOSED 포지션 합 + **OPEN 포지션만** 신호 evidence `rebalance.realized_pnl_krw`(`_rebal`) — CLOSED 는 청산 때 `_sync` 가 이미 합산하므로 중복 없음. 승률 · 거래 수 · 손익비는 CLOSED 기준 그대로. SW `sa-v197`. 테스트 `tests/test_bot_scalp.py` [3-4] stats.

## ⚡ 초단기 모멘텀 구 25% 포지션 절반 리밸런싱 (2026-12-08, `sa-v196`)

- app 시작 `bot_scalp.rebalance_half_125`(ai_cache `bot_v2_scalp_rebalance_half_125` 1회, `fix_slot_125` 다음): 이 봇 OPEN 포지션 중 max(매수원가, 평가금) ≥ 시작 자본 18% · 2주 이상만 `qty // 2` 매도(현재가 = 토스 묶음 시세, 없으면 진입가 · 미국 원화 환산 · 수수료 `fee_rate`) → 포지션 · 보유 수량 축소(OPEN · ACTIVE 유지) · 현금 복원 · 매도 거래(note '비중 리밸런싱 (25%→12.5%)') · 신호 evidence `weight` 0.125 + `rebalance`(판 몫 원가 · 매도대금) · 표시 행 한 커밋 → 오늘 자산 스냅샷 갱신. 나중에 남은 몫이 청산되면 `bot_trader._sync` 가 `rebalance` 몫을 포지션 실현손익 · 수익률에 합산. 다른 봇 · 12.5% 포지션 무변경. SW `sa-v196`. 테스트 `tests/test_bot_scalp.py` [3-4].

## ⚡ 초단기 모멘텀 시장별 4슬롯 × 12.5% + 미체결 슬롯 점유 버그 수정 (2026-12-08, `sa-v195`)

- 원인: 한 계좌(1억)에서 시장별 4슬롯 × 25% → 미국 3 + 한국 1 로 현금 소진 뒤에도 한국 신호가 ACTIVE 로 생겨 계좌에선 SKIPPED(미체결)인데 슬롯 4/4 점유. 또 bot_engine.D 에 BotPosition 이 없었고, bot_trader 최대 보유는 두 시장 합산 4였다. 수정: `bot_scalp.BASE_WEIGHT` 0.125 · 기본 params `risk.max_weight` 0.125 · `slot_weight_pct` 12.5(소수) / `run_tick` 이 sync 직후 이번 틱 신호 중 OPEN 포지션 없는 것 CANCELLED(`cancel_reason` unfilled, sync 예외면 안 함) / `_open_signals` SKIPPED 포지션 신호 제외(포지션 행 없음 = sync 전은 그대로 셈) / `bot_trader.open_count` 초단기만 같은 시장(통화) 포지션 수 / app 시작 `fix_slot_125`(ai_cache `bot_v2_scalp_slot125_fix` 1회: DB params max_weight 0.125 + OPEN 포지션 없는 이 봇 ACTIVE 신호만 취소 — 보유 · 현금 · 다른 봇 무변경, 기존 보유분은 자연 청산까지 25% 그대로). 문구 `_bot_summary` · `ai_bots.js?v=54`(시장별 4×12.5%) · SW `sa-v195`. 테스트 `tests/test_bot_scalp.py` [3-3] · run_tick 미체결.

## 🔌 LLM 호출 계층 안정화 · 티어 라우팅 · Structured Output (2026-12-08, `sa-v194`)

- `app.py` AI 계층(호출처 · 기존 인자 그대로, 계좌 · UI 무변경): `_gemini_once` `response_schema`(json_mode 면 `responseSchema`) · 400 이면 thinkingConfig · temperature · responseSchema 중 해당 키만 빼고 최대 4회 / `_openai_compat_once` qwen3 추론 계열 · `<think>` 제거 / 스레드당 `requests.Session`(`_ai_http`) / 기본 목록 Gemini `flash-lite-latest · flash-latest · 3.5-flash-lite · 2.5-flash-lite`, Groq `gpt-oss-120b · qwen/qwen3.8-27b(프리뷰) · gpt-oss-20b` / 티어 `_ai_chat(tier=, response_schema=)` · `_ai_json(tier=, schema=)` — `fast`(기본) Flash-Lite 우선 · `smart` 정식 Flash 우선(`_pick_gemini_models(names, tier)`, gemini 모델 캐시는 목록 API 원본, `GEMINI_MODELS` 있으면 그 순서) / `_ai_json` 깨진 JSON 이면 다음 모델로 최대 2번 더(`_AI_PARSE_RETRY_MAX`) · `_extract_json_obj` · 중첩 문자열 한자 정화 `_strip_hanja_deep` / `_has_any_ai_key`(AI_BACKUP_* 포함) 로 기업 소개 · 코치 · 리뷰 · `_ai_status` · 진단 경고 통일, `/api/debug/ai` gemini `models_smart`. `bot_assess` = `tier="smart"` + `bot_engine.VETO_SCHEMA`. SW `sa-v194`. 테스트 `tests/test_ai_provider_layer.py`.

## 🛡️ StockAnalyzer v2 — 공격형 모멘텀 (AI) Veto 필터 + 촉매 차등 비중 (2026-12-08, `sa-v193`)

- DB 마이그레이션 · 추가 LLM 호출 · 계좌 리셋 없음. `bot_engine.get_or_create_assessment` 1회 호출을 모멘텀 리스크 검증관 프롬프트(temperature 0.1)로 교체: 입력 `assess_facts`(종가 · 등락률 · 거래량 배수 · 20일돌파폭 · RS상위% · 펀더멘탈 점수 — RSI · BB · MA 배열 · 구름대 · DCF · 애널리스트 목표가 제거) + 뉴스 6 · 공시 14일 유지, 출력 `bull_case` · `bear_case` · `veto` · `veto_code`(mna_cap · dilution · fatal_event · rumor_only) · `catalyst_grade`. `veto_mapping` 이 결정적으로 `size_mult`(Veto 0 / strong 1.25 · normal 1.0 · none 0.75) · 기존 컬럼(verdict reject/pass/caution · confidence 25/92/85/75 · fatal_risk · catalyst) 산출, payload `out` 에 저장. 진입(`_final_check` kind `b4` + AI)은 Veto 만 기각(`AI Veto (code) · 요약`) · 신뢰도 75 컷 제외, evidence `ai_veto` · `catalyst_grade` · `size_mult` · `bull_case` · `bear_case`. `bot_trader.buy_weight` → `catalyst_mult`(공격형만 [0.75, 1.25] 클램프 → 12 / 16 / 20%), 기준선 정량 1.0x(16%) 고정. 개편 전 형식 평가 재사용분은 컬럼 판정 · 1.0x. `_bot_summary` b4 문구 · SW `sa-v193`. 테스트 `tests/test_bot_ai_veto.py`.

## 🧹 StockAnalyzer v2 마무리 정리 패치 (2026-12-07, `sa-v192`)

- v1 잔여 3건 정리(레이아웃 · 5개 봇 계좌 · 포지션 무변경): ① 앱 기동 때 `bot_report.clean_v1_postmortem` 이 v1 주간 손절 오답노트 캐시(`bot_weekly_postmortem`)를 1회 삭제(표시 `bot_v2_clean_postmortem`, 같은 커밋 · 멱등, 주차 표시 `bot_pm_done:*` 는 유지 → 다음 주 토요일 배치가 새로 생성) ② 스크리너 9번째 프리셋 `📈 55일 돌파` → `📈 20일 돌파 + RS`(키 `trend_long` 유지 · `screener.rs20_map`: TrendSetup 종가 > `high20` · `rs_pct` ≤ 15, `rs_score` 내림차순, 배지 `20일 돌파` · `RS 상위 N%`, `dc55_high` 컬럼 유지) ③ `/ai-bots` 부제 '왕복 거래비용 반영'. 캐시 `screener.js?v=36` · SW `sa-v192`. 테스트 `tests/test_trend_fund_gate.py` [3][5].

## 🔁 StockAnalyzer v2 — PR 3 나머지 4개 봇 교체 · AI 대조군 변경 · 1억 1회 리셋 (2026-12-07, `sa-v191`)

- 한 줄 요약: `intraday_scalp` 를 뺀 4개 봇을 v2 규칙으로 교체 — `aggressive_momentum` → **공격형 모멘텀 (AI)**(B4) · `baseline_quant` → **기준선 정량**(B4, 공격형과 파라미터 100% 동일 · AI 만 없음) · `trend_long` → **중장기 주도주**(B2) · `balanced_swing` → **코어-위성 안정형**(B5). AI 검증 효과 비교는 공격형(AI) vs 기준선. 앱 시작 때 4개 봇 1억 1회 리셋.
- `bots/bot_engine.py`: `B4_PARAMS`(20일 고가 돌파 + RS 상위 15% · AI 신뢰도 75 · 갭 6% · 손절 -7% · +15% 뒤 고점 -10% 트레일링 · 종가 < MA20 청산 · 6종목 × 16% · 하루 신규 3 · 섹터 35%, time_stop 없음 · 목표가 없음), `strategy_params(key)`(기준선 = 공격형 복사), kind `b4` · `leader` · `core`(`V2_KINDS`, `ROTATION_KINDS`). B4: `b4_pass`(배치 일봉 `high20_of` + RS), `plan_levels` 손절만, `_bar_exit` b4 분기(손절/트레일링), MA20 종가 청산은 `ma20_close_exit`. B4 두 봇 모두 매크로 조정 · 주도 섹터/테마 가산 · 추세 정책 · `AI_RISK_EXIT` · 현금 버퍼 · 하루 손실 한도 없음, 실적 블랙아웃은 한국 · 미국 둘 다(기준선 한국 예외 제거).
- 회전형(B2 · B5, AI 호출 0): `rotation_signals` — 지수 종가 > 120일선(`trend_setups.regime_of` → `D["regime"]`)일 때만 RS 순위(`trend_setups.rs_map` → `D["rs_map"]`, 장 마감 `on_features` 가 방금 저장한 TrendSetup 순위 · 없으면 배치 일봉 `local_rs`)로 시장 슬롯 채움. B2 = RS 6위 안 · 17% · 시장별 3(합 6). B5 = 코어 ETF(미국 QQQ · 한국 069500.KS, 각 25%, 일봉 없으면 자리만 비움) + 위성 RS 4위 안 12.5%(시장별 2, 합 4). 목표/손절 NULL, 비중은 evidence `weight` → `bot_trader.signal_weight`. `rotation_exits`(체결 당일 제외 · 그날 종가): 120일선 아래면 코어 포함 전부 `REGIME_EXIT`, 위성 · 주도주는 RS 15위 밖/순위 밖이면 `RS_EXIT`(RS 자료 10종목 미만이면 생략). 갭 가드 · 실적 블랙아웃 · 섹터 상한 미적용.
- 장중 돌파(`bot_intraday.run`) 스케줄러 호출 제거 + `_run` 에 v2 kind 가드(모듈 · 코드는 남김). `bot_risk.KILL_KEYS` 에 기준선 추가(5개 봇 모두 누적 MDD -15%), `CASH_BUFFER_DEFAULTS` · `TREND_POLICY` · `PULLBACK_BOTS` 는 은퇴한 안정형만.
- 리셋 `bot_engine.reset_v2_pr3`(앱 시작, ai_cache `bot_v2_reset_pr3_4bots` 같은 커밋): 4개 봇 이름 · 이모지 · kind · use_ai · params 강제 동기화 · 신호/포지션/보유/거래/스냅샷 삭제 · 알림은 남기고 `signal_id` NULL · 현금/시작 자본 1억 · 킬 스위치 해제. 표시가 있으면 이름 · kind · use_ai 만 다시 맞춤(튜닝 params 존중). 초단기 모멘텀 · 은퇴 전략 무변경.
- API: overview `ai_comparison`(= `comparison` 별칭, 공격형(AI) vs 기준선 + `label`) · `ma120_regime`{US, KR}. 상세 보유에 `rs_rank` · `role` · `to_ma20_pct`, `to_stop_pct` 는 손절가 없으면 null. `_bot_summary` 에 b4 · leader · core 문구. 상태 `RS_EXIT` · `REGIME_EXIT`(notifier · ai_bots.js · notify.js · main.js 라벨).
- 화면(`/ai-bots`, 레이아웃 · CSS 불변): 칩 · 짧은 이름 교체, 배지 `정량 RS 주도주` · `정량 코어-위성`, `#abRegime` 시장 행에 `S&P 500 / KOSPI 120일선 위·아래 ±x.x%` 필, 손실 한도 게이지에 기준선 추가, 비교 카드 부제 '동일 B4 정량 규칙에서 AI 검증 유무 비교', 보유 표 칸 `RS 순위`(주도주 · 코어-위성) / `20일선까지`(B4), 실행 로그 규칙 목록 교체, `NO_AI_STRATEGIES` 4개. ROI 실증 ② 는 AI 봇 = 공격형(AI)(+ 은퇴 안정형 기록).
- 테스트: 신규 `tests/test_bot_v2_pr3.py` 46(B4 쌍 동일 · 경계 · 손절/트레일링, B2 진입 · 슬롯 · 국면, B5 코어/위성 비중, RS/REGIME 청산 · 체결 당일 제외, 격리 메모리 DB 리셋 멱등 · 초단기 무변경, overview 비교 쌍). 폐기된 동작 테스트 6개 삭제(`test_balanced_ma20_exit` · `test_bot_trend_integration` · `test_bot_intraday` · `test_bot_intraday_gap` · `test_bot_intraday_leading` · `test_bot_phase3`), 6개 수정(`test_bot_trend_long` 은 종목 상세 부분만, `test_trend_fund_gate` 봇 배치 절 제거, `test_leading_sector_and_bull_override` · `test_theme_map` · `test_bot_phase1/2/4` · `test_bot_killswitch_and_freshness` · `test_us_23h_session` v2 기준). 전체 pytest 37 통과.
- 캐시: `ai_bots.js?v=53` · `notify.js?v=16`(5개 템플릿) · `main.js?v=152` · SW `sa-v191`(CSS 변경 없음).
- 미검증: 운영 첫 장 마감 배치(실제 RS · 120일선 자료)와 실제 체결은 확인 못 함. 069500.KS · QQQ 는 유니버스 밖이라 배치 때 1회 추가 다운로드(실패하면 코어 자리 비움).

## ⚡ StockAnalyzer v2 — PR 2 초단기 모멘텀 (A5+A1) 교체 · 1억 리셋 (2026-12-07, `sa-v190`)

- 한 줄 요약: `intraday_scalp`(장중 단타 5트랙 · 당일 청산)를 **초단기 모멘텀**(A1 오전 갭 15분 ORB + A5 오후 HOD 재돌파, 4×25% 슬롯, 최대 5거래일 보유 + 트레일링, 누적 MDD -15%)으로 인플레이스 교체. 키 · kind `scalp` · 스케줄러 1분 슬롯 `run_tick` 은 그대로, 새 스레드 · 외부 유료 API 없음. 나머지 4봇 로직 · 이름 · AI 검증 효과 비교 쌍은 그대로(PR 3 범위).
- `bots/intraday_bars.py`: `regular_indicators` 에 `orb15_high/low`(`ORB_MIN` 15, `orb_high` = 15분) · `open_px` · `hod` · `hod_prev`(최근 5분 제외 당일 고가) · `hod_age_min`, `gather_rows` 에 `ma20`(DB `TrendSetup`).
- `bots/bot_scalp.py`: `TRACKS` = `A1_GAP_ORB`(개장 15분 ~ 3시간 · 갭 +3.0%↑ · 현재가 > `orb15_high`) · `A5_HOD_REBREAK`(개장 180분↑ · 현재가 > MA20 · 30분 이상 지난 HOD 재돌파). 진입 · 청산 모두 정규장만. 청산 = 초기 손절 -3% → +3% 도달 뒤 고점 대비 -3% 트레일링(`TRAILING_STOP`/`TRAILING`) → 보유 5거래일(진입일 = 1일) 마감 10분 전 `TIME_STOP`/`MAX_HOLD_5D`. 45/60분 시간 손절 · 마감 청산 제거(오버나잇 허용). `MAX_POSITIONS` 4 · `BASE_WEIGHT` 0.25 · `size_mult` 1.0, `entry_gate` = 슬롯 4개 + 킬 스위치만(하루 횟수 · 일일 -2.5% 한도 제거). 킬 스위치는 `bot_risk.KILL_KEYS` 에 추가해 다른 봇과 같은 누적 MDD -15% 공통 장치.
- 1회 리셋 `reset_v2`(앱 시작, ai_cache `bot_v2_reset_intraday_scalp` 플래그 — 같은 커밋에 저장해 멱등): 이 봇 계좌의 보유 · 거래 내역 · 자산 스냅샷 · `bot_positions` · **이 봇 신호 전체**(종료된 것 포함, 알림 행은 남기고 `signal_id` 만 NULL) 삭제 → 현금 · 시작 자본 1억, 킬 스위치 잠금 해제, 이름 · params 동기화. 운영에서는 이 PR 배포 후 첫 시작 때 1번 실행된다. 다른 4봇 계좌는 건드리지 않음. 이름은 `sync_name` 이 매 시작 때 '초단기 모멘텀' 으로 맞춤.
- API: `scalp_status`(상세 · overview) 시장별 `open_positions` · `max_positions` · `slot_weight_pct` 25 · `mdd_pct` · `kill_switch_pct` -15 · `max_hold_days` 5 · `trail_*`, 상세에 `track_stats`(A1/A5 승률 · 평균 보유일 · 트레일링 청산 비중), 보유 `scalp` = `position_meta`(`held_days` · `max_hold_days` · `trailing_active` …).
- 화면(`/ai-bots`, 레이아웃 · CSS 불변): 이름/칩 `초단기` · `A5+A1 돌파` · `4×25% · 5일`, 배지 `정량 모멘텀`, 상태 바 `슬롯 N/4종목 (종목당 25%)` · `누적 MDD X.X% / -15%` · `최대 5거래일 · 트레일링`, 사후 검증 스트립 4칸(A1 · A5 승률 · 평균 보유일 · 트레일링 청산 비중), 보유 표 `보유일 (N일 / 5일)`, `#abRegime` 게이지는 다른 봇과 같은 MDD vs -15%. 알림 설정 배지 `정량 모멘텀`.
- 미검증: 손절 -3% · 트레일링 +3%/-3% · A5 HOD 30분 · A1 창 15~180분 · 섹터 50% 는 백테스트 없이 정한 초기값. 운영 반영 · 실제 체결은 확인 못 함.
- 캐시: `ai_bots.js?v=52` · `notify.js?v=15`(5개 템플릿) · SW `sa-v190`(CSS 변경 없음 → `style.css?v=207` 유지).
- 테스트: `test_bot_scalp` 80(A1/A5 경계 · 5번째 종목 차단 · 45/60분 · 마감 강제 청산 없음 · `MAX_HOLD_5D` · 트레일링 · 킬 스위치 · 리셋 멱등) · `test_bot_killswitch_and_freshness` 28.

## 📈 StockAnalyzer v2 — PR 1 공통 엔진 인플레이스 (2026-12-07, `sa-v189`)

- 한 줄 요약: 추세 셋업 · 종목 상세 추세/단기 탭을 v2 공통 엔진(RS 주도주 · 20일 고가 돌파 · 20일선/트레일링 청산 · 지수 120일선 국면 · A5+A1 단기 체크)으로 교체. **`bots/` 엔진은 변경 없음**(PR 2 · 3 범위), `trend_state_map` 인터페이스 그대로.
- DB: `TrendSetup` 4컬럼 `rs_score` · `rs_rank` · `rs_pct` · `high20` (app.py 자동 ALTER).
- `screening/trends_scanner.py`: `SCORE_VERSION=3`(시작 때 시장별 1회 재확정), RS = 0.6×60일 + 0.4×20일 수익률(`rs_score_of`), `market_context_from_df` 에 `above_ma120` · `ma120_dist_pct`, `defense_fields` 에 `high20` · `rs_score`. 상태 v2: `turning_up` = (RS 상위 20% 또는 15위↓) · 종가 ≥ MA20 · 20일 고가 -3% 이내 미돌파 / `uptrend` = 종가 > MA20 · (B2 RS ≤ 15위 또는 B4 상위 15% + 최근 20일 돌파) / `turning_down` = 5일 안 uptrend + (20일선 이탈 한국 2일·거래량 음봉 · 미국 1일, 또는 +15% 후 고점 -10%, 또는 RS 15위 밖으로). B2 는 명세 그대로 `rank ≤ 15` 로 판정(Top 6 은 화면 배지 · 진입 구간 표시). 과거 uptrend 판정은 직전 저장 순위(`prev_rs_rank`)를 근사로 씀.
- `screening/trend_setups.py`: 2-Pass(1차 점수 → 거래대금 하한 통과 종목 RS 순위 `assign_rs` → `finalize`), 청크 `rebuild` 는 결과 · 꼬리 160봉을 모았다가 마지막에 한 번 저장. API 항목 `rs_*` · `high20` · `breakout20` · `high20_pct`, `sort=rs`(기본), `meta[시장].regime` + 최상위 `regime`(`regime_of`: 메모리 → ai_cache `trend_regime:{시장}`, 외부 호출 0). 전진 검증 청산 v2 = `ma20_break`(종가 < MA20) · `trail_10pct`(+15% 뒤 고점 -10%), 60일 만기 · -7% 손절 제거, 이미 closed 기록은 건드리지 않음.
- `/screener?tab=trends`: 제목 옆 `#trRegimeChip`(120일선 위 초록 / 아래 장미색 '진입 보류', 한국 = KOSPI · 미국 = S&P 500), 정렬 `RS 주도주순`(기본), 세부 패턴 B2 · B4, 카드 티커 옆 `.tr-rs-chip` · 스트립 오른쪽 `RS +XX.X`(줄이 늘면 그 카드만 숨김 `fitRsTails`), 점수 기준 · 누적 검증 툴팁 v2. 구조(5탭 · KPI 2모드 · 상태 필 4 · `.tr-card2` 3단 높이) 불변.
- 종목 상세: `ai_analysis.trend_long_plan(..., **v2)` 에 `high20` · `ma20` · `dist_*` · `breakout20` · `rs_score/rank/pct` · `ret60/20` · `index_above_ma120` · `ma120_dist_pct` · `index_name` · `trail_trigger_pct 15` · `trail_stop_pct 10` · `v2_state`(`tl_v2_state` 배너 우선순위), `high55` · `low20` · `signal_state` · `entry_ready` 는 호환 유지. `/api/analyze` 가 DB `TrendSetup` RS 값 + `regime_of` 로 다시 만듦(외부 호출 0), `apply_live_price` 가 실시간가로 20일 고가 · 20일선 거리 재계산. `_ANALYZE_VER` v16. 화면 `#tlBanner` 4단계 · 3칸(돌파 기준가 20일 고가 / 추세 청산선 20일선 / RS 순위 · 트레일링, 칸 높이 이전과 동일 확인) · `#tlMeta` · 매매 전략 탭 v2(구간 맵 · 4행 · 신규/보유 카드) · `#trendGuide` A5+A1 체크 줄. 차트 돈치안 칩 = 20일 고가 · 20일선(받은 봉으로 계산), `VWAP · ORB` = 개장 15분 ORB(10분봉은 첫 2봉 근사) + HOD 선.
- 지수 표기는 데이터가 `^GSPC` 라 'SPY' 대신 'S&P 500'. RS 순위는 서버에서 첫 재확정(SCORE_VERSION 3) 또는 장 마감 배치 뒤부터 채워짐 — 그 전엔 화면이 '상위 -'.
- 캐시: `style.css?v=207`(5개 템플릿) · `screener.js?v=35` · `main.js?v=151` · `chart.js?v=9` · SW `sa-v189`.
- 테스트: `test_trend_states` 58 · `test_trend_signal_logs` 42 · `test_screener_lead_trends` 28 · `test_bot_trend_long` 74(v2 plan · 경계 · apply_live_price) · 나머지 추세 3종 통과, 전체 pytest 42 통과.

## ⚡ 장중 단타 하루 진입 한도 상향: 정규장 20 + 시간외 10 (2026-12-07)

- 한 줄 요약: `intraday_scalp` 시장별 하루 진입 한도를 6회 → **정규장 20회 + 시간외 10회(서로 독립, 합계 30회)** 로 올렸다. 시간외 10회를 다 써도 정규장 20회는 그대로 남는다.
- `bots/bot_scalp.py`: `REG_MAX_TRADES = 20` · `EXT_MAX_TRADES = 10` · `MAX_TRADES = 30`, `trade_cap(session_type)`. `session_counts(D, market, day)` 가 오늘 신호 evidence `session_type`(없으면 `session` 으로 판정)으로 정규장/시간외 수를 센다. `entry_gate(open_n, trades_today, day_pnl, kill_latched, session_type="regular")` 는 그 세션 종류의 진입 수만 비교(사유 `정규장 하루 20회 도달` / `시간외 하루 10회 도달`). `run_tick` 은 현재 세션 종류의 수(`sess_n`)를 넘기고 진입마다 +1.
- 그대로 둔 것: 킬 스위치 -2.5%(검사 순서도 맨 앞) · 최대 4종목 · 같은 종목 60분 쿨다운 · 5트랙 진입/청산 조건 · 비중 · 다른 4개 봇.
- `market_daily`(→ 상세 `scalp_status.markets` · overview 가벼운 `scalp_status`) 에 `reg_trades_today` · `reg_max_trades` · `ext_trades_today` · `ext_max_trades` 추가, `max_trades` 는 30.
- 화면: 상태 바 `오늘 X/30회 (정규 A/20 · 시간외 B/10)`(괄호 부분 `em`, `.ab-sc-trades` 가 좁으면 줄바꿈), 규칙 · 킬 스위치 줄 · 상세 API `limits` 문구를 `정규장 20회 + 시간외 10회 (시장별 최대 30회)` 로. 예전 응답(필드 없음)이면 괄호 없이 `X/Y회` 만.
- 캐시: `ai_bots.js?v=51` · `style.css?v=206`(5개 템플릿) · SW `sa-v188`.
- 테스트 `tests/test_bot_scalp.py` 95개(+8): 시간외 10회 차단 · 시간외 소진 뒤 정규장 독립 허용 · 정규장 20회 차단 · 합계 30 · overview `markets.KR/US` 한도 30/20/10 · 오늘 수 = 정규 + 시간외.

## ⚡ overview 에 장중 단타 일일 손익 scalp_status (2026-12-07)

- `/api/ai-bots/overview` 의 `intraday_scalp` 항목에만 가벼운 `scalp_status` 추가: `bot_scalp.daily_summary()` → 최상위 = 대표 시장 + `markets: {KR, US}` 각 `day · session · session_label · trades_today · max_trades · open_positions · max_positions · daily_pnl_pct · kill_switch_pct(-2.5) · kill_switch_active`(감시 목록 · 통계 없음, 시장당 DB 조회 2회, 실패 시 None). 계산은 `market_daily()` 하나를 `market_status` 와 공유(상세 응답 값과 동일). 화면 '시장 국면 & 리스크' 장중 단타 게이지가 `장중 단타 (일일)` = 한·미 중 손실 큰 쪽 vs -2.5% 로 바뀜, 모바일 요약 '최대 MDD' 는 각 봇 `stats.mdd_pct` 만. 캐시 `ai_bots.js?v=50` · SW `sa-v187`. 테스트 `tests/test_bot_scalp.py` 4건 추가.

## 📊 /ai-bots 매매 이력 0px 잘림 수정 + 시장 국면 & 리스크 (2026-12-07)

- `#abDetail` 을 `.ab-duo` 밖 아래 풀폭으로 이동, 우측 슬롯은 `#abRegime`(`renderRegimeRisk(OV)` — overview 응답만: `recent_runs` 시장별 최근 비휴장 배치의 국면 배지(`bull_override.applied && label` 우선, risk_on 초록 · 지수 강세 완화 노랑 · risk_off 빨강 · 중립 회색) · 사유 · 주도 섹터 2개 + 4봇 손실 한도 게이지(중장기 · 공격형 · 균형형 = MDD vs `killswitch.threshold`, 장중 단타 = overview 에 일일 손익이 없어 MDD vs -2.5%, 60%↑ 주황 · 발동 빨강 + 배지, 기준선 정량 제외)). 높이 잠금(`.ab-duo > .ab-detail { contain: size }` · `:has(#abRules)` · 패널 `flex: 1 1 0; min-height: 0`) 제거 → 표는 `max-height: 560px` + sticky 머리글. `.ab-duo` PC 1.45:1 · 768~1099 1.32:1(컴팩트) · 모바일 1단 + 접이식 요약 바(`.ab-regime-acc` · `.is-open`, ≤419px 은 제목 / 요약 칩 2줄). 캐시 `ai_bots.js?v=49` · `style.css?v=205` · SW `sa-v186`.

## 🛑 /ai-bots 킬 스위치 카드 경고 겹침 수정 (2026-12-07)

- PC 5열 · 2×2(768px↑) 킬 스위치 카드: `.ab-card-kill > .ab-card::before` 62px 여백을 뒤쪽 `.pg-aibots .ab-card::before`(왼쪽 3px 색 띠, `position: absolute`)가 덮어써 경고 · '수동 재가동'이 이름 · 배지 · 수익률 위에 겹치던 문제 → 배너 absolute 겹침을 없애고 카드 머리에 붙인 흐름 배치(배너 위 모서리만 둥글게 · 카드 위 모서리 0, 색 띠 그대로), 같은 행 카드는 그리드 stretch 로 높이 일치. 768~1099px 5번째 가로 배너(PR #207)의 경고 한 줄은 유지하고 `padding-top: 58px` 겹침 여백만 제거(흐름 배치라 불필요). 모바일(≤767px) 리스트는 그대로. Playwright 모의 overview(`killswitch.active` · `dd_pct -15.3`)로 360 · 820 · 1099 · 1100 · 1280 × 2번째/4번째/5번째 봇에서 배너 하단 < `.ab-card-top` 상단 확인. `style.css?v=204` · SW `sa-v185`.

## 🧩 /ai-bots 요약 카드 3단계 반응형 (2026-12-07)

- 모바일(≤767px) 5줄 리스트 보조 줄 `.ab-card-mini` → `승률 · 보유 · 청산 · MDD` 4개(`.ab-mini-in` flex-wrap · tabular-nums, 줄 맨 앞 구분점은 margin-left 음수 + overflow 로 숨김, MDD 음수 하락 색). 폴드 · 태블릿(768~1099px) 2열에서 풀폭으로 남는 5번째 카드(`.ab-cards.n5 > .ab-card:last-child:nth-child(odd)`, 킬 스위치 래퍼 포함)는 가로 슬림 배너: 좌측 이름 · 배지 / 수익률 · 자산, 우측 `.ab-sbs` 1줄 4칸, 태그 숨김, 대조군 그라데이션. 킬 스위치 발동 시 배너 위 경고는 한 줄 + `padding-top: 58px`. PC 5열 · 모바일 리스트 구조 불변. 캐시 `ai_bots.js?v=48` · `style.css?v=203` · SW `sa-v184`. (참고: PC · 2×2 카드의 킬 스위치 경고는 `.pg-aibots .ab-card::before` 왼쪽 색 띠가 62px 여백 `::before` 를 덮어써 카드 윗부분과 겹치는 기존 문제가 있음 — 이번 범위 밖)

## 🕘 종목 상세 분·시간봉 한국 시간 표시 (2026-12-07)

- `chart.js` 분·시간봉(5분 · 10분 · 1시간)은 미국 종목도 X축 · 크로스헤어 · 상단 범례를 한국 시간(`DISPLAY_TZ='Asia/Seoul'`, 라벨 `YYYY-MM-DD HH:MM KST`)으로 표시. `render` 가 `dates`(KST 표시용) · `_exDates`(거래소 현지 시계 `S.tz`, 한국이면 같은 배열) · `_unix`(원본) 를 나눠 두고, VWAP · ORB(`scalpLevels`)의 정규장 · 거래일 · 개장 20분 판정과 `1D/3D/5D`(`applyRange`) 거래일 계산은 `_exDates`, 선 time 은 `dates` — 미국 정규장이 KST 자정을 넘어도 하루로 계산. 한국 종목 · 일/주/월봉은 동작 그대로(크로스헤어 라벨에 ' KST' 만 추가). 캐시 `chart.js?v=8` · SW `sa-v183`.

## 🔔 알림 설정 바텀시트 끌어 닫기 (2026-12-07)

- `notify.js` 드로어 전용 `bindSheetDrag` → 공용 `attachSheetDrag(sheetEl, dimEl, handleSelector, onClose)` (모바일 767px↓만, 6px 시작 · 80px 또는 0.4px/ms 플릭이면 닫힘 · 아니면 원위치, 끌기 직후 click 삼킴). 속도는 실제 move 표본 구간으로 계산, 손을 100ms↑ 멈췄다 떼면 플릭 아님. 드로어 `panel`/`dim`/`.nd-handle, .notify-head`, 설정 시트 `.sub-modal`/`.sub-overlay`/`.sub-grab, .sub-head`(열 때마다 다시 연결, `closeModal` 이 인라인 스타일 정리). 오버레이가 시트를 감싸므로 끄는 동안은 오버레이 opacity 대신 `background-color` 알파를 낮춤. CSS 모바일 `.sub-grab, .sub-head { touch-action: none }` · 핸들 터치 영역 패딩 10px 48px. 캐시 `notify.js?v=14` · `style.css?v=202` · SW `sa-v182`.

## 🔔 알림 설정 모달 리디자인 (시안 A · 토스형 슬림 시트, 2026-12-07)

- `notify.js` `openSettings()` · CSS `.sub-modal` 블록(프론트만 — `/api/signal-subscription` · `initPush` 절차 · DB 무변경, 기존 id · name 유지): 고정 헤더(종 아이콘 칩 · `알림 설정` · 부제 · 닫기) / 스크롤 `.sub-body` / 고정 `.sub-foot`(`#subMsg` · 닫기 · `#subSave`). PC 460px 중앙 모달 · 모바일 바텀시트(`.sub-overlay` 하단 정렬 · 핸들 · 20px 모서리, 끌어서 닫기는 없음). 카드 `--bg3`: 마스터 필 스위치(OFF 면 하위 3카드 opacity .42 · pointer-events none · `inert`), 받을 봇(이모지 제거 · `/ai-bots` 와 같은 3×16 컬러 바 — 단타는 `app.BOT_COLORS` 의 `#14b8a6` · 배지 AI 검증/정량 단타/정량 · 커스텀 체크 · `N / 5 선택`), 종목 범위 3칸 세그먼트(보유 종목이면 `실제 + 모의투자 포함`), 최소 신뢰도 칩 · 다크 슬라이더 · 프리셋 50/65/70/80/95, 공시 필 스위치(마스터와 독립), 이 기기 푸시(상태 점 + 텍스트, 버튼 문구 `테스트 발송` · `푸시 켜기/끄기`). 공용 `.sub-save` · `.sub-cancel` · `.sub-actions` · `.push-*`(다른 화면 사용) 규칙은 그대로. `notify.js?v=13` · `style.css?v=201` · SW `sa-v181`.

## 📱 /ai-bots 누적 수익률 차트 모바일 터치 가로채기 수정 (2026-12-07)

- `#abChart`(`ai_bots.js` `loadChart`)에 `handleScroll: false` · `handleScale: false`(드래그 · 핀치 · 휠 · 축 드래그로 그래프 이동/확대 없음, 기간은 `7D/30D/90D/전체` 버튼 + `fitContent()` 로만) · `trackingMode.exitMode = TrackingModeExitMode.OnTouchEnd`(4.1.3 에서 값 0 — 1 은 OnNextTap, enum 없으면 생략) · CSS `#abChart, #abChart canvas { touch-action: pan-y }`. 크로스헤어 · 범례 갱신은 그대로. `ai_bots.js?v=47` · `style.css?v=200` · SW `sa-v180`. 360px 터치 드래그(중앙 · Y축)로 페이지 스크롤 · 그래프 불변 확인(수정 전에는 스크롤 0px · Y축 확대 재현).

## 🐛 /ai-bots 보유 정렬 평가금액순 · 보유일순 복구 (2026-12-07)

- PR #201 에서 `by.ret` 끝에 붙인 한 줄 주석이 같은 줄의 `value` · `days` 키까지 주석 처리 → `평가금액순` · `보유일순` 선택 시 `by[k] is not a function` 으로 정렬 안 됨. 세 키를 줄바꿈해 복구(`ai_bots.js?v=46` · SW `sa-v179`). 5개 봇 × 360 · 1280 세 정렬 전환 · 매매 이력/신호 정렬 콘솔 오류 0 확인.

## 💱 /ai-bots 보유 수익률 원화 기준 통일 (2026-12-07)

- 보유 포지션 행(PC · 모바일)의 % 를 `unrealized_pnl_pct ?? return_pct`(원화 · 환율 · 매수 수수료 반영)로 — 아래 금액(`unrealized_pnl_krw`)과 부호 · 색이 항상 같음(미국 종목 환율 하락 때 `+2.44% / -38,189원` 엇갈림 해소). `수익률순` 정렬도 같은 값(매매 이력 · 신호 탭은 그 필드가 없어 기존 그대로), 헤더 툴팁 '원화 기준 수익률 · 평가손익 (환율·매수 수수료 반영)'. 프론트만, `ai_bots.js?v=45` · SW `sa-v178`.

## 🔢 /ai-bots 손익 금액 콤마 원화 통일 (2026-12-07)

- `ai_bots.js` `won()`(손익 전용)을 `만원` 축약 → **`±#,###원`**(`Math.round(v).toLocaleString('ko-KR') + '원'`, `0원` 은 부호 없음): 요약 바 평가손익 · 실현손익, 보유/매매 이력 탭 배너, 보유 행 평가손익, 매도 행 실현손익. 예 `+14,230원` · `-1,280,399원`.
- 자산 규모(`총 자산` · `현금` · `보유 평가금` · 보유 메타 `평가 N만원` · 매수 체결 금액)는 `krw()` 축약 그대로(`1.00억원` · `9,114만원`).
- 360px 요약 바 2×2 칸에서 큰 손익(`-1,266,169원 -12.17%`)이면 % 가 칸 밖으로 잘려 `.ab-sb2` 를 모바일에서만 `flex-wrap` → % 는 금액 아래 줄. 금액 자체는 줄바꿈 없음. PC 1280 은 1줄 유지.
- 버전 `ai_bots.js?v=44` · `style.css?v=199` · SW `sa-v177`. 확인: 5개 봇 × 360 · 1280(평가손익 -1,266,169원 · 실현손익 -3,518,969원 · 매도 +1,234,567원 가짜 응답) 가로 넘침 0 · 금액 줄바꿈 0 · 요약 바/배너 잘림 0 · 콘솔 오류 0, 단타 상태 바 · 한국|미국 토글 회귀 통과.

## 💰 /ai-bots 평가손익 · 실현손익 원화 표시 (시안 C, 2026-12-07)

- API(기존 필드 · 매매 로직 · DB 무변경, 추가만): `/api/ai-bots/<key>` 보유 항목에 `cost_krw` · `unrealized_pnl_krw` · `unrealized_pnl_pct`, `account` 에 `unrealized_pnl_krw` · `unrealized_pnl_pct`(보유 없으면 0 · 0.0) · `cost_krw`. 원가 = `bot_trader.position_cost_krw`(진입가 × 수량 × 진입 환율 × (1 + 매수 수수료), 단타는 `bot_scalp.fee_rate`) — 청산 때 `realized_pnl_krw` 계산과 같은 식이라 평가손익이 그대로 실현손익으로 이어짐(그래서 `unrealized_pnl_pct` 는 가격만 본 `return_pct` 와 수수료만큼 다름). `/api/ai-bots/<key>/trades` 매도는 기존대로 수수료 반영 `realized_pnl_krw`(pnl_basis net), 매수는 `realized_pnl_krw: null` 추가.
- 화면(`ai_bots.js`, 5개 봇 공통): 봇 이름 아래 초압축 요약 바 `.ab-sumbar` `총 자산 · 평가손익(±%) · 실현손익 · 현금`(tabular-nums, 한국식 + 빨강 `--up` / − 파랑 `--down`, PC 1줄 · 모바일 2×2), 기존 현금 · 손익비 칩 대신 — 손익비는 `전략 규칙` 옆 보조(`.ab-payoff`). 금액 표기 `won()`: `+3.7만원` · `-128.0만원` · 1억↑ `1.02억원`. 탭 배너 `.ab-tot`: 보유 = `보유 평가금 N만원 (M종목)` | `평가손익 ±X만원 (±Y%)`, 매매 이력 = `청산 N건 · 승률 X% · 손익비 Y` | `누적 실현손익 ±X만원`(봇 stats). 보유 행: 수익률 % 아래 손익 금액 2줄(`pnl2`), 메타 `평가 721만원`(PC 표는 티커 줄 아래 별도 줄, 열 제목 `수익률/손익` 2줄 — 1280px 보유 표 폭 기존과 같음). 매매 이력: 매도 = % + 실현 금액 2줄, 매수 = 체결 금액.
- 테스트 `tests/test_bot_pnl_fields.py` 12항목(원가 · 평가손익 · 계좌 합계 · 보유 없는 봇 0 · 매도 net / 매수 null). 버전 `ai_bots.js?v=43` · `style.css?v=198` · SW `sa-v176`.
- 확인: 5개 봇 × 360px · 1280px 요약 바 · 배너 · 2줄 행 · 가로 넘침 0 · 콘솔 오류 0(가짜 보유 · 매매 응답), 단타 상태 바 · 한국|미국 토글 회귀 통과. 실제 운영 계좌 숫자로는 미확인.

## 🔀 장중 단타 상태 바 한국 | 미국 전환 (2026-12-07)

- API: `scalp_status` 최상위 필드는 그대로(대표 시장 = 세션이 열린 쪽, 한국 우선 — 하위 호환) + `markets: {KR, US}` 추가. 각 시장 = `bot_scalp.market_status(D, market, now)`: `session` · `session_label` · `session_type` · `trades_today` · `max_trades` · `open_positions` · `max_positions` · `daily_pnl_pct` · `kill_switch_pct` · `kill_switch_active` · `eod_time_kst`(+`eod_time_local`) · `watchlist`(최대 15, 세션이 닫힌 시장은 []) · `watch_built_at` · `last_tick`. 레이더 항목 계산은 `_watchlist` 로 분리(내용 동일). DB · 메모리만, 외부 호출 0. 시장 하나가 실패하면 그 시장만 빠짐. `app.py` 는 변경 없음(`_scalp_status` 가 그대로 `status()` 를 내려줌).
- 화면(`ai_bots.js`): 상태 바 위 `한국 | 미국` 세그먼트(`.ab-sc-mkt`, 세션 열린 시장은 라벨 옆 `#14b8a6` 점, 상태 없는 시장은 비활성). 기본 = `scalp_status.market`, 누르면 메모리 `SC_MKT` 로 이 페이지 동안 유지(1분 재조회 · 레이더 접기/펴기 · 다른 봇 갔다 와도 유지, 새로고침하면 초기화). 상태 바(국기 · 세션 · N/6회 · 일일 손익/한도 · 마감 청산 KST) · `감시 중 N종목` · 레이더 카드가 선택 시장 기준으로 바뀜, 카드 링크는 `/stock/<t>?chart=5m&overlay=scalp` 그대로. `markets` 가 없는 예전 응답이면 토글 없이 기존 표시. 세션 · 재료별 승률 스트립 · 보유 · 신호 표는 기존대로 두 시장 합산.
- 무변경: 단타 매매 · 청산 로직, 1분 체크 주기, DB 스키마, 다른 4개 봇. 테스트 `tests/test_bot_scalp.py` 82항목(markets 키 · 필드 · 시장별 감시 목록 분리 · 최상위 하위 호환). 버전 `ai_bots.js?v=42` · `style.css?v=197` · SW `sa-v175`.
- 확인: 360px · 1280px 한국 ↔ 미국 전환 · 가로 넘침 0 · 콘솔 오류 0(가짜 `markets` 응답으로 확인, 실제 두 시장 동시 감시 데이터는 운영에서만 생김).

## 📈 장중 단타 2단계: 분봉 VWAP · ORB 오버레이 · 레이더 연결 (2026-12-07)

- 종목 상세 차트에 **5분봉** 추가(`5분 · 10분 · 1시간 · 일봉 · 주봉 · 월봉`): `INTRADAY_INTERVALS`·`_INTRA_TTL`(60초)·`build_chart_data` 에 `5m`, 토스 1분봉 → 5분 리샘플(`toss_api.get_intraday_df`), 폴백 yfinance 5분봉 1개월(리샘플 없음). 5분봉 기간 버튼 `1D · 3D · 5D · 전체`(기본 최근 100봉).
- `VWAP · ORB` 오버레이(`chart.js`, **추가 API 호출 0** — 받은 분봉 OHLCV 로 브라우저 계산): 마지막 정규장 봉이 있는 날(장 전 · 휴장일엔 직전 거래일)의 정규장(한국 09:00~15:30 봉 · 미국 09:30~15:59 봉, 거래소 현지 벽시계)만 — VWAP = 누적 Σ(((H+L+C)/3)×V)/ΣV, 청록 `#14b8a6` 2px + 오른쪽 라벨 `VWAP` / ORB = 개장 20분 봉(봉 시작 < 개장+20분)의 최고 · 최저, `rgba(245,158,11,.55)` 1px 점선 `ORB 상단`·`ORB 하단`(20분이 아직 안 지났으면 '(형성 중)'), 선은 당일 봉 구간에만. 토글 칩 `VWAP · ORB` 는 **5분 · 10분봉에서만** 보임(1시간 · 일 · 주 · 월봉은 숨김 + 선 제거), 기본 OFF · 누르면 localStorage `sa_chart_scalp_ov` 저장, 켜면 5분봉 기본 기간 `1D`. URL `?chart=5m|10m|1h|1wk|1mo`(처음부터 그 봉) · `?overlay=scalp`(이번 화면만 ON, chart 없으면 5분봉). 모바일에서 켠 채 들어오면 지표 줄 가로 스크롤을 토글이 보이게 한 번 옮김. `SAChart.scalpLevels()`·`state.lv` 로 계산값 확인 가능.
- 같이 고친 차트 버그: ① 분봉 버튼이 선택된 상태에서 종합 분석이 일봉을 먼저 그릴 때 기간 계산이 'BARS' 로 들어가 `Invalid time value`(→ 일봉 데이터면 `S.interval='1d'`) ② 분봉 첫 렌더 직후 RSI · MACD 보조 차트의 늦은 초기 범위 이벤트가 기간 버튼 강조를 지우던 문제(그린 뒤 400ms 는 무시). 360~400px 봉 단위 줄이 6개 버튼 + 확대까지 한 줄에 들어가게 패딩 조정(320px 는 줄 안 가로 스크롤).
- `/ai-bots` 장중 단타: 레이더 카드 · 보유 종목(PC 표 · 모바일 행) 링크 → `/stock/<t>?chart=5m&overlay=scalp`(다른 봇 링크는 그대로). 레이더 라벨: 정규장 `kind=reversion` 은 `과매도 회귀`(`bot_scalp.watch_label`, 트랙 키 · 매매 판정 불변). 레이더 3번째 줄 · 툴팁 `why` = 현재가 기준 근접도(`bot_scalp.proximity`, `status()` 가 최신 틱(1분 링버퍼) · 5분 shortlist 지표로 계산, 외부 호출 0): 정규장 돌파형 개장 90분 안 `ORB 고가 -0.3% · 5m 2.6x`(ORB · 프리 고가 중 높은 값) / 그 밖 · 과매도 회귀 `VWAP +0.4% · 5m 2.0x` / 개장 20분 안 `ORB 형성 중(개장 20분)` / 프리 · 야간 `15분 고가 -0.2%`(반등형 `15분 저가 +0.6%`) / 애프터 `정규 종가 +1.2%`. API watchlist 항목에 `near` 추가.
- 무변경: 단타 매매 · 청산 로직, 1분 체크 주기, DB 스키마, 다른 4개 봇. 테스트 `tests/test_bot_scalp.py` 78항목(라벨 · 근접도 · status 레이더). 버전 `chart.js?v=7` · `main.js?v=150` · `ai_bots.js?v=41` · `style.css?v=196` · SW `sa-v174`.
- 확인 못 한 것: 실제 토스 분봉에서 한국 15:30 동시호가 봉 · 미국 시간외 봉이 들어오는 모양(정규장 시간 필터로 제외되도록 했지만 운영 데이터로는 미확인), yfinance 5분봉 폴백의 실제 응답(이 환경은 외부 시세 접근 불가 — 합성 분봉으로만 검증).

## ⚡ 안정형 가치 → 장중 단타 봇 교체 · /ai-bots 시안 A (2026-12-07)

- 3번째 봇 `conservative_value`(안정형 가치) 은퇴 → `intraday_scalp`(장중 단타, `kind="scalp"` · `use_ai=False` · 색 `#14b8a6`). `bot_engine.RETIRED_KEYS` · `RETIRED_STRATEGIES`(기본값 보관): `seed_strategies` 가 남은 DB 행을 `enabled=False` 로만 바꾸고(행 · 계좌 · 기록 유지), `load_strategies(include_retired=True)` 로 남은 진행 중 신호는 장 마감 추적 · 추가 청산 · 5분 체크에서 기존 규칙대로 끝까지 처리. 신규 진입 · 화면 목록(overview · chart · 전략 목록 · 종목별 봇 · 랭킹)에서 제외, `/api/ai-bots/conservative_value` 404. 화면 순서는 `strategy_order`(DEFAULT_STRATEGIES 순, 단타 3번째).
- 새 스레드 없음: `_scheduler_loop` 시장별 1분 슬롯 → `bot_scalp.run_tick(market)`(예외 격리 · 5분 체크 · 배치와 독립). 장 마감 배치가 돌 때는 같은 스레드라 그동안 1분 틱이 밀린다(배치 끝나면 재개). `load_strategies` 는 kind `scalp` 를 빼서 배치 · `intraday_check` · `track_signals` 에 섞이지 않음.
- `bots/intraday_bars.py`: 세션(한국 프리 08:00~08:50 · 정규 09:00~15:20 · 애프터 15:40~19:50 / 미국 `us_session`, 점검 · 휴장 제외, 애프터는 마감 청산 19:45 ET(조기폐장 16:45) 뒤 신규 없음) · `scalp_day`(미국은 21:00 ET 부터 다음 거래일) · 5분 shortlist(`trend_setups` 거래대금 1차 → 토스 묶음 시세 → `gather_rows`(trend_setups 기준가 · 섹터맵 · 스크리너 거래량 배수 · 실적일 · 7일 유상증자/내부자 매도 제외 · 3일 자사주/수주/내부자 매수 · 한국 장전 뉴스 = 재료) → `rank_candidates`(100점: 등락 35 · 수급 30 · 주도 섹터/테마 Top 3 20 · 재료 10 · 유효 셋업 5, 모멘텀 12 · 되돌림 3 · 섹터 3, 시간외 300억/$100M↑)) · 정규장 · 애프터 후보만 토스 1분봉(2쪽 · 5분 캐시) → VWAP · ORB 20분 · 프리 고가 · 5분 RSI14 · 5분 RVOL(직전 20봉) · 마지막 5분 양봉 · 시간외 틱 링버퍼(종목당 30틱 · 60종목).
- `bots/bot_scalp.py`: 5트랙(`EXT_CATALYST` · `EXT_REVERSION` 0.5배 / `REG_SURGE_ORB` · `REG_VWAP_SURGE` 1.0배 / `AFT_CONT` 0.5배), 시간외 ±2.5% 급변 · 거래량 0(토스 응답에 거래량이 있을 때만 — `get_prices` 에 `volume` 필드 추가) 가드. 1분 청산 순서: 손절(-1.4/-1.2%, 본전 보호 진입가 +0.2% · 고점 -0.7% 트레일링 포함) → 목표(+3.0/+2.2, 반등 +2.0) → 마감 청산 `EOD_CLOSE`(한국 19:50 KST · 미국 19:45 ET, 시세 없으면 마지막 가격) → 시간 손절(60/45분 · -0.5~+0.8%). 상태 컬럼이 16자라 시간 손절은 status `TIME_STOP` + evidence `exit_reason='TIME_STOP_INTRADAY'`, `EOD_CLOSE` 는 `FINAL_STATUSES` · `bot_trader.FINAL` 에 추가. 계좌: 4종목 · 18%(시간외 9%, evidence `size_mult`) · 60분 쿨다운 · 시장별 하루 6회(2026-12-07 정규장 20 + 시간외 10 으로 상향) · 일일 손익(청산 + 평가, 비중 가중) -2.5% 면 그날 신규 중단(메모리 래치), 마감 15분 전부터 신규 없음. 비용은 왕복 국내 0.30% · 미국 0.20% · 시간외 +0.05%p 를 매수 · 매도 절반씩(evidence `fee_pct`, `bot_trader` 가 단타만 신호별 비용 · 비중 사용). evidence: `session_type` · `session` · `scalp_track` · `has_catalyst` · `held_minutes` · `trailing_active` · `breakeven_active` · `peak_pct` · `exit_reason` · `scalp_day` · `weight`.
- API `/api/ai-bots/intraday_scalp` 에 `scalp_status`(세션 · 오늘 N/6 · 일일 손익 · 킬 스위치 · 마감 청산 KST · `watchlist` 15 · `session_stats` regular/pre_overnight/afterhours · `catalyst_stats` with/without — 표시 시장은 세션이 열린 쪽, 둘 다 닫히면 한국), 보유 · 신호 행에 `scalp` 메타(트랙 · 경과/제한 분 · 보호 배지). `_bot_summary` 단타 문구.
- 화면(시안 A · 3탭 유지): 선택 버튼 `장중 단타`(teal 점), 배지 `정량 단타 · 당일 청산`, `전략 규칙` 은 5트랙 · 청산 · 킬 스위치 · 비용만, 탭 위 상태 바(1분마다 상태 바 · 레이더만 재조회) + `감시 중 N종목 보기/접기` 레이더(PC 3열 · 태블릿 2열 · 모바일 1열), 보유 트랙 · 보호 배지 + 경과 `28분 /60분`, 신호 탭 위 4칸 미니 스트립(PC 4열 · 모바일 2×2). 1280px 보유 표 내부 가로 스크롤은 기존 봇과 같은 수준(약 +5px).
- 테스트 `tests/test_bot_scalp.py`(64항목 · 네트워크 0), 기존 테스트는 은퇴 안정형을 `RETIRED_STRATEGIES` 기본값으로 비교하도록 수정. 버전 `ai_bots.js?v=40` · `style.css?v=195` · SW `sa-v173`.
- 확인 못 한 것: 토스 시세 응답의 거래량 · 시간외 시세 필드 이름(공식 스키마 미확인 — 없으면 거래량 0 가드는 동작하지 않음), 토스 1분봉에 장전 봉이 포함되는지(없으면 ORB 기준은 ORB 고가만). 운영 서버에서만 실제 진입이 일어남(토스 허용 IP).

## 📊 홈 급등락 모바일 접기 제거 (2026-12-07)

- 모바일 TOP 5 · `#mdMoversMore` 전체 보기/접기 제거 → PC · 모바일 모두 전체 종목 바로 노출. `main.js` `renderMovers()` 에서 `MOVERS_TOP` · `_moversOpen` · `_moversMkt` · 버튼 제어 삭제, CSS `.md-movers:not(.open)` 숨김 · `.md-movers-more` 삭제(둥근 서브 카드 2열 유지). `main.js?v=149` · `style.css?v=194` · SW `sa-v172`.

## 💼 내 자산 분리 · 랭킹 흡수 (2026-12-07)

- 상단 네비 5축 통일(전 페이지): 홈 · 발굴 · AI 봇 · 모의투자 · **내 자산(`/portfolio`)**. `/leaderboard` 는 `/trading?tab=ranking` 302(템플릿 `leaderboard.html` 삭제). 홈 옛 링크 `/?tab=alerts|watch` · `#portfolioSection` 은 `main.js` 가 `/portfolio?tab=…` 로 `location.replace`. 알림 테스트 · 종목 알림 푸시 url `/portfolio?tab=alerts`, 액면분할 알림 `/portfolio`.
- 홈: `#portfolioSection` · 수정 모달 · `hsort.js` 제거(검색 → 시장 현황 → 섹터맵 → 오늘의 급등락으로 끝). `main.js` 에서 포트폴리오 표 · 요약 · 토스 · 수정/삭제 · 리스크 패널 함수 제거, 종목 상세 `내 포지션` · ☆ · 알림 · `openAddModal`(추가 모달 · 자동완성) · 로그인 모달은 유지, `posManageLink` → `/portfolio`.
- `/portfolio`(`templates/portfolio.html` + `static/js/portfolio.js`, main.js 미로드): 비로그인은 서버 렌더 로그인 카드(`current_user`), 로그인은 `.sc-tabs` 3탭 `내 포트폴리오 (N) · 관심종목 (N) · 내 알림 (N)`(`?tab=` 동기화 · 화살표 키). 상단 2카드 `.pa-top`(1fr 1fr · stretch · 14px, ≤767px 1열): 좌 총 평가금액 · 손익 · 총 투자금/보유 종목 수 · 달러/원화 1줄 스택(`margin-top:auto`), 우 비중 상위 5 막대 + 하단 `토스 계좌 불러오기`(`can_import_toss` 만) · `+ 종목 추가`. 하단 카드 `보유 종목 N | 리스크 · 배당` 세그먼트 + 정렬(비중/수익률/평가금, localStorage `sa_pf_sort`) — PC 표(로고 · 시장 배지 · 수량·평균가 · 비중 · 평가금 · 수익률·손익 · 알림/수정/삭제) / 모바일 2줄(수정·삭제 세로, 알림 버튼은 모바일 숨김 — 관심종목 · 종목 화면에서 설정). 👁 가리기 `sa_pf_mask`: 총액 · 투자금 · 손익액 · 종목 평가금 · 배당 금액만 `••••••••원`(달러 종목은 `$••••••••`), % · 비중 · 평균가는 표시. 관심종목 `SAWatch.renderList`, 알림 `SAAlerts.renderHome` 그대로(MutationObserver 로 탭 숫자 갱신).
- 모의투자 5번째 탭 `랭킹`(`tdTab-ranking` · `tdPanel-ranking.pg-leaderboard`): 처음 열 때 `leaderboard.js?v=58` 지연 로드(initAuth 제거 · `#lbList` 있을 때만 자동 시작 · `_escName` → `_lbEsc` 로 trading.js 와 충돌 회피), `?tab=ranking` 이 저장 탭보다 우선 · 클릭 시 URL 동기화(`?buy=` 딥링크는 건드리지 않음). 비로그인 `_enterGuest`: `body.td-guest`(자산 요약 · 빠른 매수 숨김) + 로그인 카드를 탭 바 아래로 옮겨 랭킹 외 탭에서만 표시. 배지 `랭킹 보기` → 랭킹 탭. 모바일 탭 grid 5칸.
- 버전: `style.css?v=193`(전 템플릿) · `main.js?v=148` · `trading.js?v=73` · `leaderboard.js?v=58` · `portfolio.js?v=1` · SW `sa-v171`(`/portfolio` 프리캐시, HTML 은 기존대로 network-first). DB · 봇 · 스레드 변경 없음.

## 📊 홈 급등락 시안 B 정리 (2026-12-07)

- 강도 바(`--mv-w` · `mv-up/down`) · 순위 숫자 제거, 행은 [종목명(말줄임) | 등락률] 2요소 flex · 투명 배경(hover 는 종목명만 accent), 급등 · 급락 열은 각각 둥근 서브 카드(`.md-movers-col` bg · 1px border · 10px, 열 간격 10px · 모바일 8px), 모바일 TOP 5 · `전체 보기/접기` 그대로. `main.js?v=147` · `style.css?v=192` · SW `sa-v170`.

## 📊 홈 급등락 시안 B · 발굴 5탭 스와이프 (2026-12-07)

- 홈 `오늘의 급등락`: PC · 모바일 공통 좌우 2열(`#mdMovers`, 가운데 1px 구분선), 행 = 순위 · 종목명(말줄임) · 등락률(tabular-nums), 열 최대 |등락률| 대비 은은한 강도 바(`--mv-w`, `mv-up`/`mv-down` 틴트 — 페이지 공용 `.up` 색과 충돌 피함), 열 제목은 색 점 + 텍스트(`상대 강세/약세` 전환 · title 유지). 모바일 열마다 TOP 5 + `#mdMoversMore` 전체 보기/접기(시장 전환 시 TOP 5 로 초기화, PC 는 전체 · 버튼 숨김). 발굴 `selectTab(t, focus, dir)` — 클릭 · 화살표 키는 인덱스 차이로 방향, 220ms 슬라이드 인(reduced-motion 생략), 모바일 `.sc-main` 터치 스와이프(8px 데드존 · |dx|>|dy| 잠금 · 48px 또는 빠른 플릭 · 끝 탭 저항 · 탭 바/세그먼트/표/입력/가로 스크롤 컨테이너 위는 무시, 드래그 · 복귀 중에만 transform). `main.js?v=146` · `screener.js?v=34` · `style.css?v=191` · SW `sa-v169`.

## 🧾 AI 봇 상세 3탭 시안 A (2026-12-06)

- `/ai-bots` 상세 탭 바는 정렬 슬롯 없는 순수 1줄 언더라인(모바일 3탭 `flex: 1`), 각 패널 맨 위 `.ab-panel-bar`(보유 `보유 N종목` + `#abSortPos` / 매매 이력 필터 + `#abTradeSum` + 단일 `#abSortTr`(`#abSortTrM` 제거) / 신호 `#abGapToggle` + 칩 `US 14일 갭 X/Y (Z%)`(`.ab-gap-chip`, 50%↑ `.hot` 앰버, 상세는 title)). 결과 · 구분 배지는 6px 소프트 틴트(익절 · 트레일링 · 매수 `--up` / 손절 · 매도 `--down` / 진행 중 에메랄드 / 대기 · 취소 슬레이트 / 갭 과열 보류 앰버 `ab-b-gap`), `근거` bg3 소프트 버튼 · `따라사기` 소프트 블루. 모바일 3탭은 `.ab-mtbl-hd` 헤더 + `.ab-mrow` 2줄 행(31px 들여쓰기, 신호 행 하단 `gapPrev`), `mMore` 는 `.ab-mrow` 기준. 정렬 · 필터 · 토글 · 근거 모달 · 매매 로직 불변. `ai_bots.js?v=39` · `style.css?v=190` · SW `sa-v168`.

## 🌒 미국 23시간 2단계: 체결 대기 신호 갭 프리뷰 (2026-12-06)

- `bot_engine.compute_pending_gap_preview`(읽기 전용 · `_try_fill` 과 같은 순서: 손절가 이하 `below_stop` → `bot_risk.gap_check`(갭 상한 · 기대수익 35% 초과) `gap_guard` → `rr_min` 미달 `low_rr` → `ok`, 돈치안 · 목표가 없음은 `est_rr` None) · `/api/ai-bots/<key>` 미국 야간장 · 프리마켓일 때만 US PENDING 에 `gap_preview`(`_fetch_current_price` 60초 캐시, 대기 신호 없으면 호출 0) · `us_gap_stats_14d`(DB 집계, 봇별 · 신호일 기준) · 화면 `.ab-gap-prev` 스트립 / `갭 취소 경계` 배지 · `#abGapToggle` 옆 14일 통계. 실제 진입 · 체결 · 청산 로직 불변. `ai_bots.js?v=38` · `style.css?v=189` · SW `sa-v167`.

## 🌙 미국 23시간(23/5) 세션 대응 1단계 (2026-12-06)

- 나스닥 · NYSE Arca 23/5 시행(2026-12-06)에 맞춰 `market_hours.us_session`(야간 21:00~04:00 · 프리 04:00~ · 정규 09:30~16:00(조기폐장 13:00) · 애프터 ~20:00 · 점검 20:00~21:00 월~목 · 금 20:00~일 21:00 · 미국 휴장일(전날 밤 포함) 휴장, ET · 서머타임 자동) · `us_session_window`(현재 구간 KST) → `app.us_market_session` · `_us_session_fields`. `/api/analyze` 는 5분 캐시 본문과 별개로 응답 최상위에 `us_session` · `us_session_kst` 를 매번 새로 붙이고(`stock` 안에도), `/api/realtime-price` 에 `us_session`. 종목 상세 `#priceFreshness` 시안 C(소프트 배지 `.s-badge` + 1줄 메타, 이모지 제거), 폴링 정규장 1초 · 미국 시간외 10초(탭 숨김이면 생략) · 점검/휴장 중지. 모의투자 주문 박스 `야간장/프리마켓/애프터마켓 현재가` 배지 + 야간장 안내 1줄. AI 봇 · 일봉 지표 · 청산 · `is_market_open` · `regular_session_close` 는 정규장 기준 그대로. 테스트 `tests/test_us_23h_session.py`. `main.js?v=145` · `trading.js?v=72` · `style.css?v=188` · SW `sa-v166`.

## 💼 종목 상세 내 포지션 · 다가오는 이벤트 시안 A (2026-12-04)

- 내 포지션 보유 중 = 손익 히어로(한국식 색 — 예전 `.ph-pct` 초록/빨강 버그 수정 · 1px 손익 틴트 · `N주 · 비중` · `평가`) → 슬림 게이지(손절가 · 현재가 · 목표가, 둘 다 유효할 때만 — `_posLevels`) → 2열 패널(평균 매입가 · 총 매입금액 / 목표가 도달 시 · 손절가 이탈 시) → 하단 `.mc-mood` 재사용 추천 콜아웃. 비로그인 · 미보유 이모지 → 선형 SVG(`_POS_SVG`) · 소프트 배지. 이벤트 = 선형 SVG 아이콘(`_eventKind`: 금리 · FOMC · CPI · 금통위 / 실적 / 배당 / 기타) · 1px 테두리 행 · D-N 소프트 배지 + `#eventsSummary` 가장 가까운 일정 콜아웃(`_eventHint`). PC 3열 하단 콜아웃 같은 선. 구 `.position-head` · `.pp-*` · `.pg-item` · `.pe-*` · `.position-rec` · 이벤트 좌측 3px 막대 제거. `main.js?v=144` · `style.css?v=187` · SW `sa-v165`.

## 🧭 종목 상세 시장 컨텍스트 요약 박스 시안 A (2026-12-04)

- `renderMarketContext` 가 `mood.macro` 를 `—` 앞(지표 · 구분점 스트립) / 뒤(판정 → 우측 상단 배지, 끝 '구간' 제거, 구분자 없으면 배지 생략)로 나눠 `.mc-mood-head`(분위기 배지 · 판정 배지) → `.mc-mood-text` → `.mc-mood-macro` 3단. 좌측 3px 막대 → 1px 톤 틴트 테두리 카드, 본문 · 지표 `word-break: keep-all`(1글자 줄바꿈 방지). 백엔드 변경 없음. `main.js?v=143` · `style.css?v=186` · SW `sa-v164`.

## 🗞️ 테마 뉴스 카드 시안 B · 초압축 리스트 스캔형 (2026-12-04)

- `tnRow` 1줄 메타(상태 배지 1개 · `평소 N.N배`(급증 2배↑ 앰버) · `· 전날 ±N%`(뉴스량이라 등락색 없음) · `· 대표주 ±N%`(한국식 등락색)), 급증 카드 `.is-hot` 앰버 테두리 · 스파크라인(기본 slate `--text3`), 펼침 `.tn-body` 상단 구분선 · 배경 분리 · 헤드라인 구분선. `.tn-b-dod` · `.tn-b-ratio` 규칙 제거. PC 2열 / 모바일 1열 · 아코디언 그대로. `screener.js?v=33` · `style.css?v=185` · SW `sa-v163`.

## 🏷️ 테마 뉴스 '악재 주의' → '약세 주의' + 배지 한국식 색 (2026-12-04)

- `analysis/theme_news.py` `mood()` 반환값 · docstring `약세 주의`(대표주 평균 -1.5% 이하 — 뉴스 내용이 아니라 주가 기준이라 '악재'보다 정확). `mood_badge` 는 API 요청마다 DB 로 새로 계산(ai_cache 저장 없음)이라 배포 즉시 바뀌지만, 프론트 `TN_MOOD` 는 구 값 `악재 주의` 도 하락 배지로 받고 `TN_MOOD_LABEL` 로 `약세 주의` 로 정규화해 표시.
- 배지 색: `.tn-m-up` 재료 급등 `var(--up)` · `.tn-m-down` 약세 주의 `var(--down)` · `.tn-m-hot` 관심 집중 보라 `#a78bfa`(하락 파랑과 구분).
- 도움말(`screener.html`) · 테스트(`tests/test_theme_news.py`) · README · CLAUDE.md 문구 동기화.
- 캐시: `screener.js?v=32` · `style.css?v=184` · SW `sa-v162`.
- 검증: `tests/test_theme_news.py` 52 통과 · 전체 30 통과 · import. 360px 에서 배지 4종(구 문구 포함) 색 · 문구, 도움말 문구 확인, 콘솔 오류 0.

## 📰 발굴 > 공시·수주 카드 = 3단 플랫 카드 (시안 A, 2026-12-04)

프론트만 (`screener.js` 공시 카드 마크업 · `style.css` 끝 블록). API · 즐겨찾기 · 원문 링크 · 필터 그대로.
- 왼쪽 3px 색 막대 제거 → `1px var(--border)` · `--bg2` · `--radius` 단일 카드. PC(≥ 768px) 2열 고정(예전 auto-fill 은 1280px 에서 3열), 모바일 1열.
- ① 로고 32 · 이름 · `티커 · DART/SEC` / 소프트 틴트 배지(주의·매도·유상증자 `#fb7185` · 수주·자사주·내부자 매수 `#4ade80` · 기타 `--bg3`, 구분은 기존 `sentiment` → `ds-neg`/`ds-pos`/`ds-neu`) + 28px ★(하단에서 1단 오른쪽으로 이동, `.ds-acts` 안) ② 제목 14.5px/700 + 틴트 요약 스트립(요약 없으면 생략) ③ 구분선 아래 `날짜 · 상대시각` / 인라인 `공시 원문` + 12px 외부 링크 SVG(`DS_EXT`, 새 창 그대로).
- 캐시: `style.css?v=183` · `screener.js?v=31`(요청은 v30 이었으나 이미 30) · SW `sa-v161`.
- 검증: import · 테스트 30 통과. 로컬 공시 0건이라 `/api/disclosures` 응답을 5건으로 가로채 360 · 1280 확인 — 테두리 1px · 반경 12 · 로고 32 · 배지 색 3종 · ★ 28px(추가/해제 동작) · 요약 틴트 · 원문 링크 새 창 · 유형 칩 필터 요청 정상 · PC 2열/모바일 1열 · 가로 넘침 0 · 콘솔 오류 0.

## 📐 보유 · 스크리너 모바일 카드 미세 정리 (2026-12-04)

- **스크리너 카드**: 2단 오른쪽 `상승여력` 제거(`.scm-up` JS · CSS 삭제) → 상승여력은 하단 3칸 스트립에만.
- **보유 카드 손절 · 익절**: 둘 다 있어 게이지가 그려지면 행에 `.tpt-g` → 스트립은 `매입 → 현재` 만 1줄 전체 폭, 손절 · 익절 **가격**은 게이지 바로 위 좌우 끝(`.tpt-x-mlab`, `_tptExit` 이 생성 · PC 숨김, 손절 파랑 · 익절 빨강). 손절만 · 미설정은 스트립 오른쪽 1줄 그대로(예전 `.two` 두 줄 쌓기 제거).
- 모바일 행 그리드를 3열(`minmax(0,1fr) auto auto`, 평가금액 · 손익은 2~3열에 걸침)로 — 2열일 때는 넓은 손익 줄이 오른쪽 열을 키워 스트립의 현재가가 `$150....` 로 잘렸다. 스트립 높이는 항상 36px(1줄, `nowrap`).
- 캐시: `style.css?v=182` · `trading.js?v=71` · `screener.js?v=30`(요청은 v29 였으나 직전 PR 에서 이미 29) · SW `sa-v160`.
- 검증: import · 테스트 30 통과. Playwright 360px(보유 1종목을 손절·익절 둘 다 / 손절만 / 미설정 3가지로 응답 가로채기): 스트립 높이 모두 36px · 잘림 없음, 게이지 위 손절(왼쪽 끝) · 익절(오른쪽 끝), 스크리너 카드 '상승여력' 1회, 1280px 표 변화 없음, 콘솔 오류 0.

## 🃏 모의투자 보유 종목 · 발굴 스크리너 카드 = 추세 셋업 플랫 3단 카드 (시안 A, 2026-12-04)

프론트만 (`templates/trading.html` · `templates/screener.html` 클래스 1개씩, `trading.js` `_tptRowHTML`, `screener.js` `renderResults` · `scCard`, `style.css` 끝 블록). 백엔드 · API · 모달 · 버튼 · 필터 이벤트 그대로.

- **외곽 이중 박스 제거**: 보유 종목 섹션 `.card.td-hold-flat`, 스크리너 결과 `.card.sc-flat-res` → 배경 · 테두리 · 패딩 없음. PC 보유 표는 기존 둥근 표 박스(`.tpt`) 유지, PC 스크리너 표도 그대로.
- **모의투자 보유 (모바일 ≤ 768px, 같은 행 DOM 을 grid-area 로 재배치)**: ① 로고 32px · 이름 · `티커 · N주`(`.tpt-mq`, PC 숨김) / 평가금액 16px 볼드 + `손익 · 수익률` ② `var(--bg3)` 스트립 — 왼쪽 `매입 … → 현재 …`(`.tpt-ml` 라벨, 현재가 한국식 색) · 오른쪽 `.tpt-xs` 손절(파랑) · 익절(빨강) 가격(없으면 '손절·익절 미설정'). 둘 다 있으면 360px 에서 현재가가 잘려 **두 줄**(`.tpt-xs.two`, `:has`)로 쌓음. 손절 · 익절 둘 다 있을 때만(`.tpt-exit.has-g`) 4px 미니 게이지(라벨 숨김) ③ 버튼 3칸 · 메모는 있을 때만 구분선 아래 1줄 말줄임.
- **소프트 버튼(PC · 모바일 공통)**: `목표·손절`(문구 `/` → `·`) 중립 `--bg3` + `--border`, `추매` `rgba(240,68,82,.14)` + `#fb7185`, `매도` `rgba(49,130,246,.15)` + `#60a5fa`. 노란 테두리 제거. 게이지 막대도 손절 파랑 → 익절 빨강 그라데이션(`.pg-trading .tpt-x-track`).
- **스크리너 (모바일 ≤ 640px — 기존 표→카드 경계 그대로)**: 표(`.ab-scroll`)는 숨기고 같은 응답으로 `.sc-mcards` 를 함께 렌더(PC 는 숨김). 카드 ① 로고 32px · 이름 링크 · `티커 · 업종` / `펀더 N` 알약(80↑ 초록, 없으면 `펀더 —`) · 28px ★ · + ② 현재가 19px + 등락률(한국식) · AI 신호 배지 / 오른쪽 보조 `상승여력` ③ `--bg3` 3칸 스트립 `RSI(14) | PER(TTM) | 상승여력`(세로 구분선). 근거 배지 프리셋이면 그 아래 `.sc-sigs`. 카드 빈 곳 클릭 → `/stock/<t>`.
  - ★ · 비교 담기 버튼은 표와 카드 양쪽에 있고 `paintRowButtons` 가 전부 같이 칠함(전역 `$$`), 클릭 바인딩은 `$$(…, list)` 로 양쪽.
  - 버그 방지: 비교 담기 · ★ 는 누르는 순간 `innerHTML` 을 다시 그려 `e.target` 이 문서에서 떨어진다 → 카드 클릭 판정은 `e.target.closest` 대신 `e.composedPath()` (안 그러면 담기 누를 때 상세로 이동).
- 캐시: `style.css?v=181` · `trading.js?v=70` · `screener.js?v=29`(요청은 v28 이었으나 현재 값이 이미 28이라 1 올림) · SW `sa-v159`.
- 검증: import · 테스트 30 통과. Playwright 360 · 1280: 외곽 박스 배경 투명 · 테두리 0, 보유 카드 bg2 · 반경 12 · 로고 32 · 평가금액 16px/700 · 게이지 4px · 메모 말줄임, 목표·손절/추매/매도 → `exitModal`/`tradeBuyModal`/`tradeSellModal`, 원/$ 전환(199,103원 ↔ $150.57), 스크리너 모바일 표 숨김 · 카드 60개 · 현재가 19px · 펀더 알약 · ★/+ 28px · 스트립 3칸, 비교 담기 on/off(바구니 표시) · ★ 추가/해제 · 카드 클릭 이동, PC 표 그대로, 가로 넘침 0, 콘솔 오류 0. 로컬 보유 종목이 1개라 메모 · 손절/익절은 응답 가로채기로 확인.

## 👆 알림 바텀시트 끌어서 닫기 (모바일, 2026-12-04)

`static/js/notify.js` `bindSheetDrag()`(패널 생성 때 1번 연결) + `style.css` 모바일 블록. **모바일(`max-width: 767px` matchMedia)에서만** 동작, PC 드로어는 무시.
- 드래그 영역 = `.nd-handle` · `.notify-head`(둘 다 `touch-action: none`, 핸들은 패딩으로 터치 폭 116×20px — 보이는 막대는 36×4 그대로). `.notify-list` 는 `touch-action: auto` 그대로라 목록 스크롤 유지.
- 아래로 6px 넘게 움직여야 드래그 시작(버튼 탭 방해 없음, 위로 6px↑면 무시). 드래그 중 `preventDefault`(당겨서 새로고침 차단) · `transition: none` · `translateY(dy)` · 딤 투명도 `1 − dy/시트높이 × 0.6`.
- 놓을 때 `dy ≥ 80px` 또는 최근 100ms 속도 `≥ 0.4px/ms` → 0.2초 동안 `translateY(100%)` 후 `closePanel()`, 아니면 `transform 0.2s ease` 로 `translateY(0)` 복귀. `touchcancel` 은 항상 복귀. 드래그 직후 350ms 동안 click 캡처 차단(끌다 놓은 자리의 버튼 오작동 방지). `closePanel` 이 인라인 transform · 딤 투명도를 지워 다음 열기는 깨끗한 상태.
- 캐시: `notify.js?v=12` · `style.css?v=180` · SW `sa-v158`.
- 검증: import · 테스트 30 통과. Playwright CDP 실제 터치 360px — 느린 50px 복귀 · 핸들 120px 닫힘 · 빠른 40px(속도) 닫힘 · 위로 끌기 무시 · '모두 읽음' 위에서 30px 끌기는 요청 0건 / 탭은 1건 · 목록 터치 스크롤 288px · 다시 열면 transform 없음 · 1280px 드로어 150px 끌어도 그대로, 콘솔 오류 0.

## 🔔 알림 센터 개편 · 시안 B: PC 우측 드로어 / 모바일 바텀시트 (2026-12-04)

프론트만 (`static/js/notify.js` 패널 부분 · `static/css/style.css` 끝 블록). 백엔드 API · DB · 알림 설정(`openSettings` · 웹 푸시) · 프로필 메뉴(`SAProfile`)는 그대로.

- **배치**: `placePanel()`(종 아래 위치 계산) 삭제 → CSS 고정. 배경 `.notify-dim`(z 1000, `rgba(5,8,13,.62)` + blur 2px, 클릭하면 닫힘) + 패널(z 1001). PC(≥768px) 우측 드로어 410px(왼쪽 `--border-strong` 선, `--bg2`), 모바일(<768px) 바텀시트 82vh(82dvh) · 위 모서리 20px · 36×4 핸들 · `env(safe-area-inset-bottom)`. 열면 `html.nd-lock` 스크롤 잠금 · 닫기 버튼 포커스, ESC · × · 딤으로 닫으면 종으로 포커스 복귀. `role=dialog` + `aria-modal`. 바깥 클릭 감지용 document 리스너 · resize 리스너 제거.
- **헤더**: `알림` + 안 읽음 알약 `.nd-count`(0이면 숨김, 폴링 `setBadge` 와 모두 읽음 때 같이 갱신) · 오른쪽 `모두 읽음` 텍스트 · 톱니 SVG(알림 설정) · × SVG.
- **필터 탭** `전체 | AI 봇 | 공시·수주`(클라이언트 필터, 좌우 화살표 키): AI 봇 = `signal_new`·`signal_exit`·`signal_cancel`·`bot_risk`, 공시·수주 = `disclosure`, 나머지(`paper_exit`·`stock_alert` 등)는 전체에만.
- **항목 3단** (`classify`): ① 안 읽음 6px 파란 점 + 시맨틱 배지 + 오른쪽 상대 시간 ② 정제된 제목 ③ 본문(`tabular-nums`, `+X.XX%` 빨강 · `-X.XX%` 파랑 `.ni-pct`). 배지: 매수 신호(빨강) · 청산/손절(파랑, 청산 사유는 제목 끝에서 떼어 본문 앞으로) · 공시는 `[DART 수주]` 같은 대괄호 라벨(앰버 `#f59e0b`) · 신호 취소/봇 리스크/내 종목/기타(슬레이트) · 모의 자동 익절(빨강)/손절(파랑). 이모지(`\p{Extended_Pictographic}`)는 **표시할 때만** 제거 — DB 문자열 · 푸시 문구는 그대로.
- 기존 동작 유지: `/api/notifications?limit=20` · 모두 읽음 `{all:true}` · 항목 클릭 `sendBeacon` 읽음 처리 · 빈 상태 'AI 봇 신호 알림 받기' → 설정 · 하단 면책 문구.
- 캐시: `notify.js?v=11`(5개 템플릿) · `style.css?v=179` · SW `sa-v157`.
- 검증: `python -c "import app"` · 테스트 30 통과. Playwright 360 · 1280(알림 응답 가로채기 6건): 열기 위치(PC 870,0 410×900 / 모바일 바텀 640px · 반경 20px · 핸들), 탭 전체 6 / AI 봇 4 / 공시 1, 모두 읽음 → POST `{all:true}` · 점 0 · 알약 · 종 배지 숨김, 알림 설정 모달 열림, 딤 클릭 · ESC · × 닫기와 잠금 해제, 이모지 0, 콘솔 오류 0.

## 🎨 UI 통일 마감 폴리싱: 실사용 결함 4건 + 섹터 · 테마 모달 시장 색 (2026-12-04)

- 화면만 수정했다 (API · DB · 기존 기능 그대로). 캐시 버전: `style.css?v=178`(5개 템플릿), `main.js?v=142`, SW `sa-v156`. `screener.js` 는 바꾸지 않았다.
- 새 CSS 는 `style.css` 끝 'UI 통일 마감 폴리싱' 블록에 있다.
- ① 모의투자 보유 종목 (홈 보유 행에도 같이 적용, `:is(.pg-trading, .pg-home)`):
  - 현재가(`.tpt-row .pft-qty .pft-sub b.pf-up/down`) · 평가손익 · 수익률(`.pft-pl .pft-sub`)을 모두 `var(--up)` / `var(--down)` 로 맞췄다.
  - 기존 규칙의 우선순위가 높아 같은 선택자를 목록에 넣어 이긴다. 행 자체의 `.pf-up` 은 글자색을 바꾸지 않는다(`:not(.pft-row)`).
  - 버튼: `추매` 는 빨강(매수), `매도` 는 파랑, `목표/손절` 은 노랑 그대로다.
  - 손절 ↔ 익절 게이지: 익절 쪽 라벨과 점은 `--up`, 손절 쪽은 `--down` 이다.
- ② 발굴 › 공시 모바일 접기:
  - 기존 `.ds-head:not(.m-open) > :not(.sc-row)` 를 `> #dsCats` 로 좁혔다. 이제 제목 · 지금 수집 · 상태 줄 · 시장 · 검색 · 안내는 항상 보이고, 유형 칩만 '세부 필터' 버튼으로 접힌다.
  - '🔄 지금 수집' 은 새로고침 SVG 로 바꿨다.
- ③ 발굴 › 테마 뉴스 (1023px 이하):
  - 래퍼 `.card.tn-card` 의 배경 · 테두리 · 여백을 없앴다. `.tn-row` 마다 독립 카드(`--bg2` · 테두리 · `var(--radius)` · `overflow: hidden`, 간격 10px)로 바꿔, 맨 위 카드를 펼칠 때 모서리 밖으로 네모가 삐져나오지 않는다.
  - PC 2열 그리드는 그대로다.
- ④ 발굴 아코디언:
  - 대상 `<details class="sc-filters">` 3개: 스크리너 '세부 필터', 공시 '무엇을 모으나요', 테마 '어떻게 계산하나요'.
  - 브라우저 기본 ▶ 를 숨기고, 테두리 없는 텍스트(12.5px · `--text2`, 열리면 `--text`)와 12×12 SVG 꺾쇠(`.tr-chev`, 열리면 180도)를 썼다. 본문은 `.sc-fold-body` 패널 하나로 감쌌다 (`.tr-panel` 과 같은 톤).
  - 모바일 '필터' · '세부 필터' 버튼도 ▾ 문자 대신 같은 꺾쇠의 텍스트 토글이다.
  - JS 는 `<details>` 를 참조하지 않아 동작은 그대로다.
- ⑤ 홈 섹터 · 테마 구성 종목 모달:
  - `toggleSectorDrill` · `openThemeDrill` 이 `_smSetMkt(mkt)` 로 `#sectorModal[data-mkt]` 를 붙인다.
  - CSS 변수 `--sm-up` / `--sm-dn` 이 대표 등락 · 종목 등락 · 범례 · 상승/하락 막대 색을 정한다. KR 은 빨강↑ 파랑↓, US 는 초록 `#22C55E`↑ 빨강 `#EF4444`↓.
  - 이중 링 흰색 · 국기는 그대로다.
- 확인: `python -c "import app"` 성공, `pytest tests` 30 passed.
- Playwright 1280 · 360px:
  - 보유 행 현재가 · 손익 · 수익률이 같은 색이다. 하락 행은 화면에 하나 그려서 파랑 3개, 게이지 손절 파랑 · 익절 빨강을 확인했다.
  - 공시 접기 · 펼치기 내내 제목 · 상태 · 검색이 보이고 유형 칩만 토글된다.
  - 테마 카드 래퍼 배경 · 테두리 0, 카드 12px · `overflow: hidden`, 펼친 머리가 카드 안에 있다.
  - 아코디언 3개 모두 테두리 0 · 꺾쇠 있음 · 열면 180도 회전이다.
  - 모달은 US 초록 · 빨강, KR 빨강 · 파랑이다.
  - JS 오류 0건, 가로 넘침 0.

## 🎨 전체 UI 통일 3차(최종): 홈 · 종목 상세 + 섹터맵 시장별 색 (2026-12-04)

- 화면만 수정했다. API · DB · 기존 기능은 그대로다: 검색 · 자동완성 · 상세 차트, 시장 현황, 섹터맵 드릴다운, 테마 버블맵 · 이중 링 · 모달, 급등락, 포지션 · 봇 요약.
- 캐시 버전: `style.css?v=177`(5개 템플릿), `main.js?v=141`, SW `sa-v155`.
- 섹터맵 · 테마 버블맵만 시장별로 색을 나눈다 (`main.js` `_HM_PAL`).
  - 한국(KR): 상승 `#9F1239 → #BE123C → #F04452`(약 → 강), 하락 `#1E40AF → #1D4ED8 → #3182F6`.
  - 미국(US): 상승 `#166534 → #15803D → #22C55E`, 하락 `#991B1B → #B91C1C → #EF4444`.
  - 트리맵 칸: `renderSectorMap` 이 응답 `market` 으로 `#mdHeatmap` · `#mdHeatmapHint` 에 `data-mkt` 를 붙인다. `.hm-up1~3` · `.hm-dn1~3` 는 CSS 변수 `--hm-up1~3` · `--hm-dn1~3` 을 읽는다.
  - 버블: `_bubFill(market)` 이 같은 표로 그라데이션을 만든다 (강 = 강→중, 약 = 중→약). 보합 슬레이트, 반지름 · 원 패킹 · 글자 맞춤은 그대로다.
  - 범례: 안내 문구 앞에 7칸 색 띠(`_hmScale`, `.hm-scale`, 하락 강 → 보합 → 상승 강)를 넣었다. 안내의 상승 · 하락 개수도 시장 색이다. KR/US 를 바꾸면 같이 바뀐다.
  - 뉴스 급증 이중 링(원래 반지름 안쪽, 채움 원 `r-4`)과 10×10 SVG 범례는 그대로다. 링 색은 기존 흰색 계열(`rgba(241,245,249,.82)`) 그대로다.
- 섹터 · 테마 구성 종목 모달은 섹터맵 밖 '홈 일반 영역'으로 보고 한국식으로 두었다.
- 홈 일반 영역 · 종목 상세는 한국식(`var(--up)` / `var(--down)`) + `tabular-nums` 다.
  - `<body class="pg-home …">`(홈 · `/stock/*` 공용 템플릿) 범위다.
  - 단독 `.up` · `.down` 은 `:where(.pg-home)` 로 우선순위를 낮췄다. 그래서 어닝 · 수급 · 핵심 요인 같은 의미 배지(`.kf-badge.up`, `.er-s .up`, `.sc-sig` 등)는 기존 색이 유지된다.
  - 가격 · 등락 클래스는 목록으로 덮어쓴다: 현재가 등락, 지수, 급등락, 관심 · 포트폴리오 손익, 목표 · 손절 거리, 급등락 배너, 수익률 막대 등.
- 이모지 교체 (`index.html`):
  - 🔥(추세 셋업 링크) → 상승 그래프 SVG
  - 📉(고점 대비 현재가) → 하락 그래프 SVG
  - 📈(로그인 모달) → 헤더 로고 아이콘
  - ✏️(포지션 수정) → 텍스트만
  - 시장 토글 국기 🇰🇷 🇺🇸 는 정보 표시라 남겼다.
- 홈 컨트롤은 1~2차와 같은 플랫 세그먼트다 (바탕 `--bg` + 테두리, 활성 `--bg3` · 굵게): `.pf-tabs`, 시장 토글 `.ah-period-btn`, `.hm-mode`, 매매 계획 `.plan-mode`. `.pf-subtabs` · `.md-mtabs` 는 이미 밑줄 탭이라 그대로다. 카드 모서리는 `var(--radius)` 12px, 테두리는 `var(--border)`.
- 확인: `python -c "import app"` 성공, `pytest tests` 30 passed.
- Playwright 1280 · 360px (이중 링은 응답의 테마 2개를 뉴스 급증으로 바꿔 확인):
  - KR 칸 · 범례 · 버블은 빨강 · 파랑, US 는 초록 · 빨강이다. 이중 링 2개(채움 원과 간격 약 4px)와 범례가 나온다.
  - 버블 클릭 모달, 섹터 칸 드릴다운(구성 종목 45 / 58), 검색 자동완성 10건이 정상이다.
  - `/stock/005930.KS` 하락 등락 `rgb(49,130,246)` · `tabular-nums`.
  - 홈 4개 이모지 0건, JS 오류 0건, 가로 넘침 0.

### 1~3차 UI 통합 요약 (PR #176 · #177 · 이번 PR)
- 토큰 (`style.css` 맨 위 `:root`):
  - 배경 `--bg #0b0e14` · `--bg2 #131922` · `--bg3 #1b2330`, 테두리 `--border` 8% · `--border-strong` 16%
  - 글자 `--text` · `--text2` · `--text3`, 강조 `--accent #3b82f6`
  - 등락 `--up #f04452` · `--down #3182f6`, 모서리 `--radius 12px` · `--radius-ctrl 8px`
- 공통 규격:
  - 페이지 상단은 플랫 헤더(배경 · 테두리 없음, 제목 18~20px)다.
  - 하위 탭은 밑줄(`.sc-tabs`), 선택 토글은 세그먼트(바탕 `--bg` · 활성 `--bg3`)다.
  - 메뉴 활성은 `--bg3` + 하단 2px 강조색, 로고는 SVG 다.
- 등락색 원칙:
  - 모든 페이지의 가격 · 수익률 · 손익은 한국식이다.
  - 예외 ① 섹터맵 · 테마 버블맵(시장별: US 초록↑ 빨강↓).
  - 예외 ② 추세 상태 · 의미 배지(어닝 · 수급 등)는 기존 의미색이다.
- 범위 클래스:
  - 발굴 `.sc-main`
  - AI 봇 `.pg-aibots` · 모의투자 `.pg-trading` · 랭킹 `.pg-leaderboard`
  - 홈 · 종목 상세 `.pg-home`
  - 각 차수 CSS 는 `style.css` 끝의 'UI 통일 N차' 블록에 있다.
- 장식 이모지는 SVG 또는 텍스트로 바꿨다. 남긴 것: 데이터 · 콘텐츠 이모지(국기, 배지 아이콘), 그리고 서버 · DB 의 봇 `emoji` 필드(화면에서만 뗀다).

## 🎨 전체 UI 통일 2차: AI 봇 · 모의투자 · 랭킹 (2026-12-04)

- 화면 위주 수정이다. DB 스키마 · API 형식 · 기존 DOM id · JS 기능은 그대로다. 캐시 버전: `style.css?v=176`(5개 템플릿), `ai_bots.js?v=37`, `trading.js?v=69`, `leaderboard.js?v=57`, SW `sa-v154`.
- 범위 클래스: `<body class="pg-aibots | pg-trading | pg-leaderboard">`. 새 CSS 는 `style.css` 맨 끝 'UI 통일 2차' 블록 하나에 모았다.
- 공통:
  - 페이지 제목 20px 플랫 헤더(`.pg-head` · `.pg-title` · `.pg-sub`, AI 봇 `.ab-title` · 랭킹 `.lb-title` 도 20px).
  - 수익률 · 손익은 세 페이지 모두 한국식(`var(--up)` 빨강 · `var(--down)` 파랑). `:is(.pg-…) :is(…up 선택자 목록)` 한 규칙으로 덮어쓴다.
  - 숫자는 `tabular-nums`.
- AI 봇 (`/ai-bots`):
  - 봇 이름 앞 이모지는 표시할 때만 뗀다(`ai_bots.js` `bname`). DB `Strategy.name` · `emoji` 는 그대로다. 누적 수익률 차트 시리즈 이름도 서버에서 `st.name` 만 보낸다.
  - 카드는 위 테두리 대신 왼쪽 3px 전략 색 막대(`.ab-card::before`)를 쓰고 스와치는 숨겼다. 상세 제목 · 봇별 규칙에도 같은 색 막대를 붙였다.
  - `app.BOT_COLORS`(표시 전용) 전략 색: 공격형 `#f59e0b` · 균형형 `#3b82f6` · 안정형 `#22c55e` · 중장기 `#38bdf8` · 기준선 `#94a3b8`. 차트 · 범례 · 칩 공통이다.
  - 아이콘: 🔔 → 종 SVG, ⚡ → 번개 SVG + 텍스트 배지(`.ab-ib`), 🛑 → 팔각형 SVG. 📈 같은 장식 이모지는 지웠다.
  - 서버 장중 설명(`summary.intraday`)에 Track B 조건 '당일 +3~9% · 거래량 1.3배↑ · 20일 수익률 -15% 초과'를 넣었다.
- 모의투자 (`/trading`):
  - 순서는 플랫 제목 '모의투자' → `내 자산` → `빠른 매수` → 밑줄 하위 탭 4개(`#tdTabs`, `.sc-tabs` 스타일)다.
  - 탭 구성:
    - `보유 종목`: 보유 종목 + 자산 변화 추이
    - `AI 코치`: AI 매매 코치 + AI 포트폴리오 점검
    - `거래 내역`
    - `배지`
  - 패널은 `#tdPanel-{holdings|coach|tx|badges}` 이고 `hidden` 만 토글한다. 기존 카드 DOM id · 로직은 그대로다.
  - `trading.js` `setTdTab` · `setupTdTabs`:
    - 좌우 · Home · End 키를 지원한다.
    - 마지막 탭을 localStorage `tdTab` 에 기억한다(try/catch).
    - 보유 종목 탭으로 돌아오면 `_ahChart` 크기 재계산 + `fitContent`.
  - 모바일에서 발굴 탭은 5칸 grid 라 `.sc-tabs.td-tabs` 로 4칸을 덮어쓴다.
  - 배지 토스트의 🎉 와 잠긴 배지 🔒 는 지우거나 자물쇠 SVG 로 바꿨다. 획득 배지 아이콘(`BADGES` 의 icon)은 콘텐츠라 그대로다.
- 랭킹 (`/leaderboard`):
  - 상단 `.lb-hero.lb-flat` 은 배경 · 테두리가 없고 왼쪽 정렬이다. 기간 탭은 `.lb-tabs.sc-seg` 세그먼트(활성 `--bg3`)다.
  - 메달 이모지 대신 숫자 순위를 쓰고, 1~3위는 금 · 은 · 동 원형 배경이다. 봇 아바타 🤖 는 로봇 SVG 로, 🔄N 은 '초기화 N' 으로 바꿨다. 봇 닉네임 앞 이모지는 표시할 때만 뗀다(`_lbName`).
- 확인: `python -c "import app"` 성공, `pytest tests` 30 passed.
- Playwright 1280 · 360px (로컬 테스트 로그인 세션):
  - 세 페이지 JS 오류 0건, 가로 넘침 0.
  - 모의투자 4개 탭 전환 시 해당 패널만 보이고, 보유 종목 복귀 시 차트 폭이 정상(1182 / 306px)이다.
  - AI 봇 화면 · 실행 로그 텍스트에 이모지 0건.
  - 랭킹 하락 수익률 `rgb(49,130,246)`.

## 🎨 전체 UI 통일 1차: 다크 핀테크 토큰 · 헤더 로고 · 발굴 플랫 헤더 · 한국식 등락색 (2026-12-04)

- 프론트만 수정했다 (백엔드 · API 변경 없음). 캐시 버전: `style.css?v=175`(5개 템플릿), `screener.js?v=28`, SW `sa-v153`.
- 토큰 (`static/css/style.css` 맨 위 `:root`, 기존 변수명 유지):
  - 배경 3단계 `--bg #0b0e14` · `--bg2 #131922` · `--bg3 #1b2330`, `--border` 8% 흰색 · `--border-strong` 16%.
  - 글자 `--text #f3f6fb` · `--text2 #9aa4b2` · `--text3 #647082`, `--accent #3b82f6`.
  - 새 토큰: `--up #f04452`(한국식 상승) · `--down #3182f6`(한국식 하락) · `--radius-ctrl 8px`. `--radius` 는 12px.
  - `--green` · `--red` · `--yellow` · `--purple` 은 성공 · 경고 배지와 상태 표시용으로 그대로 둔다.
  - 뒤쪽 `:root` 덮어쓰기(`--border-soft` · `--radius 16px` · `--font-ui`)도 같은 값으로 맞췄다. `--border-soft` 는 이제 `var(--border)`.
  - 본문 서체는 `'Pretendard Variable', 'Pretendard', -apple-system, BlinkMacSystemFont, sans-serif`. 웹폰트는 템플릿이 이미 jsDelivr 로 불러온다.
  - `theme-color` 메타 5개와 `manifest.json` 도 `#0b0e14` 로 바꿨다.
- 헤더: 5개 템플릿의 `.logo-icon` 이모지를 22×22 둥근 사각(6px, 파랑 15% 배경 + `#3b82f6` 테두리) 안의 상승 그래프 인라인 SVG 로 바꿨다. `.nav-link.active` 는 파란 알약 대신 `var(--bg3)` 배경 + 하단 2px `var(--accent)`(inset 그림자).
- 발굴 플랫 헤더: 스크리너(`.sc-controls`) · 공시(`.ds-head`) · 테마(`.tn-headcard`) · 비교(`.sc-pick`) 상단에 `sc-flat` 을 붙였다. 추세 셋업 `.tr-head--flat` 과 같은 규격이다(배경 · 테두리 없음, 아래 콘텐츠 카드만 단일 카드).
  - `card` 클래스는 지우지 않았다. `screener.js` 의 모바일 필터 토글이 `closest('.card')` 로 찾기 때문이다. DOM id 와 JS 동작은 그대로다.
- 한국식 등락색은 `.sc-main` 범위만 적용했다: 등락률 · 상승여력 · 기간 수익률 · 추세 KPI · 카드 등락 · 스트립 수익률 · 테마 대표주 등락.
  - 상태색은 유지: 추세 상태 배지 · 스트립 배경 · 상태 스파크라인. 의미 배지도 유지: 어닝 · 수급 `sc-sig`, 기사 수 전날 대비 `tn-b-dod`.
  - 상태가 없는 카드의 스파크라인 대체색만 JS 에서 빨강 · 파랑으로 바꿨다.
  - 홈 섹터맵 · 테마 버블맵과 다른 페이지(홈 · AI 봇 · 모의투자 · 랭킹)의 등락색은 그대로다 (3차 PR 에서 시장별로 분기할 예정).
- 확인: Playwright 1280 · 360px, 5개 페이지 헤더와 발굴 5개 탭.
  - JS 오류 0건, 가로 넘침 0.
  - 로고 아이콘 22×22, 활성 메뉴 `rgb(27,35,48)` + 하단 2px 파랑.
  - 4개 탭 상단 배경 투명 · 테두리 0.
  - 모바일 필터 열기 · 장전 뉴스 전환 · 비교 예시 버튼 정상.

---

## 🧭 추세 셋업 3단계: AI 봇 ↔ 추세 3상태 선택적 연동 + turning_up 청산 보완 (2026-12-04)

- 원칙: 새 스레드 · 외부 호출 0. `TrendSetup` 의 `trend_state` · `trend_days` 만 시장별로 1번 읽어 `{ticker: (state, days)}` 맵으로 쓴다 (`trend_setups.trend_state_map`, app 이 `bot_engine.D["trend_map"]` 으로 연결).
  - 맵이 없거나 조회가 실패하면 `{}` → 모든 봇이 예전과 똑같이 동작한다. 상태가 없는 종목도 마찬가지다.
  - 정책 표 `bot_engine.TREND_POLICY` 에 AI 봇 3종만 있다. **중장기 추세(`trend_long`) · 기준선 정량(`baseline_quant`)은 표에 없어 아무 영향이 없다.**
- 봇별 규칙 (`trend_policy`):
  | 봇 | 하락 임박 신규 | 우선순위 가산 | 보유 |
  |---|---|---|---|
  | 공격형 모멘텀 | 차단 | +5 (상승 임박 · 상승 지속 D+15 이내) | 하락 임박 방어 (아래) |
  | 균형형 스윙 | 차단 | +4 (상승 임박 · 상승 지속 D+20 이내) | 기존 청산 그대로 |
  | 안정형 가치 | 차단 없음 | +3 (상승 임박만) | 기존 그대로 |
- 가산은 **우선순위 전용**이다. 정량 점수(`qs`) · 신뢰도(`conf`) · AI 커트라인 판정은 그대로이고, 펀더멘탈 상위 40 선정(`qs + 가산`)과 봇별 최종 선택 정렬(`conf + 가산`)에만 쓴다.
- 근거 기록: 후보 근거 `quant` 에 `trend_entry`(`추세 초입(상승 임박)` / `추세 초입(상승 D+4)`) · `trend_bonus` · `trend_state` · `trend_days`, 신호 한 줄 근거에도 문구. 실행 기록(`bot_run`) summary 에 `trend_states`(맵 크기) · `trend_blocked` · `trend_bonus`(봇별 건수) · `trend_defense`(보유 방어 내역), 기각 사유 '추세 하락 임박 (신규 진입 차단)'.
- 차단은 정량 1차를 통과한 후보에만 센다 (통과 못 한 종목까지 세면 숫자가 부풀어서).
- 공격형 보유 방어 (`apply_extra_exits(..., trend_map)` → `trend_defense`, 하락 임박일 때만, 다른 청산 사유가 없을 때만):
  - 종가 < MA20 → 그날 종가로 `TREND_EXIT`('추세 하락 임박 + 20일선 이탈 …'). 기존 상태 코드라 화면 · 알림 · 계좌가 그대로 처리한다.
  - 수익 중(종가 > 체결가) → 손절을 체결가로 올린다. 지금 손절(원래 손절 · 이미 올린 손절 중 큰 값)보다 높을 때만 바꾸며, 절대 낮추지 않는다.
  - 올린 손절은 `stop_price` 컬럼이 아니라 `evidence_json.trend_guard = {stop, from, prev_stop, prev_guard, state}` 에 둔다. 이유: `track_signals` 는 매 배치 체결일부터 봉을 다시 훑는데, 컬럼을 바꾸면 과거 눌림까지 소급해 손절이 난다. `_bar_exit(..., floor=)` 가 `from` **다음 봉부터만** 그 값을 쓴다 (`guard_floor`). 장 마감 재계산 · 장중 5분 체크 둘 다 같은 기준이다.
  - 올린 손절에 걸리면 기존 트레일링 표기 규칙대로 `TRAILING_STOP`(원래 손절보다 높은 손절)으로 남는다.
- 장중 돌파(공격형, `bot_intraday.apply_trend`): Track A · B · 눌림목 재진입 공통.
  - 하락 임박 → `trend_blocked` 표시 → 루프 맨 앞에서 기각(AI 호출 없음), `intraday_status` 에 `trend_blocked` · `trend_bonus` 건수와 기각 사유.
  - 가산은 `eff_score` +5 (원래 값은 `eff_base`, 신뢰도는 `total_score` 그대로). Track A 는 `eff_score → total_score` 재정렬, Track B 는 원래 순서(거래량 배수) 안에서 가산 종목 먼저(안정 정렬). 눌림목 감시에서 되살린 후보는 지난 표시를 지우고 다시 판정해 중복 가산이 없다.
  - Track A 는 `candidates()` 의 상위 12 안에서만 재정렬한다 (12위 밖 종목을 끌어오지는 않음).
- turning_up 청산 보완 (`trend_setups.track_log`): 상승 임박 기록은 60일선 아래에서 체결될 수 있어, 체결 후 종가 > MA60 을 한 번이라도 본 뒤에만 `ma60_break` 를 적용한다. 그 전에는 -7% 손절 · 60거래일 만기만. `uptrend` · `setup_60` 은 그대로 (즉시 `ma60_break`). 이미 체결 당일 닫힌 예전 turning_up 기록은 다시 열지 않는다(closed 는 재계산 대상이 아님).
- 테스트: `tests/test_bot_trend_integration.py`(60개 — 5봇 규칙, 보유 방어 · 손절 비하향 · 소급 없음, 배치 dry-run 통합 · 대조군 불변 · 맵 없음/예외 폴백, 장중 정렬 · 차단 · evidence · 진단), `tests/test_trend_signal_logs.py` 에 turning_up 6개 추가(46개).

---

## 📈 추세 셋업 2단계: 신호 전진(Forward) 검증 `trend_signal_logs` (2026-12-04)

- 목적: 추세 셋업 신호를 포착한 시점 이후의 실제 수익률을 매일 쌓아 검증한다. 기존 KPI는 과거 일봉을 거꾸로 계산한 '추세 시작 후' 수익률이다.
- 모델 `models.TrendSignalLog` (`trend_signal_logs`):
  - 유니크 키: (ticker, signal_type, signal_date).
  - 첫 시작 때 `db.create_all()` 로 표가 생기며, SQLite와 PostgreSQL 모두 동작한다. 마이그레이션 코드는 필요 없다.
- 배치: 새 스레드나 외부 호출은 없다. `trend_setups.on_batch` 말미에서 `update_signal_logs(market, data, results)` 를 같은 일봉으로 실행하며, 실패해도 확정 저장은 그대로 남는다.
  1. 체결(`pending → open`): 포착일 다음 첫 유효 시가로 체결한다. 5거래일 동안 유효 시가가 없으면 기록을 지운다. 일봉 자체가 안 들어오는 대기 기록은 14일 뒤 지운다.
  2. 갱신(`open`): 매번 체결일부터 다시 훑는다(멱등). `hold_days` 는 체결일을 포함한 거래일 수다.
     - MFE는 고가 기준, MAE는 저가 기준이며 비용을 빼지 않는다.
     - 수익률은 왕복 비용을 뺀다: 한국 0.25%, 미국 0.10%.
  3. 청산(종가 기준, 우선순위 순): -7% 손절 → 종가 < MA60 → 60거래일 만기. 사유는 각각 `stop_loss` · `ma60_break` · `max_hold_60d`.
  4. 신규 기록 대상:
     - 상승 임박
     - 상승 지속 중 추세 경과 3거래일 이하
     - 유효 셋업: 확정 총점 60 이상 · 거래대금 하한 · 종가 > MA60. 배치는 DB 조인을 하지 않으므로 선행지표 가산 전 점수 기준이다.
     - 같은 (종목, 신호) 조합에 pending 또는 open 기록이 있으면 새로 만들지 않는다.
- API:
  - `/api/screener/trend-setups` 최상위와 `meta[시장]` 에 `forward_summary` 를 붙였다. 항목: open · closed · total · pending 건수, since_date, 평균 수익, 승률, 평균 MFE · MAE, by_signal_type, 그리고 합산용 sum 값. 기존 키는 그대로다.
  - 새 경로 `GET /api/screener/trend-signal-logs?market=&status=&limit=` (limit 최대 200).
- 화면: KPI 캡션 오른쪽에 `진행 중 | 누적 검증` 토글을 넣었다.
  - 기본값은 검증 10건 이상이면 누적 검증이다.
  - 0건이면 같은 높이 안에 '장 마감 배치부터 자동 기록됩니다 (체결 대기 N건)' 을 띄운다.
  - 캐시 버전: `screener.js` v27, `style.css` v174, SW `sa-v152`.
- 테스트: `tests/test_trend_signal_logs.py` 40개 확인.
- 알아 둘 점: 상승 임박 신호는 종가가 60일선 아래일 수 있다. 처음엔 체결 당일 `ma60_break` 로 닫혔으나, 3단계(위)에서 체결 후 60일선 위 종가를 본 뒤에만 이탈 청산하도록 바꿨다.

---

## 🗂️ 루트 모듈 도메인별 패키지 정리 (2026-12-03, 순수 구조 리팩토링)

- 비즈니스 로직 · 수식 · UI · 정적 자산 변경 없음. `git mv` 로 이동(이력 보존) + import · 파일 경로 · 문서 경로만 수정.
- 이동 매핑 (루트 유지: `app.py` · `models.py` · `auth.py`, `Procfile` · `railway.toml` 무변경)

| 새 위치 | 파일 |
|---|---|
| `bots/` | bot_engine · bot_intraday · bot_risk · bot_trader · bot_report |
| `market/` | sector_map · market_regime · market_breadth · market_hours · krx_ref · splits · disclosures |
| `screening/` | screener · screener_signals · trend_setups · trends_scanner |
| `services/` | ai_cache · notifier · webpush · stock_alerts · portfolio_analytics · badges · toss_api |
| `scripts/` | build_sector_universe · build_stock_db (기존 generate_icons · toss_to_sql 옆) |
| `data/` | sector_universe.json · theme_universe.json · stock_db.json |

- import 스타일: `import bots.bot_risk as bot_risk` / `import bots.bot_engine as BE` / `from services.badges import ...` — 기존 이름 · 별칭을 그대로 유지해 본문 코드는 그대로. 지연 import 포함 123곳.
- JSON 경로: 이동한 모듈의 `HERE` 를 프로젝트 루트로 바꾸고 `os.path.join(HERE, "data", ...)`. `app.py` · `analysis/theme_news.py` · `analysis/premarket_news.py` · 스크립트 · 테스트도 `data/` 로.
- `scripts/build_stock_db.py` 의 출력 경로가 실행 위치 기준(`stock_db.json`)이던 것을 루트 기준 `data/stock_db.json` 으로 고정.
- 테스트: `tests/test_theme_news.py` 에 `THEME_NEWS_ENABLED=1` 1줄 — pytest 한 프로세스에서 앞 테스트(test_theme_map · test_premarket_news)가 남긴 `0` 때문에 리팩토링 전부터 `pytest tests` 일괄 실행에서만 실패하던 것(단독 실행은 통과). 이제 `python -m pytest tests` 27/27.
- 운영 영향: gunicorn 진입점(`app:app`)은 그대로. 서버에서 옛 경로(`python build_stock_db.py` 등)를 직접 부르는 작업이 있다면 `scripts/` 경로로 바꿔야 한다(저장소 안에는 없음).

---

## 🆕 2026-11-19~20 세션 (클라우드 세션, Opus) — PR #1~#10

> 이 세션은 운영 서버에 접속할 수 없는 클라우드 컨테이너에서 진행했다. 운영 로그·`.env`는 확인하지 못했다.
> 배포 환경은 Railway가 아니라 **Oracle VM**이다 (CLAUDE.md 참고). 아래 "현재 상태(2026-07-25)" 절의 Railway 언급은 옛 정보.

### ⚠️ 운영에서 확인 필요 (1·2번은 2026-11-20 확인 완료)
0. **SSH 없이 확인하는 법 (PR #21)**: 운영 사이트에 소유자 계정으로 로그인 → `/api/debug/ai` 의 `config.set` 에
   주요 환경변수가 설정됐는지(true/false, 값은 안 보임)와 `config.warnings` 가 나온다. 이 화면 자체가 "Not Found" 면
   `TOSS_OWNER_EMAIL`/`TOSS_OWNER_USER_IDS` 가 없거나 로그인 계정이 소유자가 아니다.
   **2026-11-20 확인 결과 (운영 `/api/debug/ai`)**: `FLASK_SECRET_KEY`, `TOSS_OWNER_EMAIL`, `TOSS_OWNER_USER_IDS`,
   `DATABASE_URL`, `BASE_URL`, Google·카카오 로그인 키, `TOSS_CLIENT_ID`, `DART_API_KEY`, Gemini·Groq 키 모두 설정됨.
   `AI_BACKUP_API_KEY` 만 없음(선택). `warnings` 없음. Gemini 는 `gemini-3.5-flash-lite` 부터 자동 선택, 봇 스케줄러 켜짐, AI 하루 예산 60.
   로컬 PC `.env` 에는 Groq 키만 확인함(로컬 실행용).
   운영 서버 SSH 개인 키 파일: 사용자 PC 의 로컬 저장소 폴더에 있음(`ssh-key-*.key`, git 제외). 2026-11-21 접속 확인. 서비스 이름 `stock-analyzer`, 환경변수는 앱 폴더 밖의 systemd EnvironmentFile 에서 읽음
1. ~~운영 `.env`에 `FLASK_SECRET_KEY` 가 있는지~~ → **확인 완료(2026-11-20, 설정됨)**. 없으면 PR #7 이후 프로세스마다 임시 랜덤 키를 써서
   재시작/배포 때마다 로그인이 풀린다.
2. ~~`TOSS_OWNER_EMAIL` 또는 `TOSS_OWNER_USER_IDS` 가 있는지~~ → **확인 완료(2026-11-20, 둘 다 설정됨, 소유자 계정으로 진단 화면 접근 확인)**.
   없으면 운영에서 토스 계좌 불러오기, `/api/debug/toss`, `/api/debug/ai`, 봇 수동 실행이 차단된다.
3. ~~미국 뉴스 제목 번역~~ → 운영에서도 영어로 나와 원인 확인: `deep_translator`는 translate.google.com 웹페이지를 긁는데
   서버(데이터센터) IP는 Google 봇 확인(`/sorry`)으로 막힌다. PR #11에서 **AI(Gemini/Groq) 일괄 번역**으로 바꿈
   (`_translate_news_items`, 원문 제목 기준 캐시, 실패 시 Google → 원문, Google 실패는 10분간 재시도 안 함, 실패 로그 `[translate]`).
   운영 로그에서 `[news_translate]`/`[translate]` 경고가 없는지 확인.
4-1. **AI 호출 자체가 실패하던 문제 (PR #12)**: 운영 화면의 "하락 이유"가 AI 해설 대신 "관련 뉴스: …" 폴백으로 나왔다.
   코드에 고정된 모델이 종료됨 — Groq `llama-3.x` 계열은 2026-08-16 무료/개발자 등급 종료(보도 기준),
   Gemini `gemini-2.5-flash`도 종료 일정(12/1 또는 10/16로 보도가 엇갈림, 공식 문서는 이 환경에서 접속 불가해 미확인).
   → 모델을 **제공사 모델 목록 API로 자동 선택**(6시간 캐시), 환경변수 `GEMINI_MODELS`/`GROQ_MODELS`(콤마)로 고정 가능,
   조회 실패 시 기본 목록(`gemini-flash-latest` 등 / `openai/gpt-oss-120b` 등).
   **소유자 전용 진단 `/api/debug/ai`** (`?refresh=1` 목록 재조회, `?test=1` 실제 한 줄 호출): 키 설정 여부, 선택 모델, 최근 오류.
4-2. **PR #12 직후 부가 섹션 전체 실패 (PR #13)**: AI가 다시 동작하면서 `/api/analyze/extra`가 AI 3번(번역·기업소개·등락사유)을
   차례로 기다려 60초를 넘김 → 브라우저가 포기. 지금은 공용 실행기 `_BG_EXEC`로 동시 실행, 뉴스·애널리스트 준비 후 AI는 3초만 대기,
   번역은 3초만 대기(늦으면 원문). 늦은 AI는 백그라운드로 끝까지 돌아 캐시를 채우고 응답에 `partial: true` →
   화면이 15초 뒤 최대 2번 다시 받아 채움. 부분 결과는 20초만 캐시. 급등락 사유 10분 캐시 `_MOVE_REASON_CACHE`. Gemini 호출 timeout 40→25초.
4. AI 호출(기업 소개·급등락 사유) 소요 시간. 이 환경엔 AI 키가 없어 측정 못 함. PR #10으로 첫 화면은 AI를 기다리지 않음.

### AI 호출 구조 (PR #15) — 무료 한도 초과 대응
- **AI 호출 지점**: 기업 소개(`company_profile`), 종목 인사이트(`daily_insight` = 급등락 사유 + 밸류에이션 해설 + 미번역 뉴스), 매매 코치·포트폴리오 점검(사용자가 누를 때만).
- **종목 페이지 = AI 최대 2회**: 기업 소개(DB 30일) + `get_stock_insight()` 1회 JSON 호출(DB 4시간, 등락률이 2%p 이상 바뀌면 갱신).
  뉴스 번역은 기사 URL 해시 기준 **영구** 캐시(`news_translation:<id>`), 한국 종목 뉴스는 번역 안 함.
  밸류에이션 해설은 인사이트에 포함 — `/api/dcf/comment`는 캐시만 읽는다.
- **캐시**: `ai_cache` 테이블(models.`AiCache`, `db.create_all`이 생성) + 메모리 LRU 2단(`services/ai_cache.py`). 재시작·배포 후에도 유지.
  같은 키의 AI 호출은 `ai_cache.single_flight()`로 1번만(동시 접속·새로고침 연타).
- **공급자 체인**: Gemini → Groq → (선택) `AI_BACKUP_*` OpenAI 호환. 429 는 재시도하지 않고 모델별 쿨다운
  (`429_rpm` 20~300초 / `429_rpd` Gemini 는 태평양 자정, 그 외 1시간), 404 모델은 6시간 건너뜀.
- **로그**: `[AI] ticker=… task=… cache_hit=true|false provider=… model=… latency_ms=… status=ok|429_rpm|429_rpd|error`
  → 한도가 분당인지 일일인지 로그로 바로 구분.
- 로컬 테스트 시 주의: 가짜 AI로 시험하면 로컬 `instance/portfolio.db`의 `ai_cache`에 남는다 → 시험 후 비울 것.
- **PR #16 (국내 종목 부가 섹션 전체 실패)**: 부가 섹션이 분석 맥락을 프로세스 메모리에서만 찾고, 없으면 분석 전체를 동기로
  다시 돌렸다 → 다른 프로세스/재시작 후엔 느린 국내 종목에서 60초 초과로 뉴스·애널리스트까지 실패.
  지금은 맥락(`analysis_ctx`, 1시간)과 압축 분석 본문(`analysis_body`, 5분, 메모리 LRU 미사용·만료 즉시 삭제)을 DB에도 저장,
  뉴스·애널리스트는 맥락과 무관하게 먼저 시작, 맥락이 정말 없으면 재분석은 백그라운드(8초만 대기, AI 는 보충 요청으로).
  응답에 `ai_pending` → 기다리는 중엔 실패 배너 안 띄움. 로그 `[extra] ticker=… total=… parts={…} ctx=yes|no problems=[…]`.

### 모바일 UX: 시장 현황 내부 탭 · 수급 차트 날짜 (PR #117)
- **홈 '시장 현황' (767px 이하만)**: 카드 헤더 아래 언더라인 탭 `주요 지수`(기본) | `거시 · 선행`. 카드 상태 클래스
  `#mdCardMain.mt-idx|mt-macro` 로 CSS 가 `#mdIndices`·`#mdMbar` / `#mdMacro`·`#mdLead` 를 나눠 보임 (`setMdTab`, main.js).
  주요 지수 = 핵심 6개 2×3, 맨 아래 `#mdMbar` 요약 바(`매크로 국면 [경계 Risk-Off] 상세 →`, `_renderMacroStrip` 이 채움) → 누르면 거시 · 선행 탭.
  거시 · 선행 = 미 10년·금·달러·국면 2×2 + 선행지표 4칸 + (i) 공용 설명. **768px 이상은 탭 바·요약 바 숨김, 기존처럼 전부 펼침.**
- **국내 수급 차트 X축 (767px 이하만)**: 짝수 날짜 숨김·터치 시 이웃 날짜 숨김 규칙 제거. 라벨을 `.kf-x-pc`(MM.DD) / `.kf-x-m`(2자리 일자,
  월이 바뀌는 날만 `12/1`, `_kfShortLabel`) 두 개로 그리고 CSS 가 화면 폭에 따라 하나만 보임 → 360px 에서도 10개 항상 표시, 누른 날짜만 밝은 볼드.
  터치 기기(hover 없음)에서는 `mouseenter` 강조를 붙이지 않음(`_kfHover`) — 남아 있는 hover 가 터치한 날짜 강조를 뺏지 않게.
- 캐시: main.js v117, style.css v139, SW sa-v108.
- **PR #118 후속**: `#mdMbar` 요약 바(`상세 →`) 제거 → `거시 · 선행` 탭 라벨 옆 국면 배지 `#mdTabBadge`(경계/중립/우호, `_renderMacroStrip` 이 채움)로
  컨트롤을 탭 1줄로 통일. 카드 본문 좌우 스와이프(`bindMdSwipe`, 767px 이하만): 첫 8px 이동에서 |dx|>|dy| 일 때만 수평으로 판정,
  본문은 `touch-action: pan-y` 라 세로 스크롤은 그대로. 드래그 중 `--md-dx` 로 손을 따라오고(넘길 수 없는 쪽은 0.15배),
  60px 넘거나 빠른 플릭(30px·250ms)이면 전환 + 슬라이드 애니메이션(`md-slide-l/r`, reduced-motion 이면 끔). 헤더(한국/미국 토글)에서 시작한 터치는 무시.
  캐시: main.js v118, style.css v140, SW sa-v109.
- **PR #119 긴급 수정**: 모바일에서 시장 현황 탭을 누르면 '내 포트폴리오' 내용이 사라지던 버그. 원인 — 시장 현황 탭이 `.pf-subtab` 클래스를
  같이 써서 `initPfSubTabs` 의 `document.querySelectorAll('.pf-subtab')` 클릭 핸들러가 붙었고, `selectPfSub(undefined)` 가
  `#pfSubHold`·`#pfSubRisk` 를 둘 다 숨김. 수정 — 시장 현황 탭은 전용 `#mdTabs .md-mtab`(카드 안 핸들러만), 포트폴리오 탭은 `#pfSubTabs .pf-subtab` 로만 선택.
  **규칙: `.pf-subtab` 은 내 포트폴리오 전용. 다른 탭에 재사용하지 말 것.** 캐시: main.js v119, style.css v141, SW sa-v110.

### 홈 섹터맵 [오늘 | 20일 | 테마] 버블맵 + 세부 강세 테마 보조 레이어 (2026-12-03)
- 홈 섹터맵: 금색 테두리 · 코너 배지(`hm-tm-lead`·`hm-lead-badge`) 제거 → 오늘 · 20일은 강조 없는 시총가중 트리맵. 토글에 '테마' 추가(localStorage `hmMode` = today/20d/theme).
- 테마 모드: `/api/market/sectormap` 의 `themes`(`market_regime.get_theme_map` — theme_universe 31개 대표주 단순 평균, 스냅샷 DB + 최신 테마 뉴스 buzz, 30분 캐시, 외부 호출 0)로 SVG 버블맵. 원 패킹 직접 구현(`_packCircles`), 트리맵과 같은 높이(H-4), 글자는 실제 폭을 재서 줄임 → 두 줄('·'·공백·'(') → 줄임표. 버블 클릭 → 기존 구성 종목 모달(`openThemeDrill`, 상승순/하락순).
- AI 봇 3종: 강세 테마 Top 2(20일 평균 > 0 · 플러스 50%↑) 대표주면 정량 가산 `combined_bonus` = max(섹터 +6, 테마 +4) 1번만 · evidence `leading_theme` · 프롬프트 '세부 강세 테마: …' 줄 · 실행 로그 `leading_themes`·`theme_hits`. 기준선 정량 미적용. 20일선 눌림목은 주도 섹터만(그대로).
- 종목 상세: 주도 섹터 배지가 없을 때 `🔥 강세 테마 · {이름}`(주황, `stock.leading_theme`).
- 캐시: main.js v135, style.css v167(전 템플릿), SW sa-v142. 테스트 `tests/test_theme_map.py`(39), `test_leading_sector_and_bull_override.py` 는 `combined_bonus` 를 감시하도록 갱신.
- 운영 확인 거리: 테마 뉴스 수집이 쌓인 뒤 🔥 표시(로컬은 테마 뉴스 행이 없어 확인 못 함).

### 발굴 > 테마 뉴스 > 장전 뉴스 (2026-12-03)
- 새 `analysis/premarket_news.py`(구조는 CLAUDE.md 표). `theme_news.tick()` 맨 앞에서 `_premarket_step` 이 차례를 확인 — 새 스레드 · 스키마 변경 없음, 외부 호출은 RSS 보충 최대 3건 + LLM 1회/일.
- API `GET /api/screener/premarket-news` · `POST /api/screener/premarket-news/refresh`(소유자). 화면 `?tab=theme-news&view=premarket`.
- 캐시: screener.js v23, style.css v166(전 템플릿), SW sa-v141. 테스트 `tests/test_premarket_news.py`(36), `test_theme_news.py` 는 `_premarket_step` 을 끄고 실행(시각에 따라 tick 을 가로채지 않게).
- 운영 확인 거리: 첫 거래일 08:40 이후 `/api/debug/ai` 의 `premarket_news.last`(mode ai/keyword · 기사 수). AI 키 · 쿼터가 없으면 키워드 분류로 표시된다.

### ⚡ 장중 돌파 SKIPPED_GAP 당일 쿨다운 + 구버전 기각 1회 정리 (2026-12-03)
- `bot_intraday.blocked_today`: SKIPPED_GAP 은 `signal_date >= today` 일 때만 차단하고 24시간 규칙도 건너뜀(어제 오후 보류 종목이 오늘 오전 재돌파하면 재검토). CANCELLED 등 다른 체결 전 기각은 4일 차단 유지.
- `cleanup_legacy_gap_skips()`: app.py 시작 때 1번(app_context · try/except · rollback). 플래그 `cleanup:intraday_legacy_gap_20261203` 없을 때만, 공격형 · SKIPPED_GAP · 2026-12-03 · `entry_source=intraday_breakout` · `gap` 에 `pivot_gap_pct` 없는 행만 삭제 → 건수 로그 + 플래그 저장. 실패 시 플래그를 저장하지 않아 다음 시작에 재시도.
- 테스트 `tests/test_bot_intraday_cooldown.py`(9), phase3 쿨다운 케이스 갱신.

### ⚡ 장중 돌파 추격 가드 분리 (2026-12-03)
- 문제: 공격형 장중 돌파가 정규 배치용 `gap_check`(전일 대비 6% · 기대수익 35% 소진)를 그대로 써서, 돌파 당일 자연스럽게 +5~8% 오른 정상 돌파까지 `SKIPPED_GAP` 으로 막힘.
- `bot_risk.intraday_gap_check(exec, pivot, ref, max_above_pivot=0.035, max_day_gain=0.10)` + `intraday_guard(params)`(DB `entry_guard.intraday_max_above_pivot`·`intraday_max_day_gain` 우선). 돌파선 대비 +3.5% 초과 또는 전일 대비 +10% 초과만 보류, 35% 소진 룰 없음. 정규 `gap_check`·다른 봇은 그대로.
- `bot_intraday._run` 이 새 가드 사용(보류 시 `SKIPPED_GAP` 기록 · evidence `gap` 에 `pivot_gap_pct`·`gap_pct`·상한). `_leading_today` 는 섹터맵 `data_date` 가 시장 기준 오늘이 아니면 [] (장 초반 첫 갱신 전 전일 스냅샷 가산 방지).
- `/ai-bots` 문구 '돌파선 +3.5% · 당일 +10% 초과 보류'. 캐시 ai_bots.js v33, SW sa-v140. 테스트 `tests/test_bot_intraday_gap.py`(17), phase3 · intraday_leading 갱신.

### 발굴 '테마 뉴스' 급증 레이더 (2026-12-02)
- 새 파일 `data/theme_universe.json`(테마 31개) · `analysis/theme_news.py` · `tests/test_theme_news.py`. 모델 `ThemeNewsDaily` + 시작 때 `theme_news.ensure_table()`.
- 수집은 스크리너 순환 스레드 안(`screener._theme_tick`, `_idle` 로 10분 쉬는 동안에도 6초마다 확인) — 25초 간격 · 테마당 2시간. 봇 작업 중엔 쉼.
  수집원은 한국 · 미국 모두 Google 뉴스 RSS 단독(2026-12-02 후속 PR 에서 네이버 검색 API 코드 제거 — 신규 신청 종료). 끄려면 `THEME_NEWS_ENABLED=0`.
  과거 백필(후속 PR): 직전 평일 7일 × 31테마 ≈ 217건을 25초 순환 안에서 1건씩(오늘 수집 없는 회차만) — 배포 후 약 1.5~2시간이면 '수집 중'이 풀린다. Google `after:`/`before:` 는 경계 날짜 제외라 하루 D 는 `after:D-1 before:D+1`. 운영에서 실제 건수가 나오는지는 미확인(컨테이너에서 news.google.com 차단) → `/api/debug/ai` `theme_news.backfill_left` · `last_error` 로 확인.
  화면(후속 PR): 발굴 상단 5개 탭은 모바일(≤767px) 1줄 5등분 + 짧은 라벨(스크리너·추세·공시·테마·비교, `.sc-tab-l`/`.sc-tab-s`), 테마 뉴스는 PC(≥1024px) 필터 왼쪽 묶음 + 2열 카드 그리드(CSS 만, 모바일 1열 유지).
- **이 클라우드 컨테이너에서는 news.google.com 이 프록시로 막혀 실제 수집을 확인하지 못했다** — 파서 · 백오프 · 네이버 경로는 가짜 응답으로만 검증.
  배포 후 `/api/debug/ai` 의 `theme_news.last_ok` · `last_error` 와 `/screener?tab=theme-news` 를 확인할 것. 평일 3일이 쌓이기 전까지는 '수집 중'.
- 종목 상세 AI 인사이트 `[테마 뉴스 — 보조 근거]`, AI 봇(배치 `_ctx_line` · 장중 `bot_intraday.assess`) 프롬프트 1줄 — 평소 2.5배 이상 · 오늘 자료일 때만.
- 캐시: screener.js v16 · style.css v156 · SW sa-v127.

### 돈치안 카드 쉬운 문구 · 거래량 폴백 공통화 (2026-12-02)
- 기술적 분석 탭 돈치안 카드: 제목 '최근 55일 가격 위치', 라벨 '저점~고점 사이', (i) 상태 4종(55일 최고가 돌파 (상승 신호) · 근접 (돌파 임박) ·
  20일 저점 위 유지 중 (고점 돌파 대기) · 20일 최저가 이탈 (추세 약화))과 초보자용 설명.
- `ai_analysis.volume_bar`(공통): 마지막 봉 거래량 0 · 20일 평균의 5% 미만이면 직전 완료 거래일 / 그 앞 20봉 평균. `tl_vol_ratio` 와
  `/api/analyze` 의 `stock.volume` · `avg_volume`(주요 지표 '거래량 (평균 대비)' · AI 인사이트 프롬프트)이 같은 값을 쓴다, `stock.volume_prev_day`.
  `avg_volume` 은 이제 기준 봉 '앞' 20봉 평균(예전엔 오늘 포함 20봉). `_ANALYZE_VER` v13 → v14.
- 캐시: main.js v129 · SW sa-v126.

### 모바일 통일감 3건 + 장전 거래량 0.0배 (2026-12-02)
- `/ai-bots` ≤767px: 요약 카드 5개를 1열 5줄 리스트(왼쪽 이름 + '보유 N · MDD', 오른쪽 큰 수익률 + 자산, 선택 테두리 유지), 상세 봇 선택 탭은 1줄 5등분
  (색 점 → 위쪽 얇은 컬러 바). 파일 끝 `@media (max-width: 767px)` 블록. 768~1099px(2열 + 마지막 풀폭)와 PC 5열은 그대로.
- 기술적 분석 탭 돈치안: 납작한 `.dc-bar` 대신 6개 지표 카드와 같은 `tc-card`(헤더 · 상태 점 · (i) / 회색 수치 박스 '위치 N%' + 미니 바 / 하단 55일 고점 · 20일 저점), id `taCardDc`.
- `tl_vol_ratio`: 마지막 봉 거래량이 0 이거나 20일 평균의 5% 미만(`TL_VOL_PARTIAL`, 장전 프리마켓 소량 봉)이면 직전 완료 거래일 기준.
- 캐시: main.js v128 · style.css v155 · SW sa-v125.

### 중장기 추세 → 매매 전략 · 기술적 분석 탭 연결 + 소소한 2건 (2026-12-02)
- 종합 분석 판단 카드 모드(`_planMode`)가 '중장기 추세'면 `renderStrategy` 가 `_renderTrendStrategy` 로: 가격 구간 맵(최대 손절 -7% · 추세 청산선 20일 저점 ·
  현재가 · 돌파 기준가 55일 고점, `_stMap(plan, krw, names)` 재사용 — 값 순서로 정렬) · 4행 표 · 신규 진입자(55일 돌파 · 거래량 1.2배 · 지수 20일선 조건) ·
  기존 보유자(익절 상한 없이 20일 저점 종가 이탈 전 보유 · 장중 -7%). 모드를 바꾸면 `_applyPlanMode` 가 탭을 다시 그린다. 단기 스윙은 기존 그대로.
- 기술적 분석 탭: 6개 카드 아래 `_taDonchianBar` 1줄(55일 고점 대비 % · 20일 저점 대비 % · 채널 내 위치 %) — 6축 점수 · 레이더는 그대로.
- `/ai-bots` 부제목 · 메타 설명 '봇 5개'.
- `trend_long_plan.vol_ratio`: `ai_analysis.tl_vol_ratio` — 마지막 봉 거래량이 0 · 비어 있으면 직전 완료 거래일 / 그 앞 20봉 평균, `vol_prev_day` 표시(카드 '(직전 거래일)').
- 캐시: main.js v127 · style.css v154 · SW sa-v124.

### AI 봇 시세 신선도 가드 · 계좌 MDD 킬 스위치 (2026-12-03, 후속 PR)
- 킬 스위치 잠금은 ai_cache 행이라 재시작에도 유지 — 해제는 `/ai-bots` 카드 '수동 재가동'(소유자) 또는 `POST /api/ai-bots/<key>/killswitch/reset`. 로컬 balanced_swing 계좌는 고점 대비 약 -9% 라 아직 발동 안 함.
- 알림은 소유자(`TOSS_OWNER_*`)에게 `notifier.notify_user(kind='bot_risk')`.

### ⚡ 장중 돌파 × 오늘의 주도 섹터 (2026-12-03, 후속 PR)
- 공격형 모멘텀 장중 돌파 경로만: 후보 정렬 +6 · 신규 AI 프롬프트 1줄 · evidence `leading_today`. 정규 장 마감 배치 · 다른 봇 · 대조군은 그대로.
- 오늘의 주도 섹터는 섹터맵 15분 스냅샷 기준이라, 섹터맵이 그날 아직 안 돌았으면(장 초반) 전일 기준 스냅샷의 Top 2 가 쓰일 수 있다.

### 미국 섹터맵 직전 종가 고착 수정 (2026-12-03, 후속 PR)
- 원인: `fetch_us` 가 `[["Close","Volume"]].dropna()` 라 Yahoo 정산 직후 최신 봉 Volume NaN 이면 그 봉이 통째로 빠져 하루 전 종가가 잡히고, 마감 갱신에서 `data_date != 오늘` 이면 그날을 휴장으로 잠가 재시도가 없었다.
- 로컬 실데이터: 저장본 11/23 → 수정 코드로 마감 갱신하니 data_date 2026-12-02 (528종목).
- 미리보기 줄: 강조 타일은 nPrev 계산에서 26px 더 빼고, 렌더 뒤 칸 아래 4px 안으로 못 들어가는 줄은 지운다(모든 타일).

### 홈 섹터맵 [오늘 | 20일] 토글 · 주도 섹터 판정 보강 (2026-12-03, 후속 PR)
- `market_regime.leading_sectors` 에 양수 수익률 · 확산도 50% 필터 → **AI 봇 3종(주도 섹터 +6 · 눌림목 · 프롬프트)과 종목 상세 배지도 같은 판정**. 약세장에서는 주도 섹터가 없을 수 있다.
- 오늘의 주도 섹터 = 섹터맵 groups(당일 > 0 · 상승 60%↑) × 스냅샷 `volume_ratio`(봇 배치 값 — 장중 실시간 거래량 아님) 중앙값 가중.

### 홈 섹터맵 주도 섹터 Top 2 강조 (2026-12-03)
- `/api/market/sectormap` 응답에 `leading_sectors` (캐시 dict 는 얕은 복사로 그대로). 트리맵 타일 `hm-tm-lead` · `data-lead-rank` · 코너 배지, 툴팁에 '20일 주도 섹터 N위 (+X.X%)'. 헤더 · `#mdHeatmapHint` 는 그대로.
- 좁은 칸 배지('★N')는 섹터명만 들여 써 높이를 쓰지 않음. PC 높이 49px 같은 낮은 칸은 강조 전에도 등락률이 잘리던 칸(기존 동작).

### 추세 셋업 한국 0건 수정 (2026-12-02, 후속 PR)
- 원인: KOSPI 200일선 아래 → 한국 전 종목 -30% 페널티 + 가산 전 확정 총점 60 컷. 로컬 실측 KOSPI 3개월 -22.5%, 200일선 아래.
- 수정: 페널티 -15%(`BEAR_FACTOR`), 컷오프는 가산 후 최종 총점, `SCORE_VERSION`=2 → 배포 뒤 첫 시작 70초 후 시장별 1회 재확정(약 2분씩, 기존 rebuild 경로).
- **⚡ 장중 돌파 공격형 봇도 같은 표의 total_score 를 읽으므로** 약세장에서 한국 종목 점수가 이전보다 높게 들어간다(사용자 요청 범위).
- 로컬 검증: 한국 상위 30종목 펀더멘털을 실제로 받아 재확정 → 유효 셋업 2개(셀트리온 62+5, 한진칼 56+10). 예전 식이면 0개. 운영 값은 미확인.

### 55일 돌파 · 주도 섹터 0종목 수정 · 추세 셋업 PC 3열 (2026-12-02, 후속 PR)
- 원인: 새 컬럼(dc55_high · ma60 등)을 봇 장 마감 배치만 채우고, 시작 때 기술 지표 워밍업은 `tech_updated_at IS NULL` 종목만 골라 배포 후 첫 배치 전까지 두 프리셋이 0종목. 섹터 키 형식(코드 'semi' vs 이름 '반도체') 불일치는 없었다(둘 다 sector_universe 코드).
- 수정: `warm_todo` 가 시장별 1회 새 컬럼 빈 종목도 포함(완료 표시 ai_cache `snap_dc_warm_v1:{시장}` 90일) → 재시작 후 약 2분(로컬 실측 116초, 887종목)이면 채워짐. 같은 일봉으로 추세 셋업 방어선도 채움(`fill_defense`, 점수 불변). 키를 v2 로 바꾸면 한 번 더 채운다.
- 로컬 실데이터 확인: 한국 55일 돌파 16 · 주도 섹터 10, 미국 80 · 47. 추세 셋업 유효 셋업은 로컬에서 한국 0 · 미국 3(로컬은 펀더멘탈 점수가 거의 없어 총점이 낮음 — 운영 값은 미확인, `meta.*.legacy_hits` vs `hits` 로 확인 필요).

### 발굴 고도화: 🧭 주도 섹터 프리셋 · 추세 셋업 컷오프/선행지표/경고/과열 분리 (2026-12-02)
- 스냅샷 새 컬럼 `ma20`·`ma60`, 추세 셋업 새 컬럼 `ma20`·`ma60`·`low20`·`turnover20`(시작 때 inspect → ALTER). 둘 다 **봇 장 마감 배치가 채우므로 배포 직후에는**: 🧭 주도 섹터 결과가 비고(ma60 필요), 추세 셋업 방어선이 안 보이고 MA60 조건은 통과로 둔다. 거래대금은 종가×avg_volume20 근사로 바로 적용.
- 운영에서 '887종목 중 656개'였다는 수치는 이 세션에서 확인 못 함(로컬 DB 9행). 배포 후 `/api/trends/setups` 의 `meta.{KR,US}.legacy_hits`(예전 기준) vs `hits`(유효 셋업)로 줄어든 정도 확인.
- 추세 셋업 점수 · Perfect 플래그 저장값은 그대로(⚡ 장중 돌파 공격형 봇이 같은 표를 읽음). Perfect 과열 컷 · 가산 · 경고는 화면 응답에서만.

### 중장기 추세 펀더멘털 45점 안전망 · 스크리너 '📈 55일 돌파' 프리셋 (2026-12-02, 후속 PR)
- 봇: `entry.fund_min=45`(기존 DB 행은 `_fill_missing` 이 새 키만 채움). 점수는 상위 40 후보면 배치 펀더멘탈, 아니면 스냅샷 `fundamental_score`(DB 만) — 45 미만 제외 · 없으면 통과(거래대금 필터로 방어) · 같은 날 펀더멘털 높은 순. 기존 4개 봇 로직 · 근거 데이터는 그대로.
- 스크리너: 스냅샷 새 컬럼 `dc55_high` · `dc20_low` · `dc_close`(시작 때 inspect → ALTER). 봇 장 마감 배치(`upsert_technicals`)가 채우므로 **배포 후 첫 배치 전에는 55일 돌파 결과가 비어 있다**(기술 지표 워밍업 경로도 같은 `tech_fields` 라 함께 채워짐). 기준은 마지막 장 마감 종가(봇과 같음) — 장중 실시간가는 반영하지 않음.
- 종목 상세: `trend_long_plan.fund_score`·`fund_ok`, `_ANALYZE_VER` v15. 모바일 프리셋 9개는 2열 + 9번째 풀폭 가운데.
- 후속: 모바일 프리셋 2×5 높이 압축(버튼 34→30px · 간격 5px, 그리드 195→168px). 모바일에서 프리셋을 누르면 필터 패널이 접히고, [시장 | 필터 ▾] 아래 줄에 '적용 중 · 프리셋' 칩(누르면 다시 펼침).

### 5번째 봇 📈 중장기 추세(trend_long, 돈치안 55/20) · 종목 상세 '단기 스윙 | 중장기 추세' (2026-12-02)
- `bot_engine.DEFAULT_STRATEGIES` 에 `trend_long` 추가 → 시작 때 `seed_strategies` 가 DB 전략 행을, `bot_trader.ensure_accounts` 가 1억 원 봇 계좌를 만든다.
  기존 4개 봇 파라미터 · 경로 · 근거 데이터 불변(테스트로 고정). 새 상태 `LOW20_EXIT` 를 FINAL 목록 · 알림 · 화면 배지에 추가.
- 진입 시장 필터는 `bot_engine.index_above_ma20`(D["index_trend"] = `app._index_trend`, 홈 시황 · 벤치마크 캐시 · 시장 폭 지수 종가). 자료가 없으면 신규 진입 0.
  실행 기록 `bot_run` 에 `trend_long.index_above_ma20`.
- 펀더멘탈 상위 40(`max_fund_candidates`)은 기존 봇 후보만으로 뽑아 순서 · 대상이 예전과 같다. 이 봇만 해당하는 종목은 `trend_only` 로 따로 — 펀더멘탈(외부 호출) 없이 실적 블랙아웃만.
- `/ai-bots`: 카드 5열(`.ab-cards.n5`, ≤1099px 2열 + 마지막 풀폭), 차트 5번째 선(색 `#0891b2`), 보유 표 '20일 저점까지'(`to_low20_pct` · `low20`), 규칙 · 실행 로그.
- 종목 상세: `analysis/indicators.donchian`, `ai_analysis.trend_long_plan`(+ `apply_live_price` 재계산 · `/api/analyze` 가 지수 필터), 카드 토글 · 3칸 · 배너, 차트 `S.ind.donchian`.
  화면 가격 표기는 기존 카드와 같은 `fmt`(달러는 숫자만).
- 테스트 `tests/test_bot_trend_long.py`. 캐시: main.js v126 · chart.js v6 · ai_bots.js v30 · style.css v152 · SW sa-v123.

### 균형형 스윙 20일선 추세 청산 · 종목 상세 '20일선 추세 보유 기준' (2026-12-02)
- `bot_engine` 균형형 `params.exit` 에 `mode: "ma20"`, `ma20_stop_pct: 5`, `ma20_max_days: 60` 추가(seed `_fill_missing` 로 기존 DB 행에도 자동 추가 — 기존 값은 안 바꿈).
  `_bar_exit`: ma20 모드면 손절만(익절 · 트레일링 없음). `_advance_active`: 진입 당일 제외 종가 < MA20 → `MA20_EXIT`(그날 종가, 사유 '20일선 이탈 청산 (종가 … < MA20 …)'),
  기간 청산 60거래일. `plan_levels` 균형형 신규 손절 = 진입가 -5% (예전 6~7% ATR). 목표가는 진입 손익비 필터(rr_min 2.0)용으로만 계속 계산.
- **기존 보유 중인 균형형 포지션**: 저장된 손절가(6~7%)를 그대로 두고 익절 · 트레일링만 꺼진다(배포 직후 즉시 손절이 나지 않게). 다음 장 마감 배치부터 20일선 판정.
- 기준선 정량: `MA20_EXIT_KEYS` 를 seed · `load_strategies` 두 곳에서 제거 → 청산 규칙 그대로. 공격형 · 안정형 파라미터 미변경.
- `MA20_EXIT` 를 `FINAL_STATUSES` · `bot_trader.FINAL`(봇 계좌 매도) · `bot_report.FINAL` · 알림 · `/ai-bots` 배지('20일선 이탈', 손익으로 색) · 홈 봇 카드에 추가.
- 종목 상세: `analysis.ma20_guide`(`ai_analysis.ma20_guide`, indicators MA20, `/api/analyze` 가 실시간가로 재계산) → `#trendGuide` 1줄(R:R 요약 바 아래).
- 테스트 `tests/test_balanced_ma20_exit.py`. 캐시: main.js v125 · ai_bots.js v29 · style.css v151 · SW sa-v122.

### 주도 섹터 Top 2 · 강세장 Risk-Off 완화 — AI 봇 · 종목 상세 공통 (2026-12-02)
- 새 모듈 `market/market_regime.py`(순수 계산 + DB/캐시 래퍼, 새 스레드 · 외부 호출 0). 스크리너 스냅샷 `ret5` · `ret20` 컬럼 추가(시작 때 inspect → 없으면 ALTER,
  PostgreSQL `DOUBLE PRECISION` · SQLite `FLOAT`), 값은 AI 봇 장 마감 배치 `on_features` 가 이미 받은 일봉으로 채운다 → **배포 직후 첫 배치 전까지는 '당일' 기준**.
- 홈 시황 `yf.download` 를 같은 1회 요청에서 `period=5d → 2mo` 로 늘려 지수별 `trend`(close · ma20 · ret5, 한국 지수는 네이버 현재가로 오늘 값 보정) 저장.
  `_index_trend`: 홈 시황 캐시(24시간) → 벤치마크 캐시 → `market_breadth_daily.index_close`. `_cached_vix`: 홈 시황 캐시. 셋 다 없으면 완화 없음(엄격).
- 봇(`bot_engine.run_market`): 스냅샷 갱신 직후 주도 섹터 재계산 · 배치 VIX 로 bull 판정 → `macro.bull_override`. AI 봇만 +6 · 눌림목(균형 · 안정) · 프롬프트 줄.
  `macro_adjust` 는 `params.macro.bull_override`(seed `_fill_missing` 로 기존 DB 전략에 자동 추가) 값으로 덮어씀. 현금 버퍼는 `bot_trader.regime_for` → `bot_risk.cash_buffer(bull=True)` 방어 단계만 -10%p.
  장중 돌파(`bot_intraday`)도 캐시 macro 에 bull 반영. `bot_run` 에 `leading` · `bull_override` · `leading_hits`, `/ai-bots` 최근 실행 줄 '지수 강세 완화' · '주도 …', 규칙 '주도 섹터' 줄.
- 종목 상세: `stock.leading_sector`(헤더 `#leadBadge`), `analysis.bull_override`, 매크로 칸 '경계 · 지수 강세'(노랑 `sb-macro-relief`) · 음수 감점 절반(`halve_negative`: -3→-2 · -5→-3),
  daily_insight 프롬프트 '[시장 흐름 — 보조 근거] 현재 시장 주도 섹터 N위(…) 소속'.
- 2026-12-02 로컬: KOSPI 20일선 위 · 5일 +7.3%, S&P 500 20일선 위 · 5일 +2.3%, VIX 19.3 → 양 시장 완화 ON(매크로 -3 → -2). 로컬 스냅샷은 ret20 이 없어 주도 섹터가 '당일' 기준이었다.
- 테스트 `tests/test_leading_sector_and_bull_override.py`. 캐시: main.js v124 · ai_bots.js v28 · style.css v150 · SW sa-v121.

### /ai-bots '신호 사후 검증' 갭 과열 보류 토글 (2026-12-02)
- 정렬(`최신순`) 옆 `보류 포함 (N)` 토글(`#abGapToggle`, N = 그 봇의 `SKIPPED_GAP` 전체 건수, 0건이면 없음). 기본 OFF = 보류 제외,
  탭 숫자도 보이는 기준(OFF 실제 건수 · ON 전체, 툴팁에 보류 N건 제외/포함). 토글 상태는 봇을 바꿔도 유지(페이지 안 변수, 저장 안 함).
- API `/api/ai-bots/<key>`: 목록을 실제 신호 최근 100건 + 보류 최근 100건으로 따로 뽑아 합침(예전엔 합쳐서 100건이라 보류가 많으면 실제 신호가 밀려남),
  `signals_gap_total` 추가, `signals_total` 은 보류 포함 전체 그대로. 매수 기준 · Phase 4 갭 회피 통계는 손대지 않음.
- 테스트 `tests/test_ai_bots_gap_filter.py`(로컬 DB 'ZZT' 행 넣고 지움). 캐시: ai_bots.js v27, style.css v149, SW sa-v120.

### 종합 판정 '매수' + 손익비 부족 avoid → 노란 '눌림목 대기' 배너 (2026-12-02)
- `ai_analysis.avoid_kind(rec, rr_avoid, trend_score, verdict)` → 응답 `avoid_kind`: 종합 판정 매수·강한 매수 + 추세 ≥ 30 + R:R < 1.5 avoid 면
  `pullback`(노란 '눌림목 대기 (손익비 부족)', 보조 '… 여유 부족, 눌림목 대기 권장'), 그 밖의 avoid 는 `avoid`(빨간 '진입 비추천' 그대로).
  예전 캐시 응답은 main.js 가 같은 조건으로 계산. 모의 매수 버튼 · 진입가 회색 처리는 avoid 그대로.
  2026-12-02 로컬: 005930.KS 매수 · R:R 1.25(BB 상단) · 추세 40 → 눌림목 대기, NVDA 중립/관망 · 추세 0 → 진입 비추천.
  캐시: main.js v123, style.css v148(배너 문구 `word-break: keep-all`), SW sa-v119. 같은 날 PR #129: `/ai-bots` 진입 근거 모달 AI 미평가 문구 구분(ai_bots.js v26).

### 종목 상세 '종합 분석 판단' 카드 · 점수 일관성 5건 (2026-12-01)
- **카드 기준 통일**: 진입 추천가가 있으면 목표 % · 손절 % · 손절 거리 · R:R 모두 진입 추천가 기준(메타 줄 '진입 추천가 기준').
  진입 추천가 아래 `#entryDist` '현재가 대비 -X.X%'(360px 은 두 줄). 진입가가 없으면(관망) 손절 % 는 현재가 기준.
- **풀백 배너 (0.0%) 버그**: main.js 가 없는 `stock.price` 를 읽어 diff 가 늘 0 이었다. 서버 `diff_pct = (현재가 − 진입) / 현재가 × 100` 을 그대로 쓴다.
  app 의 `/api/analyze` 가 `apply_live_price(ai_result, current_price)` 로 화면 상단 실시간가 기준으로 `diff_pct` · `entry_confidence` · `ref_price` 를 다시 계산
  (진입 · 목표 · 손절 · R:R 은 분석 종가 기준 그대로).
- **목표가 = 실제 저항선**: `resistance_levels`(20·60일 고점 · 52주 고점 · BB 상단 · `targetMeanPrice`) 중 현재가 + 0.5 ATR 이상에서 가장 가까운 것
  (`pick_target`). 모두 그 아래(신고가 구간)면 현재가 + ATR×4(강세) / ×3(중립). 응답 `target_basis`.
  손익비는 `rr_ratio` 한 식 — `risk_reward_ratio` = `price_plan.rr_entry`. **R:R < 1.5 → avoid(`rr_avoid`) 가 이제 실제로 걸린다**
  (예전 목표는 손절폭×3 · 4ATR 고정이라 R:R 이 늘 3 · 2 였음). 2026-12-01 로컬 확인: GOOGL 1.01 · AVGO 0.77 · 000660 1.04 → avoid, AAPL 1.52 → strong.
- **점수 대칭**: RSI ≥ 70 · BB 상단 돌파(강한 상승 아님) −5 → −10 (과매도 +10 과 대칭). 강한 상승 중 BB 상단 돌파는 BB 축 50(예전 위치 점수 75).
  MACD 교차 감쇠 `macd_cross_age`: 당일 ±15 → 1일 ±11 → 2일 ±8 → 이후 ±5.
- **모멘텀 이중 반영 제거**: `combine_scores` 의 펀더멘털 = Quality·Value·Growth 평균(`fund_qvg_score`). 4팩터 화면 · overall 은 그대로.
  FCF Yield 점수 `_yield_band`: 0 이하 15(다른 배수 적자와 동일) · 0~1% 20 · … 단조 증가(예전엔 0~1% 가 10 으로 적자보다 낮았다).
- 봇 · 스크리너는 `analyze_signals` · `combine_scores` 를 쓰지 않아 영향 없음. 테스트 `tests/test_scoring_consistency.py`.
  캐시: main.js v122, style.css v147, SW sa-v117.

### AI 봇 Phase 4: AI ROI 실증 · 주간 손절 오답노트 + 미국 장중 뉴스 원문 (2026-12-01)
- 새 모듈 `bots/bot_report.py` (AI 호출 0 · 새 스레드 없음 · 외부 호출 0). 집계 범위 훅 `D["scope"]` 는 테스트 전용(운영 미설정 = 전체).
- **AI ROI 실증 (ai_cache `bot_roi_snapshot`)**: `bot_engine.run_market` 끝(실행 기록 저장 직후) `D["roi_batch"]` → `bot_report.on_batch(market, data)`.
  ① 최근 60일 `ai_stock_assessments` 중 승인(pass · 치명적 악재 없음)/기각(reject 또는 치명적 악재)의 평가 당시 종가(payload facts 종가) 대비
  5 · 20거래일 뒤 종가 → 표본 `bot_roi_samples`(120일) — 평균 · 5일 승률 · 격차 %p, 각 5건 미만이면 '표본 수집 중 (N건)'.
  ② 최근 120일 청산 신호 국면(배치 실행 기록 macro.regime · 장중은 evidence macro)별 AI 봇 3종 평균 − 기준선 정량 평균, 국면별 양쪽 3건 이상.
  ③ `SKIPPED_GAP` 의 보류 가격(새로 `_try_fill`/장중이 evidence `gap_open` 저장, 옛 행은 사유 문구 '→ 시가 N') 대비 5거래일 뒤 종가, 아직이면
  스크리너 스냅샷 최근 가격(표시 '최근 종가'), 손실 회피 = 이후 수익률 < 0, 3건 이상.
  `/api/ai-bots/overview` 의 `roi` 는 저장된 스냅샷 그대로(비면 1회 계산 · 저장). 시장 배치마다 갱신(하루 최대 2번: 한국 · 미국).
- **주간 손절 오답노트 (`bot_weekly_postmortem`)**: 스케줄러 루프 `D["weekly_tick"]` — 토요일 09:00 KST 이후 ISO 주차(예 `2026-W49`) 처음 1번.
  `bot_pm_done:{주차}` 를 먼저 저장(재시작해도 중복 없음) + 프로세스 메모. 최근 30일 청산을 (봇 × 진입 태그[추세 돌파·과매도 반등·모멘텀 돌파·
  가치 반등·⚡ 장중 돌파] × 손익비 구간[2 미만 · 2~3 · 3 이상]) 으로 묶어 손실 있는 패턴 중 승률 하위 3(표본 2건 이상 먼저).
  소유자 `_owner_user_ids`(TOSS_OWNER_USER_IDS · TOSS_OWNER_EMAIL)에게 `notifier.notify_user(kind='bot_weekly')` 1회 — 청산 0건이면 생략.
  `run_weekly(force=True)` 는 재생성만(알림 다시 안 보냄). overview `weekly_postmortem`.
- 화면: `AI 검증 효과` 아래 `#abRoi`(카드 3장, 1024px 이상 3열 · 이하 1열) · `#abPm`(주차 · 30일 요약 · 취약 패턴 Top 3 · 없을 때 안내).
- **미국 장중 뉴스 원문**: `bot_intraday.fetch_news` 기본 4초(`BOT_INTRADAY_NEWS_TIMEOUT`), 미국은 `us_headlines_raw` — `app.fetch_news`(yfinance) 의
  `title_orig` 영문 원문만(번역 경로 없음, `D["fetch_news_raw"]` 로 바꿀 수 있음). 참고: 지금 `fetch_news` 자체도 번역하지 않음.
- 테스트 `tests/test_bot_phase4.py` 37건. 캐시: ai_bots.js v25, style.css v146, SW sa-v116.

### AI 봇 Phase 3: 공격형 모멘텀 × ⚡ 장중 돌파 50% 분할 진입 (2026-12-01)
- 새 모듈 `bots/bot_intraday.py`. 스케줄러 장중 5분 체크(`intraday_check` → 모의 자동 청산 → 종목 알림) **맨 끝**에서 `bot_intraday.run(market)`,
  예외는 모듈 안에서 모두 삼키고 요약만 돌려줌(바깥에도 try/except 한 번 더). 새 스레드 · 새 외부 시세 호출 없음.
- 공격형 모멘텀만: 다른 3개 봇 신호 · 계좌 · 규칙 변화 없음 (bot_trader 50% 비중은 `entry_source='intraday_breakout'` 신호에만).
- 시간 가드 `window_ok`: 한국 09:10~15:10 KST(늦은 개장일은 개장+10분 · 마감-20분으로 줄임), 미국 `market_hours.session_window` 개장+10분 ~ 마감-20분(조기폐장 12:40).
- 후보 `candidates`: `trend_setups` DB 에서 이번 세션 실시간값(live_at ≥ computed_at)이 있고 현재가 > pivot, 점수순 최대 12개.
- 방어선(순서): 당일 중복(대기·보유 · 24시간 안 신호 · 오늘 체결 · 최근 4일 체결 전 기각) → 거래대금(전일 종가 × avg_volume20 ≥ 30억 / $5M)
  → 실적 블랙아웃 D-3~D+1(스냅샷 + earnings 캐시) → 매크로(홈 시황 캐시 `macro_cached`, 점수 ≤ -5 전부 보류 · Risk-Off 신뢰도 85)
  → 최대 보유 6 · 하루 신규 3(배치와 같은 한도) → `plan_levels`(장중엔 ATR 없음 → % 손절 -4%, 목표 +8~12%) → 갭 가드(전일 종가 · 국내 KRX 캐시
  기준 6% 또는 기대수익 35% → `SKIPPED_GAP` 신호 기록, AI 호출 없음) → AI → 신뢰도 0.6×AI + 0.4×셋업 점수 ≥ 75(Risk-Off 85) · 단기 호재 필수.
- AI: 최근 3일(오늘 포함) `ai_stock_assessments` 가 있으면 재사용(호출 0). 없을 때만 신규 — 장중 카운터 ai_cache `bot_ai_intraday:{KST 날짜}`
  하루 `BOT_INTRADAY_AI_CAP`(기본 10) + 전체 `AI_DAILY_BUDGET`(60) 둘 다 남아야 함. 신규 평가에도 Phase 2 최근 14일 공시·내부자 주입. 뉴스 헤드라인은 아래 Phase 3 보강 참고.
- **Phase 3 보강 (뉴스)**: 신규 AI 호출 직전에만 `bot_intraday.fetch_news` 가 기존 `bot_engine._news_for`(한국 네이버 · 미국 yfinance)를
  최대 `BOT_INTRADAY_NEWS_TIMEOUT`(기본 2.5초) 기다려 헤드라인 최대 5건을 배치와 같은 [최근 뉴스] 형식으로 넣음. 시간 초과 · 오류 · 빈 결과면 []
  → 공시·내부자 요약만으로 평가. 1회용 작업 스레드(앱 컨텍스트 안)에서 부르고 늦어도 기다리지 않음(`shutdown(wait=False)`, 상주 스레드 아님).
  3일 안 평가 재사용 · 장중 캡 도달 · 전체 예산 소진이면 뉴스도 조회하지 않음. 테스트 `tests/test_bot_phase3_news.py` 11건.
- 진입: 신호 `ACTIVE` · 현재가 체결 · `reason '⚡ 장중 돌파 · …'` · `evidence_json {entry_source, size_mult 0.5, pivot, prev_close, gap, ai_reused}`
  → `_sync_accounts` → `bot_trader` 가 `max_weight × 0.5` 로 매수 + Phase 1 섹터 30% · 현금 버퍼.
- 청산: 진입일 봉은 진입 전 고가·저가를 모르므로 장중 체크 · 일봉 추적 모두 현재가/종가로만 판정(진입 전 저가로 가짜 손절 방지). 다음 날부터는 기존과 같음.
- 화면: `_bot_summary` 공격형에만 `intraday`(장중 줄), 진행 방식 '⚡ 장중 돌파 (공격형만)', 신호·포지션 dict `entry_source` → `⚡ 장중 돌파` 배지(`.ab-ib`).
- 테스트 `tests/test_bot_phase3.py` 38건. 캐시: ai_bots.js v24, style.css v145, SW sa-v115.

### AI 봇 Phase 2: 공시·내부자 프롬프트 · 실적 블랙아웃 · /ai-bots 규칙 문구 (2026-12-01)
- **공시·내부자 → AI 프롬프트** (외부 호출 0): `disclosures.recent_for_prompt(t, 14일, 최대 4건)` 가 `disclosure_events` 에서
  `MM/DD [긍정|주의] 분류: 요약` 줄을 만들고(8-K 기타 제외), `bot_engine.get_or_create_assessment(..., disclosures=)` 가 있을 때만
  `[최근 14일 공시·내부자 — 보조 컨텍스트]` 섹션 + '수주·자사주·내부자 매수 긍정 / 유상증자·내부자 대량 매도 감점 참고'. 없으면 섹션 생략.
  공시 조회는 AI 평가하는 종목만, 넣은 줄은 평가 payload 에 보관. 기준선 정량(AI 없음)은 변화 없음.
- **실적 블랙아웃 D-3 ~ D+1**: `screener_snapshots.next_earnings_date`(VARCHAR(10), 시작 때 없으면 추가) 를 펀더멘탈 7일 순환이 1종목 갱신할 때
  `earnings.get_earnings` 로 함께 저장(새 스레드 없음 · 실패·ETF NULL · 새 값이 없으면 어제 이후 기존 값 유지).
  배치: 스냅샷(DB) → 펀더멘탈 실적일 → `earnings.peek`(캐시, 예정일 + 직전 발표일=D+1) 중 하나라도 창 안이면 신규 보류
  `실적 블랙아웃 D-2`/`D-DAY`/`D+1`, 블랙아웃 종목은 **AI 평가도 하지 않음**(예산 절약), 로그 `실적 블랙아웃 후보 N종목 (D-2 x …)`,
  요약 `earnings_blackout`. 대조군 정책 그대로: 기준선 정량은 미국 종목만 적용(한국 실적일 미적용).
- **/ai-bots 문구**: `진행 방식` 에 거래대금 · 갭 가드 · 실적 블랙아웃 · 포트폴리오 리스크 · AI 맥락 5줄. `_bot_summary` 에 `guard`(갭 상한 · 실적 · 섹터 · 현금 버퍼)
  · `data`(AI 맥락 / 대조군 미적용 항목) 추가 → 실행 로그 그리드 · 상세 `전략 규칙` 에 '방어' · 'AI 맥락' 줄. PC 에서 규칙을 펼치면
  상세 패널이 내용 높이만큼 늘어 '성적' 줄이 잘리지 않음(`:has(> #abRules:not([hidden]))`).
- 테스트 `tests/test_bot_phase2.py` 34건(경계값 · 외부 호출 0 소켓 차단 확인 · 스냅샷 저장/조회 · 배치 통합 · 대조군). 기존 '실적 발표 D-N 임박 보류' 문구가
  '실적 블랙아웃 D-N' 으로 바뀜. 캐시: ai_bots.js v23, style.css v144, SW sa-v114.

### AI 봇 Phase 1: 시가 갭 가드 · 최소 거래대금 · 포트폴리오 리스크 (2026-12-01)
- 새 모듈 `bots/bot_risk.py`(순수 계산 · 네트워크/스레드 없음). 파라미터는 `DEFAULT_STRATEGIES` 에 추가 → 시작 때 `seed_strategies` 가 DB 의
  기존 전략 행에 **없는 키만** 채움(로컬 확인: 4개 전략 모두 추가, 기존 `max_positions` 6/10/10/10 그대로).
- **시가 갭 가드** (`bot_engine._try_fill` — 장중 5분 체결 · 장 마감 일봉 추적 체결 공통): 손절가 이하 시가(CANCELLED) 판정 다음,
  손익비 판정 전에 `gap = (시가 − 기준가)/기준가` 가 `entry_guard.max_gap_pct`(안정 0.03 · 균형 0.04 · 공격 0.06 · 기준선 0.04) 초과
  또는 기대수익 `(목표 − 기준)/기준` > 0 이고 `gap > 기대수익 × 0.35` 면 `ai_signals.status = SKIPPED_GAP`(매수 없음, fill_price NULL),
  `status_reason` 에 갭률 · 기준가 출처, 로그 `[BOT] [intraday] 매수 기각 …`. 기준가 = 신호 종가(`price_at_signal`), 장중 국내는
  `krx_ref.cached_prev_today`(오늘 받은 캐시만, 신호 종가와 ±30% 안일 때). 기준가가 없으면 가드는 건너뜀.
  - `SKIPPED_GAP` 참조 반영: `bot_engine.UNFILLED_STATUSES`(취소 알림 대상), notifier 라벨 '시가 갭 과열로 매수 보류'(signal_cancel),
    `/api/ai-bots/overview` `signals.skipped_gap`, ai_bots.js 배지 '갭 과열 보류', 종목 상세 봇 카드. FINAL 이 아니라 승률·손익비·MDD 집계에 안 들어감.
- **최소 거래대금** (`run_market` 정량 1차 직전, 이미 받은 1년 일봉 재사용): 최근 20거래일(부족하면 있는 구간) 평균 종가×거래량,
  결측·0 제외, 값이 없으면 제외. 국내 30억 원 · 미국 $5M(`BOT_MIN_TURNOVER_KR` / `BOT_MIN_TURNOVER_US`). 요약 `liquidity_excluded` + 로그.
- **포트폴리오 리스크** (`bot_trader._sync` 매수 직전, 순서): ① `risk.max_positions`(없을 때만 공격 8 · 균형 10 · 안정 12 · 기준선 10)
  ② 섹터 `(같은 섹터 평가액 + 신규 매수액)/총자산 > risk.max_sector_weight 0.30` 차단 — `data/sector_universe.json` 1회 캐시, 매핑 없음 · '지주·기타'는 통과
  ③ 국면: 시장 폭(`market_breadth.trend`, DB) `weak`(약세 동조)=위험, `weakening`·`bearish_divergence`=방어 + 홈 시황 매크로 캐시
  (`_MARKET_OVERVIEW_CACHE`, 네트워크 없음) Risk-Off=방어 · 점수 ≤ -5=위험, 둘 중 높은 단계. 매수 후 현금 비중 < 버퍼면 차단
  (`macro.cash_buffer`: 공격 20% · 균형 30% · 안정 40%, 위험 50%. 기준선 정량은 대조군이라 제외). 자료 없음 · 실패 → 정상(통과).
  위반 시 기존 관례대로 `bot_positions` SKIPPED + `skip_reason '[리스크] …'`(신호 성과 추적은 그대로), 로그 `[BOTACC] 리스크 가드 매수 보류`.
- 테스트: `tests/test_bot_phase1.py` 51건(순수 + 로컬 DB 통합: 장중 갭 기각 · KRX 기준가 체결 · 계좌 동기화 섹터/버퍼 차단 · 대시보드 API).
  `tests/` 4개 파일 모두 pytest 로도 실행 가능(`python -m pytest tests/`). 화면 변경은 배지 문구뿐 — 정적 캐시 버전도 올림.

### 공시·수주 레이더 검색 · 내 종목만 (PR #122)
- API `/api/disclosures`: `q`(최대 50자) → `disclosures.query(q=…)` 가 **보관 중인 30일 전체**에서 티커·종목명(`name`)·제목·요약을
  `ilike`(PostgreSQL ILIKE · SQLite lower() LIKE)로 찾음. `%`·`_`·`\` 는 이스케이프(글자 그대로). market·category(별칭 `cat`)와 AND, 최신순.
  `mine=1` → 로그인 사용자의 `notifier._user_tickers`(보유 실제·모의 + 관심종목)만, 비로그인은 무시. 응답에 `q`·`mine`·`can_mine`·`mine_count`.
- 화면: `#dsQ` 검색창(250ms 디바운스 · Enter 즉시 · ✕/Esc 지우기) + `#dsMine` '★ 내 종목만'(서버 `can_mine` 일 때만 보임),
  URL `?tab=disclosures&q=&mine=1` 동기화(새로고침 유지), 0건이면 "'검색어' 관련 최근 공시가 없어요" + 검색 초기화.
  모바일은 필터를 접어도 검색 줄은 항상 보임. 테스트 `tests/test_disclosure_search.py`(25건). 캐시: screener.js v15, style.css v143, SW sa-v112.

### 내부자 매도(한·미) · 한국 내부자 매수 기준 · 14일 백필 (PR #121)
- **분류 `analysis/insider.py`** (네트워크 없음, 레이더·종목 상세 공용)
  - 한국 elestock 1행: 증감 주수 + → `insider_buy`, − → `insider_sell`. 추정 금액(|증감| × 섹터맵 현재가) **1억 원 이상** 또는
    지분율 증감 **|0.05%p| 이상**만 (현재가를 모르면 지분율만). 예전 매수 기준(3,000만 원 · 100주)은 이것으로 바뀜.
  - 미국 Form 4 매도('S' · 처분 'D'): 신고 합계 **$1M 이상** · 거래 후 보유 대비 **10% 이상 처분** · **14일 안 서로 다른 내부자 2명 이상 매도**
    중 하나면 `insider_sell`(소액 매도도 `SellLog` 이력에는 넣어 집중 매도 판정, ai_cache `insider_sell_log` 31일). 세금 원천(F)·옵션 행사(M) 제외.
    같은 신고에 매수·매도가 함께면 매도는 `SEC:{acc}:S`.
- **백필 푸시 금지**: `disclosure_events.is_backfill`(시작 때 ALTER 로 추가, 기존 행 NULL). 백필 저장은 `save_events(..., is_backfill=True)`,
  `disclosures._notify` · `notifier.dispatch_disclosures` · `stock_alerts.check_events` 세 곳 모두 이 행을 건너뜀
  (맞춤 알림은 `created_at` 2일 기준이라 표시 없이는 백필 행도 '신규'로 보였음).
- **14일 백필**: 첫 tick 에 최근 14일 `insider_sell` 0건이면 KR=지분공시(D)만 · US=Form 4 만(`kinds=("f4",)`, 회사당 8건 · 전체 2,000건)
  14일 소급 → 끝나면 ai_cache `disc_sell_backfill_{KR|US}`(30일) 표시로 재시작해도 다시 안 돎. 회사 사이 0.1초, SEC 0.2초 간격, elestock 은 기존 corp_code 캐시.
- **알림**: 맞춤 알림 `rule_type='insider_sell'`(🔴 내부자 매도), 레이더 알림 라벨 'DART/SEC 내부자 매도'. 중복은 기존 `disc:{external_id}`.
- **화면**: 레이더 필터 '내부자 매도'(적색 `ds-cat-warn`, 배지 '내부자 매도 · 주의'), 종목 상세 투자 판단 탭 `#fjInsider` '최근 내부자 거래'
  (`/api/stock/<t>/insider`: 한국 elestock — 이 환경은 DART 키가 없어 실데이터 미확인, 미국 yfinance + 레이더 SEC 매도 ±4일 병합, 자료 없으면 숨김).
- 테스트: `tests/test_insider_sell.py` (41건, 로컬 DB 에 ZZT 시험 행을 만들고 지움). 캐시: main.js v120, screener.js v14, style.css v142, SW sa-v111.

### AI 봇 배치: 매크로 국면 강제 갱신 (PR #120)
- 문제: 장 마감 배치(한국 15:45 · 미국 16:30 ET = 겨울 06:30 KST)가 최대 6시간 묵은 선행지표 캐시로 국면을 판정해 진입이 잘못 보류될 수 있었음.
- `analysis/macro.py`: `leading_force_refresh()` / `leading_snapshot(force_refresh=True)` — 6시간 캐시 무시하고 즉시 1회 동기 갱신,
  성공하면 캐시 갱신(6시간). 실패하면 예외 없이 **기존 캐시** 반환(만료 시각도 유지), `_LEAD_FORCE` 에 마지막 결과. 평소 홈 조회는 그대로.
- `app.py`: `bot_macro_context(market, force_refresh=True)` = 선행지표 강제 갱신 → `get_macro_snapshot(force_refresh=True)`
  (`_market_overview_payload(force_refresh=True)` 로 VIX·10년물·금·달러 새로 받아 홈 시황 캐시도 갱신. VIX+거시 1개 이상 받았을 때만 캐시 덮어씀,
  아니면 기존 캐시로 폴백). 시장 폭은 캐시 없이 DB 를 매번 읽어 항상 최신. 결과에 `refresh` {forced, macro, leading, note}.
- `bot_engine.run_market(..., fresh_macro=True)`: 배치 시작 때 `macro_ctx(market, force_refresh=True)` 1회, 로그 1줄
  `US 매크로 국면 경계(risk_off) · 시황 최신 11-30 06:31 KST · 선행지표 폴백(기존 캐시 11-30 00:10 KST)`, 배치 요약 `macro.refresh` 에도 저장.
- 테스트: `tests/test_macro_force_refresh.py` (저장소 첫 테스트 파일, 네트워크 없음, `python tests/test_macro_force_refresh.py`).


- 운영 `/api/debug/ai` 진단 결과 KRX 응답: "자동화 수단을 통한 비정상 대량 조회가 감지되어 해당 IP의 접속이 일시적으로 제한되었습니다".
  15분마다 재시도하면 차단이 연장될 수 있어:
  - `is_block_message()`: '이용 제한' · '자동화 수단' · '비정상 대량' · '접속이 (일시적으로) 제한' 감지 → `KRXBlocked` 예외로 같은 배치의 나머지 요청도 보내지 않음
  - `BLOCK_BACKOFF = 8시간`: 그동안 일괄·종목별·서버 시작 미리 받기 등 **모든 KRX 호출 중단**(`_rows` 맨 앞에서 확인), 마지막 성공 자료가 있으면 그대로 표시,
    종목 상세는 에프앤가이드 대차잔고(참고), 스크리너 배치는 아무것도 안 부름. 차단 시각은 ai_cache `kr_short_block` 에 저장 → 재시작해도 유지.
  - 정상 캐시 TTL 6시간 → **12시간**. 일반 실패(차단 문구 없는 HTML·HTTP 오류)는 기존처럼 15분.
  - `/api/debug/ai` `kr_short` 에 `blocked_until` · `block_reason`.

### 국내 공매도: 차단 진단 보강 + 에프앤가이드 예비 (PR #115)
- 운영 `/api/debug/ai` → `kr_short.bulk_count 0`, `last_error "JSON 아님(<html><head>)"` — KRX 가 운영 IP 에 JSON 대신 HTML(차단·점검 페이지)을 준다.
  원인 문구를 보려고 `describe_response()`: `HTTP 코드 · title=… · body=(스크립트·스타일·태그 제거 앞 200자)` 를 last_error 에 기록.
  KRX 요청 헤더에 `Origin: https://data.krx.co.kr` · `Accept-Language` 추가 (Referer=srtLoader · 브라우저 UA 는 기존).
- 에프앤가이드: `comp.fnguide.com` 은 전부 `wcomp.fnguide.com` 으로 이동(구 SVD_*.asp 는 404). 새 Snapshot(`/CompanyInfo/Snapshot?cmp_cd=005930`, 비로그인)
  인라인 JSON 에 `snpBalanceChart`(대차잔고비중, 주간) · `snpShortChart`(차입공매도비중, 주간)가 있다.
  - **공매도 순보유잔고는 없다.** 대차잔고(빌린 주식 잔고)는 다른 지표 → `kind="lending"`, 화면 '대차잔고 (참고)' · 배지 '참고' · 공매도 단계 기준 미적용,
    AI 프롬프트에도 '공매도 순보유잔고 아님' 명시. 실측(11.23): 005930 대차 1.46%(KRX 공매도 잔고 0.08%), 247540 대차 12.25%(공매도 잔고 5.25%).
  - 차입공매도비중(주간)은 KRX 일별 거래 비중과 정의가 달라(247540 주간 35.9% vs KRX 8.3%) 쓰지 않음.
  - 사용: 종목 상세에서만 — KRX 일괄 자료가 없고 KRX 종목별도 실패했을 때. 정상 12시간 · 실패 10분, 리다이렉트 안 따라감(ETF 는 ETF 화면 302 → 숨김).
    스크리너 배치(`fallback=False`)는 절대 안 부름. 오류는 `fnguide_error` 로 따로(KRX `last_error` 를 덮지 않음).
- 이 클라우드 환경 허용 목록에 `wcomp.fnguide.com` 추가. 운영 서버는 허용 목록 개념 없음.
- 버전: main.js v116, sa-v107.

### 국내 공매도 잔고 운영 장애 수정 (PR #114)
- 증상: 운영에서 한국 종목 공매도 잔고 전부 미표시(삼성전자·에코프로비엠, 스크리너 한국 공매도 0종목).
- 클라우드 실호출(2026-11-30 월 13:42 KST): 005930·247540 모두 HTTP 200·정상 자료(기준 11.25), 날짜 범위(11.09~11.30) 계산도 정상 → 코드 로직 문제 아님.
  운영 서버만 실패 → 7단계 스크리너 배치가 한국 ~350종목을 종목별 2건씩(약 700건) 6시간마다 동시 3개로 KRX 에 보낸 것이
  서버 IP 차단·제한의 유력한 원인(운영 로그는 이 세션에서 확인 불가 — 배포 후 `/api/debug/ai` 의 `kr_short.last_error` 로 확인).
  실패 때 5분 음성 캐시가 종목별로 반복되며 차단이 풀릴 틈 없이 계속 두드리는 구조였다.
- 수정 (`analysis/kr_short.py`)
  - 1순위 전종목 일괄: `MDCSTAT30501_OUT`(searchType=1 · mktTpCd 1/2 · trdDd → 코스피 935 · 코스닥 1,837행)으로 기준일·직전 거래일·5거래일 전,
    `MDCSTAT30101_OUT`(mktId STK/KSQ)로 거래대금 비중 → 요청 약 9건으로 전 종목. 잔고 T+2 라 오늘에서 2거래일 앞부터 거꾸로 짚어 자료가 있는 날을 기준일로.
  - 정상 6시간 · 실패 15분 · 타임아웃 6초 · 브라우저 User-Agent. 갱신 실패 시 마지막 성공 자료 유지(빈 값으로 덮지 않음),
    성공 자료는 ai_cache `kr_short_bulk`(2일)로 저장해 재시작 직후 24시간 이내 자료로 바로 표시. 만료되면 기존 자료로 즉시 응답하고 갱신은 백그라운드.
  - 예비 종목별 조회는 일괄 자료가 아직 없을 때만, 한 번에 하나 · 1초 간격. 스크리너 배치는 `get_short(t, fallback=False)` 로 예비 금지.
  - KRX 는 당일 공매도 거래 자료를 밤 10시 이후 제공 — 그 전 오늘 행(0)은 버림('거래 비중 0.0%' 오표시 방지).
  - 서버 시작 45초 뒤 일괄 자료를 미리 받음(SCREENER_SCHEDULER=0 이면 안 함).
- 2순위 에프앤가이드: `comp.fnguide.com/SVO2/ASP/SVD_*.asp` 가 모두 `wcomp.fnguide.com/Error/NotFound` 로 이동(구 경로 폐기) → 연결하지 않음.
- 진단: `/api/debug/ai` 응답 `kr_short` = {bulk_count, as_of, trade_as_of, fetched_at, next_refresh_in_sec, last_error, last_error_at}.

### AI 봇 선행지표 연동 (8단계, PR #112)
- 대조군 보호: `bot_engine.CONTROL_KEYS = ("baseline_quant",)`. 기준선 정량은 매크로 조정·한국 실적일 필터 모두 미적용
  (시드 때 균형형 파라미터를 복사하면서 `macro` 키는 뺌). 미국 종목 실적일 필터는 예전처럼 4개 봇 공통.
- 한국 실적일: `fundamentals()` 가 한국 종목이면 `kr_earnings_date()` → `analysis.earnings.get_earnings`(6시간 캐시) 다음 발표일(KST).
  자료 없음·next_earnings 없음·실패는 None → 통과. 3일 이내면 사유 `실적 발표 D-N 임박 보류`.
- 매크로: `run_market()` 시작 때 `D["macro_ctx"](market)` 1회 (= `app.bot_macro_context`: 홈 시황 캐시의 국면 + 선행지표 6시간 캐시 + 시장 폭 표, 외부 호출 없음).
  조회 실패면 국면 연동 없이 기존 규칙. `macro_adjust(st, ctx)` 는 Risk-Off · AI 봇일 때만 복사본 파라미터를 상향 — 청산(손절·익절·트레일링)은 무관.
  - 공격형: 신뢰도 75→85, 국면 점수 ≤ -5 면 신규 보류 (params.macro.risk_off_conf_min / risk_off_block_score)
  - 균형형: 신뢰도 75→82, 펀더멘탈 65→75 (반등 경로 70→75)
  - 안정형: 기준 그대로 (VIX 30 보류 유지) + AI 검증에 경계 국면 반영
  - AI 평가 프롬프트에 `[시장 국면 — 보조 컨텍스트]` 1줄 (국면 자료 없으면 생략). 평가는 종목·날짜당 1회 공유.
- 실행 요약(`bot_run`)에 `macro`·`macro_adjust`·`holds`{earnings, macro}. 거절 사유에 `(Risk-Off 상향 75→85)` 등 — 평소 기준이면 통과했을 때만 국면 보류로 집계.
- `/ai-bots`: 진행 방식 문구(한국·미국 공통 실적일 필터, Risk-Off 강화), 봇별 규칙·상세 '전략 규칙'에 '국면' 줄, 최근 실행 줄에 '국면 Risk-Off · 실적 보류 N · 국면 보류 N'.
  개요 API `kr_earnings_filter: "active"`. 버전 ai_bots.js v21, style.css v137, sa-v105.
- 후속(PR #113): PC 상세 패널의 `.ab-detail > #abRules { max-height: 140px; overflow-y: auto }` 때문에 '국면' 줄이 길어 2줄이 되는 봇(공격형·안정형)은
  '성적' 줄 아래가 9~13px 잘렸다 → `max-height: none; overflow: visible` (내용 높이대로, 아래 탭 영역이 남은 높이를 씀) + 하단 여백 4px. style.css v138, sa-v106.

### 발굴 스크리너 선행지표 프리셋 3종 (7단계, PR #110)
- 원칙: 요청 중 외부 호출 0건. 새 표 `screener_signals`(create_all, 기존 `screener_snapshots` 는 ALTER 안 함)를 `/api/screener` 가 바깥 조인.
- `screening/screener_signals.py` 백그라운드(`screener-signals` 스레드, SCREENER_SCHEDULER=0 이면 꺼짐): 작업 9개씩 동시 3개, 3초 쉼, 할 일 없으면 10분.
  봇 `_RUN_LOCK` 중엔 대기. 갱신 주기 어닝 12h · 수급 3h · 국내 공매도 6h · 미국 공매도 72h. 실패도 갱신 시각을 남겨 같은 종목을 붙잡지 않음.
  우선순위: 처음 → 오래된 순, 같으면 시장별 시총 순위(원·달러 시총을 섞어 비교하면 한국이 전부 앞서서 번갈아 처리).
  로컬 실측: 약 3건/초 → 첫 채움(~2,100건) 약 11분.
- 프리셋 (기존 5개 순서 유지 + 3개)
  - 📈 연속 어닝 Beat: 연속 Beat ≥ 3 또는 (4분기 중 Beat ≥ 3 · 평균 서프라이즈 > 0). 정렬 연속 수 → 평균. 배지 N연속 Beat · 평균 · 실적 D-N(30일 이내).
  - 🤝 외인·기관 쌍끌이(한국 전용 — 서버가 market=KR 고정, 화면도 한국으로 바꾸고 빠져나오면 원래 시장으로): 5일 외인·기관 모두 순매수, 합산 금액 순. 배지 외인/기관 억 · 3일↑ 연속.
  - 🩳 공매도 스퀴즈/커버링: 미국 공매도 ≥ 5% 또는 청산 ≥ 3일 + (상승 또는 거래량 ≥ 1배) / 한국 잔고 ≥ 1% & 5일 감소 또는 잔고 ≥ 2%.
    정렬은 각 기준선의 배수(미국 ÷5, 한국 ÷1)로 한 줄.
- 화면: 결과 표에 '근거' 열(모바일 카드 전체 폭), 720px 이하 프리셋 한 줄 가로 스크롤(모바일은 기존처럼 '필터 ▾' 안), 선행지표 채움이 90% 미만이고
  0건이면 '모으는 중 (N/M종목)', 그 외 0건은 '조건에 맞는 종목 없음'. 상단 기준 문구에 '선행지표 수집 중 N/M'.
- 참고: yfinance 국내 종목 EPS 컨센서스는 예상치가 작아 평균 서프라이즈가 수백 %로 크게 나오는 종목이 있다(데이터 특성).
- 버전: screener.js v12, style.css v135, sa-v103.
- 후속(PR #111): 프리셋 가로 스크롤 제거 → PC `flex-wrap`(1920 한 줄 · 768~1024 두 줄), 767px 이하 2열 그리드 4행(라벨 말줄임 안전망, 340px 이하 글자 축소).
  모바일 '필터 ▾' 가 접혀 있으면 선택한 프리셋을 칩(`#scPresetChip`, 누르면 필터 펼침)으로 표시. 버전 screener.js v13, style.css v136, sa-v104.

### 거시 선행지표 3종 + 시장 폭 일별 스냅샷 (6단계, PR #108)
- `analysis/macro.py` 선행지표 (요청을 막지 않게 `leading_snapshot()` 이 캐시만 돌려주고, 만료면 백그라운드 스레드 1개로 갱신)
  - 장단기 금리차 FRED `T10Y2Y`: 역전(<0) · 주의(0~0.25) · 정상. 실패 시 yfinance `^TNX − 2YY=F`(2년물 수익률 선물) 근사.
  - 하이일드 스프레드 FRED `BAMLH0A0HYM2`: 안정(<3.5) · 보통 · 경계(≥4.5 또는 20영업일 +0.5%p↑). 실패 시 `HYG/LQD` 비율 20일 변화(≤−2% 경계, ≥+1% 안정).
  - 구리/금 `HG=F ÷ GC=F × 1000` 20거래일 변화 ±3% → 확장 · 중립 · 둔화.
  - `parse_fred_csv`: 헤더(DATE / observation_date) 무관, 결측 '.'·빈칸 건너뜀.
  - ⚠️ 이 클라우드 환경은 fred.stlouisfed.org 가 막혀 있어(허용 요청 거절됨) FRED 실호출을 확인하지 못했다. 파서는 형식 두 가지를 모두
    처리하게 짰고 단위 테스트로만 확인. 운영 서버에서 FRED 가 되는지는 홈 선행지표 출처 툴팁(ⓘ)으로 확인 — '근사'가 보이면 폴백 중.
    yfinance 근사 금리차는 2년물 '선물' 수익률이라 FRED 값과 수십 bp 다를 수 있다.
  - `macro_regime(..., leading=)`: 장단기 역전 −1 · 하이일드 경계 −2 / 안정 +1 · 구리/금 확장 +1 / 둔화 −1 을 기존 점수에 더함(±6 클램핑 그대로).
    종목 분석의 매크로 보정 점수에도 반영된다. 기존 키 유지 + `base_score`(선행지표 제외) · `leading_score` · `leading_indicators`.
  - 홈 시황 응답에 `regime`(risk_on/neutral/risk_off) · `leading_indicators`(상세) · `breadth` 추가 (8단계 AI 봇 재사용용).
- `market/market_breadth.py` + `market_breadth_daily` (새 표 → create_all, ALTER 없음). PostgreSQL·SQLite 모두 `INSERT … ON CONFLICT DO UPDATE`,
  index_close 는 COALESCE 로 기존 값 유지. 섹터맵 `refresh()` → `on_breadth` 훅. 홈 시황을 받을 때 오늘 줄의 지수 종가를 채움.
  판정: 5거래일 미만 '수집 중 (N/5일)', 이후 최근 20거래일 누적 순상승 ÷ 누적 종목 수(±2%)와 지수(±1%) 비교.
- 홈 '시장 현황' 매크로 줄 아래 '선행지표' 행(4열 → 900px 이하 2열): 값 · 20일 변화 · 상태 배지 · ⓘ 설명(누르면 펼침, 출처 포함). 시장 폭은 한국/미국 토글을 따른다.
- 버전: main.js v114, style.css v133, sa-v101.
- 후속(PR #109, 라이브 검증 반영):
  - 첫 접속 때 시장 폭 칸이 기본값 KR 로 먼저 그려지던 문제 → `_syncDashToggle()` 에서 선행지표 행을 다시 그려 활성 토글과 항상 일치.
  - FRED 요청: `&cosd=`(최근 90일) + 일반 브라우저 User-Agent + 타임아웃 6초 (`fred_url`, `FRED_TIMEOUT`). 실패 시 yfinance 폴백은 그대로.
    이 클라우드 환경은 FRED 가 막혀 있어 바뀐 요청도 실호출 확인은 못 함 — 운영 홈 ⓘ 출처가 'FRED …' 로 바뀌는지로 확인.
  - ⓘ 설명은 4칸 아래 공용 영역 하나(`#ldNote`)로 — 카드 높이가 늘지 않음, 같은 ⓘ 다시 누르거나 바깥을 누르면 닫힘, 1분 자동 갱신에도 열린 상태 유지.
  - 라벨·배지 짧게(`10Y-2Y`·`하이일드`·`구리/금`·`시장 폭 · 미국`, 시장 폭 배지 `고점 주의`·`바닥 신호` 등, 전체 문구는 설명에), 머리줄 한 줄 고정.
  - 출처 문구에서 '(FRED 실패)' 제거 → `HYG/LQD 비율 근사치 (yfinance)` · `미 10년물 − 2년물 선물 금리 근사치 (yfinance)`.
  - 버전: main.js v115, style.css v134, sa-v102.

### 내 보유·관심종목 맞춤 PWA 푸시 알림 (5단계, PR #106)
- 재활용: `webpush.send_to_user`(VAPID · 404/410 만료 구독 삭제), 헤더 종 `Notification`(kind `stock_alert`), 봇 스케줄러 5분 장중 체크·`_RUN_LOCK`,
  `notify.js` 푸시 구독 절차(`window.SAPush` 로 노출), 서비스워커 `notificationclick`(같은 URL 탭이 열려 있으면 그 탭 포커스 추가). AI 봇 알림 경로는 손대지 않음.
- 새 테이블(새로 만드는 표라 `db.create_all` 로 PostgreSQL·SQLite 모두 생성, ALTER 없음)
  - `stock_alert_rules`: user·ticker 유니크, target_price / stop_price / rsi_oversold / rsi_overbought / disclosure_enabled / enabled
  - `stock_alert_logs`: (user_id, dedup_key) 유니크 → 이력 행을 먼저 커밋하고 성공한 경우만 발송(동시 실행·재시작에도 1회)
- `services/stock_alerts.py`
  - 가격·RSI: `bot_engine` 장중 5분 블록에서 `paper_exit` 다음에 `D["stock_alerts"](market)` — 시장별 정규장에만, 규칙 없으면 쿼리 1번.
    시세는 `app._live_quotes`(토스 20초 공용 캐시 → 단건 경로, 모의투자 자동 청산과 공용으로 추출). RSI(14)는 켠 종목만 일봉 3개월 + 현재가, 30분 캐시.
  - 목표가·손절가: 1회 발송 후 그 조건을 NULL 로 자동 해제 (dedup 키에 가격·날짜). RSI: 같은 (사용자·종목·종류) 24시간 쿨다운.
  - 공시·내부자·실적(30분): `DisclosureEvent`(DART 수주·자사주·유상증자·임원 매수 / SEC Form 4·8-K) — 알림 규칙 종목도 `disclosures.targets()` 수집 대상에 추가.
    공시 레이더 알림을 이미 받는 사용자(보유·관심 + 설정 켬)는 건너뜀. 미국 내부자 매수는 `analysis.advanced.recent_insider_buys`(yfinance, 6시간 캐시),
    같은 종목 SEC Form 4 가 ±3일 안에 있으면 중복이라 건너뜀. 실적 D-1 은 `earnings.get_many`(6시간 캐시, 동시 4).
  - 한 사용자에게 한 번에 4건 이상이면 푸시는 요약 1건(`/?tab=alerts`), 인앱은 건별. 이력 90일 보관.
- ⚠️ 발견(미수정): yfinance 1.8 `insider_transactions` 의 'Transaction' 열이 비어 있고 내용은 'Text' 열에 있다.
  기존 `analysis/advanced._insider_activity` 는 'Transaction' 만 봐서 매수·매도가 항상 0건으로 나온다(분석 지표 `metrics["insider"]`). 새 `recent_insider_buys` 는 두 열을 함께 본다.
- 화면: 종목 상세 ☆ 옆 '🔔 알림 설정'(설정되면 '알림 켜짐'), 모달(목표·손절 % 미리보기·±5/10/20% 버튼·RSI·공시 토글·푸시 권한/iOS 홈 화면 안내, 600px 이하 바텀시트),
  홈 '내 알림' 탭(규칙 배지·on/off·수정·삭제·최근 20건·테스트 푸시), 보유 종목 행·관심종목 행 🔔 원클릭.
- 버전: main.js v112, style.css v131, notify.js v9, alerts.js v1, sa-v99.
- 후속(PR #107): 알림 버튼·모달의 이모지 🔔 → 상단 네비 종(#notifyBell)과 같은 라인 SVG(`SAAlerts.bellSvg`). 꺼짐 = ☆ 버튼과 같은 회색 테두리·회색 선,
  켜짐 = `--yellow` 선 + 옅은 노란 테두리·배경 + 아이콘 30% 채움. 버전: main.js v113, style.css v132, notify.js v10, alerts.js v2, sa-v100.

### 어닝 서프라이즈 · 실적 일정 (4단계, PR #105)
- `analysis/earnings.py` (yfinance 1.8.0, 2026-11-27 NVDA·AAPL·MSFT·005930.KS·069500.KS 실호출로 필드 확인)
  - `get_earnings_dates(limit=12)`: 미래 1건 + 과거 11건, 인덱스 = 발표 시각(뉴욕 tz). 미국은 시각으로 장전(09:30 전)/장후(16:00 이후),
    D-day 는 한국시간 날짜 기준(장후 16:00 ET = 다음 날 06:00 KST). 국내는 시각을 장전/장후로 쓰지 않고 KST 날짜만.
  - `earnings_history`: 최근 4분기(회계 분기 말일) → 분기 라벨(YY.MM). 그 이전 분기는 3개월씩 이어 붙임. earnings_dates 가 비면 이력 대신 사용.
  - `calendar`: earnings_dates 에 미래 일정이 없을 때만 다음 발표일·예상 EPS.
  - 서프라이즈율은 Yahoo `Surprise(%)`(반올림 전 예상치 기준) 우선. |서프라이즈| < 1% = inline. 최근 4분기 Beat 수·평균, 연속 Beat/Miss.
  - ETF·우선주·자료 없음 → `{"available": False}`. 캐시: 정상·자료 없음 6시간, 실패 15분, 300종목 LRU, 캐시를 읽을 때 D-day 재계산.
  - 동시성: 모듈 공용 ThreadPoolExecutor(4). 핵심 두 호출이 같은 4초 기한을 공유(시간 초과 스레드는 yfinance 자체 타임아웃까지 남음).
- 화면: 투자 판단 탭 `#fjEarn` 카드(수급 카드 아래). 배지 'N분기 연속 Beat/Miss', 14일 이내면 '실적 발표 D-N'. 분기 막대(Beat 녹·Miss 적·부합 회색),
  부호가 한쪽뿐이면 기준선을 아래/위로. 420px 이하에서 분기 라벨 하나 걸러 표시.
- 홈 리스크 · 배당 탭 맨 아래 '다가오는 실적 발표'(60일, `/api/portfolio/earnings`, 사용자별 5분 캐시, `get_many` 최대 4 동시).
- AI 급등락 사유 프롬프트: 캐시에 어닝 요약이 있을 때만 `[실적 — 보조 근거]` 한 줄(`earnings.peek`, 여기서 새로 조회하지 않음). 점수 공식 변경 없음.
- 버전: main.js v111, style.css v130, sa-v98.

### 국내 종목 공매도 잔고 비중 (PR #104)
- `analysis/kr_short.py`: KRX `getJsonData.cmd` 의 외부용 조회(네이버 '공매도현황' 탭이 iframe 으로 띄우는 KRX `srtLoader` 화면이 쓰는 것).
  KRX 웹 로그인·증권 계좌 없이 응답한다(2026-11-27 005930·000660·247540 실호출 확인). 일반 화면용 `MDCSTAT30502`(`_OUT` 없음)는 `LOGOUT` 400.
  - 잔고 `MDCSTAT30502_OUT`(isuCd = ISIN, 단축코드로는 빈 응답): 잔고수량 ÷ 상장주식수 × 100, 직전일·5거래일 대비 %p. 보고 의무 발생일 기준 T+2.
  - 거래 `MDCSTAT30102_OUT`: `TRDVAL_WT` = 공매도 거래대금 비중(KRX+NXT 합산). 실패해도 잔고만 표시.
  - 단계: 0.5% 미만 낮음 · 0.5~2 보통 · 2~5 주의 · 5 이상 높음. 보통주만(우선주 제외), ETF 는 화면·프롬프트에서 제외(`quote_type`, `_ANALYZE_VER` v13).
  - 캐시 2시간 · 실패 5분 · timeout 4초 · 300종목 LRU. API `/api/stock/<t>/short`.
- 화면: 국내 종목은 `#shortCell` 라벨이 '공매도 잔고'(값 X.XX%, 보조 '거래 비중 · 기준 MM.DD'), 투자 판단 > 재무 건전성 '공매도 현황'은
  '상장주식 대비 잔고 · 거래 비중 · 기준 MM.DD (T+2) · 전일/5일 %p'. 미국은 그대로 '유동주식 대비'. 실패·미지원이면 칸·줄 숨김.
- AI 급등락 사유 프롬프트: 국내는 `[수급]` 줄 다음에 `[공매도 — 보조 근거]`(`_kr_short_brief`, 같은 캐시) 추가.
- 버전: main.js v110, style.css v129, sa-v97.

### PR 1~3 마무리 정리 (PR #103)
- 구버전 '한국 시장 시그널' 제거: `fetch_kr_short_interest`(dailyShort 404) · `fetch_kr_supply_demand`(frgn 302) · `fetch_kr_supplements` · `_KR_SUPPLEMENT_CACHE` · `_naver_request` ·
  analyze() 의 `kr_*` 지표 주입(점수 계산 뒤라 점수 영향 없음) · main.js 세부 지표 섹션·안내·도움말 · CSS `.sc-kr-*`. 한국 종목 세부 지표의 공매도 행도 제거(값 없음).
  → 한국 종목 분석마다 나가던 죽은 네이버 요청 2건이 없어짐. (위쪽 2026-05 기록의 '🇰🇷 한국 시장 시그널'은 역사 기록으로 남김)
- AI 프롬프트: `get_stock_insight`(daily_insight, move_reason) 에만 보조 근거 1줄 — 국내 `_flow_brief`(kr_flow 30분 캐시 재사용), 미국 `_short_brief`(분석 응답의 short_interest).
  정량 점수 공식은 그대로. 기업 소개 프롬프트(장기 캐시)에는 넣지 않음.
- 엣지: `is_us_ticker` currency upper · `normalize_short_pct(v, ref_pct)` 0<v≤1 은 sharesShort÷floatShares 기준과 가까운 단위 ·
  portfolio_analytics 환율 모르는 통화는 USD 환율로 바꾸지 않고 `skipped` (앱은 KRW·USD 외 통화만 `_fx_to_krw` yfinance 1시간 캐시) ·
  `_dividend_profile` 배당락 KST 날짜 · `_dividend_yield_pct` 소수/퍼센트 판정(trailingAnnualDividendYield 또는 dividendRate÷현재가 기준).
- 360px: 배당 월 라벨 9.5px(≤420) · 수급 KPI 13.5px(≤390) + overflow hidden · 공매도 셀 라벨 말줄임.
- 캐시: main.js v109, style.css v128, sa-v96.

### 국내 종목 외국인·기관 수급 카드 (PR #102)
- `analysis/kr_flow.py`: 네이버 모바일 JSON `m.stock.naver.com/api/stock/{code}/trend?pageSize=20` (UA·5초) → 일별 외국인·기관·개인 순매수 주수·종가·외국인 보유율.
  금액 = 주수 × 그날 종가(추정). 개인은 응답의 개인 주수(있으면), 없으면 -(외국인+기관). 5·20일 합, 연속 일수(최신부터 같은 부호), 배지(±3일 연속 · 쌍끌이 = 5일 합 둘 다 + 최신일 동반 순매수), 최근 10거래일 차트 데이터.
  캐시: 30분 · 최대 200종목 LRU · 실패 2분. 폴백 `finance.naver.com/item/frgn.naver` 예전 표 파싱 — **2026-11 기준 새 사이트(stock.naver.com, JS 렌더링)로 302 리다이렉트돼 실제로는 동작하지 않음** (모킹 테스트만).
- `GET /api/stock/<ticker>/flow` (해외 → `available:false`). 화면: 투자 판단 탭 재무 건전성·분기 실적 아래 `#fjFlow`(국내만, 카드 지연 로드).
- 캐시: main.js v108, style.css v127, sa-v95.

### 내 포트폴리오 리스크 탭 상단 정리 (PR #101)
- 토스 불러오기·종목 추가는 '보유 종목' 탭에서만(`.pf-actions-off`). 하위 탭은 언더라인(`.pf-top-tabs` 밑줄 + 활성 2px 파랑) → 상위 알약 탭과 구분.
- 모바일: 안내 문구는 박스 없는 1줄(괄호 설명 `.pf-note-extra` 숨김), 연간 배당 KPI 는 [라벨·금액] | [세전 · 월 약 X · Y%] 가로 1줄.
  390px 기준 탭 줄 → 섹터별 비중 끝 559 → 442px (KPI 시작 213 → 126px).
- 섹터 막대 순위별 색 #38BDF8 · #34D399 · #A78BFA · #FBBF24, 기타 #94A3B8.
- 캐시: main.js v107, style.css v126, sa-v94.

### 홈 내 포트폴리오 '리스크 · 배당' 탭 (PR #100)
- `portfolio_analytics.compute(rows, fx, profiles, today)` (순수 계산): 섹터 비중(원화 평가금액, 상위 5 + 기타, 합 100.0 보정), 최대 업종·편중(≥40%, 'ETF'·'기타'는 판정 제외),
  통화 비중·`fx_exposure_pct`, 주당 연간 배당 = dividendRate → 최근 1년 이력 합 → trailingAnnualDividendRate → 배당수익률%×현재가(÷100, 30% 이상은 무시),
  월별 = 최근 1년 이력의 배당락 월 비율(없으면 한국 연배당 → 배당락 월, 미국 → 분기, 정보 없음 → 균등), 정수 원 배분 후 합계 == 연간. 다가오는 배당락 = info exDividendDate(오늘 이후) 또는 지난 간격으로 추정(400일 안), 최대 6건.
- `GET /api/portfolio/analytics` (로그인 필요, 사용자별 5분 캐시 · 보유 종목이 바뀌면 다시 계산). 입력: 공용 시세 캐시 + 스크리너 스냅샷(섹터·배당수익률) + `_dividend_profile`(yfinance info·dividends, 종목별 12시간 메모리 캐시, 필요한 값만 보관, quoteType ETF → 'ETF').
- 화면: 포트폴리오 카드 `보유 종목 N | 리스크 · 배당` 서브 탭(처음 열 때 불러옴). KPI 3개 · 섹터 막대 · 통화 스택 막대 · 월별 배당 막대(누르면 금액) · 배당락 D-N 목록. 모바일 1단.
- 주의: 월별 배당은 배당락 월 기준(실제 입금은 보통 그 뒤). 금액은 세전 추정.
- 캐시: main.js v106, style.css v125, sa-v93.

### 주요 지표 그리드 빈 칸 해소 (PR #99)
- 주요 지표는 `auto-fill` 이라 폭마다 열 수가 2~7열로 바뀐다. `_fitShortCell()`(main.js)이 실제 열 수 c 와 앞 항목 수 n 으로 공매도 셀 칸 수를 정함:
  n % c == 0 이면 `1 / -1`(마지막 줄 전체), 아니면 `span (c - n % c)` (3열·4열 → 2칸, 6열 → 2칸, 7열 → 4칸, 2·5열 → 전체). ResizeObserver 로 폭이 바뀌면 다시.
- 배지를 라벨 줄 오른쪽으로 옮겨 셀이 다른 칸과 같은 2줄 높이(75px). 보조 문구는 넘치면 말줄임. 한국 종목은 셀 숨김이라 영향 없음.
- 캐시: main.js v105, style.css v124, sa-v92.

### 미국 종목 공매도(Short Interest) 지표 (PR #98)
- `analysis/short_interest.py`: yfinance `info` 만 사용(추가 호출 없음). `shortPercentOfFloat` 정규화(0<v≤1 → ×100, 1<v≤100 그대로, 그 밖 None) ·
  `shortRatio`(청산일수) · `sharesShort`/`sharesShortPriorMonth` → 전월 대비 %. level: 15%·5일 이상 high '숏 스퀴즈 주의', 8%·3일 이상 elevated '공매도 높음', 그 외 normal.
  한국 종목(.KS/.KQ · KRW)·비율과 청산일수 둘 다 없음 → None.
- 응답 `stock.short_interest` (`_ANALYZE_VER` v12). 화면: 주요 지표 `#shortCell`(한 줄 전체 폭, 배지 high 주황 · elevated 노랑 · normal 회색, 없으면 숨김),
  투자 판단 › 재무 건전성 카드 아래 `.fj-short`(bg3 10px, ⓘ 설명). 모바일은 [제목·배지]/수치 2줄(구분점 없이).
- Yahoo 값은 FINRA 반월 공시 기준이라 2주가량 늦음(툴팁에 표기).
- 캐시: main.js v104, style.css v123, sa-v91.

### 한·미 휴장일·미국 조기폐장 반영: `market/market_hours.py` (PR #97)
- 새 모듈 `market/market_hours.py` (표준 라이브러리만): `holiday_name` · `session_window` · `is_trading_day` · `is_market_open` · `market_status` · `next/prev_trading_day`.
  - 미국: 연방 공휴일 규칙 + 토→금·일→월 대체, 1/1 이 토요일이면 대체 휴장 없음(NYSE). 조기폐장 13:00 ET(7/3·추수감사절 다음 날·12/24, 평일·휴장 아닐 때).
    `US_SPECIAL`(2025-01-09 국가 애도일). 2026~2028 은 NYSE 발표(2025-12-23)와 대조해 일치.
  - 한국: 고정 휴장일 + 대체공휴일(토·일 → 다음 평일, 국경일·어린이날·성탄절, 근로자의 날은 2027~), 제헌절 2026~, 연말 휴장(12월 마지막 평일),
    연초 첫 거래일 10:00 개장 · 수능일 10:00~16:30(`KR_LATE_OPEN`). 음력·선거·임시공휴일은 `KR_YEARLY` 2025~2028 — **2029년 표를 추가해야 함**.
  - 확인 못 한 것: 2026-10-05(개천절 대체공휴일)는 규정상 휴장이지만 KRX 공지는 못 찾음. 2027 근로자의 날·제헌절 대체(5/3·7/19)는 월력요항 보도 기준. 2028-04-12 총선은 공직선거법 계산.
- 연동: `app._is_market_open` · `/api/market/overview`(kr/us_status·holiday, 캐시와 별개로 매번 계산) · 홈 상태 문구 `휴장 (추수감사절)`/`조기폐장`.
  `bot_engine.in_session`(휴장 False · 조기폐장 13:00) · `run_after(market, d)`(마감 + KR 15분/US 30분 → 조기폐장일 13:30 ET, 수능일 16:45) · 스케줄러 휴장일 배치 없음 ·
  `next_scheduled_run_iso`(휴장 건너뜀) · `_drop_unfinished_bar`. `sector_map._tick`(휴장일 시세 조회 0회 · 조기폐장 마감 스냅샷 13:20) · `trend_setups.session_progress`.
- 캐시: main.js v103, sa-v90.

### /ai-bots 모바일 상세 리스트: 이중 스크롤 제거 · 5개 + 더보기 (PR #96)
- PR #95 의 440px 내부 스크롤·하단 흐림(CSS·`fadeList` JS) 삭제 → 페이지 단일 스크롤. PC 2단 내부 스크롤은 그대로.
- ≤767px: `mMore(list, total, open)` 가 `.ab-mlist.m-cut` 이면 6번째부터 숨기고 바로 아래 `.ab-mmore`(`더보기 (N건 남음) ▾` ↔ `접기 ▴`).
  N = 전체 건수 - 5 (매매 이력은 서버 counts[side]). 봇 전환·탭 전환(`mReset`)·정렬·필터 변경 시 5개로. 매매 이력은 접혀 있으면 서버 `#abMore`(다음 20건) 숨김,
  펼친 뒤 다음 쪽을 불러와도 펼침 유지(`T.mAll`).
- 캐시: ai_bots.js v20, style.css v122, sa-v89.

### /ai-bots 모바일 상세 리스트 높이 제한 (PR #95)
- ≤767px: `.ab-mlist`(보유·매매 이력·신호 2줄 카드) 만 `max-height: 440px; overflow-y: auto`(약 4~5건). 탭 바·필터 줄·정렬·하단 안내는 리스트 밖이라 고정.
- 아래로 더 있으면 `.has-more` → 하단 36px 흐림(mask), 끝에 닿으면 해제(`fadeList`, scroll 캡처 리스너 1개). 더보기 후 리스트 스크롤 위치 유지. PC 는 변화 없음.
- 캐시: ai_bots.js v19, style.css v121, sa-v88.

### 홈 시장 현황 접기 제거 · 모의투자 보유 종목 라운딩 (PR #94)
- 홈: PR #93 의 `#mdMoreBtn`·`.md-all` 숨김 규칙·토글 JS 삭제 → 모바일도 지표 전부 표시. 헤더 [제목·토글]/상태 문구 2줄 배치는 유지.
- /trading 보유 종목(구성·열 그대로): 정렬·방향·원/$ 10px, 액션 버튼 8px(모바일 10px).
  PC(≥769px) 표 전체를 14px 둥근 테두리 박스 + 머리행 bg3, 손절↔익절 막대는 bg3 서브 박스. 모바일(≤768px)은 종목마다 14px 카드(테두리) · 카드 간격 10px ·
  수량/매입→현재 + 손익 줄을 bg3 서브 박스(좌우 칸을 이어 붙임).
- 캐시: main.js v102, style.css v120, sa-v87.

### 모바일 UI 2단계: 홈 · 발굴 · 모의투자 (PR #93)
- 원칙: 새 규칙은 style.css 끝 `@media (max-width: 767px)` 블록. PC 1340·1920px 좌표 90개 중 차이는 새 모바일 전용 버튼(PC 에선 숨김) 4건뿐.
- 홈: 빠른 선택 칩 1줄 스크롤 + 오른쪽 흐림(끝까지 밀면 `.qt-end` 로 해제). 시장 현황 `.md-head-main` 은 [제목·한국/미국 토글] / 상태 문구(11.5px),
  지표는 `#mdIndices` 앞 4개만 + `#mdMoreBtn`(전체 지표 보기 ▾ ↔ 접기, `.md-card-main.md-all`). 섹터맵은 모바일에서 w<56·h<36 이면 라벨 숨김 +
  그려진 뒤 등락률이 칸 밖이면 숨김(`renderSectorMap` 의 `MOB_HM`), 누르면 기존 구성 종목 창에 이름·등락률. 포트폴리오 버튼 grid 1fr 균등.
- 발굴: 비교 바는 모바일에서 스크리너 탭에서만(PC 는 기존대로 비교 탭 외 전부), 1줄 50px(`N개 선택됨` · 초기화 · `나란히 비교 →`, safe-area).
  스크리너·공시 상단은 `.sc-row`(시장 + `필터 ▾` `.sc-mfilter`)만, 펼치면 `.card.m-open`. 프리셋이 켜져 있으면 필터 버튼에 파란 점(:has).
  서브 탭 nowrap · 가로 스크롤.
- 모의투자: 내 자산 카드 549→362px(헤더 1줄 · 닉네임은 아이콘만(aria-label) · 갱신 시각은 화면에서만 숨김 · 세부 칸 1줄 라벨/값). 자산 변화 추이 시작 630→443px.
- 캐시: main.js v101, screener.js v11, style.css v119, sa-v86.

### 모바일 정리: 종목 상세 점프 바 삭제 · AI 봇 탭 바 정렬 (PR #92)
- PR #91 의 `#sdJump` HTML·CSS·JS(`initSdJump`, `_sdJumpSync`, `--sd-hdr`, scroll-margin-top) 전부 삭제 — main.js 는 PR #91 이전과 같은 내용(v100).
  구분선 숨김 · 메타 gap 4px · 상단 패딩 컴팩트는 유지(종목 헤더 아래 간격은 기본 16px 로).
- /ai-bots ≤767px: 탭 줄(`.ab-tabs`)이 탭 바 100% 폭 + 밑줄(inset shadow), 탭 바 자체 border 없음, 보유·신호 정렬은 그 아래 줄 오른쪽.
  매매 이력은 필터 칩 줄 오른쪽에 모바일 전용 정렬 `#abSortTrM`(탭 바의 `#abSortTr` 와 값 동기화), 탭 바 쪽 정렬과 `전체 N건` 요약은 모바일에서 숨김.
- 캐시: main.js v100, ai_bots.js v18, style.css v118, sa-v85.

### 모바일 UI 1단계: 종목 상세 점프 바 · AI 봇 2×2 · 세 탭 2줄 카드 (PR #91)
- 원칙: 새 규칙은 모두 `@media (max-width: 767px)` (style.css 맨 끝 블록). PC 1340·1920px 주요 요소 좌표 48개가 수정 전과 동일.
- 종목 상세
  - `#sdJump`(index.html, 종목 헤더 아래): sticky · top `--sd-hdr`(헤더 실제 높이, JS 가 safe-area 포함해 설정) · z-index 20.
    차트·요약 → `.chart-card`·`.verdict-card`, 기술·투자판단·밸류·전략 → `switchDetailTab()` 후 `.analysis-full-card` 로 스크롤(바 높이만큼 보정).
    스크롤·탭 전환에 맞춰 활성 표시(`window._sdJumpSync`, switchDetailTab 끝에서 호출), 밸류 탭 버튼이 숨으면 점프 항목도 숨김.
  - `.ct-sep` 숨기고 그룹 간격 14px · `.stock-meta` inline-flex gap 4px · 검색 128→78px, 종목 헤더·시장 컨텍스트·이벤트 패딩 14px.
- AI 봇
  - 카드 2×2(gap 8px): 이름 · 수익률 · 평가금액 · `.ab-card-mini`(보유 N · MDD) 만, 보조 칸·칩·배지 숨김. 카드 영역 917→250px.
  - 차트 오른쪽 현재값 배지: `matchMedia('(max-width: 767px)')` 이면 `lastValueVisible:false` (폭이 바뀌면 applyOptions).
  - 세 탭 공통 `mItem()` → `.ab-mlist` 2줄 카드(로고·이름/티커·우측 수치 / 보조 정보·액션). ≤767px 에서 표(`.ab-scroll`) 숨김.
    매매 이력 카드 372→80~91px.
- 캐시: main.js v99, ai_bots.js v17, style.css v117, sa-v84.

### /ai-bots 신호 사후 검증 6열 압축 · 취소 사유 ⓘ (PR #90)
- 열: 신호일(MM.DD, title 전체 날짜) · 종목(이름 최대 130px 말줄임) · 결과 · 진입→청산 · 수익률 · 근거·신뢰도. 신뢰도 열은 없애고 버튼 라벨 `근거 76`(점수 없으면 `근거`).
- 사유가 있는 결과(주로 취소)는 배지 1줄 `취소 ⓘ`(`.ab-badge-info` 버튼, title = 사유 전체, 누르면 근거 모달) · 근거 모달 맨 위 `.ab-why-status` 에 사유.
- `followLink(..., compact)` → 화살표 없는 `따라사기`(`.ab-follow-sm` 4px 8px · 12px · nowrap), 진행 중 행에만.
- ≥1100px: `.ab-sig` table-layout fixed(신호일 50 · 결과 78 · 가격 92 · 수익률 70 · 근거 150), 종목 열이 남는 폭(글꼴이 달라도 넘치지 않음). 1100~1279px 은 로고 숨김.
- 캐시: ai_bots.js v16, style.css v116, sa-v83.

### /ai-bots 신호 표 '근거' 열 가로선 어긋남 (PR #89)
- 원인: `<td class="ab-acts">` 에 `display:flex` → table-cell 이 깨져 그 셀만 높이가 따로 계산(행 높이와 최대 40px 차이), 버튼 2개가 줄바꿈.
- 수정: td 는 `ab-acts-td`(table-cell · vertical-align middle), 버튼은 안쪽 `<div class="signal-actions">`(inline-flex · gap 6px · nowrap).
  규칙: 표의 td 에 display:flex 를 직접 주지 말 것. (≤640px 매매 이력·스크리너 표는 행 자체를 카드(block)로 바꾸는 반응형이라 해당 없음)
- 캐시: ai_bots.js v15, style.css v115, sa-v82.

### 한국 내부자 매수(OpenDART 임원·주요주주 소유보고) · D 14일 자동 백필 (PR #88)
- `market/disclosures.py`
  - 목록(`list.json`)에서 보고서명에 `임원·주요주주특정증권등소유상황보고서`(가운뎃점 없는 표기 포함)가 있고 추적 종목이면 후보.
    `DART_ELESTOCK`(`elestock.json?corp_code=`)에서 같은 `rcept_no` 행의 `sp_stock_lmp_irds_cnt` > 0 (순매수)만 `insider_buy`/positive.
  - 소액 제외: 증감 주수 × 현재가 < 3,000만 원. 현재가는 섹터맵 스냅샷(`D["kr_prices"]`, app.py 에서 주입, 네트워크 없음), 모르면 100주 미만 제외.
  - 제목 `{직위} {보고자} 지분 매수`(정정이면 ` (정정)`), 요약 `{직위} {보고자} +N주 (추정 약 X, 지분 Y%)`. 직위는 isu_exctv_ofcps → isu_main_shrholdr → `임원·주요주주`.
  - elestock 은 처리 1번(run·tick)에 회사당 1회(cache). 상한: 정기 15회(남은 후보는 `_dart_ins_pending` 으로 다음 run, 아직 안 보이는 접수번호는 2번 재시도)
    · 백필 40회/tick(`_bf["KR"]["ins"]` 대기열, 다 비워야 done).
  - `DART_BACKFILL_TYPES = ("B","I","D")`, D 는 60쪽. `start_backfill(types=)`. `_check_backfill`: 한국 공시는 있는데 최근 14일 KR insider_buy 0건이면
    `D` 만 14일 백필 (프로세스당 1번, 알림 없음, external_id 로 중복 없음). `fmt_krw` 1억 미만은 `5,000만원`.
- `services/notifier.py` 라벨 `DART 내부자 매수`.
- 확인 못 한 것: 이 환경에서 opendart.fss.or.kr 접속이 막혀 실제 응답을 보지 못함. 엔드포인트·`corp_code`·`sp_stock_lmp_*` 이름은 dart-fss 0.5.0 소스로 확인,
  `rcept_no`·`repror`·`isu_exctv_ofcps`·`isu_main_shrholdr` 는 요청서 기준(모킹 테스트만). 운영 로그 `KR 최근 14일 백필 시작 (최근 14일 내부자 매수 0건 …)` 와 발굴 '공시·수주' 탭 확인 필요.

### 전역 다크 슬림 스크롤바 · /ai-bots 표만 스크롤 (PR #87)
- `style.css` 맨 위: `:root{color-scheme:dark}`, `::-webkit-scrollbar` 6px · 투명 트랙 · rgba(148,163,184,.24) 둥근 썸(hover .48) · 화살표 버튼·코너 제거.
  Firefox 용 표준 속성(`scrollbar-width:thin; scrollbar-color`)은 `@supports not selector(::-webkit-scrollbar)` 안에만 —
  Chromium 121+ 는 표준 속성이 하나라도 있으면 ::-webkit-scrollbar 를 무시하기 때문. 같은 이유로 #newsList·#trendsCards·#portfolioCards·
  .events-list·.ab-panels 의 개별 스크롤바 지정을 지웠다(숨김용 `scrollbar-width:none` 은 유지). 새 요소에 표준 스크롤바 속성을 넣지 말 것.
- /ai-bots 상세(≥1100px): 탭 바 · `전체|매수|매도` 필터(왼쪽)+`전체 N건 · 매수 · 매도`(오른쪽, `#abTradeSum`) 한 줄 · 하단 각주·더보기(`.ab-panel-foot`)는
  고정, `.ab-scroll`(표만)이 `flex:1; min-height:0; overflow:auto` 로 스크롤, `thead th` sticky(bg2). 더보기 후 스크롤 위치 유지.
  <1100px 은 세로 제한 없이 가로 스크롤만. 캐시: ai_bots.js v14, style.css v114, sa-v81.

### /ai-bots 2단 높이 맞춤 (PR #86)
- ≥1100px: `.ab-duo` `align-items: stretch`, 두 카드 `flex column; height 100%`. 행 높이는 왼쪽 차트 카드가 정함(최소 460px) —
  오른쪽 상세는 `contain: size` 라 높이에 기여하지 않고 늘어나기만 함. 목록 영역 `.ab-panels` 만 `flex:1; min-height:0; overflow-y:auto`.
  → 항목 0~3개든 8개든 상·하단 테두리가 일치(측정 오차 0px), 탭·봇 전환 시 스크롤 맨 위로.
- 차트 320 → 262px(남는 높이는 차트가 채움, ≤768px 230px). 상세 요약은 카드와 겹치는 총자산·수익률·승률·MDD 를 빼고
  `현금 · 손익비 · 전략 규칙 ▾` 한 줄. 로그 패널 클래스 `ab-log` → `ab-runlog` (신호 표의 `ab-log` 와 겹쳤음).
- <1100px(1단): 내부 스크롤 없이 전부 펼침. 캐시: ai_bots.js v13, style.css v113, sa-v80.

### /ai-bots 리뉴얼: 투자 판단 톤 · 2단 레이아웃 · 카드=상세 수치 통일 (PR #85)
- 수치 불일치 원인: 개요·상세·차트 마지막 점이 각각 `bot_trader.equity()` 를 따로 불러 실시간가가 달라짐(-0.82% vs -0.79%).
  → `app._bot_account` 에 사용자별 60초 공용 스냅샷(`_BOT_ACCT_CACHE`, 락), 차트 마지막 점도 같은 값. 프론트 상세 KPI 는 개요(OV) 계좌 값을 그대로 씀.
- 화면: 헤더(제목 + `ⓘ 실행 로그 · 규칙` 접힘 패널 + 신호 알림) · 얇은 상태 바(다음 배치 / 투자 권유 아님) · 노란 경고 배너 2개 제거.
  카드 4열(2×2 보조 칸: 승률·MDD·보유·청산, 키워드 칩 2개, 선택은 파란 테두리), 금액은 1억 미만 `9,918만원`, 이상 `1.00억원`.
  ≥1100px 차트 46% · 상세 54% 2단, 그 아래 'AI 검증 효과' 풀폭. 기간 버튼은 /trading `ah-period-tabs`. 차트 오른쪽 축 현재값 배지.
- 상세: 해시 또는 첫 봇 자동 선택, 상단 봇 칩(카드·해시와 양방향), 기본 탭 보유 포지션(0건이면 매매 이력), 세 탭 모두 로고+이름+티커,
  정렬 드롭다운(보유: 수익률·평가금액·보유일 / 이력·신호: 최신·수익률), 표는 `ab-compact` + 가로 스크롤 래퍼. ≤340px 탭은 3등분 줄바꿈.
- 캐시: ai_bots.js v12, style.css v112, sa-v79.

### 미국 자사주 매입 수집: SEC EFTS · 128KB · 14일 자동 백필 (PR #84)
- 증상: 미국 buyback 이 계속 0건. 원인 ① 8-K 앞 16KB 가 iXBRL 헤더(25~60KB)에서 끝나 본문에 못 닿음 ② 발표는 대개 EX-99.1 보도자료·Item 2.02 에 있음 ③ 키워드가 좁음.
- `market/disclosures.py`
  - `DOC_HEAD_BYTES` 128KB. `_BUYBACK_RE` 확장(repurchase of … common stock · repurchase shares · repurchase authorization · share/stock retirement).
    `classify_buyback` 은 키워드 ±200자 안에 발표 문맥(authoriz·approv·announc·expand·increas·new·additional·program·up to·retire·cancel…)이 있고
    부정 문맥(suspend·terminat·paus·discontinu·did not repurchase…)이 없을 때만.
  - EFTS(`https://efts.sec.gov/LATEST/search-index`, `sec_get` 그대로: User-Agent · 0.2초 · 403/429 10분): `efts_candidates` → 8-K, 최근 N일(미국 동부 날짜), 100건×최대 3쪽,
    추적 유니버스 CIK 만, 같은 adsh 는 1건(EX-99.x 우선). `collect_sec_buybacks` → 문서 앞 128KB 확인, 실행당 20건(백필 30건) 상한.
  - 키 `SEC:{adsh}:bb` (`_bb_xid`). 8-K 본문 판정 자사주도 같은 키 → 같은 공시 중복 없음. 예전 `SEC:{adsh}`+buyback 행이 있으면 건너뜀.
    실적 8-K(`SEC:{adsh}`, 8-K 분류)로만 저장된 공시는 자사주 건을 따로 추가.
  - 정기: `collect_sec` 끝에서 EFTS 최근 48시간(요청 1~3회). 백필: `_check_efts_backfill` 최근 14일 미국 buyback 0건이면 프로세스당 1번,
    `_run_efts_backfill` 이 여러 tick 에 걸쳐 이어서 (알림 없음, run 결과 `backfill_US_buyback`).
- 확인 못 한 것: 이 환경에서 efts.sec.gov 접속이 막혀 실제 EFTS 응답(필드 이름 adsh·ciks·file_type·file_date·_id)을 보지 못함 — 모킹 테스트로만. 운영 로그에서 `US 자사주 EFTS 백필 완료: N건` 확인 필요.

### DCF 왜곡 수정: TTM 출발 · 마진/설비투자 수렴 · 베타 상한 (PR #83)
- 증상: SK하이닉스 DCF 11,639원(-98.9%). 3년 평균 마진(적자 연도 포함 20%)은 낮게, 증설기 CapEx 29%·β 1.98(WACC 15.7%)는 그대로 10년·터미널까지.
- `analysis/valuation.py`
  - `ttm_from_quarters(rev_q, oi_q)`: 연속 4개 분기 확정치가 다 있으면 TTM 매출·영업이익으로 출발 (app 이 분기 실적 목록을 넘김). 없으면 연간.
  - 마진: 출발(TTM/연간, 상한 85%) → N년차 목표(흑자 연도 중앙값 2/3 + 출발 1/3)로 선형 수렴.
  - 설비투자율: 성장률 감쇠와 같은 속도로 '감가상각 + 1.5%p' 로 수렴(이미 낮으면 그대로). DA·CapEx 비율은 연간 현금흐름 기준.
  - 터미널: N+1년차 정상화 FCF(목표 마진·수렴 설비투자·영구성장분 운전자본) / (WACC-g), 할인 (1+WACC)^N (기말).
  - 베타 Blume 조정 후 [0.6, 1.5] (예전 [0.5, 2.2]), P/B-ROE 도 같게. 역산 마진 상한 85%.
  - TTM 출발이면 최근 분기 YoY 를 성장률에 쓰지 않는다(이중 계상) → 컨센서스, 없으면 과거 CAGR.
  - 경기 정점(출발 마진 > 흑자 중앙값 × 1.3)이면 고성장이라도 5년 투영 + 경고.
- 가정 표: 기준 매출(TTM/연간) · 영업이익률 출발→목표 · 설비투자율 출발→목표 · 순부채(순현금) · 발행주식수. `_ANALYZE_VER` v11, main.js v98, sa-v78.
- 결과(2026-11-25 로컬 실데이터): 하이닉스 2,462,471원(+134%, 애널리스트 157.5만~470만), 삼성 364,817원(+113%, 21.3만~69만),
  NVDA 172(+11%), AAPL 132(-63%, 시장가가 EV/EBIT 30배대라 모델 범위 밖 → 신뢰도 '해석 주의').

### 국내 분기 영업이익 이중 차감 (PR #82)
- 증상(운영, DART 키 있음): 삼성전자 영업이익 26.Q2 89.5조 → 32.3조, 26.Q3 107.4조 → 17.9조 로 표시.
- 원인: `fetch_dart_quarterly` 가 분·반기 보고서의 `thstrm_amount`(그 분기 3개월 단독)를 누적으로 보고 직전 분기를 또 뺐다. DART 값이 네이버 값을 덮어써서 화면에 그대로 나왔다.
- 수정: `dart_single_quarters(raw)` (순수 함수). raw = {(연도, 분기): (thstrm_amount, thstrm_add_amount)}.
  Q1~Q3 단독 = 누적(q) - 누적(q-1) (누적이 있으면) · 없으면 thstrm_amount 그대로. Q4 = 사업보고서 연간 - 3분기 누적(없으면 Q1~Q3 단독 합), 그것도 없으면 Q4 생략.
- 네이버(`fetch_kr_quarterly_data`)·yfinance(`quarterly_income_stmt`)는 원래 분기 단독이고 차감 로직이 없다. 순이익은 분기 차트에 쓰지 않는다.
- `_ANALYZE_VER` v10 (5분 분석 캐시 무효화). DART 분기 데이터 자체는 캐시하지 않는다(매 분석 요청).
- 확인 못 한 것: 이 환경에서 opendart.fss.or.kr 접속이 막혀 실제 DART 응답·공식 필드 설명은 보지 못했다 (가짜 응답 테스트로만 확인).

### 종목 상세 하단 뉴스 목록이 좁아지던 문제 (PR #81, PC)
- 예전: 뉴스 카드 높이를 애널리스트 카드에 맞추고(height:0 + min-height:100%) 넘치면 안에서 스크롤 → 급등락 이유 + 공시 2건이 위에 붙으면 뉴스가 한두 줄만 보였다.
- 지금(≥ 1025px): `#newsList` 는 기본 320px 로만 행 높이에 기여하고, 행이 더 높으면 남는 만큼 늘어나며 넘치면 안에서 스크롤. 뉴스만 있으면 예전과 같은 높이.
- 모바일·태블릿(≤ 1024px)은 그대로. 캐시: style.css v111, sa-v77.

### KOSPI 벤치마크 최신 종가 누락 (PR #80)
- 증상: /ai-bots 누적 수익률 비교에서 KOSPI 선이 하루 이상 늦게 끝남 (2026-11-25 새벽 KST, 11/23 까지만 표시).
- 원인: yfinance `^KS11` 일봉이 최신 거래일(11/24)을 아직 주지 않음. 홈 시황은 네이버를 써서 정상이었다.
- 수정: `_fetch_benchmark_history` 가 `^KS11`·`^KQ11` 에 네이버 일별 종가(`/api/index/{KOSPI}/price`, 최근 20일)를 덮어쓰고 이어 붙인다 (`_naver_index_daily`).
  Yahoo 의 NaN 종가는 버린다. /ai-bots 차트와 모의투자 자산 추이 차트 모두 같은 함수.

### 모의투자 보유 종목: 모바일도 같은 표를 접어서 (PR #79)
- `renderPositions` 는 표(`.tpt`, `_tptRowHTML`) 하나만 그린다. 예전 모바일 카드(`.tr-pos-card`)와 카드 전용 `_exitBar`·`_exitBadge` 삭제.
- ≤ 768px: 머리글 숨기고 행을 접는다 — 1줄 로고·종목명/티커 | 평가금액, 2줄 수량·매입→현재 | 손익·수익률,
  3줄 손절↔익절 전폭 바(라벨 '손절 -x% · 익절 +y%', 하나만 있으면 값, 둘 다 없으면 줄 생략), 4줄 목표/손절·추매·매도 버튼(높이 38px, 3등분), 메모 1줄.
- 캐시: trading.js v68, style.css v110, sa-v76.

### F-Score 체크 칩 · 모의투자 보유 종목 PC 표 (PR #78)
- 투자 판단 재무 건전성: 헤더 우측 `F-Score N/9 · 우수/보통/취약` 배지(7~9 초록 · 4~6 파랑 · 0~3 빨강), 통과 도트 #34d399 · 미통과 빈 원,
  9개 항목은 3×3 체크 칩(`✓ ROA 흑자` / `✕ 레버리지 개선` / `– 자료 없음`, 폰 2열). 짧은 이름은 main.js `_FS_SHORT`.
- /trading 보유 종목: `renderPositions` 가 PC 표(`.tpt`, `_tptRowHTML`)와 모바일 카드(`.tr-cards`)를 함께 그리고 CSS 로 768px 에서 전환.
  표 열: 종목 | 수량·매입→현재 | 평가금액 | 손익·수익률 | 손절↔익절(미니 바, 하나만 있으면 값, 없으면 —) | 관리(목표/손절·추매·매도).
  정렬 드롭다운·원/$ 토글은 같은 `sorted`·`_posCur` 를 쓰고, 버튼은 기존 `[data-act]` 처리(stopPropagation) 그대로. 메모는 이름 옆 아이콘(툴팁) + 행 아래 보조 1줄.
- 캐시: main.js v97, trading.js v67, style.css v109, sa-v75.

### 종합 분석 판단 카드 정돈 (PR #77)
- 제목과 판정 배지를 한 줄(`.vc-head`). 기술·펀더멘탈·매크로는 한 컨테이너 3등분(안쪽 세로선만), 아래 배너와 12px 간격.
- 진입 배너: 컬러 이모지 → currentColor SVG(상승·시계·경고), 좌측 굵은 막대 제거, 은은한 틴트. R:R 줄 이모지도 제거.
- 진입/목표/손절: 거리 % 를 라벨 줄 오른쪽에(예: `손절가 -9.7%`), 세 칸 모두 2줄 · 같은 높이.
- 모의 매수 버튼: 진입 비추천(`avoid`)이면 `.muted`(무채색 보조), 그 외 초록 강조 유지.
- 캐시: main.js v96, style.css v108, sa-v74.

### 거시 지표 3종 · 매크로 국면 보정 · WACC 실시간 Rf (PR #76)
- `analysis/macro.py` (네트워크 없음): `parse_quote` · `macro_regime` · `risk_free_from_tnx` · `macro_line`.
- app.py `_market_overview_payload()`: 홈 시황과 같은 `yf.download` 한 번에 `^TNX` · `GC=F` · `DX-Y.NYB` 추가 (같은 1분 캐시). 티커별 실패는 그 지표만 None.
  응답 `macro` = {tnx{value, change_pp}, gold, dxy, regime(미국), regime_kr(한국: 달러 강세 부담 포함)}.
  `get_macro_snapshot(is_korean)`: 15분 안의 홈 시황 캐시 재사용, 없으면 한 번 받음, 실패 후 1분은 다시 안 받음.
- 매크로 국면: 감점 10년물 ≥4.5% (-2) · 당일 +0.08%p (-1) · VIX ≥25 (-2, ≥30 -3) · 금 +1.5% (-1) · [한국] DXY ≥106 & 상승 (-1)
  / 가점 10년물 <4.0% (+2) · VIX <18 (+2) · 달러·금 안정 (+1) · 셋 다 (+1). ±6 으로 자름. +2↑ 우호, -2↓ 경계.
- 종합 판단: `combine_scores(..., macro)` = 가중합(기술 55 · 펀더 45) + 매크로 보정(±6). 근거 1줄이 `기술 · 펀더멘탈 · 매크로 ±N` 3칸. `_ANALYZE_VER` v9.
- DCF: 미국 Rf = ^TNX/100 (2%~7%), 없으면 기존 12시간 조회 → 4.5%. 가정 표 '무위험이자율 X% (미 10년 국채)'.
- 화면: 홈 시장 현황 아래 4열(폰 2×2) 매크로 스트립, 시장 컨텍스트 분위기 박스에 '국채 금리 · 금 · 달러 — 국면' 1줄.
- 캐시: main.js v95, style.css v107, sa-v73.

### 종합 판단 가중 합산 · 하단 4탭 가독성 통일 · 포지션 부호 (PR #75)
- `ai_analysis.combine_scores(tech_gauge, scorecard)`: 종합 점수 = 0.55 × 기술 + 0.45 × 펀더멘털 (각각 (0~100 − 50) × 2).
  기술 = 하단 기술적 분석 게이지 값(6축 평균) → 상단·하단이 같은 기술 평가. 펀더멘털 = 4팩터 종합(`scorecard.factors.overall`), 없으면 기술 100%.
  예전 `clip(기술 원점수 + 펀더멘털 원점수)` 는 범위가 달라 ±100 에 붙었다. 예전 `fundamental_details` 점수는 종합에 더 이상 안 들어간다(카드도 PR #74 에서 숨김).
  응답 `score_breakdown` {tech{score,tone,label}, fund{score,grade}|None, weights}. `_ANALYZE_VER` v8. 판정 구간(±20 · ±50)은 그대로.
- 종합 분석 판단 카드: 판정 바 아래 `기술 N점 강세/중립/약세 · 펀더멘탈 N점 등급` 서브 박스 1줄. 목표가·손절가 아래 현재가 대비 %.
- 내 포지션 손익: `-$381.00` (예전 `$-381.00`). 원화는 `-38,100원`.
- 하단 4탭: `.analysis-full-card` 안에서 `--text #f3f4f6` · `--text2 #a8b0bb`. 핵심 수치 15~22px 700, 서브 박스(bg3, 10px)로 기술 카드 대표 수치·4축 행·건전성 표·세부 지표 행·시나리오·매매 전략 표를 감싼다.
  팩터 배지 문구 `우수/보통/주의 N`. 매매 전략 표 손절 % 코랄 · 목표 % 초록, 폰에서는 % 를 값 아래 줄로.
- 캐시: main.js v94, style.css v106, sa-v72.

### 투자 판단 구버전 카드 정리 · 시맨틱 컬러 (PR #74)
- 투자 판단 탭 하단의 구버전 4카드(`_buildCards(fundamental_details)`: 밸류에이션·수급 & 거래량·시장 위치 & 모멘텀·재무 건전성 + 쉬운 설명) 를 더 이상 그리지 않는다.
  `fundamental_details` 는 응답·점수에는 그대로 남아 있다(종합 점수에 반영).
- 고유 지표는 응답 `market_position`(52주 위치 · 20/60일 수익률 · 베타)로 내보내 'Momentum & Signals' 카드에 표시. `_ANALYZE_VER` v7.
- '팩터별 세부 지표'(Quality·Value·Growth·Momentum) 는 기본 펼침. 각 헤더 오른쪽에 점수·등급 배지(70↑ 초록 · 45~69 파랑 · 45↓ 코랄 틴트).
  Quality 에 ROE, Value 에 PER·PBR, Growth 에 매출·이익 성장률(YoY) 행 추가 (advanced metrics `per`·`revenue_growth_pct`·`earnings_growth_pct`).
- 색: `--sem-up #34d399` / `--sem-down #f87171` / `--sem-mid #60a5fa`. 예전엔 `.sc-metric-row > span:last-child` 가 `.good/.bad` 보다 우선순위가 높아 전부 흰색이었다.
  상단 4축 바·점수, 재무 건전성 표, 기술적 분석 6카드 대표 수치(상승 초록 · 하락 코랄 · 중립 흰색)에 같은 색.
- 캐시: main.js v93, style.css v105, sa-v71.

### 투자 판단 · 밸류에이션 로직 버그 수정 · 무채색 UI (PR #73)
- `analysis/advanced.py`
  - 배당: `_dividend_pct` — 네이버 DPS/가격 → dividendYield(% 단위) 를 배당금/가격으로 교차 검증. 예전 '≤1 이면 ×100' 은 0.5% 를 50% 로 만들었다.
  - 자사주: `_buyback_yield` → (매입 %, 순발행 희석 %). Net Common Stock Issuance 가 양수(희석)면 매입 0, `dilution_pct` 로 따로.
  - 음수 PER·EV/EBITDA → 15점, 음수 PEG → 제외 (예전 만점). ROE/ROA 는 항상 ×100 (ROE 150% 가 1.5% 되던 문제).
  - F-Score 정석 9항목(`_piotroski_detail`, 항목별 pass): 순이익>0 중복 제거, 총자산회전율 개선 추가, 장기부채/총자산 비율 + 무차입 유지 통과.
  - 이자보상배율(`interest_coverage`, 이자비용 행이 없으면 '알 수 없음', 0 이면 무차입) · 6개월 수익률 추가. 팩터 항목이 절반 미만이면 50 쪽으로 당김(`_avg_present`).
  - 금융주(`is_financial`: industry 에 bank·insurance·capital markets·mortgage finance, 카드·결제 제외): Quality=ROE·ROA, Value=PER·PBR·배당, F-Score 미계산.
- `analysis/valuation.py`
  - 운전자본: 매출 증가분 대비 투자율(0~25%, 최근 2~3년 평균). 성장 시 현금 유출, 역성장 시 현금 창출 없음.
  - 영업이익률: 최근 2~3년 평균(`ebit_margin_latest_pct` 따로). 비지배지분 차감. `_path` 는 N년차에 정확히 영구성장률.
  - 역DCF: 상한·하한(lo > -9.5%) 모두 검사. 성장률 출처 분리: `consensus_growth`(app 이 `stock.revenue_estimate` +1y growth, 6시간 캐시) vs `recent_growth`(info.revenueGrowth = 최근 분기 YoY).
  - 금융주: `compute_pb_roe` — 적정 P/B = (ROE−g)/(COE−g), 실패 시 'DCF 미적용 (금융주 — PBR·ROE·애널리스트 목표가 참고)'. 응답 `model` = dcf / pb_roe.
- app.py: `valuation_ranges`(DCF·애널리스트 목표 저/평균/고·52주) · 미국 종목 `oi_quarters`(분기 영업이익 확정치). `_ANALYZE_VER` v6.
- 화면: 투자 판단 = 종합 등급 + 4축 가로 바(ⓘ) → 재무 건전성(F-Score 9도트 + ROE·부채비율·유동비율·이자보상배율·주주환원율) | 분기 실적(매출·영업이익 확정치, 성장/둔화/감소) → 회사 소개 → '세부 지표와 항목별 판단 보기'(접힘).
  밸류에이션 = 풋볼필드(현재가 점선) → 역DCF 1줄 + 보수/기본/낙관 → '5×5 민감도 표 및 DCF 가정 보기'(접힘).
- 덤: 레이더 BB 축은 가감점 0 일 때 밴드 위치로 25~75. 매매 전략 손익비 옆 '(목표/저항 하단 기준)'.
- 캐시: main.js v92, style.css v104, sa-v70.

### 종목 상세 4탭 재편 · 매매 전략 탭 · 가격 구간 순서 보정 (PR #72)
- 하단 탭: `기술적 분석 | 투자 판단 | 밸류에이션 | 매매 전략`. 밸류에이션 탭은 늘 보이고 DCF 가 없으면 `#dcfEmpty` 안내.
- 기술적 분석: 위 패널(왼쪽 반원 속도계 · 오른쪽 6축 레이더, 순수 인라인 SVG, 768px 이하 위아래) + 무채색 6카드(3×2 / 1024px↓ 2열 / 640px↓ 1열).
  카드 = 지표명 · `● 상승/중립/하락` · ⓘ(SVG) / 대표 수치 / 보조 수치. ⓘ 누를 때만 상태 + 쉬운 설명(이모지 제거) 펼침.
  - 축 점수(`details[i].axis`, 0~100): 카드별 가감점 ÷ 최대 가감폭(MA 35 · BB 10 · 일목 25 · RSI 10 · MACD 15 · 수급 10)으로 정규화, 50 = 중립.
  - 게이지(`tech_gauge`): 6축 평균. ≥67 매수 우위 / ≥55 약한 매수 / 45~55 중립 / ≤45 약한 매도 / ≤33 매도 우위.
- 매매 전략: 옛 `📍 매수/매도 구간`(renderZones · zonesList · 초보 가이드) 삭제 → `renderStrategy`.
  가격 맵(손절 · 주요 지지 · 현재가 · 목표/저항) + 표(가격 · 거리 %) + 신규 진입자 / 기존 보유자 2열 + `이 구간으로 모의 매수`(목표 모드만 목표·손절 채움).
- `build_price_plan()` (ai_analysis.py): 응답 `price_plan`. 항상 `손절 ≤ 지지 < 현재가 < 목표/저항` (무작위 1000건 검사).
  지지 후보(진입 구간·20/50일선·5일 저점·1개월 저점) 중 손절선 이상 · 현재가 미만에서 가장 가까운 값 → 예전 '1개월 저점 < 손절' 모순 해소.
  진입 비추천 또는 하락 추세면 위쪽은 `반등 저항 구간 (20일선/50일선/1개월 고점)`. 손절선을 이미 이탈했으면 `stop.broken` + 현재가 아래 새 방어선.
  손익비: `rr_now`(현재가 기준, 목표/저항 하단까지) · `rr_entry`(진입 추천가 기준). 기존 entry/target/stop 필드는 그대로.
- `_ANALYZE_VER` v5, main.js v91, style.css v103, sa-v69.

### 기술적 분석 엔진 버그 수정 · 탭 UI 개편 (PR #71)
- `analysis/indicators.py`: RSI 를 Wilder 평활(`ewm(alpha=1/14, adjust=False)`)로 변경(하락 0 → 100, 변화 0 → 50).
  ATR(14) = 정식 True Range(전일 종가 갭 포함)의 Wilder 평균. ADX·+DI·-DI(14), OBV·OBV_MA20 컬럼 추가. BB 폭 0 나눗셈 방어.
  기존 컬럼 이름은 그대로라 `bot_engine.compute_features`(자체 ATR 로 덮어씀)·차트 API 는 그대로 동작.
  **봇 RSI 값도 Wilder 로 바뀐다** (단순평균보다 완만, 봇 신호 임계값은 손대지 않음).
- `analysis/ai_analysis.py`:
  - 거래량 급증 +20 은 양봉(종가 > 시가)일 때만. 음봉 급증은 `vol_spike_down` 만 표시.
  - 주봉 MA5/20 크로스 검사에 최신 주봉 포함(`range(-5, 0)`).
  - MACD 히스토그램 확대/축소는 |현재| > |직전| 으로 판정.
  - 일목 전환선 = 기준선이면 0점. BB 중심선 위 +5 제거(MA20 과 중복).
  - 과열 분리: 강한 상승(MA5>MA20>MA60, 또는 ADX≥25·+DI>-DI·종가>MA20)에서는 RSI≥70·BB 상단 돌파를 감점하지 않고
    `⚠️ 단기 과열` 배지(info 신호, `overheat`)만 붙인다. 추세 없을 땐 각각 -5(예전 -10).
  - 6번째 카드 `수급 · ADX` (ADX 추세장/횡보장 ±5, OBV 20일 유입/이탈 ±5).
  - 카드마다 `short`·`metrics`·`gauge`(rsi/bb/adx) 추가. 응답에 `adx`·`plus_di`·`minus_di`·`adx_regime`·`obv_flow`·`overheat`·`atr` 등 추가. `_ANALYZE_VER` v4.
- 화면(`main.js renderDetail`): 위 신호등 바(강세·중립·약세 개수 + 6개 배지, 누르면 해당 카드로 이동) → 6카드 3×2(1024px↓ 2열, 640px↓ 1열).
  '? 쉬운 설명'은 기본 접힘. RSI 쉬운 설명 키 불일치(`RSI (상대강도지수)` → `RSI (14)`) 수정. 투자 판단 탭은 기존 `_buildCards` 유지.
- 캐시: main.js v90, style.css v102, 서비스 워커 sa-v68.

### 미국 8-K Item 1.01 → 수주·계약 · 필터 경쟁 상태 (PR #70)
- 새로 저장: 8-K 에 Item 1.01(중요 계약 체결)이 있으면 `contract`(positive). 우선순위 3.02 유상증자 > 자사주 > 1.01 계약 > 2.01·2.02(`material_8k`).
- 예전 행: 서버 기동 시 `disclosures.migrate_8k_contract()` 가 SEC `material_8k` 중 요약에 `Item 1.01` 이 든 행을 `contract` 로 변환(멱등).
  변환이 실패해도 `query(category="contract")` 가 그런 행을 포함하고(`material_8k` 조회에서는 제외), `to_dict` 도 contract 로 보여 준다.
- 화면: 필터를 바꾸면 이전 `/api/disclosures` 요청을 `AbortController` 로 취소하고, 응답 시점의 시장·유형이 현재 선택과 다르면 버린다.
- 알림 라벨 `[SEC 계약]`.

### 새 분류 소급 백필 조건 (PR #69)
- `_check_backfill()`: 시장 전체 0건 **또는** `BACKFILL_IF_MISSING`(미국 `offering`·`buyback`)이 **둘 다** 0건이면 14일 백필 1회.
  이미 있는 공시는 `external_id` 로 건너뛰어 새 분류만 채워지고, 알림 없음. 프로세스마다 1번(`_backfilled`).
- 주의: 14일 동안 대상 회사에 유상증자·자사주 공시가 정말 하나도 없으면 재시작(배포)마다 미국 소급 백필이 한 번씩 다시 돈다
  (SEC 요청 수 분, 알림·중복 없음). 다음에 분류를 또 추가하면 그 분류를 `BACKFILL_IF_MISSING` 에 넣으면 된다.

### 미국 유상증자 · 자사주 매입 감지 (PR #68) — 4개 분류를 한국·미국 대칭으로
- 8-K Item 3.02(미등록 증권 발행 = 사모 유상증자) → `offering`/`negative`, 항목 번호만으로 (추가 요청 없음). 3.02 가 있으면 최우선.
- 8-K Item 8.01·7.01 → 본문 앞 16KB 에 `share/stock repurchase · repurchase program · buyback program …` 이 있으면 `buyback`/`positive`
  (금액은 키워드 주변 `$… million/billion`). 없으면 기존대로 1.01·2.01·2.02 만 `material_8k`, 그 외는 저장 안 함.
- Form 424B5 (공모·ATM 신주 발행): 실시간 피드(`SEC_FORMS`)와 백필(제출 목록) 둘 다. 설명서 앞 16KB 로 `classify_424b5`:
  보통주·ADS·ATM 문구가 있고, 앞부분에 주식 발행 문장이 있으며, 채권 문구(Senior/Subordinated/Medium-Term Notes · Debentures ·
  Notes due · market-linked …)보다 많을 때만. 주가 연계(`notes … linked to` · auto-callable) 는 무조건 제외 → 은행 구조화 채권 노이즈 차단.
- 본문은 `sec_get(..., max_bytes=16384)` 스트림으로 앞부분만 읽고 끊는다. 본문 주소는 제출 목록의 `primaryDocument`, 실시간은 `index.json`
  (8-K/424B5 이름 우선, 첨부 `ex99…`·`R1.htm` 제외). 백필의 본문 확인은 회사당 6건 · 전체 400건 상한.
- 알림 라벨 `[SEC 유상증자]` · `[SEC 자사주]` (notifier.DISC_LABEL). 발굴 탭 '무엇을 모으나요' 문구 갱신.
- **실제 SEC 문서로는 검증 못 함** — 공식 문구를 본뜬 샘플로만 분류를 확인. 운영에서 오분류가 보이면 키워드 목록(`_DEBT_RE` 등)을 조정.

### 공시 수집 병목 수정 · 상태 배너 · 소유자 '지금 수집' (PR #67)
- 증상(PR #66 배포 후): `/api/disclosures` 의 `status` 가 전부 null → 공시 수집 `tick` 이 이 프로세스에서 한 번도 안 돎.
  원인 후보: 스케줄러 루프에서 공시 수집이 **장 마감 배치(한국 15:45 · 미국 16:30 ET) 뒤**에 있어 배치가 수십 분 돌면 그동안 못 돎.
  → `bot_engine._scheduler_loop` 맨 앞(장중 체크·배치 전)으로 옮김. 배치가 도는 동안은 여전히 멈추지만 재시작 직후 첫 회차에 바로 돈다.
- 백필: 시장마다 독립 예산 `BACKFILL_MARKET_BUDGET`=20초 (한국이 다 써도 미국이 같은 tick 에 진행). 정기 수집은 따로 `TICK_BUDGET`=30초.
  찾는 즉시 저장(DART 쪽마다 · SEC 회사마다 · Form 4 건마다 `emit` → `save_events` 커밋). SEC 는 회사 하나씩 제출 목록 → 8-K → 그 회사 Form 4(최신 10건).
- 실패 처리: DART 020(요청 제한)·800·연결 실패 → 같은 쪽부터 다음 tick 재시도, 010/011/012/901·키 없음 → `error` 로 종료, 연속 20회 오류면 종료.
  SEC 403/429 → 위치 유지하고 쉰 뒤 같은 회사부터, 404 → 그 회사 건너뜀, 연결 실패·5xx → 3번까지 재시도.
- 상태: `STATUS[시장].backfill = {state: running|done|error, progress: {done,total,unit}, saved, note, started, finished}`,
  `STATUS.tick = {last, count, busy}` (tick 이 한 번이라도 돌았는지). `/api/disclosures` 에 `can_refresh`(소유자) 추가.
  `run()` 은 `_RUN_GUARD` 로 스케줄러와 수동 수집이 겹치지 않게 (겹치면 수동은 409).
- 화면: 공시·수주 탭 상단 1줄 `한국 DART: 14일치 수집 중 (12/60쪽) · 7건 · 미국 SEC: 14일치 완료 18건` (오류 빨강),
  수집 중이면 12초마다 재조회, tick 미실행이면 안내. 소유자만 `🔄 지금 수집` (목록이 비면 14일 백필 요청).

### 공시·수주 레이더: 시장별 최초 14일 백필 (PR #66)
- 프로세스 첫 `tick` 에서 `disclosure_events` 를 시장별로 확인 → 0건인 시장만 14일 백필을 예약(`_check_backfill`). 시간창과 무관.
  `_backfilled[시장]`: None(확인 전) · False(진행 중) · True(끝남/불필요). 재시작해도 DB 에 공시가 있으면 다시 하지 않는다.
- 백필은 여러 tick 에 나눠 이어서 한다 (`_bf[시장]` 에 위치 저장, tick 마다 `TICK_BUDGET` 40초). **저장만 하고 알림은 보내지 않는다.**
  백필이 진행 중이어도 정기 수집(DART 15분 · SEC 30분)은 그대로 돌고, 새로 감지된 공시만 알림.
- 한국: `list.json` `bgn_de`=오늘-14일 ~ `end_de`=오늘, 공시유형 `B`(주요사항보고) · `I`(거래소공시) 로 나눠 유형마다 최대 30쪽,
  공급계약 원문 최대 30건.
- 미국: EDGAR 전문 검색(efts) 대신 공식 문서가 있는 회사별 최근 제출 목록 `data.sec.gov/submissions/CIK##########.json`.
  대상 회사마다 1회 → 8-K 는 `items` 로 바로 판정, Form 4 는 `primaryDocument`(xsl 경로 앞부분을 떼서 원본 XML)를 최신부터 최대 600건.
  `sec_user_agent()` · 0.2초 간격 · 403/429 처리 그대로. **이 환경에서 data.sec.gov 실제 호출은 확인하지 못함** (형식 샘플로만 검증).
- 수동: `POST /api/disclosures/refresh` 에 `{"backfill": true, "markets": ["KR","US"]}` 또는 `?backfill=1` (소유자 전용).
  그 요청에서 최대 90초, 남은 건 스케줄러가 이어서. 진행 상황은 `/api/disclosures` 의 `status.KR.backfill` (`running` / `done (N건)`).

### 공시 → 종목 상세 · AI 급등락 사유 연결 (PR #65)
- 외부 호출 없이 `disclosure_events` DB 조회만. `app._recent_disclosures(ticker, days, limit)` (= `disclosures.query`).
- 종목 상세: `loadAnalyzeExtras` 시작 때 `/api/disclosures?ticker=&days=30&limit=5` 를 따로 불러(느린 뉴스·AI 를 기다리지 않음)
  `최근 관련 뉴스` 카드 제목 아래 `#discBlock` 에 표시. 0건이면 `hidden`·내용 비움 → 뉴스 카드 간격은 그대로.
- AI 급등락 사유(`get_stock_insight` 의 daily_insight 호출, app.py): `analyze_extra` 가 요청 스레드에서 최근 7일 3건을 읽어 넘김
  → 프롬프트에 `[최근 7일 주요 공시 — 최우선 근거]` 블록(헤드라인보다 앞) + 공시 우선 작성 지시. 공시가 없으면 기존 문구 그대로.
  캐시(4시간)에 `disc`(공시 id 목록)를 저장해 공시 구성이 바뀌면 사유를 다시 만든다. AI 가 없을 때 폴백 문구도 공시를 먼저.
- 참고: 급등락 사유 프롬프트는 `analysis/ai_analysis.py` 가 아니라 `app.py` 의 `get_stock_insight` 에 있다.

### 공시·수주 레이더 1차: DART · SEC EDGAR (PR #63)
- `market/disclosures.py` + `DisclosureEvent`(`disclosure_events`, `external_id` 유니크, `disclosed_at` 인덱스, 30일 보관·하루 1회 정리).
  - 수집기 = "조회 → 이벤트 dict 목록" 함수, 저장·중복 방지·알림은 공통 `save_events` → `notify`. `COLLECTORS` 에
    (이름, 시장, 주기, 시간대 판정, 함수)로 등록. **2차(나라장터 · USAspending.gov)는 수집 함수 하나 + COLLECTORS 한 줄**이면 된다.
  - 스케줄: 새 스레드 없이 `bot_engine._scheduler_loop`(20초) 끝에서 `disclosures.tick()`. DART 평일 08:00~19:30 KST 15분,
    SEC 평일 06:00~22:30 ET 30분. 한 번에 최대 40초(`TICK_BUDGET`). `DISCLOSURES_ENABLED=0` 이면 멈춤. `BOT_SCHEDULER=0` 이면 안 돎.
  - 대상: 섹터맵 유니버스(KR 350 · US 537) + 사용자 보유(실제·모의)·관심종목.
- DART: 기존 `DART_API_KEY`. 오늘 `list.json` 을 페이지로 훑어(재시작 직후 최대 20쪽, 이후 5쪽 · 이미 본 접수번호에서 멈춤)
  보고서명으로 분류: 단일판매·공급계약체결(+해지=negative) · 자기주식 취득 결정/신탁 · 주식소각결정 · 유상증자결정(negative).
  무상증자·자기주식처분 제외. 공급계약은 `document.xml` 원문에서 계약금액·매출 대비 % (한 번에 10건). 링크 `dsaf001/main.do?rcpNo=`.
- SEC: `SEC_USER_AGENT` 헤더(없으면 `TOSS_OWNER_EMAIL` → `VAPID_SUBJECT` 의 이메일로 `StockAnalyzer <이메일>` 자동 구성, 셋 다 없으면 기본값 · PR #64), 요청 간 0.2초, 403/429 면 10분 쉼. `company_tickers.json` 하루 1회(BRK.B ↔ BRK-B).
  최신 공시 Atom 피드(`browse-edgar?action=getcurrent&type=4|8-K&output=atom`)에서 대상 CIK 만.
  Form 4 는 Issuer 항목만 → `index.json` 에서 XML 찾기 → `transactionCode == 'P'` 이고 취득(A)인 비파생 거래만 (M·G·A·F·S 제외).
  8-K 는 피드 요약의 Item 번호, 없으면 `{acc}.hdr.sgml` 의 `<ITEMS>` → 1.01·2.01·2.02 만.
  **클라우드 세션에서는 SEC·DART 실제 호출을 확인하지 못함** (SEC: 권한 거부, DART: 키 없음). 공식 형식을 따른 샘플로만 검증.
  운영 반영 뒤 로그 `[DISCLOSURE] dart: 새 공시 N건` / `sec: …` 와 `/api/disclosures` 결과를 확인할 것.
- API: `GET /api/disclosures?market=&category=&ticker=&days=14&limit=50` (+ 수집 상태 `status`),
  `POST /api/disclosures/refresh` (소유자 전용, 즉시 수집).
- 알림: `user_signal_subscriptions.disclosure_alerts` (무중단 ALTER). 설정 모달 체크박스. `notifier.dispatch_disclosures`:
  켠 사용자 중 보유·관심종목에 새 공시가 있으면 인앱(kind `disclosure`) + 푸시 `[DART 수주] 삼성E&A · 단일판매·공급계약체결` → `/stock/<티커>`,
  한 번에 4건 이상이면 푸시 요약 1건(`/screener?tab=disclosures`).
- 화면: `/screener?tab=disclosures` (4탭, 480px 이하 탭 글자·여백 축소로 한 줄). 시장 · 유형 칩 · URL 동기화(market, cat).

### 체결 대기(PENDING) 신호: 개장 직후 정규장 시가로 즉시 체결 (PR #61)
- `bot_engine.intraday_check` 가 PENDING 종목이 있을 때만 `pending_open_quotes(tickers, market)` 로 오늘 정규장 (시가, 고가, 저가, 현재가) 확보.
  - KR: ① 네이버 실시간 `polling.finance.naver.com/api/realtime/domestic/stock/<코드>` 최상위 `openPrice` (KRX 정규장 값.
    NXT 값은 `overMarketPriceInfo` 안에 따로 있어 쓰지 않음. 오늘 날짜 · `localTradedAt` 09:00 KST 이후 · `marketStatus` OPEN/CLOSE · 값 > 0 만)
    ② 토스 1분봉 09:00 KST 이후 첫 봉 Open ③ 기존 Yahoo 5분봉.
  - US: ① 토스 1분봉 09:30 ET 이후 첫 봉 Open + 현재가는 `get_prices_cached` ② Yahoo 5분봉.
  - 1분봉은 `_first_regular_bar`: 개장 전(프리마켓) 봉 버림, 장 마감 후 봉도 고가·저가에서 제외, 받은 봉이 오늘 개장 전까지 닿지 않으면 None
    (첫 봉이 시가라는 보장이 없음). 페이지 한도 `PENDING_MINUTE_PAGES = 4`.
  - Yahoo 는 남은 종목(보유 ACTIVE + 시가 못 구한 PENDING)만 받는다. 로그 `intraday KR 대기 N종목 시가: 네이버 · 토스 · Yahoo · 미확보`.
  - 끝내 못 구하면 PENDING 유지 → 15:45 / 06:30 장 마감 배치(`track_signals`)가 일봉 시가로 처리 (기존 그대로).
- 2026-11-24 09:27 KST 실제 네이버 응답 확인: 00680K(미래에셋증권2우B) openPrice 7,100 · 005930 openPrice 193,200 (NXT openPrice 188,000 은 별도).
  토스 1분봉은 허용 IP 제한으로 클라우드 세션에서 실제 호출을 확인하지 못함 (단위 테스트는 응답 형식을 흉내 낸 스텁).

### 보유 종목 공통 정렬 · 모의투자 평가금/현재가 토글 제거 (PR #60)
- `static/js/hsort.js` (`SAHoldSort`, 홈·모의투자에서 본 스크립트 앞에 로드): 기준 5종 `value`(평가금액) · `ret`(수익률) · `pl`(평가손익) ·
  `cost`(매입금액 = 매입가 × 수량) · `name`(종목명 `localeCompare('ko')`) + 방향. 금액 기준은 모두 원화 환산(달러 × 현재 환율)으로 비교.
  기준을 바꾸면 기본 방향(종목명 ↑, 나머지 ↓). 현재가가 없는 종목은 방향과 상관없이 맨 뒤, 같은 값은 종목명순.
- 저장: `localStorage` `sa_sort_home_pf` (홈) · `sa_sort_trading_pos` (모의투자). 기본 평가금액순 ↓.
- 홈: 요약과 목록 사이 `#pfSortBar` ('보유 N종목' · [정렬 ▾][↓]). PC 표 머리글(종목 · 수량·매입가 · 평가금액 · 손익·수익률)은 버튼 —
  다른 칸 → 그 기준 기본 방향, 같은 칸 → 방향 반전, 드롭다운과 같은 상태. 손익·수익률 칸은 평가손익·수익률 둘 다 표시(`aria-sort`).
- 모의투자: `평가금 | 현재가` 토글·`setPosView`·`_posView` 삭제, 카드 큰 숫자는 항상 평가금액. 그 자리에 정렬 컨트롤, `원 | $` 유지.
  금·은·동 배경은 표시 순서와 무관하게 수익률 상위 3개(수익 중)에만. 카드에 `data-t` 추가.
  480px 이하에서는 제목 한 줄 + [정렬][방향] … [원|$] 한 줄.

### /ai-bots 모바일 페이지 축소·표 왼쪽 잘림 수정 (PR #59)
- 원인: 보유 포지션 표 마지막 머리글의 `<span class="sr-only">`(position:absolute)가 위치 지정 조상이 없어 `.ab-scroll`(overflow-x:auto)의
  잘라내기를 빠져나가 표 오른쪽 끝(x≈800px)에 놓였다 → 문서 폭 827px → 모바일 브라우저가 페이지 전체를 축소.
  `html, body { overflow-x: clip }` 만으로는 축소를 막지 못했다. 상세를 열 때 `scrollIntoView` 가 가로로도 밀어 표 왼쪽(종목·로고)이 잘려 보였다.
- 수정: `.ab-scroll { position: relative; width/max-width 100%; overflow-x: auto }`, `.sr-only { left: 0 }`(전역),
  `.ab-main > *, .ab-detail, .ab-panel { min-width: 0; max-width: 100% }`, `main { overflow-x: clip }`(sticky 영향 없음),
  상세 열기 스크롤은 `window.scrollTo({top, left: 0})` 세로 전용.
- 교훈: 가로 스크롤 래퍼 안에 absolute 요소가 있으면 래퍼에 `position: relative` 를 준다. 모바일 넘침 점검은 `innerWidth === 기기 폭` 으로 한다
  (축소되면 innerWidth 자체가 커져 scrollWidth <= innerWidth 가 항상 참).

### 회사 로고 공통 컴포넌트 · 6개 화면 확대 (PR #58)
- `static/js/logo.js` (모든 페이지에서 notify.js 앞에 로드): `renderStockLogo(ticker, name, 'xs'|'sm'|'md'|'lg')` = `SALogo.html`.
  크기 xs 22 (자동완성·비교 칩) · sm 24 (AI 봇 표·모의투자 거래 내역) · md 32 (내 포트폴리오·모의투자 보유 카드) · lg 40 (종목 상세 헤더).
  촘촘한 목록(관심종목·스크리너·추세 셋업·비교 표 머리글)은 CSS 로 md 를 28px 로 줄인다.
- 모든 로고 img 는 `loading="lazy" decoding="async"`. 실패·1x1 이미지면 img 를 지우고 이니셜만 남긴다.
- 실패 티커는 `SALogo.failed`(Set) + `sessionStorage['sa_logo_failed']`(최대 500개) → 같은 탭에서는 페이지를 옮겨도 404 를 다시 요청하지 않는다.
  (네트워크 일시 오류도 실패로 기록될 수 있으나 탭을 닫으면 사라진다)
- `.sa-logo::after` 에 `1px rgba(255,255,255,.14)` 테두리 (어두운 배경 로고 대비).
- 적용: 종목 상세 헤더 `#stockLogo` · 모의투자 보유 카드(순위 메달/#번호 → 로고)·거래 내역 · 비교 칩·비교 표 머리글 · AI 봇 보유/매매 이력/신호 검증 ·
  스크리너 행·추세 셋업 카드 · 검색 자동완성 4곳(홈/상세 검색, 포트폴리오 추가 창, 빠른 매수, 비교 검색).
  섹터맵 타일·빠른 선택 칩·오늘의 급등락은 로고 없음(의도).
- 표 셀·카드에서 로고+이름 묶음은 `.lg-id > .sa-logo + .lg-id-text`.
- 서비스 워커 `sa-v60` (logo.js 프리캐시).

### 홈 '내 포트폴리오' 표 리뉴얼 · 회사 로고 (PR #57)
- PC(>768px): 1줄 표 `.pft` (종목 | 수량·매입가 | 현재가 | 평가금액 | 손익·수익률 | 관리). 모바일(≤768px): 같은 DOM 을
  grid-template-areas 로 컴팩트 카드(`로고+이름 · 평가금액/손익 · N주 · 매입가 → 현재가 · 수정/삭제`)로 바꾼다.
- 행 클릭·Enter/Space → `/stock/<티커>`. 수정/삭제 버튼과 링크 클릭은 이동하지 않음. 평가금액(원화 환산) 큰 순 정렬(`window._pfFx`).
- 숫자 포맷 `pfMoney(v, cur, signed)`: 부호를 통화 기호 앞에(`-$23`), 달러는 항상 소수 2자리, 원화는 정수+콤마.
  수량 `pfQty`: 표시만 최대 소수 2자리(`10.23주`), 계산은 원본 수량.
- 로고 `SALogo.html(ticker, name, size)` (notify.js, 전 페이지 공용): 이니셜 배지(티커 해시 색) 위에 `<img loading=lazy>` 를 얹고,
  실패(onerror)·1x1 투명(naturalWidth<8)이면 img 를 지워 깨진 이미지가 보이지 않는다. 한국 종목·지수(`^`)·환율(`=`)은 이니셜만.
- 로고 주소는 환경변수 `LOGO_URL_TEMPLATE` (`{symbol}` 자리표시자, 기본은 무키 FMP image-stock 경로). 클라우드 세션 네트워크에서
  로고 CDN 이 모두 막혀 실제 로드는 확인하지 못했다 → 운영에서 로고가 안 보이면 이 변수로 다른 CDN 을 지정한다.
  지금은 내 포트폴리오·관심종목에만 적용. 다른 목록에 쓰려면 `SALogo.html(...)` 만 넣으면 된다.

### 보류 상한 차등화 · 보류 상태 DB 영속화 (PR #56)
- `history_evidence` 반환값이 `(강도, 이유, 비율)`로 바뀌었다. 강도는 `"strong" | "weak" | "none"`이다.
  - strong = 매수일 수정 종가 × 1.8 ≤ 매입가 → 최대 6시간 보류(`STRONG_MAX_SEC`).
  - weak = 하룻밤 갭만 분할 비율 ±4% → 최대 1시간(`WEAK_MAX_SEC`). 정확히 -50% 같은 실제 폭락이 여기에 걸리므로 짧게 잡았다.
  - none = 4분 1회 보류(`HOLD_MIN_SEC`) 후 `released`.
- 강도는 한 번 확인된 가장 강한 값을 유지한다(weak → strong 승급, 내려가지 않음). 상한은 **처음 근거를 본 시각(`ev_first_at`)부터** 센다. 상한이 지나면 `released=True`이고 그 뒤로는 바로 정상 판정한다.
- 상태 테이블 `drop_hold_states`(`DropHoldState`):
  - 컬럼: kind · target_id · ticker · first_seen_at · ev_first_at · ev_level · released · updated_at, 유니크 `uq_drop_hold(kind, target_id)`.
  - 새 테이블이라 `db.create_all()`이 만든다.
  - DB 조회·저장 실패 시 롤백하고 메모리 `_HOLD`로 폴백한다(메모리에도 항상 같이 적는다).
- 정리: `prune_hold_states`가 `updated_at` 7일 경과 행을 지운다. 장 마감 배치(`check_market`)와 `drop_decision`(한 시간에 한 번)에서 돈다.
- 호출부 변경: `bot_engine.run_market`이 `ev[0] != "none"`으로 판정한다. 문자열 "none"이 참이라 비교식으로 바꿨다.

### 오손절 이중 방어 (PR #55) — yfinance splits 반영이 늦을 때
- `splits.history_evidence(ticker, 매입가, 매수일, df=None)`: 가격 기록으로 분할을 의심한다. 일봉은 토스 수정주가 우선, 없으면 yfinance 1년(10분 캐시)이다.
  - (a) 매수일(또는 직전 거래일) 수정 종가 × 1.8 ≤ 매입가 → 이미 분할이 반영된 기록이다.
  - (b) 최근 3거래일 안에서 하룻밤 갭(전일 종가 ÷ 시가)이 흔한 분할 비율(2·3·4·5·6·7·8·10·12·15·20…)과 ±4% 안이다 → 수정 안 된 기록의 분할 갭이다.
- `splits.drop_decision(kind, id, …)`: 매입가·진입가의 60% 이하일 때 판정한다.
  - 분할 의심이면 `hold`(최대 24시간, `EVIDENCE_MAX_SEC`).
  - 근거가 없으면 첫 감지에서 1회 `hold`하고, 4분 이상 지난 다음 체크에서 `proceed`한다(한 보유 건당 한 번만, `released`). 그래서 실제 폭락·상장폐지가 계속 미뤄지지 않는다.
  - 상태는 메모리 `_HOLD`에 둔다(단일 프로세스, 재시작되면 최대 1회 더 보류).
- 적용:
  - `paper_auto_exits`: 손절이 걸릴 보유 중 -40% 이하만 판정한다. 매수일은 첫 `buy` 거래 시각이다(거래 type은 소문자 `buy`/`sell`).
  - `bot_engine.intraday_check`: ACTIVE 신호를 판정한다.
  - 장 마감 배치 `run_market`: 분할 의심 종목을 그날 `track_signals` 데이터에서 뺀다. yfinance 일봉에 분할이 섞이면 가짜 손절이 나기 때문이다.
  - 매 회차 `guard_drop`(splits 강제 재조회)이 먼저 돌아서, 늦게라도 splits가 들어오면 보정 후 손절을 취소한다.
- 한계: 갭이 정확히 2배(-50%)인 실제 폭락은 분할로 보여 보류된다 → PR #56 에서 weak 로 분리해 최대 1시간.

### 액면분할 자동 반영 (PR #54) — `market/splits.py`, `applied_stock_splits`
- 문제: 분할(예: SNDK 2026-11-20 8:1) 뒤 현재가는 1/8인데 보유 수량·매입가·목표/손절이 그대로라 수익률이 -87%로 보였다. 장중 체크·봇 배치(yfinance 일봉은 분할 반영값)에서 가짜 손절이 날 수 있었다.
- 분할 찾기: `fetch_splits` = yfinance `Ticker.splits`(12시간 캐시, 최근 400일). 분할 시각은 거래 시작 시각(예: 09:30 ET → UTC naive)이다.
- 보정 대상과 규칙: **분할 시각 전에 보유하던 몫**만 고친다.
  - 모의(사용자·봇 계좌): 거래 기록을 재생해 분할 전 수량을 구한다.
    - 새 수량 = 분할 전 × 비율 + 분할 뒤 매수분, 매입가 = 총 원가 ÷ 새 수량.
    - 정수만 남기고 단주는 현재가로 현금 정산한다.
  - 봇 포지션: 수량 × 비율, 진입가 ÷ 비율.
  - 진행 중 봇 신호: 신호가·진입가·목표·손절 ÷ 비율, 체결이 분할 전이면 체결가·최고가도 ÷ 비율.
  - 실제 포트폴리오: 수량 × 비율(소수 4자리), 매입가 ÷ 비율.
  - 목표·손절: 현재가와의 비가 √비율 너머(분할 전 값)일 때만 ÷ 비율. 분할 뒤 새로 잡은 값은 그대로 둔다.
- 멱등성: `applied_stock_splits` 유니크(account_type, holding_id, ticker, split_date). 반영 전에 조회하고, 동시 실행은 모듈 락과 유니크 충돌 시 롤백으로 막는다.
- 알림: 사용자 모의·실제는 `notify_user(kind="split")` `SNDK 8:1 액면분할 반영 (5주 → 40주)`.
- 실행 시점:
  - 봇 장 마감 배치 `run_market` 시작(사후 추적 전)에 `split_market(market)`.
  - 장중 5분 체크에서 매입가·진입가 대비 -40% 이하인 종목은 손절 판정 전에 `guard_drop`(강제 재조회). 분할이 반영되면 그 종목은 이번 회차 청산을 건너뛴다.
  - `/api/trading/dashboard`·`/api/portfolio`에서 사용자별 하루 1회 `check_user`.

### 모의투자 보유 카드 줄 구성 고정 (PR #53)
- 한 `flex-wrap` 줄에 섞여 있던 단가·익절/손절 배지·버튼을 분리했다:
  1. 첫 줄(종목명·평가금·수익률)
  2. 단가 줄 `.tr-unit-row`(1줄)
  3. 손절↔익절 바 `.xbar`, 또는 하나만 예약됐을 때 배지 줄 `.tr-exit-row`
  4. 버튼 줄 `.tr-actions-row`(`grid repeat(3, minmax(0, 1fr))`, 항상 1줄)
- 익절·손절이 둘 다 있으면 바 양 끝에 숫자가 있으므로 알약 배지 `_exitBadge`는 그리지 않는다.
- 들여쓰기는 `--pos-indent`(PC 66px · 모바일 42px)로 줄마다 맞췄다.
- 긴 종목명·티커는 한 줄 말줄임으로 처리한다(이름 링크가 inline이라 말줄임이 안 먹었고, 모바일 첫 줄 이름 칸이 `1fr`이라 평가금과 겹쳤다).

### AI 봇 진입 근거 모달 한국어 라벨 (PR #52)
- `ai_bots.js` `MISSING_LABELS`가 `당시 비어 있던 데이터`의 내부 키를 한국어로 바꾼다.
  - 지금 기록되는 키: `bot_engine.fundamentals_for()`의 `fund_score`·`dcf_fair`·`analyst_target`.
  - 앞으로 늘 수 있는 키(PER·PBR·EPS·뉴스·일정·VIX·거래량 등)도 미리 넣었다. 표에 없는 키는 원문을 이스케이프해 그대로 보여 준다.
  - bot_engine에 키를 추가하면 이 표에도 넣는다(주석 있음).
- `VERDICT_LABELS`: AI 판정 `pass/caution/reject` → `통과/주의/제외`.

### iOS Safe Area · 빠른 선택 칩 1줄 (PR #51)
- `.header`: `position: -webkit-sticky; sticky; top 0` + `padding-top: env(safe-area-inset-top, 0px)`(좌우 inset 포함). 배경은 노치 끝까지 칠하고 `.header-inner`는 안전 영역 아래에 둔다. 안드로이드·PC는 0이다.
- 5개 템플릿 모두 `viewport-fit=cover`, `apple-mobile-web-app-capable`, `apple-mobile-web-app-status-bar-style: black-translucent`로 맞췄다(screener·ai_bots·leaderboard에 추가).
- 하단 플로팅 요소는 `+ env(safe-area-inset-bottom)`을 더한다: `.sc-basket`, `.sc-toast`, `.tr-toast`, `.badge-toast`, `.site-footer`. 전체화면 차트는 원래 적용돼 있었다.
- 로그인 등 모달 `.modal-overlay`는 4방향 safe-area padding을 준다.
- `html, body { overflow-x: clip }`은 유지한다. `clip`은 스크롤 컨테이너를 만들지 않아 sticky를 깨지 않는다(`hidden`과 다름). 지원하지 않는 옛 WebKit은 무시할 뿐 sticky에 영향이 없다.
- 서비스 워커 `sa-v59`:
  - `/auth/*`·`/login`·`/logout`은 가로채지 않는다(OAuth 리다이렉트·쿠키 응답을 캐시하거나 오프라인 폴백으로 옛 화면을 주지 않게).
  - 런타임 캐시는 `res.ok`이면서 리다이렉트가 아닌 응답만 저장한다.
  - Google·카카오 로그인은 `<a href>` 같은 창 이동이다(팝업 아님).
- 모바일(≤640px) `.quick-tickers`: 1줄 가로 스크롤(`nowrap`, `overflow-x: auto`, 스크롤바 숨김, 오른쪽 끝 흐림, 칩 `flex-shrink: 0`). 검색 카드가 212px에서 182px로 줄었다.
- 검증은 Chromium CDP `Emulation.setSafeAreaInsetsOverride`(top 59, bottom 34)로 했다. 실제 iOS 기기·WebKit에서는 확인하지 못했다.

### 모의투자 보유 종목 카드 사용성 (PR #50)
- 단가 줄 `.tr-unit`: `매입 177,700원 → 현재 177,500원 · 10주`. 항상 **종목 통화**(`fmtNative`)로 표시해 익절·손절과 바로 비교할 수 있다. 오른쪽 평가금은 기존대로 원/$ 토글을 따른다.
- 위치 바 `_exitBar(p)`:
  - 익절·손절이 둘 다 있을 때만 `손절 ── ● ── 익절` 한 줄을 그린다(0~100%로 자름). 매입가는 흐린 눈금(`.xbar-buy`)이다.
  - 점 색은 익절 쪽 1/3이면 초록, 손절 쪽 1/3이면 빨강이다.
- 카드 전체(`.tr-pos-card[data-href]`)를 누르면 `/stock/<ticker>`로 간다. 종목명은 `<a>`라 키보드로도 갈 수 있다. 안의 버튼은 `stopPropagation`하고, 텍스트를 선택 중이면 이동하지 않는다. `분석` 버튼은 없앴다.
- 수익률 배지 `%`: 모바일 미디어쿼리의 `.trend-score-v2 .score-suffix { display: none }`이 `%`를 숨기고 있었다. 9px로 보이게 바꿨다(홈 내 포트폴리오 배지에도 적용).

### 추세 셋업 장중 급락 안전장치 (PR #49)
- `item_dict`의 `intraday_drop`: 장중 실시간 값(`live`)이 있고 `live_change_pct ≤ INTRADAY_DROP_PCT(-5.0)`이면 true다.
  - 장 마감 배치가 새로 확정하면 `computed_at`이 바뀌어 live가 무효가 되므로 자동으로 풀린다.
- `_rank` 그룹 순서:
  1. 총점 25 이상 ⚡ 장중 돌파
  2. 일반 셋업(점수순)
  3. ⚠️ 장중 급락 — 돌파여도 여기로 간다.
- `payload`는 시장별로 일반 셋업 상위 `LIST_LIMIT`(40) 뒤에 급락 종목을 최대 `DROP_LIMIT`(10)개 붙인다. 급락 종목이 잘려 사라지지 않고 경고와 함께 보인다.
- `meta[시장].intraday_drops`, `intraday_drop_pct`를 함께 내린다.
- 화면(`screener.js`):
  - 급락 카드에 `.tr-badge.drop` `⚠️ 장중 급락 · 추세 훼손 주의`(툴팁에 오늘 등락률)와 붉은 테두리 `.is-drop`를 표시한다.
  - Perfect Setup은 `🔥 Perfect Setup (어제 종가 기준)`으로 흐리게 취소선을 그어 추천처럼 보이지 않게 한다.

### 한국 종목 전일 종가 기준 통일 (PR #48) — `market/krx_ref.py`
- 현상: 253450.KQ의 등락률이 화면마다 달랐다. 추세 셋업은 33,900원 +8.13%(전일 31,350), 종목 상세는 33,500원 +9.48%(전일 30,600)였다.
- 원인:
  - 네이버(KRX) 공식 기준은 `33,500 / +2,150 / +6.86%`로 전일 종가가 **31,350**이다. yfinance 일봉도 31,350이었다.
  - 종목 상세만 **토스 일봉**(운영 1순위)의 전날 봉 종가를 썼다. 로컬에서 토스 일봉 11/20 종가를 30,600으로 두면 수정 전 코드가 `30,600 / +9.31%`로 그대로 재현됐다.
  - 토스 일봉에 대체거래소(NXT) 시간외 체결이 섞인 것으로 추정한다. 토스 응답은 직접 확인하지 못했다.
- 수정: `market/krx_ref.py`가 네이버 실시간 폴링(50종목 묶음, 1분 캐시)의 `closePrice − compareToPreviousClosePrice`를 KRX 공식 전일 종가로 쓴다.
  - `prev_for_today()`: 마지막 거래일이 오늘이면 그 전일 종가를 쓴다. 개장 전(지난 거래일)이면 그 종가가 오늘 기준이다.
  - `app.prev_closes_today()`: 한국은 krx_ref, 그 외·실패는 스냅샷이다. 스크리너 덧씌우기·관심종목·급등락이 쓴다.
  - 추세 셋업 `_fetch_toss_live`도 한국은 krx_ref를 쓴다.
  - 섹터맵 `fetch_kr`이 행마다 `prev_close`(종가 − 전일 대비)를 보관하고, 토스 경량 갱신이 이 값을 쓴다.
  - 종목 상세(analyze, 한국):
    - 장중에는 전일 종가 = krx_ref.
    - 장 마감·개장 전에는 정규장 종가 = KRX 종가. 실시간가가 없으면 현재가도 KRX 종가로 둔다(토스 일봉 대신).
    - NXT 시간외가가 다르면 `시간외 포함`으로 표시하고 정규장 종가 대비로 계산한다.
  - 분석 캐시 버전을 v3로 올렸다(배포 직후 옛 응답 재사용 방지).
- 남은 것: 종목 상세 차트의 토스 일봉 자체(전날 봉 종가)는 그대로다(표시 가격·등락률만 KRX 기준). 미국 종목은 기존대로 yfinance/스냅샷 기준이다.

### 실시간 시세 토스 1순위 통일 (PR #47)
- **공용 캐시** `toss_api.get_prices_cached(tickers, ttl=20)`:
  - 종목별 인메모리 캐시이고, 만료된 종목만 200개씩 묶어 `get_prices`를 부른다.
  - 스레드 락이 있고, 4,000개를 넘으면 오래된 것부터 정리한다.
  - 토스 미설정·실패·미지원(지수·환율) 종목은 결과에서 빠진다 → 호출하는 쪽이 기존 네이버/yfinance로 채운다.
  - `/api/debug/toss`(소유자)의 `price_cache`에서 적중·호출·크기를 볼 수 있다.
  - `_fetch_current_price`(종목 상세 1초 폴링 등)도 이 캐시를 3초 TTL로 쓴다.
- **등락률**: `toss_api.change_pct(현재가, 전일 종가, info)`. 전일 종가는 저장된 값을 우선한다.
  - `app._snapshot_prev_closes()`: 스크리너 스냅샷이 오늘 것이면 `가격 ÷ (1 + 등락률)`, 지난 날짜 것이면 그 가격.
  - 추세 셋업은 확정 종가(`price`, `base_date < 오늘`)를 쓴다.
  - 섹터맵·급등락은 그날 전체 받기 결과를 쓴다.
  - 토스 응답에 `prev_close`·`change_pct`류 필드가 있으면(스키마 미확인) 마지막 대안으로 쓴다. 거래량은 기존 경로 값을 유지한다.
- **추세 셋업** `refresh_live`:
  - 대상은 돌파 후보 + 화면 상위 셋업(시장당 상위 40, 합쳐 200 이하)이다. 토스를 먼저 쓰고, 빠진 종목만 `_fetch_kr_live`/`_fetch_us_live`로 채운다.
  - `apply_live`는 이제 돌파 후보뿐 아니라 받은 종목 전부에 `live_price`를 쓴다(돌파 판정은 pivot이 있는 종목만).
  - 쿨다운은 15초다. 화면은 버튼에 남은 초를 표시하고, 쿨다운 중 누르면 `방금 갱신했어요 (N초 후 다시 가능)`를 띄운다.
  - 정렬 `_rank`: 총점 `BREAKOUT_PIN_MIN`(25) 이상인 ⚡ 장중 돌파만 맨 위에 고정한다. 저점수 돌파는 점수 자리에 둔다.
- **스크리너**: `/api/screener`의 필터·정렬은 스냅샷 그대로다. 반환 상위 60종목 중 장이 열린 시장만 `_screener_live_overlay()`로 현재가·등락률(시총도 비례)을 덧씌운다.
- **관심종목·내 포트폴리오**: `live_quotes()`·`/api/portfolio`가 토스 1회 배치를 먼저 쓰고, 빠진 종목만 `_quote`/yfinance로 채운다.
- **급등락**: 10분 캐시(전일 종가 포함 `_MOVERS_BASE`)는 그대로 두고, 요청 때 장이 열린 시장만 토스 현재가로 순위를 다시 매긴다(`_movers_live`).
- **섹터맵** `refresh(intraday)`:
  - 그날 첫 슬롯과 1시간마다(`FULL_EVERY`)는 전체 받기(네이버/Yahoo)로 `_BASE`(전일 종가·시총·거래량)를 잡는다.
  - 그 사이 슬롯은 `fetch_toss`(200종목씩, 미국 3회)만 부른다. 토스 결과가 절반 미만이면 전체 받기로 돌아간다.
  - 장 마감 확정(`close`)은 항상 전체 받기다.
  - 측정: 미국 1회 갱신이 54.9초·최대 RSS +18.2MB에서 토스 경로 +1.4MB(네트워크 3회)로 줄었다.
- **봇 장중 체크** `bot_engine.overlay_live()`:
  - Yahoo 5분봉(시가·고가·저가) 위에 토스 현재가를 덮어 고가·저가를 넓힌다.
  - Yahoo에 오늘 봉이 없는 보유 신호는 토스 가격 한 점으로 판정한다(체결 대기 신호는 시가가 필요해 건너뜀).
  - 모의투자 자동 청산 `paper_auto_exits`도 토스 1회 배치를 쓴다.
- 로컬 검증: `scratchpad/fake_toss_server3.py`(스냅샷 가격 × 1.02), `test_rt.py` 43개.

### 토스 계좌 불러오기 버튼: 소유자에게만 (PR #46)
- `GET /api/me`의 `user.can_import_toss`는 `_can_import_toss()` = `toss_api.is_enabled()` 그리고 `_is_toss_owner()`이다. 소유자 판정은 import-toss와 같은 기준(TOSS_OWNER_EMAIL / TOSS_OWNER_USER_IDS, 목록이 비면 로컬 개발에서만)이다.
- `POST /api/portfolio/import-toss`의 403 검사는 그대로 둔다(보안).
- 홈: `#pfTossBtn`은 기본 `hidden`이고, `checkAuth()` 뒤 `_syncTossButton()`이 `can_import_toss === true`일 때만 보인다. 그래서 일반 사용자에게는 `+ 종목 추가`만 보이고, 로그인 확인 전에 깜빡이지도 않는다.
- 모의투자 AI 포트폴리오 점검 `실제` 안내: 일반 사용자에게는 "…종목을 등록한 뒤 점검할 수 있어요", 소유자에게는 "…등록하거나 토스 계좌를 불러온 뒤…"를 보여 준다(`#reviewRealHintPlain` / `#reviewRealHintToss`).

### `시간외 포함` 배지가 NVDA에서 빠지던 문제 (PR #45)
- 원인: 장이 닫혀 있을 때 토스 일봉 끝에 시간외 체결로 만들어진 다음 거래일 봉(예: 11/23)이 붙어 있으면 다음 일이 겹쳐 일어났다.
  - 그 봉 종가(130.03)가 토스 현재가와 같아 기존 로직이 '실시간 아님'(`realtime_source=None`)으로 처리했다.
  - `regular_close`도 130.03이 돼 배지가 안 나왔고, `장 마감 · 11/23 기준`으로 보였다. fake 서버로 수정 전 코드에서 재현했다.
- 수정:
  - `last_regular_session_date()`와 `regular_session_close()`가 '끝난 정규장' 날짜(미국 16:00 ET / 한국 15:30 KST 이후면 오늘, 아니면 직전 평일) 이하의 마지막 봉을 정규장 봉으로 본다. 그 뒤에 봉이 더 있으면 시간외 봉으로 보고 다음처럼 처리한다.
    - 현재가 = 그 가격
    - 등락 = 정규장 종가 대비
    - `data_timestamp` = 정규장 봉
  - `extended_hours_flag()`는 출처를 토스로 한정하지 않는다. 실시간가(토스·네이버·Yahoo)이거나 시간외 봉이면 판단한다. 토스 시세 응답에는 세션 필드가 없다(사용자 확인).
  - 분석 DB 캐시 키에 `_ANALYZE_VER`(v2)를 넣었다. 또 DB에서 메모리로 복원할 때 원래 만든 시각을 유지한다. 전에는 재시작 직후 옛 응답이 최대 10분 다시 쓰였다. 응답 필드를 바꾸면 버전을 올린다.
  - `_formatBarTimestamp()`는 봉 시각 문자열의 날짜를 그대로 쓴다. KST 자정 봉이 다른 시간대 브라우저에서 하루 전으로 보이던 것을 고쳤다.
- 한계:
  - 미국 장 마감 뒤(16:00 ET 이후)에 토스가 같은 날 봉 종가를 애프터마켓 가격으로 갱신한다면 정규장 종가와 구분할 수 없다. 이번 사례(GOOGL)에서는 갱신하지 않았다.
  - 공휴일은 모른다.

### 종목 헤더 `시간외 포함` 배지 (PR #44)
- 토스 실시간가가 프리·애프터마켓(국내는 시간외·대체거래소) 체결가를 반영하면 상단 현재가와 차트 일봉 종가가 달라 보인다. 이를 안내한다.
- `extended_hours_flag()`의 조건(모두 만족):
  - `realtime_source == "toss"`
  - 정규장이 아님
  - 최신 일봉 종가(`regular_close`)와 0.05% 이상, 그리고 최소 단위(0.01달러 / 1원) 이상 차이
  - 조건을 만족하면 응답에 `is_extended_hours_price: true`가 실린다. `regular_close`는 항상 실린다.
- (PR #45: 사용자 확인 결과 세션 필드 없음) 토스 `/api/v1/prices` 응답에 세션 구분 필드가 있는지는 공식 스펙을 확인하지 못했다(이 세션 네트워크에서 openapi.tossinvest.com 접근 불가). 그래서 `toss_api._session_of()`가 이름에 session·marketStatus 류가 들어간 문자열 필드를 찾아 PRE/AFTER/EXTENDED…면 `extended`, REGULAR면 `regular`로 판단하고, 이 값이 가격 비교보다 우선한다. 필드가 없으면 가격 비교만 쓴다.
  - 운영 서버에서 실제 응답 키를 한 번 확인해 두면 좋다.
- 화면: 장 상태 줄(`🔒 장 마감 · 11/20 (금) 기준`) 옆에 `.ext-badge` `시간외 포함`과 `정규장 종가 $265.29`가 붙는다(한국은 `원` 정수). 모바일에서는 다음 줄로 내려간다.
- 로컬 검증은 `scratchpad/fake_toss_server.py`(토스 가격만 흉내)로 했다.

### 시장 컨텍스트 5줄 + 시장 분위기 요약 (PR #43)
- `build_market_context(ticker, is_kr, 종목 등락률)`이 `stock_data["market_context"]`(5줄)와 `stock_data["market_mood"]`를 만든다. 추가 2줄은 **이미 메모리·DB에 있는 값만** 쓴다(외부 호출 0회, 단위 테스트에서 yfinance·requests를 막고 확인). 기본 3줄은 기존 `fetch_market_context`(10분 캐시) 그대로다.
  - 미국 종목: S&P 500 · Nasdaq · VIX + **USD/KRW 환율** + **소속 섹터**
  - 한국 종목: KOSPI · KOSDAQ · 환율 + **S&P 500** + **소속 섹터**
  - 지수·환율은 `_cached_quote()`가 찾는다. 순서는 반대편 시장 컨텍스트 캐시(`_MARKET_CACHE`) → 홈 시황 캐시(`_MARKET_OVERVIEW_CACHE`)이고, 12시간 넘은 값은 쓰지 않는다. 환율은 마지막으로 모의투자 환율 캐시(`_FX_CACHE`, 등락률 없음)를 본다. 다 비어 있으면(서버 재시작 직후 아무도 홈·다른 시장을 안 본 경우) 그 줄은 생략한다.
  - 소속 섹터는 `data/sector_universe.json`으로 종목 → 섹터 키를 찾고, 섹터맵 스냅샷(`sector_map.get`, 메모리 → DB)의 시총가중 등락률과 상승·하락 수를 쓴다. 미매칭이면 생략한다.
- `market_mood()`(규칙 기반, AI 없음) 우선순위:
  1. VIX ≥ 30 → 변동성 경계(빨강)
  2. 지수 ≤ -0.3% & 섹터(없으면 종목) 강세 → 상대 강세(파랑)
  3. VIX ≥ 20 & 지수 약세 → 변동성 확대(주황)
  4. 지수 ≥ +0.3% & 섹터 강세 → 우호적(초록)
  5. 동반 약세(주황) / 섹터 소외(중립) / 지수 강세·약세 / 보합권
  - 대표 지수는 미국 S&P 500, 한국 KOSPI(.KQ는 KOSDAQ)다.
- 화면: `#marketMood`가 카드 맨 아래(`margin-top: auto`)에 오고, 톤별 색은 `.mc-mood.tone-*`이다.

### 종목 상세 Row 레이아웃 개편 (PR #42) — 세로 2컬럼 → 가로 행 분리
- 상단을 큰 세로 2컬럼으로 묶어 두면 카드 조합(보유·이벤트 개수·봇 유무)에 따라 한쪽 아래에 구멍이 생겨, 행 단위로 나눴다. PR #41의 `_balanceStockColumns()`(이벤트 카드 좌우 이동·짧은 쪽 늘리기)는 지웠다.
  - **Row 1** `.main-grid`: 차트 ↔ 종합 분석 판단 + 주요 지표. `align-items: stretch`이고, 차트 카드 높이가 우측과 같아지도록 `SAChart.fitTo(우측 높이)`가 메인 차트 높이만 360~760px 안에서 조정한다(`S.mainFit`). 차트를 그린 직후(chart.js `render` 끝), 우측 카드 크기 변화(ResizeObserver), 창 크기 변경 때 main.js `_fitRow1()`이 부른다. 1열(≤1024px)과 전체화면에서는 조정하지 않는다. 차트가 최소 높이보다 더 필요하면 우측 마지막 카드(주요 지표)가 늘어나 채운다.
  - **배너** `#botStatusCard.bot-banner`: Row 1과 Row 2 사이의 전폭 1줄. 봇이 없으면 숨김이라 높이 균형에 영향이 없다. 봇 행은 `repeat(auto-fit, minmax(340px, 1fr))`.
  - **Row 2** `.info-grid`: 내 포지션 | 시장 컨텍스트 | 다가오는 이벤트, `repeat(3, minmax(0, 1fr))` + `align-items: stretch`. 셋 다 항상 보인다(시장 지표가 없으면 안내 문구). 태블릿(≤1024px)은 내 포지션 전폭 + 아래 2열, 모바일(≤640px)은 1열.
  - **Row 3**: 기존 상세 분석 탭 그대로.
- 내 포지션은 3열 폭(약 420px)에 맞춰 손익 헤드·그리드·보강 줄 패딩과 글자 크기를 줄였다. 값은 한 줄(`white-space: nowrap`)이다.

### 종목 상세 좌우 밸런스 · AI 봇 현황 · 내 포지션 보강 (PR #41) — 배치는 PR #42에서 Row 레이아웃으로 대체
- **강제 세로 확장 제거**: `.main-grid`를 `align-items: start`로 바꾸고 `#positionCard`의 `flex-grow`·`min-height:260px`와 `.col-side` 마지막 카드 `flex-grow`를 지웠다. 카드는 자기 콘텐츠 높이만큼이다.
- **다가오는 이벤트 배치**: 템플릿에서는 좌측 컬럼(내 포지션 아래)에 둔다. PC 2열(>1024px)에서는 `_balanceStockColumns()`가 이벤트를 뺀 두 컬럼 높이를 재서 합쳤을 때 차이가 더 작은 쪽 컬럼 끝에 붙인다(카드 크기 변화는 ResizeObserver로 다시 계산). 그래도 남은 차이가 120px 이하이면 짧은 컬럼의 마지막 카드만 그만큼 `min-height`를 줘 두 컬럼 아래 끝을 맞춘다(큰 차이는 자연 높이 그대로). 1열(≤1024px)에서는 JS가 우측 컬럼 끝으로 옮겨 기존처럼 맨 아래에 둔다(`display: contents`로 컬럼을 풀면 차트 카드가 툴바 폭만큼 넓어져 모바일에서 넘쳤다).
- **AI 봇 현황 미니 카드** (`#botStatusCard`, 내 포지션 바로 위): `GET /api/stock-bots/<ticker>`가 DB만 읽어 이 종목을 OPEN 보유 중인 봇과 최근 7일(`created_at`) 신호가 있는 봇을 돌려준다. 하나도 없으면 카드가 숨겨진다. 보유 중 수익률은 화면이 분석 현재가로 계산한다. 링크는 `/ai-bots#<전략 key>`(상세 자동 열림).
- **내 포지션 보강** (보유 종목만):
  - 금액·비중 줄: 총 매입금, 현재 평가금, 포트폴리오 비중.
  - 비중은 `_portfolio_weight()`가 계산한다. 이 종목은 분석 현재가, 다른 종목은 `screener_snapshots.price`, 없으면 매입가를 쓰고 외부 시세는 부르지 않는다. 통화가 섞이면 USD를 환율(10분 캐시)로 환산한다.
  - 시나리오 줄: 종합 판단의 목표가(현재가보다 위)·손절가(현재가보다 아래)가 유효할 때만, 매입가 기준 예상 손익(금액·%)을 보여 준다.
- 함께 고침: 미보유 카드가 `stock.price`(없는 필드)를 읽어 현재가가 안 보이던 것을 `current_price`로.

### 종목 상세 차트 아래 거래 버튼 정리 (PR #40)
- 차트 아래 2줄 버튼(`💰 모의 매수`·보유 시 `💸 모의 매도`·`📊 모의투자 대시보드` / `📁 포트폴리오 추가매수`·`📁 포트폴리오 매도`·`🗑 포지션 삭제`)을 없앴다. 차트 카드 다음에 바로 `내 포지션` 카드가 16px 간격으로 온다.
  - 모의 매수는 `종합 분석 판단` 카드의 `모의 매수`(→ `/trading?buy=`)로, 모의 매도는 `/trading`에서 한다.
  - 실제 포트폴리오 관리는 `내 포지션` 헤더 우측 `포트폴리오 관리 →`(로그인 시에만)로 홈 `내 포트폴리오` 탭에 간다. 미보유일 때 카드 안 `+ 포트폴리오에 추가` 버튼은 그대로다.
- 홈 `/#portfolioSection`: 섹션이 로그인 확인 뒤 비동기로 나타나 기본 앵커 이동이 안 되므로, `loadPortfolio()`가 포트폴리오 탭을 열고 `_scrollToPortfolioSection()`으로 고정 헤더 아래에 맞춘다. 위쪽 시황 카드가 늦게 그려지며 밀어내므로 4초 동안 몇 번 다시 맞추고, 사용자가 스크롤·터치하면 멈춘다.
- 함께 지운 미사용 코드: `index.html`의 `sellModal`·`paperBuyModal`·`paperSellModal`, `main.js`의 `renderTradeActions`, 실보유 매도(`openSellModal`·`submitSellHolding`), 분석 페이지 모의매매 블록 전체(`renderPaperTradeActions`·가격 폴링·`submitPaperBuy/Sell`·`_stepPaper`), `currentPositionId`, CSS `.trade-actions`·`.trade-btn`·`.live-price-tag`·`.price-readonly`·`.price-hint`. 홈 포트폴리오가 쓰는 `openAddModal`·`openEditModal`·`deleteHolding`은 남겼다. `/trading`의 매수·매도 모달(`tradeBuyModal`·`sellModalName` 등)은 별개다.

### 모의투자 2차 (PR #39) — 목표가·손절가 자동 청산 예약 · 원클릭 모의 매수
- **모델**: `paper_holdings.target_price`, `stop_loss_price` (Float, nullable, 종목 통화 기준). 시작 시 inspector 로 없을 때만
  `ALTER TABLE ADD COLUMN` (PostgreSQL·SQLite 공통, 무중단). 봇 계좌는 예약을 쓰지 않는다.
- **API**: `POST /api/trading/buy` 에 선택 `target_price`·`stop_loss_price` — 체결가 기준 `목표가 > 체결가 > 손절가` 를 **매수 전에** 검증(틀리면 400, 매수 안 함).
  키를 안 보내면 기존 예약 유지(추가 매수). `PATCH /api/trading/holdings/<ticker>/targets` — 보낸 키만 변경, `null`/`''` = 해제, 현재가로 검증, 미보유 404.
  `/api/trading/dashboard` 보유 종목에 예약 포함.
- **자동 청산** `app.paper_auto_exits(market)`: `bot_engine._scheduler_loop` 의 장중 5분 슬롯에서 `intraday_check` 다음, 같은 `_RUN_LOCK` 안
  (`bot_engine.D["paper_exit"]`, 새 스레드 없음). 예약이 없으면 쿼리 1번으로 끝(시세 조회 0). 예약 종목만 `_fetch_current_price`(토스 → 네이버 → yfinance).
  `현재가 >= 목표가` → `[자동 익절]`, `<= 손절가` → `[자동 손절]` 전량 `paper_sell`(수수료·현금·거래 기록 재사용, 메모 `[자동 익절] 목표가 $240.00 도달`).
  중복 방지: 행 `with_for_update()` → 예약·수량 재확인 → 예약을 먼저 지우고 매도 → 커밋. 알림 `notifier.notify_user`(인앱 kind `paper_exit` + 웹 푸시, 링크 `/trading`).
  ⚠️ `BOT_SCHEDULER=0` 이면 봇 스케줄러와 함께 자동 청산도 돌지 않는다. 장중(정규장)에만 확인, 공휴일은 판단 못 함. Yahoo 폴백 시세는 지연될 수 있어 체결가가 예약가와 다를 수 있다.
- **화면**: 매수 모달에 접이식 `목표가 · 손절가 자동 예약 (선택)`(예상 수익률·손실률·손익비, 검증 시 매수 비활성). 보유 종목에 `익절 · 손절` 배지와
  `목표/손절` 버튼 → 예약 모달(현재가·매입가 대비, 저장·해제·ESC).
- **원클릭**: `/trading?buy=T&target=&stop=&memo=` (로그인 시 매수 창 자동 + 프리필, 주소는 `/trading` 으로 정리, 비로그인은 로그인 안내 그대로).
  종목 상세 `종합 분석 판단` 카드 `모의 매수`(관망이거나 `목표 > 현재가 > 손절` 이 아니면 목표·손절 생략). AI 봇 상세 보유 포지션 · 진행 중(ACTIVE) 신호에 `따라 사기`(메모 `[봇 이름 신호]`).
- 함께 고침: 빠른 매수에서 Enter 직후 늦게 도착한 자동완성 응답이 닫힌 목록을 다시 열어 보유 종목을 가리던 문제(`_qbCloseList` 가 대기 중 검색 무효화).

### 모의투자 1차 리뉴얼 (PR #38) — 빠른 매수 · 실전형 모달 · 내 자산 · 거래 내역
- **빠른 매수**: `/api/search` 실시간 자동완성(KR/US 배지, ↑↓ Enter, 늦게 온 검색 결과 무시) → 항목을 고르면 바로 매수 창.
  시세 받는 동안 입력·버튼 비활성 + 스피너. 시세는 `/api/realtime-price`(실패 시 일봉 종가).
- **매수·매도 모달**: 체결가는 읽기 전용 시세 박스 + `실시간`/`장 마감 종가` 배지(`/api/realtime-price` 의 `market_open` =
  `trend_setups.session_progress`, 공휴일은 모름). 2초 폴링. `최대 N주 가능`(현금 ÷ (원화 환산가 × 1.001)) · 10/25/50%/최대,
  매도는 25/50%/전량. 빈 값·0 이하·소수·현금(보유 수량) 초과면 실행 버튼 비활성 + 이유. `종목 분석 보기 →`, 메모 예시 원화/달러 분기.
  `alert` 대신 토스트·모달 안 오류 문구.
- **내 자산**: `닉네임`(현재 값 미리 채움, X·취소·ESC, 자동 안내를 취소하면 7일 미룸) · 새로고침(회전 + `HH:MM:SS 갱신` + 토스트) ·
  `계좌 초기화`(다크 확인 모달, 포커스 '취소'). 현금/원화 주식/달러 주식 비중 바, MDD(`stats.max_drawdown_pct`, 일별 스냅샷 기준). 이모지 제거.
- **자산 추이**: X축 `M/D`, 크로스헤어 `YYYY-MM-DD`. 벤치마크 기준을 '시작일 당일 또는 직전 거래일 종가'로 바꾸고(주말 시작이면 그날 0%),
  `_ffill_benchmark` 로 내 스냅샷 날짜(주말·휴장일)에 직전 값을 채워 선이 이어짐.
- **기타**: `보유 종목 (N개)`(card-title 이 flex gap 8px 라 span 이 벌어졌다), 배지 칩 버튼(툴팁 이름 — 조건, 탭하면 아래 라벨, 개수는 화면 목록 기준),
  AI 코치/점검 비활성 스타일 + `거래 n/5건`·`보유 n/2종목`, '실제' 선택 시 홈 → 내 포트폴리오 안내(`real_holdings_count`).
  거래 내역: 전체/매수/매도 + 종목명·티커 검색(최근 200건), 체결 시각·배지·수량×단가·금액·수수료·실현손익·메모, 760px 이하 카드형.
- **버그**: 거래 시각이 시간대 없는 UTC(`datetime.utcnow`)라 브라우저가 현지 시각으로 읽어 **9시간 이르게** 보였다 → `parseServerTime` 이 'Z' 를 붙임.

### 헤더 프로필 드롭다운 · 메뉴 중앙 · 카드 간격 16px (PR #37)
- **프로필 메뉴**: 헤더의 별도 `로그아웃` 버튼 삭제. 아바타(`.profile-trigger`) → `.profile-dropdown`(이름·이메일 · 알림 설정 · 로그아웃).
  마크업은 `_auth_area.html`(서버)과 `notify.js` 의 `SAProfile.html(user)`(main·trading·leaderboard JS 가 /api/me 뒤 다시 그림)이 같다.
  바깥 클릭·ESC(포커스 복귀)·↑↓·Tab 닫힘, 알림 패널과 동시에 안 열림. 예전 ≤430px 아바타 숨김 규칙은 해제(로그아웃 경로라서).
- **헤더 3영역**: 모든 폭에서 `grid-template-columns: minmax(0,1fr) auto minmax(0,1fr)` → 메뉴 중심 = 화면 중심(360·390·600·1440 확인).
  로고 글자는 520px 미만에서만 숨김. 768px 이하는 32px 원형 아바타(이름·화살표 숨김).
- **카드 간격** `--card-gap: 16px`: 발굴·AI 봇·모의투자·랭킹 위 여백 16, 카드 사이 16(발굴 14→16, AI 봇 카드 격자 12→16,
  모의투자 `#tradingDashboard` 를 flex column 으로 — 예전엔 카드 사이 0px). 종목 상세: 검색바 위·아래 16, 차트 아래 거래 버튼 줄 간격 16.

### 레이아웃 정돈 (PR #36) — 공통 폭 1340px · 상세 컴팩트 검색바 · 홈 카드 간격
- **공통 폭**: `:root --page-max: 1340px`, `--page-pad` 24 / 16(≤768) / 10(≤480) / 8(≤350)px. 헤더·검색·대시보드·포트폴리오·상세(`.result`)·
  발굴·AI 봇·모의투자·랭킹·푸터 컨테이너가 모두 같은 규칙 → 페이지를 오가도 콘텐츠 끝선 일치(1440px 에서 74~1366). 랭킹은 800px → 1340px.
- **종목 상세 검색바**: body 클래스(`stock-mode`/`home-mode`)를 서버가 렌더(깜빡임 없음). 상세에선 `.search-row` 안의 `.search-back`(← 홈으로)
  + 검색창 + 분석하기 한 줄, 제목·빠른 선택·예전 `#backToHome` 숨김. 모바일은 ← 홈으로 윗줄. 차트 시작 위치 714 → 556px(PC).
- **홈**: 세로·가로 간격 16px(`--page-gap`), `.md-duo` stretch + 안내 문구 카드 바닥, 시장 현황 769px 이상 `repeat(6, minmax(0,1fr))`.
  급등락 각 8개(`/api/market/movers`), 급등 열에 0% 이하가 섞이면 제목 `상대 강세`(급락 열에 0% 이상이면 `상대 약세`).
- **트리맵**: 타일 좌표를 정수 px 로 반올림(이웃이 같은 경계값 공유) + 모든 칸 2px 테두리·8px 모서리 → 칸 사이 틈 어디서나 4px.
  `.hm-treemap` 을 좌우 2px 넓혀 색 영역이 카드 안쪽 끝선과 맞음.

### 분·시간봉 토스 1분봉 하이브리드 (PR #34)
- 토스 `/api/v1/candles` 는 **`1m`·`1d` 만 공식 지원**(5m·10m·1h·60m 미지원, 사용자가 공식 스펙으로 확인). PR #33 의 후보 간격 시도 로직은 삭제.
- `toss_api.get_minute_df`: `interval=1m`, 200봉 × 최대 8페이지(≈ 정규장 4거래일) · 2초 예산, 20초 캐시, 거래소 시간대로 변환.
  `resample_minutes(df, 10|60, market)`: 버킷을 장 시작에 맞춤(한국 09:00·10:00…, 미국 1시간 09:30·10:30…), 라벨 = 버킷 시작, 체결 없는 버킷 제거.
  `get_intraday_df`: 페이지 한도로 잘린 가장 오래된 날은 버리고 완전한 날부터 리샘플.
- `app._get_intraday_df`: yfinance(1h 3mo / 5m 1mo→10분)를 베이스로 깔고 `merge_intraday` 로 **토스 구간 첫 봉 이후를 전부 토스 봉으로 교체**
  (중복 시각 없음). 한국장 14:50~15:30(동시호가 15:30 봉 포함)과 당일 실시간 봉이 채워진다.
  source: `toss_hybrid`(병합) / `toss`(yfinance 실패) / `yfinance`(토스 실패·빈 응답·키 없음). `지연 시세` 배지는 한국 종목 + `yfinance` 일 때만.
- **로그**: `[intraday] {ticker} {interval}: toss_1m=N → resampled=M, total=T, source=…` — 전용 로거 `stockanalyzer.intraday`(INFO, stderr).
  (PR #34 후속 커밋) 예전엔 `app.logger` 레벨 설정이 없어 운영(gunicorn)에서 info 가 전부 버려졌다(직전 main 을 gunicorn 으로 띄워
  확인: 앱 info 0줄, `[TRENDS] 워밍업 확인 시작` 도 안 찍힘). → `LOG_LEVEL`(기본 INFO)로 `app.logger.setLevel`. 분·시간봉 로거는
  `app.logger.getChild("intraday")`. 요청마다 여러 줄 나오던 `[KR qtr]`·종목별 `[DART]`·`[events]`·`[EPS est]`·`[analyze] DB 캐시` 19곳은 DEBUG 로.
  확인(gunicorn 1워커·8스레드): INFO 에서 `[intraday]`·`[TRENDS]` 출력·중복 없음, WARNING 이면 숨김, `debug`(소문자)면 DEBUG 까지, 잘못된 값은 INFO.

### 차트 10분봉 · 1시간봉 (PR #33)
- 봉 단위 `10분 · 1시간 · 일봉 · 주봉 · 월봉`. `/api/chart?interval=10m|1h` 만 분·시간봉을 주고, 종합 분석(`/api/analyze`)은 일봉 기준 그대로
  (main.js `_analyzeInterval()`; 분봉 보는 중 다시 분석하면 차트만 분봉으로 다시 받음). 봉 전환 요청은 마지막 것만 그림(`_chartReqSeq`).
- **데이터**: `app._get_intraday_df` → 1순위 `toss_api.get_intraday_df`, 2순위 yfinance (`1h`: period 3mo, `10m`: 5분봉 1mo → `10min` 리샘플).
  메모리 캐시 10m 60초 · 1h 180초(최대 60개). 응답 `chart_source`('toss'|'yfinance'), `chart.tz`, `chart.intraday`.
- (PR #34 에서 교체) 토스 후보 간격 시도 → 토스 1분봉 리샘플 + yfinance 병합. 위 절 참고.
- **시간**: 분·시간봉 `dates` 는 Unix 초. chart.js 가 거래소 현지 시계(한국 KST, 미국 ET, 서머타임 포함)로 옮겨 그리고,
  X축·크로스헤어·범례에 `YYYY-MM-DD HH:MM KST|ET`. 한국 종목 분·시간봉이 yfinance 면 `지연 시세` 배지.
- **기간 버튼 자동 전환**: 10분 `1D·3D·5D·1M·전체`(1D/3D/5D 는 거래일 수), 1시간 `5D·1M·3M·전체`, 일·주·월 기존. 분·시간봉 기본·리셋 = 최근 100봉.
- 관찰: yfinance 한국 5분봉은 14:55 봉까지만 오고(장 마감 동시호가 구간 없음), 1시간봉은 14:00 봉이 마지막이었다 (2026-11-20 데이터).
- 툴바 1줄을 봉 단위 5개 + 확대로 바꾸고 캔들/라인은 3줄(지표 줄) 앞으로 옮김 (390px 에서 확대 버튼이 밀려나던 문제).

### 종목 상세 차트 v2 (PR #32) — 모바일 터치·가독성 전면 개선
- 차트 코드를 `main.js` 에서 **`static/js/chart.js`** 로 옮겨 새로 작성. API(`/api/chart`)와 지표 계산은 그대로.
  main.js 는 `renderCharts(data)` 만 부르고, 툴바는 chart.js 가 이벤트 위임으로 처리(`window.SAChart` 로 상태 확인 가능).
- **터치**: `handleScroll.vertTouchDrag=false`(세로 스와이프 = 페이지 스크롤), `horzTouchDrag=true`, `kineticScroll {touch:true, mouse:false}`,
  `trackingMode.exitMode = OnTouchEnd`(누르고 있으면 크로스헤어, 떼면 해제).
- **동기화**: 세 차트에 같은 날짜 칸(값 없으면 빈 칸)을 넣어 봉 번호를 맞춘 뒤 `subscribeVisibleLogicalRangeChange` 로 논리 범위,
  `setCrosshairPosition` 으로 크로스헤어를 복사. LWC 범위 이벤트는 **비동기**라 '프로그램이 정한 범위'(`S._setRange`)와 비교해
  사용자 조작일 때만 기간 프리셋 강조를 끈다.
- **툴바 3줄**: 캔들/라인·일봉/주봉/월봉·⛶ 확대 / 1M·3M·6M·1Y·전체·↺ 리셋 / MA·BB·일목 | RSI·MACD | 색상. 모바일은 각 줄 가로 스크롤.
  기본 기간: 일봉 6M, 주봉 1Y, 월봉 전체. 리셋 = 기본 기간 + 가격축 자동 + 우측 여백 5봉.
- **가독성**: 차트 밖 상단 고정 범례(날짜·시고저종·등락률·거래량), 메인 하단 18% 거래량 히스토그램, 일목 구름대(시리즈 프리미티브, alpha 0.14),
  기본은 MA 만 켬. RSI/MACD 는 PC 기본 켬, 640px 이하 기본 끔. 보조 차트 왼쪽 위에 현재값 라벨. 시간축은 맨 아래 차트에만.
  원화 정수·쉼표, 달러 `$`·소수 2자리. 캔들 색: 한국 종목 빨강↑/파랑↓, 미국 초록↑/빨강↓ 자동 + 툴바 토글.
- 저장(localStorage): `chartInd`(MA/BB/일목), `chartSubs`(RSI/MACD), `chartColor`('auto'|'kr'|'us').
- 전체화면: `.chart-card.is-fullscreen`(fixed, inset 0, z 9999), 높이는 차트 시작 위치~화면 끝 실측, Esc·닫기, 배경 스크롤 잠금.
- 다시 그릴 때 이전 차트를 `chart.remove()`·ResizeObserver 해제 (예전엔 봉 전환마다 차트가 쌓였다).

### 모바일 반응형 일괄 정리 (PR #31) — 갤럭시 폴드 커버·펼침, 360~720px
- **발굴 세부 필터 오버플로우**: `.sc-filter-grid` 가 `repeat(2, 1fr)` 라 열 최소 폭이 입력창 고유 폭(약 298px)을 따라가
  360px 에서 카드 밖으로 313px 넘쳤다. `minmax(0, 1fr)` + 입력창 `width:100%; min-width:0; box-sizing:border-box`, 480px 이하 1열.
- **헤더**: 로고를 `<span class="logo-icon">` + `<span class="logo-text">` 로 나눠 560px 이하에선 글자 span 만 숨김(`::first-letter` 핵 삭제).
  메뉴 5개 여백: 768px(10px) → 640px(8px) → 540px(7px/12px) → 400px(5px/11.5px) → 350px(4px/11px).
  768px 이하에선 프로필 이름을 숨기고 32px 정원형 배지(430px 이하는 기존대로 아바타 숨김, 종·로그아웃만).
  검증 중 발견: **로그인 상태 481~600px(폴드 펼침)에서 '로그아웃'이 화면 오른쪽 밖으로 최대 74px 밀려 있었다** (body clip 때문에 가로 스크롤 없이 잘려 보임). 위 단계로 해소.
- AI 봇 '표로 보기' 표가 스크롤 래퍼 없이 344px 에서 넘쳐 `.ab-scroll` 로 감쌈 (ai_bots.js).
- 종목 상세 하단 그리드(`.bottom-grid`)도 `1fr` 최소 폭 문제로 481~560px 에서 애널리스트 카드가 화면 밖(563px)으로 넘쳤다 →
  `minmax(0, …)` + 애널리스트 행 항상 줄바꿈 허용(데스크톱 좌측 열에서도 날짜가 아래 줄로 내려감).
- **전역**: `html, body { overflow-x: clip }` (sticky 헤더 유지). AI 봇 모달 `width: min(520px, calc(100vw - 24px))`.
  스크리너 모바일 카드 종목명 줄바꿈, `.ab-scroll` 터치 스크롤, 종목 상세 DCF 기준점 480px 이하 한 줄씩(라벨 왼쪽·값 오른쪽),
  모의투자 빠른 매수 버튼 인라인 스타일 → `.qb-submit` (768px 이하 전체 폭).
- 확인 방법: 화면 밖 요소 검사(스크롤 컨테이너 안은 제외)를 body clip 과 무관하게 따로 돌린다 — clip 때문에 scrollWidth 만으로는 넘침이 가려진다.

### 추세 셋업 2단 하이브리드 + 메뉴 개편 (PR #30)
- **메뉴**: `홈(/) · 발굴(/screener) · AI 봇 · 모의투자 · 랭킹` (주소는 그대로). 종목 상세의 `← 홈으로`.
- **홈 하단 탭**: `내 포트폴리오 | 관심종목` 2개 (포트폴리오 기본). 추세 탭과 예전 수동 스캔 JS(887종목 × 73초 재스캔) 삭제.
  오늘의 급등락 카드 머리에 `🔥 오늘의 추세 셋업 보러가기 →` (`/screener?tab=trends`).
- **발굴 3탭** `종목 스크리너 | 추세 셋업 | 종목 비교`. `?tab=trends` 는 서버가 첫 탭을 정해 깜빡임 없음.
  추세 셋업 카드: 스파크라인·점수·배지·태그·돌파 기준가·☆ 관심종목·+ 비교 담기(스크리너와 같은 플로팅 바구니 → 비교 탭).
  시장(전체/한국/미국)·패턴(전체/Perfect/장중 돌파/Stage2/52주 신고가) 필터는 받은 데이터로 즉시 거름(재요청 없음).
- **1단 장 마감 확정**: `bot_engine.run_market` 의 `on_features` 훅 → `app._on_batch_features` 가 스크리너 기술 지표와
  `trend_setups.on_batch` 를 함께 부른다. 봇이 받은 1년 일봉 재사용(추가 다운로드는 지수 2개뿐), 종목당 약 5ms.
  펀더멘탈 25점은 스크리너 스냅샷 4팩터(종합 15 · 성장성 5 · 수익성 5) → 종목별 재무 조회 없음.
  돌파 기준가: 52주 고점 -3% 이내면 52주 고점, 아니고 주봉 BB 수축이면 최근 20거래일 고가.
- **2단 장중**: `sector_map` on_rows → `app._on_sector_rows` 가 스크리너 가격과 `trend_setups.apply_live` 를 부른다(행에 거래량 추가).
  확정일 당일 시세는 장중 값으로 쓰지 않는다(base_date < 현지 오늘일 때만). 장 마감 재확정 시 live_* 초기화.
  `POST /api/trends/refresh`: 장이 열린 시장의 후보 상위 50개만, 한국은 네이버 폴링 다종목 1요청(약 1.4초), 미국은 Yahoo 묶음(1~3초). 시장별 60초 쿨다운.
- **태그 누락 수정**: 부분 점수(Stage2 2~3/5, 1·3·6개월 단독, 시장 대비 +5%p, 52주 고점 근접)도 태그를 남기고,
  주요 태그가 2개 미만이면 부분 점수 태그로 채운다. 실제 887종목 재스캔에서 점수 > 0 인데 태그가 없는 종목 0개.
- **진행률 937 vs 887**: 예전 2-pass 스캔의 `총 + 펀더 보강 50` 이 원인. 이제 전체 재스캔(소유자 전용 `POST /api/trends/scan`,
  워밍업)도 분모 = 실제 유니버스(한국 350 + 미국 537 = 887).
- **배포 직후**: `trend_setups` 표가 비었거나 5일 넘게 오래되면 시작 70초 뒤 40종목씩 한 번 채운다(`TRENDS_SCHEDULER=0` 으로 끔).
  새 표는 `db.create_all()` 로 생성(기존 표 변경 없음).
- 운영에서 볼 것: 로그 `[TRENDS] KR 장 마감 확정 N종목`, `[TRENDS] … 재스캔 끝`. `/screener?tab=trends` 머리말의 패턴 날짜·시세 시각.

### 종목 스크리너 · 나란히 비교 (PR #27)
- `screener_snapshots` 테이블(종목당 1행): 가격·등락률·시총, PER·선행PER·PBR·배당률, RSI·BB 위치·거래량 배수·MA 정배열·추세 점수,
  펀더멘탈(Q·V·G 평균)과 세부 점수, 목표가·상승여력, 52주 고저, 주당 지표(EPS·추정EPS·BPS·주당배당금)
- 채우는 곳 (요청 때 외부 조회 없음)
  - 가격: `sector_map.refresh` 끝에 `screener.upsert_prices` (장중 15분·마감 후). PER 등은 주당 지표 × 최신 가격으로 다시 계산
  - 기술 지표: `bot_engine.run_market` 이 계산한 feats 로 `screener.upsert_technicals` (장 마감 배치)
  - 펀더멘탈: 7일보다 오래된 종목만 6초에 1종목 (한국: 네이버 integration 1회 + 4팩터, 미국: yfinance info + 4팩터). 봇 작업 중이면 쉼
  - 첫 배포: 빈 행 생성 → 기술 지표가 비어 있으면 40종목씩 한 번 채움 → 펀더멘탈은 시총 큰 순으로 약 2시간에 걸쳐 채워짐 (화면에 "펀더멘탈 집계 중 N/887")
  - `SCREENER_SCHEDULER=0` 이면 펀더멘탈 순환·워밍업 끔
- (PR #28) 한국 PER 기준을 종목 상세·스크리너·비교 모두 **최근 4분기(TTM) EPS** 로 통일 (`app.kr_per_basis`, 네이버 integration). TTM 값 자체가 없을 때만 직전 연간 EPS, TTM 적자면 PER 표시 안 함. 상세 PER·PBR 은 화면 현재가 ÷ 주당 지표로 계산. 라벨 `PER (TTM)` (연간 폴백이면 `PER (연간)`)
- (PR #28) 프리셋 강조 1개만(터치 호버·포커스 잔상 제거), 비교 칩은 이름 받기 전 티커 1번만, `/screener?tab=compare` 는 서버가 초기 탭을 그려 깜빡임 없음, 비교 차트 좌우 여백으로 첫 날짜 라벨 안 잘림
- API: `GET /api/screener` (market·preset·sector·min_fundamental·min/max_rsi·max_per·min_upside·sort_by·order·limit, DB 쿼리만),
  `GET /api/screener/meta` (프리셋·섹터·정렬·집계 현황), `GET /api/compare?tickers=` (최대 3, 1년 일봉 10분 메모리 캐시·최대 30종목,
  펀더멘탈이 없거나 오래된 종목만 그 자리에서 1회 받아 스냅샷에 저장)
- 프리셋 5종: 우량주 과매도, 추세 돌파+수급, 저평가 가치주, 당일 모멘텀, AI 봇 최근 신호(7일)
- 화면 `/screener` (상단 메뉴 '스크리너'): 스크리너 탭(시장·프리셋·세부 필터·관심종목·비교 담기·플로팅 비교 바), 비교 탭(자동완성·예시 칩·
  URL `?tab=compare&tickers=` 동기화·3M/6M/1Y 상대 수익률 차트·항목별 비교 표, 화면에 보이는 자릿수 기준 단독 최고값에만 '우위' 배지)
- 로컬 측정: 프리셋 응답 4~76ms, 비교 첫 호출 1.0초·캐시 38ms, 기술 지표 워밍업 +6MB, 펀더멘탈 100종목 후 추가 증가 없음(2.6초/종목)
- 기존 한계: `/api/search` 는 미국 종목의 한글 이름(예: '애플')을 찾지 못함. 영문·티커로 검색
- (PR #29) 한국 0종목 버그: 스크리너 가격은 섹터맵이 '갱신될 때'만 넘어오는데, PR #27 배포가 토요일 새벽이라 한국은 다음 갱신(월요일)까지 가격이 비었다
  (미국은 금요일 마감 갱신이 배포 뒤라 정상). → `screener.backfill_prices()`: 가격이 90% 미만으로 채워진 시장은 저장된 섹터맵 스냅샷으로 채움
  (기준 시각 = 스냅샷 시각). 서버 시작 때와 펀더멘탈 순환이 쉴 때(10분마다) 확인. 그래도 비면 기술 지표 워밍업이 마지막 일봉 종가로 채우고 기준 시각은 그 봉의 마감 시각

### PWA 웹 푸시 (PR #25) + README 최신화
- `push_subscriptions` 테이블(기기별, endpoint 유니크, 사용자당 최대 10대). `services/webpush.py`: VAPID 확인·구독 저장/해제·발송·404/410 만료 구독 자동 삭제
- 켜짐 조건: `VAPID_PUBLIC_KEY`·`VAPID_PRIVATE_KEY` 가 있고 pywebpush 를 import 할 수 있을 때. 아니면 푸시만 꺼지고 서버·인앱 알림은 정상
- `pywebpush==1.14.1` 고정: 최신 2.5.0 은 aiohttp 를 끌어와 import 시 +25MB, 1.14.1 은 +11MB. 실제로 보낼 때만 import
  (이 클라우드 컨테이너의 시스템 파이썬은 http-ece 빌드가 실패했지만 깨끗한 venv 에서는 정상 설치됨. 운영에서 설치가 실패해도 푸시만 꺼진다)
- `services/notifier.py`: 인앱에 새로 저장된 알림만 푸시. 한 배치에서 한 사용자에게 4건 이상이면 요약 1건("AI 봇 새 신호 N건 도착 — 탭해서 확인하기" → /ai-bots)
  페이로드: 신규 `[봇] 매수 신호 · 티커` / `신뢰도 · 진입/목표/손절 — 근거`, url `/stock/<티커>`. 청산·취소는 url `/ai-bots#<전략키>`
- API: `GET /api/push/vapid-public-key`, `POST /api/push/subscribe`·`unsubscribe`·`test`. 소유자 진단 `/api/debug/ai` 의 `config.push`
- 서비스워커 `sa-v56`: `push`(icon·badge·tag) · `notificationclick`(열린 창 포커스 후 이동, 없으면 새 창)
  - (PR #26) 안드로이드 상단바 아이콘이 흰 사각형으로 보이던 문제: 상단바는 배지 이미지의 알파(모양)만 쓴다 → 투명 배경 + 흰 모양 `static/icons/badge-96.png`(`scripts/generate_icons.py` 의 `draw_badge`)로 교체, `sa-v57`
- 2026-11-21 운영 적용 완료: 서버 환경변수 파일(서비스가 읽는 EnvironmentFile, 앱 폴더 밖)에 VAPID 3개 추가 → `/api/debug/ai` 에서 push.enabled=true, 안드로이드 테스트 푸시 수신 확인
- 알림 설정 모달에 '모바일/브라우저 푸시' 영역: 켜짐/꺼짐/차단됨/미지원/서버 미설정, 켜기·끄기, 테스트 푸시. iPhone 은 홈 화면에 추가한 앱에서만
- 운영에서 켜려면: 서버에서 `.env.example` 의 한 줄 명령으로 키 생성 → `.env` 에 `VAPID_PUBLIC_KEY`·`VAPID_PRIVATE_KEY`·`VAPID_SUBJECT` → 재시작
- 이 환경에서 확인 못 한 것: 실제 FCM/Mozilla/Apple 푸시 서버로의 전달(헤드리스 크롬은 푸시 서비스가 없음). 암호화·VAPID 서명·만료 처리는 HTTP 만 가짜로 두고 확인
- 같은 PR: `/ai-bots` 차트 축 라벨 함수가 값 없음(null)에서 오류 나던 것 수정. README 를 현재 구조(Oracle VM·DuckDNS·자동 배포·봇·섹터맵·푸시)로 전면 갱신

### 섹터맵 개편 (PR #24) — 전체 유니버스 시총가중 + 상승/하락 분포 + 백그라운드 스냅샷
- 대상: `data/stock_db.json` 전체(한국 350 / 미국 537). 섹터 분류·미국 발행주식수는 `data/sector_universe.json`(정적, `scripts/build_sector_universe.py` 로 생성)
  - 한국: 네이버 업종 79개 → 대분류 16개(반도체, IT·전자부품, 2차전지·화학 …). 미국: S&P 500 GICS 11개 + 반도체 분리, 나머지 나스닥은 yfinance
  - 자동 분류가 틀린 종목은 스크립트의 `OVERRIDE` 로 손보정. 분기에 한 번쯤 다시 생성 권장(편입·주식수 변화)
- 시세: 한국은 네이버 '시가총액순' 목록 API(100종목씩, 가격·등락률·시총), 미국은 yfinance 5일 일봉 40개 묶음 → 시총 = 현재가 × 발행주식수
- 집계: 섹터 등락률 = Σ(시총×등락률)/Σ시총, 트리맵 면적 = 섹터 시총 비중, 섹터마다 total/advancing/declining/unchanged. 시총 없는 종목은 가중치에서만 빠짐(분포엔 포함), 섹터 전체가 시총 없으면 단순 평균(`basis: simple`)
- 저장: `ai_cache` 의 `sectormap:KR`/`sectormap:US` 한 줄(종목당 6개 필드) + 메모리. `/api/market/sectormap` 은 이 스냅샷만 즉시 반환(로컬 2~3ms). 없으면 `warming: true` 를 주고 백그라운드로 한 번 생성
- 갱신(`market/sector_map.py` 스레드, `SECTORMAP_SCHEDULER=0` 으로 끔): 장중 15분마다 매시 7·22·37·52분, 마감 후 확정 1회(한국 15:40 · 미국 16:20 현지), 주말·휴장일(받은 데이터 날짜 ≠ 오늘) 스킵. 봇 장중 체크는 매 5분 정각으로 맞춰 겹치지 않게 했고, 봇 작업 중이면 섹터맵이 잠깐 미룸
- 로컬 측정: 한국 갱신 약 26초, 미국 약 44초. 프로세스 메모리 +6MB(한국) / +22MB(미국, 첫 회 pandas·yfinance 로딩 포함), 이후 반복해도 증가 없음. 스냅샷 JSON 한국 49KB · 미국 74KB
- 같은 PR: 시황 카드의 KOSPI·KOSDAQ 을 네이버 값으로. Yahoo 는 장 마감 후 당일 봉 종가가 비어 전날 값(+1.39%)이 오늘처럼 보였다(실제 -5.21%)

### AI 매매 신호 봇 Step 3 (PR #19) — 봇 가상 계좌 · 자동 매매 · /ai-bots
- 봇 계좌: 전략마다 `users` 행 1개(`provider='bot'`, `provider_id`=전략 키, 1억 원). 앱 시작 시 `bot_trader.ensure_accounts()` 가 없으면 만든다. 로그인 불가(OAuth 제공자가 아님)
- 새 테이블 `bot_positions`: 신호 1건 ↔ 봇 계좌 거래. OPEN/CLOSED/SKIPPED(현금·비중·보유 수 한도로 못 삼)
- 모의투자 매수·매도 로직을 `paper_buy()` / `paper_sell()` 공용 함수로 분리. 사용자 화면(수수료 0.1%, 서버 실시간가)과 봇(0.15%, 신호 체결가)이 같은 코드를 쓴다
- 매수 수량 = 봇 총자산 × 종목당 최대 비중 ÷ 체결가(현금 한도 안), 1주 미만이면 SKIPPED
- 장중 스케줄러(5분마다, 한국 09:00~15:30 KST · 미국 09:30~16:00 뉴욕): Yahoo 5분봉으로 대기 신호를 오늘 시가에 체결(B 방식), 보유 신호는 오늘 고가·저가로 손절·트레일링·익절. 시간 청산·추세 이탈·AI 악재는 장 마감 배치에서. Yahoo 장중 시세는 지연될 수 있다
- 체결·청산이 생기면 `bot_trader.sync()` 가 봇 계좌에 매수·매도하고 스냅샷 저장. 장 마감 배치 끝에도 한 번 더 동기화(장중 체크를 놓쳐도 일봉 기준으로 따라잡음). 여러 번 불러도 중복 매매 없음
- 하루 손실 한도: 근사치 대신 실제 봇 계좌 총자산을 직전 날짜 스냅샷과 비교 (`bot_trader.day_change_pct`)
- 같은 봇이 이미 대기·보유 중인 종목엔 새 신호를 내지 않음
- 전략 파라미터: 앱 시작 시 기본값에 새로 생긴 키만 DB 에 채운다(기존 값은 유지). PR #18의 균형형 목표 2.5R(`target_rr`)이 운영 DB 에 반영되지 않던 문제를 이걸로 해결
- 랭킹: 봇은 첫 거래 전에도 표시, `[AI BOT]` 배지, `?bots=0` 이면 유저만. 화면에 'AI 봇 포함 / 유저만 보기' 토글(선택은 브라우저에 기억)
- `/ai-bots` 페이지(상단 메뉴 'AI 봇'): 다음 배치 시각, 봇 카드 4개(수익률·승률·손익비·MDD), 봇 4 + KOSPI·S&P 500 수익률 비교 차트(7D/30D/90D/전체, 기간 시작 0%), AI 검증 효과(균형형 vs 기준선), 봇 상세(보유 포지션, 신호 사후 검증 로그, 진입 근거 모달), 면책 문구
- API: `/api/ai-bots/overview`, `/api/ai-bots/chart?period=`, `/api/ai-bots/<전략키>`
- 손익비 = 평균 수익률 ÷ 평균 손실률(청산 거래 기준), MDD = 봇 일별 자산 스냅샷 기준
- 같은 PR: 관심종목 카드에 현재가·등락률(`/api/watchlist/quotes`), ✕ 문자 대신 SVG 아이콘, 알림 설정 모달 하단 닫기 버튼, 원화 매입가 정수 표시, 한국 종목 선행PER을 네이버 컨센서스(기준 연도 표기)로, 상세 하단 애널리스트·뉴스 높이 맞춤, 430px 이하 로고 아이콘만
- 같은 PR에서 고친 기존 문제: 네이버 실시간 시세 응답 형식이 바뀌어(`result.areas[].datas` → `datas`, `closePrice` 등) 파서가 늘 None 을 돌려주던 것. 한국 종목 현재가가 다시 네이버 기준으로 나온다. 장 마감 뒤에는 시간외(NXT) 가격이 섞일 수 있어 Yahoo 종가와 조금 다를 수 있음
- 로컬 검증 스크립트는 저장소 밖에 있다. 돌리기 전 `instance/portfolio.db` 백업 필수
- (PR #20) 봇 상세를 탭 3개로 정리: 보유 포지션 / 매매 이력 / 신호 사후 검증 (건수 배지, 마지막 탭은 브라우저에 기억, 좌우 화살표 키 이동)
- 매매 이력 API `/api/ai-bots/<전략키>/trades?side=all|buy|sell&page=&per=` — 봇 계좌의 `transactions` 를 최신순으로. 거래 메모의 `신호 #id` 로 신호·포지션을 찾아 매수는 근거 버튼, 매도는 청산 사유와 수수료 반영 손익(`bot_positions` 기준)을 붙인다. 화면은 전체/매수/매도 필터와 20건씩 더보기, 좁은 화면에서는 거래별 카드
- 장중 청산 때 보유 거래일(`holding_days`)이 갱신되지 않던 문제 수정 (평일 수로 계산, 공휴일 미반영)

### AI 매매 신호 봇 Step 2 (PR #18) — 관심종목 · 신호 알림
- 새 테이블 2개: `watchlist_items`(사용자·종목 유니크, 최대 100개), `notifications`(사용자·신호·종류 유니크라 중복 저장 없음, 60일 지나면 삭제)
- `services/notifier.py`: Provider 구조. 지금은 사이트 안 알림(`InAppProvider`)만 있고, 웹 푸시·이메일 등은 `NotifyProvider.send()` 를 구현해 `PROVIDERS` 에 등록한 뒤 `NOTIFY_PROVIDERS` 환경변수로 켠다
- 발송 규칙: 새 매수 신호는 구독 조건(봇 여러 개, 범위 전체/보유(실제+모의투자)/관심종목, 최소 신뢰도)에 맞는 사용자에게. 청산·취소 알림은 그 신호의 매수 알림을 받은 사용자에게만
- 봇 배치(`bot_engine.run_market`)가 끝나면 자동 발송. 알림 실패는 배치 결과에 영향 없음
- API: `/api/watchlist`(GET·POST, DELETE `/<ticker>`), `/api/signal-subscription`(GET·PUT), `/api/notifications`(`?limit=0` 이면 안 읽은 개수만), `/api/notifications/read`(POST `{"ids":[..]}` 또는 `{"all":true}`)
- 화면: 헤더 종(`templates/_auth_area.html` 의 `.header-right`, 로그인 시 서버가 그림) + 드롭다운 + 알림 설정 모달(`static/js/notify.js`, 모든 페이지 공통). 종목 화면 ☆ 버튼, 메인 '관심종목' 탭. 안 읽은 개수는 화면이 보일 때만 60초마다 갱신
- 430px 이하에서는 헤더가 넘치지 않게 프로필 아바타를 숨긴다
- 같은 PR에서 고친 Step 1 문제: `dry_run` 인데 신호 추적 결과가 저장되던 것
- 주의: app.py 에 이미 `_stock_name(ticker, market)`(섹터맵용)이 있다. 비슷한 이름의 함수를 새로 만들면 덮어써서 다른 기능이 깨진다 (이번에 한 번 겪음)

### AI 매매 신호 봇 Step 1 (PR #17) — 신호 생성 파이프라인
- 새 테이블 4개 (`db.create_all()` 이 생성, 기존 테이블 변경 없음): `bot_strategies`, `ai_stock_assessments`, `ai_signals`, `user_signal_subscriptions`(Step 2에서 사용)
- `bots/bot_engine.py`: 장 마감 후 시장별 하루 1회 배치 (한국 평일 15:45 KST 이후, 미국 평일 16:30 뉴욕시각 이후). 60초마다 확인하는 백그라운드 스레드, `ai_cache` 테이블의 `bot_lock:{시장}:{날짜}` 키로 하루 한 번만 실행
- 흐름: 일봉 1년치 묶음 다운로드 → 기존 신호 추적 → 공통 필터(거래량 평균 30% 미만, 미국 실적 D-3, 봇·종목 24시간 쿨다운) → 봇별 정량 1차 → 상위 40종목만 펀더멘탈 → AI 평가(종목당 하루 1회, 모든 봇 공유) → 봇별 판정 → 손익비 미달 기각 → 하루 제한 → `ai_signals` 저장
- 봇 4개: 공격형 모멘텀 / 균형형 스윙 / 안정형 가치 / 기준선 정량(균형형과 같은 규칙, AI 없음). 파라미터는 `bot_strategies.params_json` (앱 시작 시 없을 때만 기본값을 넣고, 있으면 건드리지 않음)
- 체결 방식 B: 신호 다음 장 시가로 체결. 시가 ≤ 손절가이거나 갭 상승으로 손익비가 기준 미만이면 `CANCELLED`
- 청산: 일봉 고가·저가로 손절/목표/트레일링, 같은 봉에서 둘 다 닿으면 손절 우선, 시간 청산, 균형형 추세 붕괴, AI 치명적 악재. 수익률은 매수·매도 수수료 0.15%씩 반영
- 하루 제한: 신규 매수 공격형·균형형·기준선 3건, 안정형 2건 (두 시장 합산, 시장별 배분은 아래 보완 참고). 하루 손실 한도(-3%/-3%/-2%/-3%)는 "비중 × 오늘 등락" 근사치로 판정 → Step 3에서 봇 계좌가 생기면 실제 자산 변화로 교체
- AI 예산: `AI_DAILY_BUDGET`(기본 60, 한국 날짜 기준). 보유 중인 AI 봇 종목을 먼저 평가하고, 남는 예산으로 후보를 평가. 예산이 없으면 AI 봇은 그 종목을 "AI 평가 없음"으로 기각 (기준선은 영향 없음)
- 보완(PR #18): AI 호출 사이 최소 4초(`BOT_AI_INTERVAL`) → 60회면 약 4분. 하루 신규 상한은 한국이 '전체-1'까지만 써서 미국 몫 최소 1건 보장 (3건 → 한국 2·미국 1~3, 2건 → 한국 1·미국 1~2, `params.risk.market_max_new`로 변경 가능). 안정형 목표가 근거는 애널리스트 목표가 + DCF(신뢰도 '낮음'은 제외). Yahoo 401로 둘 다 없으면 '상승 여력 확인 불가'로 기각하고, 빠진 값은 근거의 `missing`에 기록
- 한국 종목 실적 D-3 필터는 출처가 없어 생략 (`/api/bots/signals` 응답 `kr_earnings_filter: "skipped"`)
- 휴장일이나 장중 수동 실행처럼 오늘 완성된 봉이 없으면 추적만 하고 신규 신호는 만들지 않음
- API: `/api/bots/signals`(목록), `/api/bots/signals/<id>`(근거·AI 평가 포함), `/api/bots/runs`(배치 요약: 후보 수, 기각 사유, AI 호출 수), `/api/admin/bots/run`(소유자 전용 수동 실행, POST `{"market":"KR"|"US","dry_run":false}`)
- 운영 확인할 것: 첫 배치 뒤 서버 로그의 `[BOT] run ...` 줄(소요 시간, AI 호출 수), 메모리 사용량. 미국 537종목 다운로드는 40개씩 묶어서 받는다
- 로컬 검증 스크립트(가짜 시세·AI로 31개 항목)는 저장소에 넣지 않았다. 로컬 DB를 쓰므로 돌리기 전에 `instance/portfolio.db` 를 백업할 것

### 운영 판단 기준 변경 (PR #7)
- `IS_PRODUCTION = bool(DATABASE_URL or RAILWAY_ENVIRONMENT)` — 예전엔 `RAILWAY_ENVIRONMENT`만 봐서 Oracle에서 보호가 꺼져 있었다.
- 시크릿 키 없을 때 **기동을 막지 않는다** (막으면 자동 롤백되므로). 대신 임시 랜덤 키.

### 데이터 출처 변경 (외부 서비스가 바뀌어 조용히 빈 값이 되던 것들)
| 데이터 | 원인 | 현재 |
|---|---|---|
| 한국 분기 실적 (`fetch_kr_quarterly_data`) | 네이버 `.../finance/quarterly` 404 | `.../finance/quarter`(단수). 성공 시 폴백 5개 생략 (7s → 0.9s) |
| 한국 애널리스트 (`fetch_kr_analysts`) | `finance.naver.com/research/*` → `stock.naver.com` 리다이렉트(CSR) | 모바일 JSON API `m.stock.naver.com/api/research/stock/{code}` + `/api/research/company/{id}` |
| 한국 뉴스 | yfinance `Ticker.news`가 Yahoo `/xhr/ncp` 폐기로 404 | 네이버 `m.stock.naver.com/api/news/stock/{code}` (`fetch_kr_news`) |
| 미국 뉴스 | 같은 원인 | **yfinance 1.3.0 → 1.8.0** (GraphQL 엔드포인트). 1.3.0과 분석 응답 비교해 동일 확인 |
- 네이버 모바일 API는 비공식이라 언제든 바뀔 수 있다. 빈 결과는 짧게(2~10분)만 캐시하므로 주소만 고치면 바로 회복.
- 공통 메모리 캐시 헬퍼 `_ttl_cached()` (빈 결과 짧은 TTL, deepcopy, lock, 개수 상한).

### 로딩 속도 (PR #2, #8, #10)
- `/api/analyze` 응답의 99%가 전체 기간 차트였다 (AAPL 4.8MB). 차트 실수 소수 4자리(`_cf`), 거래량 정수(`_cv`),
  32KB 넘는 JSON gzip(`_gzip_large_json`, 표준 라이브러리) → AAPL 전송 0.62MB.
- 분석 본문 5분 캐시 `_ANALYZE_CACHE` (종목·봉 단위, 직렬화 JSON, 총 40MB 상한). **내 포지션은 `_position_for()`로 요청마다 계산**해 캐시에 사용자 정보가 섞이지 않음.
- 뉴스·애널리스트·AI 기업 소개·AI 급등락 사유는 **`/api/analyze/extra`** 로 분리 (analyze 캐시의 stock_data/info/ai_result 재사용, 5분 캐시).
  화면은 스켈레톤 → 채움, 실패 시 재시도 버튼. 본 분석은 90초 타임아웃 + 재시도 버튼.
- 측정(이 컨테이너, 한국 사이트 TLS가 요청당 ~0.9s라 운영보다 느림): 삼성전자 첫 요청 21.8s → 약 13~15s, 재요청 0.07s.

### 데이터·로직 버그 수정 (PR #1, #4, #7)
- 배당수익률 100배 오류(945%) — yfinance `dividendYield`는 이미 % 값. `_dividend_yield_fraction()`로 상단 지표와 같은 순서.
- BB·거래량 "쉬운 설명"을 판단 색이 아니라 실제 상태(`tip_key`)로 선택. 장중 거래량 집계 중 안내.
- 분기 매출 추세 배지: 발표 전 분기(actual null) 제외.
- 손절가 문구를 실제 계산식(최근 저점 + ATR)에 맞춤. 판단이 `avoid`일 때 매수 구간·가이드 문구를 참고용으로 표시.
- 분석 문구 가격: 원화 정수, 그 외 소수 2자리 (`_fp`, 스레드별 자릿수). EPS 7일 하향 열 이름 오타(`downLast7Days`).
- 한국 종목명은 `data/stock_db.json` 한글명, 섹터/거래소 한글 표기. 차트 가격축 통화별 포맷.

### 검색·모의투자·포트폴리오 UX
- 한글 종목명 + Enter → 검색 API로 티커 변환. 서버도 `/stock/<이름>` → `/stock/<티커>` 302.
- 종목 페이지 검색창엔 종목명 표시, 실제 티커는 `data-ticker` (`_inputTicker()`가 analyze/차트 주기 전환에 사용).
- 빠른 매수: 정확한 티커/이름이면 바로 매수 모달, Enter, 인라인 오류. 입력을 고치면 이전 선택 해제(다른 종목으로 열리던 버그).
- 닉네임 "나중에" 7일 기억(localStorage). 배지는 요약 바 + "전체 보기" (모바일 페이지 길이 절반).
- `/api/portfolio?summary=1` → 원화 환산 요약(총평가·투자금·손익·통화/종목 비중). 파라미터 없으면 기존 목록 그대로. 목록 내부 스크롤 제거.

### UI (PR #3, #9, #10)
- Pretendard(CDN, 시스템 글꼴 폴백), 숫자 tabular-nums, 카드/탭/목록 정리. **다크 테마·상승 초록/하락 빨강 유지는 사용자 결정**.
- `style.css` 끝의 "UI 정리 (v55)" 블록이 앞 규칙을 덮는다. **모바일 값은 그 뒤에 다시 선언해야 한다** (헤더 로그아웃 버튼이 밀린 적 있음).
- 헤더 로그인 영역은 `templates/_auth_area.html`로 서버 렌더(깜빡임 제거), 공통 푸터 `templates/_footer.html`(출처·지연·면책).
- RSI/MACD 범례, 시간축 `rightOffset`, 등락률 `fmtPct()` 통일, 닫기/삭제/새로고침 아이콘 SVG.
- 국내 종목 AI 기업 소개 프롬프트는 해외 기업 비유 금지로 분기.
- 정적 파일 버전: `style.css?v=61`, `main.js?v=61`, `trading.js?v=57`, `leaderboard.js?v=54`.

### 이 세션의 로컬 검증 방법 (재사용 가능)
- 로그인 흉내: 로컬 SQLite에 테스트 사용자 생성 → `app.test_client().session_transaction()`으로 `_user_id` 넣고
  나온 `session` 쿠키를 Playwright 컨텍스트에 주입. **로컬 개발 키에서만 동작** (운영 판단이면 위조 차단됨).
- 클라우드 환경 네트워크 허용 목록에 Yahoo/네이버/jsdelivr 등이 필요하다 (막히면 조용히 빈 데이터가 됨).

### 남은 후보
- 종목 페이지 차트를 전체 기간 대신 최근 N년만 보내고 필요할 때 더 불러오기 (전송량 추가 감소).
- 로컬 SQLite에서 `ALTER TABLE ... IF NOT EXISTS` 마이그레이션 로그 노이즈 (기능 영향 없음).
- 상단 메뉴 "포트폴리오" 바로가기 (모바일 헤더 공간 부족으로 보류).

---

## 🚀 현재 상태 (2026-07-25)

- **Railway 정상 동작** (HOBBY 플랜, 배포 정상)
- 최신 커밋: `89fac4b` (밸류에이션 탭 편입 + 모바일 검색 수정) / SW **`sa-v53`** / HTML `?v=53`
- **토스증권 Open API 운영 동작 확인 완료** ✅ (시세/차트/환율 + 계좌 import + 고정 IP 프록시)
- **AI 전부 Gemini 우선** — 코치/점검/기업분석/급등이유/DCF해설 모두 `_ai_chat()` 경유
- **모의투자 신뢰성**: 매수/매도 체결가는 서버 실시간가로 강제 (수익률 조작 차단)
- **🆕 페이지 구조**: 홈(/) = 시황 대시보드(지수/섹터맵/급등락), 분석 = **`/stock/<ticker>` 별도 페이지**
- **🆕 DCF 밸류에이션**: `analysis/valuation.py` — 역산 성장률/이익률 중심 표시 + AI 해설

### ✅ 최신 세션 핵심 (2026-07-25, Opus)
- **상세분석 탭 재구성** (`89fac4b`): 독립 DCF 카드가 너무 크게 튀어나와 있어
  탭으로 편입. [기술적 분석(+매수/매도 구간 통합)] [투자 판단] [💰 밸류에이션].
  DCF 산출 불가 종목은 탭 버튼 자체를 숨기고, 분석할 때마다 기술적 탭으로 초기화.
- **모바일 검색창 찌그러짐 수정** (`89fac4b`): 480px 쿼리의 옛 `.search-btn{width:100%}`가
  살아있어 버튼이 폭 독식 → 입력창 압착. 버튼 `width:auto/flex:0 0 auto`,
  입력 래퍼 `flex:1 1 auto + min-width:0`으로 해결.
- **DCF 밸류에이션 카드** (`5f001e2`, `5da2506`): anthropics/financial-services의
  dcf-model 스킬(Apache-2.0) 방법론을 `analysis/valuation.py`로 이식.
  숫자는 Python 결정적 계산, AI는 해설만(`/api/dcf/comment`, 6h 캐시).
  검증 중 실버그 4개 수정(운전자본 부호/수준비례, Blume 베타, 컨센서스 블렌딩).
  UI는 단일 적정주가 대신 **역산**("현재가가 반영 중인 성장률/이익률") 중심,
  둘 다 산출 불가면 beyond_model("재무 범위 밖") 안내. 신뢰도 뱃지 3단계.
- **홈 시황 대시보드 + /stock/<ticker> 분리** (`571cd41`): 시장현황 지수(1분 갱신,
  장중 상태 점), 급등락 Top5(대표주 55개). analyze() 한 곳 게이트로 모든 진입점이
  전용 페이지로 이동. body.stock-mode로 홈 요소 숨김. /?ticker= 하위호환.
- **실전 섹터맵(핀비즈 스타일)** (`1bbad2d`): GICS/네이버테마 대신 매매 단위
  큐레이션 그룹(한/미 각 12개, `_SECTORMAP_KR/US`). 타일 크기=시총 근사(weight),
  색=등락률 7단계. `/api/market/sectormap` 10분 캐시. KR 44개 티커 실측 OK.
- **대시보드 통합 토글 + 홈 재배치** (`1bbad2d`): 섹터맵·급등락 시장 토글 하나로
  통합, 기본값=장 열린 시장(KR장중→KR, US장중→US, 마감 시 KST 06~17시→KR).
  홈 순서: 검색→시황→추세감지/포트폴리오 (JS DOM 재배치).
- **UX 통일** (`6f30be7`, `60d76ad`): 섹터 강도 탭 제거(섹터맵으로 대체, API는 유지),
  섹터맵 클릭→구성종목 **모달**(sectorModal), 탭 섹션·검색 영역을 시황과 같은
  max-width 1200 카드 + 알약 탭 톤으로 리디자인.

### ✅ 직전 세션 핵심 (2026-06-12, Opus)
- **모의매매 체결가 서버 강제** (`616739a`): `trading_buy/sell`이 클라 price 무시,
  `_fetch_current_price`로 서버 실시간가 체결. `/api/realtime-price` 신설, 프론트 가격칸 readonly+1초 폴링
- **분석 페이지 모의매수 메모칸** 추가 (`616739a`)
- **랭킹 실시간 평가** (`94be6ed`): `_realtime_total_map`으로 전원 보유종목 현재가 재평가, 90초 캐시
- **분석 헤더 현재가 1초 갱신** (`882c207`): 장중 현재가·등락 폴링
- **보유종목 토스 스타일 토글** (`c9a24f1`): 평가금/현재가 · 원/$ (exchange_rate 환산)
- **토글 active 버그 수정** (`75f25c0`): `loadAssetHistory`가 전역 `.ah-period-btn` active를
  지워 보유종목/리뷰 토글 초기선택이 안 보이던 문제 → `.asset-history-card`로 범위 한정
- **랭킹: 초기화 횟수 배지 🔄 + 빈 포트폴리오(1억 그대로) 제외** (`dcb475a`):
  `User.reset_count` 컬럼 + 안기명 2회 보정(마이그레이션 멱등)
- **재미 배지 10종** (`da8e7c0`) → **기존 카테고리로 분배** (`b916a5a`):
  활동/트레이딩/포트폴리오/성과로 분산, 스타일 카테고리 제거
- **분석: 고점 대비 현재가(drawdown) 위젯** (`8aeb12c`): 주요지표 상단 1주/1개월/전체 3칼럼

### ✅ 직전 세션 핵심 (2026-06-09~12)
- **보안/안정성 4종**: `/api/debug/toss` 오너 게이팅(비오너 404), import-toss 빈 응답 가드,
  `FLASK_SECRET_KEY` 운영 fail-fast, `requests==2.33.1` 고정
- **포지션 노트**: Transaction.note(300자) + 매수/매도 모달 메모칸 + 보유카드/거래내역 표시
- **AI 매매 코치**: FIFO 통계 선계산(`_coach_stats_block`) → 프롬프트 주입, 10분 쿨다운+캐시
- **AI 포트폴리오 점검**: 모의/실제 토글, 비중·집중도·통화 분산 분석
- **Gemini 전환**: `_gemini_chat()` + `_ai_chat()` (Gemini→Groq 폴백). 전 AI 기능 적용
- **README.md 전면 갱신** (`819af22`) — Railway/Gemini/신규 기능 모두 반영됨

### ✅ 고정 IP 프록시 완성 (2026-06-08 세션)
- **Oracle Cloud 무료 VM**: 리전 South Korea North(Chuncheon), Ubuntu 22.04,
  Shape `VM.Standard.E2.1.Micro` (Always Free)
- **VM 공인 IP: `<ORACLE_VM_IP>`** (Ephemeral — 재부팅 유지하려면 Reserved 전환 권장)
- **tinyproxy 가동 중** (HTTP/HTTPS CONNECT 모두 검증 완료, egress IP = VM IP 확인)
  - 인증: BasicAuth — **실제 자격증명은 로컬 `.env`의 `TOSS_PROXY_URL` 참조** (공개 저장소라 여기 기록 금지. ⚠️ 비밀번호는 영숫자만 — tinyproxy가 특수문자 파싱 불가)
  - 포트 <PROXY_PORT> (Oracle Security List + VM iptables 둘 다 오픈)
- **토스 콘솔에 `<ORACLE_VM_IP>` 등록 완료**
- **Railway 환경변수**: `TOSS_PROXY_URL` — 값은 로컬 `.env`와 동일하게 설정
  → 설정 시 토스가 항상 VM IP로 봐서 **재배포해도 안 끊김**
- 🔒 2026-06-08: 초기 비밀번호가 본 문서에 평문 커밋되어 공개 노출됨 → **즉시 교체(rotation) 완료**.
  구 비밀번호는 무효. git 히스토리의 옛 값은 더 이상 유효하지 않음
- SSH 키: `<SSH_KEY_FILE>` (프로젝트 폴더, **.gitignore 처리됨 — 커밋 금지**)
  - 접속: `ssh -i <SSH_KEY_FILE> ubuntu@<ORACLE_VM_IP>`
- 설치 시 겪은 함정 4가지 → `TOSS_PROXY_SETUP.md`에 모두 반영

### ✅ 토스 핵심 기능 모두 동작 확인됨
- 시세/차트/환율: `chart_source:"toss"`, `realtime_source:"toss"` 확인
- **토스 계좌 → 실제 포트폴리오 import 버튼 성공** (10종목)
- 권한 게이팅: `TOSS_OWNER_USER_IDS=<OWNER_USER_IDS>` (카카오 id1 + 구글 id2 = 둘 다 <OWNER>)

### ⚠️ 토스 IP 허용목록 — (프록시로 해결됨)
- 토스 `live` API는 **콘솔 등록 IP에서만** 토큰 발급됨
- 과거: Railway egress IP가 재배포마다 바뀌어 매번 재등록 필요했음
- **현재: 고정 IP 프록시(`TOSS_PROXY_URL`)로 영구 해결** ✅
- IPv6 우회: `services/toss_api.py`에서 `urllib3 HAS_IPV6=False`로 IPv4 강제 (유지)
- 진단: `/api/debug/toss` → `proxy_egress_ip: <ORACLE_VM_IP>`, `toss_token_ok: true` 확인

### 다음 우선 작업 후보 (사용자 결정 대기)
- [ ] VM 공인 IP를 **Reserved(예약)로 전환** — 재부팅 시 IP 유지 (현재 Ephemeral)
- [ ] Railway Variables의 `TOSS_PROXY_UR` (오타, L 빠진 변수) 삭제
- [ ] **DART API 임원 매매 연동** — 스코어카드 "DART 공시 보러가기 ↗" 자리 대체
- [ ] **랭킹 시즌제** (월간/분기 리셋 + 시즌 배지) / **백테스트** / **자동 손절**
- [x] ~~AI 코치~~ / ~~포지션 노트~~ — 2026-06-09~11 완료

---

## 0. 이 문서 사용법

매번 컨텍스트가 리셋되므로, 이 파일이 프로젝트의 **단일 진실 공급원(SSOT)** 역할.
- 작업 끝나면 **§5(최신 작업 로그) 맨 위에 새 항목 추가**
- 프로젝트 구조/제약/관례가 바뀌면 §1~§4도 갱신
- 토큰 절약을 위해 코드 본문 인용은 최소화하고, 파일 경로 + 함수명 위주로 기록

---

## 1. 프로젝트 개요

**StockAnalyzer** — 한국/미국 주식 종합 분석 + 모의투자 PWA
- **배포**: Railway (NIXPACKS, Gunicorn `--workers 1 --threads 8 --worker-class gthread --timeout 120`)
- **DB**: PostgreSQL (Railway 호스팅, 로컬은 SQLite `instance/`)
- **인증**: Google/Kakao OAuth (Flask-Login)
- **프론트**: Vanilla JS + LightweightCharts v4, PWA (Service Worker + manifest)
- **AI**: Gemini `gemini-2.5-flash`(우선) → Groq `llama-3.3-70b-versatile`(폴백) — `_ai_chat()` 공용
- **데이터 소스**: yfinance, DART(전자공시), 네이버 금융 스크래핑(mobile API + integration + wisereport)

---

## 2. 디렉토리 구조

```
stock-analyzer/
├─ app.py                    # Flask 메인 (모든 라우트/API)
├─ auth.py                   # OAuth (Google/Kakao) 블루프린트
├─ models.py                 # SQLAlchemy 모델 (User, Holding, Transaction, AssetSnapshot, UserBadge)
├─ services/badges.py                 # 25개 배지 정의 + evaluate 엔진
├─ services/toss_api.py               # 토스증권 Open API (시세/캔들/환율/계좌/보유종목 + OAuth2)
├─ scripts/toss_to_sql.py    # 토스 보유종목 → holdings INSERT SQL 생성 (IP 우회용)
├─ TOSS_PROXY_SETUP.md       # 토스 고정 IP 프록시 설정 가이드 (Oracle VM + tinyproxy)
├─ screening/trends_scanner.py         # 트렌드 스캐너 v2 (RS/OBV/Base/Perfect Setup)
├─ scripts/build_stock_db.py         # 종목 DB 빌더 → data/stock_db.json
├─ data/stock_db.json             # 종목명/티커 매핑 + 메타 (자동완성용)
├─ analysis/
│  ├─ valuation.py           # NEW — DCF 밸류에이션 (역산 성장률/이익률, 민감도)
│  ├─ ai_analysis.py         # Groq AI 분석 + 번역 + 캐시 + 스코어카드 연결
│  ├─ advanced.py            # 월가 4팩터 스코어카드 (Q/V/G/M + 10개 지표)
│  └─ indicators.py          # 기술지표 (MA, RSI, OBV, 스테이지 등)
├─ templates/
│  ├─ index.html             # 메인 (분석 + 포트폴리오)
│  ├─ trading.html           # 모의투자 (자산 차트 + 배지 + 닉네임 모달)
│  └─ leaderboard.html       # NEW — 랭킹 페이지
├─ static/
│  ├─ js/
│  │  ├─ main.js             # 메인 페이지 클라이언트
│  │  ├─ trading.js          # 모의투자 + 자산 차트 + 배지/닉네임
│  │  ├─ leaderboard.js      # NEW — 랭킹 페이지 클라이언트
│  │  └─ chart.js            # LightweightCharts 헬퍼
│  ├─ css/style.css          # 전체 스타일 (다크 테마)
│  ├─ icons/                 # PWA 아이콘
│  ├─ manifest.json          # PWA 매니페스트
│  └─ service-worker.js      # SW (현재 sa-v31)
├─ scripts/                  # 일회성 스크립트들
├─ instance/                 # 로컬 SQLite
├─ railway.toml              # Railway 배포 설정
├─ Procfile                  # gunicorn 시작 명령
├─ requirements.txt
├─ runtime.txt               # Python 버전
└─ .env / .env.example       # GROQ_API_KEY, GOOGLE_*, KAKAO_*, DATABASE_URL 등
```

---

## 3. 데이터 모델 (models.py)

### `User` (테이블 `users`)
- `id`, `provider`('google'|'kakao'), `provider_id`, `name`, `email`, `profile_image`, `created_at`
- **모의투자 필드**:
  - `cash_balance` Float, default `INITIAL_CAPITAL_KRW` (1억원)
  - `initial_capital` Float, default 1억원 (수익률 계산 기준)
- **랭킹/프로필 필드** (2026-05-22 추가):
  - `nickname` String(30), unique, nullable (설정 안 하면 랭킹 미노출)
  - `is_public` Boolean, default True (랭킹 공개 여부)
  - `reset_count` Integer, default 0 (모의투자 1억 초기화 횟수, 2026-06-12 추가)
- 관계: `holdings`, `transactions`, `asset_snapshots`, `badges` (cascade delete)
- 유니크: `(provider, provider_id)`

### `Holding` (테이블 `holdings`) — 실제 포트폴리오
- `id`, `user_id`, `ticker`, `name`, `quantity`, `purchase_price`, `currency`('USD'|'KRW'), `created_at`

### `Transaction` (테이블 `transactions`) — 모의투자 거래 내역
- `id`, `user_id`, `ticker`, `name`, `type`('buy'|'sell')
- `price` (native), `quantity`, `currency`, `exchange_rate` (당시 USD/KRW; KRW면 1.0)
- `fee_krw` (수수료 0.1% 환산), `amount_krw` (총액 KRW), `realized_pnl_krw` (매도시), `timestamp`

### `AssetSnapshot` (테이블 `asset_snapshots`) — NEW
- `id`, `user_id`, `date` (DATE, KST 기준 일별)
- `total_assets_krw`, `cash_krw`, `positions_value_krw`
- `created_at`
- 유니크: `(user_id, date)` — 같은 날 1회만 (upsert)
- `trading_dashboard()` 호출 시마다 자동 upsert
- `trading_reset` 시 모두 삭제

### `UserBadge` (테이블 `user_badges`) — NEW
- `id`, `user_id`, `badge_key` (String 50)
- `earned_at` DateTime
- 유니크: `(user_id, badge_key)`
- `services/badges.py`의 BADGES 정의와 키로 연결
- `trading_reset` 시 모두 삭제

### 상수
- `INITIAL_CAPITAL_KRW = 100_000_000` (모의투자 초기자본 1억원)

### DB 마이그레이션 패턴
`app.py`의 `with app.app_context()` 안에서 raw SQL:
```python
conn.execute(text("ALTER TABLE users ADD COLUMN IF NOT EXISTS cash_balance DOUBLE PRECISION DEFAULT 100000000"))
```
> Postgres `IF NOT EXISTS` 필수. 새 컬럼 추가 시 여기에 반드시 한 줄 추가.

---

## 4. 주요 API 엔드포인트 (app.py)

### 인증/유저
- `GET /api/me` — 현재 로그인 유저 정보
- `/auth/google`, `/auth/kakao`, `/auth/logout`

### 분석
- `POST /analyze` — 티커 받아 종합 분석 (가격, 지표, AI, 펀더멘털 등)
- `GET /api/autocomplete?q=...` — 종목 자동완성 (data/stock_db.json 기반)
- `GET /api/trends/...` — 트렌드 스캐너 (start/status/result)
- `GET /api/trends/status` — **절대 캐싱 안 함** (SW에서 명시적 제외)

### 포트폴리오 (실제 보유)
- `GET/POST/PATCH/DELETE /api/holdings/...` — Holding CRUD
- 매입가/수량 편집 모달 지원

### 모의투자 (Paper Trading)
- `GET /api/trading/dashboard` — 총자산, 현금, 포지션(시가평가), 미실현/실현 손익, 통계, `exchange_rate`
- `POST /api/trading/buy` — body: `{ticker, name, quantity, note?}` — ⚠️ price는 서버 실시간가 강제(미전송)
- `POST /api/trading/sell` — body: `{ticker, quantity, note?}` — ⚠️ price 서버 강제, reset_count 미반환
- `GET /api/realtime-price?ticker=` — 단일 종목 실시간 단가(모달/헤더 1초 폴링용, 서버 3초 캐시)
- `GET /api/trading/transactions` — 거래 내역
- `POST /api/trading/reset` — 전체 초기화 + 1억원 재지급 (`reset_count` +1)

### 시장 데이터 / 섹터 (2026-05-21)
- `GET /api/sectors/strength?market=US|KR&force=1` — 섹터/테마 강도 랭킹
- `GET /api/sectors/constituents?market=US&ticker=XLK` — US 섹터 ETF 대표 종목 (15개, 등락률순)
- `GET /api/sectors/constituents?market=KR&theme_no=123` — KR 테마 구성 종목 (20개)

### 자산 변화 차트 (NEW — 2026-05-22 저녁)
- `GET /api/trading/history?days=7|30|90|all` — 일별 자산 스냅샷 + KOSPI/S&P500 벤치마크 (시작일 기준 % 정규화)
- 응답: `{ snapshots[], benchmarks: {kospi[], sp500[]}, initial_capital_krw, start_date }`

### 챌린지/랭킹/닉네임 (NEW — 2026-05-22 저녁)
- `GET  /api/me/badges` — 획득 배지 + 전체 정의 (잠금 포함)
- `GET  /api/me/nickname` — 내 닉네임
- `POST /api/me/nickname` body `{nickname}` — 설정 (2~20자, 한글/영문/숫자/_)
- `GET  /api/leaderboard?metric=total|7d|30d&limit=50` — 랭킹 (스냅샷 기반)
- `GET  /leaderboard` — 랭킹 페이지
- dashboard 응답에 `newly_earned_badges`, `nickname` 추가됨

### 토스 계좌 / 진단 (NEW — 2026-06-05)
- `POST /api/portfolio/import-toss` — 토스 계좌 보유종목을 실제 포트폴리오(Holding)로 동기화
  - 소유자 게이팅: `TOSS_OWNER_EMAIL`(콤마) 또는 `TOSS_OWNER_USER_IDS`(콤마) 중 매칭
  - 기존 실제 포트폴리오 교체(sync), 한국=.KS/.KQ 자동판별
- `GET  /api/debug/toss` — egress IP + 토큰 발급 여부 + 프록시 IP 진단 (IP 등록용)

### 헬퍼 (app.py 내부)
- `_get_usd_krw_rate()` — yfinance `KRW=X`, **10분 캐시**
- `_to_krw(amount, currency)` — KRW 환산
- `_fetch_current_price(ticker)` — 시세 조회 (대시보드 평가용)
- 수수료: 거래금액의 **0.1%**
- `fetch_naver_realtime_price(krx_code)` — 한국 실시간 시세 (~1분 지연, 30초 캐시)
- `fetch_kr_short_interest(krx_code)` — 네이버 일별 공매도 스크래핑
- `fetch_kr_supply_demand(krx_code)` — 네이버 외국인/기관 수급 스크래핑
- `fetch_kr_supplements(krx_code)` — 위 두 함수 통합 (30분 캐시)
- `_is_market_open(ticker)` — KST/EST 기준 장 개장 판별
- `_strip_hanja(text, label)` — Groq 응답 한자 → 한글 변환 + 잔여 한자 제거
- `_groq_chat(...)` — 모든 Groq 호출 공용 (model fallback + retry + 한자 필터 자동 적용)
- `US_SECTOR_HOLDINGS` — SPDR 11개 ETF별 대표 종목 ~20개 (하드코딩)
- `_US_NAME_FALLBACK` — 미국 주요 종목 영문명 매핑 ~150개
- **자산차트/배지 (저녁 세션)**:
  - `_save_today_snapshot(user_id, total, cash, positions)` — KST 일별 자산 스냅샷 upsert
  - `_fetch_benchmark_history(symbol, lookback_days)` — KOSPI/S&P500 yfinance 1h 캐시
  - `_normalize_benchmark(history, start_date_str)` — 시작일 기준 % 변환
  - `_build_badge_context(user, summary, positions, holdings_count)` — 배지 평가용 ctx 빌더
  - `_check_and_award_badges(user, ctx)` — 자격 충족된 배지 자동 부여, 새 키 리스트 반환
- **토스 (2026-06-05)**:
  - `_get_price_df(ticker, interval, min_bars)` — 토스 캔들 우선 → yfinance 폴백
  - `_toss_symbol_to_ticker(symbol, market)` — 토스 심볼 → 앱 티커 (.KS/.KQ)
  - `toss_api.*` — `get_prices/get_price`, `get_candles_df`, `get_exchange_rate`,
    `get_accounts`, `get_account_holdings`(다계좌 합산), `_proxies/_req`(프록시)

### 페이지 / 시황 대시보드 / DCF (NEW — 2026-07-25)
- `GET /` — 홈 = 시황 대시보드 (검색→시황→추세감지/포트폴리오 탭, JS DOM 재배치)
- `GET /stock/<ticker>` — 분석 전용 페이지 (같은 index.html, JS가 URL 경로로 모드 전환)
- `GET /api/market/overview` — 주요 지수 6종 + kr_open/us_open (1분 캐시)
- `GET /api/market/movers` — 대표주 55개 급등/급락 Top5 (KR/US, 10분 캐시)
- `GET /api/market/sectormap?market=KR|US` — 실전 섹터맵 12그룹+구성종목 (10분 캐시)
- `GET /api/dcf/comment?ticker=` — DCF AI 해설 (종목별 6h 캐시)
- analyze 응답에 `stock.dcf` 포함 (`compute_dcf` — analysis/valuation.py)
- 헬퍼: `_get_financials`(재무3표 6h 캐시), `_get_risk_free_rate`(^TNX 12h, KR은 None),
  `_SECTORMAP_KR/US`(큐레이션 그룹), `_stock_name`

---

## 5. 최신 작업 로그 (최신 → 과거 순)

### 📌 2026-07-25 (저녁) — 상세분석 탭 재구성 + 모바일 검색 수정 (`89fac4b`)

**1) 밸류에이션을 상세분석 탭으로 편입**
- 문제: DCF가 독립 `<section class="card dcf-card">`로 분석 화면 중간에 통째로
  튀어나와 비중이 과했음.
- 탭 재구성: [📊 기술적 분석] [📈 투자 판단] [💰 밸류에이션]
  - 기술적 분석 = 기존 지표(`#detailList`) + 매수/매도 구간(`#zonesList`) 통합.
    `#technicalContainer`로 감싸고 구간 앞에 `.detail-subhead` 소제목·구분선.
  - 비워진 3번째 자리에 `#valuationPanel` → 그 안에 기존 `#dcfCard` 이동.
  - DCF는 상세분석 카드 내부이므로 자체 배경/테두리/패딩·카드 제목 제거
    (`#valuationPanel .dcf-card{background:transparent;border:none;padding:0}`),
    탭 라벨이 제목 역할. 신뢰도 뱃지만 우측 정렬로 유지.
- **탭 조건부 노출**: 종목마다 DCF 산출 가능 여부가 다름(적자기업 등 None) →
  `#valuationTabBtn`을 `renderDcf`에서 show/hide. 또 매 분석마다
  `switchDetailTab('technical')`로 초기화(이전 종목의 밸류 탭이 남지 않게).
- `switchDetailTab`은 technical/fundamental/valuation 3개 컨테이너 토글로 변경
  (`data-tab="zones"` 제거됨).

**2) 모바일 검색창 찌그러짐 (480px 이하)**
- 원인: 480px 미디어쿼리에 **옛 세로배치용** `.search-btn{width:100%}`가 남아있는데,
  카드형 개편 때 나중 쿼리에서 `flex-direction:row`만 되돌림 → 버튼이 100% 폭을
  요구해 입력창이 거의 0으로 압착됨.
- 수정: 480px 쿼리를 row 유지로 정리 + `.search-btn{width:auto; flex:0 0 auto}`,
  `.search-input-wrap{flex:1 1 auto; min-width:0}` (640px·480px 양쪽 쿼리 모두).
  카드형 전환 후 남아있던 모바일 `.search-title` 20px → 14px 정리.
- 교훈: 레이아웃 방향을 바꿀 땐 **같은 브레이크포인트의 옛 규칙(width/flex)도
  함께 정리**할 것. `flex-direction`만 되돌리면 잔여 규칙이 살아남음.

### 📌 2026-07-25 — DCF 밸류에이션 + 홈 시황 대시보드/분석 페이지 분리 (Opus 세션)

**1) DCF 밸류에이션** (`5f001e2` → `5da2506`)
- 출처: anthropics/financial-services 레포의 dcf-model 스킬(Apache-2.0).
  핀비즈/기관용 Excel 산출물 대신 계산 절차만 `analysis/valuation.py`로 이식.
- 원칙: AI 코치의 `_coach_stats_block` 패턴 — 숫자는 Python 결정적 계산, AI는 해석만.
- 절차: 과거재무 → 컨센서스 블렌딩 성장 3시나리오(bear/base/bull, 고성장은 10년 fade)
  → EBIT→NOPAT→FCF → CAPM WACC(Blume 베타조정) → mid-year 할인 → 영구성장 터미널
  → EV−순부채 → 주당가치 + 민감도 5×5.
- **검증 중 잡은 실버그 4개** (전 종목 -60~98% 고평가로 나오던 원인):
  ① 운전자본 부호 이중 반영(AAPL FCF 138B 과대→87.8B, 실제 98.8B)
  ② 운전자본을 매출 '수준'에 비례→'증가분' 비례로(wc_per_drev)
  ③ 원본 베타 사용→Blume 조정(0.67β+0.33, NVDA 2.21→1.81)
  ④ 과거 CAGR만 사용→컨센서스(info.revenueGrowth) 60% 블렌딩(삼성 -67%→-38.5%)
- **UI 설계 — 역산이 주인공**: 과거재무 DCF는 고배수 성장주를 구조적으로 낮게
  평가하므로 적정주가 단정 대신 3단계 표시:
  역산 성장률(마진 고정) → 없으면 역산 영업이익률(성장 고정, TSLA 5.9%→66%)
  → 둘 다 없으면 beyond_model "재무 범위 밖"(AMD: 성장60%·마진70%로도 도달불가
  = 시장이 재무제표 밖 요인 반영 중이라는 신호로 안내).
- 현재가/DCF적정가(범위)/애널목표가 3개 기준점 + 신뢰도 뱃지(high/medium/low)
  + 경고 + 가정 접이식. `GET /api/dcf/comment` AI 해설(종목별 6h 캐시, 비차단 로드).
- 재무제표 `_get_financials` 6h 캐시, DCF 계산은 매 요청 실시간가로(역산값 최신 유지).
  무위험수익률: US=^TNX 12h 캐시, KR=yfinance 미제공→상수 3.2% (가정 UI 노출).
- ⚠️ 마진을 고정하는 이유(사용자 질문): 마진 확대는 DCF에서 가장 남용되는 가정
  → 가정하지 않고 역산해서 드러내는 방향. HANDOFF에 기록해둠.

**2) 홈 시황 대시보드 + /stock/<ticker> 분리** (`571cd41`)
- 홈(/)이 검색 전 텅 비던 구조 → 시황 대시보드로 개편.
- `GET /api/market/overview`: ^KS11/^KQ11/KRW=X/^GSPC/^IXIC/^VIX 배치(1분 캐시)
  + kr_open/us_open. `GET /api/market/movers`: 대표주 55개 Top5 급등/급락(10분 캐시).
- `GET /stock/<ticker>` 라우트 = 같은 index.html, JS가 `PAGE_TICKER`(URL 경로)로
  홈/분석 모드 전환. **analyze() 한 곳 게이트**: 홈이면 gotoStock() 이동,
  분석 페이지에서 다른 종목 검색해도 URL 이동 → 모든 진입점 자동 커버.
- body.stock-mode CSS로 홈 요소(대시보드/포트폴리오탭) 숨김 — 비동기 로드 후에도 유지.
- 구형 /?ticker=X → /stock/X 리다이렉트.

**3) 실전 섹터맵 (핀비즈 스타일)** (`1bbad2d`)
- 사용자 피드백: GICS 11개(미국)·네이버 테마 200개(한국)는 실전 매매와 안 맞음.
  핀비즈는 공식 임베드 미제공(iframe 차단) → 동일 문법 자체 구현.
- `_SECTORMAP_US/KR`: 매매 단위 큐레이션 12그룹씩(빅테크/반도체/AI소프트웨어/
  방산/원자력/크립토... · 반도체/2차전지/방산/조선/바이오/엔터...), 대표주 구성.
- `GET /api/market/sectormap`: yf.download 배치 1회, 그룹 등락=구성종목 단순평균,
  10분 캐시. weight(시총 근사 1~10) → 타일 크기(hm-xl/lg/md/sm), 색=등락률 7단계.
  큰 타일엔 대표종목 미리보기. KR 44개 티커 전부 실측 확인.
- 시장 토글 통합(setDashMarket): 섹터맵+급등락 동시 전환. 기본값=열린 시장,
  둘 다 마감이면 KST 06~17시→KR, 그 외→US. 사용자가 토글하면 유지.

**4) UX 통일** (`6f30be7`, `60d76ad`)
- 섹터 강도 탭 제거(섹터맵이 대체). JS는 기존 가드로 안전, `/api/sectors/strength`
  API·함수는 유지(구성종목 API는 사용 중이지 않지만 보존).
- 섹터맵 클릭 → 인라인 드릴다운 대신 **모달**(#sectorModal): 이름/현재가/등락 3열,
  응답에 members 포함이라 추가 요청 없음.
- 추세감지/내포트폴리오 섹션: 풀폭 밑줄 탭 → 시황과 같은 1200px 카드+알약 탭.
- 검색 영역: 풀폭 그라데이션 히어로 → 같은 톤 카드(제목 "🔍 종목 검색" 인라인).
- 홈 순서(JS DOM 재배치): 검색 → 시황 → 추세감지/포트폴리오 탭.

### 📌 2026-06-12 (저녁) — 모의매매 조작차단 + 랭킹 실시간평가 + UI 다수 (Opus 세션)

**1) 모의매매 체결가 서버 강제 (수익률 조작 차단)** (`616739a`)
- 문제: `trading_buy/sell`이 클라이언트가 보낸 `price`를 그대로 신뢰 → API 직접 호출로
  임의 가격 체결 가능(수익률 조작). 프론트 가격칸도 자유 편집됨.
- 해결: 백엔드가 클라 price 무시, `_fetch_current_price(ticker)`로 **서버 실시간가 체결**.
  실패 시 503. body에서 price 미전송.
- `_fetch_current_price` 강화: 토스 → 네이버(한국) → yfinance 순 + **3초 캐시**
  (`_fetch_current_price_uncached` 분리). 토스가 한·미 모두 1순위(폴백은 보조).
- `GET /api/realtime-price?ticker=` 신설 (모달/헤더 1초 폴링용).
- 프론트(trading.js/main.js): 가격칸 `readonly`+`🔴실시간` 라벨, 모달 열림 동안 1초 폴링,
  닫으면 중지. 분석 페이지 모의매수/매도 모달에 **메모칸** 추가(note 전송).

**2) 랭킹 실시간 평가** (`94be6ed`)
- 문제: `total` 랭킹이 각 유저 최신 `AssetSnapshot` 의존 → 본인이 대시보드 열어야만 갱신.
- 해결: `_realtime_total_map(users)` — 랭킹 후보 전원 보유종목을 모아 고유 티커만 일괄
  시세 조회 → 유저별 (현금+평가금) 총자산 실시간 계산, **90초 캐시**(`_RT_TOTAL_CACHE`).
- `total`은 100% 실시간. `7d/30d`는 시작점=과거 스냅샷, 끝점=실시간 총자산.
- 반환 dict에 `has_holdings` 포함(미참여자 제외용, 아래 4번).

**3) 분석 헤더 현재가 1초 갱신** (`882c207`)
- 장중(`is_market_open`)이면 `/api/realtime-price` 1초 폴링으로 현재가+등락 갱신.
  전일종가 baseline = 분석시점(현재가−등락)으로 등락 재계산. 새 분석 시작/장마감 시 중지.
- `startStockPricePolling`/`stopStockPricePolling` (main.js). `window._lastStock.current_price`도 갱신.

**4) 보유종목 토스 스타일 토글 + 버그수정** (`c9a24f1`, `75f25c0`)
- trading.html 보유종목 헤더에 **평가금/현재가** · **원/$** 토글 2종.
  `_convCur`(exchange_rate로 native↔표시통화 환산) + `_fmtCur`. 손익·매입가도 환산, %는 통화무관.
- ⚠️ 버그(`75f25c0`): `loadAssetHistory`가 `document.querySelectorAll('.ah-period-btn')`로
  **페이지 전체** active 제거 → 같은 클래스 쓰는 보유종목/리뷰 토글 초기 active까지 삭제됐음.
  → `.asset-history-card` 범위로 한정. (교훈: 공유 클래스 토글은 컨테이너 범위 필수)

**5) 랭킹: 초기화 횟수 배지 + 미참여자 제외** (`dcb475a`)
- `User.reset_count` 컬럼(마이그레이션 `ADD COLUMN ... DEFAULT 0`), `trading_reset`에서 +1.
- 안기명 2회 보정: `UPDATE users SET reset_count=2 WHERE nickname='안기명' AND COALESCE(reset_count,0)=0` (멱등).
- leaderboard 응답에 `reset_count`, leaderboard.js 닉네임 옆 `🔄N` 배지(.lb-reset-tag).
- 보유종목 0 + 총자산 == 초기금(1억)이면 랭킹 제외(사실상 미참여).

**6) 재미 배지 10종 추가 후 카테고리 분배** (`da8e7c0` → `b916a5a`)
- 신규: 올빼미🦉 큰손🐳 단주의낭만🪙 물타기장인💧 종목수집가🗂️ 광속매매⚡
  다이아몬드핸드💎 연승행진🔥 칼같은손절✂️ 풀베팅🎲 (25→35개).
- `_build_badge_context`에 통계 9종 추가: night_owl_count, max_single_trade_krw,
  has_single_share, max_same_ticker_buys, unique_tickers_traded, worst_holding_pct,
  max_win_streak, cash_ratio, same_day_flip.
- 처음엔 전부 "스타일" 카테고리 → 사용자 요청으로 활동/트레이딩/포트폴리오/성과에 분산,
  스타일 제거. 분포: 활동6 수익6 트레이딩6 포트폴리오6 글로벌3 성과5 꾸준함3.

**7) 분석: 고점 대비 현재가(drawdown) 위젯** (`8aeb12c`)
- analyze에 `calc_drawdown(days)` — 기간 내 최고가(High) 대비 현재가 %, 신고가 갱신 여부.
  `stock_data["drawdowns"] = {1w, 1m, all}`.
- 주요지표 카드 상단 미니위젯(3칼럼): `renderDrawdowns`. 하락폭 색상(노랑→주황→빨강),
  신고가는 초록 🔺. 모바일 3칼럼 유지 반응형.
- 위치 선정: 52주 고점/저점과 같은 가격위치/리스크 맥락 → 기술적 "주요 지표"(투자판단 아님).

**Railway 장애 메모**: 이 세션 중 Railway 인시던트로 webhook 누락 → 일부 커밋 자동배포 안 됨.
빈 커밋(`e66a6be`) push로 재트리거 해결. 수동 Redeploy가 막히면 빈 커밋이 우회책.

### 📌 2026-06-12 (낮) — 전 AI 기능 Gemini 우선 전환 + README 갱신 (`9e31d80`, `819af22`)

**1) 기업분석·급등이유도 Gemini 우선으로** (`9e31d80`)
- `analyze_move_reason` / `fetch_company_overview`의 `_groq_chat` 직접 호출을
  `_ai_chat`(Gemini→Groq 폴백)으로 교체 → **이제 4개 AI 기능 전부 동일 경로**
- Railway에 `GEMINI_API_KEY` 등록 완료 (사용자 확인)
- 기업분석은 6h 캐시(`_OVERVIEW_CACHE`)라 기존 종목은 캐시 만료 후 Gemini 반영

**2) README.md 전면 업데이트** (`819af22`)
- Render→Railway, Groq전용→Gemini우선 등 구식 내용 전부 교체
- 모의투자/토스연동/AI코치/포트폴리오점검/포지션노트/보안 섹션 추가
- 향후 계획 표 (DART 임원매매 / 시즌제 / 백테스트 / 자동손절)

### 📌 2026-06-09~11 — 포지션 노트 + AI 코치 + 포트폴리오 점검 + Gemini 도입 (다수 커밋, 최종 `7bb0eab`)

**1) 보안/안정성 4종 세트**
- `/api/debug/toss`: `_is_toss_owner()` 게이팅 — 비오너는 404 (정보 노출 차단)
- `import-toss`: 토스 응답 빈 리스트면 404 에러 반환 (기존 보유 지우는 사고 방지)
- `FLASK_SECRET_KEY`: `RAILWAY_ENVIRONMENT` 감지 시 미설정이면 RuntimeError로 기동 차단
- `requirements.txt`: `requests==2.33.1` 버전 고정

**2) 포지션 노트** (Transaction.note)
- `models.py`: `Transaction.note` String(300) + `to_dict()` 반영
- 마이그레이션: `ALTER TABLE transactions ADD COLUMN IF NOT EXISTS note VARCHAR(300)`
- buy/sell API가 `note` 받음 (300자 절단). dashboard가 티커별 최신 노트를 포지션에 포함
- 프런트: 매수/매도 모달에 `<textarea>`(buyNote/sellNote), 보유카드 `.pf-note`,
  거래내역 `tx-note-row`. XSS 방지용 `escapeHtml()` 추가

**3) AI 매매 코치** (`GET/POST /api/trading/coach`)
- 핵심 설계: AI에게 원시 거래 던지지 않고 **Python에서 FIFO 통계 선계산** 후 주입
  - `_coach_stats_block(txs)`: 승률, 평균 보유일 버킷, 최고/최악 매매, 종목별 PnL Top3, 노트 작성률
- 프롬프트 규칙: 통계 인용 의무, "모니터링 필요" 류 모호 표현 금지, 항목마다 실행 제안
- `_COACH_FOREIGN_RE`: 한글+ASCII 외 문자 제거 (Groq Llama가 러시아어 토큰 뱉던 버그 해결)
- 10분 쿨다운 + `_COACH_CACHE` 서버 캐시. 프런트 trading.html 코치 카드

**4) AI 포트폴리오 점검** (`GET/POST /api/portfolio/review`)
- `mode=paper|real` — 모의(PaperHolding)/실제(Holding) 토글
- 종목별 비중, 집중도(최대 종목 비중), KRW/USD 통화 분산 계산 → AI 의견
- 10분 쿨다운 + `_REVIEW_CACHE`. 프런트 토글 버튼 + 카드 (`_reviewMode`, `_reviewResults`)

**5) 보유종목 📊 분석 바로가기**
- 보유카드에 분석 버튼 → `/?ticker=XXX` 이동
- `main.js`: DOMContentLoaded에서 `?ticker=` 쿼리 감지 시 자동 `analyze()` 실행

**6) Gemini API 도입** (`7bb0eab`)
- 저번 실패 원인: Gemini 키를 Groq 엔드포인트로 보내는 잘못된 코드였음
- `_GEMINI_MODELS = ["gemini-2.5-flash", "gemini-2.5-flash-lite"]`
- `_gemini_chat()`: v1beta `generateContent`, `thinkingBudget: 0` 필수(생각 토큰이 출력 예산 잠식),
  모델 간 폴백 + 429 재시도. `gemini-2.0-flash`는 429 빈발이라 제외
- `_ai_chat()`: GEMINI_API_KEY 있으면 Gemini 우선, 실패 시 Groq 폴백
- 무료 한도: flash 분당 10/일 250 수준 — 쿨다운+캐시 덕에 충분
- SW/캐시 버전 v35 → **v38** (이 기간 3회 bump)

**1) Oracle Cloud VM + tinyproxy 고정 IP 프록시 구축 완료** (코드 변경 없음, 인프라)
- VM `<ORACLE_VM_IP>` (Chuncheon, Ubuntu 22.04, E2.1.Micro Always Free)
- tinyproxy <PROXY_PORT> + BasicAuth 가동 (자격증명은 `.env`의 `TOSS_PROXY_URL`), HTTP/HTTPS 검증 OK
- 토스 콘솔 IP 등록 + Railway `TOSS_PROXY_URL` 설정 → 재배포 IP 변동 영구 해결
- **설치 중 막혔던 함정 4가지 (TOSS_PROXY_SETUP.md에 반영)**:
  1. **apt가 IPv6로 나가 timeout** → `apt-get -o Acquire::ForceIPv4=true` 필요
     (cloud-init이 이 때문에 실패 → 수동 설치함)
  2. **비밀번호 특수문자 파싱 불가** → tinyproxy가 `!` 등 특수문자에서
     "Syntax error" → 영숫자 전용 비밀번호로 변경. (DefaultErrorFile/StatFile/
     ViaProxyName 등 따옴표 필요한 줄도 제거하는 게 안전)
  3. **systemd Type=forking 멈춤** → "activating"에서 행. override.conf로
     `Type=simple` + `ExecStart=/usr/bin/tinyproxy -d`(foreground) 고정
  4. **iptables 순서** → Oracle Ubuntu INPUT 체인 끝에 REJECT catch-all 있음.
     <PROXY_PORT> ACCEPT를 REJECT **앞**(예: 5번)에 삽입해야 함 (`-I INPUT 5 ...`)
- SSH 개인키 `<SSH_KEY_FILE>`는 `.gitignore`에 `*.key`, `ssh-key-*` 추가로 보호

**2) 랭킹 페이지 로그인 상태 미반영 버그 수정** (`bfab441`)
- 증상: 로그인 상태로 `/leaderboard` 들어가도 "로그인" 버튼이 계속 떴음
- 원인: `leaderboard.js` initAuth가 `/api/me` 응답을 `me.id`로 직접 읽음.
  실제 응답은 `{ user: {...} }` 구조라 항상 undefined → authArea 갱신 안 됨
- 해결: `data.user.id`로 수정 (trading.js와 동일 패턴), `profile-area` 마크업 통일
- 캐시 버전 v34→v35 (SW `sa-v35` + 템플릿 `?v=35` 3개 파일)

### 📌 2026-06-05 — 토스 계좌 import + 포트폴리오 분리 + 프록시 지원 (다수 커밋)
이번 세션 토스 관련 대규모 작업. 핵심 흐름:

**1) 토스 시세/차트/환율 연동** (`1625299`, `b4ea46f`)
- `_get_price_df` 토스 캔들 우선 + yfinance 폴백 (build_chart_data, analyze)
- `_get_usd_krw_rate`/`_fetch_current_price`/실시간 시세 토스 우선
- 실동작 수정 3건: IPv4 강제(HAS_IPV6=False), 캔들 중첩응답 파싱(result.candles +
  nextBefore 페이지네이션), 한국 캔들 날짜 밀림(시장 오프셋 보존)

**2) 포트폴리오 ↔ 모의투자 테이블 분리** (`1ed7bb2`)
- 신규 `PaperHolding` 모델 — 모의투자 전용. `/api/trading/*` → PaperHolding
- `/api/portfolio/*` + 분석 "내 포지션" → Holding (실제 보유)
- 마이그레이션: create_all 전 `_paper_holdings_existed` 체크 → 최초 분리 시
  기존 holdings를 paper_holdings로 1회 이전, 실제 포트폴리오는 빈 상태로 시작
- 랭킹/스냅샷/배지는 모의투자 기반 → 실제 포트폴리오 자동 제외

**3) 랭킹 방어** (`651080a`)
- 비현실적 수익률(>100000%) / 손상자산(>100조) 제외 (테스트 쓰레기 데이터 대응)
- 별도로 DB에서 비정상 계정 정리 SQL 제공함

**4) 토스 계좌 import** (`35e5f1c`, `7864c55`, `b774480`)
- `POST /api/portfolio/import-toss` — 토스 보유종목 → 실제 포트폴리오 동기화
- `toss_api.get_accounts/get_account_holdings`(다계좌 합산)
- 소유자 게이팅: `TOSS_OWNER_EMAIL`(콤마) + `TOSS_OWNER_USER_IDS`(콤마, 카카오는 이메일
  미제공이라 user_id로). <OWNER> = id1(kakao)+id2(google) → `TOSS_OWNER_USER_IDS=<OWNER_USER_IDS>`
- 프런트 "↻ 토스 계좌 불러오기" 버튼 → **import 성공 확인됨 (10종목)**

**5) 고정 IP 프록시 지원** (`b4008b7`, `65ddef9`)
- Railway egress IP가 재배포마다 바뀌는 문제 → `TOSS_PROXY_URL` 경유 지원
- `toss_api._req`로 모든 토스 호출 프록시 라우팅. 미설정 시 직접 연결
- `TOSS_PROXY_SETUP.md` 가이드 (Oracle 무료 VM + tinyproxy). VM은 사용자 보류 중

**6) IP 우회 SQL 스크립트** (`ba8705c`, `232b5d2`)
- `scripts/toss_to_sql.py` — 로컬(IP 등록됨)에서 토스 보유종목 → INSERT SQL(UTF-8 파일)
  생성 → Railway DB 콘솔 붙여넣기. 서버 import가 IP로 막힐 때 우회용
- 생성 파일 `holdings_import_*.sql`은 gitignore

### 📌 2026-05-22 심야 — 토스증권 Open API 연동 (`1625299`)
**목적**: 시세/차트/환율을 토스증권 공식 데이터로 (특히 한국 종목 정확도 ↑).
yfinance/네이버는 폴백으로 유지 → 토스 실패/미커버 시 자동 대체.

**`services/toss_api.py` (NEW)**:
- OAuth2 Client Credentials → access_token 24h 캐싱 (thread-safe)
- `get_prices/get_price`: 실시간 시세 (한국+미국)
- `get_candles_df`: 일봉 페이지네이션(최대 ~2000봉)+60초 캐시, 주/월봉은 일봉 리샘플(W-FRI/ME)
- `get_exchange_rate`: USD/KRW
- `to_toss_symbol` (005930.KS→005930), `is_eligible` (지수^/환율=X 제외)
- `_extract_list`: 응답 래퍼 방어적 파싱

**`app.py` 통합**:
- `_get_price_df(ticker, interval, min_bars)`: 토스 캔들 우선 → yfinance 폴백
  → `build_chart_data()` + `analyze()` df/df_weekly에 적용
- `_get_usd_krw_rate()`: 토스 환율 우선
- `_fetch_current_price()`: 토스 우선 (대시보드)
- analyze 실시간 시세: **토스 → 네이버(KR) → yfinance**
- 응답에 `realtime_source="toss"`, `chart_source` 추가
- 펀더멘털(stock.info)은 토스 미제공 → yfinance 유지

**프런트**: main.js 실시간 출처 라벨 "토스 실시간" 추가

**엔드포인트** (토스 base `https://openapi.tossinvest.com`):
- `POST /oauth2/token` (form: grant_type=client_credentials, client_id, client_secret)
- `GET /api/v1/prices?symbols=005930,AAPL` (최대 200개, 콤마구분)
- `GET /api/v1/candles?symbol=X&interval=1m|1d&count=1~200&before=ISO&adjusted=true`
- `GET /api/v1/exchange-rate?baseCurrency=USD&quoteCurrency=KRW`

**⚠️ 미해결**: `live` 키가 IP 허용목록 필요 → 콘솔에서 IP 등록 전까지 401 (폴백 동작)

### 📌 2026-05-22 저녁 — 모의투자 포지션 카드 색상도 개선 (`d69cd95`)
**문제**: ed3cf61 에서 분석 페이지 포트폴리오 카드(`main.js _pfCardHTML`)만 수정.
모의투자 페이지는 별도 함수(`trading.js renderPositions`)가 카드를 그리는데 옛
`score-high/mid/low/neg` 클래스 그대로였음.

**해결** (`static/js/trading.js`):
- renderPositions의 badgeCls/dirClass 로직을 main.js와 동일하게 통일
- 방향 우선 (`score-gain-strong/gain/flat/loss/loss-strong`)
- 카드에 `pf-dir-gain/loss/flat` 추가 → 좌측 컬러 보더
- 손익 금액 `pf-amount` 클래스 (굵기/크기 강조)
- 캐시 버스팅 `?v=29 → ?v=30`, SW `sa-v30 → sa-v31`

### 📌 2026-05-22 저녁 — SW 캐시 우회 (`994ac68`)
**문제**: 클라이언트가 옛 Service Worker 캐시로 인해 새 main.js/style.css를 못 받음
**해결**: 모든 HTML의 정적 자산에 `?v=29` 쿼리 추가 → URL 자체가 달라져 옛 SW
캐시 미스 → 강제 네트워크 fetch. SW `sa-v29 → sa-v30`.

### 📌 2026-05-22 저녁 — 포트폴리오 카드 수익/손실 한눈에 (`ed3cf61`)
**문제**: 기존 뱃지 색이 강도 기준 (high=노랑, mid=파랑, low=회색, neg=빨강) 이라
+10%와 -3% 가 모두 파랑·노랑으로 보여 수익/손실 즉시 구분이 어려움.

**해결** (`static/js/main.js` + `static/css/style.css`):
- 뱃지 색은 방향이 1순위: 녹(이익) / 회(보합) / 적(손실)
- 진하기는 절댓값: `gain-strong(15%+) / gain / flat / loss / loss-strong(-15%+)`
- 카드 좌측 4px 컬러 보더 (`pf-dir-gain/loss/flat`)
- 좌측 그라데이션 배경 (수익=연녹/손실=연적)
- 손익 금액 `+/-원` 13px bold 강조
- ⚠️ 분석 페이지의 _pfCardHTML 만 수정 — trading.js는 d69cd95에서 보완

### 📌 2026-05-22 저녁 — 챌린지(배지 25종) + 랭킹 + 닉네임 (`7ae81d7`)
**DB**:
- User에 `nickname`(unique), `is_public` 컬럼 추가
- 신규 `UserBadge` 모델
- PostgreSQL 마이그레이션 SQL 추가

**`services/badges.py` (NEW)**:
- 25개 배지 7카테고리 5티어: 활동(4) / 수익(6) / 트레이딩(3) / 포트폴리오(3)
  / 글로벌(3) / 성과(3) / 꾸준함(3)
- 티어: 브론즈/실버/골드/다이아/전설
- `evaluate_badges(ctx, earned_keys)` — 이미 획득한 키 제외하고 새로 자격된 키 반환
- `badge_public_dict(b)` — 프론트로 보낼 때 check 함수 제외

**`app.py` 통합**:
- `_build_badge_context()` — 거래 통계/포지션/스냅샷 일수 등 ctx 빌드
- `_check_and_award_badges()` — DB에 새 배지 insert + 새 키 반환
- `trading_dashboard()`에서 자동 호출, 응답에 `newly_earned_badges` 포함

**새 API**:
- `GET /api/me/badges`, `GET/POST /api/me/nickname`, `GET /api/leaderboard`
- `GET /leaderboard` 페이지 라우트

**UI**:
- `/leaderboard` 신규 페이지 (탭 3개: 전체/30일/7일, 금/은/동 메달, 내 행 하이라이트)
- `/trading` 닉네임 변경 버튼(🏷️) + 모달 (최초 1회 자동 안내)
- `/trading` 🏅 내 배지 섹션 (카테고리별 그룹, 잠금/획득 시각화, 티어 색상)
- 새 배지 획득 시 우측 하단 토스트 알림 (3.2초 간격 순차)
- 헤더 nav에 `🏆 랭킹` 링크 추가 (모든 페이지)

**규칙**:
- 닉네임 설정 안 한 사용자는 랭킹에 등장 안 함 (옵트인)
- 다른 유저의 user_id는 응답에서 제거 (프라이버시)
- `trading_reset` 시 배지/스냅샷도 삭제 (완전 리셋)

### 📌 2026-05-22 — 시가총액 None 포맷 오류 수정 (`fdaa822`)
**문제**: 288980.KS 분석 시 "unsupported format string passed to NoneType.__format__"
**원인**: `fetch_company_overview` 프롬프트의 `{mktcap:,} {currency}` 가 yfinance의
None 값을 만나면 크래시. 일부 한국 소형주는 marketCap이 None.

**해결**:
- 시가총액/PER/선행PER 모두 None-safe 포맷 헬퍼로 분리 (조원/억원 단위 자동 선택)
- analyze() except 블록에 traceback 로깅 추가 (향후 디버깅용)

### 📌 2026-05-22 저녁 — 자산 변화 차트 + KOSPI/S&P500 벤치마크 (`4e0bf61`)
**DB**:
- 새 모델 `AssetSnapshot` (user_id, date, total_assets_krw, cash_krw, positions_value_krw)
- `(user_id, date)` 유니크 → KST 기준 일별 1회 upsert
- PostgreSQL CREATE TABLE IF NOT EXISTS + index

**`app.py`**:
- `_save_today_snapshot()` — `trading_dashboard()` 호출 시 자동 upsert
- `_fetch_benchmark_history(symbol, days)` — ^KS11/^GSPC yfinance, 1시간 메모리 캐시
- `_normalize_benchmark(history, start_date)` — 시작일 첫 종가를 100% 기준으로 정규화
- 새 엔드포인트 `GET /api/trading/history?days=7|30|90|all`
- `trading_reset()`에서 스냅샷 함께 삭제

**프런트** (`trading.html` + `trading.js`):
- LightweightCharts CDN 추가
- `📈 자산 변화 추이` 카드 (포트폴리오 요약 ↔ 빠른 매수 사이)
- 기간 토글 7D/30D/90D/전체
- 3-line chart: 내 자산(녹) / KOSPI(파) / S&P500(주황) 모두 `% return`
- 헤더 우측 비교 요약 (`내 +5.3% · KOSPI +1.2% · S&P +0.8%`)
- 0% baseline 점선
- 데이터 부족 시 안내 문구

### 📌 2026-05-22 — 전일 종가 계산 오류 수정 (`3cf54ea`)
**문제**: RKLB처럼 변동성 큰 종목에서 `fast_info.previous_close`가 이틀 전 종가 반환 → 실제 -5.1%인데 +3.6%로 표시

**해결** (`app.py` analyze() 함수):
- `fast_info.previous_close` 완전 폐기, 히스토리에서 직접 판단
- `is_last_bar_today` 플래그: `df.index[-1]`이 시장 타임존 기준 오늘인지 판별
- 오늘 인트라데이 봉이면 → `iloc[-2]`가 어제 종가
- 어제 봉이면 (pre-market 등) → `iloc[-1]`이 어제 종가
- 모든 시나리오(장중/장마감/pre-market/주말) 검증 통과

### 📌 2026-05-22 — Groq AI 프롬프트 강화 + 한자 자동 변환 (`5535259`)
**기업분석 프롬프트 v2** (`fetch_company_overview`):
- 시니어 애널리스트 페르소나, 한국 투자자용 톤
- [기업소개] 한국 유사 기업 비유 의무 (월마트=이마트+홈플러스)
- [주요사업] 매출 비중/규모 의무 → 비즈니스 모델 한눈에
- [기업분석] 주어진 매출 추이/PER 직접 인용, 경쟁사 실명 거론 의무
- max_tokens 800 → 1200, temp 0.4 → 0.35

**급락/급등 이유 v2** (`analyze_move_reason`):
- 시니어 트레이더 페르소나
- 4단계 우선순위 프레임워크 (캐털리스트→섹터/시장→기술적→수급)
- 출력 4요소: 핵심 원인 / 시장 맥락 / 데이터 근거 / **모니터링 포인트**
- max_tokens 400 → 550

**한자 방지 3중 안전장치**:
1. `system_msg`에 한자 절대 금지 + 한자어→한글 풀어쓰기 의무 명시
2. `user_msg`에 倉庫→창고, 賣出→매출 예시 명시
3. `_strip_hanja()` 응답 후처리: 35개 자주 등장 한자어 한글 변환 + 잔여 한자 정규식 제거 + 로그
- `_HANJA_RE` 정규식: CJK 통합 한자 + 확장 A + 호환 한자
- `_HANJA_MAP` 매핑: 35개

### 📌 2026-05-22 — 스코어카드 모바일 탭 도움말 (`7b61525`)
**문제**: HTML `title` 속성은 모바일에서 동작 안 함 → ⓘ 설명을 볼 수 없음

**해결** (`static/js/main.js`):
- `toggleScHelp(iconEl, event)`: ⓘ 탭 시 anchor(metric row / factor card / header) 안에 도움말 박스 추가
- 같은 ⓘ 재탭 → 토글로 닫힘
- 다른 ⓘ 탭 → 이전 박스 자동 닫힘
- 빈 공간 클릭 → 모든 박스 닫힘 (전역 click listener)
- 데스크톱은 기존 `title` hover 그대로 유지
- 4팩터/헤더 ⓘ도 `_helpInline()` 헬퍼로 통일
- 활성화 ⓘ → `m-help-open` 클래스 → 파란 배경 강조
- 💡 이모지 prefix, fade-in 애니메이션
- 모바일: ⓘ 22×22 (데스크톱 18×18) 터치 영역 확보

### 📌 2026-05-22 — 섹터 강도 모바일 새로고침 버튼 컴팩트 (`a49abc9`)
- 모바일(≤640px)에서 `🔄 새로고침` 텍스트 줄바꿈 문제
- 데스크톱은 텍스트 유지, 모바일은 아이콘 🔄 만 원형 36×36
- `<span class="btn-label-desktop">` 모바일에서 display:none
- `title`/`aria-label` 보존 접근성 OK

### 📌 2026-05-22 — 섹터 강도 상위 5개만 표시 (`6c126a0`)
- `TOP_N = 5` 상수, 기본 5개 표시
- "더 보기 ▼ (N개 더)" 클릭 시 전체 토글 (기존 동작 유지)

### 📌 2026-05-22 — 한국 종목 보충 데이터 (`4a9a837`)
**배경**: yfinance가 한국 종목 내부자/공매도 데이터 미수집 → 스코어카드 비어있음

**백엔드** (`app.py`):
- `fetch_kr_short_interest(krx_code)`: 네이버 일별 공매도 페이지 스크래핑
  → 당일 공매도 비중 / 잔고 비중 / 5일 평균
- `fetch_kr_supply_demand(krx_code)`: 네이버 외국인/기관 페이지 스크래핑
  → 외국인 보유율 / 외국인+기관 5일 순매수 (부호 색상 보정)
- `fetch_kr_supplements(krx_code)`: 30분 캐시 통합 fetcher
- `analyze()`: 한국 종목이면 `scorecard.metrics`에 `kr_*` 필드 주입
- DART 공시 검색 URL 자동 생성 (corp_code 없이 종목코드로 직링크)

**프런트**: 한국 종목 분석 시 별도 섹션 **🇰🇷 한국 시장 시그널** 자동 등장
- 외국인 보유율 / 외국인·기관 5일 순매수 / 공매도 잔고+5일평균
- 부호 색상 (good=green / bad=red), 주식수 단위 자동 변환 (천/만/억주)
- 내부자 매매 행은 **DART 공시 보러가기 ↗** 링크로 대체
- 모든 지표 ⓘ 툴팁 (kr_foreign, kr_for_net, kr_inst_net, kr_short_bal, kr_short_5d)

### 📌 2026-05-22 — 스코어카드 ⓘ 툴팁 + 한국 한계 안내 (`3efd4e3`)
- `_SC_HELP` 객체: 각 지표 설명 (의미/임계값/판단 기준)
- `_helpIcon(key)` 헬퍼: ⓘ HTML 생성
- 4팩터 카드 hover 시 무엇을 측정하는지 표시
- 종합 등급 헤더에 부제목 추가
- 한국 종목 분석 시 노란 안내 박스: 일부 지표 yfinance 미수집 가능

### 📌 2026-05-22 — 월가 스타일 펀더멘탈 스코어카드 (`c37ce96`)
**새 모듈** `analysis/advanced.py`:
- **Tier 1 (5)**: FCF Yield/Margin, PEG, Margins+YoY, EPS Revision, EV/EBITDA
- **Tier 2 (5)**: Shareholder Yield, Short Interest, Insider Activity, Piotroski F-Score, Net Debt/EBITDA
- **Q/V/G/M 4팩터** 점수 (각 0~100):
  - Quality   = ROE + FCF Margin + Op Margin + F-Score + Net Debt
  - Value     = P/E + PEG + EV/EBITDA + FCF Yield
  - Growth    = 매출/EPS 성장 + 마진 추세
  - Momentum  = 1M 가격 + EPS Revision + 영업마진 YoY
- **종합 등급**: A+/A/B+/B/C+/C/D/F (4팩터 평균)

**ai_analysis.py 통합**:
- `analyze_signals(df, info, df_weekly, stock=None)` — `stock` 인자 추가
- `scorecard` 키로 응답에 포함

**UI** (분석 페이지 "투자 판단" 탭 최상단):
- 종합 등급 + 4팩터 그리드 (각 카드별 등급/점수/막대)
- 등급별 색상 (A=green, B=blue, C=yellow, D=orange, F=red)
- 접이식 상세 (10개 지표 카테고리별)
- 좋음/나쁨 임계값으로 색상 강조

### 📌 2026-05-22 — 미국 종목명 표시 + 한국 테마 스크래퍼 견고화 + 모의투자 새로고침 (`a687b9f`)
**1) 미국 종목명**:
- `_US_NAME_FALLBACK` 매핑 ~150개 (SPDR 상위 종목)
- `_lookup_us_name(ticker)`: STOCK_DB 우선, 없으면 폴백
- 카드 표시: `Apple (AAPL)` / `Micron (MU)` 형식

**2) 한국 테마 상세 스크래퍼 견고화** (`_fetch_kr_theme_constituents`):
- 셀렉터: `type_5` 하드코딩 → "code= 링크가 가장 많은 테이블" 자동 선택
- 인코딩 자동 감지 (euc-kr → cp949 → utf-8)
- 등락률 컬럼 자동 폴백 (% 포함 셀 탐색)
- 음수 부호 보정: img/CSS class/text 모두 검사

**3) 모의투자 자산 새로고침** (`trading.html` + `trading.js`):
- 작은 원형 ↻ 버튼 (초기화 옆)
- `refreshDashboard(btn)`: 시세/평가금액 재fetch
- spinning 클래스 회전 애니메이션 (최소 400ms 표시)

### 📌 2026-05-22 — 섹터/테마 카드 펼치면 대표 종목 상승률 순 (`5193c4c`)
**백엔드**:
- `US_SECTOR_HOLDINGS`: SPDR ETF별 대표 종목 ~20개 하드코딩
- `_fetch_us_sector_constituents(etf_ticker)`: yfinance 일괄 fetch → 당일 등락률 → 상위 15개
- `_fetch_kr_theme_constituents(theme_no)`: 네이버 테마 상세 스크래핑 → 상위 20개
- 새 엔드포인트 `/api/sectors/constituents`
- KR 테마 강도 응답에 `theme_no` 추가

**프런트**:
- 섹터 카드 클릭 → 인라인 드로어 열림 (▼ 회전)
- 외부 링크는 ↗ 별도 버튼
- 종목 행 클릭 → 분석 페이지로 자동 검색
- 5분 캐시, 모바일 반응형 그리드

### 📌 2026-05-22 — 섹터/테마 강도 랭킹 탭 (`b52dfcb`)
**백엔드** (`app.py`):
- `US_SECTOR_ETFS`: SPDR 11개 (XLK/XLC/XLY/XLP/XLF/XLV/XLI/XLE/XLB/XLU/XLRE)
- `_fetch_us_sector_strength()`: yfinance 일괄 fetch → 강도 점수 = `0.3*1D + 0.4*1W + 0.3*1M + log(거래량비) * 3`
- `_fetch_kr_theme_strength()`: 네이버 테마 페이지 6페이지 스크래핑 (~200개)
  → 강도 점수 = `0.45*1D + 0.35*3D + 0.20*상승종목폭`
  → 주도주 3개 포함
- 5분 메모리 캐시, `?force=1` 무효화
- `/api/sectors/strength?market=US|KR` 엔드포인트

**프런트**:
- 메인 페이지 '추세 상승 감지' ↔ '내 포트폴리오' 사이에 **🔥 섹터 강도** 탭
- 1/2/3위 금/은/동 색상 강조

### 📌 2026-05-22 — 한국 실시간 시세 네이버 폴링 API (`9d2a845`)
- `fetch_naver_realtime_price(krx_code)`: `polling.finance.naver.com/api/realtime/domestic/stock/{code}`
- 30초 메모리 캐시, 5초 타임아웃
- 한국 종목(.KS/.KQ)은 네이버 우선 (~1분 지연), 실패 시 yfinance fast_info 폴백 (15~20분 지연)
- `stock_data.realtime_source` 노출 (`naver` / `yfinance` / null)
- LIVE 뱃지 옆에 출처 라벨 ("네이버 ~1분" / "Yahoo 15~20분")

### 📌 2026-05-22 — 장중 실시간 가격 + LIVE 뱃지 (`5c6ddf8`)
- `yf.Ticker(t).fast_info.last_price` 로 실시간 시세 fetch
- `_is_market_open(ticker)`: 시장 개장 판별 (KST 9:00-15:30 / EST 9:30-16:00)
- `stock_data`에 `is_realtime` / `is_market_open` / `data_timestamp` 추가
- UI: 🔴 LIVE 뱃지 (맥동 빨간 점) / 🕐 장중 지연 / 🔒 장 마감 + 날짜
- ⚠️ 5/22 발견된 `fast_info.previous_close` 버그 → `3cf54ea`에서 수정

### 📌 2026-05-22 — 숫자 스테퍼 UX 개선 (`8ad2d6a`)
- `▲ / ▼` 작은 세로 화살표 → **`[−]` input `[+]`** 가로 레이아웃
- 버튼 크기 30×18 → **44×44** (터치 친화)
- 기호: ▲▼ → **− / +** (명확)
- 입력창 가운데 정렬, scale(0.95) → scale(0.88) (피드백 강화)
- 적용 범위: index.html 6곳 + trading.html 4곳 + CSS

### 📌 2026-05-20 저녁 — Railway 배포 트러블슈팅 (미해결, 내일 이어서)
**발생 순서**
1. 아침: Railway Major Outage 복구 확인 → 정상 동작 확인
2. 오후: 분석↔모의투자 통합 코드 작업 → 커밋 `68d0575` push → Railway 자동 재배포 트리거
3. 그러나 **"Trial maxed out"** 상태로 배포 실패 → HOBBY 플랜 $5 결제 완료
4. 결제 후에도 "Limited Access — Deploys have been paused temporarily" 메시지 지속
5. 빈 커밋 4번 push 시도 (`a6edb29`, `66bd357`, `d165ac9`, `f7c7f41`) → 모두 REMOVED 처리
6. ACTIVE는 여전히 옛 배포 (`fix: Service Worker /static/js/* 전체 network-first`, 23시간 전)

**원인 추정**
- Railway 결제 시스템과 deployment 시스템 간 동기화 지연
- 또는 짧은 시간에 빈 커밋 반복 push로 abuse detection 트리거 가능성
- Railway 내부 시스템 버그 가능성

**시도한 것**
- ✅ 빈 커밋 push로 강제 트리거 (효과 없음)
- ✅ Railway 대시보드에서 QUEUED 배포 Cancel
- ❌ Railway Discord 문의 (내일 아침 진행 예정)
- ❌ 서비스 Restart (시도 안 함)

**해결 방향 (내일)**
- Railway Discord/Help 문의가 가장 빠를 것
- 안 풀리면 Render.com 또는 Fly.io로 이전 (코드는 GitHub에 안전)

### 📌 2026-05-20 — 분석↔모의투자 통합 (Step 2 첫 항목)
**목적**: 분석 페이지에서 바로 모의 매수/매도 가능하게 → UX 큰 개선, DB 변경 없음

**변경 파일**
- `templates/index.html`:
  - 차트 아래 `tradeActions` 영역 재구성:
    - 신규 `#paperTradeActions` div: "💰 모의 매수" 버튼 (항상 노출, 로그인 시) + "💸 모의 매도" (보유 시) + "📊 모의투자 대시보드" 링크
    - 기존 `#tradeActions` 버튼들은 "📁 포트폴리오 추가매수/매도"로 라벨 정정 (이전엔 "모의 매수"라고 잘못 적혀 있었음)
  - 신규 모달 2개: `#paperBuyModal`, `#paperSellModal` (trading.html과 동일한 UX, ID만 분리)
- `static/js/main.js`:
  - `analyze()` 끝에 `window._lastStock = data.stock` 저장
  - `renderPaperTradeActions(stock)` 신규: 로그인 시 모의 매수 버튼 항상 노출, `/api/trading/dashboard`로 해당 티커 보유 확인 후 매도 버튼 조건부 노출
  - 매수: `openPaperBuyFromAnalysis`, `updatePaperBuySummary`, `submitPaperBuy`
  - 매도: `openPaperSellFromAnalysis`, `setPaperSellMax`, `updatePaperSellSummary`, `submitPaperSell`
  - 입력 검증: `_stepPaper(modalType, inputId, dir)` (KRW 100원/USD 1$ 단위)
  - 성공 시 `confirm()` → "/trading 으로 이동할까요?" 선택 가능
- `static/css/style.css`: `.trade-btn.link` 스타일 + `#paperTradeActions + #tradeActions` 여백
- `static/service-worker.js`: `CACHE_VERSION` `sa-v14` → **`sa-v15`** (JS/CSS/HTML 변경 반영)

**테스트 체크리스트** (Railway 복구 후)
- [ ] 비로그인 → 분석 시 모의 매수 버튼 안 보임
- [ ] 로그인 + 미보유 종목 분석 → 모의 매수만 보임
- [ ] 모의 매수 → 보유 후 같은 종목 다시 분석 → 매도 버튼도 보임
- [ ] USD 종목 (AAPL) + KRW 종목 (005930.KS) 각각 매수/매도
- [ ] 매수/매도 후 "/trading 이동" confirm 동작

### 📌 2026-05-20 — Railway Major Outage 대응 + HANDOFF 정비
- **차단 이슈**: Railway Edge Network 대규모 장애 (5/19 22:29 UTC 시작, 22:43 UTC 원인 파악)
- 상위 클라우드 제공자 장애 → Railway 대시보드 + 배포 앱 모두 다운
- 마지막 empty commit `337aded` push해둠 (복구 시 자동 재배포 트리거)
- 복구 확인: https://railway.statuspage.io/ → "Resolved"
- 이 HANDOFF.md 생성 (다음 세션 컨텍스트 절약용)

### 📌 2026-05-20 이전 — 모의투자 Step 1 구현 (1억원 초기자본)
**백엔드**
- `models.py`: `INITIAL_CAPITAL_KRW = 100_000_000`, User에 `cash_balance`/`initial_capital`, `Transaction` 모델 신규
- `app.py`: 마이그레이션 SQL + 5개 API (`/api/trading/*`) + 환율/시세 헬퍼

**프론트엔드**
- `templates/trading.html` 완전 재작성: 로그인 게이트, 대시보드(자산/현금/포지션/손익), 빠른매수, 보유종목, 거래내역, 매수/매도 모달
- `static/js/trading.js` (380+줄) 신규: `checkAuthAndLoad`, `loadDashboard`, `renderSummary/Positions/Transactions`, 모달, 자동완성, `_stepTradeNum`
- `static/css/style.css`: `.portfolio-summary`, `.ps-*`, `.tx-table`, `.trade-summary`, `.sell-max-btn` 등 + 768px 모바일

### 📌 그 이전 — 버그/개선 작업들
1. **프로필 이미지 거대화 버그** (`/trading`): `.user-avatar` → `.profile-img` + inline style 강제 (28x28)
2. **Service Worker 캐싱 문제**: `sa-v14`로 bump, `/static/js/*` 전체를 **network-first**로 변경 (이전엔 main.js만)
3. **EPS 차트**: 최근 5분기로 제한 (`sorted(..., reverse=True)[:5]`)
4. **포트폴리오 편집 모달**: 매입 평균가/수량 직접 수정
5. (이전) Plan D 매매 추천 (R:R 1:3, Stage 2), Trend Scanner v2 (35/40/25 가중치), DART/네이버 통합

---

## 6. 다음 할 일 (우선순위 순)

### ✅ 최근 완료 (2026-06-09~12 세션)
- [x] 보안 4종 (debug/toss 게이팅, import 가드, SECRET_KEY fail-fast, requests 고정)
- [x] **포지션 노트** (Transaction.note + 모달/카드/내역 UI)
- [x] **AI 매매 코치** (FIFO 통계 기반, Gemini)
- [x] **AI 포트폴리오 점검** (모의/실제, 비중·집중도·통화)
- [x] 보유종목 📊 분석 바로가기 (`?ticker=` 자동 분석)
- [x] **Gemini API 전환** — 전 AI 기능 `_ai_chat()` (Gemini→Groq)
- [x] README.md 전면 갱신

### ✅ 이전 완료 (2026-05-22 저녁 세션)
- [x] **자산 변화 차트** + KOSPI/S&P500 벤치마크 (4e0bf61)
- [x] 시가총액 None 포맷 오류 수정 (fdaa822)
- [x] **챌린지 25배지** + **랭킹 시스템** + **닉네임 프로필** (7ae81d7)
- [x] 포트폴리오 카드 수익/손실 색상 한눈에 — 분석 페이지 (ed3cf61)
- [x] SW 캐시 우회 ?v= 쿼리 패치 (994ac68)
- [x] 모의투자 페이지 포지션 카드도 색상 개선 (d69cd95)

### ✅ 이전 완료 (2026-05-22 낮 세션)
- [x] 분석↔모의투자 통합
- [x] 숫자 스테퍼 UX (`[−] input [+]`)
- [x] 장중 실시간 가격 + LIVE 뱃지 (yfinance + 네이버 폴링)
- [x] 섹터/테마 강도 랭킹 탭 + 구성종목 펼침
- [x] 미국 종목명 표시 + 한국 테마 스크래퍼 견고화
- [x] 모의투자 자산 새로고침 버튼
- [x] 월가 4팩터 펀더멘탈 스코어카드 (Q/V/G/M + 10개 지표)
- [x] 스코어카드 ⓘ 툴팁 (데스크톱 hover + 모바일 탭)
- [x] 한국 종목 보충 데이터 (공매도/외국인-기관 수급/DART 링크)
- [x] Groq AI 프롬프트 강화 + 한자 자동 변환
- [x] 전일 종가 계산 버그 수정

### 📋 Step 4 (고급 — 다음 후보)
- [ ] **랭킹 시즌제** (월간/시즌별 리셋 + 시즌 배지) — 다음 추천 1순위
- [ ] DART API 임원 매매 연동 (스코어카드 "DART 공시 보러가기 ↗" 대체) — DART 키 이미 있음
- [ ] 자동 손절 (매수 시 손절가 입력 → 도달 시 알림/자동 매도)
- [ ] 백테스트 (과거 데이터로 전략 검증)
- [x] ~~AI 코치~~ / ~~포지션 노트~~ — 완료 (2026-06-09~11)

### 📋 데이터 보강 (옵션)
- [ ] **DART API 키 등록** — 한국 임원 주식 변동 자동 fetch
  - 등록: https://opendart.fss.or.kr/ (무료)
  - 환경변수 `DART_API_KEY` 추가하면 됨
- [ ] **KRX 공식 공매도 API** — 더 정확한 실시간 공매도

---

## 7. ⚠️ 반드시 기억할 제약/관례

### 7.1 Service Worker 캐싱
- **JS/CSS 변경 시 `static/service-worker.js`의 `CACHE_VERSION` 올려야** 사용자에게 반영됨
- 현재: `sa-v35`
- HTML 의 정적 자산은 **`?v=NN` 쿼리 캐시 버스팅** 사용 (현재 v=35) —
  옛 SW 캐시 우회용. CSS/JS 큰 변경 시 SW 버전과 함께 v 도 올릴 것
- `/static/js/*`, `style.css`, `manifest.json` → **network-first** (실시간 반영)
- `/api/trends/status` → 캐싱 완전 제외
- 기타 정적자산 → cache-first
- HTML 네비게이션 → network-first (오프라인 시 캐시된 `/`)

### 7.2 DB 마이그레이션
- `models.py`에 컬럼 추가 = `app.py` `with app.app_context()`에 `ALTER TABLE ... ADD COLUMN IF NOT EXISTS ...` 라인 추가 **필수**
- Railway 재배포 시에만 적용되므로 push 후 확인

### 7.3 환율
- `_get_usd_krw_rate()` 10분 캐시 → 테스트 시 즉시 반영 안 됨
- KRW 종목은 환율 1.0으로 처리

### 7.4 수수료
- 모든 모의 거래에 **0.1%** 고정 적용 (실제 증권사와 다름)

### 7.5 git 커밋
- **사용자가 명시적으로 요청할 때만** 커밋
- Co-Authored-By 라인 포함
- 마지막 empty commit `337aded` = Railway 재배포 트리거용

### 7.6 코드 스타일
- 한국어 주석 OK, UI 텍스트는 한국어
- 이모지는 UI에만 (코드 주석/메시지엔 자제)
- Vanilla JS (프레임워크 없음) — main.js와 trading.js 모두

### 7.7 JSON NaN 처리
- yfinance/numpy NaN 값이 JSON 직렬화 깨뜨림 — `app.py`에 sanitizer 있음, 새 응답 추가 시 통과시킬 것

### 7.8 setInterval 네이밍
- 페이지마다 다른 변수명 사용 (충돌 방지) — main.js와 trading.js 중복 주의

### 7.9 AI 호출 (Gemini 우선 / Groq 폴백)
- **새 AI 기능은 반드시 `_ai_chat()` 사용** — Gemini 우선(`_gemini_chat`) → 실패 시 Groq 폴백
- `_gemini_chat()`: `thinkingBudget: 0` 필수 (Gemini 2.5는 기본 thinking이 출력 토큰 잠식),
  `_GEMINI_MODELS` 폴백 + 429 재시도 내장
- `_groq_chat()`: model fallback 체인 + 재시도 + 한자 자동 변환(`_strip_hanja`)
- 시스템 메시지에 "순수 한글로만, 한자(漢字) 절대 금지" 명시 필수
- 코치 출력은 `_COACH_FOREIGN_RE`로 비한글·비ASCII 추가 제거 (Llama 러시아어 토큰 대응)
- Gemini 무료 한도(flash 일 250회) 보호: 고빈도 신규 기능은 쿨다운/캐시 먼저 설계할 것

### 7.10 전일 종가 계산
- ⚠️ **`fast_info.previous_close` 신뢰 금지** — 가끔 이틀 전 종가 반환하는 버그
- 항상 `df.index[-1]`의 시장 타임존 기준 날짜로 `is_last_bar_today` 판별 후
  - 오늘 인트라데이 봉: `iloc[-2]`가 prev_close
  - 어제 종가 봉: `iloc[-1]`이 prev_close

### 7.11 스코어카드 도움말 시스템
- 새 지표 추가 시 `_SC_HELP[key]`에 설명 추가, `_helpIcon(key)`로 ⓘ 자동 생성
- 텍스트는 `\n`으로 줄바꿈 OK (HTML에서 `<br>`로 변환됨)
- 데스크톱 hover + 모바일 탭 둘 다 동작

### 7.12 한국 종목 보충 데이터
- `fetch_kr_supplements(krx_code)` 자동 호출 → `scorecard.metrics.kr_*` 주입
- 30분 캐시. force 무효화는 아직 없음 (필요 시 추가)

### 7.13 자산 스냅샷 (자산 변화 차트)
- `trading_dashboard()` 호출 시마다 KST 기준 오늘 자산 자동 upsert
- 하루 1회 (사용자가 들어와야 기록됨). 매일 자동 cron은 없음
- ⚠️ 종가 기준이 아니라 호출 시점의 평가금액 → 차트는 "참고용" 트렌드
- 정확한 일별 마감 종가가 필요하면 별도 daily cron 필요 (TODO)

### 7.14 배지 시스템
- `services/badges.py`의 `BADGES` 배열에서 추가/수정
- 각 배지는 `{key, name, icon, tier, category, desc, check(ctx)}` 형식
- ctx 키 추가 시 `_build_badge_context()`도 함께 수정 필수
- 새 배지는 다음 dashboard 호출에서 자동 평가/부여
- 기존 사용자에게 소급 적용됨 (이미 자격 충족 상태면 다음 접속 시 부여)

### 7.15 랭킹 노출 정책
- 닉네임 설정 + `is_public=True` 사용자만 노출 (옵트인)
- 다른 사용자의 `user_id`는 API 응답에서 제거 (프라이버시)
- 본인 행에만 `is_me: true` + `user_id` 포함

### 7.16 토스증권 API
- `toss_api.is_enabled()` 로 가드 → 키 없으면 모든 함수 무동작 (yfinance/네이버 폴백)
- `toss_api.is_eligible(ticker)` 로 지수(^)/환율(=X) 제외 — 벤치마크는 항상 yfinance
- 캔들은 일봉/분봉만 → 주/월봉은 일봉 리샘플. 응답이 `result.candles` 중첩 +
  `nextBefore` 페이지네이션. 일봉 날짜는 시장 오프셋 보존(한국 날짜 밀림 방지)
- 펀더멘털(PER/시총 등)은 토스 미제공 → `stock.info`는 yfinance 유지
- **IP 허용목록 필수** (live 키) — 콘솔에 IP 등록 안 하면 401(unidentified-client)
- IPv6로 나가면 등록 IP와 달라 401 → `HAS_IPV6=False`로 IPv4 강제 (적용됨)
- 새 가격/시세 소스 추가 시 `_get_price_df()` / 실시간 우선순위 체인에 통합

### 7.17 토스 계좌 import (실제 포트폴리오)
- 토스 Open API는 `client_credentials`만 지원 = **개발자 본인 계좌만** 접근 가능.
  사용자별 OAuth(authorization_code) **미지원** → 다른 사람 계좌 연동 불가
- `POST /api/portfolio/import-toss` = 소유자 본인 토스 계좌 → Holding 동기화(교체)
- 소유자 게이팅: `TOSS_OWNER_EMAIL`(콤마) **또는** `TOSS_OWNER_USER_IDS`(콤마).
  카카오 로그인은 이메일 미제공 → **반드시 user_id로 게이팅** (현재 `1,2`)
- 서버 import는 Railway IP가 토스에 등록돼 있어야 동작. 막히면 `scripts/toss_to_sql.py`
  로 로컬에서 SQL 생성 → DB 콘솔 붙여넣기 우회

### 7.18 토스 고정 IP 프록시 (재배포 IP 변동 해결)
- `TOSS_PROXY_URL` 설정 시 모든 토스 호출이 프록시 경유 (`toss_api._req`)
- 프록시 IP를 토스에 1회 등록 → 재배포해도 안 바뀜
- 설정 가이드: `TOSS_PROXY_SETUP.md` (Oracle 무료 VM + tinyproxy)
- 미설정 시 직접 연결 (현재 상태) → 재배포마다 `/api/debug/toss`로 IP 확인 후 재등록

### 7.19 페이지 구조 / 화면 관례 (2026-07-25)
- **홈(`/`) = 시황 대시보드, 분석 = `/stock/<ticker>`**. 같은 `index.html`을 쓰고
  JS `PAGE_TICKER`(URL 경로 파싱)로 모드 전환. 홈 요소 숨김은 `body.stock-mode` CSS
  (비동기 로드 후에도 유지되도록 클래스 방식 — 개별 hidden 토글 금지)
- **종목 이동은 `gotoStock(ticker)` 하나로 통일.** `analyze()` 앞단에 게이트가 있어
  홈에서 호출되면 자동으로 `/stock/`으로 이동 → 새 진입점(카드/리스트) 추가 시
  별도 처리 불필요, `analyze()`나 `gotoStock()`만 부르면 됨
- **분석 상세 탭 = 3개**: technical(지표+매수/매도구간) / fundamental / valuation.
  각각 `#technicalContainer` `#fundamentalContainer` `#valuationPanel` 토글.
  밸류에이션 탭은 DCF 산출 가능할 때만 노출(`#valuationTabBtn`)
- **카드 톤 통일**: 홈/분석 모든 섹션은 `max-width:1200px` + `.card`(bg2/border/radius).
  풀폭 그라데이션 히어로·풀폭 배경 섹션은 쓰지 않음
- **공유 클래스 토글 주의**: `.ah-period-btn`은 자산차트·보유종목·리뷰·대시보드가
  공유 → active 갱신 시 반드시 컨테이너 범위로 한정 (`.asset-history-card .ah-period-btn` 등).
  전역 `document.querySelectorAll('.ah-period-btn')`는 다른 토글 선택을 지움
- **미디어쿼리 정리**: 레이아웃 방향(`flex-direction`)을 바꿀 땐 같은 브레이크포인트의
  옛 `width:100%`/`flex` 규칙도 함께 제거할 것 (모바일 검색창 압착 사고 원인)

---

## 8. 외부 의존성 / 환경변수

### .env 필수 키
```
GEMINI_API_KEY=...         # AI 1순위 (코치/점검/기업분석/급등이유) — Railway에도 등록됨
GROQ_API_KEY=...           # AI 폴백 (Gemini 실패/한도 시)
GOOGLE_CLIENT_ID=...
GOOGLE_CLIENT_SECRET=...
KAKAO_CLIENT_ID=...
KAKAO_CLIENT_SECRET=...
DATABASE_URL=...           # Railway가 자동 주입 (로컬은 SQLite로 폴백)
FLASK_SECRET_KEY=...
TOSS_CLIENT_ID=...         # 토스증권 Open API (미설정 시 yfinance/네이버 폴백)
TOSS_CLIENT_SECRET=...     # ⚠️ live 키는 IP 허용목록 등록 필요 (콘솔)
TOSS_OWNER_USER_IDS=<OWNER_USER_IDS>    # 토스 계좌 import 권한 (<OWNER> kakao=1, google=2)
TOSS_OWNER_EMAIL=          # (대안) 이메일 게이팅, 콤마구분. 카카오는 이메일 없어 id 사용
TOSS_PROXY_URL=            # (선택) 고정 IP 프록시. 설정 시 토스에 프록시 IP 1회 등록
```
> ⚠️ 실제 키는 `.env`(gitignore)에만. `.env.example`엔 플레이스홀더만 (커밋되는 파일)
> Railway Variables에도 동일 키 등록되어 있음 (TOSS_CLIENT_*, TOSS_OWNER_USER_IDS)

### Python 패키지 (requirements.txt 주요)
- Flask 3.x, Flask-Login, Flask-SQLAlchemy, psycopg2-binary
- yfinance, pandas, numpy
- groq, deep-translator
- gunicorn

### 외부 API/소스
- **Groq**: AI 분석 (모델 fallback 체인 있음, 재시도 로직 포함)
- **yfinance**: 가격/펀더멘털 (history, info, quarterly_income_stmt, get_earnings_dates, earnings_history)
- **DART (오픈DART)**: 한국 분기 재무
- **네이버 금융**: mobile API + integration + wisereport 스크래핑
- **Google Translate** (deep_translator): 영문 → 한글, 타임아웃 보호
- **토스증권 Open API**: 시세/캔들/환율 (`services/toss_api.py`, OAuth2, IP 허용목록 필요)

---

## 9. 로컬 개발 실행

```powershell
# Windows PowerShell
cd C:\Users\<USER>\Documents\stock-analyzer
python app.py
# → http://localhost:5000
```

Service Worker가 옛 버전 캐시할 수 있으므로 새 JS/CSS 테스트는 **Ctrl+Shift+R** (하드 새로고침) 또는 DevTools > Application > Clear storage.

---

## 10. 미해결/주시 중

- [x] ~~Railway "Limited Access"~~ 해결됨 (2026-05-21)
- [x] ~~모의투자 일별 자산 스냅샷 DB 모델~~ 완료 (4e0bf61)
- [ ] **한국 테마 상세 페이지 스크래핑 일부 실패** 가능성 — 네이버가 페이지 구조 바꿀 때마다 `_fetch_kr_theme_constituents` 셀렉터 영향
  - 자동 폴백 로직 있음 (`code= 링크 가장 많은 테이블`) 이지만 0행 반환 시 Railway 로그 `[constituents KR] {no}: parsed 0 rows` 확인
- [ ] **yfinance fast_info 일부 필드 불안정** — `previous_close`는 폐기했지만 `last_price`도 가끔 None 반환
  - 폴백으로 히스토리 마지막 종가 사용 중
- [ ] **한국 종목 Piotroski F-Score / 내부자 데이터 부족** — yfinance 한계, DART API 키 등록하면 보강 가능
- [ ] AI 분석 응답 길이/품질 들쭉날쭉 (fallback 모델 차이)
- [ ] 트렌드 스캐너 풀스캔 시 응답 시간 (gthread 8개라 여유 있지만 모니터 필요)
- [ ] **자산 스냅샷이 종가 기준이 아님** — dashboard 호출 시점의 평가금액
  - 정확한 일별 종가 기록 위해 매일 16:00 KST + 17:00 EST cron 도입 검토
- [ ] **랭킹 캐싱 없음** — 사용자 늘면 `/api/leaderboard` 가 매 호출마다 모든 사용자 스냅샷 조회
  - 사용자 100명 초과 시 5분 캐시 도입
- [x] ~~토스 IP 재등록 (재배포마다)~~ — **해결됨** (Oracle VM 고정 IP 프록시, 2026-06-08)
- [x] ~~`/api/debug/toss` 노출~~ — 오너 게이팅 완료 (비오너 404, 2026-06-09)
- [ ] **Oracle VM IP가 Ephemeral** — 재부팅 시 IP 바뀌면 토스 콘솔 재등록 필요.
  Oracle 콘솔에서 Reserved IP로 전환 권장
- [ ] **Gemini 무료 한도 모니터링** — flash 일 250회. 사용자 늘면 코치/점검 쿨다운 상향 또는 유료 검토
- [ ] **토스 다른 계좌(연금/ISA) 미노출** — Open API가 개발자 키 연동 1계좌만 제공 (API 한계)

---

## 11. Git 상태 스냅샷 (2026-07-25)

```
main 브랜치 (origin/main과 동기화됨, 모두 정상 배포)

89fac4b ux: 밸류에이션 탭 편입 + 모바일 검색창 찌그러짐 수정                 ← HEAD
af0160a docs: HANDOFF.md 최신화 (2026-07-25 DCF/시황대시보드 세션)
60d76ad ux: 검색 영역을 시황 대시보드 카드 톤으로 통일
6f30be7 ux: 섹터 강도 탭 제거 + 섹터맵 구성종목 모달 + 탭 섹션 톤 통일
1bbad2d feat: 실전 섹터맵(핀비즈 스타일) + 대시보드 통합 토글 + 홈 재배치
571cd41 feat: 홈 시황 대시보드 + 분석 전용 페이지(/stock/<ticker>) 분리
5da2506 feat: DCF 역산 영업이익률 추가 — 산출 불가 화면 제거
5f001e2 feat: DCF 밸류에이션 카드 (financial-services 방법론 이식)
1f1e2ab docs: HANDOFF.md 최신화 (2026-06-12 세션)
b916a5a refactor: 신규 배지 10종 기존 카테고리로 분배 (스타일 제거)
8aeb12c feat: 분석 페이지 고점 대비 현재가(drawdown) 위젯
da8e7c0 feat: 재미 배지 10종 추가 (스타일 카테고리, 25→35개)
dcb475a feat: 랭킹 초기화 횟수 배지 + 빈 포트폴리오(1억) 제외
75f25c0 fix: 자산차트 토글이 보유종목/리뷰 토글 active까지 지우던 버그
e66a6be chore: 재배포 트리거 (Railway 장애 우회)
c9a24f1 feat: 모의투자 보유종목 토스 스타일 토글 (평가금/현재가 · 원/$)
882c207 feat: 분석 페이지 헤더 현재가 1초 실시간 갱신
94be6ed feat: 랭킹 수익률 실시간 평가 (본인 접속 무관 갱신)
616739a fix: 모의매매 체결가 서버 실시간가 강제 (조작 차단) + 분석 매수 메모칸
819af22 docs: README 전면 업데이트
9e31d80 feat: 기업분석·급등이유 AI를 Gemini 우선으로 전환
7bb0eab feat: AI 코치/포트폴리오 점검 Gemini 전환 (_gemini_chat + _ai_chat)
...     (2026-06-09~11: 보안4종 / 포지션노트 / AI코치 / 포트폴리오점검 / 분석버튼)
a9f5d08 docs: 프록시 셋업 문서 갱신
bfab441 fix: 랭킹 페이지 로그인 상태 미반영
232b5d2 feat: toss_to_sql 스크립트 UTF-8 파일 출력 + .sql gitignore
ba8705c feat: 토스 보유종목 → holdings INSERT SQL 생성 스크립트 (IP 우회용)
b774480 feat: 토스 import 다계좌 합산 + user_id 게이팅(카카오 이메일 미제공)
7864c55 fix: 토스 import - 복수 owner 이메일 허용 + IP 미등록 시 명확한 에러
65ddef9 docs: 토스 고정 IP 프록시 설정 가이드 (Oracle Cloud 무료 VM + tinyproxy)
b4008b7 feat: 토스 API 고정 IP 프록시 지원 (TOSS_PROXY_URL)
35e5f1c feat: 토스 계좌 보유종목 → 실제 포트폴리오 import
651080a fix: 랭킹에서 비현실적/손상 데이터 제외
1ed7bb2 feat: 포트폴리오(실제 보유) ↔ 모의투자 테이블 분리
b4ea46f fix: 토스 API 실동작 수정 — IPv4 강제 + 중첩 응답 파싱 + 날짜 보존
5484e02 feat: /api/debug/toss 진단 엔드포인트
968b694 docs: 토스 IP 허용목록 해결 + 운영 동작 확인 기록
1625299 feat: 토스증권 Open API 연동 — 시세/차트/환율 (yfinance 폴백)
c07aab7 docs: HANDOFF.md 최신화 — 2026-05-22 저녁 세션 6건 반영
d69cd95 ux: 모의투자 페이지의 포지션 카드도 수익/손실 색상 개선 적용
994ac68 fix: 옛 Service Worker 캐시 우회 — JS/CSS에 ?v=29 쿼리 추가
ed3cf61 ux: 포트폴리오 카드 수익/손실 한눈에 보이도록 개선
7ae81d7 feat: 챌린지(배지 25종) + 랭킹 시스템 + 닉네임 프로필
fdaa822 fix: 시가총액 None일 때 format 오류로 분석 실패하던 문제 수정
4e0bf61 feat: 자산 변화 차트 + KOSPI/S&P500 벤치마크 비교
5a9938f docs: HANDOFF.md 최신화 — 2026-05-22 세션 작업 14건 반영
3cf54ea fix: 전일 종가 계산 오류 (fast_info.previous_close 신뢰 안함)
5535259 feat: Groq AI 프롬프트 강화 + 한자 자동 변환/제거
7b61525 feat: 스코어카드 ⓘ 모바일에서도 탭하면 인라인 도움말 펼침
a49abc9 ux: 섹터 강도 새로고침 버튼 모바일에서 아이콘만 (원형 36x36)
6c126a0 ux: 섹터 강도 상위 5개만 기본 표시 (20 → 5)
4a9a837 feat: 한국 종목 보충 데이터 (네이버 공매도 + 외국인/기관 + DART)
3efd4e3 feat: 스코어카드 지표 설명 툴팁 + 한국 종목 데이터 한계 안내
c37ce96 feat: 월가 스타일 펀더멘탈 스코어카드 (Q/V/G/M 4팩터 + 10개 지표)
a687b9f fix: 미국 종목명 표시 + 한국 테마 스크래퍼 견고화 + 모의투자 새로고침
5193c4c feat: 섹터/테마 카드 펼치면 대표 종목 상승률 순으로 표시
b52dfcb feat: 섹터/테마 강도 랭킹 탭 추가 (모멘텀+거래량/breadth 점수)
9d2a845 feat: 한국 주식 실시간 시세를 네이버 폴링 API로 (~1분 지연)
5c6ddf8 feat: 장중 실시간 가격 + LIVE 뱃지 / 장 마감 시각 표시
8ad2d6a ux: 숫자 스테퍼 버튼을 [-] input [+] 가로 레이아웃으로 개선
685c7b9 chore: deploy latest - 분석페이지 모의투자 버튼 포함
... (이전 작업)
68d0575 feat: 분석↔모의투자 통합 - 분석 페이지에서 바로 모의 매수/매도
```

**Service Worker**: `sa-v53`
**HTML 캐시 버스팅 쿼리**: `?v=53`

**2026-06-05 토스 세션 신규/수정 파일**:
- `services/toss_api.py` — 시세/캔들/환율/계좌/보유종목 + OAuth2 + 프록시(`_req`) + 다계좌 합산
- `scripts/toss_to_sql.py` (NEW) — 토스 보유종목 → SQL 생성 (IP 우회)
- `TOSS_PROXY_SETUP.md` (NEW) — 고정 IP 프록시 가이드
- `models.py` — `PaperHolding` 모델 추가
- `app.py` — `_get_price_df`, 토스 시세/환율 통합, paper_holdings 마이그레이션,
  trading 라우트 PaperHolding 전환, `/api/portfolio/import-toss`, `/api/debug/toss`,
  랭킹 방어 가드, `_toss_symbol_to_ticker`
- `templates/index.html` — 포트폴리오 탭 "실제 보유" 안내 + 토스 불러오기 버튼
- `static/js/main.js` — `importTossPortfolio()`, 토스 실시간 라벨
- `.env.example` — TOSS_* 키들

**2026-05-22 저녁 세션 신규/수정 파일**:
- `models.py` — `AssetSnapshot`, `UserBadge` 모델 추가 + User.nickname/is_public
- `services/badges.py` (NEW) — 25개 배지 정의 + evaluate 엔진
- `app.py` — 마이그레이션 SQL, 스냅샷 헬퍼, 벤치마크 fetcher, 배지 ctx 빌더/부여 엔진,
  `/api/trading/history`, `/api/me/badges`, `/api/me/nickname`, `/api/leaderboard`,
  `/leaderboard` 라우트, 시가총액 None 안전 포맷
- `templates/leaderboard.html` (NEW)
- `templates/index.html`, `templates/trading.html` — 랭킹 nav 링크, ?v= 캐시 버스팅
- `templates/trading.html` — 자산 차트 카드 + LightweightCharts CDN + 닉네임 모달 +
  배지 섹션 + 새 배지 토스트
- `static/js/main.js` — 포트폴리오 카드 색상 로직 개편 (방향 우선)
- `static/js/trading.js` — 자산 차트, 배지 로딩/렌더링, 닉네임 모달, 포지션 카드 색상
- `static/js/leaderboard.js` (NEW)
- `static/css/style.css` — 자산 차트, 랭킹, 배지 그리드/토스트, 카드 방향 색상
