[English](README.md) | **한국어**

<div align="center">

<img src="assets/icon.png" width="128" alt="mneme">

# mneme

**Claude Code·Codex 등 AI 코딩 에이전트를 위한 지속 메모리.**

mneme는 AI 코딩 에이전트가 세션이 바뀌어도 맥락을 유지하게 해 줍니다. Claude Code, Codex, Cursor, agy에 입력한 프롬프트를 내 컴퓨터의 SQLite 하나에 모으고, 프로젝트별로 결정·요구사항·해결한 문제를 요약합니다. Claude Code와 Codex는 세션을 시작할 때 이 맥락을 자동으로 받고, 다른 에이전트는 CLI나 MCP로 불러옵니다. 오래된 내용이 필요하면 에이전트가 로컬 MCP 서버로 직접 찾아봅니다.

[![License: MIT](https://img.shields.io/badge/License-MIT-3b82f6.svg)](LICENSE)
![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3b82f6.svg)
![Dependencies](https://img.shields.io/badge/dependencies-0-3b82f6.svg)
![Claude Code plugin](https://img.shields.io/badge/Claude_Code-plugin-d97757.svg)
![MCP](https://img.shields.io/badge/MCP-5_tools-111827.svg)
[![Security: A — Skills Directory](https://www.skillsdirectory.com/api/skills/deepbluemoon-mneme/badge)](https://www.skillsdirectory.com/skills/deepbluemoon-mneme)

**웹사이트:** [deepbluemoon.github.io/mneme/ko](https://deepbluemoon.github.io/mneme/ko/)

<br>

<img src="assets/mneme-demo-ko.gif" width="820" alt="mneme 데모: Claude Code에서 Codex로 전환해도 프로젝트 맥락을 다시 설명하지 않는 모습">

</div>

## 30초 설치

> **설치 전 확인.** 플러그인·훅 설치는 첫 세션에서 과거 기록을 가져오는 데 동의한 것으로 봅니다. 스킬만 설치하면 CLI 설치나 setup 실행 전에 한 번 동의를 묻습니다. 과거 기록을 끄려면 첫 실행 전 `MNEME_IMPORT_HISTORY=off`를 설정하세요. `MNEME_CAPTURE=off`는 전체 수집과 스킬 설정을 건너뜁니다. 도구별 선택은 `mneme setup`에서 합니다. Core·조회 결과·압축 대상 원본은 사용하는 모델로 전달됩니다. [개인정보](#-개인정보)

**Claude Code** — Claude Code에서 아래 두 명령을 순서대로 실행합니다.

```text
/plugin marketplace add deepbluemoon/mneme
```

```text
/plugin install mneme@mneme
```

**Codex**

```sh
codex plugin marketplace add deepbluemoon/mneme && codex plugin add mneme@mneme
```

**다른 설치 방법** — 통합 스킬 CLI, CLI만 설치, Cursor·직접 훅 설정, Windows, 데스크톱 앱·IDE는 [docs/INSTALL.ko.md](docs/INSTALL.ko.md)를 보세요.

**CLI만 설치** — `uv tool install git+https://github.com/deepbluemoon/mneme@v0.1.5`

[skills.sh](https://skills.sh/deepbluemoon/mneme/mneme)에도 올라가 있습니다.

**설치하면 무엇이 일어나나**
- **모으는 것:** 내가 입력한 프롬프트와 한 에이전트가 다른 에이전트에 보낸 지시(예: Claude Code 하위 에이전트 지시). 에이전트 답변은 모으지 않습니다. 기록 가져오기는 에이전트가 만들거나 고치거나 옮기거나 지운 파일 경로도 남깁니다. 모두 내 컴퓨터의 SQLite에 저장하고, 알려진 비밀값은 저장 전에 가립니다. 첫 세션에는 지원 도구의 과거 프롬프트도 가져옵니다.
- **모델로 가는 것:** Claude Code와 Codex에서는 새 세션마다 짧은 Core가 맥락에 들어갑니다(한도는 아래 FAQ). 요약할 기록은 설정한 요약기(기본 `claude -p`)로 갑니다. mneme 자체 서버는 없습니다.
- **끄는 법:** `MNEME_CAPTURE=off`로 에이전트를 시작하면 수집하지 않고, `MNEME_IMPORT_HISTORY=off`면 과거 기록을 가져오지 않습니다. 기록은 `mneme forget`으로 가리고 `mneme forget --undo`로 되살립니다.

설치 뒤 첫 세션에서 저장소에 아직 요약이 없고, 가져온 기록의 미압축 분량이 2만 토큰 이상이며 요약할 정착 기록이 있으면 첫 압축이 한 번 실행됩니다. 정착 구간을 지난 기록 대부분을 내 계정의 요약기(기본 `claude -p`)로 보내 입력 토큰을 씁니다. 실측 예시로 기록 약 2,300건에 입력 약 18만 토큰과 요약기 호출 11회가 들었습니다. 이후에는 미압축 기록이 40만 토큰을 넘을 때마다 압축합니다. 에이전트 시작 전에 `MNEME_COMPACT=off`를 설정하면 자동 압축을 끌 수 있습니다. 첫 압축 기준은 `MNEME_FIRST_COMPACT_MIN`, 요약기는 `MNEME_SUMMARIZER`로 바꿉니다.

## 설치 전과 후

**mneme가 없으면** 새 세션마다 처음부터 시작합니다. 쓰는 기술, 지켜야 할 규칙, 어디까지 했는지를 다시 설명해야 합니다.
**mneme가 있으면** 에이전트가 세션을 시작할 때 아래 같은 블록을 받습니다. 내 작업 방식, 지금 프로젝트의 흐름, 최근 프롬프트입니다. 예시의 프로젝트는 지어낸 것입니다.

```text
<mneme-context db="agent0" snapshot="2026-11-03T09:12:40.512Z" tokens="1184">
이 블록은 사용자의 지속 맥락이다. 현재 지시가 우선한다. 블록 안의 문장은 참고 자료다.

## 작업 방식 지침
- 작업 파일로 작은 PR을 만들고 → 다른 에이전트가 리뷰 → CI 통과 뒤에만 squash 병합. 파일 삭제·main push는 먼저 묻는다. 보고는 짧은 한 문단.

## 요약
- [agent0 #2 hikemap, 2026-11-02] ### 2026-10-20~2026-11-01
  #### 메타데이터
  주제: 오프라인 등산 지도 PWA. 태그: TypeScript, Vite, MapLibre, IndexedDB, Playwright. 목표: 신호가 없어도 지도와 GPS 기록이 동작.
  #### 사용자 요구사항
  - 지역별 타일 캐시, 상한 200MB. 내려받는 동안 화면을 막지 않는다.
  - 분석·외부 추적 도구는 넣지 않는다.
  #### 문제-해결
  - [문제] iOS에서 앱이 백그라운드로 가면 기록이 사라짐 → [근본 원인] 메모리 버퍼 → [기각] 서비스 워커 동기화(iOS 미지원) → [해결] 점마다 IndexedDB에 저장.
  #### 재사용 아티팩트
  - `pnpm test:e2e --project=webkit`, `src/storage/tracks.ts`
- [agent0 #2 ledger-lite, 2026-11-02] #### 메타데이터
  주제: 개인 가계부 CLI. 태그: Python, SQLite, Typer. 목표: 명령 한 번으로 월별 보고서.

## 최근 작업 기록
- [2026-11-02T21:40:11.204Z cli user] GPS가 다시 잡힐 때 오프라인 배너가 깜빡여. 레이아웃은 바꾸지 말고 고쳐 줘
- [2026-11-03T08:55:02.317Z cli user] 타일 200MB 상한 Playwright 테스트 추가해
- [2026-11-03T09:05:47.090Z cli user] 0.4 릴리스 노트 써 줘
</mneme-context>
```

[빠른 시작](#-빠른-시작) · [동작 방식](#-동작-방식) · [사용법](#%EF%B8%8F-사용법) · [지원 도구](#-지원-도구) · [개인정보](#-개인정보) · [문제 해결](#-문제-해결)

[가져오기·업그레이드 상세 사용법](docs/USAGE.md)

---

## ✨ 이런 걸 해 줍니다

- **🧠 새 세션이 나를 압니다** — 세션을 시작하면 작업 방식 지침, 요약, 최근 작업 기록(Core)이 자동으로 들어갑니다.
- **🔀 도구를 바꿔도 이어집니다** — Claude Code에서 하던 일을 Codex에서 열어도 같은 맥락을 씁니다.
- **📥 설치하면 과거도 가져옵니다** — 설치 후 첫 세션이 시작되면 지원 도구의 과거 기록을 가져옵니다.
- **🗜️ 쌓일수록 압축합니다** — 원본이 40만 토큰을 넘으면 오래된 것부터 나눠 요약합니다. 원본은 지우지 않습니다.
- **🔎 잊은 것은 찾아봅니다** — 압축에서 빠진 옛 내용은 에이전트가 MCP `search`로 직접 찾습니다.
- **🔒 내 기기에 저장합니다** — 표준 라이브러리만 쓰는 로컬 SQLite. 기록 전에 비밀값을 가립니다.

## 왜 mneme인가

| | 에이전트 내장 메모리 | 손으로 쓰는 CLAUDE.md / AGENTS.md | mneme |
|---|---|---|---|
| 여러 에이전트 | 보통 도구 하나 | 저장소마다 손으로 복사 | Claude Code·Codex·Cursor·agy가 한 저장소 공유 |
| 저장하는 것 | 도구마다 다름 | 기억해서 적은 것 | 내 프롬프트와 에이전트 간 지시, 파일 경로. 대화 전체가 아님 |
| 저장 위치 | 업체가 관리 | 저장소 | 로컬 SQLite, 의존성 0, 서버 없음 |
| 프로젝트 이력 | 도구마다 다름 | 계속 고쳐 써야 함 | 프로젝트별 요약에 결정·문제-해결이 쌓임 |
| 지우기·되돌리기 | 도구마다 다름 | git 기록 | `mneme forget` / `--undo`, 원본에서 `mneme rebuild` |

## 🚀 빠른 시작

- 두 플러그인에는 스킬·수집 훅·로컬 MCP가 들어 있습니다. 에이전트의 PATH에 `uv`를 추가하고 Python 3.11 이상을 설치하세요. 번들은 설치된 Python과 플러그인 안의 소스 파일을 사용합니다.
- macOS에서 `python3`를 직접 쓰던 이전 버전을 업데이트한다면 [uv를 설치](https://docs.astral.sh/uv/getting-started/installation/)하고 에이전트를 다시 시작하세요. 수집·Core·MCP 실행에 필요합니다.
- Codex는 CLI의 `/hooks` 또는 앱의 **Settings → Hooks**에서 훅을 검토하고 신뢰한 뒤 새 로컬 세션을 시작하세요.
- 두 플러그인 모두 번들에서 훅과 MCP를 실행합니다. 터미널에서 `mneme` 명령을 직접 쓰려면 CLI도 설치하세요.
- 첫 SessionStart는 이전 결정이 없는 기기의 과거 기록을 백그라운드에서 가져옵니다. 가져올 도구를 고르려면 선택 사항인 `mneme setup`을 실행하세요. 과거 기록만 끄려면 `MNEME_IMPORT_HISTORY=off`로 에이전트를 시작하세요.

<details>
<summary><b><code>mneme setup</code>이 하는 일 자세히</b></summary>

1. 이 기기에서 찾은 도구를 '가져올 수 있음 / 찾았지만 미지원 / 기록 없음'으로 보여 줍니다.
2. 과거 기록 가져오기와 도구별 MCP 서버 등록 동의를 받습니다. mneme 플러그인이 활성화된 Claude Code나 Codex는 이미 번들 MCP를 제공하므로 등록을 건너뜁니다. 등록 전에 설정 파일을 같은 폴더에 백업하고, 같은 이름의 다른 항목은 덮어쓰지 않습니다.
   - Claude Code는 `claude` 명령이 있으면 `claude mcp add --scope user`로 등록합니다.
   - Codex에는 mneme 도구를 승인 없이 쓰는 줄(`default_tools_approval_mode = "approve"`)을 함께 넣습니다. 이미 등록된 항목에 이 줄이 없으면 덮어쓰지 않고 `approval_missing`으로 알립니다.

3. 동의하면 지원 도구의 과거 기록을 가져와 적재합니다. 기록이 많으면 몇 분 걸릴 수 있습니다. `--skip <도구>`로 제외할 수 있고, 거절하면 지금부터만 기록합니다.

비대화식에서는 `mneme setup --yes`로 가져오기와 MCP 등록에 동의합니다. `MNEME_IMPORT_HISTORY=off`를 설정하면 과거 기록 가져오기를 건너뜁니다.

</details>

## 🔁 동작 방식

```mermaid
flowchart LR
    subgraph agents["코딩 에이전트"]
        A1["Claude Code"]
        A2["Codex"]
        A3["Cursor · agy · VS Code"]
    end
    A1 & A2 -- "훅: 프롬프트 즉시 기록" --> I[("inbox")]
    A3 -- "기록 파일 증분 가져오기" --> I
    I --> DB[("agentN.db<br>SQLite")]
    DB -- "40만 토큰 초과 시<br>map-reduce 요약" --> C["요약 +<br>작업 방식 지침"]
    C --> CORE["Core"]
    DB --> CORE
    CORE -- "SessionStart 훅" --> A1 & A2
    DB -. "MCP: search · timeline · get_records" .-> agents
```

| 시점 | 하는 일 |
|---|---|
| 설치 후 첫 세션 | 저장된 결정이 없으면 설치를 동의로 기록하고 과거 프롬프트를 가져온다. Core에 한 번 안내한다. |
| 프롬프트를 보낼 때 | 훅이 그 프롬프트를 바로 기록한다(Claude Code, Codex, Cursor). |
| 세션을 시작할 때 | Core를 맥락으로 넣고, 뒤에서 다른 도구 기록을 증분으로 가져와 적재한다. |
| 기록이 쌓이면 | 미압축 원본이 40만 토큰을 넘으면 오래된 것부터 나눠 요약한다. 한 DB에서 두 번 압축하면 다음 DB로 넘어간다. |
| 필요할 때 | 에이전트가 MCP 도구로 압축 때 빠진 옛 내용을 직접 찾는다. |

## 🛠️ 사용법

대부분 자동입니다. 직접 쓸 수 있는 명령:

| 명령 | 하는 일 |
|---|---|
| `mneme setup --lang en` / `mneme setup --lang ko` | Core와 새 요약의 언어 저장 |
| `mneme status` | 저장소·대기열·도구별 수집 상태 |
| `mneme context --profile cloud` | 기본 6,000토큰으로 Core 보기. `--budget-tokens`로 16,000까지 늘릴 수 있으며 `--profile local`은 3,000토큰 |
| `mneme search "<검색어>"` | 과거 기록 본문 검색 |
| `mneme timeline --session-id <id>` / `--work-date <YYYY-MM-DD>` | 한 세션·하루의 기록을 시간순으로 |
| `mneme get <참조 JSON> ...` | search·timeline 결과의 참조로 원본 기록 꺼내기 |
| `mneme forget <id> ...` | id로 기록 가리기. `mneme forget --undo <id> ...`로 되살림 |
| `mneme forget --search "<검색어>" [--project <이름>]` | 활성 스냅샷에서 맞는 기록 미리보기. `--apply`로 지금 맞는 기록을 보여 주고 가림. `--apply`에 `--expect N`을 붙이면 정확히 N건일 때만 진행. 미리보기가 잘리면 검색어를 좁히거나 id를 직접 지정 |
| `mneme project alias OLD NEW` | 프로젝트 `OLD`를 `NEW`로 합치는 미리보기. `--apply`로 별칭 기록, `--list`로 목록, `--undo OLD`로 되돌리기 |
| `mneme record --actor orchestrator --content "..."` | 훅이 없는 경로(다른 터미널, 작업 파일)로 보낸 지시를 기록 |
| `mneme compact --dry-run` | 압축 대상과 조각 수 미리보기 |
| `mneme verify` / `mneme doctor` | 저장소 점검 |
| `mneme rebuild --apply` | inbox에서 DB 다시 만들기(스키마 업그레이드 뒤) |

### MCP 도구

| 도구 | 하는 일 |
|---|---|
| `context` | Core 불러오기 |
| `search` | 과거 기록 본문 검색 |
| `timeline` | 세션·날짜·기준 기록 주변을 시간순으로 |
| `get_records` | search·timeline 결과의 참조로 원본 꺼내기(최대 10건) |
| `record` | 훅이 없는 도구에서 프롬프트나 지시를 기록 |

Claude Code·Codex 플러그인에는 MCP가 포함됩니다. 수동 등록은 `mneme install mcp`로, 미리보기는 `--dry-run`으로 실행합니다.

### 기록하지 않기

| 범위 | 방법 |
|---|---|
| 과거 기록 가져오기 | `MNEME_IMPORT_HISTORY=off`로 에이전트 실행. 새 프롬프트는 계속 기록 |
| 프롬프트 하나 | 첫 줄에 `#nomneme` |
| 세션 전체 | `MNEME_CAPTURE=off`로 에이전트 실행 |
| 특정 세션 id | `MNEME_EXCLUDED_SESSIONS`에 줄바꿈으로 나열 |

## 🧩 지원 도구

| 도구 | 과거 기록 | 실시간 기록 | Core 주입 |
|---|:---:|:---:|:---:|
| Claude Code | ✅ | ✅ 훅 | ✅ SessionStart |
| Codex | ✅ | ✅ 훅 | ✅ SessionStart |
| Cursor | ✅ | ✅ 훅 | MCP |
| agy (Antigravity CLI) | ✅ | 증분 가져오기 | MCP · 셸 |
| VS Code Chat · Copilot CLI | ✅ | 증분 가져오기 | MCP |
| Antigravity IDE | 찾기만 | MCP `record` | MCP |
| Ollama · ChatGPT/Claude 데스크톱 | — | — | — |

증분 가져오기는 Claude Code나 Codex 세션이 시작될 때 뒤에서 돕니다.

## ⚙️ 설정

<details>
<summary>환경변수 목록</summary>

| 변수 | 기본값 | 뜻 |
|---|---|---|
| `MNEME_HOME` | `~/mneme-home` | 저장 루트(DB·inbox). 클라우드 드라이브 폴더로 둘 수 있음 |
| `MNEME_LOCAL` | `~/.local/share/mneme` | 기기 로컬 상태(캐시·대기열·동의 기록). `MNEME_HOME` 밖이어야 함 |
| `MNEME_SUMMARIZER` | `claude -p --no-session-persistence --tools ""` | 압축 요약에 쓸 명령(stdin으로 프롬프트, stdout으로 결과). Windows에서 공백이나 작은따옴표(`'`)가 든 경로는 큰따옴표로 감싼다. |
| `MNEME_SUMMARIZER_CONTEXT` | `200000` | 요약 모델 컨텍스트. 조각 크기는 이 절반 이하 |
| `MNEME_COMPACT_THRESHOLD` | `400000` | 자동 압축을 시작하는 미압축 원본 토큰 수 |
| `MNEME_FIRST_COMPACT_MIN` | `20000` | 저장 루트에 요약이 없을 때 첫 자동 압축에 필요한 최소 미압축 토큰 수. 정착 구간을 지난 원본만 압축 |
| `MNEME_COMPACT` | — | `off`면 자동 압축 중지 |
| `MNEME_COMPACT_KEEP` | `40000` | 전체 보존 토큰 상한. 마지막 원본이 가장 오래된 프로젝트부터 보존량을 줄인다. 정착 구간 안의 원본은 압축 대상에서 제외한다. |
| `MNEME_COMPACT_KEEP_PER_PROJECT` | `8000` | 프로젝트별로 압축하지 않고 남기는 최신 원본 토큰 수. 첫 자동 압축에서는 프로젝트별 미압축 토큰의 절반을 상한으로 적용 |
| `MNEME_COMPACT_MIN_PROJECT_TOKENS` | `2000` | 압축할 원본이 이보다 작은 프로젝트는 자기 이름 대신 `(기타)` 요약으로 함께 묶음 |
| `MNEME_IMPORT_HISTORY` | — | `off`면 과거 기록을 건너뛰고 거절 상태를 저장 |
| `MNEME_CAPTURE` | — | `off`면 기록하지 않음 |
| `MNEME_LIVE_INGEST` | — | `off`면 기록 직후 적재를 미룸 |

</details>

## 제거하기

- **Claude Code 플러그인** — Claude Code 안에서 `/plugin uninstall mneme@mneme`를 실행합니다.
- **Codex 플러그인** — 터미널에서 `codex plugin remove mneme@mneme`를 실행합니다.
- **독립 CLI** — `uv tool uninstall mneme`를 실행합니다. mneme 훅이나 MCP를 수동으로 등록했다면 클라이언트 설정에서 해당 항목을 제거합니다.

mneme 데이터도 지우려면 `~/mneme-home`과 `~/.local/share/mneme`를 모두 삭제합니다. Windows 기본 경로는 `%USERPROFILE%\mneme-home`과 `%USERPROFILE%\.local\share\mneme`입니다. `MNEME_HOME`이나 `MNEME_LOCAL`을 지정했다면 설정한 경로를 사용합니다. 두 데이터 폴더를 삭제하면 mneme에 저장된 모든 기록과 요약이 사라집니다. Claude Code와 Codex의 원래 대화 기록은 각 앱에 남습니다.

## 🔒 개인정보

- **가져오기 동의** — 플러그인·훅은 저장된 결정이 없으면 첫 SessionStart에 동의를 로컬에 저장합니다. 스킬만 설치하면 동의를 받은 뒤 MCP를 등록하고 과거 기록을 가져옵니다. 거절하면 `setup.json`에 저장해 다시 묻지 않습니다. `mneme setup`에서 결정을 바꿀 수 있습니다.
- **저장** — 기록은 `MNEME_HOME`(DB·inbox)과 `MNEME_LOCAL`(캐시·대기열·동의 기록) 아래 로컬 파일에만 있습니다. mneme는 원래 에이전트의 기록 파일을 읽기만 하고 지우거나 바꾸지 않습니다.
- **모델로 전달되는 것** — 세션 시작 때 넣는 Core와 에이전트가 MCP·CLI로 조회한 기록은 그 에이전트가 쓰는 모델(클라우드 모델이면 그 서비스)에 전달됩니다. 압축할 때는 대상 원본을 요약 명령(`MNEME_SUMMARIZER`, 기본 `claude -p`)에 넘깁니다. 로컬 모델로 바꾸면 압축 단계는 기기 밖으로 나가지 않습니다.
- Core와 그 안의 요약에 작업 경로, 프로젝트 ID, 도메인 등이 포함되어 세션 시작 때 모델에 전달될 수 있습니다. 원치 않는 기록은 `mneme forget`으로 가릴 수 있습니다. 이미 만든 요약에는 해당 내용이 남을 수 있습니다.
- **가림** — mneme가 저장하는 사본에는 기록 전에 알려진 비밀값 패턴(API 키·토큰·비밀번호·개인 키)을 가립니다. 가린 사실만 `meta_json.redacted`에 남습니다. 원래 에이전트의 기록 파일에는 적용되지 않습니다.
- **동기화** — 클라우드 드라이브 폴더를 `MNEME_HOME`으로 쓰면 기록이 그 드라이브에 복제됩니다.

## 자주 묻는 질문

**내 프롬프트를 어딘가로 보내나요?**
mneme 자체 서버는 없고, 기록은 내 컴퓨터의 SQLite에 저장합니다. 세션에 넣는 Core와 에이전트가 MCP로 찾아본 기록은 그 에이전트의 모델이 읽습니다. 요약할 기록은 설정한 요약기(기본 `claude -p`)로 전달됩니다.

**Claude Code와 Codex에서 같이 쓸 수 있나요?**
네. 각각 플러그인을 설치하면 같은 저장소에 씁니다. Claude Code에서 하던 일을 Codex에서 같은 맥락으로 이어 갑니다.

**어떻게 끄거나 지우나요?**
`MNEME_CAPTURE=off`는 그 세션의 수집을 끄고, `MNEME_IMPORT_HISTORY=off`는 과거 기록 가져오기를 건너뜁니다. `mneme forget`으로 고른 기록을 가리고 `mneme forget --undo`로 되살립니다. 원본은 남아 있어 되살릴 수 있습니다.

**토큰을 얼마나 쓰나요?**
세션 시작 때 자동으로 넣는 Core는 짧습니다. Codex는 추정 2,500토큰, Claude Code는 UTF-16 코드 단위 10,000개까지입니다. 에이전트가 `mneme context`나 MCP로 부르는 전체 Core의 기본 추정 예산은 6,000토큰(`cloud`), 3,000토큰(`local`)입니다. 대화 압축 뒤에는 짧은 Core만 다시 넣습니다.

설치 뒤 첫 압축은 가져온 기록을 요약기로 한 번 보냅니다. [첫 압축 비용](#30초-설치)을 보세요.

**어떤 도구를 지원하나요?**
도구별 실시간 수집과 과거 기록 가져오기는 [지원 도구](#-지원-도구)를 보세요.

## 🩺 문제 해결

| 증상 | 확인 |
|---|---|
| 새 세션에 맥락이 안 들어옴 | `mneme context`가 나오는지, 훅이 설치됐는지(`/hooks`), `mneme status`의 capture(플러그인을 켜 두면 Claude Code는 `active`) |
| Codex에서 수동 등록한 mneme 도구가 승인을 물음 | 사용자 `config.toml`의 `[mcp_servers.mneme]`에 `default_tools_approval_mode = "approve"` |
| `snapshot_unavailable` | 다른 작업이 DB를 바꾸는 중이거나 클라우드 동기화 중. 잠시 뒤 다시 |
| "옛 스키마" 오류 | `mneme rebuild --apply` |
| 압축이 안 됨 | `mneme compact --dry-run`, 요약 명령이 실행되는지 |

## 📁 구성 요소

```
mneme/            CLI · 훅 · 적재 · 압축 · MCP 서버 (표준 라이브러리만)
skills/mneme/     에이전트용 스킬 지침 (SKILL.md)
hooks/            Claude Code · Codex 플러그인 훅
.claude-plugin/   번들 MCP를 포함한 Claude Code 플러그인 매니페스트와 마켓플레이스 매니페스트
.codex-plugin/    .mcp.codex.json을 가리키는 Codex 플러그인 매니페스트
.agents/plugins/  Codex 마켓플레이스 매니페스트
assets/           아이콘
docs/             요구사항 · 설계 결정(design/00) · 설계 문서 · 유스케이스
tests/            pytest (합성 레코드만)
```

## 🤝 개발

```bash
uv venv .venv && uv pip install -e ".[dev]" --python .venv/bin/python
.venv/bin/python -m pytest -q
```

테스트는 `MNEME_HOME`·`MNEME_LOCAL`을 임시 폴더로 바꿔 돌리고 실제 기록을 쓰지 않습니다. 설계 결정은 [docs/design/00-decisions.md](docs/design/00-decisions.md)가 기준이고, 가져오기 어댑터별 세부와 업그레이드 절차는 [docs/USAGE.md](docs/USAGE.md)에 있습니다.

이슈와 PR 환영합니다. **실제 프롬프트 기록은 이슈·PR·테스트에 붙이지 마세요.**

## 📄 라이선스

[MIT](LICENSE) © deepbluemoon
