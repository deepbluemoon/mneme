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

[빠른 시작](#-빠른-시작) · [동작 방식](#-동작-방식) · [사용법](#-사용법) · [지원 도구](#-지원-도구) · [개인정보](#-개인정보) · [문제 해결](#-문제-해결)

</div>

> **English** — mneme collects the prompts you type into different coding agents (Claude Code, Codex, Cursor, agy, VS Code Chat, Copilot CLI) into a local SQLite store, compacts them into a short summary and a "how this person works" guide, and injects that context into every new session. Other agents can search your past prompts through a local MCP server. The store is local files (`~/mneme-home` by default, optionally a cloud-drive folder you choose); loaded context and, during compaction, the records being summarized are sent to the models you use ([privacy](#-개인정보)). Docs are currently Korean only.

---

## ✨ 이런 걸 해 줍니다

- **🧠 새 세션이 나를 압니다** — 세션을 시작하면 작업 방식 지침, 요약, 최근 작업 기록(Core)이 자동으로 들어갑니다.
- **🔀 도구를 바꿔도 이어집니다** — Claude Code에서 하던 일을 Codex에서 열어도 같은 맥락을 씁니다.
- **📥 설치하면 과거도 가져옵니다** — 이 기기에 남은 에이전트 기록을 훑어, 동의하면 한 번에 모읍니다.
- **🗜️ 쌓일수록 압축합니다** — 원본이 40만 토큰을 넘으면 오래된 것부터 나눠 요약합니다. 원본은 지우지 않습니다.
- **🔎 잊은 것은 찾아봅니다** — 압축에서 빠진 옛 내용은 에이전트가 MCP `search`로 직접 찾습니다.
- **🔒 내 기기에 저장합니다** — 표준 라이브러리만 쓰는 로컬 SQLite. 기록 전에 비밀값을 가립니다.

## 🚀 빠른 시작

필요한 것: Python 3.11+, macOS(Linux·Windows는 일부 가져오기 어댑터가 동작하지 않을 수 있음), 압축 요약에 쓸 `claude` CLI([바꿀 수 있음](#-설정)).

**1. CLI 설치**

```bash
uv tool install git+https://github.com/deepbluemoon/mneme
# 또는: pipx install git+https://github.com/deepbluemoon/mneme
```

**2. Claude Code 플러그인** — 스킬과 훅이 함께 설치됩니다.

```
/plugin marketplace add deepbluemoon/mneme
/plugin install mneme@mneme
```

**3. 처음 설정**

```bash
mneme setup
```

도구를 훑어 보여 주고 → 과거 기록 가져오기에 동의를 받고 → 도구마다 MCP 서버 등록 여부를 묻습니다. 끝나면 Claude Code나 Codex를 새로 켜세요.

<details>
<summary><b>Codex · Cursor · 직접 설정</b></summary>

**Codex** — 훅 설정을 출력해 `~/.codex/hooks.json`에 넣고, 스킬 폴더를 복사합니다.

```bash
mneme install codex --dry-run      # 출력된 hooks를 ~/.codex/hooks.json에 병합
git clone https://github.com/deepbluemoon/mneme /tmp/mneme
mkdir -p ~/.agents/skills && cp -r /tmp/mneme/skills/mneme ~/.agents/skills/
```

**Cursor** — `mneme install cursor --dry-run` 출력을 `~/.cursor/hooks.json`에 넣습니다(프롬프트 기록만).

**Claude Code를 플러그인 없이** — `mneme install claude-code --dry-run` 출력을 `~/.claude/settings.json`의 `hooks`에 병합합니다. 플러그인과 함께 쓰면 훅이 두 번 실행되니 하나만 쓰세요.

</details>

<details>
<summary><b><code>mneme setup</code>이 하는 일 자세히</b></summary>

1. 이 기기에서 찾은 도구를 '가져올 수 있음 / 찾았지만 미지원 / 기록 없음'으로 보여 줍니다.
2. 동의하면 지원 도구의 과거 기록을 모두 가져와 적재합니다(`--skip <도구>`로 뺄 수 있음). 거절하면 지금부터만 기록합니다.
3. 도구마다 MCP 서버 등록 여부를 묻습니다. 등록 전에 설정 파일을 같은 폴더에 백업하고, 같은 이름의 다른 항목은 덮어쓰지 않습니다.
   - Claude Code는 `claude` 명령이 있으면 `claude mcp add --scope user`로 등록합니다.
   - Codex에는 mneme 도구를 승인 없이 쓰는 줄(`default_tools_approval_mode = "approve"`)을 함께 넣습니다. 이미 등록된 항목에 이 줄이 없으면 덮어쓰지 않고 `approval_missing`으로 알립니다.

비대화식으로는 `mneme setup --yes`(과거 기록 가져오기와 발견된 도구의 MCP 등록에 모두 동의).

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
| 설치할 때 한 번 | 기록을 훑고, 동의를 받아 과거 프롬프트를 모두 가져온다. MCP 등록 여부를 묻는다. |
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

등록만 따로 하려면 `mneme install mcp`(미리보기는 `--dry-run`).

### 기록하지 않기

| 범위 | 방법 |
|---|---|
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
| `MNEME_CAPTURE` | — | `off`면 기록하지 않음 |
| `MNEME_LIVE_INGEST` | — | `off`면 기록 직후 적재를 미룸 |

</details>

## 🔒 개인정보

- **저장** — 기록은 `MNEME_HOME`(DB·inbox)과 `MNEME_LOCAL`(캐시·대기열·동의 기록) 아래 로컬 파일에만 있습니다. mneme는 원래 에이전트의 기록 파일을 읽기만 하고 지우거나 바꾸지 않습니다.
- **모델로 전달되는 것** — 세션 시작 때 넣는 Core와 에이전트가 MCP·CLI로 조회한 기록은 그 에이전트가 쓰는 모델(클라우드 모델이면 그 서비스)에 전달됩니다. 압축할 때는 대상 원본을 요약 명령(`MNEME_SUMMARIZER`, 기본 `claude -p`)에 넘깁니다. 로컬 모델로 바꾸면 압축 단계는 기기 밖으로 나가지 않습니다.
- **가림** — mneme가 저장하는 사본에는 기록 전에 알려진 비밀값 패턴(API 키·토큰·비밀번호·개인 키)을 가립니다. 가린 사실만 `meta_json.redacted`에 남습니다. 원래 에이전트의 기록 파일에는 적용되지 않습니다.
- **동기화** — 클라우드 드라이브 폴더를 `MNEME_HOME`으로 쓰면 기록이 그 드라이브에 복제됩니다.

## 🩺 문제 해결

| 증상 | 확인 |
|---|---|
| 새 세션에 맥락이 안 들어옴 | `mneme context`가 나오는지, 훅이 설치됐는지(`/hooks`), `mneme status`의 capture(플러그인을 켜 두면 Claude Code는 `active`) |
| Codex가 mneme 도구마다 승인을 물음 | `~/.codex/config.toml`의 `[mcp_servers.mneme]`에 `default_tools_approval_mode = "approve"` |
| `snapshot_unavailable` | 다른 작업이 DB를 바꾸는 중이거나 클라우드 동기화 중. 잠시 뒤 다시 |
| "옛 스키마" 오류 | `mneme rebuild --apply` |
| 압축이 안 됨 | `mneme compact --dry-run`, 요약 명령이 실행되는지 |

## 📁 구성 요소

```
mneme/            CLI · 훅 · 적재 · 압축 · MCP 서버 (표준 라이브러리만)
skills/mneme/     에이전트용 스킬 지침 (SKILL.md)
hooks/hooks.json  Claude Code 플러그인 훅
.claude-plugin/   플러그인 · 마켓플레이스 매니페스트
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
