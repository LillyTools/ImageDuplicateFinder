"""
중복 결과 창 모듈.

- 결과창은 원본 중복 결과의 복사본으로 작업 (검사 엔진과 격리)
- 실시간 갱신 시 saved_groups 동기화
- 폴더 선택창에서 체크 해제된 폴더의 파일은 결과에서 제외
- 창 닫기 시 삭제/제거 내용을 원본에 반영 (JSON 저장 + DB 캐시 정리)
"""

import os
import json
import copy
import threading
import time
import tkinter as tk
from tkinter import ttk, messagebox
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from PIL import Image, ImageTk
from compare import (
    load_duplicate_results_json,
    duplicate_results_json_path,
    resolve_search_options,
    remove_missing_files_from_cache,
    get_duplicate_groups,
    is_stop_requested,
)
from tooltip import add_tooltip
from logger import logger
from shortcuts import register_action, apply_shortcuts, unbind_shortcuts


def _partition_existing_result_groups(groups, is_file=None, progress=None, progress_interval=5000):
    """그룹별 생존/누락 경로를 분리한다. 대량 stat은 제한된 스레드 배치로 병렬 처리한다."""
    checker = os.path.isfile if is_file is None else is_file
    total = sum(len(group) for group in groups)
    interval = max(1, int(progress_interval))
    scanned = 0
    missing_paths = []
    remaining_groups = []

    def safe_check(path):
        try:
            return bool(checker(path))
        except Exception:
            return False

    # 한 번에 최대 512개 Future만 제출해 수십만 경로에서도 작업 큐가 커지지 않게 한다.
    use_parallel = total >= 512
    executor = ThreadPoolExecutor(max_workers=8) if use_parallel else None
    try:
        for group in groups:
            remaining = []
            for offset in range(0, len(group), 512):
                batch = group[offset:offset + 512]
                if executor is None:
                    statuses = map(safe_check, batch)
                else:
                    statuses = executor.map(safe_check, batch)

                for path, exists in zip(batch, statuses):
                    if exists:
                        remaining.append(path)
                    else:
                        missing_paths.append(path)

                    scanned += 1
                    if progress is not None and (scanned % interval == 0 or scanned == total):
                        progress(scanned, total, len(missing_paths))

            remaining_groups.append(remaining)
    finally:
        if executor is not None:
            executor.shutdown(wait=True)

    if progress is not None and total == 0:
        progress(0, 0, 0)
    return remaining_groups, missing_paths


class FlowFrame(tk.Frame):
    """위젯이 창 너비를 초과하면 다음 줄로 자동 줄바꿈되는 프레임.

    자식 위젯은 ``pack(side="left")`` 로 추가하면 된다.
    ``<Configure>`` 이벤트에서 모든 자식을 재배치(row-wrap)하고
    높이를 내용물에 맞게 자동 조절한다.
    """

    def __init__(self, master, hpad=3, vpad=1, **kw):
        super().__init__(master, **kw)
        self._hpad = hpad
        self._vpad = vpad
        self._pending = False
        self.bind("<Configure>", self._schedule)

    # ------------------------------------------------------------------
    def _schedule(self, _evt):
        if not self._pending:
            self._pending = True
            # after_idle 대신 약간의 딜레이를 줘서 복수 이벤트를 배치
            self.after(15, self._relayout)

    def _relayout(self):
        self._pending = False
        avail = self.winfo_width()
        if avail < 10:          # 아직 크기가 할당되지 않음
            self.after(50, self._relayout)
            return

        self.update_idletasks()

        x = 0
        y = 0
        row_h = 0

        for child in self.winfo_children():
            # 아직 매핑되지 않은 위젯은 건너뜀
            try:
                cw = child.winfo_reqwidth()
                ch = child.winfo_reqheight()
            except Exception:
                continue
            if cw <= 0:
                continue

            # 다음 줄로 넘기기
            if x + cw > avail and x > 0:
                x = 0
                y += row_h + self._vpad
                row_h = 0

            child.place(x=x, y=y, anchor="nw")
            x += cw + self._hpad
            row_h = max(row_h, ch)

        # 높이 자동 조절 (pack(fill="x") 높이에 반영)
        new_h = y + row_h + self._vpad
        if self.winfo_height() != new_h:
            self.configure(height=new_h)


def _autosize_hash_widget(w):
    """tk.Text 해시 위젯의 높이를 래핑된 내용 줄 수에 맞게 자동 조절.

    height=1로 고정하면 긴 해시가 wrap되어도 두 번째 줄부터 잘리므로,
    Tk 8.5+ 의 count(..., "displaylines") 로 실제 화면 표시 줄 수를
    정확히 얻어 필요한 줄 수로 재설정한다.
    """
    if not w.winfo_exists():
        return
    w.config(state="normal")
    w.update_idletasks()
    try:
        # Tk 8.5+ : 실제 화면에 표시되는 줄 수를 정확히 반환
        result = w.count("1.0", "end", "displaylines")
        # 반환형이 튜플이면 첫 번째 값이 줄 수
        lines = result[0] if isinstance(result, tuple) else result
    except Exception:
        # fallback: 요구 높이 / 한 줄 높이
        h = w.winfo_reqheight()
        w.config(height=1)
        w.update_idletasks()
        line_h = w.winfo_reqheight() or 1
        lines = max(1, round(h / line_h))
    w.config(height=max(1, lines))
    w.config(state="disabled")


