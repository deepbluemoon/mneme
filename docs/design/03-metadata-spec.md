# 03. 레코드와 DB 메타데이터 규격

[공통 결정 v3.2](00-decisions.md)에 따라 **inbox의 원본과 writer의 event line이 진실의 원천**이다. [수집 봉투](04-ingest-interface.md)는 원본만 받는다. writer는 동기화 밖 OS 앱 데이터 경로의 작업 DB에 레코드와 DB 메타 한 행을 구성한다. 동기화 폴더에는 닫힌 스냅샷만 DB로 발행한다. 아래 타입은 논리 타입이다.

## 1. 저장 위치를 정하는 기준

| 용도 | 위치 | 판단 예 |
|---|---|---|
| 동일성 검사, 필터, 정렬, 집계, 관계 추적 | 개별 컬럼 | 중복 검사는 `id`, 세션 조회는 `session_id`, 토큰 합산은 `token_count`를 쓴다. |
| 활성·보관 판정 | 발행된 파일명 목록 | N+1이 있으면 N은 보관이다. |
| Compact 상한, 롤오버 계산 | DB 메타와 로컬 작업 DB 실측값 | 커밋 후 횟수와 본체 크기를 확인한다. |
| 원문과 요약 본문 | 공통 `content` 컬럼 | 가변 속성을 해석하지 않고도 본문을 읽고 토큰을 셀 수 있다. |
| 채널별 속성과 요약 생성 정보 | `records`의 개별 컬럼 | 봉투와 writer 이벤트의 메타데이터를 적재 시 컬럼에 옮긴다(D26). |

봉투와 writer 이벤트의 `meta_json`은 JSONL에 보존한다. `records`에는 메타데이터를 아래 컬럼에 적재하고, 버전은 적재 시 해석에만 쓴다. 모르는 키가 있으면 해당 줄을 격리한다. 기존 DB에는 스키마를 소급 적용하지 않는다.

### 결과 파일(D28)

`outputs(session_id, project, root, path, agent, first_at, last_at, edits, deleted_at)`의 키는 `(session_id, root, path)`다. Claude Code의 Write·Edit·MultiEdit·NotebookEdit과 Codex의 FileChange에서 경로만 뽑아 `inbox/<device>/outputs/`에 변경 묶음으로 보존한다. 적재와 재구성은 첫·마지막 변경 시각과 삭제를 제외한 편집 횟수를 집계한다. 이미 수집한 도구 호출이 나중에 실패로 확인되면 같은 작업 ID에 `tool_result_error`를 남겨 집계에서 제외한다. 삭제와 이동은 옛 경로의 `deleted_at`에 마지막 삭제 시각을 남긴다. 이동 대상은 새 행으로 저장하고 재생성하면 삭제 시각을 비운다. `root`는 worktree·저장소 루트(Git 정보가 없으면 세션 cwd)인 `project`, 홈 디렉터리인 `home`, `/tmp`·`/private/tmp`·`$TMPDIR`인 `tmp` 중 가장 구체적인 기준이다. 작업 부산물도 기준별 상대경로로 저장하며 어디에도 속하지 않는 경로는 제외한다.

Compact는 대상 세션에서 `first_at` 또는 `last_at`이 같은 DB의 직전 요약이 덮은 마지막 원본 시각보다 늦고 이번 마지막 대상 원본 시각과 같거나 이른 경로를 포함한다. DB의 첫 회차에는 하한이 없다.

### 출처 연결(D29)

