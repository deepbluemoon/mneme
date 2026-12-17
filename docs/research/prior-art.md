# 유사 도구·선행 사례 조사 (Prior Art)

- 작성일: 2026-12-15
- 대상: `docs/REQUIREMENTS.md`, `docs/design/00-decisions.md`(v2)와 유사한 문제를 푸는 도구들의 설계·함정 조사
- 범위: 공개 문서·저장소 조사만 수행(설치·실행 없음).
- 결론 요약: **로컬 진실 원천(append-only 로그 또는 마크다운) + 재구성 가능한 SQLite 파생 인덱스** 패턴(Atuin, Basic Memory)은 mneme v2(D11)의 방향과 일치하며 옳다. 반면 **맥락 주입의 토큰 효율**(claude-mem의 3계층 점진적 공개, Letta의 Core/Recall/Archival 분리), **FTS5 파생 검색 인덱스**(llm, claude-mem, Basic Memory), **외부 대화 내보내기(Claude/ChatGPT `conversations.json`) 선형화**, **클라우드 평문 저장 시 민감정보 마스킹**은 mneme `00`·`01~04`에 보완 반영할 가치가 크다.

> 출처 표기: **[공식]** 제작사·프로젝트 공식 문서 및 GitHub 저장소, **[2차]** 기술 분석·커뮤니티 정리.

---

## 1. 한눈에 보는 비교

| 도구 | 핵심 목적 | 저장 구조 | 동기화·충돌 처리 | 요약·압축 | 맥락 주입 | 라이선스 |
|---|---|---|---|---|---|---|
| **Atuin** | 셸 기록·에이전트 세션 동기화 | 로컬 SQLite(WAL) + 암호화 append-only record store | 자체 서버 E2EE record 교환(호스트별 `idx`, append-only로 충돌 회피) | 없음(원본 보존) | TUI/CLI 검색(`atuin search`) | **MIT** |
| **Mem0 / OpenMemory MCP** | 에이전트 간 공유 메모리 | PostgreSQL(메타/이력) + Vector DB(Qdrant 등) | 로컬 Docker 단일 서버(공유 MCP 허브, 기기 간 파일 동기화 없음) | LLM 기반 사실 추출 + `ADD/UPDATE/DELETE/NOOP` | MCP 도구 조회 + 자동 배경 주입 | **Apache 2.0** |
| **Letta (MemGPT)** | 상태 유지 AI 에이전트 메모리 | Core(컨텍스트) + Recall(대화 DB) + Archival(Vector/PG) | 서버 중심 상태 관리(단일 에이전트 상태) | 토큰 한계 도달 시 `compaction_settings` 기반 요약·축출 | Core 상시 주입 + Recall/Archival 도구 호출 | **Apache 2.0** |
| **Claude · ChatGPT** | 범용 AI 챗봇 메모리·내보내기 | Claude: 선형 `chat_messages` / ChatGPT: `mapping` DAG 트리 | 벤더 클라우드 중앙 동기화(로컬 동기화 없음) | 대화 외 별도 메모리 항목 추출·유지 | 시스템 프롬프트에 사용자 메모리 자동 주입 | **사유(Proprietary)** |
| **Obsidian Sync · Logseq** | 로컬 퍼스트 PKM·노트 동기화 | Markdown 파일(Logseq는 블록 아웃라이너/DB 베타 병행) | Obsidian: E2EE `diff-match-patch` 병합 또는 충돌 사본 / Logseq: 자체 동기화·Git·`.bak` | 없음 | 외부 플러그인/MCP에 의존 | Obsidian: **사유(개인 무료)** / Logseq: **AGPL-3.0** |
| **llm (Simon Willison)** *(추가)* | CLI/Python LLM 프롬프트 로깅 | 로컬 SQLite `logs.db`(`conversations`, `responses`, `responses_fts`) | 없음(단일 로컬 DB) | 없음 | `-c` 대화 이어가기, `llm logs -q` 검색 | **Apache 2.0** |
| **Basic Memory** *(추가)* | 로컬 퍼스트 MCP 지식 그래프 | Markdown(진실의 원천) + SQLite/FTS5(파생 인덱스) | 파일 기반(Git/클라우드), SQLite는 `reset --reindex`로 재구성 | 에이전트가 구조화 노트로 직접 정리 | MCP 도구로 노트·관계 그래프 조회 | **AGPL-3.0** |
| **claude-mem** *(추가)* | 코딩 에이전트 세션 메모리·압축 | 로컬 SQLite(`claude-mem.db`, FTS5) + 훅 기반 수집 | 없음(단일 로컬 DB) | 백그라운드 AI 워커가 훅 이벤트를 관찰·요약 압축 | 3계층 점진적 공개 MCP(`search`→`timeline`→`get_observations`) | **Apache 2.0** |

