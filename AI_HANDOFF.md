# AI 작업 인수인계 — ImageDuplicateFinder

> 이 문서는 이 저장소를 이어서 작업하는 AI를 위한 **누적 인수인계 문서**다.
> 다음 작업자는 코드를 수정하기 전에 이 문서와 README를 먼저 읽고, 작업이 끝날 때마다 이 파일의 현재 상태, 변경 이력, 검증 결과, 다음 작업을 갱신한다.
> 확인하지 않은 동작을 검증 완료로 표현하지 말고, 실제 테스트를 실행하지 않았다면 반드시 그 사실을 기록한다.

## 1. 저장소 및 조사 기준

- 저장소: https://github.com/LillyTools/ImageDuplicateFinder
- 기본 브랜치: `main`
- 최초 최적화 조사 기준 HEAD: `e4199e752b78d5d50d590a592079c79097912d49`
- 최신 인수인계 갱신: 2026-12-14
- 최신 코드 조사/수정 기준: 2026-12-14 (없는 파일 정리 성능 경로)
- 현재 검증 범위: GitHub main의 정적 코드 검토 및 변경 파일 재조회
- 이번 최적화 작업에서 실행한 테스트: **미실행**. 현재 런타임에서 GitHub clone이 실패해 원격 파일 편집/정적 확인만 수행했다.
- HEAD의 GitHub commit status 조회 결과: 상태 항목 없음. 저장소 트리에서도 `.github/workflows`가 확인되지 않았다. CI가 설정되어 있다고 가정하지 말 것.

## 2. 프로그램 구조와 현재 최적화

현재 프로그램은 Python/Tkinter GUI 기반 이미지 중복 탐색기다. 핵심 경로는 다음과 같다.

1. `collector.py`가 폴더를 순회하고 비교 대상 경로를 수집한다.
2. 해시 프로듀서가 `hasher.py`의 배치 함수를 호출한다.
3. `hasher.py`는 `ProcessPoolExecutor`로 이미지 디코딩 및 aHash/pHash/dHash/wHash/bHash 계산을 병렬 수행한다.
4. 해시 결과는 최대 20개 배치를 담는 `Queue(maxsize=20)`에 전달된다.
5. 비교 컨슈머는 `ThreadPoolExecutor` 작업으로 파일별 비교를 실행하고, BK-Tree를 증분 조회/삽입한다.
6. 캐시와 결과는 SQLite WAL DB에 저장된다. DB 쓰기는 별도 스레드가 배치로 처리한다.
7. 결과 UI는 별도 스레드에서 미리보기 이미지를 디코딩하고 Tk UI 업데이트는 `win.after`로 UI 스레드에 위임한다.

### 이미 구현된 최적화

- **프로세스 기반 해시 병렬화**: 이미지 해싱은 CPU 작업을 프로세스 풀로 분리한다. 기본 워커 수는 CPU 코어 수 기반이며 최대 32개로 제한한다.
- **비교 스레드 풀**: 비교 워커 수도 자동 또는 설정값으로 조정되며 최대 32개다.
- **해시 배치 처리**: `hash_precompute_batch_size` 기준으로 해시를 묶어 계산한다.
- **파이프라인 처리**: 해시 계산과 후보 비교를 별도 producer/consumer 흐름으로 겹친다.
- **제한된 해시 배치 큐**: 큐 자체는 20개 배치로 제한해 생산자 측에 일부 backpressure를 제공한다.
- **BK-Tree 후보 탐색**: 해시 정수의 XOR와 `int.bit_count()`를 활용해 허용 해밍 거리 안의 후보를 찾는다. 새 파일 해시를 비교하면서 트리에 삽입하는 증분 방식이다.
- **SQLite 캐싱**: 파일 해시, 비교 해밍 거리, 비교 진행 상태, 중복 결과를 알고리즘/해시 크기별 테이블로 분리해 저장한다.
- **SQLite 쓰기 일괄화**: WAL, `synchronous=NORMAL`, 별도 쓰기 스레드, `executemany`, 기본 1,000건 또는 2초 간격 flush를 사용한다.
- **증분 비교**: `compare_progress` 기록을 활용해 이미 처리한 파일을 기준으로 신규 파일을 선별한다.
- **비교 결과 재사용**: 기존 비교 해밍 거리를 저장하고 현재 tolerance로 재판정한다.
- **재해시 설정**: 파일 수정 시각 및 크기 변경을 바탕으로 캐시 무효화 동작을 설정할 수 있도록 UI가 존재한다. 단, 현재 구현에는 아래의 심각한 불일치가 있다.
- **결과 미리보기 비동기화**: 미리보기 디코딩/리사이즈는 백그라운드 스레드, `PhotoImage` 생성은 UI 스레드에서 수행한다.
- **미리보기 캐시**: 파일 경로/mtime/size를 키로 PIL 이미지를 재사용한다. 약 200개 항목 제한을 두지만 LRU는 아니며 임계치에서 전체 캐시를 비운다.

**종합 평가:** 핵심 탐색 경로의 병렬화·캐시·후보 축소·UI 비동기화는 이미 상당 부분 구현되어 있다. 아키텍처 관점에서는 중상 수준이다. 그러나 메모리 상한과 작업 큐 backpressure가 전체 파이프라인에 적용된 상태는 아니며, 실제 대용량 성능 벤치마크도 확인되지 않았다. 따라서 “수십만 장에서도 최적화가 검증 완료됐다”고 단정할 근거는 없다.

