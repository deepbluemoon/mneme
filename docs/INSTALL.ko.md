# 다른 설치 방법

[← README](../README.ko.md) · [English](INSTALL.md)

[README](../README.ko.md#30초-설치)에는 Claude Code·Codex 플러그인 설치만 있습니다. 이 문서는 나머지 설치 방법과 플랫폼별 내용을 다룹니다.

## 통합 스킬 CLI와 CLI만 설치

**통합 스킬 CLI** — 첫 사용 시 설정 동의를 묻는 스킬을 설치합니다.

```sh
npx skills add deepbluemoon/mneme --skill mneme
```

**CLI만 설치**

```sh
uv tool install git+https://github.com/deepbluemoon/mneme@v0.1.4
```

스킬만 설치하면 첫 턴에 PATH와 `uv tool dir --bin`에서 CLI를 찾습니다. CLI가 없거나 현재 채널이 `capture: none`이면 설치나 `mneme setup --yes` 실행 전에 한 번 동의를 묻습니다. setup은 발견한 도구에 로컬 MCP를 등록하고 지원하는 과거 기록을 가져옵니다. 훅은 추가하지 않습니다. 거절하면 `setup.json`에 저장합니다. 이미 결정이 있거나 `MNEME_CAPTURE=off`이면 질문과 설정을 건너뜁니다. 과거 기록만 끄려면 `MNEME_IMPORT_HISTORY=off`를 설정하세요.

## Cursor · 플러그인 없이 직접 설정

CLI를 먼저 설치한 뒤 아래 명령으로 설정을 미리 보고 사용 중인 설정에 병합합니다.

| 도구 | 미리보기 | 설정 파일 |
|---|---|---|
| Claude Code | `mneme install claude-code --dry-run` | `~/.claude/settings.json` |
| Codex | `mneme install codex --dry-run` | `~/.codex/hooks.json` |
| Cursor | `mneme install cursor --dry-run` | `~/.cursor/hooks.json` |

플러그인 훅과 직접 등록한 훅 중 한 가지만 사용하세요. Codex 훅은 `/hooks`에서 검토하고 신뢰합니다. 가져오기 경로는 도구와 OS에 따라 다릅니다. 자동 압축은 기본적으로 `claude` CLI를 사용하며 [설정](../README.ko.md#%EF%B8%8F-설정)에서 변경할 수 있습니다.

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

uv가 이미 설치한 Python 3.11 이상을 찾을 수 있으면 그 버전을 써도 됩니다. [README의 플러그인 설치 명령](../README.ko.md#30초-설치)을 따르세요. Windows의 Codex는 기본 PowerShell 환경에서 실행하고 훅을 신뢰한 뒤 새 로컬 세션을 시작합니다. 번들 실행에는 `python3` 별칭이나 Git Bash가 필요 없습니다. Git URL로 단독 CLI를 설치하려면 PATH에 Git이 필요합니다.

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

GUI 앱의 PATH는 로그인 셸과 다를 수 있습니다. 훅이나 MCP가 시작되지 않으면 앱을 시작하는 환경에서 `uv`를 찾을 수 있는지, `uv python find '>=3.11'`이 성공하는지 확인하세요. Windows에서는 `Get-Command uv`를 사용합니다. uv가 있는 폴더를 사용자 PATH에 추가했다면 앱이나 IDE를 완전히 종료한 뒤 다시 시작하세요. MCP를 수동으로 등록할 때는 [설치 미리보기](../README.ko.md#mcp-도구)를 열어 설치된 mneme 실행 파일의 절대 경로를 등록합니다. 앱과 터미널의 작업 폴더가 다를 수 있으니 수집을 확인할 때는 원하는 프로젝트를 열어 두세요.