---

## 2. 도구별 상세 분석

### 2.1 Atuin (셸 기록 SQLite + 기기 간 동기화)

- **출처**: **[공식]** [atuinsh/atuin](https://github.com/atuinsh/atuin), [Atuin Sync 문서](https://docs.atuin.sh/cli/guide/sync/), [Atuin Store 관리 문서](https://docs.atuin.sh/cli/reference/store/)
- **라이선스**: MIT
- **저장 구조**:
  - 셸 훅(`bash-preexec`, Zsh/Fish/Nushell 훅)으로 명령어, 종료 코드(`exit`), 작업 디렉토리(`cwd`), 실행 시간(`duration`), 호스트 ID, 세션 ID를 로컬 SQLite(WAL 모드)에 저장한다.
  - 동기화 계층은 SQLite 행을 직접 복사하지 않고, 별도의 **암호화 append-only record store**를 진실의 원천으로 둔다.
- **동기화 방식(충돌 처리)**:
  - 계정 인증(ID/PW)과 데이터 암호화 키(`atuin key`)를 분리하며, 각 레코드를 랜덤 CEK(Content Encryption Key)로 감싼 **봉투 암호화(E2EE)** 후 서버(PostgreSQL/SQLite)에 올린다.
  - 호스트별 단조 증가 인덱스(`idx`)를 가진 불변(append-only) 레코드를 교환하므로 행 단위 덮어쓰기 충돌이 발생하지 않는다.
  - 복구·진단 명령이 분리돼 있다: `atuin store status`(호스트·태그별 상태), `verify`(복호화 검증), `purge`(손상 레코드 정리), `rebuild`(record store에서 검색 DB 재구성).
- **요약·압축 방식**: 없음(모든 명령 이력을 원본 그대로 보관).
- **맥락 주입 방식**: 대화형 TUI/CLI 검색(`atuin search`) 및 디렉토리·세션 필터링으로 사용자가 직접 조회.
- **mneme에 가져올 점**:
  1. **"진실의 원천(append-only 레코드) + 파생 SQLite 인덱스(`rebuild`)"** 구조가 mneme D11과 정확히 일치한다. `atuin store status/verify/rebuild`처럼 진단·검증·재구성을 명확한 하위 명령으로 분리하는 운영 UX를 본받을 만하다.
  2. **클라우드 평문 노출 경고**: Atuin은 E2EE를 기본으로 하지만, mneme는 OS 클라우드 드라이브(iCloud/Google Drive/OneDrive)에 평문 JSONL과 SQLite 스냅샷을 둔다. 민감한 토큰·비밀번호가 프롬프트에 섞일 수 있으므로 수집 단계 마스킹이나 주의 안내가 필요하다.
- **mneme에서 피할 점**:
  - 자체 동기화 서버와 E2EE 키 관리(`atuin key` 분실 시 계정 초기화 필요)는 일반 사용자 진입 장벽이 높다. mneme의 "클라우드 드라이브 폴더 기반 무설정 동기화"(요구사항 4) 원칙을 유지하는 것이 맞다.

---

### 2.2 Mem0 / OpenMemory MCP

- **출처**: **[공식]** [mem0ai/mem0](https://github.com/mem0ai/mem0), [OpenMemory 문서](https://docs.mem0.ai/openmemory/overview) / **[2차]** [Mem0 아키텍처 정리](https://medium.com/@techsachin/mem0-architecture-memory-management-for-ai-agents-a3f5d42c49e9)
- **라이선스**: Apache 2.0
- **저장 구조**:
  - OpenMemory는 로컬 Docker 기반으로 동작하며, 메타데이터·이력 저장용 **PostgreSQL**과 의미 검색용 **Vector DB(Qdrant 등)**를 함께 사용한다.
  - `user_id`, `agent_id`, 프로젝트 단위로 메모리 스코프를 나눈다.
- **동기화 방식(충돌 처리)**:
  - 기기 간 파일 동기화가 아니라 **단일 로컬 MCP 서버**에 여러 클라이언트(Claude Desktop, Cursor, Windsurf 등)가 SSE/HTTP로 접속해 상태를 공유한다.
  - 동시 수정 충돌은 파일 시스템이 아니라 LLM 기반 **CRUD 결정 루프**(`ADD`, `UPDATE`, `DELETE`, `NOOP`)로 의미 수준에서 해소한다.
- **요약·압축 방식**:
  - 대화 창(window)을 LLM 추출 프롬프트에 통과시켜 원자적 사실(atomic facts)만 뽑아 저장하고, 기존 메모리와 비교해 갱신·삭제한다.
- **맥락 주입 방식**:
  - MCP 도구로 명시적 조회·저장을 제공하며, 클라이언트 연동 시 관련 메모리를 배경 맥락으로 자동 주입한다. 로컬 웹 UI(`localhost:3000`)에서 저장된 기억을 열람·삭제할 수 있다.
- **mneme에 가져올 점**:
  1. **선호/상태 변경 시 갱신·무효화 개념**: mneme는 원본을 삭제하지 않지만(D8), Compact 요약이 쌓일 때 "예전 선호가 새 선호로 바뀌었다"는 사실을 `summary`에 반영(또는 `supersedes` 메타 필드)하지 않으면 모순된 맥락이 주입될 수 있다.
  2. **MCP 허브 패턴**: 여러 로컬 에이전트(CLI·IDE·데스크톱)가 하나의 표준 MCP 인터페이스로 같은 맥락을 읽고 쓰는 구조는 mneme `04` 설계와 잘 맞는다.
- **mneme에서 피할 점**:
  - PostgreSQL + Qdrant + Docker 상시 구동은 mneme의 경량 SQLite·클라우드 폴더 목표에 비해 너무 무겁다.
  - 매 입력마다 LLM을 호출해 `ADD/UPDATE/DELETE`를 판정하면 비용·지연이 크고 원본 프롬프트 말투가 소실된다. mneme의 "원본 append-only 적재 후 주기적 Compact"가 낫다.

---

### 2.3 Letta (MemGPT) 메모리 계층

- **출처**: **[공식]** [letta-ai/letta](https://github.com/letta-ai/letta), [Letta Memory 문서](https://docs.letta.com/guides/agents/memory/), [Compaction 문서](https://docs.letta.com/guides/agents/compaction/)
- **라이선스**: Apache 2.0
- **저장 구조**:
  - OS 가상 메모리(RAM vs 디스크)에 빗대어 3계층으로 나눈다:
    1. **Core Memory**: 매 턴 시스템 프롬프트에 직접 들어가는 소형 블록(`persona`, `human` 등). 에이전트가 도구로 스스로 수정 가능.
    2. **Recall Memory**: 시간순 대화 메시지 전체 로그(검색 가능한 이력 DB).
    3. **Archival Memory**: 대용량 장기 기억(Vector/PostgreSQL). 에이전트가 명시적 검색/삽입 도구로만 접근.
- **동기화 방식(충돌 처리)**:
  - 에이전트 런타임 서버가 상태를 중앙 관리한다. 오프라인 다중 기기 동기화 모델은 다루지 않는다.
- **요약·압축 방식**:
  - 컨텍스트 창 한계에 가까워지면 `compaction_settings`(`all`, `sliding_window` 등 모드, 요약 전용 모델 지정, 문자 길이 제한)에 따라 오래된 메시지를 요약해 남기고 원문은 Recall/Archival로 내린다.
- **맥락 주입 방식**:
  - **Core Memory는 무조회 상시 주입**, **Recall·Archival은 필요할 때 도구 호출**로 불러와 토큰 낭비를 막는다.
- **mneme에 가져올 점**:
  1. **Core(상시 주입) vs Recall/Archival(온디맨드 조회) 계층 분리**: mneme 로더도 매번 최근 레코드 N건과 요약본을 통째로 넣기보다, "항상 앞단에 붙이는 짧은 Core 요약(말투·핵심 프로필)"과 "필요 시 검색해 꺼내는 최근/과거 레코드"를 구분하면 토큰 효율이 높아진다.
  2. **`compaction_settings`의 모델·모드 분리**: Compact 수행 시 요약용 경량 모델 지정 및 실패 시 길이 클리핑 같은 안전장치를 `02`에 명시할 수 있다.
- **mneme에서 피할 점**:
  - 에이전트가 Core Memory를 매 턴 자율 수정하도록 맡기면 잦은 쓰기와 요약 드리프트가 생긴다. mneme는 사용자 프롬프트 원문 보존과 정착 구간(settling window, D9) 기반의 보수적 Compact가 더 안전하다.

---

### 2.4 Claude · ChatGPT의 메모리·대화 내보내기

- **출처**: **[공식]** [OpenAI Data Export 안내](https://help.openai.com/en/articles/7260999-how-do-i-export-my-chatgpt-history-and-data), [Anthropic Privacy / Export 안내](https://support.claude.com/en/articles/9450526-how-can-i-export-my-data) / **[2차]** [ChatGPT vs Claude export JSON 구조 비교](https://portable-ai-memory.org/), [ChatGPT `mapping` 트리 순회 구조](https://chatshellexport.com/blog/chatgpt-export-format-explained)
- **라이선스**: 사유(Proprietary SaaS)
- **저장 구조**:
  - **ChatGPT `conversations.json`**: 메시지 편집·재생성 분기를 보존하기 위해 `mapping` 딕셔너리(노드 ID → `parent`, `children`, `message`)와 활성 말단 포인터 `current_node`로 구성된 **DAG/트리 구조**를 쓴다.
  - **Claude `conversations.json`**: 대화 객체 안에 `chat_messages` **선형 배열**(`uuid`, `sender`, `created_at`, `content`)로 비교적 단순하게 내보내며, 프로젝트·메모리는 별도 파일(`projects.json`, `memories.json` 또는 설정 화면)로 분리된다.
  - 두 플랫폼 모두 표준 데이터 내보내기 ZIP에 "추출된 Memory 항목"이 항상 깔끔하게 통합 포함되지는 않아, 사용자가 메모리 설정 화면에서 복사하거나 추출 프롬프트로 옮기는 우회가 널리 쓰인다.
- **동기화 방식(충돌 처리)**: 벤더 서버 중앙 동기화(사용자 기기 간 파일 충돌 없음).
- **요약·압축 방식**: 플랫폼 내부에서 사용자 선호·사실을 별도 메모리 목록으로 추출·관리한다(세부 알고리즘 비공개).
- **맥락 주입 방식**: 시스템 프롬프트 영역에 저장된 메모리/Custom Instructions를 매 대화 시작 시 자동 주입한다.
- **mneme에 가져올 점**:
  1. **기존 대화 백업(Export ZIP) 일괄 수집 경로**: 웹/모바일에서 수동 공유하기 전의 과거 맥락을 채우려면 ChatGPT/Claude `conversations.json` 임포터가 매우 유용하다. 이때 ChatGPT의 `mapping` 트리는 `current_node`에서 `parent`를 역추적해 선형화하는 규칙이 필요하다.
  2. **분리된 메모리와 대화의 통합**: 벤더 플랫폼은 대화 이력과 메모리 항목이 따로 놀아 이식이 어렵다. mneme가 대화 원문(`record`)과 압축 요약(`summary`)을 동일 DB·표준 스키마에 두는 설계는 옳다.
- **mneme에서 피할 점**:
  - 벤더 플랫폼처럼 메모리가 플랫폼 안에 갇혀 내보내기가 불완전한 구조는 피해야 한다(`inbox` JSONL과 SQLite로 완전한 로컬 소유권 유지).

---

### 2.5 Obsidian Sync · Logseq 동기화 충돌 처리

- **출처**: **[공식]** [Obsidian Sync Troubleshoot](https://obsidian.md/help/sync/troubleshoot), [Logseq Sync & Conflicts 문서](https://docs.logseq.com/#/page/sync)
- **라이선스**: Obsidian: 사유(개인 무료, 상업 유료) / Logseq: AGPL-3.0
- **저장 구조**:
  - **Obsidian**: 일반 디렉토리와 표준 `.md` 파일(YAML frontmatter + `[[wikilink]]`).
  - **Logseq**: 블록 기반 아웃라이너 `.md`/`.org` 파일(블록 UUID·들여쓰기 구조, DB 버전 병행 중).
- **동기화 방식(충돌 처리)**:
  - **Obsidian Sync**: E2EE 자체 동기화. 텍스트 파일 충돌 시 `diff-match-patch`로 자동 병합하거나, 설정에 따라 `원본명 (Conflicted copy 기기명 YYYYMMDDHHMM).md` 충돌 사본을 생성한다. 버전 이력(30일+)을 보관하며, **외부 클라우드 드라이브와 동시 사용 금지**를 공식 경고한다.
  - **Logseq**: 자체 동기화(블록 단위 조정) 외에 Git·Syncthing·iCloud 사용이 많다. 충돌 시 `.sync-conflict` 파일이 생기거나 블록 트리가 꼬일 수 있어, 내부에 **`.bak/` 롤링 백업**, **`.recycle/` 휴지통**, 수동 복구 후 **Re-index** 기능을 둔다.
- **요약·압축 방식**: 기본 제공 없음.
- **맥락 주입 방식**: 별도 플러그인·MCP 연동으로 외부 AI에 제공.
- **mneme에 가져올 점**:
  1. **롤링 백업(`.bak`)과 휴지통 안전장치**: Logseq처럼 `rebuild`나 스냅샷 교체 직전 기존 로컬 작업 DB를 즉시 지우지 않고 직전 1~2세대를 `.bak`으로 잠깐 보관하면, 재구성 실패 시 즉시 복구할 수 있다.
  2. **충돌 사본 허용 + 경고**: Obsidian Sync의 `Conflicted copy`처럼 클라우드 드라이브마다 충돌 파일명 규칙이 다르다는 점은 mneme D2(정규식 화이트리스트)와 D5(inbox 충돌 사본 합집합 적재)가 이미 잘 반영하고 있다.
- **mneme에서 피할 점**:
  - 텍스트 파일에 `diff-match-patch` 자동 병합을 거는 방식은 JSONL 줄 구조를 깨뜨리거나 중복 줄을 반쪽만 섞을 위험이 있다. mneme의 "기기별 파일 분리 + 합집합 멱등 적재"(D3·D5)가 훨씬 안전하다.

---

### 2.6 그 밖의 선행 사례 (3개)

#### (1) Simon Willison의 `llm` (`logs.db`)
- **출처**: **[공식]** [simonw/llm](https://github.com/simonw/llm), [LLM Logging 문서](https://llm.datasette.io/en/stable/logging.html)
- **라이선스**: Apache 2.0
- **저장 구조**: 로컬 SQLite `logs.db`에 `conversations`, `responses`, `schemas` 테이블과 최신 버전의 `threads`/`turns`/`messages`/`parts`(content-addressed), 그리고 전문 검색용 **`responses_fts`(FTS5)** 가상 테이블을 둔다. `llm logs path`로 위치를 확인한다.
- **동기화 / 요약 / 맥락 주입**: 동기화·요약 기능은 없으며, `-c` 옵션으로 직전 `conversation_id`를 이어받거나 `llm logs -q`로 과거 기록을 검색한다.
- **mneme에 가져올 점 / 피할 점**:
  - **가져올 점**: 단일 SQLite 파일에 `conversations`·`responses`를 정규화해 두고 `FTS5` 가상 테이블을 파생 인덱스로 붙이는 단순한 스키마 설계. (단, FTS5는 재구성 가능한 파생물임을 명확히 해야 함).
  - **피할 점**: 다중 기기 동기화 고려 없이 단일 로컬 파일에 직접 쓰므로 클라우드 폴더 배치 시 바로 충돌·손상된다.

#### (2) Basic Memory (`basicmachines-co/basic-memory`)
- **출처**: **[공식]** [basicmachines-co/basic-memory](https://github.com/basicmachines-co/basic-memory), [Basic Memory 문서](https://docs.basicmemory.com/)
- **라이선스**: AGPL-3.0
- **저장 구조**: 사용자가 읽고 편집할 수 있는 **로컬 Markdown 파일이 진실의 원천**이고, **SQLite(FTS5 포함)는 파생 운영 인덱스**다. 업데이트·인덱스 손상 시 `basic-memory reset --reindex`로 Markdown에서 SQLite를 다시 만든다.
- **동기화 / 요약 / 맥락 주입**: 파일 기반이라 Git/클라우드 동기화가 가능하고, MCP 도구로 관계 그래프와 노트를 AI에게 주입한다.
- **mneme에 가져올 점 / 피할 점**:
  - **가져올 점**: "텍스트 파일(진실의 원천) → SQLite(파생 인덱스) + `--reindex` 명령" 패턴이 mneme D11(`inbox` → `mneme rebuild`)과 일맥상통한다. 인덱스 스키마 버전이 바뀔 때 마이그레이션 대신 `rebuild`로 해결하는 운영 단순성을 참고할 만하다.
  - **피할 점**: AGPL-3.0 라이선스 코드 참조·차용 시 라이선스 전염성 주의(mneme는 아이디어만 참고). 또한 Markdown 양방향 편집을 허용하면 파싱 오류가 잦지만, mneme는 기계가 쓰는 append-only JSONL이므로 이 문제가 없다.

#### (3) `claude-mem` (`thedotmack/claude-mem`)
- **출처**: **[공식]** [thedotmack/claude-mem](https://github.com/thedotmack/claude-mem), [claude-mem 문서](https://docs.claude-mem.ai/)
- **라이선스**: Apache 2.0
- **저장 구조**: `~/.claude-mem/claude-mem.db` 로컬 SQLite + `FTS5` 인덱스에 세션, 관찰(observations), 요약을 저장한다.
- **동기화 / 요약 / 맥락 주입**:
  - **수집**: Claude Code 생애주기 훅(`SessionStart`, `UserPromptSubmit`, `PostToolUse`, `Stop`, `SessionEnd`)으로 가로채어 백그라운드 워커가 AI 요약 압축을 수행한다.
  - **맥락 주입(핵심)**: **3계층 점진적 공개(Progressive Disclosure)** MCP 도구를 쓴다:
    1. `mem_search`(인덱스: ID·시각·제목·토큰 수만 ~50~100토큰/건으로 훑기)
    2. `timeline`(맥락: 선택 ID 전후 시간축 흐름만 조회)
    3. `get_observations`(상세: 필요한 ID의 본문만 가져오기)
- **mneme에 가져올 점 / 피할 점**:
  - **가져올 점**: 훅 기반 자동 수집과 **3계층 점진적 공개(인덱스 → 타임라인 → 상세)** 검색 패턴. 컨텍스트 창을 아끼면서 과거 DB(`agent{N-1}.db` 포함)까지 필요할 때만 깊게 파고들 수 있다.
  - **피할 점**: 상시 백그라운드 워커(Bun)가 매 도구 호출마다 AI 요약을 돌리는 구조는 과도하다. mneme의 배치/정착 구간 Compact가 더 예측 가능하다.

---

## 3. mneme `00`·`01~04`에 제안할 변경 목록

> 아래는 조사 결과를 바탕으로 총괄(Claude)에게 제안하는 개선안이며, 반영 여부는 총괄이 결정한다.

| # | 대상 문서 | 제안 내용 | 근거 도구 | 기대 효과 / 이유 |
|---|---|---|---|---|
| **P1** | `00` (D11·D15) / `01` | **운영·복구 CLI 계약을 `status` / `verify` / `rebuild` / `doctor`로 세분화**하고, `rebuild`·스냅샷 교체 직전 로컬 작업 DB의 직전 사본을 `.bak`으로 잠깐 보관한 뒤 검증 후 삭제하는 규칙 추가 | Atuin(`atuin store status/verify/purge/rebuild`), Basic Memory(`reset --reindex`), Logseq(`.bak/`) | 스냅샷 유실·스키마 변경·부분 손상 시 안전하게 복구하고, 사용자/에이전트가 상태를 즉시 진단할 수 있음 |
| **P2** | `00` (D9) / `02` / `04` | **맥락 로딩을 2단계(상시 Core + 온디맨드 3계층 점진적 공개)로 분리** 제안: ① 항상 주입하는 짧은 Core 요약(말투·핵심 선호 + 최신 summary), ② MCP 조회 시 `search(인덱스·토큰수)` → `timeline` → `get_records(상세)` | Letta(Core vs Recall/Archival), claude-mem(3-layer Progressive Disclosure) | 매 턴 불필요한 토큰 소모를 줄이고, 필요할 때만 과거 보관 DB(`agent{N-1}.db`)까지 정확히 조회 가능 |
| **P3** | `00` (D8·D14) / `02` | **Compact 요약의 선호 변경·모순 해소 규칙 보완**: `summary` 레코드의 `meta_json`에 `supersedes`(대체한 이전 요약 ID) 또는 유효 시점 메타를 선택적으로 남기고, 요약 프롬프트에 "최신 선호가 과거 선호를 덮어쓸 때 최신 기준을 명시" 규칙 추가 | Mem0/OpenMemory(`ADD/UPDATE/DELETE`), Letta(`compaction_settings`) | 원본은 불변(D8)으로 두면서도, 시간이 지나 취향·작업 환경이 바뀌었을 때 옛 요약과 충돌하는 맥락 주입을 방지 |
| **P4** | `01` / `03` | **로컬 작업 DB(및 발행 스냅샷)에 `FTS5` 파생 전문 검색 테이블 선택 포함** 및 `meta_json`에 `parent_id`/`turn_index` 선택 필드 정의 | Simon Willison `llm`(`logs.db`, `responses_fts`), ChatGPT(`mapping` 트리), claude-mem(`FTS5`) | inbox JSONL은 단순 append를 유지하면서도, 로컬 DB에서 키워드 기반 맥락 검색과 대화 스레드·분기 추적이 가능해짐 |
| **P5** | `04` | **외부 대화 내보내기(ChatGPT·Claude `conversations.json`) 일회성 임포터** 인터페이스 추가(`meta_json.via = chatgpt_export \| claude_export`, ChatGPT `mapping` 트리는 `current_node` 역추적으로 선형화) | Claude·ChatGPT Export 구조 | 신규 설치 사용자가 과거 AI 대화 맥락을 초기 콜드 스타트 없이 바로 `inbox`로 이관 가능 |
| **P6** | `00` / `03` / `04` | **수집 단계 민감정보(API 키·토큰·비밀번호) 마스킹(redaction) 규칙 및 클라우드 평문 저장 주의 명시** | Atuin(E2EE 분리), Obsidian Sync(자체 E2EE) | mneme는 일반 클라우드 드라이브(평문)를 쓰므로, 실수로 입력한 시크릿이 모든 기기에 평문 복제되는 위험을 수집 경계에서 차단 |
