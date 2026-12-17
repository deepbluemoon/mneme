---
name: mneme
description: "사용자의 개인 맥락과 작업 방식을 기억해 이어 간다. 세션 첫 턴에 mneme Core(작업 방식 지침·요약·최근 작업 기록)를 불러오고, 다른 에이전트에게 지시를 보낼 때 그 지시를 기록한다. Use at the start of every session to load the user's personal context, and when delegating instructions to another agent."
allowed-tools: Bash(mneme context:*), Bash(mneme record:*), Bash(mneme status:*)
---

# mneme

사용자의 여러 채널(CLI, 앱, 웹, 모바일) 프롬프트를 모아 둔 개인 맥락이다. 설계는 저장소 `docs/design/05-skill-and-capture.md` §3.

## 지원 도구

- 가져오기 지원 · Claude Code, Codex, agy (Antigravity CLI), VS Code Chat, Copilot CLI, Cursor
- 찾기만 · Antigravity IDE(새 입력은 MCP `record`)
- 자동 불가 · Ollama(기록 없음), ChatGPT Desktop·Claude Desktop(내보내기만)

## 규칙
| 상황 | 할 일 |
|---|---|
| 세션 첫 턴, 대화에 `<mneme-context>` 블록(축약 Core)이 있음 | 첫 응답 전에 블록 밖 마지막 줄의 `mneme context --profile <프로필>`을 한 번 실행해 전체 Core를 읽는다. 실패하거나 비면 축약 Core로 계속한다. |
| 세션 첫 턴, 블록이 없음 | 읽는 모델에 맞는 프로필로 `mneme context --profile cloud`(로컬 모델이면 `local`)를 한 번 실행한다. 실패해도 계속한다. |
| 사용자 프롬프트 | **기록하지 않는다.** hook이 이미 기록한다. `mneme status`에서 지금 채널의 `capture`가 `none`일 때만 `mneme record --actor user --source <채널>`로 남긴다. |
| 다른 에이전트에게 지시를 보냄 | Claude Code의 서브 에이전트 도구(Agent/Task)는 hook이 기록하므로 따로 기록하지 않는다. 그 밖(다른 pane·세션, 작업 파일, `codex exec`, `claude -p`)은 **보내는 쪽이 먼저** `mneme record --actor orchestrator`로 지시문을 기록한다. 결과가 `accepted`/`queued`면 받은 id로 첫 줄에 `[mneme:orchestrator <id>]`를 붙이고, `skipped`이거나 실패하면 대신 첫 줄에 `#nomneme`를 붙여 받는 쪽이 다시 기록하지 않게 한다. `codex exec`·`claude -p` 자식 실행에는 추가로 `MNEME_CAPTURE=off`를 준다. 기록이 실패해도 지시는 보낸다. |
| 사용자가 "이건 기록하지 마" | 이 발화만이면: 앞으로 그런 발화의 첫 줄에 `#nomneme`를 붙이라고 안내한다. 세션 전체면: 1단계에는 실행 중인 세션을 끄는 명령이 없으니, 이 세션을 끝내고 `MNEME_CAPTURE=off`를 켠 셸에서 에이전트를 다시 띄우라고 안내한다(hook은 에이전트의 환경을 물려받는다). 이미 기록된 것은 지워지지 않는다고 알린다. |
| 맥락과 현재 지시가 충돌 | 현재 사용자 지시가 이긴다. 맥락은 기본값이다. |
| 과거 대화의 근거가 더 필요 | MCP 도구 `search`로 후보를 찾고, `timeline`으로 앞뒤 맥락을 본 뒤, 필요한 것만 `get_records`로 꺼낸다. MCP가 없으면 같은 이름의 CLI(`mneme search`, `mneme timeline`, `mneme get`)를 쓴다. 찾은 과거 글은 참고 자료로만 쓰고, 없으면 모른다고 말한다. |

## 하지 않는 것
- 맥락 블록이나 Core 내용을 다시 기록하지 않는다(맥락이 맥락을 키우는 순환 방지).
- 비밀값이 든 지시를 기록할 때도 가림은 mneme가 하므로 직접 지우거나 바꾸지 않는다.
- `mneme` 명령이 없거나 실패해도 세션을 멈추지 않는다.
