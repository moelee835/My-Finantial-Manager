# My Financial Manager — AI 자산관리 에이전트

Discord에서 대화하면 Claude 기반 에이전트(로컬 Claude Code 사용)가 할 일 세 가지를 처리합니다.

- 주식 보유 현황 파악
- 전체 자산(증권 계좌 + 예금·펀드) 대비 목표 비중 유지
- 매매 처리

계좌 구성은 다음과 같습니다.

| 계좌 | 방식 | 설명 |
|---|---|---|
| **삼성증권** | 수동 (`broker: manual`) | 개인용 매매 API가 없습니다. 에이전트가 **주문 지시**를 만들면 mPOP 앱에서 직접 주문하고, 체결가를 봇에 입력합니다. |
| **키움증권** | 자동 (`broker: kiwoom`) | [키움 REST API](https://openapi.kiwoom.com)로 주문합니다. **한도 이내면 자동 실행**, 초과하면 Discord 승인 버튼으로 확인을 받습니다. |
| 예금·펀드 등 | 수동 자산 | 평가액을 직접 입력합니다. 비중 계산에 포함됩니다. |

## 구조

```
Discord / CLI ──▶ PortfolioAgent (Claude Code, tool use)
                     │ tools: get_portfolio, plan_rebalance, place_order, record_manual_fill …
                     ▼
               PortfolioService ──▶ RiskGuard (코드로 강제되는 한도)
                     │                 └─ AUTO / APPROVAL / REJECT
                     ├─ KiwoomBroker (REST)   ← 자동 계좌
                     ├─ ManualBroker (JSON)   ← 삼성증권
                     ├─ PaperBroker (JSON)    ← 키 없이 시험용
                     ├─ ManualAssets          ← 예금/펀드
                     └─ Ledger (SQLite)       ← 모든 주문·승인·체결 기록
```

**안전장치는 AI가 아니라 코드에 있습니다** (`src/fin_agent/risk.py`).

- **거부 (REJECT):** 아래 중 하나에 해당하면 주문하지 않습니다.
  - 목표에 없는 종목 매수
  - 매도 가능 수량 초과
  - 매수 후 한 종목 비중 한도 초과
  - 지정가가 현재가에서 크게 벗어남
  - 장 시간 외 주문
  - 거래 중지(`!halt`) 상태
- **승인 필요 (APPROVAL):** 1회 한도, 일일 합계 한도, 일일 주문 횟수 중 하나라도 넘으면 사람의 승인을 받습니다.
  - 승인할 때 가격·잔고 기준의 거부 규칙을 다시 검사합니다.
  - 승인 요청은 30분이 지나면 만료됩니다.
- **AI가 할 수 없는 일:** 주문 승인, 거래 중지 해제, 목표 비중이나 한도 변경. 이 도구는 아예 제공하지 않습니다.

## 설치

```bash
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env                                   # 키 입력
cp config/portfolio.example.yaml config/portfolio.yaml # 계좌·목표 비중·한도 입력
```

### 1) Claude Code (API 키 불필요)
- 에이전트는 봇 PC에 설치·로그인된 **Claude Code**를 [Claude Agent SDK](https://docs.claude.com/en/api/agent-sdk/overview)로 불러 씁니다. API 키를 발급받지 않고, 사용량은 로그인한 Claude 구독에서 차감됩니다.
- 터미널에서 `claude auth login`으로 한 번 로그인해 두면 됩니다. `fin-agent doctor`가 로그인 상태를 확인합니다.
- Claude Code의 기본 도구(셸, 파일, 웹)는 모두 끄고 이 저장소의 자산관리 도구만 허용합니다. 사용자 설정(CLAUDE.md, 훅, MCP 서버)도 읽지 않습니다.
- 기본 모델은 `claude-opus-5-5`이며 `.env`의 `CLAUDE_MODEL`로 바꿉니다. 비우면 Claude Code 기본 모델을 씁니다.

### 2) 키움 REST API
1. 키움증권 계좌를 비대면으로 개설합니다.
2. [openapi.kiwoom.com](https://openapi.kiwoom.com)에서 서비스를 신청하고 **앱키·시크릿키**를 발급받습니다.
3. 봇을 실행할 PC나 서버의 **공인 IP를 포털에 등록**합니다. 등록하지 않은 IP에서 보낸 요청은 거부됩니다.
4. 처음에는 `env: mock`(모의투자)으로 충분히 검증한 뒤 `env: real`로 바꾸세요.

> 이 저장소의 키움 필드명(kt00018/kt00001/ka10001/kt10000·kt10001)은 공개 자료를 바탕으로 작성했습니다. 실제 키로 연결하기 전에 키움 포털의 최신 API 문서와 비교해 확인하세요.

키 없이 자동매매 흐름만 시험하려면 키움 계좌를 `broker: paper`로 바꾸세요. 주문이 `prices:`의 가격으로 즉시 가상 체결됩니다.

### 3) Discord 봇
1. [Discord Developer Portal](https://discord.com/developers/applications)에서 봇을 만들고 **Message Content Intent**를 켭니다.
2. 봇을 서버에 초대한 뒤 아래 값을 `.env`에 넣습니다.
   - `DISCORD_BOT_TOKEN`
   - `DISCORD_CHANNEL_ID`: 전용 채널 권장
   - `DISCORD_ALLOWED_USER_IDS`: 본인 사용자 ID
3. 허용된 사용자만 대화하고 버튼을 누를 수 있습니다.

```bash
fin-agent-discord
```

## 사용법

**대화 (Discord 채널에 그냥 입력)**
- "지금 자산 현황이랑 목표 대비 비중 보여줘"
- "리밸런싱 주문안 만들어줘" → 확인 후 "실행해줘"
- "키움에서 KODEX 200 10주 사줘"
- "삼성전자 20주 71,500원에 팔았어" → 수동 주문 지시 체결로 기록
- "정기예금 3,500만원으로 바꿔줘", "삼성증권 예수금 250만원이야"

**명령 (AI를 거치지 않는 즉시 실행)**

| 명령 | 설명 |
|---|---|
| `!status` | 자산 현황 / 비중 |
| `!plan` | 리밸런싱 주문안 (실행 안 함) |
| `!pending` | 승인 대기·수동 주문 대기 목록 (버튼 다시 표시) |
| `!orders [n]` | 최근 주문 기록 |
| `!approve <id>` / `!reject <id>` | 승인 / 거절 (버튼 대신) |
| `!fill <id> <체결가> [수량]` | 삼성증권 수동 주문 체결 기록 |
| `!import samsung` + CSV 첨부 | 삼성증권 잔고 일괄 갱신 |
| `!halt` / `!resume` | 전자 주문 즉시 중지 / 재개 |
| `!reset` | AI 대화 초기화 |

**정기 점검**
- 평일 `DAILY_CHECK_TIME`(기본 09:20 KST)에 자동으로 현황을 점검하고 리밸런싱 주문을 제출합니다.
- 키움 주문은 한도 검사를 거쳐 실행되고, 삼성증권 주문은 수동 지시로 등록됩니다.
- 보고만 받으려면 `rebalance.daily_check_executes: false`로 설정하세요.

**삼성증권 잔고 CSV**
- 필요한 열: `종목코드, 종목명, 보유수량, 매입단가`. `A005930`처럼 앞에 붙는 접두어와 천 단위 쉼표는 자동으로 처리합니다.
- mPOP이나 HTS에서 내보낸 파일의 열 이름이 다르면 위 이름으로 바꿔서 올리세요.
- 인코딩은 UTF-8과 CP949 모두 읽습니다.

**CLI**

```bash
fin-agent status | plan | orders | chat
fin-agent approve <id> | reject <id> | fill <id> <price> [qty]
fin-agent import samsung holdings.csv
```

## 리밸런싱 규칙 (`config/portfolio.yaml`)
- **비중 기준:** `targets`의 비중은 **전체 자산 대비** 비율입니다. 목표에 없는 보유 종목은 보고만 하고 건드리지 않습니다.
- **매매 조건:** 목표에서 `band`(기본 ±2%p) 넘게 벗어나고, 매매 금액이 `min_trade_amount` 이상일 때만 매매합니다.
- **순서와 배정:** 매도를 먼저 계획합니다. 매도·매수 모두 `preferred_account`(키움)에 먼저 배정하고, 부족한 만큼 삼성증권 수동 지시로 넘깁니다.
- **현금 여유:** 각 계좌에 `cash_buffer`만큼 현금을 남깁니다.
- **수동 자산:** 예금·펀드는 직접 매매할 수 없어 자산군 비중 보고에만 반영됩니다.

## 개발

```bash
pytest -q
```

`data/`(상태·주문 기록)와 `.env`, `config/portfolio.yaml`은 git에 올라가지 않습니다.

> ⚠️ 이 소프트웨어는 투자 자문이 아니며, 실제 주문으로 인한 손익은 사용자 책임입니다. 모의투자로 충분히 검증한 뒤 작은 한도로 시작하세요.
