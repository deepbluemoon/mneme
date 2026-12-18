[English](README.md) | **한국어**

<div align="center">

<img src="assets/icon.png" width="128" alt="mneme">

# mneme

**여러 코딩 에이전트를 오가도, 나를 기억하는 맥락은 하나로.**

Claude Code · Codex · Cursor · agy에 입력한 프롬프트를 로컬에 모으고,<br>
요약과 **작업 방식 지침**으로 압축해 새 세션마다 다시 넣어 줍니다.

[![License: MIT](https://img.shields.io/badge/License-MIT-3b82f6.svg)](LICENSE)
![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3b82f6.svg)
![Dependencies](https://img.shields.io/badge/dependencies-0-3b82f6.svg)
![Claude Code plugin](https://img.shields.io/badge/Claude_Code-plugin-d97757.svg)
![MCP](https://img.shields.io/badge/MCP-5_tools-111827.svg)

</div>

## 한 줄 설치

> **설치 전 확인.** 플러그인·훅·스킬 설치를 과거 에이전트 기록 가져오기에 대한 동의로 봅니다. 플러그인·훅은 첫 세션에 가져오며, 스킬 CLI로 설치하면 첫 사용 시 에이전트가 CLI를 설치하고 setup을 실행할 수 있습니다. 과거 기록을 끄려면 첫 실행 전 `MNEME_IMPORT_HISTORY=off`를 설정하세요. `MNEME_CAPTURE=off`는 전체 수집과 스킬의 자동 설정을 건너뜁니다. 도구별 선택은 `mneme setup`에서 합니다. Core·조회 결과·압축 대상 원본은 사용하는 모델로 전달됩니다. [개인정보](#-개인정보)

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

**통합 스킬 CLI** — 첫 사용 시 자동 설정하는 스킬을 설치합니다.

```sh
npx skills add deepbluemoon/mneme --skill mneme
```

**CLI만 설치**

```sh
uv tool install git+https://github.com/deepbluemoon/mneme
```

[빠른 시작](#-빠른-시작) · [동작 방식](#-동작-방식) · [사용법](#-사용법) · [지원 도구](#-지원-도구) · [개인정보](#-개인정보) · [문제 해결](#-문제-해결)

[가져오기·업그레이드 상세 사용법](docs/USAGE.md)

---

## ✨ 이런 걸 해 줍니다

- **🧠 새 세션이 나를 압니다** — 세션을 시작하면 작업 방식 지침, 요약, 최근 작업 기록(Core)이 자동으로 들어갑니다.
- **🔀 도구를 바꿔도 이어집니다** — Claude Code에서 하던 일을 Codex에서 열어도 같은 맥락을 씁니다.
- **📥 설치하면 과거도 가져옵니다** — 설치 후 첫 세션이 시작되면 지원 도구의 과거 기록을 가져옵니다.
- **🗜️ 쌓일수록 압축합니다** — 원본이 40만 토큰을 넘으면 오래된 것부터 나눠 요약합니다. 원본은 지우지 않습니다.
- **🔎 잊은 것은 찾아봅니다** — 압축에서 빠진 옛 내용은 에이전트가 MCP `search`로 직접 찾습니다.
- **🔒 내 기기에 저장합니다** — 표준 라이브러리만 쓰는 로컬 SQLite. 기록 전에 비밀값을 가립니다.

## 🚀 빠른 시작

- 두 플러그인에는 스킬·수집 훅·로컬 MCP가 들어 있습니다. 에이전트의 PATH에 `uv`를 추가하고 Python 3.11 이상을 설치하세요. 번들은 설치된 Python과 플러그인 안의 소스 파일을 사용합니다.
- macOS에서 `python3`를 직접 쓰던 이전 버전을 업데이트한다면 [uv를 설치](https://docs.astral.sh/uv/getting-started/installation/)하고 에이전트를 다시 시작하세요. 수집·Core·MCP 실행에 필요합니다.
- Codex는 CLI의 `/hooks` 또는 앱의 **Settings → Hooks**에서 훅을 검토하고 신뢰한 뒤 새 로컬 세션을 시작하세요.
- 두 플러그인 모두 번들에서 훅과 MCP를 실행합니다. 터미널에서 `mneme` 명령을 직접 쓰려면 CLI도 설치하세요.
- 스킬 CLI로 설치하면 에이전트가 첫 턴에 mneme MCP 도구를 확인하고 PATH와 `uv tool dir --bin`에서 CLI를 찾습니다. 둘 다 없으면 `uv`로 CLI를 설치하며, 저장된 설정 결정이 없으면 `mneme setup --yes`를 실행합니다. CLI가 이미 있고 현재 채널 수집 상태가 `none`인 경우에도 저장된 결정이 없으면 setup을 실행합니다. `uv`가 없으면 설치 방법을 안내하고 계속합니다. 스킬 자체는 수집 훅을 추가하지 않습니다.
- 첫 SessionStart는 이전 결정이 없는 기기의 과거 기록을 백그라운드에서 가져옵니다. 가져올 도구를 고르려면 선택 사항인 `mneme setup`을 실행하세요. 과거 기록만 끄려면 `MNEME_IMPORT_HISTORY=off`로 에이전트를 시작하세요.

<details>
<summary><b>Cursor · 플러그인 없이 직접 설정</b></summary>

CLI를 먼저 설치한 뒤 아래 명령으로 설정을 미리 보고 사용 중인 설정에 병합합니다.

| 도구 | 미리보기 | 설정 파일 |
|---|---|---|
| Claude Code | `mneme install claude-code --dry-run` | `~/.claude/settings.json` |
| Codex | `mneme install codex --dry-run` | `~/.codex/hooks.json` |
| Cursor | `mneme install cursor --dry-run` | `~/.cursor/hooks.json` |

플러그인 훅과 직접 등록한 훅 중 한 가지만 사용하세요. Codex 훅은 `/hooks`에서 검토하고 신뢰합니다. 가져오기 경로는 도구와 OS에 따라 다릅니다. 자동 압축은 기본적으로 `claude` CLI를 사용하며 [설정](#-설정)에서 변경할 수 있습니다.

</details>

<details>
<summary><b><code>mneme setup</code>이 하는 일 자세히</b></summary>

1. 이 기기에서 찾은 도구를 '가져올 수 있음 / 찾았지만 미지원 / 기록 없음'으로 보여 줍니다.
2. 과거 기록 가져오기와 도구별 MCP 서버 등록 동의를 받습니다. mneme 플러그인이 활성화된 Claude Code나 Codex는 이미 번들 MCP를 제공하므로 등록을 건너뜁니다. 등록 전에 설정 파일을 같은 폴더에 백업하고, 같은 이름의 다른 항목은 덮어쓰지 않습니다.
   - Claude Code는 `claude` 명령이 있으면 `claude mcp add --scope user`로 등록합니다.
   - Codex에는 mneme 도구를 승인 없이 쓰는 줄(`default_tools_approval_mode = "approve"`)을 함께 넣습니다. 이미 등록된 항목에 이 줄이 없으면 덮어쓰지 않고 `approval_missing`으로 알립니다.

3. 동의하면 지원 도구의 과거 기록을 가져와 적재합니다. 기록이 많으면 몇 분 걸릴 수 있습니다. `--skip <도구>`로 제외할 수 있고, 거절하면 지금부터만 기록합니다.

비대화식에서는 `mneme setup --yes`로 가져오기와 MCP 등록에 동의합니다. `MNEME_IMPORT_HISTORY=off`를 설정하면 과거 기록 가져오기를 건너뜁니다.

</details>

## Windows

PowerShell에서 uv와 Python을 설치합니다. WinGet 실행이 끝나면 새 PowerShell을 열어 변경된 PATH를 적용합니다.

```powershell
winget install --id astral-sh.uv -e
```

```powershell
uv python install 3.13
Get-Command uv
uv python find '>=3.11'
```

uv가 이미 설치한 Python 3.11 이상을 찾을 수 있으면 그 버전을 써도 됩니다. [위 플러그인 설치 명령](#한-줄-설치)을 따르세요. Windows의 Codex는 기본 PowerShell 환경에서 실행하고 훅을 신뢰한 뒤 새 로컬 세션을 시작합니다. 번들 실행에는 `python3` 별칭이나 Git Bash가 필요 없습니다. Git URL로 단독 CLI를 설치하려면 PATH에 Git이 필요합니다.

- 기본 저장소는 `%USERPROFILE%\mneme-home`, 기기 로컬 상태는 `%USERPROFILE%\.local\share\mneme`에 있습니다. `MNEME_HOME`과 `MNEME_LOCAL`을 바꿀 때는 훅과 MCP가 같은 저장소를 사용하도록 절대 경로를 지정하세요.
- mneme의 CLI와 MCP는 UTF-8을 사용합니다. PowerShell에서 외부 명령의 출력을 파이프로 넘기거나 변수에 담으면 콘솔 인코딩(예: CP949)으로 해석되어 글자가 깨질 수 있습니다. 이 경우 같은 PowerShell 세션에서 `[Console]::OutputEncoding = [Text.Encoding]::UTF8`을 실행한 뒤 출력을 캡처하세요.
- Claude Code에서 mneme 마켓플레이스의 플러그인은 기본적으로 자동 업데이트되지 않습니다. `/plugin marketplace update mneme`으로 목록을 새로 고친 뒤 Installed 탭에서 `mneme`의 **Update now**를 선택해 업데이트하세요.
- 네이티브 Windows에서 SessionStart를 쓰려면 번들 플러그인을 사용하세요. Claude Code·Codex의 수동 훅 미리보기는 SessionStart에 아직 POSIX 문법을 사용합니다. 일부 가져오기 어댑터는 macOS 경로나 형식만 지원합니다. WSL에서는 uv, Python, 설정을 따로 준비해야 합니다.

## 데스크톱 앱과 IDE

아래 방법은 **로컬 세션** 기준입니다. 클라우드 세션은 내 컴퓨터의 mneme DB를 사용하지 않습니다.

| 환경 | 설치 | 프롬프트 수집과 Core | MCP |
|---|---|---|---|
| Claude Desktop의 **Code** 탭 | 로컬 세션에서 **Add plugins** 또는 **Plugins → Browse plugins**를 엽니다. 저장소 마켓플레이스가 보이지 않으면 같은 Claude Code 설정을 쓰는 CLI에서 사용자 범위로 설치합니다. | 번들 훅이 실시간 수집과 SessionStart를 처리합니다. | 번들 로컬 서버 |
| Claude Code VS Code 확장 | 확장과 같은 설정 디렉터리를 사용하는 Claude Code CLI에서 사용자 범위로 설치한 뒤 VS Code 창을 다시 불러옵니다. | 로컬 Claude Code 세션에서 번들 훅이 동작합니다. | 번들 로컬 서버 |
| Claude Code JetBrains 확장 | JetBrains 연동 플러그인과 Claude Code CLI를 각각 설치합니다. IDE 터미널에서 실행한 Claude Code에 mneme를 설치합니다. | 연결된 로컬 CLI와 같습니다. | 연결된 로컬 CLI와 같습니다. |
| ChatGPT 데스크톱 앱의 Codex | Codex CLI에서 저장소 마켓플레이스를 추가한 뒤 앱의 Plugins에서 선택합니다. 앱과 CLI는 같은 Codex 홈을 사용해야 합니다. **Settings → Hooks**에서 훅을 검토합니다. | 훅을 신뢰한 로컬 세션에서 번들 훅이 동작합니다. | 번들 로컬 서버 |
| Codex IDE 확장 | 단독 CLI를 쓰고, 필요하면 통합 스킬 CLI로 지침을 설치합니다. 확장의 Codex 설정에서 MCP를 등록합니다. | 지원되는 경우 수동 훅을 사용합니다. 네이티브 Windows에서는 MCP로 Core 조회와 기록을 합니다. | 확장이 사용하는 `config.toml`에 수동 등록 |

GUI 앱의 PATH는 로그인 셸과 다를 수 있습니다. 훅이나 MCP가 시작되지 않으면 앱을 시작하는 환경에서 `uv`를 찾을 수 있는지, `uv python find '>=3.11'`이 성공하는지 확인하세요. Windows에서는 `Get-Command uv`를 사용합니다. uv가 있는 폴더를 사용자 PATH에 추가했다면 앱이나 IDE를 완전히 종료한 뒤 다시 시작하세요. MCP를 수동으로 등록할 때는 [설치 미리보기](#mcp-도구)를 열어 설치된 mneme 실행 파일의 절대 경로를 등록합니다. 앱과 터미널의 작업 폴더가 다를 수 있으니 수집을 확인할 때는 원하는 프로젝트를 열어 두세요.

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
| `mneme status` | 저장소·대기열·도구별 수집 상태 |
| `mneme context --profile cloud` | 지금 넣어 주는 Core 보기(로컬 모델은 `--profile local`) |
| `mneme search "<검색어>"` | 과거 기록 본문 검색 |
| `mneme timeline --session-id <id>` / `--work-date <YYYY-MM-DD>` | 한 세션·하루의 기록을 시간순으로 |
| `mneme get <참조 JSON> ...` | search·timeline 결과의 참조로 원본 기록 꺼내기 |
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
| `MNEME_SUMMARIZER` | `claude -p --no-session-persistence --tools ""` | 압축 요약에 쓸 명령(stdin으로 프롬프트, stdout으로 결과) |
| `MNEME_SUMMARIZER_CONTEXT` | `200000` | 요약 모델 컨텍스트. 조각 크기는 이 절반 이하 |
| `MNEME_COMPACT_THRESHOLD` | `400000` | 자동 압축을 시작하는 미압축 원본 토큰 수 |
| `MNEME_COMPACT_KEEP` | `40000` | 압축하지 않고 남기는 최신 원본 토큰 수 |
| `MNEME_IMPORT_HISTORY` | — | `off`면 과거 기록을 건너뛰고 거절 상태를 저장 |
| `MNEME_CAPTURE` | — | `off`면 기록하지 않음 |
| `MNEME_LIVE_INGEST` | — | `off`면 기록 직후 적재를 미룸 |

</details>

## 🔒 개인정보

- **가져오기 동의** — 플러그인·훅·스킬 설치를 과거 기록 가져오기에 대한 동의로 봅니다. 저장된 결정이 없으면 첫 SessionStart 또는 스킬의 첫 사용 시 setup에서 로컬 동의를 기록하고 가져오기를 시작합니다. 기존 거절은 유지합니다. `MNEME_IMPORT_HISTORY=off` 또는 `mneme setup`에서 가져오기 여부를 바꿀 수 있습니다.
- **저장** — 기록은 `MNEME_HOME`(DB·inbox)과 `MNEME_LOCAL`(캐시·대기열·동의 기록) 아래 로컬 파일에만 있습니다. mneme는 원래 에이전트의 기록 파일을 읽기만 하고 지우거나 바꾸지 않습니다.
- **모델로 전달되는 것** — 세션 시작 때 넣는 Core와 에이전트가 MCP·CLI로 조회한 기록은 그 에이전트가 쓰는 모델(클라우드 모델이면 그 서비스)에 전달됩니다. 압축할 때는 대상 원본을 요약 명령(`MNEME_SUMMARIZER`, 기본 `claude -p`)에 넘깁니다. 로컬 모델로 바꾸면 압축 단계는 기기 밖으로 나가지 않습니다.
- **가림** — mneme가 저장하는 사본에는 기록 전에 알려진 비밀값 패턴(API 키·토큰·비밀번호·개인 키)을 가립니다. 가린 사실만 `meta_json.redacted`에 남습니다. 원래 에이전트의 기록 파일에는 적용되지 않습니다.
- **동기화** — 클라우드 드라이브 폴더를 `MNEME_HOME`으로 쓰면 기록이 그 드라이브에 복제됩니다.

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
