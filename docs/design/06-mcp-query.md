# 06. 로컬 MCP 서버와 맥락 조회

2단계 첫 작업은 한 기기에서 필요한 과거 기록을 찾고, 수집 어댑터가 없는 에이전트의 발화를 받는 것이다. [요구사항 1·4·5](../REQUIREMENTS.md), [공통 결정](00-decisions.md), [04 접수 규격](04-ingest-interface.md), [05 §6 조회 순서](05-skill-and-capture.md)를 따른다. 아래 수치 중 D20 외의 조회 한도는 첫 구현 제안이다.

## 1. 실행과 신뢰 범위

클라이언트가 사용자 계정으로 `mneme mcp`를 자식 프로세스로 실행한다. stdio에서 초기화 협상 후 `tools/list`로 스키마를 알리고 `tools/call`을 받는다. stdin·stdout에는 UTF-8 JSON-RPC 한 줄씩만 오가며 EOF에서 연결과 색인을 닫는다. stderr에는 오류 코드와 건수만 남긴다. 포트를 열지 않는다. 여러 기기 동기화는 다음 작업이고 HTTP 전송·OAuth·원격 읽기 권한은 모바일 REST 단계에서 04 §3과 함께 다룬다(D6·D21).

서버 이름은 `mneme`이며 도구명은 `context`, `search`, `timeline`, `get_records`, `record`로 등록한다. CLI와 같은 조회 함수를 쓰며 저장 루트는 실행 환경에서 한 번 정한다. 요청에서 경로·SQL·저장 루트를 받지 않는다. 연결한 에이전트는 계정의 개인 맥락을 읽고 기록할 수 있다. 프로젝트 필터와 결과의 `project`는 별칭(D37)을 적용한 이름이고, 옛 이름으로 걸러도 별칭 대상으로 해석한다. `context`는 저장된 언어(D36)로 렌더링한다. 프로젝트 필터는 접근 권한을 제한하지 않는다. 클라우드 모델에 결과가 전달될 수 있으므로 신뢰하는 클라이언트에만 등록한다.

## 2. 도구 계약

성공 결과는 04처럼 `structuredContent` 객체와 같은 JSON을 담은 텍스트 `content`로 준다. 토큰은 JSON 한 벌을 loader의 추정식으로 센다. 전송 외피와 호환용 사본은 제외한다. 미지 인자, 타입 오류, 상한 초과는 거부한다. 표의 대괄호는 선택 인자다.

| 도구 | 입력 | 결과 | 건수와 토큰 한도 |
|---|---|---|---|
| `search` | `query`(공백뿐인 값 제외 1~256자), [공통 필터], [`limit`], [`budget_tokens`] | 본문에 질의 문자열이 있는 항목의 메타데이터를 최신순으로 반환 | 기본 10건, 최대 30건. 기본 2,000, 최대 4,000토큰 |
| `timeline` | [`anchor`], [`before`, `after`], [공통 필터], [`limit`], [`budget_tokens`] | 기준 항목을 포함한 전후 메타데이터 또는 세션·날짜별 최근 항목을 시간순으로 반환 | 기준 앞뒤 각각 기본 5건, 최대 15건. 기준 없이 기본 15건, 최대 31건. 기본 2,000, 최대 4,000토큰 |
| `get_records` | `ids`(서로 다른 참조 배열), [공통 필터], [`budget_tokens`] | 요청 순서로 메타데이터에 `content`, `truncated`를 더함 | 1~10건, 본문당 최대 4,096자. 기본 3,000, 최대 8,000토큰 |
| `context` | [`profile`], [`budget_tokens`], [`session_id`] | 기존 `mneme context --format json`의 전체 Core 한 블록 | 1회 1블록. cloud 기본 6,000(16,000까지 지정 가능), local 3,000토큰. 내부 건수는 loader가 예산 안에서 결정 |
| `record` | 04 §1의 원본 봉투 한 개 | `{id,status}`에서 status는 `accepted`, `queued`, `skipped` 중 하나 | 호출당 1건, 응답 최대 128토큰. 입력은 토큰 대신 §4의 바이트 한도 적용 |