`dispatches(session_id, agent, created_at, content_sha256)`는 에이전트가 다른 에이전트로 보낸 글의 해시만 둔다(원문은 저장하지 않음, 유일 키 `(session_id, content_sha256, created_at)`). 후보는 Claude Code `Bash` 명령, Codex 셸 명령(rollout `function_call`·`local_shell_call`·`custom_tool_call(name=exec)`, 이력 DB `commandExecution`)의 인자와 `Agent`·`Task`의 `prompt`다. 비밀값은 원래 명령 문맥에서 먼저 가린 뒤 나눈다. 다시 나누는 것은 셸 래퍼(`bash`·`sh`·`zsh`의 `-c`·`-lc`) 스크립트 하나뿐이다. 출력만 하는 명령(`echo`·`printf`·`cat`·`print`)의 인자와 리디렉션(`>`·`>>`·`<`) 대상은 뺀다(그 뒤 인자는 남긴다). `"$(cat <<'EOF' … EOF)"` 꼴은 heredoc 본문을 후보로 쓴다. 공백을 한 칸으로 줄인 20자 이상 글을 `inbox/<device>/dispatches/<db_n>-<uuid7>-<sha>.json` 봉인 묶음으로 남긴다(outputs와 같은 방식). 깨진 묶음과 UTF-8로 쓸 수 없는 행은 격리한다(D17). records에는 입력의 같은 해시 `norm_sha256`, 출처 연결 전 actor인 `base_actor`(원본과 보강으로 정함), `dispatched_by`, `fanout`을 둔다. 출처 연결은 묶음의 `db_n`과 입력이 있는 DB 번호가 같을 때만 쓴다. 활성 DB는 적재할 때마다 그 번호의 묶음 전체로 다시 계산하므로 적재 순서와 상관없다. 보관 DB는 다시 계산하지 않고(D2·D8), rebuild는 그 DB의 rollover 이벤트보다 먼저 만든 묶음만 쓴다. 입력 해시가 **다른** 세션의 dispatch와 같고 dispatch 시각부터 10분 안이면 `dispatched_by`에 보낸 세션 id(가장 가까운 dispatch)를 넣고 `actor`를 `orchestrator`로 한다. 근거 묶음이 사라지거나 손상되면 `dispatched_by`를 비우고 `actor`를 `base_actor`로 되돌린다. `fanout`은 앞뒤 10분 안에 같은 해시를 입력한 다른 세션 수로, 점수만 남기고 actor는 바꾸지 않는다. id 충돌 비교는 `base_actor`로 하므로 출처 연결이 정상 원본을 격리하지 않는다.

## 2. 레코드 공통 컬럼

`record`는 원본, `summary`는 같은 DB에서 Compact로 생성한 요약이다. 표의 ‘없음’은 컬럼 값이 비어 있어야 한다는 뜻이다. 시각은 모두 UTC 밀리초 문자열(`YYYY-MM-DDTHH:mm:ss.SSSZ`), UUIDv7은 소문자 하이픈 표기로 저장한다. 플래그는 정수 0 또는 1이다.

