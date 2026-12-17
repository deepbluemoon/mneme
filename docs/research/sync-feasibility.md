# 동기화 결정 실현 가능성 조사 (00-decisions 검증)

- 작성일: 2026-12-15
- 대상: `docs/design/00-decisions.md`의 D2·D3·D4·D5·D6, 그리고 `docs/REQUIREMENTS.md` 요구사항 4
- 결론 요약: **D3(단일 작성자 + 기기별 inbox)의 방향은 맞지만, 활성 DB 파일 자체를 클라우드 동기화 폴더 안에서 열고 쓰는 한 D4(WAL 금지)만으로는 손상을 막지 못한다.** 동기화 폴더에는 "닫힌 스냅샷"과 "append-only JSONL"만 두고, 쓰기 중인 DB는 로컬(비동기화) 경로에 두는 쪽으로 바꿀 것을 권한다. 자세한 변경 목록은 마지막 절에 있다.

> 출처 신뢰도 표시: **[공식]** 벤더·SQLite 공식 문서, **[2차]** 기술 블로그·논문 프리프린트, **[사례]** 포럼·커뮤니티 보고. **[검증 필요]**는 이번 조사에서 출처로 확인하지 못해 구현 전에 실제 기기로 시험해야 하는 항목이다.

---

## 1. 클라우드 드라이브별로 알려진 문제

### 1.1 공통 배경: SQLite는 "파일 잠금이 제대로 되는 로컬 파일 시스템"을 전제한다

