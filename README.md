# 이미지 중복 탐색기 (Image Duplicate Finder)

대용량 이미지 수집 및 고속 perceptual hash 비교를 지원하는 다국어 GUI 이미지 중복 탐색 프로그램입니다.  
수십만 건의 대규모 이미지 라이브러리에서도 비동기 멀티스레드 파이프라인과 해시 버킷 및 BK-Tree 기반 후보 선별을 통해 효율적으로 중복 및 유사 이미지를 탐지합니다.

> AI 작업을 이어받을 때는 [AI_HANDOFF.md](AI_HANDOFF.md)를 먼저 읽으세요. 이 문서는 최적화 현황, 확인된 위험, 검증 상태 및 다음 작업을 누적 기록합니다.

---

## 🌟 주요 기능

### 1. 고성능 비교 파이프라인 & 멀티스레딩

#### 비동기 듀얼 스레드 구조
이미지 해시 계산(Hasher)과 해시 간 비교(Comparator)가 별도 스레드에서 동시 실행되어 처리 속도를 극대화합니다.  
파이프라인은 `collector.py`(파일 수집) → `hasher.py`(해시 계산) → `comparator.py`(비교) 순서로 비동기 이벤트 기반으로 동작합니다.

#### 해시 버킷 및 BK-Tree 고속 후보 선별
- **해시 버킷**: 해시 접두사를 기준으로 파일 후보군을 묶어 전체 파일 쌍을 무작정 비교하지 않도록 합니다.
- **BK-Tree**: 이진 트리 기반 해밍 거리 범위 검색을 통해 특정 임계값 이내의 유사 해시만 효율적으로 필터링합니다. (`use_bktree` 옵션으로 활성화/비활성화 가능)
- 후보군을 줄인 뒤 실제 해밍 거리를 계산해 중복 여부를 판정합니다.

#### SQLite3 해시 DB 캐싱
계산된 이미지 해시 결과를 `cache.db`(SQLite3)에 저장합니다. 다음 실행 시 동일 파일의 해시를 재계산하지 않고 DB에서 바로 읽어 비교 시간을 대폭 단축합니다.

#### 대용량 UI 프리징 방지
- **Chunked Rendering**: 수만 건의 결과 그룹도 200개 청크 단위로 나누어 트리뷰(Treeview)에 즉시 렌더링합니다. 한 프레임에 모든 데이터를 주입하면 UI가 멈추므로, `tk.after(1, ...)`를 이용해 프레임 간에 제어권을 반환합니다.
- **증분 노드 제거(Incremental Delete)**: 결과 목록에서 그룹/항목을 삭제할 때 전체 트리를 리빌드하지 않고 개별 Treeview 노드만 `detach`합니다. 디스크 파일 삭제(`Shift+Delete`)도 동일하게 증분 방식으로 처리합니다.
- **비동기 JSON 업데이트**: 파일 삭제 후 JSON 결과 파일 업데이트는 백그라운드 스레드에서 처리하여 UI 응답성이 끊기지 않습니다.

---

### 2. 다양한 지능형 이미지 탐지 옵션

#### Perceptual Hash 알고리즘 선택

| 알고리즘 | 코드명 | 설명 |
|----------|--------|------|
| Average Hash | `ahash` | 이미지 전체 평균 밝기를 기준으로 해시 생성. 빠르고 넓은 범위 탐색에 적합 |
| Perceptual Hash | `phash` | DCT(이산 코사인 변환) 기반. 구조적 유사도에 강건 |
| Difference Hash | `dhash` | 인접 픽셀 간 밝기 차이 기반. 엣지/그라디언트 변화에 민감 |
| Wavelet Hash | `whash` | 파이베이릿 변환 기반. 다중 스케일 분석으로 정밀도 높음 |

#### 해시 해상도 설정
`h8` (8×8 = 64bit)부터 `h16` (16×16 = 256bit)까지 설정 가능합니다. 값이 클수록 정밀하지만 비교 속도가 느려지므로, 대량 데이터는 `h8`~`h10`을 권장합니다.

