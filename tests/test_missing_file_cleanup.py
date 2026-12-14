"""
없는 파일 정리 경로의 일괄 삭제 및 그룹 필터 회귀 테스트.
"""
import os
import sqlite3
import tempfile
import unittest

import database
import comparator
from database import _table_name, _ensure_tables_exist
from state import (
    hash_memory_cache, hash_memory_lock,
    compare_memory_cache, compare_memory_lock,
    duplicate_pairs, duplicates_lock,
    image_sizes, image_sizes_lock,
)
from ui_results import _partition_existing_result_groups


class MissingFilePartitionTests(unittest.TestCase):
    def test_partitions_groups_without_dropping_singletons_from_scan_result(self):
        groups = [["exists-a", "missing-a"], ["exists-b", "exists-c"], ["missing-b"]]
        exists = {"exists-a", "exists-b", "exists-c"}
        progress = []

        remaining, missing = _partition_existing_result_groups(
            groups,
            is_file=lambda path: path in exists,
            progress=lambda scanned, total, count: progress.append((scanned, total, count)),
            progress_interval=1,
        )

        self.assertEqual(remaining, [["exists-a"], ["exists-b", "exists-c"], []])
        self.assertEqual(set(missing), {"missing-a", "missing-b"})
        self.assertEqual(progress[-1], (5, 5, 2))


class MissingFileCacheCleanupTests(unittest.TestCase):
    def setUp(self):
        database._flush_db_writes()
        handle = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
        handle.close()
        self.db_path = handle.name
        self.old_database_path = database.DB_FILE
        self.old_comparator_path = comparator.DB_FILE
        database.DB_FILE = self.db_path
        comparator.DB_FILE = self.db_path
        self.method = "dhash"
        self.hash_size = 8
        self.missing = os.path.join(os.sep, "idf-test", "missing.png")
        self.keep = os.path.join(os.sep, "idf-test", "keep.png")
        database.init_db()

        self.tables = {
            name: _table_name(name, self.method, self.hash_size)
            for name in ("hash_cache", "compare_cache", "compare_progress", "duplicate_results")
        }
        with database.db_lock:
            with sqlite3.connect(self.db_path) as conn:
                cur = conn.cursor()
                _ensure_tables_exist(cur, self.method, self.hash_size)
                cur.executemany(
                    f"INSERT OR REPLACE INTO {self.tables['hash_cache']} (path, hash, mtime, size) VALUES (?,?,?,?)",
                    [(self.missing, "aa", 1, 1), (self.keep, "bb", 1, 1)],
                )
                cur.executemany(
                    f"INSERT OR REPLACE INTO {self.tables['compare_cache']} (file1, file2, hamming_distance) VALUES (?,?,?)",
                    [
                        (self.missing, self.keep, 1),
                        (self.keep, self.missing, 2),
                        (self.keep, self.keep + ".other", 3),
                    ],
                )
                cur.executemany(
                    f"INSERT OR REPLACE INTO {self.tables['compare_progress']} (path) VALUES (?)",
                    [(self.missing,), (self.keep,)],
                )
                cur.executemany(
                    f"INSERT OR REPLACE INTO {self.tables['duplicate_results']} (group_id, path) VALUES (?,?)",
                    [(0, self.missing), (0, self.keep)],
                )

        with hash_memory_lock:
            hash_memory_cache[(self.missing, self.method, self.hash_size)] = "aa"
            hash_memory_cache[(self.keep, self.method, self.hash_size)] = "bb"
        with compare_memory_lock:
            compare_memory_cache[(self.missing, self.keep, self.method, self.hash_size)] = 1
            compare_memory_cache[(self.keep, self.missing, self.method, self.hash_size)] = 2
            compare_memory_cache[(self.keep, self.keep + ".other", self.method, self.hash_size)] = 3
        with image_sizes_lock:
            image_sizes[self.missing] = (10, 10)
            image_sizes[self.keep] = (20, 20)
        with duplicates_lock:
            duplicate_pairs.add((self.missing, self.keep))
            duplicate_pairs.add((self.keep, self.keep + ".other"))

    def tearDown(self):
        with hash_memory_lock:
            hash_memory_cache.pop((self.missing, self.method, self.hash_size), None)
            hash_memory_cache.pop((self.keep, self.method, self.hash_size), None)
        with compare_memory_lock:
            compare_memory_cache.pop((self.missing, self.keep, self.method, self.hash_size), None)
            compare_memory_cache.pop((self.keep, self.missing, self.method, self.hash_size), None)
            compare_memory_cache.pop((self.keep, self.keep + ".other", self.method, self.hash_size), None)
        with image_sizes_lock:
            image_sizes.pop(self.missing, None)
            image_sizes.pop(self.keep, None)
        with duplicates_lock:
            duplicate_pairs.discard((self.missing, self.keep))
            duplicate_pairs.discard((self.keep, self.keep + ".other"))
        database.DB_FILE = self.old_database_path
        comparator.DB_FILE = self.old_comparator_path
        for suffix in ("", "-wal", "-shm"):
            try:
                os.remove(self.db_path + suffix)
            except OSError:
                pass

    def test_bulk_delete_removes_missing_paths_in_both_compare_columns(self):
        comparator.remove_missing_files_from_cache(
            self.method, self.hash_size, [self.missing, self.missing]
        )

        with sqlite3.connect(self.db_path) as conn:
            cur = conn.cursor()
            for table_name in ("hash_cache", "compare_progress", "duplicate_results"):
                table = self.tables[table_name]
                cur.execute(f"SELECT COUNT(*) FROM {table} WHERE path=?", (self.missing,))
                self.assertEqual(cur.fetchone()[0], 0)

            compare_table = self.tables["compare_cache"]
            cur.execute(
                f"SELECT COUNT(*) FROM {compare_table} WHERE file1=? OR file2=?",
                (self.missing, self.missing),
            )
            self.assertEqual(cur.fetchone()[0], 0)
            cur.execute(f"SELECT COUNT(*) FROM {self.tables['hash_cache']} WHERE path=?", (self.keep,))
            self.assertEqual(cur.fetchone()[0], 1)
            cur.execute(f"SELECT COUNT(*) FROM {compare_table}")
            self.assertEqual(cur.fetchone()[0], 1)
            cur.execute(f"PRAGMA index_list({compare_table})")
            index_names = {row[1] for row in cur.fetchall()}
            self.assertIn(f"idx_{compare_table}_file2", index_names)

        with hash_memory_lock:
            self.assertNotIn((self.missing, self.method, self.hash_size), hash_memory_cache)
            self.assertIn((self.keep, self.method, self.hash_size), hash_memory_cache)
        with compare_memory_lock:
            self.assertNotIn((self.missing, self.keep, self.method, self.hash_size), compare_memory_cache)
            self.assertNotIn((self.keep, self.missing, self.method, self.hash_size), compare_memory_cache)
            self.assertIn((self.keep, self.keep + ".other", self.method, self.hash_size), compare_memory_cache)
        with image_sizes_lock:
            self.assertNotIn(self.missing, image_sizes)
            self.assertIn(self.keep, image_sizes)
        with duplicates_lock:
            self.assertNotIn((self.missing, self.keep), duplicate_pairs)
            self.assertIn((self.keep, self.keep + ".other"), duplicate_pairs)


if __name__ == "__main__":
    unittest.main()
