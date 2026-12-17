# 대화 기록 가져오기 현실성 조사

- 작성일: 2026-12-15
- 배경: "드라이브 동기화 대신 각 서비스·도구의 대화 기록을 긁어오면 되지 않나?" 검토용 사실 정리
- 범위: 공식 문서·공개 저장소·약관만 조사(설치·실행·로그인 없음, 실제 사용자 기록 파일 열람 없음).
- 결론 요약: **로컬 CLI 기록(Claude Code, Codex)은 디스크의 JSONL 파일을 읽어 자동 수집·누락 복구가 가능**하다. 반면 **소비자 웹 서비스(claude.ai, ChatGPT, Gemini)는 대화 기록을 읽는 공식 API가 없고 웹 스크래핑은 모두 약관으로 금지**되어 있으며 수동 내보내기(ZIP/Takeout)만 제공된다. 따라서 웹·모바일 맥락을 실시간으로 모으려면 **클라우드 드라이브 + 훅/명시적 공유(요구사항 4·D16)**를 대체할 수 없고, 서비스 내보내기는 과거 이력 일괄 이관(보조 경로)으로만 써야 한다.

> 출처 표기: **[공식]** 제작사 공식 문서·약관·저장소, **[2차]** 공개 파서·커뮤니티 분석.

---

## 1. 로컬 CLI 기록

### 1.1 Claude Code (`~/.claude/projects/**/*.jsonl`)