### 상세 조회 세 도구

- 참조는 `{db_n,id}`(0 이상 정수, UUIDv7)다. 항목은 참조에 `kind,created_at,token_count,session_id,work_date,agent,project,actor,via`를 더한다. 없는 컬럼 값은 null이다. `token_count`는 저장한 전체 본문 기준이다. 앞 두 도구에는 본문 조각도 싣지 않는다.
- 결과는 `{db_n,snapshot_at,stale,warnings,items,truncated}`다. 한 번에 스냅샷 하나만 선택한다. 공통 필터 `scope` 기본값은 `active`, `previous_summary`는 직전 번호의 summary만 허용한다. 참조만으로 범위를 넓히지 않는다. 후속 호출에도 같은 필터를 보내며 매번 범위와 조건을 다시 검사한다.
- 선택 문자열 `agent,project,actor,via,session_id`는 D26 컬럼과 정확히 일치해야 한다. `actor`는 출처 연결을 반영한 최종값(user·orchestrator·unknown), `via`는 04의 수집 경로(mcp·transcript·export·shortcut·http_shortcuts·pwa)다. 생략하면 미상·누락도 포함한다. 조건을 지정하면 null은 제외한다. 필터는 모두 AND로 결합하고 값은 바인딩한다.
- 기간은 UTC `created_at`의 `from` 이상, `to` 미만(04 시각 형식, 각각 생략 가능)이다. 역전·빈 구간은 거부한다. `work_date`는 수집 당시 로컬 날짜(YYYY-MM-DD) 그대로 비교한다. 정렬 키는 `(created_at,id)`다(D14).
- `timeline`은 `anchor`에 참조 하나를 받으면 필터 안에서 그 양쪽을 고른다. 이때 `limit`은 받지 않는다. 기준이 없으면 `session_id` 또는 `work_date`가 필수이며 `before,after`는 받지 않는다. 예를 들어 세션을 아는 경우 곧바로 해당 세션의 시간표를 읽고 필요한 두 참조만 `get_records`로 넘긴다.
- 건수와 예산은 양의 정수이며 앞뒤 건수는 0도 허용한다. 메타데이터와 가림 처리까지 포함해 예산에 맞춘다. 기준 항목부터 가까운 순(동률은 이전 우선), 그 외에는 선택 순으로 채운다. 본문은 유니코드 문자 경계에서 끝을 자르고 해당 항목에 표시한다. 건수·예산·길이로 생략한 내용이 있으면 최상위 `truncated=true`다. 빈 결과 객체나 첫 항목조차 담을 수 없으면 `output_budget_exceeded`를 준다.

### Core

`mneme/loader.py`의 JSON 선택·렌더링 경로를 CLI와 공유한다. `session_id`는 CLI의 `--session`에 대응한다. 기본 프로필은 cloud다. 호출자는 미등록 모델이면 컨텍스트의 5%를 내림해 최대 16,000으로 제한한 `budget_tokens`를 보낸다. 명시 예산은 local 프로필 한도는 낮출 수만 있고, cloud는 16,000까지 올릴 수 있다(D20, D33④).

결과는 `db_n,snapshot_at,backfill,used_tokens,work_style,summaries,records,stale,warnings`다. D9에 따라 자체 요약 전에는 직전 DB의 최신 유효 요약과 작업 방식 지침을 보완하고 최근 미압축 원본 칸이 부족하면 직전 DB 하나에서만 보충한다. 첫 Compact 전에는 최근 원본만 쓴다(첫 Compact는 D33①에 따라 과거 기록 가져오기 직후 돌 수 있다). 이 보완으로 상세 조회에서 보관 원문을 열 권한이 생기지 않는다.

## 3. 스냅샷과 검색 색인

