"""海气观测领域服务：链接海流测量和模型模拟，提供气象驱动数据。"""
from __future__ import annotations

from app.services.base import BaseModuleService
from app.services.cross_module import CrossModule
from app.store import store


class MeteorologicalObsService(BaseModuleService):
    MODULE = "meteorological_obs"
    ENTITY = "气象数据"
    OPERATION_TERM = "记录数据"
    ACTION_HOLD = None
    LIST_FIELDS = ["观测站点", "风速读数", "风向数据", "气温读数", "气压读数", "相对湿度", "观测时间", "备注说明"]
    REQUIRED_FIELDS = ["观测站点", "风速读数", "风向数据"]
    # 同一笔气象数据按站点+时间+风速+风向识别，断线重报只计一次。
    DEDUP_FIELDS = ["观测站点", "观测时间", "风速读数", "风向数据"]
    STATUS_ORDER = ["待观测", "已记录", "已同步", "恶劣海况"]
    ACTION_RULES = {"记录数据": "已记录", "同步上传": "已同步", "标记恶劣": "恶劣海况"}
    NEGATIVE_ACTIONS = []

    def list_entries(self, *, filters=None, keyword=None, status=None, page=1, size=20):
        items, total = super().list_entries(filters=filters, keyword=keyword, status=status, page=page, size=size)
        for item in items:
            site = item.get("观测站点", "")
            models = CrossModule.models_linked_to_station(store, site)
            current = CrossModule.current_by_station(store, site)
            item["_link_model"] = len(models)
            item["_link_current"] = len(current)
        return items, total