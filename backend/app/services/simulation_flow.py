"""模型模拟启跑工作流：开始请求、配对候选受理、签认/复确认与开跑资格。

业务规则：
- 一个模拟记录对应一个开始请求（原申请），模型员凭原申请续办，同一申请不能开跑两次。
- 配对候选取自原站链路的气象+海流数据；两侧都齐全才算完整候选，才会被受理。
- 配对输入材料记录由哪次确认取得资格（qualified_by = 确认编号）。
- 窗口内有同站补报到达时，本轮进入复确认：须从原申请重新签认完整候选后再实际启跑。
"""
from __future__ import annotations

from datetime import datetime
import json
from typing import Any

from app.services.cross_module import CrossModule

REQUEST_COLS = ("id", "simulation_id", "station", "status", "created_at", "started_at")
PAIRING_COLS = (
    "id", "request_id", "station", "meteo_ids", "current_ids",
    "mean_flow", "complete", "status", "qualified_by", "signature", "created_at",
)
CONFIRMATION_COLS = ("id", "request_id", "pairing_id", "round", "modeler", "created_at")


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


# ── 站点与候选配对 ─────────────────────────────────────────


def station_for_simulation(store, entry: dict) -> str | None:
    """按既有链路约定（站点名称/编号出现在模拟主题等文本中）定位模拟关联的站点。"""
    text = " ".join(
        str(entry.get(field) or "") for field in ("模拟主题", "输入参数", "备注说明")
    )
    stations = CrossModule.stations(store)
    for row in stations:
        name = row.get("站点名称", "")
        if name and name in text:
            return name
    for row in stations:
        code = row.get("站点编号", "")
        if code and code in text:
            return row.get("站点名称", "")
    return None


def _flow_value(row: dict) -> float | None:
    try:
        return float(str(row.get("流速数据", "0")).replace("m/s", "").strip())
    except (ValueError, TypeError):
        return None


def candidate_for_station(store, station: str) -> dict[str, Any]:
    """从原站链路取得配对输入材料：同站的气象条目与海流条目。"""
    meteo = CrossModule.meteo_by_station(store, station)
    current = CrossModule.current_by_station(store, station)
    flows = [value for value in (_flow_value(row) for row in current) if value is not None]
    mean_flow = round(sum(flows) / len(flows), 2) if flows else 0.0
    return {
        "station": station,
        "meteo_ids": sorted(int(row["id"]) for row in meteo),
        "current_ids": sorted(int(row["id"]) for row in current),
        "mean_flow": mean_flow,
        "complete": bool(meteo) and bool(current),
    }


def _signature(candidate: dict[str, Any]) -> str:
    return json.dumps([candidate["meteo_ids"], candidate["current_ids"]], ensure_ascii=False)


# ── 行记录读取 ─────────────────────────────────────────────


def _request_dict(row) -> dict:
    return dict(zip(REQUEST_COLS, row))


def _pairing_dict(row) -> dict:
    data = dict(zip(PAIRING_COLS, row))
    data["meteo_ids"] = json.loads(data["meteo_ids"])
    data["current_ids"] = json.loads(data["current_ids"])
    data["complete"] = bool(data["complete"])
    return data


def _confirmation_dict(row) -> dict:
    return dict(zip(CONFIRMATION_COLS, row))


def request_by_id(store, request_id: int) -> dict | None:
    rows = store.query(
        f"SELECT {', '.join(REQUEST_COLS)} FROM sim_start_requests WHERE id=?",
        (request_id,),
    )
    return _request_dict(rows[0]) if rows else None


def request_for_simulation(store, simulation_id: int) -> dict | None:
    rows = store.query(
        f"SELECT {', '.join(REQUEST_COLS)} FROM sim_start_requests WHERE simulation_id=?",
        (simulation_id,),
    )
    return _request_dict(rows[0]) if rows else None


def pairings_for_request(store, request_id: int) -> list[dict]:
    rows = store.query(
        f"SELECT {', '.join(PAIRING_COLS)} FROM sim_pairings WHERE request_id=? ORDER BY id",
        (request_id,),
    )
    return [_pairing_dict(row) for row in rows]


def confirmations_for_request(store, request_id: int) -> list[dict]:
    rows = store.query(
        f"SELECT {', '.join(CONFIRMATION_COLS)} FROM sim_confirmations WHERE request_id=? ORDER BY id",
        (request_id,),
    )
    return [_confirmation_dict(row) for row in rows]


# ── 受理与状态推导 ─────────────────────────────────────────


def accept_candidate(store, request_id: int, station: str) -> tuple[dict, bool]:
    """把当前候选纳入本次受理范围；内容不变（如重送去重后）则不重复受理。"""
    candidate = candidate_for_station(store, station)
    signature = _signature(candidate)
    for pairing in pairings_for_request(store, request_id):
        if pairing["signature"] == signature:
            return pairing, False
    status = "已受理" if candidate["complete"] else "待补全"
    pairing_id, _ = store.apply(
        """INSERT INTO sim_pairings
           (request_id, station, meteo_ids, current_ids, mean_flow, complete,
            status, qualified_by, signature, created_at)
           VALUES (?,?,?,?,?,?,?,?,?,?)""",
        (
            request_id, station,
            json.dumps(candidate["meteo_ids"], ensure_ascii=False),
            json.dumps(candidate["current_ids"], ensure_ascii=False),
            candidate["mean_flow"], 1 if candidate["complete"] else 0,
            status, None, signature, _now(),
        ),
    )
    candidate.update(
        id=pairing_id, request_id=request_id, status=status,
        qualified_by=None, signature=signature, created_at=_now(),
    )
    return candidate, True