- SQLite는 여러 프로세스 사이의 조율을 파일 잠금에 맡기며, 잠금이 고장 난 파일 시스템(특히 네트워크 파일 시스템)에서는 DB가 깨질 수 있다고 공식 문서가 밝힌다. 또 롤백 저널(`-journal`)이나 WAL 파일이 DB 파일과 따로 떨어지거나 삭제·이름 변경되면 손상이 생긴다고 한다. **[공식]** [How To Corrupt An SQLite Database File](https://sqlite.org/howtocorrupt.html), [SQLite Over a Network](https://sqlite.org/useovernet.html)
- 클라우드 동기화 클라이언트는 네트워크 파일 시스템보다 더 나쁘다. **다른 기기에서 잡은 잠금을 전혀 모르고**, 파일 단위로 "마지막에 쓴 쪽이 이기거나 사본을 만든다". 따라서 기기 간 SQLite 잠금은 아예 없다고 봐야 한다.
- 사용자 커뮤니티의 공통 결론도 "열린 DB를 동기화 폴더에 두지 말고, 로컬 사본으로 작업한 뒤 닫고 나서 복사하라"이다. **[사례]** [Xojo 포럼](https://forum.xojo.com/t/sqlite-files-on-icloud-or-dropbox/87972), [Zotero 포럼](https://forums.zotero.org/discussion/comment/244652), [Thomson Reuters 지원 문서](https://www.thomsonreuters.com/en-au/help/software-assistant/platform/cannot-use-onedrive-and-other-cloud-software-with-.html)
- Apple도 예전 Core Data + iCloud 설계에서 **SQLite 파일은 기기 로컬에 두고, 클라우드에는 변경 로그(transaction log)만 올리는** 구조를 썼다. mneme의 "inbox JSONL"과 같은 발상이다. **[공식·폐기 문서]** [Using the SQLite Store with iCloud](https://developer.apple.com/library/archive/documentation/DataManagement/Conceptual/UsingCoreDataWithiCloudPG/UsingSQLiteStoragewithiCloud/UsingSQLiteStoragewithiCloud.html)

### 1.2 드라이브별 비교

| 항목 | iCloud Drive | Google Drive for desktop | OneDrive |
|---|---|---|---|
| **충돌 사본 이름** | 같은 이름의 파일이 다른 기기에서 오면 `abc 2.txt`처럼 **공백 + 숫자**를 붙인다. 문서 폴더 밖에서는 사본 대신 버전으로 처리하기도 한다. **[공식]** [TN2336](https://developer.apple.com/library/content/technotes/tn2336/_index.html). Sequoia에서 폴더 전체가 ` 2`, ` 3`으로 복제됐다는 보고가 있다. **[사례]** [Apple 커뮤니티](https://discussions-jp-prz.apple.com/thread/256016012) | 공식 규칙 문서를 찾지 못했다. `[Conflict]`, `(conflicted copy)`, 사용자/PC 이름 접미사 등 버전에 따라 다르다는 보고가 있다. **[사례]** [FileRev](https://filerev.com/blog/find-resolve-conflicted-google/), [buralog](https://buralog.jp/?p=12757) **[검증 필요]** | `파일명-컴퓨터이름.ext`처럼 **하이픈 + 기기 이름**을 붙인다. **[공식]** [Duplicate files in OneDrive](https://support.microsoft.com/en-us/onedrive/duplicate-files-in-onedrive), **[사례]** [Windsor 대학 KB](https://uwindsor.teamdynamix.com/TDClient/1975/Portal/KB/Article/29832/Known-Issue-OneDrive-duplicate-files) |
| **충돌 처리 방식** | 수정 시각 기준 last-writer-wins이며 충돌 시 조용히 삭제되는 사례가 있다는 주장이 있다. **[2차]** [Borrill, "Why iCloud Fails" (arXiv 2602.19433)](https://arxiv.org/abs/2602.19433) (단독 저자 프리프린트) | 여러 곳에서 바뀐 복잡한 DB(사진 보관함)는 손상될 수 있으니 동기화하지 말라고 안내한다. **[공식]** [Stream & mirror files](https://support.google.com/drive/answer/13401938?hl=en) | 병합할 수 없으면 사본을 만든다. Office 문서만 병합한다. |
| **열린 파일 / 잠금** | 다른 기기의 잠금을 모른다. POSIX의 원자적 rename과 advisory lock을 보장하지 않는다는 주장이 있다. **[2차]** arXiv 2602.19433 | 다른 기기의 잠금을 모른다. 일부 앱의 API 조합은 스트리밍하기 어렵다고 Google이 직접 밝힌다. **[공식]** [Stream & mirror](https://support.google.com/drive/answer/13401938?hl=en) | **앱이 열고 있는 파일은 닫힐 때까지 동기화하지 않는다.** **[공식]** ["This file can't be synced"](https://support.microsoft.com/en-us/office/troubleshoot-onedrive-error-this-file-can-t-be-synced-54f6e0d2-41d3-496a-826e-964e59333d7e) → 작성자가 DB를 계속 열어 두면 **그 DB는 영영 올라가지 않는다.** |
| **부분 업로드 / 중간 상태** | 클라이언트가 트랜잭션 경계를 모르기 때문에 `agentN.db`와 `-journal`이 서로 다른 시점의 상태로 올라갈 수 있다(아래 1.3). 세 드라이브 모두 같다. 업로드 단위가 원자적인지 보장하는 공식 문서는 찾지 못했다. **[검증 필요]** | (왼쪽과 같음). 스트림 모드에서 연결이 잠깐 끊겨 내장 DB(HSQLDB)가 깨졌다는 보고가 있다. **[사례]** [LibreOffice 포럼](https://ask.libreoffice.org/t/fairly-serious-issue-imho-with-base-24-8-database-corrupted/118264) | (왼쪽과 같음). 열린 파일을 건너뛰기 때문에 오히려 "닫혀 있는 짧은 순간"에 중간 상태가 올라갈 수 있다. **[검증 필요]** |
| **온디맨드 / evict** | "Mac 저장 공간 최적화"를 켜면 파일을 로컬에서 내릴 수 있다. Sonoma 이전에는 200바이트 미만의 `.이름.icloud` 스텁이 자리를 대신했고, Sonoma부터는 File Provider 기반 dataless 파일로 바뀌었다. **[2차]** [Eclectic Light 2018](https://eclecticlight.co/2018/04/06/inside-icloud-drive-optimize-storage-and-its-bugs/), [Eclectic Light 2023](https://eclecticlight.co/2023/10/25/macos-sonoma-has-changed-icloud-drive-radically/). Sequoia부터 **"다운로드 유지(Keep Downloaded)"로 고정**할 수 있지만, 최적화가 켜져 있을 때만 동작하고 고정해도 내려갔다는 보고가 있다. **[2차]** [Eclectic Light 2024](https://eclecticlight.co/2024/09/16/sequoia-introduces-pinning-to-icloud-drive/), **[사례]** [Apple 커뮤니티](https://discussions-jp-prz.apple.com/thread/256113079). `brctl download/evict`는 Sonoma 14 이후 빠졌다는 보고가 있다. **[검증 필요]** | **기본값이 스트림 모드**라 파일이 클라우드에만 있고, 쓸 때 내려받는다. 오프라인 사용은 앱이 실행 중일 때만 되고, 스트리밍 계정이 연결 해제되면 오프라인 파일이 지워진다. 미러 모드는 항상 로컬에 둔다. **[공식]** [Stream & mirror](https://support.google.com/drive/answer/13401938?hl=en) | Files On-Demand. "항상 이 장치에 유지"로 고정할 수 있다. 고정하지 않은 파일이 온라인 전용으로 바뀌는 것을 끄는 설정은 없다. **[공식]** [Windows](https://support.microsoft.com/en-us/office/save-disk-space-with-onedrive-files-on-demand-for-windows-0e6860d3-d9f3-4971-b321-7092438fb38e), [Mac](https://support.microsoft.com/office/save-disk-space-with-onedrive-files-on-demand-for-mac-529f6d53-e572-4922-a585-e7a318c135f0) |
| **동기화 지연** | SLA가 없다. 수 초에서 수 시간까지 걸리고, Windows용 iCloud에서 중복·유실 보고가 가장 많다. **[사례]** [Obsidian 포럼](https://forum.obsidian.md/t/icloud-on-windows-creates-duplicate-files/48358) | SLA가 없다. 앱이 꺼져 있으면 동기화되지 않는다. | SLA가 없다. 열린 파일은 무기한 지연된다(위 참고). |
| **기타** | 같은 Apple ID로 계정을 하나 더 쓰면 중복이 생긴다는 보고가 있다. **[사례]** | macOS에서는 `~/Library/CloudStorage` 아래 File Provider 경로를 쓴다. 이 경로에서 POSIX 잠금이 어떻게 동작하는지는 문서가 없다. **[검증 필요]** | 사용자 커뮤니티에서는 셋 중 가장 문제가 적다는 평이 많다. **[사례]** [Obsidian 포럼](https://forum.obsidian.md/t/sync-solutions/98495) |

참고로 Obsidian 공식 문서도 클라우드 드라이브를 함께 쓰면 충돌이 생긴다고 경고하며, 자체 충돌 파일은 `이름.sync-conflict-YYYYMMDD-HHMMSS.md` 형식으로 만든다. 충돌 사본 이름 규칙은 제품마다 다르므로 **파일 이름 패턴으로 충돌 사본을 "정확히" 가려내려 하면 안 된다.** 대신 정확한 정규식으로 정상 파일만 받아들이고 나머지는 모두 이상 파일로 다뤄야 한다. **[공식]** [Obsidian Sync troubleshoot](https://obsidian.md/help/sync/troubleshoot)

### 1.3 `-journal` 파일이 따로 동기화될 때 실제로 생기는 일

D4는 `-wal`/`-shm` 문제만 막는다. 롤백 저널(DELETE 모드)도 같은 종류의 위험이 있다.

1. 작성자 A가 트랜잭션 중이다. 동기화 폴더에 `agentN.db`(일부 페이지만 바뀐 상태)와 `agentN.db-journal`(원래 페이지)이 함께 있다.
2. 클라이언트가 두 파일을 **각자 다른 시점에** 올린다. B 기기에는 "반쯤 바뀐 DB + 저널" 또는 "반쯤 바뀐 DB, 저널 없음"이 도착할 수 있다.
3. B가 DB를 연다(읽기만 해도 그렇다).
   - 저널이 있으면 SQLite는 이를 **hot journal**로 보고 롤백한다. 이때 B가 그 DB에 쓰기를 한 셈이 되고, 이 변경이 다시 업로드되어 A의 다음 트랜잭션과 부딪친다.
   - 저널이 없으면 반쯤 바뀐 페이지가 그대로 보인다. 결과는 `database disk image is malformed` 오류다.
4. 반대로 A가 커밋해서 저널을 지웠는데 그 삭제가 늦게 전파되면, B 쪽에는 **새 DB + 옛 저널**이 남는다. 이 상태로 열면 롤백이 새 DB를 망가뜨린다. SQLite 문서가 경고하는 "저널과 DB가 짝이 맞지 않는" 경우다. [howtocorrupt §2](https://sqlite.org/howtocorrupt.html)

즉 **동기화 폴더 안에서 DB를 여는 순간 저널 모드와 상관없이 위험하다.** WAL 금지는 필요조건일 뿐 충분조건이 아니다.

---

## 2. D3·D4·D5·D2가 막는 것과 빈틈

### 2.1 막아 주는 것

- **기기별 inbox JSONL(D3)**: 파일마다 작성자가 정확히 한 기기이므로 정상 상황에서는 충돌 사본이 생기지 않는다. 텍스트 append라서 부분 업로드가 나도 대개 "마지막 줄이 잘린" 형태로 드러난다. 가장 견고한 부분이다.
- **멱등 적재(D5)**: 지연·재전송·충돌 사본 때문에 같은 줄이 여러 번 들어와도 UUIDv7 `id`로 걸러낸다.
- **파일 목록이 이기는 활성 DB 판정(D2)**: `mneme (1).json` 같은 포인터 충돌에 견딘다.
- **WAL 금지(D4)**: 파일 세 개(`db`, `-wal`, `-shm`)가 엇갈리는 최악의 경우는 없앤다. 단, `-shm`은 메모리 매핑 기반이라 원래 네트워크·동기화 폴더에서 동작하지 않는다. 따라서 결정 자체는 옳다.

### 2.2 빈틈

| # | 빈틈 | 관련 결정 | 시나리오 |
|---|---|---|---|
| G1 | **락 파일도 동기화되는 파일이다.** 원자적 생성·비교 교환이 없다. | D3 | 노트북 두 대가 오프라인이었거나 동기화가 지연된 상태에서 둘 다 `agentN.db.lock`이 없다고 보고 자기 락을 만든다. 결과는 둘 다 작성자가 되는 split-brain이고, `agentN.db`의 충돌 사본(`agentN 2.db`, `agentN-PC.db`)이 생기거나 한쪽 변경이 조용히 사라진다(last-writer-wins). |
| G2 | **TTL 만료로 인계받을 때 이전 작성자의 미반영 변경** | D3 | 작성자 A의 덮개를 닫는다 → TTL이 지나 B가 인계받는다 → A를 다시 열면 아직 업로드하지 못한 A의 DB 변경이 올라가면서 B의 DB를 덮어쓰거나 사본을 만든다. |
| G3 | **동기화 폴더 안의 DB를 작성자가 직접 연다** | D3·D4 | 1.3의 저널 엇갈림이 생긴다. OneDrive는 열린 파일을 올리지 않으므로 작성자가 상주 프로세스면 DB가 다른 기기로 전혀 전파되지 않는다. 읽기 전용 기기가 hot journal을 롤백하면 그것도 "쓰기"가 된다. |
| G4 | **evict된 파일** | D2·D3 | 활성 DB나 inbox가 클라우드 전용 상태면 열기 요청 때 다운로드가 일어난다. 오프라인이면 실패하거나 멈추고, 쓰기는 로컬 사본을 만들어 충돌 원인이 된다. Sonoma 이전 iCloud에서는 파일 목록에 `.agent3.db.icloud`가 보여 **D2의 "가장 큰 N" 판정이 틀어진다.** 보관 표시를 DB 내부(D8)에서 읽으려면 evict된 옛 DB까지 내려받아야 한다. |
| G5 | **충돌 사본이 파일 목록 판정을 오염시킨다** | D2 | `agent3 2.db`, `agent3-MacBook.db`, `agent3 (1).db`를 느슨한 패턴으로 파싱하면 N이 잘못 잡힌다. |
| G6 | **inbox 오프셋 관리가 파일 단위 교체에 약하다** | D5 | 동기화 클라이언트는 append를 append로 전하지 않고 **파일 전체를 교체**한다. 충돌 해결이나 복원 과정에서 파일 내용이 앞쪽부터 바뀌면 바이트 오프셋이 무의미해진다. 마지막 줄이 반쯤 도착한 상태를 읽으면 JSON 파싱 오류가 난다. |
| G7 | **같은 `device_id`를 가진 두 설치** | D3 | 백업 복원이나 기기 마이그레이션으로 `device_id`가 복제되면, 서로 다른 두 기기가 같은 inbox 파일에 써서 충돌 사본이 생긴다. `device_id`가 동기화 폴더 안에 저장돼 있으면 거의 확실히 이렇게 된다. |
| G8 | **늦게 도착한 레코드와 롤오버·Compact의 경합** | D5·D8·D9 | B의 레코드가 몇 시간 늦게 동기화된다. 그사이 작성자가 그 시간대를 이미 Compact했거나 `agentN`을 보관 처리하고 `agentN+1`로 넘어갔다. 이 레코드를 어디에 넣을지, 요약에 다시 반영할지 규칙이 없다. |
| G9 | **작성자의 Compact 결과가 재현 불가능하다** | D8 | 요약 레코드는 작성자의 DB에만 생긴다. G1·G2로 그 DB 사본을 잃으면 요약도 사라진다. inbox에서 원본은 다시 만들 수 있지만 요약은 다시 만들 수 없다. |
| G10 | **엔드포인트가 동기화 폴더를 갖지 못하는 경우** | D6 | 클라우드에 띄운 엔드포인트(서버리스 등)에는 사용자의 iCloud 폴더가 없다. iCloud Drive는 서드파티용 공개 쓰기 API가 사실상 없다. Google Drive와 OneDrive는 API가 있지만 OAuth가 필요하다. 이 경우 "자기 device_id 수신함에 쓴다"는 규칙을 그대로 지킬 수 없다. |

### 2.3 판단

- D3의 **inbox 부분은 유지**한다. 문제는 "작성자 락으로 동기화 폴더 안의 DB 하나를 지킨다"는 부분이다. 기기 간 락은 클라우드 드라이브 위에서 원리적으로 안전하게 만들 수 없다.
- 해법은 **(a) 진실의 원천(source of truth)을 inbox JSONL로 옮기고, (b) DB는 언제든 inbox에서 재구성할 수 있는 파생물(materialized view)로 낮추고, (c) 쓰는 DB는 로컬에만 두고, 동기화 폴더에는 닫힌 스냅샷만 원자적으로 발행하는 것**이다. 그러면 G1·G2의 split-brain이 일어나도 손실이 아니라 "중복 계산"이 되고, D5의 멱등성으로 수렴한다.

---

## 3. 모바일·웹에서 프롬프트를 수집하는 현실적 경로

### 3.1 전제: 다른 앱의 입력을 "가로챌" 수는 없다

요구사항 1의 "가로채어"는 모바일에서는 성립하지 않는다. iOS·Android 모두 샌드박스 때문에 ChatGPT·Claude 같은 앱에 입력한 프롬프트를 제3 앱이 읽을 수 없다. 현실적인 경로는 다음 셋뿐이다.

1. **사용자가 명시적으로 보낸다**: 공유 시트, 단축어, 위젯.
2. **AI 쪽에서 도구를 호출해 기록한다**: MCP.
3. **브라우저 안에서 가로챈다**: 확장 프로그램. 데스크톱과 일부 모바일 브라우저만 가능하다.

### 3.2 경로별 정리

| 경로 | 플랫폼 | 어떻게 | 엔드포인트 필요 여부 | 근거 |
|---|---|---|---|---|
| **iOS 단축어 + 공유 시트 → REST** | iOS | "공유 시트에 표시"를 켠 단축어가 공유된 텍스트를 받아 `Get Contents of URL`(POST, JSON body)로 보낸다. 중첩 JSON을 편집하면 크래시가 나거나 body가 이상하게 가는 버그 보고가 있다. 텍스트 변수로 JSON을 만들어 넘기는 우회법이 알려져 있다. | 필요 | **[공식]** [Request your first API](https://support.apple.com/guide/shortcuts/apd58d46713f/ios), [입력 유형](https://support.apple.com/en-bh/guide/shortcuts/apd7644168e1/ios), **[사례]** [버그 보고](https://discussions-jp-prz.apple.com/thread/254598909) |
| **iOS 단축어 → iCloud Drive inbox에 직접 append** | iOS (iCloud 사용자) | 단축어의 파일 동작("텍스트 파일에 추가")으로 `mneme/inbox/<ios-device_id>/<날짜>.jsonl`에 한 줄을 덧붙인다. **서버가 필요 없고 D3 규칙을 그대로 따른다.** | 불필요 | **[검증 필요]** 단축어가 iCloud Drive 임의 경로에 append할 때 줄바꿈·인코딩·동시 동기화 동작은 실기기 시험이 필요하다 |
| **Android HTTP Shortcuts / Tasker** | Android | 오픈소스 앱 *HTTP Request Shortcuts*가 POST와 사용자 정의 body를 지원한다. 공유 시트로 받은 텍스트를 넘기는 기능은 공식 문서로 확인하지 못했다. Tasker나 MacroDroid로 공유 인텐트를 받아 넘기는 방법이 대안이다. | 필요 | **[공식]** [GitHub](https://github.com/Waboodoo/HTTP-Shortcuts), [F-Droid](https://f-droid.org/en/packages/ch.rmy.android.http_shortcuts) **[검증 필요: 공유 수신]** |
| **Android → Drive/OneDrive에 직접 쓰기** | Android | Drive·OneDrive 앱은 파일에 "덧붙이기"를 지원하지 않는다. 직접 쓰려면 API와 OAuth가 필요해 일반 사용자용으로는 비현실적이다. | API | Google Drive appDataFolder 같은 API는 있다. **[공식]** [appdata](https://developers.google.com/workspace/drive/api/guides/appdata) |
| **원격 MCP 커넥터** | iOS·Android Claude 앱 | 커스텀 커넥터를 웹·데스크톱에서 등록하면 모바일 앱에서도 쓸 수 있다. 모바일에서 직접 등록하는 기능은 베타다. **연결은 사용자 기기가 아니라 Anthropic 클라우드에서 출발하므로 서버가 공용 인터넷에서 접근 가능해야 한다.** 기록 여부는 모델이 `mneme.record`를 호출하느냐에 달려 있어 누락될 수 있다. 시스템 지침이나 프로젝트 지침으로 유도해야 한다. | **공용 HTTPS 필요** | **[공식]** [Connectors FAQ](https://claude.com/docs/connectors/faq), [Use connectors](https://support.claude.com/en/articles/11176164-use-connectors-to-extend-claude-s-capabilities) |
| **브라우저 확장** | 데스크톱 브라우저, iOS Safari(웹 확장), Android Firefox | 채팅 웹앱의 입력을 content script로 잡아 로컬 엔드포인트나 native messaging으로 보낸다. Android Chrome은 확장을 지원하지 않는다. 사이트 DOM이 바뀌면 깨지므로 유지보수 비용이 크다. | 로컬 또는 원격 | **[검증 필요]** (일반 지식이며 이번 조사에서 출처를 확인하지 않음) |
| **웹 (mneme 전용 입력 페이지 / PWA)** | 모든 플랫폼 | 홈 화면에 추가한 작은 폼에서 REST로 보낸다. Android PWA는 Web Share Target으로 공유 시트에 들어갈 수 있다. | 필요 | **[검증 필요]** |

### 3.3 엔드포인트를 누가, 어디서 띄우나

D6은 "엔드포인트가 자기 device_id inbox에 쓴다"고 정했는데, 이는 **엔드포인트가 동기화 폴더가 있는 PC에서 돈다**는 뜻이다. 띄우는 방식별로 정리하면 다음과 같다.

| 방식 | 구성 | 장점 | 단점 |
|---|---|---|---|
| **H1. 상시 켜진 PC + 사설망** | 데스크톱이나 홈서버에서 `mneme serve`를 실행하고, 휴대폰은 Tailscale 같은 VPN으로 접속 | 데이터가 외부로 나가지 않는다. 구성이 D6 그대로다. | PC가 꺼져 있으면 수집이 안 된다. 휴대폰에 VPN 앱이 필요하다. **원격 MCP 커넥터는 공용 주소가 필요해 이 방식으로는 쓸 수 없다.** |
| **H2. 상시 켜진 PC + 공개 터널** | H1에 Cloudflare Tunnel이나 Tailscale Funnel을 붙여 공용 HTTPS를 연다. Funnel은 TLS가 자기 기기에서 끝나고, Cloudflare는 자기 쪽에서 끝내며 접근 제어(Access)를 붙일 수 있다. | 원격 MCP 커넥터를 쓸 수 있다. 라우터 포트를 열 필요가 없다. | 개인 프롬프트를 받는 엔드포인트가 인터넷에 노출된다. **인증(기기별 토큰, MCP는 OAuth)이 필수다.** PC가 꺼지면 수집이 안 된다. **[2차]** [sumguy 비교](https://sumguy.com/tailscale-funnel-vs-cloudflare-tunnel/), [Tailscale 발표](https://tailscale.com/tailscaleup/agenda/from-cloudflare-tunnel-to-tailscale-funnel) |
| **H3. 클라우드 릴레이 + PC 풀러** | 서버리스 함수(작은 큐/KV 저장)가 레코드를 받기만 하고, 사용자 PC의 mneme가 주기적으로 가져가(pull) `inbox/relay-<id>/`에 쓴 뒤 릴레이에서 지운다(ack). | 항상 받을 수 있다. 원격 MCP 커넥터를 쓸 수 있다. PC는 아웃바운드 연결만 한다. | 운영 주체(사용자 계정 또는 프로젝트 호스팅)와 보관 기간·암호화 정책이 필요하다. **D6의 "엔드포인트는 자기 inbox에 쓴다"와 맞지 않는다**(G10). |
| **H4. 서버 없음 (iOS 전용)** | 3.2의 "단축어 → iCloud inbox append" | 운영할 것이 없다. | iCloud 사용자, iOS에만 해당한다. 실기기 검증이 필요하다. |

**권장**: MVP 기본값은 **H1(로컬 `mneme serve`) + H4(iOS 단축어 직결)**로 하고, MCP 커넥터를 원하는 사용자에게만 **H2(터널) 또는 H3(릴레이)**를 선택적으로 제공한다. 어느 경우든 엔드포인트는 DB에 쓰지 않고 inbox에만 쓴다. 이 원칙은 D6을 유지한다.

---

## 4. 00에서 바꾸거나 더할 결정

각 항목에 바꿀 대상 결정과 해결하는 빈틈을 적었다. 총괄이 확정하면 00에 반영한다.

1. **[D3·D4 변경] 쓰는 DB는 로컬에, 동기화 폴더에는 닫힌 스냅샷만 둔다.** (G3)
   - 작성자는 `agentN.db`를 OS 로컬 앱 데이터 경로(동기화 안 됨)에서 연다.
   - 적재·Compact가 끝날 때마다(또는 주기적으로) SQLite backup API나 `VACUUM INTO`로 `<MNEME_HOME>/.tmp-agentN.db`를 만든 뒤 `agentN.db`로 rename해서 발행한다.
   - 다른 기기는 스냅샷을 로컬로 복사해 읽거나, `mode=ro&immutable=1`로만 연다.
   - 동기화 폴더 안에서는 어떤 DB도 쓰기 모드로 열지 않는다. 그러면 `-journal`이 동기화 폴더에 생기지 않는다.
   - 로컬 DB의 저널 모드는 D4의 제약에서 풀리지만, 단순하게 가려면 DELETE를 유지해도 된다.
2. **[D3 보강] 진실의 원천은 inbox JSONL이고, DB는 재구성 가능한 파생물이다.** (G1·G2·G9)
   - 작성자 자신도 원본 레코드를 먼저 자기 inbox에 쓰고, 그다음 적재한다.
   - Compact가 만든 summary 레코드와 `compacted` 표시, 롤오버 이벤트도 작성자 inbox에 **이벤트 줄**로 남긴다.
   - 결과적으로 `mneme rebuild` 하나로 어떤 기기에서든 inbox 전체를 다시 적재해 같은 DB를 얻을 수 있어야 한다.
3. **[D3 변경] 작성자 락은 "리스(lease) + 세대 번호(epoch)"로 하고, 충돌하면 결정적으로 양보한다.** (G1·G2)
   - 락 파일에 `epoch`를 기록한다.
   - 인계받는 기기는 TTL에 더해 **최대 동기화 지연을 감안한 유예 시간**(예: TTL × 3)을 기다린 뒤 `epoch+1`로 락을 잡는다.
   - 락 파일의 충돌 사본(`agentN.db 2.lock`, `-PC`)을 발견하거나, 내가 쓴 락이 다시 읽었을 때 내 것이 아니면 즉시 작성을 멈추고 읽기 전용 기기로 돌아간다.
   - 양보 규칙: `epoch`가 높은 쪽이 이기고, 같으면 `device_id`가 작은 쪽이 이긴다.
   - 2번 덕분에 split-brain이 나도 손실 없이 수렴한다.
4. **[D2 보강] 파일 이름은 정확한 정규식으로만 받아들인다.** (G4·G5)
   - `^agent(0|[1-9][0-9]*)\.db$`에 맞는 것만 DB로 인정한다.
   - 그 밖의 `agent*` 파일(충돌 사본, `.icloud` 스텁)은 "이상 파일"로 경고만 하고 판정에서 뺀다.
   - 보관 여부는 DB 내부를 열지 않고도 알 수 있어야 한다. 규칙은 "`agent{N+1}.db`가 발행돼 있으면 N은 보관"이고, 발행 순서는 **N+1 스냅샷을 먼저 올리고 N에 보관을 표시**하는 쪽이다. 그래야 evict된 옛 DB를 내려받지 않아도 된다.
5. **[D5 변경] 바이트 오프셋 대신 "파일 지문 + id 중복 제거"로 관리한다.** (G6)
   - 처리 기록은 `(경로, 크기, mtime, 내용 해시, 마지막으로 처리한 줄 수)`로 남긴다. 지문이 바뀌었는데 앞부분이 다르면 그 파일 전체를 다시 읽는다(id로 중복 제거).
   - 줄바꿈으로 끝나지 않은 마지막 줄은 다음 회차로 미룬다.
   - inbox 파일은 날짜별로 돌려 크기를 작게 유지한다(이미 D3에 있음).
   - **inbox 파일의 충돌 사본도 glob으로 함께 적재한다.** 합집합이 정답이기 때문이다.
6. **[신규] `device_id`는 설치마다 새로 만들고 동기화 폴더 밖에 저장한다.** (G7)
   - 시작할 때 자기 inbox 폴더에 다른 기기의 흔적이 있는지 확인한다. 예를 들어 `inbox/<id>/.owner` 안의 호스트 지문이 다르면 새 `device_id`를 발급한다.
7. **[신규] 늦게 도착한 레코드 규칙.** (G8)
   - 레코드는 도착 시점의 **활성 DB**에 들어가고, 정렬과 조회는 `created_at` 기준으로 한다.
   - Compact는 "현재 시각 − 정착 구간(settling window, 기본 24시간)"보다 오래된 레코드만 대상으로 한다.
   - 이미 요약된 구간에 늦게 들어온 레코드는 다음 Compact에서 별도로 요약한다. 과거 요약은 고치지 않는다.
8. **[신규] 로컬 고정(pin)을 설치 요건으로 둔다.** (G4)
   - `mneme/` 폴더를 iCloud "다운로드 유지", OneDrive "항상 이 장치에 유지", Google Drive 미러 모드 또는 "오프라인 사용 가능"으로 설정하도록 안내한다.
   - `mneme doctor`가 dataless나 placeholder 상태를 감지하면 경고한다(파일 속성이나 블록 수로 판단).
   - 고정이 무시되는 사례가 보고돼 있으므로 고정만 믿지 말고, inbox 쓰기 실패는 로컬 대기열에 쌓았다가 다시 시도한다.
9. **[D6 변경] 엔드포인트 호스팅 모드를 명시한다.**
   - `local`(H1·H2: 동기화 폴더가 있는 PC에서 자기 inbox에 쓴다)과 `relay`(H3: 클라우드에서 받아 두고, PC 풀러가 `inbox/relay-<id>/`에 쓴다)를 둔다.
   - 어느 모드든 DB에 직접 쓰지 않는다. "작성자 락을 가진 경우만 예외"인 조항은 1·2번과 충돌하므로 **삭제**를 권한다.
   - 공개 노출 시 기기별 bearer 토큰(REST)과 OAuth(원격 MCP)를 필수로 한다.
10. **[신규] 모바일 수집 경로를 MVP 범위로 확정한다.**
    - iOS: 단축어(공유 시트 → REST, 또는 iCloud inbox에 직접 append).
    - Android: HTTP Shortcuts 또는 Tasker → REST.
    - Claude 모바일: 원격 MCP 커넥터(공용 HTTPS 필요, 기록 누락 가능성 명시).
    - 요구사항 1의 "가로채어"는 모바일에서 불가능하므로 **"명시적 공유 또는 도구 호출로 수집"으로 문구를 조정**한다.
    - `source=mobile`일 때는 `meta_json.via`(`shortcut`|`http_shortcuts`|`mcp`|`pwa`)로 경로를 남긴다.
11. **[신규] 플랫폼 지원 등급을 둔다.**
    - Windows용 iCloud는 중복·유실 보고가 가장 많으므로 "비권장(경고 표시)"으로 둔다.
    - Google Drive 스트림 모드는 "고정 필수"로 둔다.
    - 출시 전에 1.2의 **[검증 필요]** 항목(충돌 사본 실제 이름, File Provider 경로의 잠금·원자적 rename, 단축어 append)을 실기기 매트릭스로 시험한다.
