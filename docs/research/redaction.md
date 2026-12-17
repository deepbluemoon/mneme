# D16 민감정보 가림(Redaction) 구현 재료 조사

- 작성일: 2026-12-15
- 대상: `docs/design/00-decisions.md` v3 **D16 (민감정보 가림)**
- 범위: 공개 문서·설정·소스 구조 조사만 수행(설치·실행 없음).
- 결론 요약: **코드 의존 없이 규칙 데이터만 추출해 쓰기에는 `gitleaks.toml`(MIT)과 `Trivy` 시크릿 YAML 규칙(Apache 2.0)이 가장 적합**하다. 반면 `trufflehog`(AGPL-3.0)는 라이선스 전염성과 라이브 검증 전제 때문에 직접 의존을 피해야 하며, `detect-secrets`(Apache 2.0)는 **고엔트로피(Base64 `4.5` / Hex `3.0`) 휴리스틱 설계**를 참고하되 MVP 코어에는 외부 런타임 의존 없이 표준 정규식(Python `re` 또는 RE2 호환) + 경량 엔트로피 함수로 직접 구현하는 것이 가장 빠르고 안전하다.

> 출처 표기: **[공식]** 제작사·프로젝트 공식 문서 및 GitHub 저장소, **[2차]** 기술 분석·비교 정리.

---

## 1. 후보 도구·규칙 목록 비교

| 후보 | 라이선스 | 코드 의존 없이 규칙 데이터 추출 | 오탐 억제·속도 특성 | 런타임·언어 의존 | mneme 적합도 |
|---|---|---|---|---|---|
| **gitleaks (`gitleaks.toml`)** | **MIT** | **가능(매우 쉬움)**. TOML 파일에 `id`, `regex`, `keywords`, `entropy`, `allowlist`가 선언형으로 분리돼 있음 | `keywords` 선행 필터 + RE2 정규식(선형 시간, ReDoS 없음) + Shannon 엔트로피 + allowlist로 속도가 빠르고 오탐이 적음 | Go 바이너리(단, 규칙 데이터만 가져오면 Go 불필요) | **최상(규칙 원천 1순위)** |
| **Yelp `detect-secrets`** | **Apache 2.0** | **부분 가능**. 서비스별 regex는 Python 플러그인 클래스 안에 있고, 핵심 가치는 Base64/Hex 엔트로피 휴리스틱 | 정규식 + Shannon 엔트로피(`base64_limit=4.5`, `hex_limit=3.0`) + 순수 숫자 감점 로직. 라이브 호출 없이 로컬 동작 | Python 패키지(`pip install detect-secrets`) | **상(엔트로피 기준 참고)** |
| **TruffleHog (v3+)** | **AGPL-3.0** | **어려움**. 수백 개 탐지기가 `pkg/detectors/` Go 구조체·검증 코드와 결합돼 있음 | 정규식 매칭 후 **실제 API 호출로 유효성 검증(Verification)**을 수행해 오탐을 줄이나, 네트워크 호출이 느리고 수집 경계(hook)에 부적합 | Go (정적 링크 시 **AGPL-3.0 전염 주의**) | **하(의존 비권장)** |
| **GitHub Secret Scanning 패턴** | **문서 공개(서비스 사유)** | **참고 목록만 가능**. 지원 토큰 접두사·제공사 목록은 문서로 공개돼 있으나, 전체 정규식 엔진 파일이 오픈소스 패키지로 배포되진 않음 | 제공사별 정확한 토큰 접두사(prefix)와 체크섬 규칙이 잘 정리돼 있어 오탐이 극히 낮음 | GitHub 플랫폼 내장(로컬 라이브러리 아님) | **중(체크리스트 참고)** |
| **ripsecrets** *(추가 1)* | **MIT** | **어려움**. 규칙이 Rust 코드 내에 내장돼 있음 | 확률론 기반 휴리스틱과 보수적 규칙으로 **매우 낮은 오탐률과 빠른 속도**를 목표로 함(pre-commit 용) | Rust 바이너리 | **중(오탐 억제 아이디어 참고)** |
| **Aqua Trivy (Secret Scanner)** *(추가 2)* | **Apache 2.0** | **가능**. YAML 기반 시크릿 규칙(`--secret-config`)과 `builtin-allow-rules` 구조가 명확함 | `keywords` 선행 필터 + regex + 내장 allowlist 조합으로 속도와 오탐 균형이 좋음 | Go 바이너리(YAML 규칙만 참고 시 Go 불필요) | **상(YAML 규칙·allowlist 참고)** |

### 후보별 상세 메모