## 3. 우선순위가 높은 문제 및 위험

### P0 — [수정 반영, 테스트 미실행] 재해시 캐시 무효화 로직

파일: [hasher.py](https://github.com/LillyTools/ImageDuplicateFinder/blob/main/hasher.py#L26-L61)  
기존 기대 동작 테스트: [tests/test_rehash_logic.py](https://github.com/LillyTools/ImageDuplicateFinder/blob/main/tests/test_rehash_logic.py#L1-L100)

- 기존 구현은 두 재해시 옵션이 모두 꺼져 있으면 mtime/size가 바뀌어도 캐시를 유효한 것으로 처리하는 오류가 있었다.
- 2026-12-13 수정에서 기본 경로를 `mtime_changed or size_changed`로 변경했다.
- 옵션 중 하나만 켜져 있으면 체크된 속성만 무효화 조건으로 쓰고, 둘 다 켜져 있으면 둘 중 하나가 변할 때 재계산하는 기존 의도는 유지했다.
- 기존 `test_default_both_unchecked()` 및 `test_config_error_uses_default()`의 기대 동작과 구현을 일치시켰다.
- 테스트 코드는 실행하지 못했으므로 통과 여부는 미확인이다.

**후속 검증:** `python tests/test_rehash_logic.py` 실행 후 실제 SQLite 해시 캐시에서 mtime/size가 바뀐 이미지가 재해시되는 통합 테스트를 추가한다.

### P1 — [수정 반영, 테스트 미실행] 중단된 해시 배치의 실패 오판정

파일:
- [hasher.py](https://github.com/LillyTools/ImageDuplicateFinder/blob/main/hasher.py#L411-L520)
- [collector.py](https://github.com/LillyTools/ImageDuplicateFinder/blob/main/collector.py#L530-L555)
- 회귀 테스트: [tests/test_pipeline_smoke.py](https://github.com/LillyTools/ImageDuplicateFinder/blob/main/tests/test_pipeline_smoke.py)

- `precompute_hashes()`는 이제 `_compute_hash_batch()`가 결과를 반환하지 않은 경로를 `None` 실패 캐시에 넣지 않고 건너뛴다.
- `collector.py`도 배치 결과에 명시적으로 존재하면서 값이 `None`인 경로만 실패 파일로 표시한다.
- 실제 이미지 디코딩 실패(`path: None`)는 기존처럼 실패로 기록하고, 중단으로 Future 결과가 오지 않은 경로는 다음 실행에서 다시 처리할 수 있게 구분했다.
- `test_cancelled_hash_batch_does_not_cache_missing_paths()`를 추가해 실제 실패와 취소된 경로를 구분하는 회귀 테스트를 등록했다.
- 테스트 코드는 실행하지 못했으므로 통과 여부는 미확인이다.

**후속 검증:** `python tests/test_pipeline_smoke.py` 실행. 이후 중단 직후 재실행하여 미완료 경로가 실제로 다시 해시되는 end-to-end 테스트를 추가한다.

### P1 — [일부 개선] `max_memory_mb`는 전역 메모리 상한이 아님

파일: [comparator.py](https://github.com/LillyTools/ImageDuplicateFinder/blob/main/comparator.py#L498-L554)  
공유 캐시: [state.py](https://github.com/LillyTools/ImageDuplicateFinder/blob/main/state.py#L11-L40)

- 2026-12-13 수정으로 `preload_compare_cache()`의 `fetchall()`을 `fetchmany(1000)` 반복 조회로 교체했다. 비교 캐시 전체 행을 임시 리스트로 만드는 피크 메모리를 줄인다.
- `max_memory_mb` 제한은 여전히 행당 100바이트 근사치다. 실제 Python 문자열, tuple, dict 오버헤드와 일치하는 엄밀한 메모리 상한은 아니다.
- 이 제한은 preload 과정에만 적용된다. 이후 `add_compare_record()`가 새 항목을 계속 `compare_memory_cache`에 추가한다.
- `hash_memory_cache`, `image_sizes`, `_hash_int_cache`, `duplicate_pairs`, `all_hashes` 등 다른 전역/파이프라인 메모리 구조에는 명시적인 크기 제한이나 eviction이 보이지 않는다.
- `database.py`의 쓰기 대기열도 Python list 기반이며 최대 길이 제한이 보이지 않는다.

**다음 작업:** 메모리 사용량을 실제 측정하고 비교 캐시 LRU/용량 제한, 해시 캐시 세대별 정리, DB 쓰기 대기열 상한을 설계한다. `max_memory_mb` 이름과 설명이 실제로 제한하는 범위를 일치시킨다. 단일 캐시에만 제한을 적용하고 전체 메모리 제한이라고 표현하지 않는다.

### P1 — [수정 반영, 부하 검증 미실시] 비교 Future 누적

파일: [collector.py](https://github.com/LillyTools/ImageDuplicateFinder/blob/main/collector.py#L686-L780)

- 비교 컨슈머에 `max_pending_futures = max(1, max_workers * 4)` 상한을 추가했다.
- 상한에 도달하면 `wait(FIRST_COMPLETED)`로 완료 작업을 수거한 뒤 새 작업을 제출한다.
- 각 배치 뒤에도 완료 Future를 일부 수거하며, executor 종료 후 남은 Future의 결과/예외를 수거한다.
- 이로써 executor 내부 작업 큐에 Future가 무제한 제출되는 경로를 제한했다.
- 아직 대형 데이터셋에서 실제 피크 Future 수, 처리량, RSS를 측정하지 않았다.

**후속 검증:** 수만 파일 규모에서 미완료 Future 상한, 처리량, 메모리를 측정한다. 이후 설정 가능한 상한이 필요한지 결정한다. 해시 결과 자체를 보유하는 `all_hashes`는 여전히 전체 대상에 비례하므로 별도 메모리 관리 대상이다.

### P2 — BK-Tree 락이 검색/삽입 구간을 직렬화

파일:
- [collector.py](https://github.com/LillyTools/ImageDuplicateFinder/blob/main/collector.py#L584-L606)
- [bk_match.py](https://github.com/LillyTools/ImageDuplicateFinder/blob/main/bk_match.py#L25-L70)

- 비교 워커는 BK-Tree의 `query()`와 `insert()`를 같은 락 안에서 실행한다.
- 안전성은 확보하지만 트리 검색 구간이 모든 비교 워커 사이에서 직렬화된다.
- BK-Tree는 균형 트리가 아니며 데이터 분포와 tolerance에 따라 탐색 성능이 저하될 수 있다.
- 매 query가 후보 리스트를 만들어 반환하므로 tolerance가 크거나 비슷한 해시가 몰리면 후보 리스트 메모리도 커질 수 있다.

**다음 작업:** 우선 실제 데이터셋에서 락 대기 시간과 query 방문 노드 수를 계측한다. 정확성 테스트와 기준 벤치마크 없이 트리 구조를 병렬화하거나 교체하지 않는다. 해시 공간 분할/샤딩은 중복 누락 가능성을 검증한 뒤 검토한다.

### P2 — 파일 수집 단계에 이미지 확장자 사전 필터가 없음

파일: [collector.py](https://github.com/LillyTools/ImageDuplicateFinder/blob/main/collector.py#L130-L167)

현재 확인한 파일 수집 코드는 디렉터리를 순회하며 `os.path.isfile()`만 확인하고, 확장자 또는 Pillow 지원 이미지 형식으로 사전 필터링하지 않는다. 따라서 비이미지 문서/압축 파일 등이 많은 폴더에서는 프로세스 풀에 실패할 파일을 반복 전달할 수 있다.

**다음 작업:** Pillow의 지원 확장자 레지스트리 등 안전한 허용 목록을 검토하고, 확장자 없는 유효 이미지 처리 정책을 정한 뒤 필터링한다. 지원 형식 누락과 대소문자 확장자 문제 테스트를 추가한다.

### P2 — 문서와 실제 구현의 불일치

- README는 “해시 접두사 버킷 + BK-Tree”를 현행 주요 경로로 설명한다. 하지만 현재 활성 경로 `_run_compare_branch()`는 `_run_hash_compare_pipeline()`을 직접 호출하고, 이 흐름은 증분 BK-Tree를 사용한다. `build_hash_buckets()` / `collect_candidate_pairs()` 등의 접두사 버킷 함수는 collector에서 import되지만 현재 메인 흐름에서 사용되지 않는 것으로 확인된다.
- README의 `hash_size` 기본값/단위 표기가 틀렸다. 실제 UI는 `[8, 16, 32, 64]` 중 선택하며 기본값은 8이다. ImageHash의 `hash_size`는 한 변의 크기이므로 8은 64비트, 16은 256비트, 32는 1,024비트, 64는 4,096비트다. README 설정 표의 “64 기본, 64=8×8, 128=11×11, 256=16×16”은 실제 코드와 맞지 않는다.
- README의 일부 리소스 기본값도 코드 기본값과 다르다. `collector._resolve_compare_options()` 기본값은 `max_compare_files=0`, `max_hash_compute_files=0`, `max_memory_mb=0`, `hash_precompute_batch_size=1000`이다. README 표에는 각각 10000, 5000, 16000, 5000으로 기재되어 있다.
- `requirements.txt`에는 FAISS가 없다. 그러나 루트의 `faiss_batch_phash.py`는 실행 시 `faiss` import가 필수다. 이 스크립트는 현행 GUI의 활성 파이프라인에서 호출되지 않는 별도/레거시 도구로 보이며, FAISS 없이 실행하면 시작 단계에서 실패한다. 선택 기능인지 제거 대상인지 README에 명시할 필요가 있다.
- README는 `run.bat`를 안내하지만 현재 저장소 트리에는 `_run.bat`만 있고 `run.bat`은 확인되지 않는다.

**다음 작업:** 메인 경로 기준으로 README를 바로잡고, 사용하지 않는 helper/FAISS 스크립트는 목적을 확인한 뒤 유지·이동·삭제 중 하나를 결정한다. 기능 삭제는 사용자 확인 없이 하지 않는다.

## 4. 성능 최적화 수준 평가

| 영역 | 현재 상태 | 평가 |
|---|---|---|
| 해시 계산 | ProcessPoolExecutor, 배치 계산, 메모리/DB 캐시 | 구현됨 |
| 후보 축소 | 활성 파이프라인의 증분 BK-Tree | 구현됨, 락 경합/퇴화 측정 필요 |
| 비교 실행 | ThreadPoolExecutor, 최대 32 워커, 미완료 Future 최대 워커 수×4 | 제출량 상한 구현, 대형 부하 검증 필요 |
| DB | WAL, 일괄 비동기 쓰기, 테이블 분리 | 구현됨, 큐 메모리 상한 미확인 |
| 증분 실행 | 진행 상태 및 비교 캐시 | 재해시 기본 로직 및 취소 배치 오판정 수정, 통합 검증 필요 |
| 메모리 관리 | 비교 캐시 preload 일부 제한, 미리보기 캐시 약 200개 | 부분 구현, 전체 메모리 제한 아님 |
| UI 응답성 | 비동기 미리보기 및 Tk 스레드 위임 | 구현됨 |
| 성능 검증 | 기능 테스트 일부 존재 | 대규모 벤치마크/메모리 프로파일 근거 없음 |

최적화 수준을 수치 백분율로 표현할 실측 근거는 없다. 지금 단계에서 가장 큰 효과가 기대되는 개선은 새 알고리즘 추가보다 **캐시 정확성 수정 → 중단 처리 정확성 → Future/캐시/DB 큐 메모리 상한 → 대표 데이터셋 벤치마크** 순서다.

## 5. 다음 AI가 따라야 할 권장 작업 순서

1. `python tests/test_rehash_logic.py`와 `python tests/test_pipeline_smoke.py`를 실행해 이번 수정 사항을 검증한다.
2. 중단 직후 다시 실행하는 end-to-end 테스트를 추가해 미완료 해시가 재시도되는지 확인한다.
3. 전역 캐시와 DB 쓰기 대기열의 메모리 사용을 측정하고 제한 정책을 설계한다. 특히 `preload_compare_cache()`의 `fetchall()`을 streaming 조회로 바꾸는 방안을 검토한다.
4. 1만/5만/10만 장 등 대표 규모 테스트 데이터셋을 준비해 처리량, RSS 메모리, 피크 Future 수, DB 크기, UI 응답성을 기록한다.
5. 측정 결과로 BK-Tree 락 경합/퇴화 및 파일 스캔 필터링을 개선한다.
6. README의 알고리즘 설명, 기본값, 실행 파일 안내를 현재 코드와 일치시킨다.

**주의:** 성능 개선을 적용할 때는 먼저 동일 데이터셋/동일 설정의 기준 측정값을 남기고, 변경 후 동일 조건으로 비교한다. 중복 누락 여부와 취소 후 이어하기 정확성을 성능보다 먼저 검증한다.

## 6. 이번 작업 변경 이력

### 2026-12-13 — 1차 최적화 수정

- [hasher.py 수정](https://github.com/LillyTools/ImageDuplicateFinder/commit/24822cba3e5845bbc69b0a5011cd8f3104484977): 기본 재해시 조건에서 mtime 또는 파일 크기가 바뀌면 캐시를 무효화하도록 수정했다. 중단으로 Future 결과가 없는 경로는 실패 캐시에 기록하지 않도록 수정했다.
- [collector.py 수정](https://github.com/LillyTools/ImageDuplicateFinder/commit/8ac35a5e1faa62eeccb41c967b486e578569dd2a): 실제 결과가 `None`인 파일만 해시 실패 처리하고, 비교 워커의 미완료 Future 수를 최대 워커 수의 4배로 제한했다.
- [회귀 테스트 추가](https://github.com/LillyTools/ImageDuplicateFinder/commit/8ec68812d1222b04b40f835c38a82463c0a91d7c): 부분 해시 배치에서 취소된 경로가 실패 캐시에 기록되지 않는지 검사하는 테스트를 추가했다.
- [비교 캐시 preload 개선](https://github.com/LillyTools/ImageDuplicateFinder/commit/50345846b179d3faf60739b2a67706528026d1e4): SQLite `fetchall()`을 `fetchmany(1000)` 스트리밍 조회로 바꿔 전체 행 목록이 한꺼번에 메모리에 적재되는 것을 방지했다. 단, 비교 캐시 자체의 상한은 아직 별도 문제다.
- [테스트 실행부 문법 수정](https://github.com/LillyTools/ImageDuplicateFinder/commit/3f99107b86647629365f75b42545c9e2707a245f): 새 회귀 테스트를 직접 실행하는 `__main__` 구간의 줄바꿈 오류를 수정했다.
- [전체 파일 경로 목록 복사 제거](https://github.com/LillyTools/ImageDuplicateFinder/commit/6c3826ca8e4ada9d76b87b63f9f545823d2c1e29): 대상 경로 리스트가 이후 변경되지 않는 점을 활용해 `compare_file_paths`와 해시 프로듀서가 동일한 리스트를 재사용하도록 했다. 대형 폴더에서 전체 경로 포인터 배열의 중복 할당을 줄인다.
- 테스트 실행: **실행하지 못함**. 작업 실행 환경에서 GitHub 저장소를 로컬 clone할 수 없었고, 원격 GitHub 파일 편집 기능만 사용 가능했다. 따라서 코드 반영은 확인했지만 테스트 통과를 주장하지 않는다.
- 아직 남은 큰 작업: 전체 메모리 상한, DB write queue 제한, BK-Tree 성능 계측, 실대형 벤치마크.

### 2026-12-13 — 최초 최적화 현황 조사 및 인수인계 문서 추가

- 저장소 HEAD `e4199e7` 기준 핵심 파이프라인, 해시 계산, 비교 캐시, SQLite 쓰기, BK-Tree, 미리보기 로직을 정적으로 검토했다.
- 코드 변경이나 테스트 실행은 하지 않았다.
- 확인된 주요 위험: 재해시 구현/테스트 불일치, 중단된 해시 배치의 실패 처리 가능성, 전역 메모리 상한 부재, 비교 Future 누적 가능성.
- `AI_HANDOFF.md`를 누적 인수인계 문서로 추가했다.
- README에 이 문서를 다음 AI의 필독 문서로 안내했다.

## 7. 매 작업 종료 시 갱신할 항목

다음 AI는 매번 아래 항목을 갱신한다.

- 조사/수정 기준 HEAD SHA
- 변경한 파일과 각 변경 이유
- 해결한 인수인계 항목 및 미해결 항목
- 실행한 테스트 명령과 실제 결과
- 성능 개선이라면 이전/이후의 동일 조건 측정값
- 다음 작업에서 가장 먼저 할 일

테스트를 실행하지 않았다면 “실행하지 않음”으로 남긴다. 코드상 예상과 실제 실행 결과를 혼동하지 않는다.


## 7. 2026-12-13 — 중복 결과창 대규모 성능 최적화

### 확인한 주요 병목

ui_results.py, results.py, comparator.py의 결과 로드/표시 경로를 정적으로 검토했다.

- refresh_search_list()가 검색 결과 목록의 옵션 메타데이터만 읽으면 되는데도 표준 JSON 결과 파일마다 json.load()로 전체 groups를 역직렬화하고 있었다.
- JSON/DB 결과 로더가 화면에 필요한 그룹을 읽은 직후 그룹 내 모든 파일 조합을 duplicate_pairs에 재구성했다. 그룹 크기가 N이면 N×(N-1)/2 조합이 생기는 제곱 복잡도 경로였다.
- DB 결과 로더는 fetchall()로 모든 행을 임시 리스트에 만든 다음 다시 그룹 딕셔너리로 복사했다.
- Treeview 삽입 청크가 그룹 개수 기준이어서 한 그룹에 파일이 수천 개면 청크 하나가 긴 시간 UI 스레드를 점유할 수 있었다.
- 삽입 청크가 끝날 때마다 이미 삽입한 모든 행을 다시 필터링하고 상태표시줄 카운트를 다시 계산했다.
- 경로 검색 입력은 키 입력마다 전체 필터를 즉시 재실행했다.
- 그룹 미리보기는 해당 그룹의 모든 파일에 Tk 위젯을 만들고 이미지를 동시에 로드했다.

### 반영한 변경

- ui_results.py
  - 표준 duplicate_results_*.json 파일은 결과 파일명에서 method, hash_size, aspect_ratio_tol, tolerance를 먼저 파싱한다. 정상적인 표준 파일은 목록을 채우기 위해 JSON 전체를 읽지 않는다. 비표준/구형 파일명은 JSON 메타데이터 폴백을 유지한다.
  - JSON/DB/실시간 결과 로드를 백그라운드 스레드로 이동했다. Treeview와 Tk 위젯 조작은 win.after()로 UI 스레드에서 수행한다.
  - 결과 로드 세대 번호를 추가해 사용자가 다른 검색 결과를 선택하면 먼저 시작한 오래된 로드가 나중에 화면을 덮어쓰지 않도록 했다.
  - Treeview 삽입을 그룹 수 기준이 아닌 파일 행 기준 최대 300개 단위로 처리한다. 하나의 거대한 그룹도 여러 UI 프레임으로 나누어 삽입한다.
  - 전체 필터 역시 파일 행 최대 1,000개 단위의 비동기 청크 작업으로 바꿨다. 진행 상태를 표시하고 필터 완료 시 상태표시줄을 갱신한다.
  - 경로 검색 입력에 180ms 디바운스를 적용해 연속 키 입력을 마지막 한 번의 필터 실행으로 모은다.
  - 체크 상태, 표시 중인 그룹/파일, Treeview에 실제로 붙어 있는 노드 ID를 Python set/dict에 캐시한다. 상태표시줄 갱신을 위한 반복적인 Tcl 조회와 불필요한 detach/reattach 호출을 줄인다.
  - 항목 삭제, 실시간 결과 재구성, 창 종료에서 캐시를 정리하고 대기 중인 청크/필터 작업을 취소한다.
  - 미리보기는 한 페이지당 최대 20개를 표시한다. 이전/다음 버튼으로 그룹의 나머지 파일에 접근할 수 있다.
  - 미리보기 이미지 캐시는 최대 200개 LRU 형태로 관리하며, Image.open()은 context manager로 닫고 캐시에는 독립 복사본을 보관한다.

- results.py
  - _load_groups_from_json()과 load_duplicate_results_json()에 populate_pairs 옵션을 추가했다.
  - 기본값은 True로 유지해 기존 비교 엔진 호출의 호환성을 보존한다.
  - populate_pairs=False이면 결과창에 필요하지 않은 그룹 내 모든 파일 조합을 생성하지 않는다.
  - DB, JSON, 텍스트 파일 폴백 경로 모두 이 옵션을 존중한다.

- comparator.py
  - load_duplicate_results_from_db()에 populate_pairs 옵션을 추가했다. 기본값 True는 기존 동작을 유지한다.
  - SQLite 결과 행은 fetchall() 임시 목록 없이 커서를 순회하며 그룹 딕셔너리에 직접 적재한다.
  - populate_pairs=False이면 제곱 복잡도의 duplicate_pairs 확장을 생략한다.

### 호환성 주의사항

- 결과창에서 JSON/DB 결과를 로드할 때는 populate_pairs=False를 사용한다.
- 비교 엔진 등 duplicate_pairs 집합을 필요로 하는 기존 경로는 기본값 True를 유지한다. populate_pairs의 전역 기본값을 False로 바꾸지 말 것.
- 미리보기는 한 번에 최대 20개만 생성하지만, 페이지 이동으로 그룹 전체 파일을 확인할 수 있다.
- Treeview 자체는 현재 모든 결과 파일에 대해 행을 하나씩 만든다. 이번 변경은 긴 단일 작업과 불필요한 중복 처리를 크게 줄이는 방향이지만, 수십만~수백만 행을 위한 완전한 가상화는 아직 구현하지 않았다.

### 변경 커밋

- 9eb4ab6 — 결과창 기본 렌더링, 검색 목록, 미리보기 최적화
- 0b2c265 — 파일 행 단위 삽입/필터 청크와 Treeview 상태 캐시
- 2ebec8c — 삭제/창 종료 시 캐시 정리와 작업 취소 보강
- 64bdfe5 — DB 로더의 pair 확장 선택화
- 36331b4 — JSON 로더의 pair 확장 선택화
- 20dbc3a — 결과창에서 pair 확장 생략
- d948bbf — SQLite 결과 행 스트리밍 로드
- 88f3bfd — 결과 데이터 로드 비동기화
- 17784fe — 미리보기 시작 전 검색 옵션 갱신 순서 수정

### 검증 상태 및 후속 작업

이번 작업은 원격 GitHub 파일 수정으로 반영했다. 현재 작업 세션에서 프로젝트를 로컬 실행하거나 Tk GUI 및 실제 대용량 데이터셋으로 테스트하지 못했다. 따라서 구문 검사, 회귀 테스트, 런타임 성능 개선 수치가 검증 완료됐다고 표현하지 말 것.

로컬에서 우선 실행할 검증:

1. python -m compileall -q .
2. python tests/test_pipeline_smoke.py
3. python tests/test_compare_progress.py
4. python tests/test_rehash_logic.py
5. GUI에서 1만/5만/10만 파일 및 단일 대형 그룹을 테스트하고 결과 로드 시간, 첫 행 표시 시간, 필터 응답성, 최고 RSS 메모리, 페이지 이동 시간을 기록한다.
6. 그룹/개별 파일 체크 삭제, 체크된 폴더 범위, 폴더 간/내 필터, 체크 포함/미포함 그룹 필터, 실시간 갱신 중 체크 복원, 빠른 검색 결과 변경 시 오래된 로드 폐기를 회귀 검증한다.

Treeview가 결과 파일마다 행을 모두 생성하는 구조는 남아 있다. 실제 측정에서도 대형 데이터셋이 느리거나 메모리 사용량이 크다면 다음 단계는 화면에 보이는 행만 렌더링하는 가상화 또는 페이지 방식이다. 이때 그룹 순서, 체크 상태, 삭제/복사 기능을 함께 보존하도록 설계해야 한다.


## 7. 2026-12-13 — 중복 결과창 대규모 성능 최적화

### 확인한 주요 병목

ui_results.py, results.py, comparator.py의 결과 로드/표시 경로를 정적으로 검토했다.

- refresh_search_list()가 검색 결과 목록의 옵션 메타데이터만 읽으면 되는데도 표준 JSON 결과 파일마다 json.load()로 전체 groups를 역직렬화하고 있었다.
- JSON/DB 결과 로더가 화면에 필요한 그룹을 읽은 직후 그룹 내 모든 파일 조합을 duplicate_pairs에 재구성했다. 그룹 크기가 N이면 N×(N-1)/2 조합이 생기는 제곱 복잡도 경로였다.
- DB 결과 로더는 fetchall()로 모든 행을 임시 리스트에 만든 다음 다시 그룹 딕셔너리로 복사했다.
- Treeview 삽입 청크가 그룹 개수 기준이어서 한 그룹에 파일이 수천 개면 청크 하나가 긴 시간 UI 스레드를 점유할 수 있었다.
- 삽입 청크가 끝날 때마다 이미 삽입한 모든 행을 다시 필터링하고 상태표시줄 카운트를 다시 계산했다.
- 경로 검색 입력은 키 입력마다 전체 필터를 즉시 재실행했다.
- 그룹 미리보기는 해당 그룹의 모든 파일에 Tk 위젯을 만들고 이미지를 동시에 로드했다.

### 반영한 변경

- ui_results.py
  - 표준 duplicate_results_*.json 파일은 결과 파일명에서 method, hash_size, aspect_ratio_tol, tolerance를 먼저 파싱한다. 정상적인 표준 파일은 목록을 채우기 위해 JSON 전체를 읽지 않는다. 비표준/구형 파일명은 JSON 메타데이터 폴백을 유지한다.
  - JSON/DB/실시간 결과 로드를 백그라운드 스레드로 이동했다. Treeview와 Tk 위젯 조작은 win.after()로 UI 스레드에서 수행한다.
  - 결과 로드 세대 번호를 추가해 사용자가 다른 검색 결과를 선택하면 먼저 시작한 오래된 로드가 나중에 화면을 덮어쓰지 않도록 했다.
  - Treeview 삽입을 그룹 수 기준이 아닌 파일 행 기준 최대 300개 단위로 처리한다. 하나의 거대한 그룹도 여러 UI 프레임으로 나누어 삽입한다.
  - 전체 필터 역시 파일 행 최대 1,000개 단위의 비동기 청크 작업으로 바꿨다. 진행 상태를 표시하고 필터 완료 시 상태표시줄을 갱신한다.
  - 경로 검색 입력에 180ms 디바운스를 적용해 연속 키 입력을 마지막 한 번의 필터 실행으로 모은다.
  - 체크 상태, 표시 중인 그룹/파일, Treeview에 실제로 붙어 있는 노드 ID를 Python set/dict에 캐시한다. 상태표시줄 갱신을 위한 반복적인 Tcl 조회와 불필요한 detach/reattach 호출을 줄인다.
  - 항목 삭제, 실시간 결과 재구성, 창 종료에서 캐시를 정리하고 대기 중인 청크/필터 작업을 취소한다.
  - 실시간 갱신 때 체크 상태는 마지막 필터 완료 캐시가 아니라 현재 Treeview에 붙어 있는 그룹/항목 상태에서 복원한다.
  - 미리보기는 한 페이지당 최대 20개를 표시한다. 이전/다음 버튼으로 그룹의 나머지 파일에 접근할 수 있다.
  - 미리보기 이미지 캐시는 최대 200개 LRU 형태로 관리하며, Image.open()은 context manager로 닫고 캐시에는 독립 복사본을 보관한다.

- results.py
  - _load_groups_from_json()과 load_duplicate_results_json()에 populate_pairs 옵션을 추가했다.
  - 기본값은 True로 유지해 기존 비교 엔진 호출의 호환성을 보존한다.
  - populate_pairs=False이면 결과창에 필요하지 않은 그룹 내 모든 파일 조합을 생성하지 않는다.
  - DB, JSON, 텍스트 파일 폴백 경로 모두 이 옵션을 존중한다.

- comparator.py
  - load_duplicate_results_from_db()에 populate_pairs 옵션을 추가했다. 기본값 True는 기존 동작을 유지한다.
  - SQLite 결과 행은 fetchall() 임시 목록 없이 커서를 순회하며 그룹 딕셔너리에 직접 적재한다.
  - populate_pairs=False이면 제곱 복잡도의 duplicate_pairs 확장을 생략한다.

### 호환성 주의사항

- 결과창에서 JSON/DB 결과를 로드할 때는 populate_pairs=False를 사용한다.
- 비교 엔진 등 duplicate_pairs 집합을 필요로 하는 기존 경로는 기본값 True를 유지한다. populate_pairs의 전역 기본값을 False로 바꾸지 말 것.
- 미리보기는 한 번에 최대 20개만 생성하지만, 페이지 이동으로 그룹 전체 파일을 확인할 수 있다.
- Treeview 자체는 현재 모든 결과 파일에 대해 행을 하나씩 만든다. 이번 변경은 긴 단일 작업과 불필요한 중복 처리를 줄이는 방향이지만, 수십만~수백만 행을 위한 완전한 가상화는 아직 구현하지 않았다.

### 변경 커밋

- 9eb4ab6 — 결과창 기본 렌더링, 검색 목록, 미리보기 최적화
- 0b2c265 — 파일 행 단위 삽입/필터 청크와 Treeview 상태 캐시
- 2ebec8c — 삭제/창 종료 시 캐시 정리와 작업 취소 보강
- 64bdfe5 — DB 로더의 pair 확장 선택화
- 36331b4 — JSON 로더의 pair 확장 선택화
- 20dbc3a — 결과창에서 pair 확장 생략
- d948bbf — SQLite 결과 행 스트리밍 로드
- 88f3bfd — 결과 데이터 로드 비동기화
- 17784fe — 미리보기 시작 전 검색 옵션 갱신 순서 수정
- 95e8a77 — 실시간 갱신 중 현재 Treeview 체크 상태 보존

### 검증 상태 및 후속 작업

이번 작업은 원격 GitHub 파일 수정으로 반영했다. 현재 작업 세션에서 프로젝트를 로컬 실행하거나 Tk GUI 및 실제 대용량 데이터셋으로 테스트하지 못했다. 따라서 구문 검사, 회귀 테스트, 런타임 성능 개선 수치가 검증 완료됐다고 표현하지 말 것.

로컬에서 우선 실행할 검증:

1. python -m compileall -q .
2. python tests/test_pipeline_smoke.py
3. python tests/test_compare_progress.py
4. python tests/test_rehash_logic.py
5. GUI에서 1만/5만/10만 파일 및 단일 대형 그룹을 테스트하고 결과 로드 시간, 첫 행 표시 시간, 필터 응답성, 최고 RSS 메모리, 페이지 이동 시간을 기록한다.
6. 그룹/개별 파일 체크 삭제, 체크된 폴더 범위, 폴더 간/내 필터, 체크 포함/미포함 그룹 필터, 실시간 갱신 중 체크 복원, 빠른 검색 결과 변경 시 오래된 로드 폐기를 회귀 검증한다.

Treeview가 결과 파일마다 행을 모두 생성하는 구조는 남아 있다. 실제 측정에서도 대형 데이터셋이 느리거나 메모리 사용량이 크다면 다음 단계는 화면에 보이는 행만 렌더링하는 가상화 또는 페이지 방식이다. 이때 그룹 순서, 체크 상태, 삭제/복사 기능을 함께 보존하도록 설계해야 한다.


## 8. 2026-12-14 — 없는 파일 제거 작업 최적화

### 변경 내용

- `ui_results.py`
  - 없는 파일 검사를 작업 스레드로 이동하고 검사 진행률을 표시한다.
  - 대량 경로의 파일 존재 검사는 최대 8개 스레드, 한 번에 최대 512개 검사 작업으로 제한한다.
  - 결과 Treeview가 초기 등록 중이면 정리 작업이 중복으로 트리를 변경하지 않도록 대기한다.
  - 정리 후 전체 Treeview를 삭제/재생성하지 않고, 사라진 자식 노드만 삭제한다. 그룹 인덱스와 체크 상태를 유지하고 1개 이하로 줄어든 그룹의 부모만 제거한다.
  - 기본 필터 상태에서는 전체 행 필터 순회를 생략하고 표시/체크 카운트를 갱신한다. 실제 필터가 설정된 경우에만 기존 청크 필터를 실행한다.
  - DB/JSON 저장을 백그라운드로 옮기고 JSON은 임시 파일 작성 후 원자적으로 교체한다.
  - 결과 그룹이 0개가 된 경우에도 DB 결과 테이블을 비우도록 저장 함수를 수정했다. 이전에는 빈 그룹일 때 저장을 건너뛰어 오래된 DB 결과가 남을 수 있었다.
  - 정리 중 결과 선택 변경, 다른 삭제 작업, 실시간 갱신이 겹치지 않도록 작업 상태를 관리한다.

- `comparator.py`
  - missing path마다 반복하던 SQL DELETE를 임시 경로 테이블 기반의 고정 개수 일괄 DELETE로 변경했다.
  - compare_cache의 `file2` 검색 인덱스를 추가해 두 번째 파일 위치로 연결된 비교 캐시 삭제 시 전체 테이블 스캔을 줄인다.
  - DB 비동기 쓰기 큐를 먼저 flush한 뒤 삭제하여 이미 대기 중이던 레코드가 정리 후 다시 삽입되는 문제를 줄인다.
  - Python 캐시는 누락 대상 키만 수집해 제거하고, 이미지 크기 캐시와 duplicate pair도 함께 정리한다.
  - 결과창에서 DB 결과 테이블을 곧바로 재작성하는 경우에는 중복 결과 행 삭제를 건너뛸 수 있는 옵션을 추가했다.

### 회귀 테스트

- `tests/test_missing_file_cleanup.py` 추가:
  - 그룹별 존재/누락 경로 분리와 진행률 콜백
  - hash_cache, compare_cache 양쪽 열, compare_progress, duplicate_results의 대량 삭제
  - 메모리 해시/비교/이미지 크기/중복 쌍 캐시 정리
  - compare_cache file2 인덱스 생성

### 검증 상태

- GitHub 원격 저장소에 코드와 테스트 파일 반영 완료.
- 이 실행 환경에서는 GitHub clone이 DNS 단계에서 실패해 Python 테스트나 Tk GUI를 실제 실행하지 못했다. 따라서 테스트 통과 및 실제 속도 개선 배율은 미확인이다.
- 로컬 검증 명령:
  - `python -m compileall -q .`
  - `python tests/test_missing_file_cleanup.py`
  - `python tests/test_pipeline_smoke.py`
  - GUI에서 1만/5만/10만 결과를 대상으로 정리 시간, UI 응답성, 최대 RSS를 비교한다.


### 2026-12-14 후속 UI 반응성 보강

- 누락 파일 정리 후 기존 그룹/Treeview 자식 배열의 순서가 같다는 불변식을 이용해 `tree.set(child_id, "path")` 전체 조회를 제거했다. 변경된 그룹만 Python `zip`으로 누락 노드를 찾는다.
- Treeview 삭제도 한 번의 UI 콜백에서 전부 처리하지 않고 300개 단위 `after(1)` 작업으로 분할한다.
- 정리 작업이 끝나기 전에는 필터 콜백이 중간 상태를 건드리지 않도록 차단한다.
- 회귀 테스트 임시 DB 전환 전에 전역 DB 쓰기 큐를 flush해 테스트 데이터베이스가 엉뚱한 큐 작업을 받지 않도록 했다.
- 이 후속 변경 역시 런타임 테스트는 실행하지 못했다.


### 관련 커밋

- `ed082b4` — 없는 파일 검사/정리 비동기화 및 Treeview 증분 제거
- `6eb72bd` — SQLite 임시 테이블 기반 캐시 일괄 삭제 및 file2 인덱스
- `b73ab8d` — 없는 파일 정리 회귀 테스트 추가
- `5bdf234` — 제한된 병렬 파일 존재 검사 및 필터 빠른 경로
- `fcbb0db` — Treeview 경로 조회 제거 및 삭제 작업 프레임 분할
- `a671989` — 테스트 DB 격리 보강
