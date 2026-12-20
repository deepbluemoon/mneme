# 01. 시스템 아키텍처와 데이터 흐름

[공통 결정 v3.2](00-decisions.md)에 따라 **inbox의 원본과 writer의 event line이 진실의 원천이다.** writer만 동기화 밖의 로컬 작업 DB를 갱신한다. 다른 기기는 마지막으로 동기화된 닫힌 스냅샷을 읽는다. 접수, 로컬 커밋, 스냅샷 발행과 타 기기 도착은 각각 다른 시점이다.

레코드·이벤트 필드는 03, 요청·응답 및 검증은 04, 전환·Compact·토큰 예산은 [02](02-rollover-compact.md)를 따른다.

## 구성과 소유권

```mermaid
flowchart LR
    C[hook / CLI / 앱 / 가져오기] --> X[기록 제외 확인 및 inbox 쓰기 전 가림]
    X --> L[로컬 수집기]
    W[웹 / 모바일] --> E["POST /v1/records 또는 MCP record"]
    E -->|local| X
    E -->|relay| Y[기록 제외 확인 및 가림] --> Q[클라우드 대기열]
    Q --> P[PC 풀러]
    L --> I
    P --> J
    subgraph H["동기화 폴더 · MNEME_HOME"]
        I[기기별 inbox]
        J[relay 전용 inbox]
        K[agentN.db.lock]
        D[닫힌 agentN.db 스냅샷]
        A[직전 보관 스냅샷]
    end
    subgraph F["writer · 동기화 밖"]
        G[ingest / rebuild] --> M[활성 DB 매니저]
        M -->|이벤트 기록 후 반영| B[로컬 작업 DB]
        B --> S[닫힌 사본 생성]
    end
    I --> G
    J --> G
    K --> M
    M -->|자기 event line| I
    S -->|발행| D
    D --> R[기기별 컨텍스트 로더]
    A -. backfill .-> R
    R --> U[에이전트]
```

- **저장 루트(D1·D15)**는 `MNEME_HOME`을 우선하고 미지정 시 OS 기본 클라우드 드라이브의 `mneme/`을 탐색한다. 모든 기기가 같은 루트를 사용하며 일시 장애 때 다른 루트로 바꾸지 않는다. iCloud 다운로드 유지, OneDrive 항상 유지, Google Drive 미러 또는 오프라인 고정을 안내한다. 스트림 모드는 고정 필수이며 Windows용 iCloud는 비권장이다.
- **기기 식별(D13)**은 설치마다 새 `device_id`를 발급해 동기화 밖에 저장한다. 첫 쓰기 전에 `inbox/<id>/.owner`에 호스트 지문을 기록한다. 시작 시 지문이 다르면 기존 폴더를 보존하고 새 ID와 폴더를 쓴다.
- **원본 수집(D6·D7)**은 클라이언트가 부여한 UUIDv7 `id`와 `source`, `actor`, `created_at`, `meta_json`을 유지한다. 모바일은 명시적 공유 또는 도구 호출로 수집하고 `meta_json.via`에 `shortcut`, `http_shortcuts`, `mcp`, `pwa` 중 하나를 기록한다. 공개 REST에는 기기별 bearer 토큰, 원격 MCP에는 OAuth가 필수다. 엔드포인트와 풀러는 DB에 직접 쓰지 않으며 외부에서 writer 이벤트를 받지 않는다.
- **inbox 쓰기 전 가림(D16)**. hook·CLI·앱·REST·MCP·가져오기 모두 `MNEME_CAPTURE=off` 또는 기록 제외 표식이 있는 세션은 건너뛴다. 나머지는 API 키·토큰·비밀번호·개인 키 패턴을 가리고 홈 아래 절대경로를 해시나 `~` 상대경로로 바꾼다. `meta_json.redacted`에는 개수와 종류만 남긴다. relay·재시도 대기열에도 가린 입력만 저장하며 가리기 전 원문은 로그를 포함해 어디에도 남기지 않는다.
- **접수**는 CLI·앱 및 `local`에서는 PC 자신의 `inbox/<device_id>/<YYYY-MM-DD>.jsonl`에 영속화한 뒤, `relay`에서는 클라우드 대기열에 영속화한 뒤 `accepted`로 응답한다. 인증된 PC 풀러는 원본을 재검증하고 `inbox/relay-<id>/<YYYY-MM-DD>.jsonl`에 영속화한 뒤에만 ACK한다. 풀러 전용 ID도 같은 소유자 검사를 거친다.
- **inbox**는 append 시점의 UTC 날짜별로 나눈다. 같은 기기의 생산자는 파일별 잠금 아래 JSON 한 줄과 LF를 덧붙인다. writer 자신의 원본도 반드시 먼저 기록한다. 재생에 필요한 원본과 이벤트를 수정·삭제하지 않는다.
- **파일 판정(D2)**은 `^agent(0|[1-9][0-9]*)\.db$`와 완전히 일치하는 이름만 정수로 비교한다. 최대 N이 활성이고 `agent{N+1}.db`가 발행되면 N은 보관이다. 옛 DB를 열지 않는다. 내부 `archived`와 캐시 `mneme.json`은 판정을 바꾸지 않는다. 락은 별도로 검사하고 DB 충돌 사본·스텁 등 비정규 `agent*`는 경고 후 제외한다.

