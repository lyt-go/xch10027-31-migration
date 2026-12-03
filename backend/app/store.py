"""Durable module records; a write transaction holds its snapshot through validation.

水文观测两个模块（海流测量 current_measure、海气观测 meteorological_obs）的存量
已从整模块 JSON 迁移为可逐条更新的 SQLite 记录（module_records 表），迁移状态
持久化在 migration_state 表，支持暂停、恢复与回切，且每次切换都是原子整体同步，
读写始终只面向其中一份存储，不会把两边尚未齐全的数据凑在一起。
"""

from contextlib import closing, contextmanager
from contextvars import ContextVar
import json
import os
from pathlib import Path
import sqlite3

from app.seed import SEED_ROWS

# 已迁移为逐条记录的水文观测模块。
HYDRO_MODULES = ("current_measure", "meteorological_obs")

# 迁移状态：sqlite=逐条记录服务；json=模块JSON服务（含回切后）；paused=迁移暂停（JSON服务）。
STORAGE_LABELS = {"sqlite": "逐条SQLite记录", "json": "模块JSON", "paused": "模块JSON（迁移暂停）"}


class Store:
    def __init__(self):
        self.path = Path(os.environ.get("WORKBENCH_DB", "runtime/workbench.sqlite3"))
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.active = ContextVar("workbench_transaction", default=None)
        with closing(self.connect()) as db, db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS modules (name TEXT PRIMARY KEY, records TEXT NOT NULL)"
            )
            db.execute(
                """CREATE TABLE IF NOT EXISTS module_records (
                    module TEXT NOT NULL,
                    entry_id INTEGER NOT NULL,
                    payload TEXT NOT NULL,
                    PRIMARY KEY (module, entry_id)
                )"""
            )
            db.execute(
                """CREATE TABLE IF NOT EXISTS migration_state (
                    module TEXT PRIMARY KEY,
                    state TEXT NOT NULL
                )"""
            )
            # 模型模拟启跑工作流：开始请求、配对候选、签认确认。
            db.execute(
                """CREATE TABLE IF NOT EXISTS sim_start_requests (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    simulation_id INTEGER NOT NULL UNIQUE,
                    station TEXT NOT NULL,
                    status TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    started_at TEXT
                )"""
            )
            db.execute(
                """CREATE TABLE IF NOT EXISTS sim_pairings (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    request_id INTEGER NOT NULL,
                    station TEXT NOT NULL,
                    meteo_ids TEXT NOT NULL,
                    current_ids TEXT NOT NULL,
                    mean_flow REAL NOT NULL,
                    complete INTEGER NOT NULL,
                    status TEXT NOT NULL,
                    qualified_by INTEGER,
                    signature TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )"""
            )
            db.execute(
                """CREATE TABLE IF NOT EXISTS sim_confirmations (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    request_id INTEGER NOT NULL,
                    pairing_id INTEGER NOT NULL,
                    round INTEGER NOT NULL,
                    modeler TEXT,
                    created_at TEXT NOT NULL
                )"""
            )
            db.executemany(
                "INSERT OR IGNORE INTO modules VALUES (?,?)",
                [
                    (name, json.dumps(rows, ensure_ascii=False))
                    for name, rows in SEED_ROWS.items()
                ],
            )
        # 首次启动时把水文观测存量从模块 JSON 原子迁移为逐条记录；
        # 之后尊重持久化的迁移状态（暂停/回切不会在重启后被偷偷重做）。
        for module in HYDRO_MODULES:
            with closing(self.connect()) as db:
                state = self._state_of(db, module)
            if state is None:
                self.migrate_module(module)

    def connect(self):
        return sqlite3.connect(self.path, timeout=10)

    # ── 迁移状态与原子切换 ─────────────────────────────────

    def _state_of(self, db, module):
        row = db.execute(
            "SELECT state FROM migration_state WHERE module=?", (module,)
        ).fetchone()
        return row[0] if row else None

    def migrate_module(self, module):
        """把指定模块的存量从模块 JSON 原子迁移为逐条 SQLite 记录。"""
        self._require_hydro(module)
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            rows = self._read_json(db, module)
            db.execute("DELETE FROM module_records WHERE module=?", (module,))
            db.executemany(
                "INSERT OR REPLACE INTO module_records (module, entry_id, payload) VALUES (?,?,?)",
                [
                    (module, int(row["id"]), json.dumps(row, ensure_ascii=False))
                    for row in rows
                ],
            )
            db.execute(
                "INSERT OR REPLACE INTO migration_state (module, state) VALUES (?,?)",
                (module, "sqlite"),
            )

    def pause_module(self, module):
        """暂停迁移：若正在由逐条记录服务，先把数据原子同步回模块 JSON。"""
        self._require_hydro(module)
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if self._state_of(db, module) == "sqlite":
                rows = self._read_records(db, module)
                db.execute(
                    "UPDATE modules SET records=? WHERE name=?",
                    (json.dumps(rows, ensure_ascii=False), module),
                )
            db.execute(
                "INSERT OR REPLACE INTO migration_state (module, state) VALUES (?,?)",
                (module, "paused"),
            )

    def resume_module(self, module):
        """恢复迁移：把模块 JSON 的最新内容原子迁移为逐条记录。"""
        self.migrate_module(module)

    def rollback_module(self, module):
        """回切：把逐条记录原子写回模块 JSON，之后由模块 JSON 继续服务。"""
        self._require_hydro(module)
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if self._state_of(db, module) == "sqlite":
                rows = self._read_records(db, module)
                db.execute(
                    "UPDATE modules SET records=? WHERE name=?",
                    (json.dumps(rows, ensure_ascii=False), module),
                )
            db.execute(
                "INSERT OR REPLACE INTO migration_state (module, state) VALUES (?,?)",
                (module, "json"),
            )

    @staticmethod
    def _require_hydro(module):
        if module not in HYDRO_MODULES:
            raise ValueError(f"模块 {module} 不在水文观测迁移范围")

    def migration_status(self) -> dict:
        with closing(self.connect()) as db:
            modules = []
            for module in HYDRO_MODULES:
                state = self._state_of(db, module) or "json"
                modules.append(
                    {
                        "module": module,
                        "state": state,
                        "storage": STORAGE_LABELS.get(state, state),
                        "records": len(self._read_rows(db, module)),
                    }
                )
        return {"modules": modules}

    # ── 存储读取（按迁移状态选择唯一数据源） ────────────────

    @staticmethod
    def _read_json(db, module):
        row = db.execute(
            "SELECT records FROM modules WHERE name=?", (module,)
        ).fetchone()
        return json.loads(row[0]) if row else []

    @staticmethod
    def _read_records(db, module):
        return [
            json.loads(payload)
            for (payload,) in db.execute(
                "SELECT payload FROM module_records WHERE module=? ORDER BY entry_id",
                (module,),
            )
        ]

    def _read_rows(self, db, module):
        if module in HYDRO_MODULES and self._state_of(db, module) == "sqlite":
            return self._read_records(db, module)
        return self._read_json(db, module)

    @staticmethod
    def _write_records(db, module, records):
        """逐条写回：更新/新增各自的行，只删除已消失的条目。"""
        existing = {
            row[0]
            for row in db.execute(
                "SELECT entry_id FROM module_records WHERE module=?", (module,)
            )
        }
        keep = {int(row["id"]) for row in records}
        for stale in existing - keep:
            db.execute(
                "DELETE FROM module_records WHERE module=? AND entry_id=?",
                (module, stale),
            )
        db.executemany(
            "INSERT OR REPLACE INTO module_records (module, entry_id, payload) VALUES (?,?,?)",
            [
                (module, int(row["id"]), json.dumps(row, ensure_ascii=False))
                for row in records
            ],
        )

    @contextmanager
    def edit(self, module):
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            per_record = module in HYDRO_MODULES and self._state_of(db, module) == "sqlite"
            records = self._read_rows(db, module)
            token = self.active.set((db, module, records))
            try:
                yield
                if per_record:
                    self._write_records(db, module, records)
                else:
                    db.execute(
                        "UPDATE modules SET records=? WHERE name=?",
                        (json.dumps(records, ensure_ascii=False), module),
                    )
            finally:
                self.active.reset(token)

    # ── 工作流表的读写（写操作并入当前事务） ────────────────

    def query(self, sql, params=()):
        active = self.active.get()
        if active:
            return active[0].execute(sql, params).fetchall()
        with closing(self.connect()) as db:
            return db.execute(sql, params).fetchall()

    def apply(self, sql, params=()):
        active = self.active.get()
        if active:
            cursor = active[0].execute(sql, params)
        else:
            with closing(self.connect()) as db, db:
                cursor = db.execute(sql, params)
        return cursor.lastrowid, cursor.rowcount

    # ── 通用读取 ─────────────────────────────────────────

    def module_names(self):
        return sorted(SEED_ROWS)

    def rows(self, module):
        active = self.active.get()
        if active:
            db, current, records = active
            return records if module == current else self._read_rows(db, module)
        with closing(self.connect()) as db:
            return self._read_rows(db, module)

    def find(self, module, entry_id):
        return next((row for row in self.rows(module) if row["id"] == entry_id), None)

    def overview(self):
        modules = []
        for key in self.module_names():
            rows = self.rows(key)
            modules.append(
                dict(
                    name=key,
                    created=len(rows),
                    pending=sum(bool(r.get("pending")) for r in rows),
                    abnormal=sum(bool(r.get("abnormal")) for r in rows),
                )
            )
        cards = [{"label": "业务模块", "value": len(modules)}]
        for field, label in [
            ("created", "记录总数"),
            ("pending", "待处理"),
            ("abnormal", "异常量"),
        ]:
            cards.append({"label": label, "value": sum(row[field] for row in modules)})
        return {"cards": cards, "modules": modules}


store = Store()