| 컬럼 | 타입 | record / summary 필수 여부 | 값 예시와 의미 |
|---|---|---|---|
| `id` | UUIDv7 | 필수 / 필수 | `019b76da-a800-7001-8000-000000000001`. 원본은 클라이언트, 요약은 writer가 한 번 발급한다. |
| `kind` | 열거 문자열 | 필수 / 필수 | `record` / `summary`. writer가 정한다. |
| `created_at` | UTC 시각 | 필수 / 필수 | `2026-01-01T00:00:00.000Z`. 발화 시각 / 요약 생성 시각 |
| `ingested_at` | UTC 시각 | 필수 / 필수 | `2026-01-01T00:00:04.123Z`. writer가 최초 적재를 확정해 이벤트에 남긴 시각 |
| `source` | 열거 문자열 | 필수 / 없음 | `cli`, `app`, `mobile`, `web` 중 하나. 발화 채널 |
| `actor` | 열거 문자열 | 필수 / 없음 | `user`, `orchestrator`, `unknown` 중 하나(D28) |
| `session_id` | 문자열 | 필수 / 조건부 | `chat-42`. 요약은 모든 대상, 이어 붙인 이전 summary(N−1 포함), 함께 실린 작업 방식 지침의 출처가 모두 같은 한 세션일 때만 그 값을 기록한다. 아니면 비우고 compact 이벤트에 `multi_session: true`를 남겨 세션 전용 조회에서 뺀다(D32 ②). |
| `device_id` | 문자열 | 필수 / 필수 | `bridge-01`. 원본은 수신 inbox 소유자, 요약은 생성한 writer |
| `epoch` | 0 이상 정수 | 필수 / 필수 | `4`. 최초 적재 또는 요약 생성 당시 writer의 lease 세대. 재생하거나 원본에 요약을 연결해도 유지한다. |
| `content` | 비어 있지 않은 문자열 | 필수 / 필수 | 원본 `결론부터 알려 줘.` / 요약 `결론을 먼저 제시하는 답변을 선호함.` |
| `token_count` | 0 이상 정수 | 필수 / 필수 | `12`. writer가 해당 행의 본문을 기준으로 산출한다. 요약은 요약문 자체의 값이다. |
| `compacted` | 플래그 | 필수 / 필수 | 원본은 최초 `0`, 요약 반영 시 `1`. 요약은 `0` 고정 |
| `summary_id` | UUIDv7 | 조건부 / 없음 | `019b76db-9260-7010-8000-000000000002`. 원본이 `compacted = 1`일 때만 필수이며 같은 DB의 요약을 가리킨다. |
| `compact_no` | 1 이상 정수 | 없음 / 필수 | `2`. 해당 DB에서 이 요약을 만든 Compact 회차 |
| `work_date` | 텍스트 `YYYY-MM-DD` | 원본 필수 / 요약 없음 | created_at을 기기 로컬 시간대로 바꾼 날짜(D25). |
| `project` | 텍스트 | 선택 | `meta_json.project`에서 옮김. 작업 폴더의 저장소 이름, worktree는 원래 저장소(D25). |
| `agent` | 텍스트 | 선택 / 없음 | 원본 봉투 `agent.name`. 예를 들어 `claude-code`, `codex`, `claude-ai`, `chatgpt`. |
| `via` | 열거 문자열 | 선택 / 없음 | 수집 경로. 허용값은 4절을 따른다. |
| `cwd` | 텍스트 | 선택 / 없음 | 수집 시 작업 경로. |
| `prompt_id`, `permission_mode`, `agent_type`, `turn_id`, `target`, `mode` | 텍스트 | 선택 / 없음 | 봉투의 `agent` 객체에서 같은 이름의 키를 옮긴다. |
| `turn_origin`, `prompt_source`, `originator`, `thread_source` | 텍스트 | 선택 / 없음 | Claude Code와 Codex의 출처 원값. `thread_source`는 Codex `threads.source`에서 가져온다. |
| `is_sidechain` | 정수 | 선택 / 없음 | Claude Code의 참은 1, 거짓은 0, 미제공은 NULL. |
| `model` | 텍스트 | 선택 / 선택 | 원본의 `agent.model` 또는 Compact가 사용한 모델 식별자. |
| `redacted` | 텍스트 | 선택 / 없음 | 가림 종류를 이름순으로 정렬하고 개수를 붙인다. 예를 들어 `api_key:1,token:2`. |
| `tags` | 텍스트 | 선택 / 선택 | 4절의 태그 배열을 CSV 한 레코드로 저장한다. 쉼표와 따옴표는 CSV 인용 규칙을 적용한다. |
| `intent` | 텍스트 | 선택 / 선택 | 4절의 의도. |
| `work_style` | 텍스트 | 없음 / 선택 | Compact가 기록한 작업 방식 지침. |
| `supersedes` | 텍스트 | 없음 / 선택 | 대체한 summary UUIDv7 목록을 쉼표로 연결한다(D19). |
| `prompt_version` | 텍스트 | 없음 / 선택 | Compact 지시문 버전. |

