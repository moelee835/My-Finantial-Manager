# 사용자 할 일 체크리스트

코드 작업은 끝났습니다. 아래는 직접 하셔야 하는 일만 모은 목록입니다. 위에서부터 순서대로 진행하세요.

## 1. 계정 / 키 발급
- [ ] **Claude API 키** 발급: https://platform.claude.com → API Keys
- [ ] **키움증권 계좌 개설** (비대면)
- [ ] **키움 REST API 신청**: https://openapi.kiwoom.com
  - [ ] 앱키 / 시크릿키 발급 (처음엔 **모의투자**용)
  - [ ] 봇을 실행할 PC의 **공인 IP 등록** (등록하지 않은 IP에서는 호출이 거부됩니다)
- [ ] **Discord 봇 만들기**: https://discord.com/developers/applications
  - [ ] Bot 메뉴에서 **Message Content Intent** 켜기
  - [ ] 봇 토큰 복사
  - [ ] OAuth2 URL로 내 서버에 봇 초대
  - [ ] 전용 채널 만들기
  - [ ] 내 사용자 ID와 채널 ID 복사 (Discord 설정 → 고급 → 개발자 모드를 켜면 우클릭 메뉴에 "ID 복사"가 생깁니다)

## 2. 설치 (봇을 돌릴 PC에서)
- [ ] Python 3.10 이상 설치: https://www.python.org/downloads/ (Windows는 설치할 때 **Add to PATH** 체크)
- [ ] Git 설치: https://git-scm.com
- [ ] 저장소 내려받기
```bash
git clone https://github.com/moelee835/My-Finantial-Manager.git
cd My-Finantial-Manager
git checkout ccr-8bfe6a53-i2n4vy
```
- [ ] 설치 스크립트 실행. 가상환경, 패키지, 설정 파일 사본, **자동 시작 등록**을 한 번에 처리합니다.
  - Windows (PowerShell): `powershell -ExecutionPolicy Bypass -File scripts\install_windows.ps1`
  - macOS / Linux: `bash scripts/install_unix.sh`
- [ ] **PC 절전 끄기** (Windows: 설정 → 시스템 → 전원 → 절전 모드 "안 함"). 절전 중에는 정기 점검과 승인 버튼이 동작하지 않습니다.

## 3. `.env` 채우기
- [ ] `ANTHROPIC_API_KEY`
- [ ] `KIWOOM_APP_KEY`, `KIWOOM_SECRET_KEY`
- [ ] `DISCORD_BOT_TOKEN`, `DISCORD_CHANNEL_ID`, `DISCORD_ALLOWED_USER_IDS`

## 4. `config/portfolio.yaml` 채우기
- [ ] **삼성증권** 실제 예수금(`cash`)과 보유 종목(`holdings`: 종목코드, 수량, 매입단가)
- [ ] 키움 계좌는 `env: mock` 그대로 두기
- [ ] **예금 / 펀드 / 채권** 등 증권 계좌 밖 자산(`manual_assets`)
- [ ] **목표 비중**(`targets`): 전체 자산 대비 비율이며, 합계가 100% 이하여야 합니다
- [ ] **위험 한도**(`risk`): 1회 한도, 일일 한도, 한 종목 최대 비중. 처음엔 작게 시작하세요
- [ ] `prices:` 항목은 키움을 연결하면 지워도 됩니다

## 5. 점검 후 시작
- [ ] `fin-agent doctor` 실행 (Windows: `.venv\Scripts\fin-agent doctor`)
  - [ ] [!!] 항목이 없어질 때까지 고치기
  - [ ] 출력된 **공인 IP를 키움 포털에 등록** (집 인터넷은 IP가 바뀔 수 있으니, 키움 오류가 나면 다시 실행해서 확인)
- [ ] 봇 시작
  - Windows: `Start-ScheduledTask FinAgentBot` (이후 로그인할 때마다 자동 시작, 로그는 `data\bot.log`)
  - macOS / Linux: 설치 스크립트가 마지막에 알려준 시작 명령

## 6. 모의투자로 검증
- [ ] `fin-agent status`: 잔고와 비중이 맞게 나오는지 확인
- [ ] `fin-agent plan`: 주문안이 상식적인지 확인
- [ ] 5단계에서 시작한 봇으로 Discord에서 아래 항목 확인 (`fin-agent-discord`를 따로 또 실행하지 마세요. 봇이 두 개 뜹니다)
  - [ ] 채널에 `!status` 입력
  - [ ] 장중에 "키움에서 KODEX 200 1주 사줘" → 모의 체결 확인
  - [ ] 한도를 넘는 주문 → 승인 버튼이 뜨는지 확인
  - [ ] 삼성증권 주문 지시 → [체결 완료 입력]을 눌러 잔고에 반영되는지 확인
  - [ ] `!halt`, `!resume` 동작 확인
- [ ] 키움 잔고나 주문 오류가 나면 오류 메시지를 알려주세요. API 필드명이 실제와 다를 수 있어 바로 고쳐드립니다.

## 7. 실전 전환 (모의투자가 문제없을 때만)
- [ ] 키움 포털에서 **실전투자** 앱키 발급 → `.env` 교체
- [ ] `config/portfolio.yaml`의 키움 계좌를 `env: real`로 변경
- [ ] 위험 한도를 작은 금액으로 시작한 뒤 점차 조정

## 계속 하실 일 (운영)
- [ ] 삼성증권 주문 지시가 오면 mPOP에서 직접 주문한 뒤 체결가 입력
- [ ] 예금·펀드 평가액이 바뀌면 봇에게 알려주기 (예: "정기예금 3,500만원으로 바꿔줘")
- [ ] 삼성증권 잔고가 어긋나면 CSV로 일괄 갱신 (`!import samsung` + 파일 첨부)
  - 필요한 열: `종목코드, 종목명, 보유수량, 매입단가`
- [ ] 봇을 돌리는 PC가 계속 켜져 있어야 정기 점검(평일 09:20)이 동작합니다
- [ ] 코드 업데이트 받기: `git pull` → 봇 재시작 (Windows: `Stop-ScheduledTask FinAgentBot; Start-ScheduledTask FinAgentBot`)