#### 비교 임계값(Tolerance) 조절
- **허용 오차(해밍 거리)**: 정수 해밍 거리 입력으로 정밀 일치부터 유사 이미지 탐색까지 설정합니다.
- **중복 n건 도달 시 중단**: `duplicate_limit_count` 설정으로 지정 건수 이상 발견 시 비교를 자동 중단합니다.

#### 종횡비(Aspect Ratio) 허용오차 필터
- `use_aspect_ratio` 옵션 활성화 시 이미지 해상도가 달라도 가로세로 비율이 유사한 이미지 그룹만 추출합니다.
- `aspect_ratio_tolerance` 값(예: 0.001)로 종횡비 허용 범위를 미세 조정할 수 있습니다.

#### 스마트 폴더 선택
- **하위 디렉토리 포함 깊이(Depth)**: `apply_depth_all` 옵션으로 모든 폴더에 동일 깊이 적용 가능.
- **폴더 체크/체크 해제**: 개별 폴더의 체크 상태를 제어하여 검사 대상 및 결과창 표시 항목을 유연하게 관리합니다.
- **드래그 앤 드롭**: 탐색기에서 폴더를 직접 드래그하여 목록에 추가할 수 있습니다.
- **빈 폴더 자동 정리**: `remove_empty_folders` 기능으로 파일이 없는 빈 폴더를 탐지하고 일괄 삭제합니다.

#### 실시간 비동기 이미지 미리보기
- 이미지 디코딩 및 리사이즈를 백그라운드 스레드에서 처리하고, `Pillow` + `tkinter.PhotoImage` 기반 메모리 캐시를 적용하여 빠른 미리보기를 제공합니다.
- **해시 표시 옵션**: `show_hash` 체크박스를 통해 미리보기 영역에 해시값을 표시/숨김할 수 있습니다.

#### 재해시(Rehash) 옵션
- `rehash_on_mtime_change`: 파일의 생성/수정 시간이 변경된 경우 해시를 재계산합니다.
- `rehash_on_size_change`: 파일 크기가 변경된 경우 해시를 재계산합니다.

---

### 3. 유연한 결과 관리

#### 중복 결과 관리 창 (Results Window)
검색 완료 후 **"중복 결과"** 버튼 또는 설정에 따라 자동으로 열리는 전용 관리 창입니다.

##### 트리뷰(Treeview) 기반 구조
- **그룹(Group)**: 동일하거나 유사한 이미지 파일들의 묶음. 각 그룹은 접이식 노드로 표시됩니다.
- **항목(Item)**: 그룹 내 개별 파일 경로. 그룹을 펼치면 하위 항목을 확인할 수 있습니다.
- **항목 수(Count)**: 각 그룹에 포함된 파일 수를 자동 표시합니다.

##### 선택 기능
- **개별 선택**: 각 항목 또는 그룹 앞의 체크박스로 개별 선택/해제 가능.
- **전체선택 / 전체해제**: 모든 그룹과 항목의 체크 상태를 한 번에 토글합니다.
- **선택 반전(Invert)**: 현재 선택 상태를 반전시킵니다.

##### 관리 기능
- **목록에서 제거(Delete)**: 체크된 그룹/항목을 결과 목록에서 제거합니다. 실제 디스크 파일은 삭제되지 않으며, `apply_changes_on_close` 시 원본 JSON/DB에 반영됩니다.
- **실제 파일 삭제(Shift+Delete)**: 선택한 파일을 디스크에서 영구적으로 삭제합니다. 삭제 전 확인 대화상자가 표시되며, 백그라운드에서 실제 삭제 및 JSON 업데이트가 처리됩니다.
- **없는 파일 정리(Remove Missing)**: 디스크에서 이미 삭제된 파일을 결과 목록에서 일괄 제거합니다.
- **그룹 폴더 열기**: 선택된 그룹의 파일이 포함된 폴더를 탐색기로 엽니다. 같은 폴더는 한 번만 열립니다.