def show_duplicate_results_window(root, lang, folder_list=None):
    win = tk.Toplevel(root)
    win.title(lang["ui"].get("duplicate_results_window", "중복 결과"))
    win.geometry("1000x600")

    # 상단 컨트롤 바 (검색 결과 선택 드롭다운 + 버튼들) — 창 크기에 맞춰 자동 줄바꿈
    control_bar = FlowFrame(win)
    control_bar.pack(side="top", fill="x")

    # 검색 결과 선택 드롭다운
    tk.Label(control_bar, text="검색 결과:").pack(side="left", padx=(5, 2))
    search_var = tk.StringVar()
    search_combo = ttk.Combobox(control_bar, textvariable=search_var, state="readonly", width=70)
    search_combo.pack(side="left", padx=(0, 10))
    # DB 관리창에서 드롭다운 선택 연동을 위해 노출
    win._search_combo = search_combo

    # 중복 폴더 유형 필터 드롭다운
    tk.Label(control_bar, text="폴더 필터:").pack(side="left", padx=(5, 2))
    try:
        from config import load_config as _load_results_cfg
        _results_cfg = _load_results_cfg() or {}
        _ui_results_cfg = _results_cfg.get("ui_results", {})
    except Exception:
        _ui_results_cfg = {}
    folder_filter_var = tk.StringVar(value=_ui_results_cfg.get("folder_filter", "전체 보기"))
    folder_filter_combo = ttk.Combobox(
        control_bar,
        textvariable=folder_filter_var,
        values=["전체 보기", "폴더 간 중복만", "폴더 내 중복만"],
        state="readonly",
        width=14
    )
    folder_filter_combo.pack(side="left", padx=(0, 5))
    folder_filter_combo.bind("<<ComboboxSelected>>", lambda e: (_apply_path_filter(), _save_results_settings()))

    # 파일 경로 필터 입력
    tk.Label(control_bar, text="경로 필터:").pack(side="left", padx=(5, 2))
    path_filter_var = tk.StringVar()
    path_filter_entry = tk.Entry(control_bar, textvariable=path_filter_var, width=20)
    path_filter_entry.pack(side="left", padx=(0, 5))
    path_filter_entry.bind("<KeyRelease>", lambda e: _schedule_path_filter())

    # 최소 항목수 필터 (그룹당 표시 항목 수가 X개 이상인 그룹만 표시)
    tk.Label(control_bar, text="최소 항목수:").pack(side="left", padx=(5, 2))
    min_count_var = tk.StringVar(value=_ui_results_cfg.get("min_item_count", ""))
    min_count_entry = tk.Entry(control_bar, textvariable=min_count_var, width=4)
    min_count_entry.pack(side="left", padx=(0, 5))
    min_count_entry.bind("<KeyRelease>", lambda e: (_apply_path_filter(), _save_results_settings()))

    # 라디오 버튼: 전체그룹 / 체크 포함 그룹 / 체크 없는 그룹
    group_view_var = tk.StringVar(value=_ui_results_cfg.get("group_view", "all"))
    rb_all_groups = tk.Radiobutton(control_bar, text="전체그룹", variable=group_view_var, value="all", command=lambda: (_apply_path_filter(), _save_results_settings()))
    rb_all_groups.pack(side="left", padx=(5, 2))
    rb_checked_groups = tk.Radiobutton(control_bar, text="체크 포함 그룹", variable=group_view_var, value="has_checked", command=lambda: (_apply_path_filter(), _save_results_settings()))
    rb_checked_groups.pack(side="left", padx=(2, 2))
    rb_unchecked_groups = tk.Radiobutton(control_bar, text="체크 없는 그룹", variable=group_view_var, value="no_checked", command=lambda: (_apply_path_filter(), _save_results_settings()))
    rb_unchecked_groups.pack(side="left", padx=(2, 2))

    # 라디오 버튼: 폴더 체크 상태 필터 (폴더 선택창 연동)
    # - 체크된 폴더: 폴더 선택창에서 체크된 폴더의 파일만 표시 (기본값)
    # - 체크해제된 폴더: 체크 해제된 폴더의 파일만 표시
    # - 전체 폴더: 체크 상태 무시하고 모든 파일 표시
    folder_scope_var = tk.StringVar(value=_ui_results_cfg.get("folder_scope", "checked"))
    if folder_list is not None:
        tk.Label(control_bar, text="폴더:").pack(side="left", padx=(10, 2))
        for _fs_text, _fs_val in [("체크된 폴더", "checked"), ("체크해제된 폴더", "unchecked"), ("전체 폴더", "all")]:
            tk.Radiobutton(
                control_bar, text=_fs_text, variable=folder_scope_var, value=_fs_val,
                command=lambda: (_apply_path_filter(), _save_results_settings()),
            ).pack(side="left", padx=(2, 2))

    # 자동 재갱신 체크박스 (설정 저장/복원)
    # - 체크: 실시간 2초 폴링 자동 갱신 + 비교 완료 시 결과 자동 재로드
    # - 해제: 수동 새로고침만 동작
    auto_refresh_var = tk.BooleanVar(value=_ui_results_cfg.get("auto_refresh", False))
    tk.Checkbutton(
        control_bar,
        text=lang["ui"].get("auto_refresh_results", "자동 재갱신"),
        variable=auto_refresh_var,
        command=lambda: (_on_auto_refresh_toggle(), _save_results_settings()),
    ).pack(side="left", padx=(5, 2))

    # 해시 보여주기 체크박스 (설정 저장/복원)
    # - 체크: 미리보기에서 폴더경로 아래에 해시값 표시
    # - 해제: 해시값 숨김
    show_hash_var = tk.BooleanVar(value=_ui_results_cfg.get("show_hash", False))
    tk.Checkbutton(
        control_bar,
        text=lang["ui"].get("show_hash", "해시 보여주기"),
        variable=show_hash_var,
        command=lambda: (_on_show_hash_toggle(), _save_results_settings()),
    ).pack(side="left", padx=(5, 2))

    # ============================================================
    # 폴더 선택창의 체크 상태 반영 필터
    # - 폴더 선택창(folder_list)에서 체크 해제된 폴더의 파일은 결과에서 제외
    # ============================================================
    _folder_filter_paths = None
    _checked_folders_set = None
    _all_folders_checked = False

    def _refresh_checked_folders():
        """폴더 선택창의 현재 체크 상태를 다시 읽어 필터 세트를 갱신"""
        nonlocal _folder_filter_paths, _checked_folders_set, _all_folders_checked
        _folder_filter_paths = None
        _checked_folders_set = None
        _all_folders_checked = False
        if folder_list is not None:
            try:
                from folder_list import get_checked_folders, get_all_folders
                checked = set(get_checked_folders(folder_list))
                all_f = set(get_all_folders(folder_list))
                if len(checked) == len(all_f) and all_f:
                    _all_folders_checked = True  # 전체 체크 상태면 필터 무시 (O(1) 통과)
                else:
                    _folder_filter_paths = checked
                    # 빠른 조회를 위해 표준화된 경로 세트 구축
                    _checked_folders_set = {
                        os.path.normpath(f).lower() for f in checked
                    }
            except Exception:
                _folder_filter_paths = None

    _refresh_checked_folders()

    def _is_in_checked_folder(file_path):
        """파일이 체크된 폴더(또는 그 상위/하위)에 속하는지 빠르게 확인 (부모 경로 상승 방식 - O(깊이))"""
        if _all_folders_checked or not _checked_folders_set:
            return True
        cur = os.path.normpath(file_path).lower()
        # 부모 디렉토리로 올라가며 체크된 폴더 세트에 존재하는지 확인 (경로 깊이만큼만 반복, 최대 5~10회)
        while True:
            parent = os.path.dirname(cur)
            if parent == cur:  # 루트 달성
                break
            if parent in _checked_folders_set:
                return True
            cur = parent
        return False

    def _filter_groups_by_folder(groups):
        """체크 해제된 폴더의 파일을 그룹에서 제외 (그룹이 1개 이하가 되면 그룹 제외)"""
        if _all_folders_checked or not _checked_folders_set or not groups:
            return groups
        result = []
        for group in groups:
            filtered = [p for p in group if _is_in_checked_folder(p)]
            if len(filtered) > 1:
                result.append(filtered)
        return result

    def refresh_search_list():
        """검색 결과 목록 조회. 표준 파일명에서 옵션을 먼저 읽어 대용량 JSON 역직렬화를 피한다."""
        import glob
        import re
        options = []
        seen = set()

        if not is_stop_requested():
            options.append(("[실시간] (진행 중)", "live", None, None, None, None))

        # results.py가 생성하는 파일명에 검색 옵션이 이미 들어 있으므로,
        # 표준 파일은 JSON 본문을 열지 않고 파일명만 파싱한다.
        filename_pattern = re.compile(
            r"^duplicate_results_(?P<method>.+)_h(?P<hash_size>\d+)"
            r"_ratio(?P<ratio>\d+(?:p\d+)?)_tol(?P<tolerance>-?\d+)$"
        )
        for json_path in glob.glob("duplicate_results_*.json"):
            basename = os.path.splitext(os.path.basename(json_path))[0]
            match = filename_pattern.match(basename)
            if match:
                try:
                    method = match.group("method")
                    hash_size = int(match.group("hash_size"))
                    aspect_ratio_tol = float(match.group("ratio").replace("p", "."))
                    tolerance = int(match.group("tolerance"))
                    key = (method, hash_size, aspect_ratio_tol, tolerance)
                    if key not in seen:
                        seen.add(key)
                        options.append(
                            (f"{method} / hash_size={hash_size} / aspect_ratio_tol={aspect_ratio_tol} / tolerance={tolerance}",
                             "json", method, hash_size, aspect_ratio_tol, tolerance)
                        )
                    continue
                except (TypeError, ValueError):
                    pass

            # 비표준 파일명만 호환성을 위해 JSON 메타데이터를 읽는다.
            try:
                with open(json_path, "r", encoding="utf-8") as fh:
                    data = json.load(fh)
                search_opts = (data or {}).get("search_options", {}) or {}
                method = search_opts.get("method")
                hash_size = search_opts.get("hash_size")
                ratio = search_opts.get("aspect_ratio_tol")
                try:
                    tolerance = int(search_opts.get("tolerance", -1))
                except (TypeError, ValueError):
                    tolerance = -1
                if method and hash_size is not None:
                    key = (method, int(hash_size), ratio, tolerance)
                    if key not in seen:
                        seen.add(key)
                        options.append(
                            (f"{method} / hash_size={hash_size} / aspect_ratio_tol={ratio} / tolerance={tolerance}",
                             "json", method, int(hash_size), ratio, tolerance)
                        )
                    continue
            except Exception:
                pass

            # 오래된/비정형 파일명 호환 폴백
            try:
                parts = basename.split("_")
                if len(parts) >= 6 and parts[0] == "duplicate" and parts[1] == "results":
                    method = parts[2]
                    hash_part, ratio_part, tolerance_part = parts[3:6]
                    if hash_part.startswith("h") and ratio_part.startswith("ratio") and tolerance_part.startswith("tol"):
                        hash_size = int(hash_part[1:])
                        ratio = float(ratio_part[5:].replace("p", "."))
                        tolerance = int(tolerance_part[3:])
                        key = (method, hash_size, ratio, tolerance)
                        if key not in seen:
                            seen.add(key)
                            options.append(
                                (f"{method} / hash_size={hash_size} / aspect_ratio_tol={ratio} / tolerance={tolerance}",
                                 "json", method, hash_size, ratio, tolerance)
                            )
            except Exception:
                pass

        # DB 테이블에서는 JSON 목록에 없는 (method, hash_size) 조합만 추가한다.
        try:
            from ui_cache import _get_all_table_names
            from database import db_lock
            import sqlite3
            from compare import DB_FILE
            json_keys = {
                (opt[2], opt[3])
                for opt in options
                if opt[1] == "json"
            }
            db_options = []
            if db_lock.acquire(timeout=5):
                try:
                    with sqlite3.connect(DB_FILE, timeout=5) as conn:
                        cur = conn.cursor()
                        for table in _get_all_table_names(cur, "duplicate_results"):
                            parts = table.split("_", 3)
                            if len(parts) >= 4:
                                method = parts[2]
                                try:
                                    hash_size = int(parts[3])
                                except ValueError:
                                    continue
                                if (method, hash_size) not in json_keys:
                                    db_options.append(
                                        (f"[DB] {method} / hash_size={hash_size}",
                                         "db", method, hash_size, None, None)
                                    )
                finally:
                    db_lock.release()
            else:
                logger.warning("[결과창] db_lock 점유 중 — DB 테이블 목록 조회 건너뜀")
            options.extend(db_options)
        except Exception:
            pass

        search_combo["values"] = [opt[0] for opt in options]
        search_combo._valid_options = options
        return options

    def on_search_selected(event=None):
        """선택된 저장 결과를 백그라운드에서 로드한다."""
        selected = search_combo.current()
        if selected < 0 or not hasattr(search_combo, "_valid_options"):
            return
        item = search_combo._valid_options[selected]
        source_type, method, hash_size, aspect_ratio_tol, tolerance = item[1], item[2], item[3], item[4], item[5]

        if source_type == "live":
            _load_result_async(get_duplicate_groups, "live")
            return

        if source_type == "json":
            from results import _load_groups_from_json, duplicate_results_json_path
            json_path = duplicate_results_json_path(method, hash_size, aspect_ratio_tol, tolerance)
            _load_result_async(
                lambda: _load_groups_from_json(
                    json_path, method, hash_size, aspect_ratio_tol, tolerance,
                    populate_pairs=False,
                ),
                "saved",
                (method, hash_size, aspect_ratio_tol, tolerance),
            )
            return

        if source_type == "db":
            from comparator import load_duplicate_results_from_db
            _load_result_async(
                lambda: load_duplicate_results_from_db(method, hash_size, populate_pairs=False),
                "saved",
                (method, hash_size, None, None),
            )

    button_bar = tk.Frame(win)
    button_bar.pack(side="top", fill="x")

    # 상태표시줄 추가
    status_bar = tk.Label(win, text="그룹: 0 | 항목: 0 | 체크: 0", anchor="w", relief="sunken")
    status_bar.pack(side="bottom", fill="x")

    # 체크 상태와 필터 결과를 Python 자료구조에 보관해 상태표시줄 갱신 때
    # 대량의 Tcl Treeview 조회가 반복되지 않도록 한다.
    _checked_item_ids = set()
    _visible_group_ids = set()
    _visible_children_by_group = {}
    _visible_item_count = {"value": 0}
    _attached_group_ids = set()
    _attached_child_ids = set()
    _deleted_group_ids = set()
    _filter_job_id = {"id": None}
    _filter_generation = {"value": 0}
    _result_load_generation = {"value": 0}

    def update_status_bar():
        """마지막 필터 계산 결과와 체크 캐시로 상태표시줄을 갱신한다."""
        group_count = len(_visible_group_ids)
        item_count = _visible_item_count["value"]
        checked_count = 0
        for group_id in _visible_group_ids:
            if group_id in _checked_item_ids or any(
                child_id in _checked_item_ids
                for child_id in _visible_children_by_group.get(group_id, ())
            ):
                checked_count += 1
        status_bar.config(
            text=f"그룹: {group_count} | 항목: {item_count} | 체크: {checked_count}"
        )

    paned = ttk.PanedWindow(win, orient="horizontal")
    paned.pack(fill="both", expand=True)

    tree_frame = tk.Frame(paned)
    detail_frame = tk.Frame(paned)

    paned.add(tree_frame, weight=1)
    paned.add(detail_frame, weight=1)

    # 창이 그려진 후 분할선(sash) 위치를 정확히 1:1 (중앙)로 유지
    # - 트리 컬럼 폭(requested size)이 커서 PanedWindow가 sash를 오른쪽으로
    #   밀어내는 문제를 방지하기 위해 최초 5초 동안 Configure 때마다 50% 재설정
    _sash_lock_until = {"end": 0}

    def _set_sash_center():
        try:
            win.update_idletasks()
            total_width = paned.winfo_width()
            if total_width > 50:
                paned.sashpos(0, total_width // 2)
        except Exception:
            pass

    def _on_win_configure(event):
        # 최초 표시 후 5초 동안은 창 크기 변경 시에도 좌우 1:1 유지
        if event.widget == win and time.time() < _sash_lock_until["end"]:
            win.after_idle(_set_sash_center)

    _sash_lock_until["end"] = time.time() + 5
    win.bind("<Configure>", _on_win_configure)
    win.after(100, _set_sash_center)
    win.after(300, _set_sash_center)
    win.after(500, _set_sash_center)

    tree_frame.grid_rowconfigure(0, weight=1)
    tree_frame.grid_columnconfigure(0, weight=1)

    tree = ttk.Treeview(tree_frame, columns=("checked", "count", "path"), show="tree headings")
    tree.heading("#0", text=lang["ui"].get("group_name", "그룹"))
    tree.heading("checked", text=lang["ui"].get("check", "선택"))
    tree.heading("count", text=lang["ui"].get("group_count", "항목 수"))
    tree.heading("path", text=lang["ui"].get("file_path", "파일 경로"))
    tree.column("#0", width=220, anchor="w", stretch=False)
    tree.column("checked", width=60, anchor="center", stretch=False)
    tree.column("count", width=80, anchor="center", stretch=False)
    tree.column("path", width=1500, minwidth=600, anchor="w", stretch=False)
    tree.grid(row=0, column=0, sticky="nsew")

    scrollbar = ttk.Scrollbar(tree_frame, orient="vertical", command=tree.yview)
    tree.configure(yscrollcommand=scrollbar.set)
    scrollbar.grid(row=0, column=1, sticky="ns")

    # 가로 스크롤바 추가 (트리뷰 바로 아래 row=1, col=0)
    h_scrollbar = ttk.Scrollbar(tree_frame, orient="horizontal", command=tree.xview)
    tree.configure(xscrollcommand=h_scrollbar.set)
    h_scrollbar.grid(row=1, column=0, sticky="ew")

    preview_canvas = tk.Canvas(detail_frame, borderwidth=0, highlightthickness=0)
    preview_canvas.pack(fill="both", expand=True, side="left")

    preview_scrollbar = ttk.Scrollbar(detail_frame, orient="vertical", command=preview_canvas.yview)
    preview_scrollbar.pack(side="right", fill="y")
    preview_canvas.configure(yscrollcommand=preview_scrollbar.set)

    preview_inner = tk.Frame(preview_canvas)
    preview_window = preview_canvas.create_window((0, 0), window=preview_inner, anchor="nw")

    def _on_preview_config(event):
        preview_canvas.configure(scrollregion=preview_canvas.bbox("all"))

    def _on_canvas_config(event):
        preview_canvas.itemconfigure(preview_window, width=event.width)

    preview_inner.bind("<Configure>", _on_preview_config)
    preview_canvas.bind("<Configure>", _on_canvas_config)

    # 미리보기 캔버스 마우스 휠 스크롤 지원
    def _on_preview_mousewheel(event):
        preview_canvas.yview_scroll(int(-1 * (event.delta / 120)), "units")

    def _bind_preview_mousewheel(event):
        preview_canvas.bind_all("<MouseWheel>", _on_preview_mousewheel)

    def _unbind_preview_mousewheel(event):
        preview_canvas.unbind_all("<MouseWheel>")

    preview_canvas.bind("<Enter>", _bind_preview_mousewheel)
    preview_canvas.bind("<Leave>", _unbind_preview_mousewheel)

    preview_images = []
    # 미리보기 이미지 캐시: {(path, mtime, size): PIL.Image} - 재클릭 시 재사용
    _preview_image_cache = {}
    _preview_image_cache_lock = threading.Lock()
    # 미리보기 세대 카운터: 빠른 연속 클릭 시 마지막 요청만 반영
    _preview_generation = {"value": 0}

    # ============================================================
    # 결과창 내부 복사본 (원본과 격리)
    # ============================================================
    # saved_groups: 결과창에서 작업하는 복사본 (원본에 영향 없음)
    # deleted_paths: 결과창에서 삭제/제거된 파일 경로 (창 닫기 시 원본에 반영)
    saved_groups = []
    all_group_tree_nodes = []  # [(parent_id, [child_id, ...]), ...] 구조를 보관하여 필터링 시 reattach 복원용
    deleted_paths = set()  # 실제 파일 삭제 + 목록 제거된 경로
    is_live_mode = {"value": False}  # 실시간 모드 여부
    # 사용자가 체크 작업 중일 때 실시간 갱신을 유예하는 쿨다운 시각 (time.time() 기준)
    live_refresh_cooldown_until = {"value": 0.0}
    # 현재 표시 중인 검색 결과의 해시 옵션 (드롭다운 선택 결과 기준)
    # - JSON/DB 선택: 해당 결과의 method/hash_size
    # - live/load_results: None (resolve_search_options() 사용)
    current_hash_opts = {
        "method": None,
        "hash_size": None,
        "aspect_ratio_tol": None,
        "tolerance": None,
    }

    def _resolve_current_hash_opts():
        """현재 표시 중인 검색 결과의 해시 옵션 반환 (None 값은 config 기본값으로 대체)"""
        method, hash_size, aspect_ratio_tol, tolerance = resolve_search_options()
        if current_hash_opts["method"] and current_hash_opts["hash_size"]:
            method = current_hash_opts["method"]
            hash_size = current_hash_opts["hash_size"]
        if current_hash_opts.get("aspect_ratio_tol") is not None:
            aspect_ratio_tol = current_hash_opts["aspect_ratio_tol"]
        if current_hash_opts.get("tolerance") is not None:
            tolerance = current_hash_opts["tolerance"]
        return method, hash_size, aspect_ratio_tol, tolerance

    def is_checked(item_id):
        return item_id in _checked_item_ids

    def set_checked(item_id, checked):
        if checked:
            _checked_item_ids.add(item_id)
        else:
            _checked_item_ids.discard(item_id)
        if tree.exists(item_id):
            tree.set(item_id, "checked", "☑" if checked else "☐")

    def toggle_checked(item_id):
        # 체크 작업 중 실시간 새로고침이 방해하지 않도록 5초간 갱신 유예
        live_refresh_cooldown_until["value"] = time.time() + 5
        current = is_checked(item_id)
        set_checked(item_id, not current)
        if tree.parent(item_id) == "":
            for child_id in tree.get_children(item_id):
                set_checked(child_id, not current)
        else:
            parent_id = tree.parent(item_id)
            children = tree.get_children(parent_id)
            if children:
                set_checked(parent_id, all(is_checked(child) for child in children))
        update_status_bar()

    def _get_group_index(item_id):
        """태그로 저장된 saved_groups 인덱스 조회 (필터로 인한 표시 순서와 무관)"""
        tags = tree.item(item_id, "tags")
        if len(tags) >= 2 and tags[0] == "group":
            return int(tags[1])
        return tree.index(item_id)

    def _copy_selected_paths(event=None):
        """선택된(하이라이트된) 항목들의 파일 경로를 클립보드에 복사 (Ctrl+C)"""
        selected = tree.selection()
        if not selected:
            return "break"
        paths = []
        for iid in selected:
            parent_id = tree.parent(iid)
            if parent_id:
                # 개별 파일 항목: 해당 파일 경로 복사
                p = tree.set(iid, "path")
                if p:
                    paths.append(p)
            else:
                # 그룹 항목: 그룹 내 모든 파일 경로 복사
                group_idx = _get_group_index(iid)
                if 0 <= group_idx < len(saved_groups):
                    paths.extend(saved_groups[group_idx])
        # 중복 제거 (선택된 그룹과 개별 파일이 겹칠 수 있음)
        seen = set()
        unique_paths = []
        for p in paths:
            if p not in seen:
                seen.add(p)
                unique_paths.append(p)
        if unique_paths:
            top = tree.winfo_toplevel()
            top.clipboard_clear()
            top.clipboard_append(os.linesep.join(unique_paths))
        return "break"

    def _copy_selected_folder_paths(event=None):
        """선택된(하이라이트된) 항목들의 폴더 경로를 클립보드에 복사 (Ctrl+Shift+C)"""
        selected = tree.selection()
        if not selected:
            return "break"
        folder_paths = []
        for iid in selected:
            parent_id = tree.parent(iid)
            if parent_id:
                # 개별 파일 항목: 해당 파일이 속한 폴더 경로
                p = tree.set(iid, "path")
                if p:
                    folder_paths.append(os.path.dirname(p))
            else:
                # 그룹 항목: 그룹 내 모든 파일의 폴더 경로
                group_idx = _get_group_index(iid)
                if 0 <= group_idx < len(saved_groups):
                    for gp in saved_groups[group_idx]:
                        folder_paths.append(os.path.dirname(gp))
        # 중복 제거 (선택된 그룹과 개별 파일이 겹칠 수 있음, 정렬 보존)
        seen = set()
        unique_folders = []
        for f in folder_paths:
            if f and f not in seen:
                seen.add(f)
                unique_folders.append(f)
        if unique_folders:
            top = tree.winfo_toplevel()
            top.clipboard_clear()
            top.clipboard_append(os.linesep.join(unique_folders))
        return "break"

    def get_checked_items():
        checked_groups = set()
        checked_files = []
        for group_id in tree.get_children():
            if is_checked(group_id):
                checked_groups.add(_get_group_index(group_id))
            else:
                for child_id in tree.get_children(group_id):
                    if is_checked(child_id):
                        checked_files.append((tree.set(child_id, "path"), group_id))
        return checked_groups, checked_files

    def open_folder_for_file(file_path):
        folder_path = os.path.dirname(file_path)
        if os.path.isdir(folder_path):
            os.startfile(folder_path)

    def open_group_folders():
        """선택된 그룹의 각 파일이 포함된 폴더를 탐색기로 열기 (동일 폴더 중복 개방 방지)"""
        selected = tree.selection()
        if not selected:
            return
        item_id = selected[0]
        parent_id = tree.parent(item_id)
        if parent_id:
            group_index = _get_group_index(parent_id)
        else:
            group_index = _get_group_index(item_id)
        if not (0 <= group_index < len(saved_groups)):
            return
        group = saved_groups[group_index]
        seen = set()
        for file_path in group:
            folder = os.path.normpath(os.path.dirname(file_path))
            if folder in seen:
                continue
            seen.add(folder)
            if os.path.isdir(folder):
                try:
                    os.startfile(folder)
                except Exception:
                    pass

    def open_file(file_path):
        if os.path.isfile(file_path):
            os.startfile(file_path)

    def tree_open_item(item_id, open_file_only):
        if not item_id:
            return
        parent_id = tree.parent(item_id)
        if parent_id:
            path = tree.set(item_id, "path")
            if not path:
                return
            if open_file_only:
                open_file(path)
            else:
                open_folder_for_file(path)
        else:
            group_index = _get_group_index(item_id)
            if not (0 <= group_index < len(saved_groups)):
                return
            group = saved_groups[group_index]
            if open_file_only:
                # 그룹 이름 더블클릭: 첫 번째 파일 열기
                first_path = group[0] if group else None
                if first_path:
                    open_file(first_path)
            else:
                # 그룹 줄 우클릭/경로열 클릭: 하위 모든 고유 폴더 열기
                seen = set()
                for file_path in group:
                    folder = os.path.normpath(os.path.dirname(file_path))
                    if folder in seen:
                        continue
                    seen.add(folder)
                    if os.path.isdir(folder):
                        try:
                            os.startfile(folder)
                        except Exception:
                            pass

    def _current_results_path():
        """현재 표시 중인 검색 결과의 JSON 파일 경로"""
        method, hash_size, aspect_ratio_tol, tolerance = _resolve_current_hash_opts()
        return duplicate_results_json_path(method, hash_size, aspect_ratio_tol, tolerance)

    def save_duplicate_groups_json(groups, search_options=None, raise_errors=False):
        """복사본을 JSON 파일로 저장한다. 전달된 옵션을 사용하면 백그라운드에서도 안전하다."""
        temp_path = None
        try:
            if search_options is None:
                method, hash_size, aspect_ratio_tol, tolerance = _resolve_current_hash_opts()
            else:
                method, hash_size, aspect_ratio_tol, tolerance = search_options

            data = {
                "saved_at": datetime.now().isoformat(),
                "search_options": {
                    "method": method,
                    "hash_size": hash_size,
                    "aspect_ratio_tol": aspect_ratio_tol,
                    "tolerance": tolerance,
                },
                "groups": groups,
            }
            path = duplicate_results_json_path(method, hash_size, aspect_ratio_tol, tolerance)
            temp_path = f"{path}.{os.getpid()}.{threading.get_ident()}.tmp"
            with open(temp_path, "w", encoding="utf-8") as fh:
                json.dump(data, fh, ensure_ascii=False, indent=2)
            os.replace(temp_path, path)
            return path
        except Exception as exc:
            if temp_path:
                try:
                    os.remove(temp_path)
                except OSError:
                    pass
            logger.error(f"[결과창 JSON 저장 실패] {exc}")
            if raise_errors:
                raise
            return None

    def _save_groups_to_db(groups, method=None, hash_size=None, raise_errors=False):
        """현재 결과 그룹을 DB에 일괄 저장한다. 빈 그룹도 기존 결과를 비우도록 처리한다."""
        try:
            if method is None or hash_size is None:
                method, hash_size, _ratio, _tol = _resolve_current_hash_opts()
            from database import _table_name, _ensure_tables_exist, db_lock
            import sqlite3
            from compare import DB_FILE

            results_table = _table_name("duplicate_results", method, hash_size)
            with db_lock:
                conn = sqlite3.connect(DB_FILE, timeout=30)
                try:
                    cur = conn.cursor()
                    _ensure_tables_exist(cur, method, hash_size)
                    cur.execute(f"DELETE FROM {results_table}")
                    cur.executemany(
                        f"REPLACE INTO {results_table} (group_id, path) VALUES (?,?)",
                        (
                            (group_id, path)
                            for group_id, group in enumerate(groups or ())
                            for path in sorted(group)
                        ),
                    )
                    conn.commit()
                finally:
                    conn.close()
        except Exception as exc:
            logger.error(f"[결과창 DB 저장 실패] {exc}")
            if raise_errors:
                raise

    _chunk_job_id = {"id": None}

    def _cancel_chunk_job():
        if _chunk_job_id["id"] is not None:
            try:
                win.after_cancel(_chunk_job_id["id"])
            except Exception:
                pass
            _chunk_job_id["id"] = None

    def _populate_tree(groups, live_label=False):
        """파일 행 수 기준으로 분할 주입하고, 필터는 별도의 청크 작업으로 실행한다."""
        nonlocal saved_groups, all_group_tree_nodes
        _cancel_chunk_job()
        _cancel_filter_job()
        _result_load_generation["value"] += 1
        _refresh_checked_folders()
        saved_groups = [list(g) for g in groups] if groups else []
        tree.delete(*tree.get_children())
        all_group_tree_nodes.clear()
        _checked_item_ids.clear()
        _visible_group_ids.clear()
        _visible_children_by_group.clear()
        _visible_item_count["value"] = 0
        _attached_group_ids.clear()
        _attached_child_ids.clear()
        _deleted_group_ids.clear()

        if not saved_groups:
            update_status_bar()
            display_preview_for_group([])
            return

        label_suffix = " (실시간)" if live_label else ""
        total_groups = len(saved_groups)
        total_items = sum(len(group) for group in saved_groups)
        chunk_size = 300
        cursor = {"group": 0, "item": 0, "parent": None, "children": None}
        first_item = [None]
        inserted_total = {"value": 0}
        first_chunk = {"value": True}

        def _insert_chunk():
            inserted = 0
            while cursor["group"] < total_groups and inserted < chunk_size:
                group_index = cursor["group"]
                group = saved_groups[group_index]

                if cursor["parent"] is None:
                    parent_id = tree.insert(
                        "", "end",
                        text=f"Group {group_index + 1}{label_suffix}",
                        values=("☐", len(group), ""),
                        open=True,
                        tags=("group", group_index),
                    )
                    child_ids = []
                    all_group_tree_nodes.append((parent_id, child_ids))
                    _attached_group_ids.add(parent_id)
                    cursor["parent"] = parent_id
                    cursor["children"] = child_ids

                if not group:
                    cursor["group"] += 1
                    cursor["item"] = 0
                    cursor["parent"] = None
                    cursor["children"] = None
                    continue

                while cursor["item"] < len(group) and inserted < chunk_size:
                    file_path = group[cursor["item"]]
                    child_id = tree.insert(
                        cursor["parent"], "end",
                        text=os.path.basename(file_path),
                        values=("☐", "", file_path),
                        tags=("item",),
                        open=False,
                    )
                    cursor["children"].append(child_id)
                    _attached_child_ids.add(child_id)
                    if first_item[0] is None:
                        first_item[0] = child_id
                    cursor["item"] += 1
                    inserted += 1
                    inserted_total["value"] += 1

                if cursor["item"] >= len(group):
                    cursor["group"] += 1
                    cursor["item"] = 0
                    cursor["parent"] = None
                    cursor["children"] = None

            if first_chunk["value"]:
                first_chunk["value"] = False
                display_preview_for_group(saved_groups[0])
                if first_item[0] is not None:
                    tree.selection_set(first_item[0])
                    tree.focus(first_item[0])

            if cursor["group"] < total_groups:
                status_bar.config(
                    text=f"결과 표시 중… {inserted_total['value']:,} / {total_items:,} 항목"
                )
                _chunk_job_id["id"] = win.after(1, _insert_chunk)
            else:
                _chunk_job_id["id"] = None
                _apply_path_filter()

        _insert_chunk()

    def _apply_path_filter(on_complete=None):
        """파일 행 단위 청크 필터. 대형 결과에서도 Tk 이벤트 루프를 독점하지 않는다."""
        if _missing_cleanup_state["running"]:
            return
        _cancel_filter_job()
        generation = _filter_generation["value"]

        keyword = path_filter_var.get().strip().lower()
        view_mode = group_view_var.get() if "group_view_var" in dir() else "all"
        folder_mode = folder_filter_var.get() if "folder_filter_var" in dir() else "전체 보기"
        folder_scope = folder_scope_var.get() if "folder_scope_var" in dir() else "checked"
        try:
            min_text = min_count_var.get().strip()
            min_count = int(min_text) if min_text else 0
        except (ValueError, TypeError):
            min_count = 0

        folder_scope_active = (
            folder_scope == "unchecked"
            or (
                folder_scope == "checked"
                and folder_list is not None
                and bool(_checked_folders_set)
                and not _all_folders_checked
            )
        )
        filters_active = bool(
            keyword
            or min_count > 0
            or view_mode != "all"
            or folder_mode != "전체 보기"
            or folder_scope_active
        )
        if not filters_active:
            visible_groups = set()
            visible_children = {}
            visible_count = 0
            for group_index, (group_id, child_ids) in enumerate(all_group_tree_nodes):
                if group_id in _deleted_group_ids or group_index >= len(saved_groups):
                    continue
                group = saved_groups[group_index]
                if len(group) <= 1:
                    continue
                if group_id not in _attached_group_ids:
                    tree.reattach(group_id, "", group_index)
                    _attached_group_ids.add(group_id)
                for item_index, child_id in enumerate(child_ids):
                    if child_id not in _attached_child_ids:
                        tree.reattach(child_id, group_id, item_index)
                        _attached_child_ids.add(child_id)
                visible_groups.add(group_id)
                visible_children[group_id] = child_ids
                visible_count += len(child_ids)

            _visible_group_ids.clear()
            _visible_group_ids.update(visible_groups)
            _visible_children_by_group.clear()
            _visible_children_by_group.update(visible_children)
            _visible_item_count["value"] = visible_count
            update_status_bar()
            if on_complete is not None:
                try:
                    on_complete()
                except Exception:
                    pass
            return

        def _matches_folder_scope(file_path):
            if folder_scope == "all":
                return True
            try:
                in_checked = _is_in_checked_folder(file_path)
            except Exception:
                in_checked = True
            return in_checked if folder_scope == "checked" else not in_checked

        visible_groups = set()
        visible_children_by_group = {}
        visible_item_count = {"value": 0}
        cursor = {
            "group": 0,
            "item": 0,
            "group_dirs": None,
            "matched_children": None,
            "visible_count": 0,
            "has_checked": False,
        }
        chunk_size = 1000

        status_bar.config(text="필터 적용 중…")

        def _finish_group(group_index, group_id):
            group_dirs = cursor["group_dirs"]
            visible_count = cursor["visible_count"]
            has_checked = cursor["has_checked"]
            match_view = (
                view_mode == "all"
                or (view_mode == "has_checked" and has_checked)
                or (view_mode == "no_checked" and not has_checked)
            )
            match_folder = (
                folder_mode == "전체 보기"
                or (folder_mode == "폴더 간 중복만" and len(group_dirs) > 1)
                or (folder_mode == "폴더 내 중복만" and len(group_dirs) == 1)
            )
            group_is_visible = (
                visible_count > 0
                and visible_count >= min_count
                and match_view
                and match_folder
            )

            if group_is_visible:
                visible_groups.add(group_id)
                visible_children_by_group[group_id] = cursor["matched_children"]
                visible_item_count["value"] += visible_count
                if group_id not in _attached_group_ids:
                    tree.reattach(group_id, "", group_index)
                    _attached_group_ids.add(group_id)
            elif group_id in _attached_group_ids:
                tree.detach(group_id)
                _attached_group_ids.discard(group_id)

        def _process_filter_chunk():
            if generation != _filter_generation["value"]:
                return

            processed = 0
            while cursor["group"] < len(all_group_tree_nodes) and processed < chunk_size:
                group_index = cursor["group"]
                group_id, child_ids = all_group_tree_nodes[group_index]

                if group_id in _deleted_group_ids:
                    cursor["group"] += 1
                    cursor["item"] = 0
                    cursor["group_dirs"] = None
                    cursor["matched_children"] = None
                    cursor["visible_count"] = 0
                    cursor["has_checked"] = False
                    continue

                group = saved_groups[group_index] if group_index < len(saved_groups) else []
                if cursor["group_dirs"] is None:
                    cursor["group_dirs"] = set()
                    cursor["matched_children"] = []
                    cursor["visible_count"] = 0
                    cursor["has_checked"] = False

                while cursor["item"] < len(child_ids) and processed < chunk_size:
                    item_index = cursor["item"]
                    child_id = child_ids[item_index]
                    path = group[item_index] if item_index < len(group) else ""
                    cursor["item"] += 1
                    processed += 1

                    if not _matches_folder_scope(path):
                        if child_id in _attached_child_ids:
                            tree.detach(child_id)
                            _attached_child_ids.discard(child_id)
                        continue

                    if path:
                        cursor["group_dirs"].add(os.path.dirname(path))
                    if child_id in _checked_item_ids:
                        cursor["has_checked"] = True

                    matches_keyword = not keyword or keyword in path.lower()
                    if matches_keyword:
                        cursor["matched_children"].append(child_id)
                        cursor["visible_count"] += 1
                        if child_id not in _attached_child_ids:
                            tree.reattach(child_id, group_id, item_index)
                            _attached_child_ids.add(child_id)
                    elif child_id in _attached_child_ids:
                        tree.detach(child_id)
                        _attached_child_ids.discard(child_id)

                if cursor["item"] >= len(child_ids):
                    _finish_group(group_index, group_id)
                    cursor["group"] += 1
                    cursor["item"] = 0
                    cursor["group_dirs"] = None
                    cursor["matched_children"] = None
                    cursor["visible_count"] = 0
                    cursor["has_checked"] = False
                else:
                    break

            if generation != _filter_generation["value"]:
                return
            if cursor["group"] < len(all_group_tree_nodes):
                status_bar.config(
                    text=f"필터 적용 중… 그룹 {cursor['group'] + 1:,} / {len(all_group_tree_nodes):,}"
                )
                _filter_job_id["id"] = win.after(1, _process_filter_chunk)
            else:
                _filter_job_id["id"] = None
                _visible_group_ids.clear()
                _visible_group_ids.update(visible_groups)
                _visible_children_by_group.clear()
                _visible_children_by_group.update(visible_children_by_group)
                _visible_item_count["value"] = visible_item_count["value"]
                update_status_bar()
                if on_complete is not None:
                    try:
                        on_complete()
                    except Exception:
                        pass

        _process_filter_chunk()

    def _cancel_filter_job():
        """진행 중인 비동기 필터 작업을 안전하게 무효화한다."""
        _filter_generation["value"] += 1
        job_id = _filter_job_id["id"]
        if job_id is not None:
            try:
                win.after_cancel(job_id)
            except Exception:
                pass
            _filter_job_id["id"] = None

    _path_filter_after_id = {"id": None}

    def _schedule_path_filter():
        """연속 키 입력은 180ms 동안 모아 마지막 입력만 필터링한다."""
        current_id = _path_filter_after_id["id"]
        if current_id is not None:
            try:
                win.after_cancel(current_id)
            except Exception:
                pass

        def _run_filter():
            _path_filter_after_id["id"] = None
            _apply_path_filter()

        _path_filter_after_id["id"] = win.after(180, _run_filter)

    def _load_result_async(loader, source_type, hash_options=None):
        """JSON/DB 결과를 백그라운드에서 읽고 UI 스레드에서만 위젯을 갱신한다."""
        _result_load_generation["value"] += 1
        generation = _result_load_generation["value"]
        status_bar.config(text="중복 결과 불러오는 중…")

        def worker():
            groups = None
            error_text = None
            try:
                groups = loader()
            except Exception as exc:
                error_text = str(exc)

            def apply_result():
                if generation != _result_load_generation["value"]:
                    return
                try:
                    if not win.winfo_exists():
                        return
                except Exception:
                    return

                if error_text is not None:
                    logger.error(f"[결과창] 결과 로드 실패: {error_text}")
                    status_bar.config(text="결과 로드 실패")
                    return
                if not groups:
                    status_bar.config(text="중복 결과가 없습니다.")
                    if source_type == "default":
                        messagebox.showinfo(
                            lang["ui"].get("info", "정보"),
                            lang["ui"].get("no_saved_results", "저장된 중복 검색 결과가 없습니다."),
                            parent=win,
                        )
                        win.lift()
                        win.focus_force()
                    return

                # 미리보기 백그라운드 작업이 시작되기 전에 해시 옵션부터 갱신한다.
                if source_type == "live":
                    is_live_mode["value"] = True
                    current_hash_opts.update({
                        "method": None,
                        "hash_size": None,
                        "aspect_ratio_tol": None,
                        "tolerance": None,
                    })
                elif source_type == "default":
                    is_live_mode["value"] = False
                    current_hash_opts.update({
                        "method": None,
                        "hash_size": None,
                        "aspect_ratio_tol": None,
                        "tolerance": None,
                    })
                else:
                    is_live_mode["value"] = False
                    current_hash_opts.update({
                        "method": hash_options[0],
                        "hash_size": hash_options[1],
                        "aspect_ratio_tol": hash_options[2],
                        "tolerance": hash_options[3],
                    })
                _populate_tree(groups, live_label=(source_type == "live"))

            try:
                win.after(0, apply_result)
            except Exception:
                pass

        threading.Thread(target=worker, daemon=True).start()

    def load_results():
        """현재 설정의 저장 결과를 백그라운드에서 로드한다."""
        method, hash_size, aspect_ratio_tol, tolerance = resolve_search_options()
        _load_result_async(
            lambda: load_duplicate_results_json(
                method, hash_size, aspect_ratio_tol, tolerance,
                populate_pairs=False,
            ),
            "default",
        )
        return []

    def _get_file_hash_text(file_path):
        """
        현재 표시 중인 검색 결과의 해시 옵션 기준 파일 해시 문자열 반환.

        - 드롭다운에서 선택한 검색 결과의 method/hash_size를 사용 (current_hash_opts)
        - live/load_results(현재 config 기준)인 경우 resolve_search_options() 사용
        - 해시를 오른쪽부터(역순) 표시: 이미지 해시는 왼쪽(MSB)이 이미지 전체
          특성을 나타내어 유사 이미지끼리 거의 같고, 오른쪽(LSB) 끝부분이 세부
          차이를 나타내므로 중복 비교 시 오른쪽 값이 더 유용하다.
        """
        try:
            from hasher import get_cached_file_hash
            method, hash_size, _ratio, _tol = _resolve_current_hash_opts()
            h = get_cached_file_hash((file_path, method, hash_size))
            return str(h)[::-1] if h else None  # 오른쪽부터 표시
        except Exception:
            return None

    def _on_show_hash_toggle():
        """해시 보여주기 체크박스 토글 시 현재 미리보기를 갱신"""
        try:
            show_selected_preview()
        except Exception:
            pass

    def display_preview_for_group(group, offset=0):
        """
        그룹 미리보기 표시.
        한 페이지에 최대 20개만 위젯/이미지로 만들고, 다음 페이지는 사용자가 요청할 때 생성한다.
        """
        nonlocal preview_images
        for child in preview_inner.winfo_children():
            child.destroy()
        preview_images = []
        preview_canvas.yview_moveto(0)

        if not group:
            return

        _preview_generation["value"] += 1
        generation = _preview_generation["value"]
        page_size = 20
        offset = max(0, min(int(offset), max(0, len(group) - 1)))
        page_files = group[offset:offset + page_size]
        page_end = offset + len(page_files)

        if len(group) > page_size:
            nav = tk.Frame(preview_inner)
            nav.pack(fill="x", padx=4, pady=4)
            tk.Label(
                nav,
                text=f"미리보기 {offset + 1:,}-{page_end:,} / {len(group):,}개",
                anchor="w",
            ).pack(side="left")
            tk.Button(
                nav,
                text="이전",
                state="normal" if offset > 0 else "disabled",
                command=lambda g=group, o=offset: display_preview_for_group(g, max(0, o - page_size)),
            ).pack(side="right", padx=(2, 0))
            tk.Button(
                nav,
                text="다음",
                state="normal" if page_end < len(group) else "disabled",
                command=lambda g=group, o=page_end: display_preview_for_group(g, o),
            ).pack(side="right", padx=(2, 0))

        show_hash = show_hash_var.get()
        frame_map = {}
        for file_path in page_files:
            frame = tk.Frame(preview_inner, bd=1, relief="solid", padx=4, pady=4)
            frame.pack(fill="x", pady=2, padx=2)

            header_row = tk.Frame(frame)
            header_row.pack(fill="x")

            title = tk.Label(header_row, text=os.path.basename(file_path), anchor="w", fg="black")
            title.grid(row=0, column=0, sticky="w")
            title.bind("<Double-1>", lambda event, path=file_path: open_file(path))
            title.bind("<Button-3>", lambda event, path=file_path: open_file(path))

            folder_label = tk.Label(header_row, text=os.path.dirname(file_path), anchor="w", fg="gray")
            folder_label.grid(row=0, column=1, sticky="w", padx=(12, 0))
            folder_label.bind("<Double-1>", lambda event, path=file_path: open_folder_for_file(path))
            folder_label.bind("<Button-3>", lambda event, path=file_path: open_folder_for_file(path))

            header_row.grid_columnconfigure(0, weight=0)
            header_row.grid_columnconfigure(1, weight=1)

            hash_label = None
            if show_hash:
                hash_label = tk.Text(
                    frame, height=1, font=("Consolas", 9),
                    bg=frame.cget("bg"), relief="flat",
                    state="disabled", cursor="arrow",
                    padx=2, pady=0, wrap="char",
                    highlightthickness=0, bd=0, takefocus=0, undo=False,
                )
                hash_label.pack(fill="x")
                hash_label.tag_configure("same", foreground="blue")
                hash_label.tag_configure("diff", foreground="red", font=("Consolas", 9, "bold"))
                hash_label.config(state="normal")
                hash_label.insert("1.0", "해시: 계산 중...", "same")
                hash_label.config(state="disabled")

            if not os.path.exists(file_path):
                tk.Label(
                    frame,
                    text=lang["ui"].get("missing_file", "파일을 찾을 수 없습니다."),
                    fg="red",
                ).pack(fill="x")
                continue

            loading_label = tk.Label(frame, text="로딩 중...", fg="gray")
            loading_label.pack(fill="x")
            img_label = tk.Label(frame)
            frame_map[id(frame)] = (frame, file_path, img_label, loading_label, hash_label)

        if not frame_map:
            return

        def load_images_async():
            items = []
            for frame_id, (frame, file_path, img_label, loading_label, hash_label) in frame_map.items():
                if _preview_generation["value"] != generation:
                    return
                hash_text = _get_file_hash_text(file_path) if hash_label is not None else None
                try:
                    stat = os.stat(file_path)
                    cache_key = (file_path, stat.st_mtime, stat.st_size)
                    with _preview_image_cache_lock:
                        pil_img = _preview_image_cache.get(cache_key)
                        if pil_img is not None:
                            # dict 삽입 순서를 LRU 순서로 사용
                            _preview_image_cache.pop(cache_key, None)
                            _preview_image_cache[cache_key] = pil_img
                    if pil_img is None:
                        with Image.open(file_path) as source_image:
                            source_image.thumbnail((300, 300))
                            pil_img = source_image.copy()
                        with _preview_image_cache_lock:
                            while len(_preview_image_cache) >= 200:
                                oldest_key = next(iter(_preview_image_cache), None)
                                if oldest_key is None:
                                    break
                                _preview_image_cache.pop(oldest_key, None)
                            _preview_image_cache[cache_key] = pil_img
                except Exception:
                    pil_img = None
                items.append((frame_id, pil_img, hash_text))

            if _preview_generation["value"] != generation:
                return

            ref_hash = next((h for _, _, h in items if h is not None), None)
            diff_masks = {}
            if ref_hash is not None:
                for frame_id, _, hash_text in items:
                    if hash_text is not None and len(hash_text) == len(ref_hash):
                        diff_masks[frame_id] = {
                            i for i, (a, b) in enumerate(zip(hash_text, ref_hash))
                            if a != b
                        }
                    else:
                        diff_masks[frame_id] = None

            def apply_images():
                if _preview_generation["value"] != generation:
                    return
                for frame_id, pil_img, hash_text in items:
                    item = frame_map.get(frame_id)
                    if item is None:
                        continue
                    frame, file_path, img_label, loading_label, hash_label = item
                    loading_label.destroy()

                    if hash_label is not None:
                        try:
                            if hash_label.winfo_exists():
                                hash_label.config(state="normal")
                                hash_label.delete("1.0", "end")
                                if hash_text:
                                    hash_label.insert("1.0", "해시: ", "same")
                                    diff_set = diff_masks.get(frame_id)
                                    if diff_set:
                                        for i, char in enumerate(hash_text):
                                            hash_label.insert(
                                                "end", char,
                                                "diff" if i in diff_set else "same",
                                            )
                                    else:
                                        hash_label.insert("end", hash_text, "same")
                                else:
                                    hash_label.insert("1.0", "해시: (조회 실패)", "diff")
                                hash_label.config(state="disabled")
                                _autosize_hash_widget(hash_label)
                        except Exception:
                            pass
                    try:
                        if pil_img is None:
                            raise RuntimeError("preview image load failed")
                        photo = ImageTk.PhotoImage(pil_img)
                        preview_images.append(photo)
                        img_label.configure(image=photo)
                        img_label.image = photo
                        img_label.pack()
                        img_label.bind("<Double-1>", lambda event, path=file_path: open_file(path))
                        img_label.bind("<Button-3>", lambda event, path=file_path: open_folder_for_file(path))
                    except Exception:
                        tk.Label(
                            frame,
                            text=lang["ui"].get("preview_error", "미리보기를 로드할 수 없습니다."),
                            fg="red",
                        ).pack(fill="x")

            try:
                win.after(0, apply_images)
            except Exception:
                pass

        threading.Thread(target=load_images_async, daemon=True).start()

    def show_selected_preview(event=None):
        """선택된 트리 항목의 그룹 미리보기 표시 (saved_groups 기준)"""
        selected = tree.selection()
        if not selected:
            return
        item_id = selected[0]
        parent_id = tree.parent(item_id)
        if parent_id:
            group_index = _get_group_index(parent_id)
        else:
            group_index = _get_group_index(item_id)
        # saved_groups 범위 체크 후 미리보기
        if 0 <= group_index < len(saved_groups):
            display_preview_for_group(saved_groups[group_index])

    def on_tree_click(event):
        item_id = tree.identify_row(event.y)
        col = tree.identify_column(event.x)
        if not item_id or col != "#1":
            return
        toggle_checked(item_id)
        return "break"

    def on_tree_double_click(event):
        item_id = tree.identify_row(event.y)
        col = tree.identify_column(event.x)
        if not item_id:
            return
        if col == "#3":
            tree_open_item(item_id, open_file_only=False)
        elif col == "#0":
            tree_open_item(item_id, open_file_only=True)

    def on_tree_right_click(event):
        item_id = tree.identify_row(event.y)
        if not item_id:
            return
        parent_id = tree.parent(item_id)
        if parent_id:
            # 개별 파일: 경로열이면 폴더, 이름열이면 파일
            col = tree.identify_column(event.x)
            if col == "#3":
                tree_open_item(item_id, open_file_only=False)
            elif col == "#0":
                tree_open_item(item_id, open_file_only=True)
        else:
            # 그룹 줄: 하위 모든 고유 폴더 열기
            tree_open_item(item_id, open_file_only=False)

    def on_tree_space(event):
        item_id = tree.focus()
        if item_id:
            toggle_checked(item_id)
        return "break"

    _missing_cleanup_state = {"running": False}
    _missing_cleanup_buttons = []

    def _set_missing_cleanup_busy(busy):
        for widget in _missing_cleanup_buttons:
            try:
                widget.configure(state="disabled" if busy else "normal")
            except Exception:
                pass
        try:
            search_combo.configure(state="disabled" if busy else "readonly")
        except Exception:
            pass

    def remove_missing_files():
        """없는 파일 검사·DB 정리·저장·화면 반영을 백그라운드/증분 방식으로 수행한다."""
        if _missing_cleanup_state["running"]:
            return
        if _chunk_job_id["id"] is not None:
            status_bar.config(text="결과 표시가 끝난 뒤 없는 파일 정리를 실행해 주세요.")
            return
        if not saved_groups and not deleted_paths:
            return

        _missing_cleanup_state["running"] = True
        _set_missing_cleanup_busy(True)

        # 작업 중 검색 결과가 바뀌지 않도록 현재 옵션과 데이터를 스냅샷으로 고정한다.
        method, hash_size, aspect_ratio_tol, tolerance = _resolve_current_hash_opts()
        search_options = (method, hash_size, aspect_ratio_tol, tolerance)
        groups_snapshot = tuple(tuple(group) for group in saved_groups)
        pending_deleted_snapshot = set(deleted_paths)
        total_items = sum(len(group) for group in groups_snapshot)

        status_bar.config(text=f"없는 파일 검사 중… 0 / {total_items:,}")

        def report_progress(scanned, total, missing_count):
            try:
                win.after(
                    0,
                    lambda s=scanned, t=total, m=missing_count: (
                        status_bar.config(
                            text=f"없는 파일 검사 중… {s:,} / {t:,} (누락 {m:,})"
                        )
                        if _missing_cleanup_state["running"] else None
                    ),
                )
            except Exception:
                pass

        def worker():
            remaining_by_index = []
            missing_paths = []
            cleanup_paths = set(pending_deleted_snapshot)
            error_text = None

            try:
                remaining_by_index, missing_paths = _partition_existing_result_groups(
                    groups_snapshot, progress=report_progress
                )
                missing_paths = list(dict.fromkeys(missing_paths))
                cleanup_paths.update(missing_paths)
                new_groups = [group for group in remaining_by_index if len(group) > 1]

                if cleanup_paths:
                    # 결과 그룹 테이블은 바로 아래 bulk 저장으로 교체하므로 중복 DELETE는 생략한다.
                    remove_missing_files_from_cache(
                        method, hash_size, cleanup_paths, remove_duplicate_results=False
                    )
                    _save_groups_to_db(new_groups, method, hash_size, raise_errors=True)
                    save_duplicate_groups_json(
                        new_groups, search_options=search_options, raise_errors=True
                    )
            except Exception as exc:
                error_text = str(exc)

            def apply_result():
                try:
                    if not win.winfo_exists():
                        return
                except Exception:
                    return

                if error_text is not None:
                    _missing_cleanup_state["running"] = False
                    _set_missing_cleanup_busy(False)
                    deleted_paths.update(cleanup_paths)
                    status_bar.config(text="없는 파일 정리 실패")
                    logger.error(f"[없는 파일 정리 실패] {error_text}")
                    messagebox.showwarning(
                        lang["ui"].get("info", "정보"),
                        f"없는 파일 정리 중 오류가 발생했습니다.\n{error_text}",
                        parent=win,
                    )
                    return

                if not cleanup_paths:
                    _missing_cleanup_state["running"] = False
                    _set_missing_cleanup_busy(False)
                    status_bar.config(text=f"없는 파일 없음 ({total_items:,}개 확인)")
                    return

                missing_set = set(missing_paths)
                tree_nodes_to_delete = []

                # child_ids와 saved_groups는 같은 순서로 관리되므로 Tcl tree.set() 조회 없이
                # Python zip으로 누락 노드를 찾는다. 변경이 없는 그룹은 즉시 건너뛴다.
                for group_index, remaining_group in enumerate(remaining_by_index):
                    if group_index >= len(saved_groups) or group_index >= len(all_group_tree_nodes):
                        break

                    parent_id, child_ids = all_group_tree_nodes[group_index]
                    old_group = saved_groups[group_index]
                    if len(remaining_group) == len(old_group):
                        continue

                    kept_child_ids = []
                    missing_child_ids = []
                    for path, child_id in zip(old_group, child_ids):
                        if path in missing_set:
                            missing_child_ids.append(child_id)
                        else:
                            kept_child_ids.append(child_id)

                    if len(remaining_group) <= 1:
                        tree_nodes_to_delete.append(parent_id)
                        _deleted_group_ids.add(parent_id)
                        _attached_group_ids.discard(parent_id)
                        _checked_item_ids.discard(parent_id)
                        for child_id in child_ids:
                            _attached_child_ids.discard(child_id)
                            _checked_item_ids.discard(child_id)
                        saved_groups[group_index] = []
                        all_group_tree_nodes[group_index] = (parent_id, [])
                        continue

                    tree_nodes_to_delete.extend(missing_child_ids)
                    for child_id in missing_child_ids:
                        _attached_child_ids.discard(child_id)
                        _checked_item_ids.discard(child_id)

                    saved_groups[group_index] = list(remaining_group)
                    all_group_tree_nodes[group_index] = (parent_id, kept_child_ids)
                    try:
                        if tree.exists(parent_id):
                            tree.set(parent_id, "count", len(remaining_group))
                            set_checked(
                                parent_id,
                                bool(kept_child_ids)
                                and all(child_id in _checked_item_ids for child_id in kept_child_ids),
                            )
                    except Exception:
                        pass

                def finish_tree_cleanup():
                    with _preview_image_cache_lock:
                        stale_preview_keys = [
                            key for key in _preview_image_cache if key[0] in missing_set
                        ]
                        for key in stale_preview_keys:
                            _preview_image_cache.pop(key, None)

                    deleted_paths.difference_update(cleanup_paths)
                    new_group_count = sum(1 for group in saved_groups if len(group) > 1)
                    removed_count = len(missing_paths)

                    if tree.selection():
                        show_selected_preview()
                    else:
                        display_preview_for_group([])

                    # 모든 Treeview 삭제가 끝난 뒤에만 다른 UI 작업을 허용한다.
                    _missing_cleanup_state["running"] = False
                    _set_missing_cleanup_busy(False)

                    def finish_status():
                        status_bar.config(
                            text=f"없는 파일 {removed_count:,}개 제거 완료 | 남은 그룹 {new_group_count:,}개"
                        )

                    _apply_path_filter(on_complete=finish_status)
                    logger.info(
                        f"[bold cyan][알림] 없는 파일 {removed_count:,}개 제거 완료 "
                        f"(결과 그룹 {new_group_count:,}개)[/bold cyan]"
                    )

                # 많은 Treeview 노드를 한 번에 삭제하지 않고 UI 프레임마다 300개씩 처리한다.
                def _delete_tree_nodes_chunk(offset=0):
                    end = min(offset + 300, len(tree_nodes_to_delete))
                    batch = tree_nodes_to_delete[offset:end]
                    if batch:
                        try:
                            tree.delete(*batch)
                        except Exception:
                            for node_id in batch:
                                try:
                                    tree.delete(node_id)
                                except Exception:
                                    pass

                    if end < len(tree_nodes_to_delete):
                        status_bar.config(
                            text=f"없는 파일 목록 반영 중… {end:,} / {len(tree_nodes_to_delete):,}"
                        )
                        try:
                            win.after(1, lambda next_offset=end: _delete_tree_nodes_chunk(next_offset))
                        except Exception:
                            pass
                    else:
                        finish_tree_cleanup()

                _delete_tree_nodes_chunk()


            try:
                win.after(0, apply_result)
            except Exception:
                pass

        threading.Thread(target=worker, daemon=True).start()

    def remove_singleton_groups():
        """항목이 1개만 남은 그룹을 목록에서 제거"""
        if _missing_cleanup_state["running"] or not saved_groups:
            return
        removed_count = 0
        new_groups = []
        for group in saved_groups:
            if len(group) <= 1:
                removed_count += 1
                for p in group:
                    deleted_paths.add(p)
            else:
                new_groups.append(group)
        if removed_count == 0:
            messagebox.showinfo(lang["ui"].get("info", "정보"), lang["ui"].get("no_singleton_groups", "단일 항목 그룹이 없습니다."), parent=win)
            win.lift()
            win.focus_force()
            return
        # DB 및 JSON 저장
        _save_groups_to_db(new_groups)
        save_duplicate_groups_json(new_groups)
        messagebox.showinfo(lang["ui"].get("info", "정보"), lang["ui"].get("removed_singletons", "단일 항목 그룹 {count}개를 제거했습니다.").format(count=removed_count), parent=win)
        win.lift()
        win.focus_force()
        _populate_tree(new_groups, live_label=False)

    def remove_selected_items():
        """체크한 항목을 즉시 제거하고 필터/상태 캐시도 함께 정리한다."""
        if _missing_cleanup_state["running"]:
            return
        checked_groups, checked_files = get_checked_items()
        if not checked_groups and not checked_files:
            return

        tree_nodes_to_delete = set()
        group_indices_to_clear = set(checked_groups)

        for group_idx in group_indices_to_clear:
            if 0 <= group_idx < len(all_group_tree_nodes):
                parent_id, child_ids = all_group_tree_nodes[group_idx]
                tree_nodes_to_delete.add(parent_id)
                _checked_item_ids.discard(parent_id)
                _attached_group_ids.discard(parent_id)
                _deleted_group_ids.add(parent_id)
                for child_id in child_ids:
                    _checked_item_ids.discard(child_id)
                    _attached_child_ids.discard(child_id)
                if group_idx < len(saved_groups):
                    for path in saved_groups[group_idx]:
                        deleted_paths.add(path)
                    saved_groups[group_idx] = []

        for file_path, group_id in checked_files:
            group_idx = _get_group_index(group_id)
            if 0 <= group_idx < len(saved_groups):
                if file_path in saved_groups[group_idx]:
                    saved_groups[group_idx].remove(file_path)
                    deleted_paths.add(file_path)

                for child_id in tree.get_children(group_id):
                    if tree.set(child_id, "path") == file_path:
                        tree_nodes_to_delete.add(child_id)
                        _checked_item_ids.discard(child_id)
                        _attached_child_ids.discard(child_id)

                if len(saved_groups[group_idx]) <= 1:
                    tree_nodes_to_delete.add(group_id)
                    _checked_item_ids.discard(group_id)
                    _attached_group_ids.discard(group_id)
                    _deleted_group_ids.add(group_id)
                    for remaining_path in saved_groups[group_idx]:
                        deleted_paths.add(remaining_path)
                    saved_groups[group_idx] = []

        for node_id in tree_nodes_to_delete:
            try:
                tree.delete(node_id)
            except Exception:
                pass

        # 증분 삭제로 제거된 Treeview ID가 다음 필터 작업에 남지 않도록 동기화한다.
        for group_idx, (parent_id, child_ids) in enumerate(all_group_tree_nodes):
            if parent_id in tree_nodes_to_delete:
                for child_id in child_ids:
                    _checked_item_ids.discard(child_id)
                    _attached_child_ids.discard(child_id)
                all_group_tree_nodes[group_idx] = (parent_id, [])
            else:
                all_group_tree_nodes[group_idx] = (
                    parent_id,
                    [child_id for child_id in child_ids if child_id not in tree_nodes_to_delete],
                )

        new_groups = [group for group in saved_groups if len(group) > 1]
        threading.Thread(
            target=lambda: (_save_groups_to_db(new_groups), save_duplicate_groups_json(new_groups)),
            daemon=True
        ).start()
        _apply_path_filter()

    def delete_selected_files():
        """선택된 파일을 실제로 삭제하고 복사본에서도 제거 (백그라운드 삭제 + 증분 제거)"""
        if _missing_cleanup_state["running"]:
            return
        checked_groups, checked_files = get_checked_items()
        if not checked_groups and not checked_files:
            return
        confirm_msg = lang["ui"].get(
            "delete_files_confirm",
            "선택한 파일을 실제로 삭제하시겠습니까? 이 작업은 되돌릴 수 없습니다.",
        )
        if not messagebox.askyesno(lang["ui"].get("confirm", "확인"), confirm_msg, parent=win, default=messagebox.NO):
            win.lift()
            win.focus_force()
            return
        win.lift()
        win.focus_force()

        paths_to_delete = []
        for group_index in checked_groups:
            if 0 <= group_index < len(saved_groups):
                paths_to_delete.extend(saved_groups[group_index])
        for file_path, _group_id in checked_files:
            if file_path not in paths_to_delete:
                paths_to_delete.append(file_path)

        failed = []
        for file_path in paths_to_delete:
            try:
                if os.path.isfile(file_path):
                    os.remove(file_path)
                    deleted_paths.add(file_path)
            except OSError:
                failed.append(file_path)

        remove_selected_items()

        if failed:
            messagebox.showwarning(
                lang["ui"].get("info", "정보"),
                lang["ui"].get("delete_files_error", "일부 파일을 삭제하지 못했습니다.") + "\n" + "\n".join(failed),
                parent=win,
            )
            win.lift()
            win.focus_force()

    def invert_selection():
        # 일괄 체크 작업 중 실시간 새로고침 유예
        live_refresh_cooldown_until["value"] = time.time() + 5
        for group_id in tree.get_children():
            current_group = is_checked(group_id)
            set_checked(group_id, not current_group)
            for child_id in tree.get_children(group_id):
                set_checked(child_id, not is_checked(child_id))
        update_status_bar()

    def select_all():
        """모든 그룹/항목 체크"""
        # 일괄 체크 작업 중 실시간 새로고침 유예
        live_refresh_cooldown_until["value"] = time.time() + 5
        for group_id in tree.get_children():
            set_checked(group_id, True)
            for child_id in tree.get_children(group_id):
                set_checked(child_id, True)
        update_status_bar()

    def deselect_all():
        """모든 그룹/항목 체크 해제"""
        # 일괄 체크 해제 작업 중 실시간 새로고침 유예
        live_refresh_cooldown_until["value"] = time.time() + 5
        for group_id in tree.get_children():
            set_checked(group_id, False)
            for child_id in tree.get_children(group_id):
                set_checked(child_id, False)
        update_status_bar()

    remove_missing_btn = tk.Button(button_bar, text=lang["ui"].get("remove_missing", "없는파일 목록에서 제거"), command=remove_missing_files)
    remove_missing_btn.pack(side="left")
    add_tooltip(remove_missing_btn, lang["ui"].get("tooltip_remove_missing", ""))

    remove_singletons_btn = tk.Button(button_bar, text=lang["ui"].get("remove_singletons", "단일 항목 그룹 제거"), command=remove_singleton_groups)
    remove_singletons_btn.pack(side="left")
    add_tooltip(remove_singletons_btn, lang["ui"].get("tooltip_remove_singletons", ""))

    remove_selected_btn = tk.Button(button_bar, text=lang["ui"].get("remove_selected", "체크한 그룹/항목 목록에서 제거"), command=remove_selected_items)
    remove_selected_btn.pack(side="left")
    add_tooltip(remove_selected_btn, lang["ui"].get("tooltip_remove_selected", ""))

    delete_selected_btn = tk.Button(button_bar, text=lang["ui"].get("delete_selected_items", "선택 항목 실제 파일 삭제"), command=delete_selected_files)
    delete_selected_btn.pack(side="left")
    add_tooltip(delete_selected_btn, lang["ui"].get("tooltip_delete_selected", ""))

    select_all_btn = tk.Button(button_bar, text=lang["ui"].get("select_all", "전체선택"), command=select_all)
    select_all_btn.pack(side="left")
    add_tooltip(select_all_btn, lang["ui"].get("tooltip_select_all", ""))

    deselect_all_btn = tk.Button(button_bar, text=lang["ui"].get("deselect_all", "전체해제"), command=deselect_all)
    deselect_all_btn.pack(side="left")
    add_tooltip(deselect_all_btn, lang["ui"].get("tooltip_deselect_all", ""))

    invert_btn = tk.Button(button_bar, text=lang["ui"].get("invert_selection", "선택 항목 반전"), command=invert_selection)
    invert_btn.pack(side="left")
    add_tooltip(invert_btn, lang["ui"].get("tooltip_invert_selection", ""))

    open_group_folders_btn = tk.Button(button_bar, text=lang["ui"].get("open_group_folders", "그룹 폴더 열기"), command=open_group_folders)
    open_group_folders_btn.pack(side="left")
    add_tooltip(open_group_folders_btn, lang["ui"].get("tooltip_open_group_folders", ""))

    copy_paths_btn = tk.Button(button_bar, text=lang["ui"].get("copy_paths", "파일 경로 복사"), command=_copy_selected_paths)
    copy_paths_btn.pack(side="left")
    add_tooltip(copy_paths_btn, lang["ui"].get("tooltip_copy_paths", ""))

    copy_folder_paths_btn = tk.Button(button_bar, text=lang["ui"].get("copy_folder_paths", "폴더 경로 복사"), command=_copy_selected_folder_paths)
    copy_folder_paths_btn.pack(side="left")
    add_tooltip(copy_folder_paths_btn, lang["ui"].get("tooltip_copy_folder_paths", ""))

    def refresh_results():
        """새로고침: 삭제/제거한 항목을 원본에 반영 후 원본에서 다시 복사해오기"""
        if _missing_cleanup_state["running"]:
            return
        # 1. 삭제/제거된 항목을 원본에 반영 (현재 표시 중인 검색 결과 기준)
        apply_changes_on_close()
        # 2. deleted_paths 초기화 (이미 반영했으므로)
        deleted_paths.clear()

        # 3. 현재 표시 중이던 검색 결과 기준으로 다시 로드 (config 결과로 덮어쓰지 않도록)
        if current_hash_opts["method"] and current_hash_opts["hash_size"]:
            method = current_hash_opts["method"]
            hash_size = current_hash_opts["hash_size"]
            aspect_ratio_tol = current_hash_opts.get("aspect_ratio_tol")
            tolerance = current_hash_opts.get("tolerance")
            if aspect_ratio_tol is not None and tolerance is not None:
                # JSON 결과 다시 로드
                from results import _load_groups_from_json
                json_path = duplicate_results_json_path(method, hash_size, aspect_ratio_tol, tolerance)
                groups = _load_groups_from_json(json_path, method, hash_size, aspect_ratio_tol, tolerance, populate_pairs=False)
            else:
                # DB 결과 다시 로드
                from comparator import load_duplicate_results_from_db
                groups = load_duplicate_results_from_db(method, hash_size)
            if groups:
                is_live_mode["value"] = False
                _populate_tree(groups, live_label=False)
            else:
                load_results()
        else:
            # 현재 config 기준 결과
            load_results()
        logger.info("[bold cyan][알림] 결과창 새로고침 완료[/bold cyan]")

    refresh_btn = tk.Button(button_bar, text=lang["ui"].get("refresh_results", "새로고침"), command=refresh_results)
    refresh_btn.pack(side="left")
    add_tooltip(refresh_btn, lang["ui"].get("tooltip_refresh_results", ""))

    _missing_cleanup_buttons.extend([
        remove_missing_btn,
        remove_singletons_btn,
        remove_selected_btn,
        delete_selected_btn,
        select_all_btn,
        deselect_all_btn,
        invert_btn,
        refresh_btn,
    ])

    def _request_close():
        if _missing_cleanup_state["running"]:
            status_bar.config(text="없는 파일 정리 작업이 끝난 뒤 창을 닫을 수 있습니다.")
            return
        win.destroy()

    win.protocol("WM_DELETE_WINDOW", _request_close)

    # ── 트리 전용 바인딩 (단축키가 아닌 동작) ──
    # 삭제/그룹폴더열기 등 버튼 단축키는 shortcuts.apply_shortcuts가 관리
    tree.bind("<<TreeviewSelect>>", show_selected_preview)
    tree.bind("<Button-1>", on_tree_click)
    tree.bind("<Double-1>", on_tree_double_click)
    tree.bind("<Button-3>", on_tree_right_click)
    tree.bind("<space>", on_tree_space)
    # 경로/폴더 복사(Ctrl+C, Ctrl+Shift+C)는 shortcuts.apply_shortcuts가 관리

    # ============================================================
    # 실시간 중복 그룹 갱신 (백그라운드 스레드 + UI 스레드 분리)
    # - '자동 재갱신' 체크박스(auto_refresh_var)로 제어됨
    # - 기본값: 해제 (수동 새로고침만 동작)
    # ============================================================
    live_refresh_enabled = {"value": False}
    live_refresh_after_id = {"id": None}
    last_group_count = {"value": 0}  # 마지막으로 확인한 그룹 수

    def _on_auto_refresh_toggle():
        """자동 재갱신 체크박스 토글 시 실시간 폴링 시작/중지"""
        if auto_refresh_var.get():
            # 체크: 실시간 폴링 시작 (이미 실행 중이면 중복 예약 방지)
            if not live_refresh_enabled["value"]:
                live_refresh_enabled["value"] = True
                if live_refresh_after_id["id"] is None:
                    refresh_live_groups()
        else:
            # 해제: 실시간 폴링 중지
            stop_live_refresh()
        logger.info(f"[bold cyan][알림] 자동 재갱신 {'활성화' if auto_refresh_var.get() else '비활성화'}[/bold cyan]")

    def refresh_live_groups():
        """진행 중인 비교의 중복 그룹을 실시간으로 트리에 반영 (백그라운드)"""
        if not live_refresh_enabled["value"]:
            return
        if _missing_cleanup_state["running"]:
            live_refresh_after_id["id"] = win.after(2000, refresh_live_groups)
            return

        # 사용자가 체크 작업 중이면 갱신 유예 (체크 상태가 초기화되지 않도록)
        if time.time() < live_refresh_cooldown_until["value"]:
            live_refresh_after_id["id"] = win.after(2000, refresh_live_groups)
            return

        # 백그라운드 스레드에서 get_duplicate_groups() 실행 (UI 블로킹 방지)
        def fetch_groups():
            if not live_refresh_enabled["value"]:
                return
            try:
                if not is_stop_requested():
                    groups = get_duplicate_groups()
                    if groups and len(groups) != last_group_count["value"]:
                        # UI 스레드에서 트리 갱신 (미리보기는 첫 그룹만 갱신하지 않음)
                        def update_ui():
                            try:
                                if _missing_cleanup_state["running"]:
                                    return
                                is_live_mode["value"] = True
                                # 실시간 갱신 시 미리보기 유지 (사용자가 보고 있는 그룹이
                                # 재구성으로 사라지지 않도록 _populate_tree의
                                # display_preview_for_group 호출 방지)
                                _live_populate_tree(groups, live_label=True)
                                last_group_count["value"] = len(groups)
                            except Exception:
                                pass
                        win.after(0, update_ui)
            except Exception:
                pass

        threading.Thread(target=fetch_groups, daemon=True).start()

        # 다음 폴링 예약 (2초 간격 - UI 부하 감소)
        live_refresh_after_id["id"] = win.after(2000, refresh_live_groups)

    def _live_populate_tree(groups, live_label=False):
        """실시간 갱신도 파일 행 수 기준으로 분할하고 기존 체크/선택 상태를 복원한다."""
        nonlocal saved_groups, all_group_tree_nodes
        _cancel_chunk_job()
        _cancel_filter_job()
        _result_load_generation["value"] += 1
        _refresh_checked_folders()

        checked_paths = set()
        for group_index, (group_id, child_ids) in enumerate(all_group_tree_nodes):
            if group_index >= len(saved_groups):
                break
            # 현재 화면에 실제로 붙어 있는 그룹/항목을 기준으로 상태를 보존한다.
            # 필터가 청크 실행 중이어도 마지막 완료 세대의 visible 캐시에 의존하지 않는다.
            if group_id not in _attached_group_ids:
                continue
            group = saved_groups[group_index]
            group_checked = group_id in _checked_item_ids
            for child_id, file_path in zip(child_ids, group):
                if child_id in _attached_child_ids and (
                    group_checked or child_id in _checked_item_ids
                ):
                    checked_paths.add(file_path)

        selected_preview_group = None
        selected = tree.selection()
        if selected:
            item_id = selected[0]
            parent_id = tree.parent(item_id)
            idx = _get_group_index(parent_id if parent_id else item_id)
            if 0 <= idx < len(saved_groups):
                selected_preview_group = saved_groups[idx]

        saved_groups = [list(g) for g in groups] if groups else []
        tree.delete(*tree.get_children())
        all_group_tree_nodes.clear()
        _checked_item_ids.clear()
        _visible_group_ids.clear()
        _visible_children_by_group.clear()
        _visible_item_count["value"] = 0
        _attached_group_ids.clear()
        _attached_child_ids.clear()
        _deleted_group_ids.clear()

        if not saved_groups:
            update_status_bar()
            return

        label_suffix = " (실시간)" if live_label else ""
        total_groups = len(saved_groups)
        total_items = sum(len(group) for group in saved_groups)
        chunk_size = 300
        cursor = {"group": 0, "item": 0, "parent": None, "children": None}
        inserted_total = {"value": 0}

        def _insert_live_chunk():
            inserted = 0
            while cursor["group"] < total_groups and inserted < chunk_size:
                group_index = cursor["group"]
                group = saved_groups[group_index]

                if cursor["parent"] is None:
                    parent_id = tree.insert(
                        "", "end",
                        text=f"Group {group_index + 1}{label_suffix}",
                        values=("☐", len(group), ""),
                        open=True,
                        tags=("group", group_index),
                    )
                    child_ids = []
                    all_group_tree_nodes.append((parent_id, child_ids))
                    _attached_group_ids.add(parent_id)
                    cursor["parent"] = parent_id
                    cursor["children"] = child_ids

                if not group:
                    cursor["group"] += 1
                    cursor["item"] = 0
                    cursor["parent"] = None
                    cursor["children"] = None
                    continue

                while cursor["item"] < len(group) and inserted < chunk_size:
                    file_path = group[cursor["item"]]
                    child_id = tree.insert(
                        cursor["parent"], "end",
                        text=os.path.basename(file_path),
                        values=("☐", "", file_path),
                        tags=("item",),
                        open=False,
                    )
                    cursor["children"].append(child_id)
                    _attached_child_ids.add(child_id)
                    if file_path in checked_paths:
                        set_checked(child_id, True)
                    cursor["item"] += 1
                    inserted += 1
                    inserted_total["value"] += 1

                if cursor["item"] >= len(group):
                    child_ids = cursor["children"]
                    if child_ids and all(child_id in _checked_item_ids for child_id in child_ids):
                        set_checked(cursor["parent"], True)
                    cursor["group"] += 1
                    cursor["item"] = 0
                    cursor["parent"] = None
                    cursor["children"] = None

            if cursor["group"] < total_groups:
                status_bar.config(
                    text=f"실시간 결과 갱신 중… {inserted_total['value']:,} / {total_items:,} 항목"
                )
                _chunk_job_id["id"] = win.after(1, _insert_live_chunk)
            else:
                _chunk_job_id["id"] = None
                _apply_path_filter()

                if selected_preview_group is not None:
                    for group_index, group in enumerate(saved_groups):
                        if group == selected_preview_group:
                            try:
                                first_child = tree.get_children(all_group_tree_nodes[group_index][0])[0]
                                tree.selection_set(first_child)
                                tree.focus(first_child)
                            except Exception:
                                pass
                            break

        _insert_live_chunk()

    def stop_live_refresh():
        """실시간 갱신 중지"""
        live_refresh_enabled["value"] = False
        if live_refresh_after_id["id"] is not None:
            try:
                win.after_cancel(live_refresh_after_id["id"])
            except Exception:
                pass
            live_refresh_after_id["id"] = None

    # ============================================================
    # 외부(run.py)에서 호출 가능한 인터페이스
    # - run.py에서 자동 재시도가 발생할 때 이 함수를 호출하여
    #   '자동 재갱신' 체크박스가 켜져 있으면 결과를 자동으로 재로드
    # ============================================================
    def _notify_compare_retry():
        """자동 재시도 후 결과 자동 갱신 (체크박스가 켜져 있을 때만)"""
        if auto_refresh_var.get():
            def _do_auto_refresh():
                if _missing_cleanup_state["running"]:
                    try:
                        win.after(1000, _do_auto_refresh)
                    except Exception:
                        pass
                    return
                try:
                    # 1. 삭제/제거된 항목을 원본에 반영
                    apply_changes_on_close()
                    # 2. deleted_paths 초기화 (이미 반영했으므로)
                    deleted_paths.clear()
                    # 3. 원본에서 다시 복사본 가져오기
                    load_results()
                    logger.info("[bold cyan][알림] 자동 재시도 후 결과창 자동 갱신 완료[/bold cyan]")
                except Exception as e:
                    logger.error(f"[결과 자동 갱신 오류] {e}")
            try:
                win.after(0, _do_auto_refresh)
            except Exception:
                pass

    # run.py에서 접근할 수 있도록 win 객체에 콜백 노출
    win.notify_compare_retry = _notify_compare_retry

    def _save_results_settings():
        """결과창 설정(폴더 필터/라디오/자동 재갱신/해시/비트차이)을 config.yml에 저장"""
        try:
            from config import load_config, save_config
            cfg = load_config() or {}
            ui_results = cfg.setdefault("ui_results", {})
            ui_results["folder_filter"] = folder_filter_var.get()
            ui_results["group_view"] = group_view_var.get()
            ui_results["folder_scope"] = folder_scope_var.get() if "folder_scope_var" in dir() else "checked"
            ui_results["min_item_count"] = min_count_var.get() if "min_count_var" in dir() else ""
            ui_results["auto_refresh"] = bool(auto_refresh_var.get())
            ui_results["show_hash"] = bool(show_hash_var.get())
            save_config(cfg)
        except Exception:
            pass

    def apply_changes_on_close():
        """창 닫기 시 삭제/제거된 파일을 원본 결과에 반영"""
        if deleted_paths and not _missing_cleanup_state["running"]:
            try:
                method, hash_size, _ratio, _tol = _resolve_current_hash_opts()
                count = len(deleted_paths)
                # 결과 그룹은 아래에서 전체 교체하므로 중복 결과 행 삭제는 생략한다.
                remove_missing_files_from_cache(
                    method, hash_size, set(deleted_paths), remove_duplicate_results=False
                )
                new_groups = [list(g) for g in saved_groups if len(g) > 1]
                _save_groups_to_db(new_groups, method, hash_size, raise_errors=True)
                save_duplicate_groups_json(
                    new_groups,
                    search_options=_resolve_current_hash_opts(),
                    raise_errors=True,
                )
                deleted_paths.clear()  # 중복 반영 방지를 위해 초기화
                logger.info(f"[bold cyan][알림] 결과창 변경사항 반영: {count}개 파일 제거됨[/bold cyan]")
            except Exception as e:
                logger.error(f"[결과창 반영 오류] {e}")

    # 검색 결과 목록 초기화
    valid_options = refresh_search_list()
    if valid_options:
        # 기본값: 첫 번째 항목 (또는 현재 검사 진행 중인 것)
        search_combo.current(0)
        on_search_selected()
    else:
        # 결과가 없으면 기존 load_results() 시도
        load_results()

    # 실시간 갱신 시작
    refresh_live_groups()

    def _on_destroy(event):
        if event.widget == win:
            stop_live_refresh()
            _cancel_chunk_job()
            _cancel_filter_job()
            if _path_filter_after_id["id"] is not None:
                try:
                    win.after_cancel(_path_filter_after_id["id"])
                except Exception:
                    pass
                _path_filter_after_id["id"] = None
            apply_changes_on_close()
            _save_results_settings()
            preview_canvas.unbind_all("<MouseWheel>")

    # 창이 닫힐 때: 실시간 갱신 중지 + 변경사항 원본 반영
    win.bind("<Destroy>", _on_destroy)

    # ============================================================
    # 단축키 등록 및 적용 (결과창) - 활성화된 결과창에서만 동작
    # ============================================================
    register_action("remove_missing", remove_missing_files)
    register_action("remove_singletons", remove_singleton_groups)
    register_action("remove_selected", lambda: remove_selected_items())
    register_action("delete_selected", lambda: delete_selected_files())
    register_action("select_all", select_all)
    register_action("deselect_all", deselect_all)
    register_action("invert_selection", invert_selection)
    register_action("open_group_folders", open_group_folders)
    register_action("copy_paths", _copy_selected_paths)
    register_action("copy_folder_paths", _copy_selected_folder_paths)
    register_action("refresh_results", refresh_results)

    from config import load_config as _results_shortcuts_config
    _sc_cfg = _results_shortcuts_config() or {}
    apply_shortcuts(win, _sc_cfg, "results")

    # 닫힐 때 단축키 해제 및 콜백 정리 (별도 바인딩으로 중복 실행 방지)
    def _cleanup_shortcuts(event):
        if event.widget != win:
            return
        try:
            unbind_shortcuts(win, "results")
        except Exception:
            pass
        for k in ("remove_missing", "remove_singletons", "remove_selected", "delete_selected",
                  "select_all", "deselect_all", "invert_selection",
                  "open_group_folders", "copy_paths", "copy_folder_paths",
                  "refresh_results"):
            from shortcuts import unregister_action
            unregister_action(k)

    win.bind("<Destroy>", _cleanup_shortcuts, add="+")

    return win