## 모듈 인터페이스

`Lease`는 특정 번호·기기·세대의 작성 권한, `Active`는 해당 번호의 로컬 작업 DB, `Snapshot`은 발행된 닫힌 DB다. 실패 시 사유와 재시도 가능 여부를 반환한다.

| 모듈 | 입력 → 출력 | 책임 |
|---|---|---|
| 운영 CLI | `mneme status` · `mneme verify` · `mneme rebuild` · `mneme doctor` | 각각 활성 번호·lease·적재 상태 조회, 스냅샷 무결성·번호 검증, inbox 재구성, 동기화 환경 진단 |
| Storage | `resolveHome(environment, platform) → Home` · `scan(Home) → Inventory` | 루트, 정규 번호, 충돌·미다운로드 항목 확인 |
| Collector | `accept(Request, Device) → Receipt` | 기록 제외 확인, 검증, inbox 쓰기 전 가림, 모드별 영속 접수 |
| Inbox | `append(Home, Device, RecordOrEvent) → Receipt` · `read(File, Fingerprint, Limit) → Lines` | 완전한 줄 기록·검사, 지문과 처리 줄 수 관리 |
| WriterLock | `acquire(Home, N, Device, TTL) → Lease` · `renew(Lease) → Lease` · `release(Lease) → Status` | 세대 확인, 하트비트, 자기 권한 반납 |
| ActiveManager | `resolve(Inventory, Lease) → Active` · `apply(Active, Lease, Event) → StoredOrDuplicate` · `publish(Active, Lease) → Snapshot` | 로컬 반영과 발행 직전 권한·번호 재검사 |
| Ingest | `drain(Active, Lease, Limit) → Progress` · `rebuild(Home) → LocalDatabases` | 신규 배치와 기존 이벤트 재생 구분, 처리·중복·보류 건수 반환 |
| Lifecycle | `evaluate(Active, Policy) → Action` · `rollover(Active, Lease, Policy) → (Active, Lease)` · `recover(Home, Lease, Policy) → State` | 02의 임계 판정, 전환과 재시작 복구 |
| Compact | `plan(Active, Policy) → Selection` · `summarize(Selection, Budget) → Summary` · `commit(Active, Lease, Selection, Summary) → Count` | 대상 고정, 요약 생성, 이벤트 기록·반영·발행 |
| ContextLoader | `load(Home, Scope, Policy, Budget) → Context` · `backfill(Snapshot, Scope, Limit, Budget) → (Summaries, Style)` | 활성 윈도우, 사용 토큰과 보완 여부 반환. 활성 DB에 자체 summary가 없으면 직전 DB의 최신 요약과 유효한 말투 지침을 보완 |

## 적재와 발행

```mermaid
sequenceDiagram
    participant I as 전체 inbox
    participant W as writer
    participant L as 로컬 작업 DB
    participant H as 동기화 폴더
    W->>I: 지문 대조 후 완전한 줄 읽기
    W->>W: 기존 이벤트 대조, 원본 id 중복 검사
    opt 배치가 없는 신규 원본
        W->>W: 임계 판정, 활성 N과 lease 확인
        W->>I: 자기 inbox에 ingest 이벤트 영속화
    end
    opt 미반영 이벤트
        W->>L: 검증 후 로컬 트랜잭션으로 반영
        L-->>W: 커밋 확인
    end
    W->>W: 연속 처리한 줄 수 갱신
    W->>L: 로컬 스냅샷 생성 후 닫기
    W->>H: 닫힌 파일을 .tmp-agentN.db로 복사
    W->>W: 번호와 lease 재확인
    W->>H: agentN.db로 rename
```