##### 미리보기(Preview)
- 선택된 그룹의 첫 번째 이미지를 미리보기 영역에 표시합니다.
- 그룹 내 파일을 클릭하면 해당 이미지로 미리보기가 전환됩니다.
- `show_hash` 옵션 켜짐 시 파일 경로 아래에 해시값도 함께 표시됩니다.

##### 실시간 자동 갱신(Auto Refresh)
- **자동 재갱신 체크박스**: 켜면 2초 간격으로 비교 결과를 폴링하여, 비교 진행 중 새로운 중복이 발견되면 결과 트리를 자동으로 업데이트합니다.
- **미리보기 유지**: 자동 갱신 시 현재 보고 있는 그룹의 미리보기가 유지됩니다.
- **TclError 방지**: 라이브 갱신 스레드가 트리 노드를 재구성하는 동안 필터 콜백이 이전 노드 ID를 참조하는 경합 조건(race condition)을 방지하기 위해, 모든 Treeview 작업 전 `tree.exists()` 검사와 스냅샷 순회(`list(...)`)를 사용합니다.

##### 결과창 필터 시스템 (컨트롤 바)

결과창 상단 컨트롤 바에는 다양한 필터 컨트롤이 포함되어 있으며, 모든 필터는 동적(Interactive)으로 동작합니다 — 값을 변경하면 즉시 트리가 재렌더링됩니다.

| 필터 | UI 요소 | 동작 |
|------|---------|------|
| **폴더 필터** | 드롭다운(ComboBox) | `전체 보기` / `폴더 간 중복만` / `폴더 내 중복만` 선택. 그룹 내 파일들이 속한 폴더 경로를 기준으로 필터링합니다. |
| **경로 필터** | 텍스트 입력 | 파일 경로에 포함된 키워드(대소문자 무시)로 실시간 필터링합니다. 예: `photo`를 입력하면 경로에 "photo"가 포함된 파일만 표시됩니다. |
| **최소 항목수** | 숫자 입력 | 그룹당 표시된 항목 수가 지정 값 이상인 그룹만 표시합니다. 비워두면 필터 해제(전체 표시). 예: `3` 입력 시 3개 이상의 파일이 남은 그룹만 표시됩니다. |
| **그룹 보기** | 라디오 버튼 3개 | `전체그룹` / `체크 포함 그룹` / `체크 없는 그룹`. 그룹 내 체크된 항목 여부에 따라 표시 대상을 필터링합니다. |
| **폴더 체크 상태** | 라디오 버튼 3개 | `체크된 폴더` / `체크해제된 폴더` / `전체 폴더`. 폴더 선택창에서 설정한 체크 상태를 기준으로 표시할 파일을 필터링합니다. 기본값은 `체크된 폴더`입니다. (폴더 선택창이 없으면 숨겨집니다.) |

##### 설정 영속성
결과창의 필터 상태(폴더 필터, 그룹 보기 모드, 폴더 체크 상태, 최소 항목수, 자동 재갱신, 해시 표시)는 모두 `config.yml`의 `ui_results` 섹션에 자동 저장되며, 다음 실행 시 이전 상태가 복원됩니다.

---

### 4. 다국어 지원 & 설정 저장

#### YAML 기반 다국어 팩
- **한국어** (`lang.ko.yml`), **영어** (`lang.en.yml`)를 지원하며, `lang.py` 모듈을 통해 로드됩니다.
- 설정 창에서 실시간으로 언어를 전환할 수 있습니다.
- 모든 UI 라벨, 툴팁, 확인 대화상자 텍스트가 언어팩에서 관리됩니다.

#### 자동 설정 동기화
- `config.yml`을 통해 모든 옵션과 UI 상태가 자동 유지됩니다.
- 설정 항목: 비교 알고리즘, 해시 크기, 허용 오차, 종횡비, 비교 모드, 폴더 포함 옵션, DB 배치 크기, 메모리 제한 등.

---

### 5. 단축키 시스템

`shortcuts.py` 모듈을 통해 창별 커스터마이징 가능한 단축키를 지원합니다.

