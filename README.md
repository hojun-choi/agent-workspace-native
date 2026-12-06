# agent-workspace-native

> **OpenCode 멀티 모델 에이전트 하네스(`AGENTS.md` + `implementation-workflow` 스킬)와 Tailscale 기반 셀프 호스팅 AI 개발 포털 구성**

`OpenCode` · `AGENTS.md` · `Agent Harness Skill` · `Codex OAuth` · `OpenAI API` · `DeepSeek` · `Gemini (AGY CLI)` · `Docker` · `Tailscale`

최근 실전 백엔드 프로젝트 개발에 직접 구성해 사용하고 있는 **에이전트 워크플로 하네스**와 **셀프 호스팅 개발 포털** 저장소입니다.  
이 저장소를 클론해 **OpenCode를 열면 루트의 `AGENTS.md`와 `.agents/skills/implementation-workflow/SKILL.md`가 자동으로 인식**되어, 승인 계획 기반 구현·체크포인트 검토·독립 3축 감사 워크플로를 바로 사용할 수 있습니다.

> **공개 범위 안내** — 개인 계정명, Tailscale IP, API 키, 인증 토큰, 로컬 런타임 데이터는 모두 제거했으며 환경 변수 템플릿(`.env.example`, `opencode.example.json`)과 정제된 포털·하네스 구성만 포함합니다.

---

## 1. 한눈에 보는 구조도

![agent-workspace-native 아키텍처 및 멀티 모델 에이전트 하네스 흐름](assets/diagrams/agent-workspace-architecture.png)

---

## 2. 핵심 구성과 기능

### ① OpenCode 자동 인식 에이전트 하네스 (`AGENTS.md` + `.agents/skills/`)

| 파일 | 역할 |
|---|---|
| [`AGENTS.md`](AGENTS.md) | 메인 에이전트를 오케스트레이터로 고정하고, 계획 승인 전 구현 금지 · 실패 시 원인 분석 후 오케스트레이터 판단 · `.env` 직접/간접 조회 금지 · `git push` 금지 · 보고 전 UTF-8 한글 검증 규칙 정의 |
| [`.agents/skills/implementation-workflow/SKILL.md`](.agents/skills/implementation-workflow/SKILL.md) | `조사 → 질문 → 계획 승인 → docs/plans/ 커밋 → 구현 → 체크포인트 검토 → 최종 3축 감사`까지 실행하는 표준 하네스 스킬 |
| [`opencode.example.json`](opencode.example.json) | **Codex OAuth · OpenAI API · DeepSeek · Gemini(AGY CLI 플러그인)**을 한 OpenCode 환경에 묶어 역할별로 위임하기 위한 설정 템플릿 |

#### 왜 멀티 모델 + 하네스 구조를 쓰는가
- **컨텍스트 보존**: 대량 코드 조사·구현·감사를 독립 서브에이전트에 위임해 메인 오케스트레이터의 컨텍스트 오염을 막습니다.
- **모델 역할 분리**: 조사·구현·문서 같은 고빈도 작업은 고속 모델(DeepSeek 등)에, 설계 검토와 읽기 전용 독립 감사는 상위 추론 모델(OpenAI API / Codex OAuth / Gemini via AGY CLI)에 배정합니다.
- **계획 문서 계약**: 컨텍스트가 압축되거나 세션이 재개되어도 기억이 아니라 승인된 `docs/plans/` 문서와 실제 diff·명령 결과를 기준으로 이어갑니다.
- **실패 통제**: 예상 밖 실패가 나면 구현자가 임의로 테스트·가드를 약화하거나 눈먼 패치를 반복하지 않고, 증거를 보존해 오케스트레이터 판단으로 되돌립니다.

---

### ② Tailscale 기반 셀프 호스팅 통합 포털 (`upgrade-portal/`)

외부 인터넷에 포트를 열지 않고 **Tailscale 네트워크(`100.x.x.x`)와 로컬호스트에서만** 4개 개발 도구를 한 브라우저 탭 포털(Muximux)로 묶어 사용합니다.

