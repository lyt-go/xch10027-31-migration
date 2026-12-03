"""海流测量领域服务：链接站点和海气观测，为模型模拟提供水动力输入。"""
from __future__ import annotations

from app.services.base import BaseModuleService
from app.services.cross_module import CrossModule
from app.store import store


class CurrentMeasureService(BaseModuleService):
    MODULE = "current_measure"
    ENTITY = "海流数据"
    OPERATION_TERM = "开始测量"
    ACTION_HOLD = None
    LIST_FIELDS = ["测量站点", "流速数据", "流向数据", "测量层次", "测量方法", "测量人", "测量时间", "备注说明"]
    REQUIRED_FIELDS = ["测量站点", "流速数据", "流向数据"]
    # 同一笔海流数据按站点+时间+流速+流向识别，断线重报只计一次。
    DEDUP_FIELDS = ["测量站点", "测量时间", "流速数据", "流向数据"]
    STATUS_ORDER = ["待测量", "已测量", "已校验", "数据异常"]
    ACTION_RULES = {"开始测量": "已测量", "提交数据": "已校验", "校验数据": "数据异常"}
    NEGATIVE_ACTIONS = []

    def list_entries(self, *, filters=None, keyword=None, status=None, page=1, size=20):
        items, total = super().list_entries(filters=filters, keyword=keyword, status=status, page=page, size=size)
        for item in items:
            site = item.get("测量站点", "")
            meteo = CrossModule.meteo_by_station(store, site)
            stations = [s for s in CrossModule.stations(store) if s.get("站点名称") == site]
            item["_link_meteo"] = len(meteo)
            item["_link_station"] = stations[0].get("status", "未知") if stations else "未登记"
        return items, total