def open_request(store, simulation_id: int) -> tuple[int | None, str]:
    """凭原开始请求打开：没有就建立，有就续办；并把当前完整候选纳入受理范围。"""
    entry = store.find("model_simulation", simulation_id)
    if entry is None:
        return None, f"模拟记录 {simulation_id} 不存在或已归档"
    station = station_for_simulation(store, entry)
    if not station:
        return None, "模拟记录未关联监测站点，无法建立开始请求"
    request = request_for_simulation(store, simulation_id)
    if request is None:
        request_id, _ = store.apply(
            "INSERT INTO sim_start_requests (simulation_id, station, status, created_at) VALUES (?,?,?,?)",
            (simulation_id, station, "待签认", _now()),
        )
    else:
        request_id = request["id"]
    accept_candidate(store, request_id, station)
    return request_id, ""


def state(store, request_id: int) -> dict | None:
    request = request_by_id(store, request_id)
    if request is None:
        return None
    pairings = pairings_for_request(store, request_id)
    confirmations = confirmations_for_request(store, request_id)
    complete = [pairing for pairing in pairings if pairing["complete"]]
    latest_complete = complete[-1] if complete else None
    latest_confirmation = confirmations[-1] if confirmations else None
    started = request["status"] == "已启跑"
    qualified = bool(
        latest_confirmation and latest_complete
        and latest_confirmation["pairing_id"] == latest_complete["id"]
        and not started
    )
    needs_reconfirm = bool(
        latest_confirmation and latest_complete
        and latest_confirmation["pairing_id"] != latest_complete["id"]
        and not started
    )
    adopted = None
    if started:
        adopted_pairing = next(
            (pairing for pairing in pairings if pairing["status"] == "已采用"),
            latest_complete,
        )
        if adopted_pairing:
            adopted = {
                "配对编号": adopted_pairing["id"],
                "站点": adopted_pairing["station"],
                "海流条目": adopted_pairing["current_ids"],
                "气象条目": adopted_pairing["meteo_ids"],
                "平均流速": adopted_pairing["mean_flow"],
                "资格确认": adopted_pairing["qualified_by"],
            }
    return {
        "request": request,
        "pairings": pairings,
        "confirmations": confirmations,
        "latest_pairing": latest_complete,
        "qualified": qualified,
        "needs_reconfirm": needs_reconfirm,
        "can_start": qualified,
        "adopted": adopted,
    }


# ── 签认与开跑 ─────────────────────────────────────────────


def sign(store, request_id: int, modeler: str | None = None) -> tuple[int | None, str]:
    """签认当前完整候选；窗口补报令本轮进入复确认时，这就是补签。"""
    request = request_by_id(store, request_id)
    if request is None:
        return None, f"开始请求 {request_id} 不存在或已归档"
    if request["status"] == "已启跑":
        return None, "同一申请不能开跑两次：该申请已启跑，无需再签认"
    accept_candidate(store, request_id, request["station"])
    current = state(store, request_id)
    latest = current["latest_pairing"]
    if latest is None:
        return None, "气象、海流数据尚未齐全，没有可签认的完整候选配对"
    round_no = len(current["confirmations"]) + 1
    confirmation_id, _ = store.apply(
        "INSERT INTO sim_confirmations (request_id, pairing_id, round, modeler, created_at) VALUES (?,?,?,?,?)",
        (request_id, latest["id"], round_no, modeler or "", _now()),
    )
    store.apply(
        "UPDATE sim_pairings SET status=?, qualified_by=? WHERE id=?",
        ("已签认", confirmation_id, latest["id"]),
    )
    store.apply(
        "UPDATE sim_start_requests SET status=? WHERE id=?",
        ("已签认", request_id),
    )
    return confirmation_id, ""


def start(store, request_id: int) -> tuple[dict | None, str]:
    """实际启跑：须持有仍有效的签认；同一申请不能开跑两次。"""
    request = request_by_id(store, request_id)
    if request is None:
        return None, f"开始请求 {request_id} 不存在或已归档"
    if request["status"] == "已启跑":
        return None, "同一申请不能开跑两次：该申请已启跑"
    accept_candidate(store, request_id, request["station"])
    current = state(store, request_id)
    if not current["confirmations"]:
        return None, "开始请求尚未取得运行资格：请先签认完整候选配对"
    if current["needs_reconfirm"]:
        return None, "窗口内有同站补报到达，本轮需复确认：请从原申请重新签认完整候选后再启跑"
    if not current["qualified"]:
        return None, "开始请求尚未取得运行资格：请先签认完整候选配对"
    entry = store.find("model_simulation", request["simulation_id"])
    if entry is None:
        return None, f"模拟记录 {request['simulation_id']} 不存在或已归档"
    if entry.get("status") != "待模拟":
        return None, f"模拟记录当前状态为{entry.get('status')}，同一申请不能开跑两次"
    pairing = current["latest_pairing"]
    confirmation = current["confirmations"][-1]
    entry["status"] = "模拟中"
    entry["pending"] = True
    entry["abnormal"] = False
    entry["采用配对"] = {
        "配对编号": pairing["id"],
        "站点": pairing["station"],
        "海流条目": pairing["current_ids"],
        "气象条目": pairing["meteo_ids"],
        "平均流速": pairing["mean_flow"],
        "资格确认": confirmation["id"],
        "签认轮次": confirmation["round"],
    }
    store.apply("UPDATE sim_pairings SET status=? WHERE id=?", ("已采用", pairing["id"]))
    store.apply(
        "UPDATE sim_start_requests SET status=?, started_at=? WHERE id=?",
        ("已启跑", _now(), request_id),
    )
    return entry, (
        f"模拟记录已开始模拟：采用配对 #{pairing['id']}（平均流速 {pairing['mean_flow']}m/s，"
        f"资格来自确认 #{confirmation['id']}）"
    )
