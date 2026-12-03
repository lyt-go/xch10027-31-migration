"""迁移控制API：水文观测模块在模块JSON与逐条SQLite记录之间暂停、恢复与回切。"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException

from app.store import HYDRO_MODULES, store

router = APIRouter(prefix="/api/admin/migration", tags=["迁移控制"])


def _require_hydro(module: str) -> None:
    if module not in HYDRO_MODULES:
        raise HTTPException(status_code=404, detail=f"模块 {module} 不在水文观测迁移范围")


@router.get("")
def migration_status() -> dict:
    """查看水文观测模块的迁移状态与记录数。"""
    return store.migration_status()


@router.post("/{module}/pause")
def pause_migration(module: str) -> dict:
    """暂停迁移：数据原子同步回模块 JSON，由模块 JSON 继续服务。"""
    _require_hydro(module)
    store.pause_module(module)
    return {"ok": True, "message": f"{module} 迁移已暂停", **store.migration_status()}


@router.post("/{module}/resume")
def resume_migration(module: str) -> dict:
    """恢复迁移：把模块 JSON 的最新内容原子迁移为逐条记录。"""
    _require_hydro(module)
    store.resume_module(module)
    return {"ok": True, "message": f"{module} 迁移已恢复", **store.migration_status()}


@router.post("/{module}/rollback")
def rollback_migration(module: str) -> dict:
    """回切：逐条记录原子写回模块 JSON，之后由模块 JSON 继续服务。"""
    _require_hydro(module)
    store.rollback_module(module)
    return {"ok": True, "message": f"{module} 已回切到模块JSON", **store.migration_status()}