1. **gitleaks (`gitleaks.toml`)** — **[공식]** [gitleaks/gitleaks](https://github.com/gitleaks/gitleaks)
   - `[[rules]]` 블록마다 `id`, `description`, `regex`, `keywords`, `entropy`, `[rules.allowlist]`가 분리돼 있어, 라이선스(MIT) 고지 하에 필요한 규칙만 YAML/JSON/파이썬 테이블로 옮기기 가장 좋다.
   - 정규식이 Go RE2 호환 문법이라 Python `re`에서도 역추적(catastrophic backtracking) 위험이 적은 패턴을 고르기 좋다(단, Python `re`에서는 lookaround 남용을 피하고 RE2 스타일을 유지해야 한다).
2. **Yelp `detect-secrets`** — **[공식]** [Yelp/detect-secrets](https://github.com/Yelp/detect-secrets)
   - Apache 2.0이며 Python 생태계와 바로 맞지만, 플러그인 전체를 의존성으로 넣으면 hook 실행(수십 ms 이내 목표) 시 import 오버헤드와 불필요한 파일 스캔/baseline 로직이 따라온다.
   - 대신 `Base64HighEntropyString`(기본 `4.5`), `HexHighEntropyString`(기본 `3.0`)의 Shannon 엔트로피 계산식과 "순수 숫자열/반복 문자 감점" 아이디어는 30줄 내외의 순수 Python 함수로 그대로 구현할 수 있다.
3. **TruffleHog** — **[공식]** [trufflesecurity/trufflehog](https://github.com/trufflesecurity/trufflehog)
   - AGPL-3.0이라 라이브러리 직접 링크/포함 시 라이선스 전염 위험이 있다. 또한 프롬프트 수집 직전(로컬 hook/CLI)에 외부 API로 토큰 생존 여부를 찌르는 방식은 지연·오프라인 실패·프라이버시 측면에서 mneme D16에 맞지 않는다.
4. **GitHub Secret Scanning 패턴** — **[공식]** [Supported secret scanning patterns](https://docs.github.com/en/code-security/secret-scanning/introduction/supported-secret-scanning-patterns)
   - 제공사(OpenAI, Anthropic, GitHub, AWS, GCP, Slack, Stripe 등)가 공식 채택한 접두사(`sk-`, `sk-ant-`, `ghp_`, `github_pat_`, `AKIA`, `AIza`, `xoxb-` 등)를 누락 없이 챙기는 기준표로 활용한다.
5. **ripsecrets / Trivy** — **[공식]** [sirwart/ripsecrets](https://github.com/sirwart/ripsecrets), [aquasecurity/trivy](https://github.com/aquasecurity/trivy)
   - `ripsecrets`(MIT)는 "짧은 hook 실행에서 오탐으로 사용자 작업을 방해하지 않는다"는 보수적 철학이 mneme와 닮아 있다. `Trivy`(Apache 2.0)는 `keywords` 선행 매칭으로 정규식 평가 횟수를 줄이는 최적화와 `allow-rules` 구조가 유용하다.

---

## 2. MVP 최소 규칙 묶음 제안 (16종)

> 원칙: **접두사(prefix)가 명확한 토큰은 정규식만으로 즉시 가리고(오탐 0에 가까움)**, 접두사가 없는 일반 비밀값(`api_key=...`, `Bearer ...`)은 **문맥 키워드 + 엔트로피**를 함께 본다. 치환 표기는 `[REDACTED:<rule_id>]`로 통일해 `meta_json.redacted` 집계와 맞춘다.

| # | rule_id | 대상 비밀값 | 탐지 특징 (접두사·구조) | 오탐 주의점 |
|---|---|---|---|---|
| 1 | `openai_key` | OpenAI API 키 | `sk-proj-[A-Za-z0-9_-]{20,}`, `sk-[A-Za-z0-9]{20,}` | `sk-ant-`와 겹치지 않도록 순서/부정 조건 구분 |
| 2 | `anthropic_key` | Anthropic API 키 | `sk-ant-api03-[A-Za-z0-9_-]{20,}` | - |
| 3 | `github_token` | GitHub PAT·OAuth·App | `(ghp\|gho\|ghu\|ghs\|ghr)_[A-Za-z0-9]{36,}`, `github_pat_[A-Za-z0-9_]{22,}` | - |
| 4 | `aws_access_key` | AWS Access Key ID | `(A3T[A-Z0-9]\|AKIA\|AGPA\|AIDA\|AROA\|AIPA\|ANPA\|ANVA\|ASIA)[A-Z0-9]{16}` | 대문자+숫자 20자라 단독 오탐 매우 적음 |
| 5 | `aws_secret_key` | AWS Secret Access Key | 키워드(`aws_secret`, `secret_access_key`) 인접 40자 `[A-Za-z0-9/+=]{40}` + 엔트로피 | 키워드 없이 40자 영숫자만 잡으면 파일 경로/해시 오탐 |
| 6 | `gcp_api_key` | Google Cloud / Gemini API 키 | `AIza[0-9A-Za-z_-]{35}` | - |
| 7 | `slack_token` | Slack Bot/User/App 토큰 | `xox[baprs]-[0-9A-Za-z-]{10,}` | - |
| 8 | `slack_webhook` | Slack Incoming Webhook | `https://hooks\.slack\.com/services/T[A-Z0-9]+/B[A-Z0-9]+/[A-Za-z0-9]+` | URL 전체 중 토큰 경로만 가리거나 전체 가림 |
| 9 | `stripe_key` | Stripe Live/Restricted 키 | `(sk\|rk)_live_[0-9A-Za-z]{24,}` | `sk_test_`는 선택(보통 제외해 오탐 축소) |
| 10 | `huggingface_token` | Hugging Face 토큰 | `hf_[A-Za-z0-9]{30,}` | - |
| 11 | `pypi_npm_token` | 패키지 저장소 토큰 | `pypi-AgEIcHlwaS5vcmc[A-Za-z0-9_-]{50,}`, `npm_[A-Za-z0-9]{36}` | - |
| 12 | `jwt_token` | JWT (Bearer 등) | `eyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}` | 길이가 짧은 예시 문자열 제외(각 파트 10자 이상) |
| 13 | `private_key_pem` | PEM 개인키 블록 | `-----BEGIN (RSA \|EC \|OPENSSH \|PGP \|)PRIVATE KEY-----[\s\S]*?-----END .*PRIVATE KEY-----` | 시작 헤더만 있고 본문 없는 마크다운 예시는 본문 길이(예: 64자+)로 구분 |
| 14 | `db_conn_password` | DB/URL 내장 비밀번호 | `(postgres\|postgresql\|mysql\|mongodb(\+srv)?\|redis)://[^:\s/]+:([^@\s]{4,})@` | 비밀번호 캡처 그룹만 `[REDACTED:db_conn_password]`로 치환(호스트·DB명은 맥락 유지) |
| 15 | `auth_header` | HTTP Authorization 헤더 | `(?i)(authorization\s*[:=]\s*(bearer\|basic)\s+)([A-Za-z0-9._~+/=-]{16,})` | `<token>`, `YOUR_TOKEN` 등 플레이스홀더 allowlist 제외 |
| 16 | `generic_kv_secret` | 일반 키-값 할당 비밀값 | `(?i)(api_?key\|secret\|password\|passwd\|token\|access_token)\s*[:=]\s*["']?([^\s"']{16,})["']?` + **고엔트로피 검증** | 반드시 엔트로피·플레이스홀더 필터와 함께 사용 |

---

## 3. 고엔트로피 문자열 판단 기준 제안

프롬프트에는 코드, UUID, Git 커밋 해시, 에러 로그, URL이 자주 섞이므로 **단독 고엔트로피 탐지(문맥 없이 랜덤해 보이는 모든 문자열 차단)는 오탐이 너무 많아 쓰지 않는다.**

1. **적용 조건 (AND 조건)**:
   - 위 `generic_kv_secret`·`aws_secret_key` 같은 **키워드/할당 문맥** 안에 있거나,
   - 명확한 토큰 구분자(공백/`=`/`:` 뒤)에 놓인 **길이 20자 이상**(Hex는 32자 이상) 단일 토큰일 때만 엔트로피를 계산한다.
2. **Shannon 엔트로피 임계값** (`detect-secrets` 기본값 기준):
   - **Base64 문자셋**(`[A-Za-z0-9+/=_-]`): `H >= 4.5`
   - **Hex 문자셋**(`[0-9a-fA-F]`): `H >= 3.0`
3. **오탐 제외(Allowlist) 규칙**:
   - 표준 UUID(`^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$`)
   - Git 커밋/SHA-256 해시 단독 언급(예: `commit [0-9a-f]{40}`, `sha256:[0-9a-f]{64}`)
   - 흔한 플레이스홀더(`example`, `placeholder`, `your_api_key`, `changeme`, `xxxxxxxx`) 및 동일 문자 반복

---

## 4. 경로 가림 규칙 제안 (D16 준수)

1. **홈 디렉토리 절대경로 → `~` 치환 (1순위)**:
   - macOS: `/Users/<username>/...` → `~/...`
   - Linux: `/home/<username>/...` → `~/...`
   - Windows: `C:\Users\<username>\...` (또는 `C:/Users/<username>/...`) → `~/...`
   - 이유: 작업 디렉토리 맥락(`~/cca/mneme`)은 LLM 맥락 주입에 필요하므로 살리고, OS 계정명(`<username>`)만 제거한다.
2. **홈 바깥 민감 경로 → 단방향 해시 치환 (2순위)**:
   - 시스템·외부 마운트·사내 경로 등 설정된 `redact_path_prefixes`(예: `/Volumes/`, `/mnt/`, 사용자 지정 사내 루트) 또는 `~` 밖의 비표준 루트 아래 개인/프로젝트 식별자가 포함된 경로는 `<prefix>#<sha256[:8]>`(또는 `path#<sha256[:8]>`)로 가린다.
   - 해시 길이는 앞 **8자리(32비트)**면 개인 로컬 환경에서 동일 경로 재식별·구분용으로 충분하며, 원문 복원은 불가능하다.
3. **메타데이터 기록 (`meta_json.redacted`)**:
   - 가림이 1건 이상 발생했을 때만 `meta_json.redacted = {"count": N, "kinds": ["openai_key", "home_path"]}`를 기록하고, 가려진 원문은 로컬 로그·임시 파일·DB 어디에도 남기지 않는다.