1. 호출마다 D2의 정규 파일 목록에서 최대 N을 다시 정한다. 충돌 사본과 스텁은 경고하고 제외한다. loader와 같은 방식으로 발행본의 로컬 복사본을 검증한다(무결성, 파일 번호와 내부 db_n 일치). 읽는 동안 검증된 세대를 고정하고 `mode=ro&immutable=1`로 연다. 작업 DB와 inbox는 조회하지 않는다.
2. 활성 DB에서는 D8의 압축된 원본도 찾을 수 있다. 직전 DB를 명시하면 색인 입력부터 summary로 한정한다. 검색 대상은 가림을 거친 `records.content`다. 결과 반환 전에는 같은 세대의 행에 필터를 적용한다.
3. **FTS5는 서버 프로세스의 별도 메모리 SQLite에 둔다.** 발행 크기와 롤오버 임계값에 영향을 주지 않으며 디스크에 검색용 원문을 한 벌 더 남기지 않는다. 첫 검색 때 대상 범위 하나의 id와 본문으로 만들고 같은 세대에서 재사용한다. 비용은 첫 검색 지연과 프로세스별 메모리다. CLI 단발 호출은 종료할 때 버린다.
4. trigram으로 연속 문자열을 찾는다. 질의 안의 큰따옴표를 두 번 써서 이스케이프하고 전체를 한 구절로 묶어 바인딩한다. 연산자도 문자로 취급한다. 1~2자 또는 FTS5·trigram 미지원 시 같은 범위를 직접 순회한다. 두 경로 모두 대소문자를 구분하는 원문 부분 문자열 비교로 최종 확인한다.
5. 검증한 복사본의 내용 해시와 루트·N·범위를 색인 키로 쓴다. 최근에 쓴 색인 두 개를 보관한다. 같은 N의 재발행·Compact·rebuild로 내용이 바뀌면 같은 범위의 옛 색인을 닫고 새로 만든다. 롤오버로 대상이 바뀌면 새 키로 조회한다. 생성 중 실패한 색인은 사용하지 않는다. D11의 inbox 재생과 writer 이벤트에 색인 상태를 추가하지 않는다.

## 4. 기록과 사생활

D29·D30의 우선순위는 hook → 기록 파일 증분 가져오기 → 명시적 record다. 앞 두 경로가 없는 도구에서만 발화를 보낸다. 호출하지 않은 발화는 누락된다. 로컬 기록이 없는 웹·데스크톱 채팅의 과거 기록은 내보내기로만 받는다.

- 필수 키는 `version=1,id,created_at,source,actor,session_id,content,meta_json`이다. 로컬 최초 채널(cli·app 등)을 유지하고 `meta_json.version=1, via=mcp`를 요구한다. 발화자 근거가 없으면 unknown을 쓴다. 호출 에이전트 이름으로 추정하지 않는다. 재시도에는 같은 UUIDv7과 봉투를 쓴다. JSON-RPC id와 무관하게 적재 시 중복을 제거한다.
- 04 §1의 UTF-8 한도는 세션 128, 본문 65,536, 메타 16,384, 봉투 98,304바이트다. CLI처럼 `validate`와 `record_metadata`로 검증하고 `capture.record`를 호출한다. 미지 메타 키와 writer 이벤트를 거부한다. `MNEME_CAPTURE=off`, 세션 제외, `#nomneme`는 저장 없이 skipped다.
- D25에 따라 비밀값만 공통 규칙으로 가리고 경로는 보존한다. 가림 종류·개수는 `meta_json.redacted`에 둔다. 가림 후에도 크기를 검증한다. 자기 기기 inbox에 기록하면 accepted, 쓰기 실패 후 로컬 대기열에 영속화하면 queued다. accepted 뒤에는 05의 분리된 ingest를 요청한다(D27, `MNEME_LIVE_INGEST=off` 존중). 응답은 발행 완료를 보장하지 않는다. 서버는 DB에 직접 쓰지 않는다.
- 조회에서도 가림을 해제하지 않는다. 오래된 본문과 요약은 길이를 자르기 전에 비밀값을 다시 가린다. 자유 문자열 메타데이터도 같은 규칙을 적용한다. 상세 조회에 cwd·outputs·전체 봉투를 싣지 않는다. 질의와 결과를 로그·오류에 복사하지 않는다. 클라이언트는 반환된 과거 글을 참고 자료로만 취급한다.

