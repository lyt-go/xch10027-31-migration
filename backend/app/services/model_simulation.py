"""模型模拟领域服务：整合海流和海气数据，运行海洋数值模型并输出模拟结果。"""
from __future__ import annotations

from app.services.base import BaseModuleService
from app.services.cross_module import CrossModule
from app.services import simulation_flow
from app.store import store


class ModelSimulationService(BaseModuleService):
    MODULE = "model_simulation"
    ENTITY = "模拟记录"
    OPERATION_TERM = "开始模拟"
    ACTION_HOLD = None
    LIST_FIELDS = ["模拟主题", "模型类型", "输入参数", "模拟结果", "验证状态", "操作人", "模拟日期", "备注说明"]
    REQUIRED_FIELDS = ["模拟主题", "模型类型", "输入参数"]
    STATUS_ORDER = ["待模拟", "模拟中", "已提交", "已验证"]
    ACTION_RULES = {"开始模拟": "模拟中", "提交结果": "已提交", "验证结果": "已验证"}
    NEGATIVE_ACTIONS = []

    def list_entries(self, *, filters=None, keyword=None, status=None, page=1, size=20):
        items, total = super().list_entries(filters=filters, keyword=keyword, status=status, page=page, size=size)
        for item in items:
            theme = item.get("模拟主题", "")
            stations = CrossModule.stations(store)
            linked = [s.get("站点名称") for s in stations if theme in s.get("站点名称", "")]
            meteo_count = sum(len(CrossModule.meteo_by_station(store, s.get("站点名称", "")))
                              for s in stations if theme in s.get("站点名称", ""))
            item["_linked_stations"] = len(linked)
            item["_meteo_data"] = meteo_count
        return items, total

    def cross_module_snapshot(self) -> dict:
        rows = store.rows(self.MODULE)
        verified = len([r for r in rows if r.get("status") == "已验证"])
        return {"model_count": len(rows), "verified": verified}

    # ── 启跑工作流：开始请求续办、签认/复确认、开跑 ──────────

    def _run_action(self, entry_id: int, action: str):
        if action == "开始模拟":
            return self._begin_simulation(entry_id)
        if action == "签认候选":
            return self._sign_candidate(entry_id)
        return super()._run_action(entry_id, action)

    def _begin_simulation(self, entry_id: int):
        """开始模拟：凭原开始请求取得运行资格后才实际启跑，同一申请不能开跑两次。"""
        request_id, error = simulation_flow.open_request(store, entry_id)
        if error:
            return None, error
        entry, message = simulation_flow.start(store, request_id)
        return entry, message

    def _sign_candidate(self, entry_id: int):
        """签认完整候选：从原申请签认；窗口补报后需复确认时即为补签。"""
        request_id, error = simulation_flow.open_request(store, entry_id)
        if error:
            return None, error
        confirmation_id, error = simulation_flow.sign(store, request_id)
        if error:
            return None, error
        entry = store.find(self.MODULE, entry_id)
        return entry, f"完整候选配对已签认（确认 #{confirmation_id}），开始请求取得运行资格"

    def open_start_request(self, entry_id: int) -> tuple[dict | None, str]:
        """凭原开始请求打开（续办）：返回申请与配对受理状态。"""
        with store.edit(self.MODULE):
            request_id, error = simulation_flow.open_request(store, entry_id)
            if error:
                return None, error
            return simulation_flow.state(store, request_id), "已打开原开始请求"

    def start_request_state(self, entry_id: int) -> dict | None:
        request = simulation_flow.request_for_simulation(store, entry_id)
        if request is None:
            return None
        return simulation_flow.state(store, request["id"])

    def request_state(self, request_id: int) -> dict | None:
        return simulation_flow.state(store, request_id)

    def sign_start_request(self, request_id: int, modeler: str | None = None) -> tuple[dict | None, str]:
        with store.edit(self.MODULE):
            confirmation_id, error = simulation_flow.sign(store, request_id, modeler)
            if error:
                return None, error
            return (
                simulation_flow.state(store, request_id),
                f"完整候选配对已签认（确认 #{confirmation_id}），开始请求取得运行资格",
            )

    def start_by_request(self, request_id: int) -> tuple[dict | None, str]:
        with store.edit(self.MODULE):
            entry, message = simulation_flow.start(store, request_id)
            if entry is None:
                return None, message
            return simulation_flow.state(store, request_id), message