1. **순회(D5)**. 과거 날짜와 자기 파일, **inbox 충돌 사본도 모두** 읽어 합집합을 취한다. 로컬에 파일별 `(path, size, mtime, content_hash, processed_lines)`와 처리한 첫 K줄(LF 포함)의 해시를 보관한다. 지문이 바뀌어도 앞 K줄이 같으면 K+1번째부터 읽는다. 새 경로, 앞부분 변경·단축 또는 검증 불가 시 처음부터 읽는다. 마지막 LF가 없는 조각은 다음 회차로 미룬다.
2. **배치(D11·D14)**. 매니저 하나가 적재·Compact·전환을 직렬화한다. 원본과 이벤트를 구분해 검증하고 기존 이벤트를 먼저 대조한다. inbox에서 복원한 루트 전체 ID 색인에 이미 배치된 원본은 보관분까지 중복 무시한다. 신규 원본은 도착 시 활성 N에 배치한다. writer는 활성 번호와 lease를 재확인하고 자기 inbox에 `event=ingest`와 `db_n`, `record_id`, `source_device_id`, `content_sha256`, `token_count`를 먼저 기록한다. 이벤트 시각은 `ingested_at`에 쓰고 늦은 원본도 원래 `created_at`으로 정렬·조회한다.
3. **반영(D3·D4)**. OS 로컬 앱 데이터 경로의 `agentN.db`에만 SQLite 쓰기 연결을 열고 `DELETE` 저널을 쓴다. 커밋·기존 반영 또는 D17의 영구 불량 격리를 확인한 뒤에만 연속 처리한 줄 수를 갱신한다. 전송과 요약 생성 중에는 트랜잭션을 유지하지 않는다.
4. **발행**. 적재·Compact가 끝날 때마다 SQLite backup API 또는 `VACUUM INTO`로 로컬에 사본을 생성해 닫는다. 이를 `<MNEME_HOME>/.tmp-agentN.db`로 복사·검증하고 같은 디렉터리에서 `agentN.db`로 원자적 rename한다. **동기화 폴더에서는 어떤 DB도 쓰기 모드로 열지 않으며** `-journal`, `-wal`, `-shm`을 만들지 않는다. 새 번호의 최초 발행과 보관 메타 반영은 02를 따른다.

## 재구성과 조회

**복구 사본(D18)**. `rebuild` 시작 직전과 스냅샷 교체 직전에 기존 로컬 작업 DB를 동기화 밖에 `.bak`으로 보관한다. 백업 실패 시 작업을 중단한다. 재구성·교체 결과 검증이 성공한 뒤에만 해당 백업을 지운다.

`mneme rebuild`는 어느 기기에서든 지문·색인·스냅샷 없이 일반 적재와 같은 D17 보류·격리 규칙으로 전체 inbox와 충돌 사본을 읽어 별도 로컬 DB를 만든다. 03의 event line 공통 필드는 `version`, `event`, `id`, `device_id`, `epoch`, `db_n`, `created_at`이다. 내용까지 같은 원본과 이벤트는 ID로 중복 제거한다. 같은 원본 ID의 내용이 다르면 확정된 ingest 이벤트와 대조한다.

