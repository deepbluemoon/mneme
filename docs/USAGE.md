# mneme 가져오기·업그레이드 세부

사용설명서는 [README](../README.md). 이 문서는 도구별 가져오기 동작과 업그레이드 절차를 적는다.

`mneme context --format json`의 `used_tokens`는 데이터가 있을 때 필드명과 메타데이터를 포함해 직렬화한 JSON 전체의 토큰 추정치이며, Markdown 머리말의 `tokens`는 Markdown 출력의 토큰 추정치다.

Windows에서 `MNEME_SUMMARIZER`의 경로에 공백이나 작은따옴표(`'`)가 있으면 큰따옴표로 감싼다.

## 대화 이력과 결과 파일

`mneme setup`은 로컬 기록을 훑고 동의를 받은 뒤 지원 도구의 기록을 가져와 적재한다. 비대화형 실행에서 가져오기와 MCP 등록에 동의하려면 `--yes`가 필요하다. 비대화형 훑기만으로는 동의 결정을 저장하지 않는다. `--json`으로 훑기·가져오기·적재 결과를 한 번에 받을 수 있다. `--skip <도구>`는 반복해서 지정할 수 있으며, 동의 후 저장한 제외 목록은 `MNEME_LOCAL`의 `setup.json`에서 바꿀 수 있다. `setup.json`에 과거 기록 가져오기 동의 시각과 거절 여부를 저장한다. `mneme import --all --incremental`과 SessionStart의 자동 가져오기는 저장된 동의가 있을 때 제외 목록을 적용하고 이미 가져온 기록을 건너뛴다. UserPromptSubmit 훅의 실시간 수집은 과거 기록 가져오기 동의와 별개로 동작한다. 형식을 인식하지 못한 기록이 인식한 기록보다 많으면 경고를 출력한다.

개별 도구의 기록은 `mneme import claude-code`와 `mneme import codex`로 가져온 뒤 `mneme ingest --once`를 실행한다. Codex는 rollout과 `~/.codex/thread_history_1.sqlite`를 함께 읽는다. `records.actor`는 근거가 없으면 `unknown`이다(Codex Desktop 입력은 subagent 스레드가 아니면 `user`, Claude Code 대화 압축 요약은 가져오지 않는다). 판정에 쓴 `turn_origin`, `prompt_source`, `is_sidechain`, `originator`, `thread_source`와 원본의 `model`, `turn_id`를 조회할 수 있다. `outputs`에는 작업 중 만든 임시 파일과 삭제한 파일도 남는다. `root`는 `project`, `home`, `tmp` 중 하나이고 `path`는 그 기준 상대경로다. 이동하면 옛 경로의 `deleted_at`에 시각을 기록하고 새 경로를 추가한다. 같은 경로를 다시 만들면 삭제 시각은 비운다. Claude Code는 `~/.claude/projects`를 읽으며 `CLAUDE_CONFIG_DIR`가 설정되면 그 아래의 `projects`를 읽는다. Codex의 기본 경로는 `CODEX_HOME`을 설정하면 그 디렉터리를 따른다.

- `mneme import agy`는 Antigravity CLI의 `$GEMINI_HOME/antigravity-cli`(기본 `~/.gemini/antigravity-cli`)에서 전체 transcript의 사용자 입력을 가져온다. 작업 폴더는 `history.jsonl`에서 보충한다. Transcript가 없는 대화는 기존 history 경로를 쓴다. 가져온 뒤 `transcript_full.jsonl`이 사라져 history로 돌아가면 일부 입력이 중복될 수 있다.
- `mneme import vscode-chat`은 macOS의 VS Code `workspaceStorage`에서 버전 3 채팅 세션의 JSON과 JSONL 변경 로그를 가져온다. 작업 폴더는 같은 워크스페이스의 `workspace.json`에서 읽는다. `globalStorage/emptyWindowChatSessions`의 버전 3 JSON은 작업 폴더 없이 가져온다.
- `mneme import copilot-cli`는 `~/.copilot/session-state`의 버전 1 이벤트 로그에서 사용자 메시지를 가져온다.
- `mneme import cursor`는 macOS Cursor의 `User/globalStorage/state.vscdb` 사본에서 composer별 사용자 입력을 가져온다. `User/workspaceStorage/*/chatSessions`에 버전 3 채팅 기록이 있으면 VS Code와 같은 형식으로 읽는다.
- Antigravity IDE의 바이너리 기록은 `mneme setup`에서 형식 미지원으로 표시한다. 새 입력은 `mneme record`(MCP 지원 시 MCP)로 수집할 수 있다.

agy, VS Code Chat, Copilot CLI와 Cursor의 가져오기는 `mneme setup`과 증분 가져오기에 포함되며 actor는 `unknown`이다. 인식할 수 없는 버전은 경고하고 건너뛴다.

업그레이드 전에는 DB와 inbox를 백업하고 원본이 남아 있는지 확인한다. Codex 가져오기 ID와 actor 판정 기준이 바뀌었으므로 기존 DB와 inbox의 옛 가져오기 줄(`meta_json.via = transcript`)을 비운 뒤 원본에서 다시 가져온다. 훅 등 다른 경로로 수집한 원본은 보존한다. agy는 history 기준 ID로 가져왔거나 transcript의 `<USER_REQUEST>` 포장이 남은 줄(`via=transcript`, `agent=agy`)을 같은 방법으로 비운 뒤 `mneme import agy`와 `mneme ingest --once`로 다시 가져온다.

출처 연결(D29)로 `records`에 `base_actor`·`norm_sha256`·`dispatched_by`·`fanout` 컬럼과 `dispatches` 표가 생겼다. 옛 DB는 "옛 스키마" 오류로 거부되므로 `mneme rebuild --apply`로 다시 만들고, 이미 가져온 기록의 보낸 글을 모으려면 `mneme import claude-code`·`mneme import codex`를 한 번 더 실행한다(프롬프트는 중복으로 건너뛰고 `inbox/<device>/dispatches/` 묶음만 새로 생긴다). 다른 세션으로 보낸 셸 인자·서브 에이전트 프롬프트와 같은 입력은 `actor=orchestrator`가 되고 `dispatched_by`에 보낸 세션이 남는다. 근거 판정 전 actor는 `base_actor`에 있다. 원문은 저장하지 않고 해시만 남긴다. 업그레이드 전에 이미 보관된 DB에는 출처 연결을 넣지 않는다.

## 개발자

소개 사이트(`docs/index.html`, `docs/ko/index.html`)와 `llms.txt`·`docs/llms-full.txt`·`docs/sitemap.xml`은 README·`docs/USAGE.md`·`pyproject.toml` 버전에서 `python3 tools/gen_site.py`로 다시 만든다.