#### 기본 단축키
| 단축키 | 동작 | 창 |
|--------|------|----|
| `F5` | 비교 시작 | 메인 |
| `Escape` | 비교 중단 | 메인 |
| `Delete` | 체크된 그룹/항목 목록에서 제거 | 결과창 |
| `Shift+Delete` | 선택한 파일 실제 삭제 | 결과창 |

- 설정 창에서 각 행동별 단축키를 자유롭게 변경할 수 있습니다.
- `config.yml`에 저장되며 프로그램 재시작 후에도 유지됩니다.
- 단축키 중복 시 경고 대화상자가 표시됩니다.

---

### 6. DB 관리 (DB Manager)

`ui_db_manager.py`를 통해 SQLite3 캐시 데이터베이스를 관리하는 전용 창을 제공합니다.

#### 주요 기능
- **테이블 목록 조회**: 중복 결과 테이블, 해시 캐시 테이블, 비교 테이블, 진행 상황 테이블 등을 한눈에 확인합니다.
- **해시 캐시 통계**: 알고리즘별/해시 크기별 캐시 건수를 요약 표시합니다.
- **테이블 삭제**: 불필요한 테이블을 선택적으로 삭제합니다.
- **JSON 내보내기**: 중복 결과를 JSON 파일로 내보냅니다.
- **없는 파일 캐시 정리**: 디스크에서 삭제된 파일의 캐시 데이터를 일괄 정리합니다.
- **DB 백업/복원**: `cache_backup_YYYYMMDD_HHMMSS.db` 형식으로 백업하고, 선택한 백업 파일로 복원합니다.
- **DB 파일 삭제**: 전체 `cache.db` 파일을 삭제하고 새로 생성할 수 있습니다.

---

## 🛠️ 기술 스택

| 분류 | 기술 |
|------|------|
| **GUI** | Python `tkinter`, `ttk`, `tkinterdnd2` (드래그 앤 드롭) |
| **이미지 처리** | `Pillow (PIL)` |
| **이미지 해싱** | `imagehash`, `PyWavelets` |
| **수치 연산** | `NumPy` |
| **비동기 처리** | `concurrent.futures`, `threading`, `queue` |
| **데이터베이스** | SQLite3 (`database.py`) |
| **설정 관리** | `PyYAML` (`config.yml`, `lang.*.yml`) |
| **로깅** | `rich` (콘솔 컬러 출력) + 파일 로깅 (`logs/` 디렉토리) |
| **단축키** | 커스텀 `shortcuts.py` 모듈 (설정 창에서 편집 가능) |

---

## 🚀 시작하기

### 실행 요구사항
- Python 3.8 이상
- Windows (tkinterdnd2 라이브러리 기반)

### Windows - 패키지 설치/업데이트 (`Build.bat` / `update.bat`)
프로젝트 폴더의 **`Build.bat`** 또는 **`update.bat`** 파일을 더블클릭하면  
`requirements.txt`에 정의된 모든 패키지를 자동 설치 및 업데이트합니다.

```bat
:: Build.bat / update.bat 내부 동작
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
```

> 참고: 수동 설치 명령은 아래와 같습니다.
> ```bash
> pip install -r requirements.txt
> ```
> *(Pillow, numpy, PyWavelets, pyyaml, rich, imagehash, tkinterdnd2 포함)*

### 프로그램 실행
```bash
python run.py
```
또는 프로젝트 폴더의 **`run.bat`** 파일을 더블클릭합니다.

---

## 📁 주요 파일 구조

