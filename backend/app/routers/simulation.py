"""模型模拟启跑工作流API：开始请求的续办、配对候选受理、签认/复确认与开跑。"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from app.services import service_for

router = APIRouter(prefix="/api/model_simulation", tags=["模型模拟启跑"])


class SignPayload(BaseModel):
    modeler: str | None = None


def _service():
    service = service_for("model_simulation")
    if service is None:
        raise HTTPException(status_code=404, detail="模型模拟服务不可用")
    return service


@router.post("/{entry_id}/start-request")
def open_start_request(entry_id: int) -> dict:
    """凭原开始请求打开（续办）：建立或取回申请，并把当前完整候选纳入受理范围。"""
    state, message = _service().open_start_request(entry_id)
    if state is None:
        raise HTTPException(status_code=404, detail=message)
    return {"ok": True, "message": message, "state": state}


@router.get("/{entry_id}/start-request")
def view_start_request(entry_id: int) -> dict:
    """查看模拟记录的开始请求状态。"""
    state = _service().start_request_state(entry_id)
    if state is None:
        raise HTTPException(status_code=404, detail="该模拟记录尚未建立开始请求")
    return {"ok": True, "message": "开始请求状态", "state": state}


@router.post("/start-requests/{request_id}/sign")
def sign_start_request(request_id: int, payload: SignPayload | None = None) -> dict:
    """签认完整候选；窗口补报令本轮进入复确认时，在此补签。"""
    modeler = payload.modeler if payload else None
    state, message = _service().sign_start_request(request_id, modeler)
    return {"ok": state is not None, "message": message, "state": state}


@router.post("/start-requests/{request_id}/start")
def start_start_request(request_id: int) -> dict:
    """实际启跑：须持有仍有效的签认；同一申请不能开跑两次。"""
    state, message = _service().start_by_request(request_id)
    return {"ok": state is not None, "message": message, "state": state}


@router.get("/start-requests/{request_id}")
def view_request(request_id: int) -> dict:
    """按申请编号查看开始请求状态。"""
    state = _service().request_state(request_id)
    if state is None:
        raise HTTPException(status_code=404, detail=f"开始请求 {request_id} 不存在或已归档")
    return {"ok": True, "message": "开始请求状态", "state": state}