- 최초 `init`에서 0번의 생성 시각과 설정(`max_size_bytes`, `max_compact`, `meta_json`)을 복원한다. 번호별로 `ingest`의 원본 배치 → 회차순 `compact` → `rollover`를 재생한다. 새 이벤트를 만들거나 현재 설정·크기·시각으로 다시 판정하거나 모델을 재호출하지 않는다. 같은 입력에서 같은 행·연결·메타가 나와야 한다.
- 같은 작업의 재시도는 이벤트 ID를 유지한다. 초기화·원본 배치·전환 경합은 D12의 루트 전역 순위로 해소한다. 같은 N의 Compact 경합은 [02의 D12 복구 규칙](02-rollover-compact.md#예외-처리-규칙)을 따른다. 회차가 같거나 대상 원본이 겹칠 때만 우선순위가 낮은 이벤트를 제외한다. 겹치지 않는 이전 세대 이벤트는 유지하고 유효한 `compact_no`의 고유 개수로 `compact_count`를 복원한다(한 회차가 프로젝트별 이벤트 여러 건을 내도 1회, D32). `compact_no`는 회차를 구분하는 이름표이며 연속일 필요가 없다. 번호 공백은 보류 사유가 아니다. 미배치 원본은 복구 후 writer가 활성 번호에 적재한다. 발행은 유효한 writer만 한다.
- 컨텍스트 조회에는 lease가 필요 없다. 각 기기는 D2의 활성 스냅샷을 로컬에 복사해 읽거나 `mode=ro&immutable=1`로만 연다. 활성·backfill 모두 조회 전에 SQLite 무결성 검사와 메타 `db_n`이 정규 파일명의 번호와 일치하는지 확인한다. 실패하면 직전 검증된 로컬 캐시를 `stale`로 표시해 반환하고 실패한 사본으로 캐시를 교체하지 않는다. 캐시가 없으면 02의 예외 규칙을 따른다. 같은 사본에서 자체 summary의 존재 여부와 후보를 확인한다. 자체 summary가 없으면 02에 따라 직전 DB의 최신 summary와 유효한 말투 지침을 보완한다. 반환 전 활성 번호가 바뀌면 새 번호로 재시도한다.

## writer lease와 인계(D12)

`agentN.db.lock`에는 `device_id`, `epoch`, 하트비트 시각, TTL을 기록한다. `epoch`는 저장 루트 전체에서 단조 증가한다. 롤오버 때 `agent{N+1}.db.lock`은 N 락의 `epoch`를 그대로 상속한다. 클라우드 동기화는 기기 간 배타성을 보장하지 않는다.

1. **획득**. 기기 안에서 매니저를 하나로 제한하고 목록과 락을 확인한다. 최초 생성은 0번부터 시작한다. 인계는 마지막 하트비트부터 **TTL + 동기화 지연 유예(기본 TTL × 3), 합계 기본 TTL × 4**를 기다린 뒤 저장 루트 전체에서 확인한 최대 `epoch`에 1을 더한 세대로 시도한다. 반납 시에도 이전 세대와 하트비트 정보를 보존한다. 기존 루트의 락 누락을 최초 생성으로 해석하지 않는다.
2. **유지**. 락을 다시 읽어 소유자와 세대를 확인하고 TTL의 1/3 간격으로 하트비트를 갱신한다. 이벤트 기록, 로컬 커밋, 발행 직전에 권한과 대상 번호를 재검증한다. 절전 복귀·시계 이상·갱신 실패 시 쓰기를 중단하고 재검증한다.
3. **양보**. 락 충돌 사본을 발견하거나 다시 읽은 락이 내 기기·세대와 다르면 **즉시 writer 쓰기와 발행을 중지하고 읽기 전용으로 돌아간다**. 원본 수집은 계속한다. 루트 전역에서 `(epoch, device_id)`를 비교해 높은 `epoch`, 동률이면 작은 `device_id`가 우선한다. 승자도 충돌 해소와 소유권 확인 후 inbox를 대조하고 02의 복구를 거쳐 재개한다.

## 예외 처리 규칙

| 상황 | 처리 |
|---|---|
| 루트 접근·inbox 쓰기 실패 | 동기화 밖 로컬 대기열에 보존하고 같은 ID로 재시도한다. 영속 접수 전 성공이나 풀러 ACK를 보내지 않는다. |
| 미다운로드·불완전한 목록 | `mneme doctor`로 dataless·placeholder를 감지하고 고정·재동기화를 안내한다. 빈 루트로 초기화하지 않는다. |
| 읽는 중 교체·LF 없는 끝 조각 | 불안정한 지문을 확정하지 않는다. 다른 기기는 기다린다. 소유 기기는 파일 잠금 아래 자기 파일 끝 조각을 LF로 닫고 격리한 뒤 계속 쓴다. |
| 보류(D17) | 원본보다 먼저 온 이벤트나 미지원 버전은 처리 완료로 세지 않는다. 후속 줄도 검사하고 동기화·버전 갱신 후 재시도한다. |
| 영구 불량(D17) | 형식이 깨진 줄은 `(경로, 줄 번호, 줄 해시)`를 격리 목록에 기록한 뒤 건너뛴다. 같은 위치라도 해시가 바뀌면 다시 검사한다. |
| 같은 원본 ID에 다른 내용 | 확정된 `ingest` 이벤트의 `record_id`, `source_device_id`, `content_sha256`와 일치하는 봉투를 선택한다. 일치한 후보가 없거나 여럿이면 그 원본만 보류하고 나머지 재생과 발행을 계속한다. 보류된 원본을 참조하는 Compact는 원본 확인 뒤 적용한다. |
| 같은 이벤트 ID에 다른 내용 | 원문을 보존하고 관련 이벤트의 재생을 보류한다. 재동기화 후 검증한다. |
| 인계, 작업 DB·색인 유실, 커밋 불명 | 이벤트 ID와 로컬 결과를 대조하고 필요하면 전체 재구성한다. 발행만 실패했다면 권한·번호 확인 후 발행만 재시도한다. |

출시 전 [조사 문서](../research/sync-feasibility.md)의 충돌 사본 이름, 잠금·rename, 모바일 수집 동작을 실기기 조합별로 검증한다.