```
ImageDuplicateFinder/
│
├── run.py                  # 메인 실행 엔트리포인트 (TkinterDnD 루트, 단축키, 창 관리)
├── run.bat                 # Windows 실행 스크립트
├── update.bat              # 패키지 자동 설치/업데이트 스크립트
│
├── # ── 파이프라인 핵심 모듈 ──
├── collector.py            # 파일 수집기 (폴더 스캔, 필터링, 배치 전달)
├── hasher.py               # 멀티스레드 이미지 해시 계산기 (ahash/phash/dhash/whash)
├── comparator.py           # 해시 버킷 / BK-Tree 기반 후보 비교 엔진
├── compare.py              # 파이프라인 오케스트레이터 (해시→비교 흐름 제어, JSON/DB 인터페이스)
├── database.py             # SQLite3 DB 캐시 읽기/쓰기 및 세션 관리
├── state.py                # 공유 전역 상태 (세마포어, 메모리 캐시, 락)
│
├── # ── UI 모듈 ──
├── ui_options.py           # 검색/비교 옵션 설정 창 (알고리즘, 해시 크기, 임계값 등)
├── ui_results.py           # 중복 결과 관리 창 (Chunked Treeview, 필터, 미리보기, 삭제)
├── ui_cache.py             # 캐시 통계 및 DB 관리 UI (라벨, 버튼)
├── ui_db_manager.py        # DB 관리 전용 창 (테이블 목록, 백업/복원, 통계)
├── ui_settings.py          # 애플리케이션 설정 창 (언어, 단축키)
├── folder_list.py          # 검사 대상 폴더 목록 관리 UI (체크 상태, 깊이 설정)
│
├── # ── 유틸리티 모듈 ──
├── config.py               # config.yml 로드/저장
├── lang.py                 # 다국어(i18n) 설정 로더 (YAML 기반)
├── logger.py               # 로깅 모듈 (Rich 콘솔 + 파일 로깅, 비동기 큐)
├── shortcuts.py            # 단축키 레지스트리 (행동 등록, Tk 바인딩, 설정 편집 UI)
├── tooltip.py              # 툴팁 모듈 (마우스 오버 시 설명 표시)
├── bk_match.py             # BK-Tree 매칭 유틸리티
│
├── # ── 언어팩 ──
├── lang.ko.yml             # 한국어 언어팩
├── lang.en.yml             # 영어 언어팩
│
├── # ── 설정/데이터 ──
├── config.yml              # 실행 설정 (알고리즘, UI 상태, 필터 설정 등)
├── list.yml                # 폴더 목록 저장 파일
├── cache.db                # SQLite3 해시/비교 캐시 데이터베이스
├── requirements.txt        # Python 의존성 목록
│
├── # ── 테스트 ──
├── tests/
│   ├── check_syntax.py         # 전체 모듈 구문 검증
│   ├── test_imports.py         # 모듈 Import 호환성 테스트
│   ├── test_folder_filter.py   # 폴더 체크 필터 로직 단위 테스트
│   ├── test_aspect_ratio.py    # 종횡비 계산 로직 테스트
│   ├── test_compare_progress.py# 비교 진행률 테스트
│   ├── test_pipeline_smoke.py  # 파이프라인 스모크 테스트
│   ├── test_rehash_logic.py    # 재해시 로직 테스트
│   └── test_shortcuts.py       # 단축키 시스템 테스트
│
├── # ── 로그 ──
├── logs/                   # 날짜별 로그 파일 (app_YYYYMMDD.log)
│
├── README.md               # 이 문서
├── .gitignore              # Git 무시 대상
└── .gitattributes          # Git 속성 설정
```

---

## ⚙️ 설정 파일 (`config.yml`) 주요 항목

### 비교 파이프라인 설정

| 항목 | 기본값 | 설명 |
|------|--------|------|
| `compare_method` | `ahash` | 비교 알고리즘 (`ahash`/`phash`/`dhash`/`whash`) |
| `hash_size` | `64` | 해시 크기 (비트). 64=8×8, 128=11×11, 256=16×16 |
| `use_tolerance` | `true` | 해밍 거리 허용 오차 사용 여부 |
| `tolerance_hamming` | `3` | 허용 해밍 거리 (정수) |
| `use_aspect_ratio` | `false` | 종횡비 필터 사용 여부 |
| `aspect_ratio_tolerance` | `0.001` | 종횡비 허용 오차 |
| `search_mode` | `cross_folder` | 검색 모드 (`all_folders`/`per_folder`/`cross_folder`) |
| `include_subfolders` | `include` | 하위 폴더 포함 여부 |
| `use_bktree` | `true` | BK-Tree 후보 선별 사용 여부 |
| `use_compare_cache` | `true` | 비교 결과 캐시 사용 (이미 비교한 쌍 건너뛰기) |