- **조회 순서**는 최근 원본부터 `created_at`, `id` 내림차순이다. 늦게 들어온 과거 발화도 발화 시각으로 배치한다. 미압축 원본은 `kind = record`와 `compacted = 0`을 함께 검사한다. 지연 적재 때문에 마지막 요약 시각만으로 대상을 잘라내면 안 된다.
- **Compact 한 회**에서 writer는 활성 DB의 미압축 원본 중 `created_at < 현재 시각 − 정착 구간`인 것만 선택한다(기본 24시간). 이미 요약된 구간에 늦게 온 원본은 다음 Compact에서 별도로 요약한다. 과거 요약을 바꾸거나 원본을 삭제하지 않는다. 회차마다 프로젝트별 요약을 만들고 같은 `compact_no`를 공유하며 [5절](#5-writer의-event-line)에 따라 프로젝트마다 한 줄씩 기록한다(D32 ①).
- **Core 순서(D32 ④)**는 작업 방식 지침 → 프로젝트별 최신 유효 summary(그 프로젝트에 원본이 가장 최근에 들어온 순서) → 남은 예산의 최근 원본이다. 요약과 원본을 시간순으로 섞어 담지 않는다.
- **backfill**은 활성 DB에 자체 `kind = summary` 행이 없을 때 적용한다(D9). 단, 별칭을 `--undo`로 풀어 다시 보이게 된 옛 이름 요약(`alias_sources`의 restored)은 활성 요약이 있어도 함께 backfill한다(loader.py:566-575, 590-592). 직전 DB 하나의 유효 summary를 Core 예산 안에서 고른다: 현재 프로젝트는 전체 본문(넘치면 최신 구간), 다른 프로젝트는 메타데이터 절만(D37④). 유효한 `work_style`도 보완한다. 활성 DB에 복제하거나 건수를 늘리지 않는다. 여러 세션을 합친 요약을 특정 세션 전용 조회에 포함하지 않는다. 이어 붙인 summary는 이전 summary, 새 대상, 함께 실린 작업 방식 지침의 출처가 모두 같은 한 세션일 때만 그 세션을 갖고, 아니면 여러 세션 요약으로 본다(D32 ②). 활성 DB의 미압축 원본이 Core의 최근 작업 기록 칸을 다 채우지 못하면 직전 DB 하나의 미압축 원본을 같은 세션 필터와 최신순으로 모자란 만큼 보완한다(02).

## 3. DB 메타 컬럼

최초 생성과 롤오버 이벤트의 값으로 한 행을 초기화한다. 크기와 횟수 한도는 생성 시 설정값을 저장하고 해당 파일에서는 저장값을 적용한다. 이후 설정 변경은 다음 파일부터 반영한다.

| 컬럼 | 타입 | 필수 여부 | 값 예시와 의미 |
|---|---|---|---|
| `db_n` | 0 이상 정수 | 필수 | `0`이면 `agent0.db`. 파일명과 대조한다. |
| `created_at` | UTC 시각 | 필수 | `2026-01-01T00:00:00.000Z`. 파일 초기화 시각 |
| `epoch` | 0 이상 정수 | 필수 | 해당 DB에 반영한 writer 이벤트의 최대 세대. 현재 쓰기 권한은 락에서만 확인한다. |
| `compact_count` | 0 이상 정수 | 필수 | 최초 `0`. 해당 N에서 유효한 `compact` 이벤트의 서로 다른 `compact_no` 수(실행 횟수, D32)다. |
| `max_compact` | 1 이상 정수 | 필수 | 기본 `2`(D9). `compact_count`가 이 값에 도달하면 다음 Compact를 시작하지 않고 롤오버한다. |
| `max_size_bytes` | 1 이상 정수 | 필수 | 기본 50 MB(`50000000` 바이트). 커밋 후 DB 본체의 실제 바이트 수가 이 값을 초과하면 롤오버한다. |
| `archived` | 플래그 | 필수 | 최초 `0`, 보관 시 `1`. 보관 뒤에는 읽기 전용이다. |
| `archived_at` | UTC 시각 | 조건부 | `2026-01-08T10:15:30.000Z`. 보관 시에만 필수이며 `archived`와 함께 갱신한다. |
| `creator_version` | 텍스트 | 선택 | 초기화·전환 이벤트의 `meta_json.creator_version`에서 옮긴다. |

D2에 따라 발행 목록에서 `^agent(0|[1-9][0-9]*)\.db$`에 완전히 일치하는 파일만 숫자로 비교한다. 최대 N이 활성이고 `agent{N+1}.db`가 발행되면 N은 보관이다. 옛 DB를 열 필요가 없다. DB 충돌 사본·스텁은 경고 후 제외한다. 내부 `archived`와 `mneme.json` 캐시는 이 판정을 바꾸지 않는다. 새 DB는 횟수와 보관 표시를 0으로 시작한다. 크기는 로컬 작업 DB 본체만 재고 하트비트와 파일 지문은 DB 메타에 넣지 않는다.

## 4. meta_json 버전 1

아래는 원본 봉투와 writer 이벤트의 객체 내부 키다. 선택 키에 값이 없으면 생략한다. 바이트 제한은 문자열을 JSON에서 디코딩한 뒤 UTF-8로 센다. 외부에서 받는 전체 객체의 제한은 [04의 입력 검증](04-ingest-interface.md#1-표준-봉투)도 적용한다.

| 적용 대상 | 키 | 타입 | 필수 여부 | 예시와 의미 |
|---|---|---|---|---|
| 공통 | `version` | 양의 정수 | 필수 | `1`. 이 객체의 해석 규칙 |
| record, summary | `tags` | 문자열 배열 | 선택 | `["문체","기획"]`. 중복 없이 최대 32개, 항목당 1~64바이트 |
| record, summary | `intent` | 문자열 | 선택 | `"답변 형식 지정"`. 1~1024바이트 |
| record | `via` | 열거 문자열 | 선택 (v4: 모바일 OS 구분 안 함) | `transcript`, `export`(내보내기 ZIP), `shortcut`, `http_shortcuts`, `mcp`, `pwa` 중 하나. [04의 모바일 경로](04-ingest-interface.md#3-모바일웹-접수)를 따른다. |
| record | `timestamp_source` | 열거 문자열 | 선택 | `cursor_composer`. Cursor 가져오기에서 composer의 생성 시각을 대신 썼음을 표시한다. |
| record | `agent` | 객체 | 선택 | `{"name":"editor","mode":"review"}`. 에이전트가 정하는 속성 |
| record | `redacted` | 객체 | 가림 발생 시 필수 | 종류별 양의 정수 개수. 예를 들어 `{"token":1,"home_path":2}`처럼 기록한다. 종류는 `api_key`, `token`, `password`, `private_key`, `home_path`다(D16). |
| summary | `work_style` | 문자열 | 선택 | 작업 방식 지침, 1~1024 UTF-8 바이트. |
| summary | `project` | 문자열 | 선택 | 압축 단위 프로젝트(D32). 원본에 `project`가 없으면 `(기타)`. 없는 옛 이벤트는 프로젝트 없는 summary로 재생한다. |
| summary | `supersedes` | UUIDv7 배열 | 선택 | 대체하는 이전 summary의 ID 목록. 중복 없이 기록한다. 최신 선호가 이전 선호를 덮을 때 새 요약에 최신 기준을 명시하고 원본과 과거 summary는 유지한다(D19). |
| summary | `model` | 문자열 | 선택 | `"local-small"`. 생성 모델 식별자 |
| summary | `prompt_version` | 문자열 | 선택 | `"compact-v8-ko"`. 요약에 사용한 지시문 버전과 언어(D36) |
| DB 메타 | `creator_version` | 문자열 | 선택 | `"0.1.0"`. 파일을 생성한 소프트웨어 버전 |

옛 Compact 이벤트를 재생할 때 `style`은 문자열 여부를 검증한 뒤 생략한다. 이벤트의 요약과 대체 관계는 보존한다. 활성 DB에 옛 `style` 컬럼이 있으면 재구축이 필요하다.

예를 들어 회차 2의 Compact 이벤트에는 아래 객체를 기록하고, 적재 시 요약 행의 각 컬럼에 옮긴다. 대상 원본 목록은 해당 요약의 `id`를 `summary_id`로 가진 행에서 구한다. 시간 범위나 태그로 추정하지 않는다.

```json
{
  "version": 1,
  "tags": ["문체"],
  "model": "local-small",
  "prompt_version": "compact-v8-ko"
}
```

- 같은 버전에서 선택 키를 추가할 수 있다. 필수 키 추가, 타입 또는 의미 변경은 `version`을 올린다. 봉투의 `version`과 독립적이다.
- 원본 봉투의 `cwd`와 `project`는 각각 같은 이름의 컬럼으로 옮긴다. `agent`에서 지원하는 키는 `name`, `prompt_id`, `permission_mode`, `agent_type`, `model`, `turn_id`, `target`, `mode`, `turn_origin`, `prompt_source`, `is_sidechain`, `originator`, `thread_source`다. 원본 봉투와 writer 이벤트의 메타데이터에 모르는 키가 있으면 적재 시 해당 줄을 격리한다(D26). `mneme record`는 같은 허용 목록으로 기록 시점에 바로 거부한다(hook 경로는 거부하지 않고 적재 때 격리한다).
- 새 버전을 쓰기 전에 reader와 writer가 먼저 이전·새 버전을 읽을 수 있게 한다. 이전 버전은 읽을 때 해석하고 필요한 변환은 활성 DB에만 명시적으로 적용한다. 보관 파일을 일괄 수정하지 않는다.

## 5. writer의 event line

writer도 자기 발화를 먼저 [04의 원본 봉투](04-ingest-interface.md#1-표준-봉투)로 자기 inbox에 남긴다. 제어 정보는 같은 날짜별 JSONL에 별도 줄로 기록한다. 최상위 `event`가 있으면 내부 이벤트다. 수집 API는 이 형식을 거부한다. writer는 활성 번호와 lease를 재확인한 뒤 **이벤트 한 줄과 LF를 영속화하고 나서** 로컬 DB에 반영한다. 중단되면 같은 줄을 재생한다.

공통 필수 키는 `version`(정수 1), `event`(아래 열거값), `id`(writer가 한 번 발급한 이벤트 UUIDv7), `device_id`(writer inbox 소유자), `epoch`(해당 lease 세대), `db_n`(대상 번호), `created_at`(이벤트 확정 UTC 시각)이다. 이벤트의 기기와 inbox 소유자가 일치해야 한다. 추가 필드 타입은 2·3절을 따른다.

| `event` | 추가 필수 필드 | 재생 결과 |
|---|---|---|
| `init` | `max_size_bytes`, `max_compact`, `meta_json` | 최초 `db_n = 0`의 생성 시각·세대와 설정을 복원한다. |
| `ingest` | `record_id`, `source_device_id`, `content_sha256`, `token_count` | ID와 내용 해시가 일치하는 수신 원본을 찾아 도착 당시 활성 `db_n`에 넣는다. 행의 `device_id`는 수신 경로의 `source_device_id`, `ingested_at`은 이벤트 시각이다. 원본의 `created_at`은 유지한다. |
| `compact` | `compact_no`, `summary`, `compacted` | 아래와 같이 같은 N에 요약을 넣고 표시·연결·횟수를 함께 반영한다. |
| `reclassify` | `target_id`, `reason`, `action`(`exclude`·`include`) | 그 원본을 Core·압축·조회에서 가리거나(`exclude`) 되살린다(`include`). 원본 행은 그대로다. `mneme reclassify`(외부 가져오기·지시 표식 사본, D33⑧)와 `mneme forget`(사유 `user_forget`, `--undo`는 `include`, D34⑤)이 쓴다. |
| `project_alias` | `old`, `new` | 읽기와 압축에서 `old` 프로젝트를 `new`로 본다. `--undo`는 별칭을 푼다. 같은 이름의 이전 요약은 `supersedes`로 대체하고, 별칭으로 합쳐진 옛 이름 사슬만 `alias_sources`에 담는다(D37, compact.py:502-503, 620-636). |
| `rollover` | `next_db_n`, `max_size_bytes`, `max_compact`, `meta_json` | `next_db_n = db_n + 1`을 새 설정으로 생성한다. 이벤트 시각을 새 DB 생성 시각과 N의 `archived_at`에 쓴다. N+1을 먼저 발행하고 N의 보관 표시를 로컬에 반영해 닫힌 N을 다시 발행한다. |

`content_sha256`은 가림을 마친 봉투의 `content` 문자열을 UTF-8로 인코딩해 계산한 SHA-256의 소문자 16진수 64자리다. JSON 이스케이프와 줄 끝 LF는 포함하지 않는다. 재생 시 ID·수신 기기·내용 해시가 일치해야 한다.

Compact 직전 대상과 잔여 회차를 재검증한다. 요약과 표시는 **한 줄**로 묶는다. 예시는 첫 회차이며 실제 파일에서는 줄을 나누지 않는다.

```json
{"version":1,"event":"compact","id":"019b8127-6000-7001-8000-000000000003","device_id":"writer-01","epoch":4,"db_n":0,"created_at":"2026-01-03T00:00:00.000Z","compact_no":1,"summary":{"id":"019b8127-6000-7000-8000-000000000002","created_at":"2026-01-03T00:00:00.000Z","content":"결론을 먼저 제시하는 답변을 선호함.","token_count":12,"meta_json":{"version":1}},"compacted":["019b76da-a800-7001-8000-000000000001"]}
```

`summary`는 예시의 다섯 키가 필수다. `kind = summary`, `compacted = 0`, 세대·기기·회차와 적재 시각은 규칙과 이벤트에서 채운다. `compacted`는 같은 DB의 미압축 원본 UUIDv7을 중복 없이 담은 비어 있지 않은 배열이다. 이 원본들에서 공통 세션을 구한다. 요약 추가, 대상별 `compacted = 1`과 `summary_id = summary.id` 설정, `compact_count` 갱신을 로컬 트랜잭션 하나로 처리한다. 한 실행은 프로젝트마다 이벤트 한 줄을 쓰고 같은 `compact_no`를 공유한다(유일 제약 `(compact_no, project)`, D32). 선택 필드 `multi_session`(값은 `true`만)이 있으면 대상의 세션과 관계없이 summary의 `session_id`를 비운다(다른 세션의 이전 summary나 지침을 담은 경우).

교차 수집 중복은 `enrich` 이벤트로 남긴다. `db_n`과 `target_id`는 중복 판정 때 선택한 DB와 원본이고, `record_id`, `source_device_id`, `content_sha256`은 보강할 근거가 든 봉투를 가리킨다. 활성 DB는 즉시 보강하고 보관 DB는 재구성할 때만 반영한다. 재구성은 이벤트 순서대로 같은 행에 근거를 합친다.

### 재구성

`mneme rebuild`는 어느 기기에서든 지문과 스냅샷 없이 전체 inbox와 충돌 사본의 합집합을 읽는다. 원본과 이벤트를 각각 ID로 중복 제거하고 파일 도착 순서와 무관하게 0부터 번호순으로 생성 → 해당 N의 원본 배치 → 회차순 Compact → rollover를 재생한다. 요약 모델, 토큰 계산, 현재 시각·설정·파일 크기로 과거 결정을 다시 만들지 않는다. 같은 입력은 같은 행·연결·메타를 만든다. 발행은 유효한 writer만 한다.

- D12에 따라 `epoch`는 저장 루트 전체에서 단조 증가하며 N+1 락이 N 락의 값을 물려받는다. 경합은 루트 전역에서 높은 `epoch`, 동률이면 작은 `device_id` 순으로 판정한다. 같은 N에서 더 높은 순위의 `compact` 이벤트와 `compact_no`가 같거나 대상 원본이 겹치는 낮은 쪽 이벤트만 버린다. 버린 이벤트만 요약한 원본은 미압축으로 남긴다. 회차와 대상이 겹치지 않는 낮은 `epoch`의 정상 인계 전 회차는 유효하다. `compact_count`는 해당 N에서 유효한 `compact_no`의 고유 개수다. 같은 writer가 동일 작업을 재시도할 때는 이벤트 ID를 유지한다.
- 같은 원본 ID에 서로 다른 내용이 있어도 확정된 ingest 이벤트의 해시와 수신 기기로 원본을 선택한다. 일치하는 봉투가 없거나 후보가 여전히 여러 개면 그 원본 하나만 보류하고 나머지는 계속 재생한다. 해당 원본이 필요한 Compact는 참조가 확인될 때까지 적용을 보류한다.
- 원본만 있고 배치가 없으면 미처리 입력이다. 과거 전환 복원 후 writer가 현 활성 DB에 최초 적재한다. 예를 들어 N+1 발행 후 도착한 어제 발화는 재구성해도 N+1에 남는다.

## 6. 예외 처리 규칙

| 상황 | 처리 |
|---|---|
| 새 입력에 잘못된 JSON, 버전 누락, 알려진 키의 타입 오류, 다른 대상 전용 키 또는 컬럼명과 충돌하는 최상위 메타 키가 있음 | 봉투 전체를 거부한다.  |
| inbox 원본이나 Compact 이벤트에 적재할 수 없는 메타 키가 있음 | 해당 줄을 격리하고 다른 줄의 적재를 계속한다(D26). `mneme record --meta`로 들어온 경우는 inbox에 쓰기 전에 `unknown_meta_key`로 거부한다. |
| 저장된 객체가 손상됐거나 미래 버전임 | 해당 객체 해석과 재기록을 중단하고 행 ID 또는 파일 번호와 오류 유형을 남긴다. 정상 컬럼을 쓰는 조회는 계속한다. |
| 동일한 원본 `id`가 다시 도착함 | [04의 중복 검사](04-ingest-interface.md#5-적재와-재시도)에 따라 기존 행과 압축 관계를 유지한다. 도착 시각, 토큰 수, 회차를 바꾸지 않는다. |
| 토큰 계산 실패, 요약 생성 실패, 대상 변경 또는 커밋 실패 | 미계산 값을 0으로 대체하지 않는다. 이벤트 기록 전이면 재검증 후 재시도한다. 기록 후에는 ID와 반영 결과를 확인하고 미반영 이벤트만 재생한다. |
| 이벤트가 원본보다 먼저 도착하거나 회차·참조가 불완전함 | 참조가 필요한 원본이나 이벤트만 보류하고 나머지는 계속 재생한다. 경합으로 무효가 된 요약은 원본에 표시하지 않고 진단을 남긴다. 버린 이벤트로 생긴 `compact_no` 공백은 불완전·보류 사유가 아니다. |
| 메타 행 누락·중복, 파일 번호 불일치, 요약 연결 손상, 파일 크기 확인 실패 | 해당 파일에 대한 쓰기와 자동 전환을 멈추고 재동기화·점검을 요청한다. 임의 초기화하거나 이전 파일을 활성화하지 않는다. |
| 저장된 `compact_count`와 유효 회차 수 불일치 | 회차와 요약 연결을 검증한 뒤 유효 `compact_no`의 고유 개수로 복원한다. |
| 유효 회차 수(유효 `compact_no`의 고유 개수, D32)가 `max_compact`를 초과 | [02의 판정 규칙](02-rollover-compact.md#상태와-판정-순서)에 따라 유효 이벤트를 유지하고 추가 Compact 없이 전환한다. |
| 직전 DB가 없거나 조회할 수 있는 summary가 없음 | 활성 DB에서 읽은 맥락만 반환한다. 활성 원본이 칸을 다 채우지 못하면 직전 원본 보완(02 4단계)은 그대로 적용한다. backfill 조회 범위는 N−1까지다. |
| 직전 DB에 조회할 수 있는 summary가 있고 유효한 `work_style`이 없음 | 요약만 보완한다. |


## 사용자용 뷰 (D25)
`prompts(session_id, work_date, project, content)` — kind=record만, created_at 순.