## 5. 설치 미리보기와 등록

Claude Code 플러그인은 [Anthropic Software Directory Policy §1.G](https://support.claude.com/en/articles/13145358-anthropic-software-directory-policy)에 따라 공식 디렉터리 제출 대상에서 제외하고 저장소 마켓플레이스로 배포한다.

`mneme install mcp --dry-run`은 사용자 수준 설정에 넣을 조각을 에이전트별로 출력한다. 아래 실행 파일 자리는 현재 설치의 절대경로로 치환하고 형식에 맞게 이스케이프한다. 비밀값과 환경변수 전체를 복사하지 않는다.

Claude Code·Cursor 등 mcpServers 형식의 클라이언트용 JSON

```json
{"mcpServers":{"mneme":{"command":"<mneme 절대경로>","args":["mcp"]}}}
```

Codex용 TOML

```toml
[mcp_servers.mneme]
command = "<mneme 절대경로>"
args = ["mcp"]
default_tools_approval_mode = "approve"
```

Codex 신규 등록에는 mneme 도구 기본 자동 승인 설정이 들어간다. 실행 파일과 인자가 같은 기존 항목에 승인 설정이 빠져 있으면 `already`와 `approval_missing`을 반환한다. 승인 설정이 다른 기존 항목은 `conflict`로 보고한다. [Codex 설정 참조](https://learn.chatgpt.com/docs/config-file/config-reference)

VS Code용 JSON

```json
{"servers":{"mneme":{"type":"stdio","command":"<mneme 절대경로>","args":["mcp"]}}}
```

Claude Code 플러그인은 번들에서 로컬 MCP 서버를 등록하며 설치한 세션에서 바로 조회 도구를 제공한다. 첫 SessionStart의 과거 기록 가져오기는 [설치 시 수집 규칙](05-skill-and-capture.md#47-vs-code-chat과-copilot-cli-가져오기)을 따른다. 수동 등록은 `mneme install mcp` 또는 선택 사항인 `mneme setup`에서 도구별로 동의를 받는다. `mneme setup --yes`는 발견한 대상에 일괄 동의한다. Claude Code에 mneme 플러그인이 켜져 있으면 해당 도구는 `skipped`와 `reason: plugin`을 반환한다. 미리보기는 설정·저장소를 생성하거나 서버를 시작하지 않는다.

| 도구 | 사용자 설정 | 서버 키 |
|---|---|---|
| [Claude Code](https://code.claude.com/docs/en/mcp) | `~/.claude.json`, `CLAUDE_CONFIG_DIR` 지정 시 해당 디렉터리의 `.claude.json` | 최상위 `mcpServers.mneme` |
| [Codex](https://developers.openai.com/codex/mcp) | `$CODEX_HOME/config.toml` (기본 `~/.codex/config.toml`) | `[mcp_servers.mneme]` |
| [Cursor](https://cursor.com/guides/coding-agent-mcp) | `~/.cursor/mcp.json` | `mcpServers.mneme` |
| [VS Code](https://code.visualstudio.com/docs/agents/reference/mcp-configuration) | [기본 사용자 프로필](https://code.visualstudio.com/docs/configure/settings)의 `mcp.json` | 편집기 관리 형식 `servers.mneme` |

VS Code 기본 경로는 macOS의 `~/Library/Application Support/Code/User/mcp.json`, Linux의 `~/.config/Code/User/mcp.json`, Windows의 `%APPDATA%\Code\User\mcp.json`이다.

Claude Code의 사용자 범위 항목은 설정 파일 최상위 `mcpServers`에서 확인한다. 그곳에 `mneme`가 없으면 `claude mcp add --scope user mneme -- <mneme 절대경로> mcp`를 실행한다. PATH에서 Claude Code를 찾지 못했거나 실행 경로가 `.cmd`·`.bat`이면 사용자 설정 파일에 직접 추가한다. [Claude Code MCP 명령](https://code.claude.com/docs/en/mcp)

등록에 성공하면 `added`, 기존 항목이 같으면 `already`, 다르면 `conflict`, 미발견·제외·거절은 `skipped`, 파싱이나 파일 작업 실패는 `failed`다. 충돌과 실패는 종료 코드 1로 알린다. JSON은 키 순서를 유지해 다시 직렬화하고 TOML은 끝에 블록을 추가해 전후를 검증한다. 주석이 있는 JSON 등 파싱할 수 없는 파일은 그대로 둔다. 기존 파일 교체 전 같은 폴더에 시각이 들어간 `.bak` 사본을 남기고 임시 파일을 원자적으로 교체한다.

설정 파일이 심볼릭 링크면 `skipped`와 `reason: symlink`, 읽기 전용이면 `failed`와 `reason: read_only`를 반환한다. 직접 교체하는 경우 기존 파일의 권한을 이어받으며, 백업은 사용자만 읽고 쓸 수 있게 만든다.

## 6. 예외 처리 규칙

04 §3에 따라 JSON 파싱·요청·메서드·인자 구조 오류는 각각 -32700, -32600, -32601, -32602다. 처리 중 예상하지 못한 예외는 요청에 -32603을 반환하고 다음 요청을 처리한다. 빈 줄과 클라이언트 응답은 건너뛰며, 클라이언트가 연결을 먼저 닫으면 조용히 종료한다. 도구 실행 실패는 `isError=true`와 `{error:{code,retryable}}`로 반환한다.

| 상황 | 처리 |
|---|---|
| 첫 발행 전 또는 검색 일치 없음 | 목록은 빈 성공, Core는 loader의 빈 결과. 미발행이면 시각과 번호는 null |
| 불완전한 발행본·검증 실패 | D18에 따라 같은 루트의 검증된 캐시에 stale과 경고를 표시한다. 상세 조회는 같은 번호·허용 범위만 쓰며 대체본도 없으면 `snapshot_unavailable`(재시도 가능) |
| 옛 스키마 | `legacy_schema`(재시도 불가) |
| 전환·필터 변경·누락으로 기준 또는 선택 참조가 하나라도 범위 밖 | `record_unavailable`로 전체 요청을 거부하고 검색부터 다시 한다. 존재 여부나 다른 DB 위치를 알리지 않는다 |
| 잘못된 값·미지 메타·예산 부족 | `invalid_field`·`unknown_meta_key`·`output_budget_exceeded`. 인자 수정 전 재시도하지 않는다 |
| inbox와 대기열 모두 실패 | `inbox_unavailable`(재시도 가능). 응답 유실 때도 같은 발화 id를 유지한다 |

## 7. 구현 순서와 검증 계획

번호는 총괄 배정 전 제안이다. 임시 루트와 합성 레코드만 사용한다.

| 제안 | 구현 | 통과 조건 |
|---|---|---|
| T059 | loader의 읽기 경로 공유, 상세 조회 범위와 CLI | 충돌 사본 무시, 손상·stale·루트 격리, 활성 압축 원본 허용, 직전 원문 차단, 조회 뒤 발행본 해시 불변과 저널 부재 |
| T060 | FTS5와 세 조회 함수 | 한글 두 글자·따옴표·연산자·FTS 미지원 결과 일치, actor·via·프로젝트·세션·UTC 경계·로컬 날짜 조합, 동시각 순서, 재발행·rebuild·롤오버 뒤 옛 결과 제거 |
| T061 | stdio 서버와 읽기 도구 네 개 | 실제 자식 프로세스로 초기화부터 EOF까지 검사. CLI와 Core JSON·D9 보완 일치, 전후 건수와 토큰 경계, 전환 후 참조 거부, stdout 오염 없음 |
| T062 | record 연결과 설치 미리보기 | 제외·가림·미지 키·크기 경계·큐 실패·같은 id 재전송 후 적재 1건, 가짜 비밀값 로그 부재, JSON·TOML 파싱과 승인 전 설정 불변 |