### 리소스 제한 설정

| 항목 | 기본값 | 설명 |
|------|--------|------|
| `max_compare_files` | `10000` | 비교할 최대 파일 수 (0=전체) |
| `max_memory_mb` | `16000` | 비교 캐시 최대 메모리 (MB) |
| `max_hash_compute_files` | `5000` | 해시 계산할 최대 파일 수 (0=전체, 캐시 제외) |
| `hash_precompute_batch_size` | `5000` | 한 번에 해시를 계산할 파일 수 |
| `hash_worker_count` | `0` | 해시 계산 워커 수 (0=자동) |
| `compare_worker_count` | `0` | 비교 워커 수 (0=자동) |
| `db_batch_size` | `1000` | DB 쓰기 배치 크기 |
| `db_flush_interval` | `2.0` | DB 쓰기 플러시 간격 (초) |
| `duplicate_limit_count` | `1000` | 중복 도달 시 비교 중단 건수 |

### 결과 및 동작 설정

| 항목 | 기본값 | 설명 |
|------|--------|------|
| `save_duplicate_results` | `true` | 중복 결과를 JSON으로 저장 |
| `save_txt_results` | `false` | 결과를 txt 파일로도 저장 |
| `auto_retry_compare` | `true` | 비교 작업 남아 있을 시 자동 재시도 |
| `load_saved_results_on_start` | `true` | 프로그램 시작 시 이전 결과 불러오기 |
| `auto_open_duplicate_results` | `true` | 비교 완료 시 결과창 자동 오픈 |
| `rehash_on_mtime_change` | `false` | 파일 수정 시간 변경 시 재해시 |
| `rehash_on_size_change` | `false` | 파일 크기 변경 시 재해시 |

### `ui_results` 섹션 (결과창 UI 상태)

결과창의 모든 필터 및 UI 상태가 이 섹션에 저장됩니다. 프로그램 종료 시 자동 저장되며, 재시작 시 이전 상태로 복원됩니다.

| 항목 | 기본값 | 설명 |
|------|--------|------|
| `folder_filter` | `전체 보기` | 폴더 필터 드롭다운 상태 (`전체 보기`/`폴더 간 중복만`/`폴더 내 중복만`) |
| `group_view` | `all` | 그룹 보기 모드 (`all`/`has_checked`/`no_checked`) |
| `folder_scope` | `checked` | 폴더 체크 상태 필터 (`checked`/`unchecked`/`all`) |
| `min_item_count` | _(비어있음)_ | 최소 항목수 필터 (정수, 비어있으면 필터 해제) |
| `auto_refresh` | `false` | 자동 재갱신 활성화 여부 (2초 폴링) |
| `show_hash` | `true` | 미리보기에서 해시값 표시 여부 |

---

## 🧪 테스트 실행

모든 테스트는 `tests/` 디렉토리에 위치하며, 독립적으로 실행할 수 있습니다.

```bash
# 전체 구문 검증 — 모든 .py 파일의 문법 오류를 검사합니다.
python tests/check_syntax.py

# 모듈 Import 호환성 테스트 — 순환 import, 누락 모듈 등을 검사합니다.
python tests/test_imports.py

# 폴더 체크 필터 단위 테스트 (8개 케이스)
python tests/test_folder_filter.py

# 종횡비 계산 로직 테스트
python tests/test_aspect_ratio.py

# 비교 진행률 테스트
python tests/test_compare_progress.py

# 파이프라인 스모크 테스트 — 전체 파이프라인의 기본 동작을 검증합니다.
python tests/test_pipeline_smoke.py

# 재해시 로직 테스트
python tests/test_rehash_logic.py

# 단축키 시스템 테스트
python tests/test_shortcuts.py
```

---

## 📄 라이선스

MIT License