- **파일 위치**: `~/.claude/projects/<encoded-cwd>/<session-id>.jsonl`
  - `<encoded-cwd>`는 작업 디렉토리 절대경로의 영숫자 외 문자를 `-`로 바꾼 이름, `<session-id>`는 세션 UUID다. **[2차]** [Claude Code Transcripts 분석](https://shaba.sh/posts/claude-code-transcripts/)
- **한 줄 형식**: JSONL(줄당 1개 이벤트 JSON). `type`(`user`, `assistant`, `system`, `summary` 등), `uuid`, `parentUuid`, `sessionId`, `cwd`, `timestamp`, `message` 필드를 포함한다. **[2차]** [Claude Code JSONL 구조 정리](https://skillsdirectory.com/)
- **사용자 프롬프트를 가려내는 필드**:
  - `type == "user"`이면서 **`isMeta`가 `true`가 아닌 항목**만 실제 사용자 입력으로 본다. `isMeta: true`는 `<local-command-caveat>`, `<system-reminder>`, 훅 출력, 스킬 재호출 등 하네스 주입 메시지이므로 제외해야 한다. **[2차]** [isMeta 필드 분석](https://ccassist.dev/)
- **보존 기간**:
  - `~/.claude/settings.json`의 `cleanupPeriodDays`로 제어하며 **기본값은 30일**이다. 세션 시작 시 30일이 지난 세션 JSONL·서브에이전트 로그·체크포인트가 자동 삭제된다(`0`으로 두면 영구 보존이 아니라 검증 오류/비활성화가 발생하므로 큰 정수를 써야 함). **[공식]** [Claude Code Settings 문서](https://code.claude.com/docs/en/settings)
- **공식 문서화 여부**:
  - `cleanupPeriodDays`와 훅(`SessionStart`, `UserPromptSubmit` 등) 입력 형식은 공식 문서화돼 있으나, `~/.claude/projects/**/*.jsonl` 내부 이벤트 스키마는 버전마다 바뀔 수 있는 내부 저장 형식이다.

### 1.2 Codex (`~/.codex/sessions/**`)

- **파일 위치**: `~/.codex/sessions/.../rollout-<timestamp>-<uuid>.jsonl` (Windows는 `%USERPROFILE%\.codex\sessions\`). **[공식]** [openai/codex](https://github.com/openai/codex)
- **한 줄 형식**: JSONL. `session_meta`, `event_msg`, `response_item`, 컨텍스트 압축(compaction) 이벤트 등 레코드가 줄 단위로 기록된다. **[공식]** [openai/codex](https://github.com/openai/codex)
- **사용자 프롬프트를 가려내는 필드**:
  - `event_msg` 또는 항목 완료 레코드 중 `user_message` 페이로드(`TurnItem::UserMessage`)를 필터링한다. 단, 스키마 변경 시 래퍼 구조가 달라질 수 있다. **[공식·이슈]** [openai/codex 이슈 트래커](https://github.com/openai/codex/issues)
- **보존 기간**:
  - **기본 자동 삭제(TTL)가 없어 무기한 보존**된다. 이로 인해 세션 파일이 수 GB 이상 커지는 문제가 보고돼 보존 기간 설정 기능이 요청된 바 있다(`openai/codex` Issue #6015). **[공식·이슈]** [openai/codex #6015](https://github.com/openai/codex/issues/6015)
- **공식 문서화 여부**:
  - 오픈소스 저장소(`openai/codex`)에 구현 코드가 공개돼 있어 형식을 읽을 수 있으나, 외부 도구용 안정 API 계약으로 문서화돼 있지는 않다.

---

## 2. 서비스(웹·앱) 기록

### 2.1 claude.ai (Anthropic)

- **(a) 소비자 대화 기록 읽기 공식 API**: **없음.** Anthropic Messages API는 stateless이며, claude.ai 웹/데스크톱 앱의 소비자 대화 이력을 조회하는 엔드포인트는 제공하지 않는다. **[공식]** [Anthropic Support — Export Data](https://support.claude.com/en/articles/9450526-how-can-i-export-my-data)
- **(b) 데이터 내보내기**:
  - **방식**: 웹/데스크톱 앱 `Settings > Privacy > Export Data` 수동 요청 → 이메일로 다운로드 링크 발송(24시간 유효). **[공식]** [Anthropic Support](https://support.claude.com/en/articles/9450526-how-can-i-export-my-data)
  - **형식**: ZIP 내 `conversations.json`(`chat_messages` 선형 배열) 등 JSON 파일. **[2차]** [Export JSON 비교](https://portable-ai-memory.org/)
  - **자동화·주기**: 예약/API 자동화 불가(매번 수동 클릭 + 이메일 수신 필요).
- **(c) 웹 스크래핑 약관**:
  - Anthropic Consumer Terms of Service는 명시적 허용 범위 외에 **서비스에서 데이터를 크롤링·스크래핑·수확(crawl, scrape, or otherwise harvest)하는 행위를 금지**한다. **[공식]** [Anthropic Consumer Terms](https://www.anthropic.com/legal/consumer-terms)

### 2.2 ChatGPT (OpenAI)

- **(a) 소비자 대화 기록 읽기 공식 API**: **없음.** Chat Completions / Assistants API는 개발자 API 영역이며, 소비자 ChatGPT 웹/앱 대화 이력을 가져오는 공식 API는 없다. (비공식 `/backend-api/conversations` 호출은 세션 토큰 의존·변경 위험·약관 위반 소지). **[공식]** [OpenAI Help — Export Data](https://help.openai.com/en/articles/7260999-how-do-i-export-my-chatgpt-history-and-data)
- **(b) 데이터 내보내기**:
  - **방식**: `Settings > Data controls > Export data > Export` 수동 요청 → 이메일로 ZIP 링크 발송(최대 수 시간~수 일 소요, 24시간 유효). **[공식]** [OpenAI Help](https://help.openai.com/en/articles/7260999-how-do-i-export-my-chatgpt-history-and-data)
  - **형식**: ZIP 내 `conversations.json`(`mapping` DAG 노드 트리 + `current_node` 포인터) 및 `index.html`. **[2차]** [ChatGPT Export 구조 설명](https://chatshellexport.com/blog/chatgpt-export-format-explained)
  - **자동화·주기**: 예약/API 자동화 불가(수동 요청만 가능).
- **(c) 웹 스크래핑 약관**:
  - OpenAI Terms of Use는 API로 허용된 경우를 제외하고 **스크래핑·웹 하베스팅 등 자동화·프로그래밍 방식의 데이터 추출을 금지**한다. **[공식]** [OpenAI Terms of Use](https://openai.com/policies/terms-of-use/)

### 2.3 Gemini (Google)

- **(a) 소비자 대화 기록 읽기 공식 API**: **없음.** Gemini API(AI Studio)는 개발자 API이며, `gemini.google.com` 소비자 앱 대화 이력을 조회하는 공식 API는 없다. **[공식]** [Google Takeout](https://takeout.google.com/)
- **(b) 데이터 내보내기**:
  - **방식**: Google Takeout(`takeout.google.com`)에서 **'Gemini'(Gems 설정만 포함)**가 아닌 **`My Activity > Gemini Apps`**를 선택해 내보낸다. 개별 대화는 웹 UI에서 PDF/Docs 내보내기 가능. **[2차]** [Gemini Takeout 안내](https://www.xtrace.ai/)
  - **형식**: HTML 또는 JSON 선택 시 `MyActivity.json`(대화 스레드별 분리가 아닌 시간순 활동 로그 형태).
  - **자동화·주기**: **예약 내보내기(2개월마다 1년간 최대 6회)**로 Google Drive·OneDrive 등에 자동 전달 가능하나, 실시간·일간 동기화 주기로는 쓸 수 없다. **[공식]** [Google Takeout 도움말](https://support.google.com/accounts/answer/3024190)
- **(c) 웹 스크래핑 약관**:
  - Google Terms of Service는 별도 허가나 공식 API 없이 **자동화된 수단(스크립트·스크래퍼·봇)으로 서비스에 접근·수집하는 행위를 금지**한다. **[공식]** [Google Terms of Service](https://policies.google.com/terms)

---

## 3. 결론 표

| 경로 | 수집 가능 여부 | 근거 | mneme에 넣을 때 필요한 것 |
|---|---|---|---|
| **Claude Code 로컬 로그** (`~/.claude/projects/**/*.jsonl`) | **자동 수집 가능** | 로컬 디스크 JSONL, 훅 누락 시 백필/복구 용도로 적합(단, 기본 30일 후 삭제) | `type=="user"` && `!isMeta` 필터, 세션 UUID·`timestamp` 기준 멱등 적재, **D16 가림** 적용, `cleanupPeriodDays` 안내 |
| **Codex 로컬 로그** (`~/.codex/sessions/**/rollout-*.jsonl`) | **자동 수집 가능** | 로컬 디스크 JSONL, 자동 삭제 없어 과거 이력도 남아 있음 | `user_message` 파서(버전별 스키마 방어), 파일 지문 기반 증분 읽기, **D16 가림** 적용 |
| **claude.ai** | **수동 내보내기만** | 공식 읽기 API 없음, 웹 스크래핑 약관 금지, 수동 Export ZIP만 제공 | `conversations.json`(`chat_messages`) 일회성 임포터 + **D16 가림** + UUIDv7 멱등 적재 |
| **ChatGPT** | **수동 내보내기만** | 공식 읽기 API 없음, 웹 스크래핑 약관 금지, 수동 Export ZIP만 제공 | `conversations.json`(`mapping`에서 `current_node` 역추적 선형화) 임포터 + **D16 가림** |
| **Gemini** | **수동 내보내기만** *(2개월 예약 가능)* | 공식 읽기 API 없음, 웹 스크래핑 약관 금지, Takeout `My Activity > Gemini Apps`만 제공 | `MyActivity.json` 파서(활동 로그 → 프롬프트 추출) + **D16 가림** |
| **웹 UI 직접 스크래핑** (3사 공통) | **불가** | 3사 약관 모두 자동화 추출·스크래핑 금지(계정 정지 위험) | 구현·지원하지 않음 |