| 앱 | 역할 |
|---|---|
| **OpenCode** | 멀티 모델 코딩 에이전트 및 하네스 실행 환경 |
| **OpenClaw** | 개인 비서 에이전트 및 예약(Cron) 자동화 게이트웨이 |
| **VS Code (`code-server`)** | 웹 기반 코드 편집 환경 |
| **Knowledge (`WebObsidian`)** | Markdown 지식 저장소 뷰어·편집기 |

- **자격 증명 격리 (`upgrade-portal/portal/bridge.py`)**: Starlette/Uvicorn 리버스 프록시 브리지가 `/run/secrets`에서 내부 게이트웨이 토큰을 주입하며, 브라우저에는 백엔드 자격 증명을 노출하지 않습니다.
- **최소 권한 컨테이너 (`upgrade-portal/compose.yaml`)**: `read_only: true`, `cap_drop: [ALL]`, `no-new-privileges:true` 옵션과 non-root 실행을 적용했습니다.

---

## 3. 빠른 시작 (OpenCode에서 바로 사용하기)

### A. 에이전트 하네스만 바로 쓰기 (권장)

```bash
git clone https://github.com/hojun-choi/agent-workspace-native.git
cd agent-workspace-native

# OpenCode 실행 시 루트의 AGENTS.md와 .agents/skills/implementation-workflow/SKILL.md 자동 인식
opencode
```

다른 프로젝트에 그대로 옮겨 쓰려면 루트의 `AGENTS.md`와 `.agents/skills/implementation-workflow/` 폴더만 복사하면 됩니다.

### B. 멀티 모델 제공자 연결 (`opencode.example.json` 참고)
1. `opencode.example.json`을 참고해 `~/.config/opencode/opencode.json`에 사용할 제공자(Codex OAuth, OpenAI API, DeepSeek, Gemini via `opencode-antigravity-auth` / AGY CLI)를 등록합니다.
2. API 키는 저장소 파일에 직접 적지 않고 환경 변수(`OPENAI_API_KEY`, `DEEPSEEK_API_KEY`)나 OAuth 로그인으로 주입합니다.

### C. 통합 포털 띄우기 (선택 · Linux + Docker + Tailscale)

```bash
cd upgrade-portal
cp .env.example .env
# .env에 본인의 TAILSCALE_IP와 SECRETS_DIR 입력
mkdir -p secrets
# secrets/gateway-token, secrets/vault-password 생성 (chmod 600)
docker compose up -d --build
```

---

## 저장소 구조

```text
.
├── AGENTS.md                                       # 범용 오케스트레이터·위임·안전 작업 원칙
├── .agents/
│   └── skills/
│       └── implementation-workflow/
│           └── SKILL.md                            # 계획 승인 → 구현 → 체크포인트 → 3축 감사 스킬
├── opencode.example.json                           # 멀티 모델(Codex/OpenAI/DeepSeek/Gemini) 템플릿
├── assets/diagrams/
│   └── agent-workspace-architecture.png            # 아키텍처 & 하네스 흐름도
├── docs/
│   └── SOUL.md                                     # 개인 비서 에이전트 페르소나 문서
├── scripts/
│   └── ensure-compose.sh                           # Docker + Tailscale 준비 후 포털 자동 기동 스크립트
└── upgrade-portal/
    ├── compose.yaml                                # 최소 권한 리버스 프록시 + Muximux Compose
    ├── .env.example                                # 비밀값 없는 환경 변수 템플릿
    ├── agent-openclaw.service.example              # Docker 그룹 제외한 systemd 서비스 예시
    ├── muximux/config.yaml                         # OpenClaw·OpenCode·VS Code·Knowledge 탭 구성
    └── portal/
        ├── Dockerfile
        └── bridge.py                               # 자격 증명 격리 HTTP/WS 리버스 프록시 브리지
```
