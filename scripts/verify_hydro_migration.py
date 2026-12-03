#!/usr/bin/env python3
"""水文观测迁移与模型启跑工作流的端到端验证。

覆盖任务验收路径：
1. 海流测量/海气观测存量从模块 JSON 迁移为逐条 SQLite 记录，编号/测量时间/站点引用保留，旧链接可打开。
2. 模型模拟仍能从原站链路取得配对输入材料；旧工作台照常补报。
3. hy_27：0.4 候选受理、M-6 开始请求未取得运行资格；重报 0.4 去重；补报 0.8 后均值 0.6 的
   完整候选也通过配对核验，两份配对都在本次受理范围。
4. 模型员先尝试原签认 -> 窗口补报令本轮进入复确认 -> 补签后开跑，实际采用均值为 0.6；
   配对记录由哪次确认取得资格；同一申请不能开跑两次。
5. 迁移中止后重新打开工作台能从原上报接口追回没返回的记录。
6. 回切后两笔流速各计一次、旧记录链接可用；数据未齐全的站不能凑成完整配对。

用法：python3 scripts/verify_hydro_migration.py
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.parse
import urllib.request

BACKEND_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "backend")
UVICORN = os.path.join(BACKEND_DIR, ".venv", "bin", "uvicorn")
PORT = 8123
BASE = f"http://127.0.0.1:{PORT}"

checks = {"passed": 0, "failed": 0}


def check(label: str, condition: bool, detail: str = "") -> None:
    if condition:
        checks["passed"] += 1
        print(f"  PASS {label}")
    else:
        checks["failed"] += 1
        print(f"  FAIL {label}  {detail}")


def req(method: str, path: str, body: dict | None = None, params: dict | None = None):
    url = BASE + path
    if params:
        url += "?" + urllib.parse.urlencode(params)
    data = json.dumps(body).encode("utf-8") if body is not None else None
    request = urllib.request.Request(url, data=data, method=method)
    if data is not None:
        request.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            return response.status, json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as error:
        payload = error.read().decode("utf-8")
        try:
            return error.code, json.loads(payload)
        except json.JSONDecodeError:
            return error.code, {"raw": payload}


def wait_health() -> None:
    for _ in range(100):
        try:
            status, payload = req("GET", "/api/health")
            if status == 200 and payload.get("ok"):
                return
        except Exception:
            pass
        time.sleep(0.2)
    raise RuntimeError("后端服务未就绪")


def start_server(db_path: str) -> subprocess.Popen:
    env = dict(os.environ, WORKBENCH_DB=db_path)
    proc = subprocess.Popen(
        [UVICORN, "app.main:app", "--host", "127.0.0.1", "--port", str(PORT)],
        cwd=BACKEND_DIR, env=env,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    wait_health()
    return proc


def stop_server(proc: subprocess.Popen, hard: bool = False) -> None:
    if hard:
        proc.kill()  # 模拟迁移中止：直接杀掉进程
    else:
        proc.terminate()
    proc.wait(timeout=15)
    time.sleep(0.3)


def migration_state(module: str) -> str:
    _, payload = req("GET", "/api/admin/migration")
    return next(m["state"] for m in payload["modules"] if m["module"] == module)


def main() -> int:
    tmpdir = tempfile.mkdtemp(prefix="hydro-migration-")
    db_path = os.path.join(tmpdir, "workbench.sqlite3")
    proc = start_server(db_path)
    try:
        print("== 阶段0：迁移落库与存量保留 ==")
        check("current_measure 已迁移为逐条记录", migration_state("current_measure") == "sqlite")
        check("meteorological_obs 已迁移为逐条记录", migration_state("meteorological_obs") == "sqlite")

        status, page = req("GET", "/api/current_measure")
        check("海流存量总数保留（4条）", page["total"] == 4, f"total={page['total']}")
        status, entry = req("GET", "/api/current_measure/1")
        check(
            "旧链接打开原海流记录（编号/测量时间/站点引用保留）",
            status == 200
            and entry["测量时间"] == "2026-09-02"
            and entry["测量站点"] == "黄海监测站A1"
            and entry["流速数据"] == "0.35m/s",
            json.dumps(entry, ensure_ascii=False),
        )
        status, entry = req("GET", "/api/meteorological_obs/1")
        check(
            "旧链接打开原气象记录",
            status == 200 and entry["观测时间"] == "2026-09-01" and entry["观测站点"] == "黄海监测站A1",
        )
        status, chain = req("GET", "/api/analysis/chain/station-to-model", params={"station_name": "黄海监测站A1"})
        check(
            "模型模拟仍能从原站链路取得配对输入材料",
            status == 200 and chain["current_records"] == 1 and chain["meteo_records"] == 1
            and chain["avg_flow_speed"] == 0.35 and chain["hydro_status"] == "已覆盖",
            json.dumps(chain, ensure_ascii=False),
        )
        _, overview = req("GET", "/api/overview")
        cm = next(m for m in overview["modules"] if m["name"] == "current_measure")
        check("运营概览统计迁移后记录数", cm["created"] == 4, f"created={cm['created']}")

        print("== 阶段1：hy_27 的 0.4 候选受理，M-6 开始请求未获运行资格 ==")
        status, result = req("POST", "/api/station_register", {
            "values": {"站点编号": "hy_27", "站点名称": "hy_27", "所属海域": "试验海域",
                       "站点类型": "综合监测站", "建站日期": "2026-11-01", "登记人": "刘海流"}
        })
        check("登记站点 hy_27", result.get("ok") is True, result.get("message", ""))
        status, result = req("POST", "/api/meteorological_obs", {
            "values": {"观测站点": "hy_27", "风速读数": "5.0m/s", "风向数据": "北0°",
                       "气温读数": "18.0℃", "气压读数": "1010.0hPa", "相对湿度": "70%",
                       "观测时间": "2026-12-01", "备注说明": "窗口首报"}
        })
        meteo_id = result["entry"]["id"]
        check("旧工作台照常补报气象数据", result.get("ok") is True)
        status, result = req("POST", "/api/current_measure", {
            "values": {"测量站点": "hy_27", "流速数据": "0.4m/s", "流向数据": "东90°",
                       "测量层次": "表层", "测量方法": "ADCP锚系观测", "测量人": "刘海流",
                       "测量时间": "2026-12-01", "备注说明": "第一笔0.4上报"}
        })
        current_04 = result["entry"]["id"]
        check("旧工作台照常补报海流数据（0.4）", result.get("ok") is True)
        status, result = req("POST", "/api/model_simulation", {
            "values": {"模拟主题": "hy_27 环流模拟 M-6", "模型类型": "ROMS区域海洋模式",
                       "输入参数": "hy_27 风场+潮流", "操作人": "马模型", "模拟日期": "2026-12-01"}
        })
        sim_id = result["entry"]["id"]
        check("登记模拟记录 M-6", result.get("ok") is True)

        status, opened = req("POST", f"/api/model_simulation/{sim_id}/start-request")
        state = opened["state"]
        check("凭原开始请求打开 M-6", opened.get("ok") is True)
        check(
            "0.4 的候选已经受理",
            len(state["pairings"]) == 1 and state["pairings"][0]["status"] == "已受理"
            and state["pairings"][0]["mean_flow"] == 0.4 and state["pairings"][0]["complete"],
            json.dumps(state["pairings"], ensure_ascii=False),
        )
        check("M-6 的开始请求尚未取得运行资格", not state["qualified"] and not state["can_start"])
        status, action = req("POST", f"/api/model_simulation/{sim_id}/actions", {"action": "开始模拟"})
        check("未签认时开始模拟被拒绝", action.get("ok") is False, action.get("message", ""))

        print("== 阶段2：模型员原签认 ==")
        request_id = state["request"]["id"]
        status, signed = req("POST", f"/api/model_simulation/start-requests/{request_id}/sign",
                             {"modeler": "马模型"})
        check("原签认成功", signed.get("ok") is True, signed.get("message", ""))
        state = signed["state"]
        pairing_04 = state["pairings"][0]
        check(
            "配对输入材料记录由哪次确认取得资格",
            state["qualified"] and pairing_04["qualified_by"] == state["confirmations"][0]["id"],
            json.dumps(pairing_04, ensure_ascii=False),
        )

        print("== 阶段3：暂停迁移，重报 0.4 去重，同站补报 0.8 ==")
        req("POST", "/api/admin/migration/current_measure/pause")
        req("POST", "/api/admin/migration/meteorological_obs/pause")
        check("迁移已暂停", migration_state("current_measure") == "paused")

        status, result = req("POST", "/api/current_measure", {
            "values": {"测量站点": "hy_27", "流速数据": "0.4m/s", "流向数据": "东90°",
                       "测量层次": "表层", "测量方法": "ADCP锚系观测", "测量人": "刘海流",
                       "测量时间": "2026-12-01", "备注说明": "第一笔0.4上报重新送达"}
        })
        check(
            "断线重报同一笔海流数据被去重（同一编号）",
            result.get("ok") is True and result["entry"]["id"] == current_04,
            result.get("message", ""),
        )
        _, page = req("GET", "/api/current_measure", params={"测量站点": "hy_27"})
        check("查询只看到一次这笔业务输入", page["total"] == 1, f"total={page['total']}")
        _, chain = req("GET", "/api/analysis/chain/station-to-model", params={"station_name": "hy_27"})
        check("计算也只看到一次（均值仍为0.4）", chain["avg_flow_speed"] == 0.4
              and chain["current_records"] == 1, json.dumps(chain, ensure_ascii=False))

        status, result = req("POST", "/api/current_measure", {
            "values": {"测量站点": "hy_27", "流速数据": "0.8m/s", "流向数据": "东95°",
                       "测量层次": "表层", "测量方法": "ADCP锚系观测", "测量人": "王流速",
                       "测量时间": "2026-12-02", "备注说明": "同站补报0.8"}
        })
        current_08 = result["entry"]["id"]
        check("同站补报 0.8 登记成功", result.get("ok") is True)

        print("== 阶段4：凭原开始请求打开 M-6，两份配对均在受理范围 ==")
        status, opened = req("POST", f"/api/model_simulation/{sim_id}/start-request")
        state = opened["state"]
        check("续办仍是同一个尚未启跑的原请求", state["request"]["id"] == request_id
              and state["request"]["status"] != "已启跑")
        means = sorted(p["mean_flow"] for p in state["pairings"])
        check(
            "均值 0.6 的完整候选也通过配对核验，两份配对都在本次受理范围",
            len(state["pairings"]) == 2 and means == [0.4, 0.6]
            and all(p["status"] in ("已受理", "已签认") for p in state["pairings"]),
            json.dumps(state["pairings"], ensure_ascii=False),
        )
        check("窗口补报令本轮进入复确认", state["needs_reconfirm"] is True)

        print("== 阶段5：先尝试原签认 -> 需复确认 -> 补签 -> 开跑 ==")
        status, started = req("POST", f"/api/model_simulation/start-requests/{request_id}/start")
        check("原签认已失效，开跑被拒绝并要求复确认",
              started.get("ok") is False and "复确认" in started.get("message", ""),
              started.get("message", ""))
        status, resigned = req("POST", f"/api/model_simulation/start-requests/{request_id}/sign",
                               {"modeler": "马模型"})
        check("从原申请补签完整候选", resigned.get("ok") is True, resigned.get("message", ""))
        state = resigned["state"]
        check("补签后重新取得运行资格", state["qualified"] is True and not state["needs_reconfirm"])
        confirmation_2 = state["confirmations"][-1]["id"]
        check("补签是新一轮确认", state["confirmations"][-1]["round"] == 2)

        status, started = req("POST", f"/api/model_simulation/start-requests/{request_id}/start")
        check("补签后实际启跑", started.get("ok") is True, started.get("message", ""))
        adopted = started["state"]["adopted"]
        check(
            "实际采用条目与均值 0.6 核对（0.4 与 0.8 同站一次完整配对）",
            adopted is not None
            and adopted["海流条目"] == [current_04, current_08]
            and adopted["气象条目"] == [meteo_id]
            and adopted["平均流速"] == 0.6
            and adopted["资格确认"] == confirmation_2,
            json.dumps(adopted, ensure_ascii=False),
        )
        _, sim_entry = req("GET", f"/api/model_simulation/{sim_id}")
        check("模拟记录进入模拟中并携带采用配对",
              sim_entry["status"] == "模拟中" and sim_entry["采用配对"]["平均流速"] == 0.6)

        status, again = req("POST", f"/api/model_simulation/start-requests/{request_id}/start")
        check("同一申请不能开跑两次", again.get("ok") is False, again.get("message", ""))
        status, action = req("POST", f"/api/model_simulation/{sim_id}/actions", {"action": "开始模拟"})
        check("通用动作再次开始模拟同样被拒绝", action.get("ok") is False, action.get("message", ""))

        print("== 阶段6：迁移中止后重新打开工作台，从原上报接口追回记录 ==")
        req("POST", "/api/station_register", {
            "values": {"站点编号": "hy_99", "站点名称": "hy_99", "所属海域": "试验海域",
                       "站点类型": "浮标站", "建站日期": "2026-11-15", "登记人": "刘海流"}
        })
        lost_payload = {"测量站点": "hy_99", "流速数据": "0.55m/s", "流向数据": "西270°",
                        "测量层次": "表层", "测量方法": "ADCP走航", "测量人": "刘海流",
                        "测量时间": "2026-12-03", "备注说明": "没返回的这笔记录"}
        status, result = req("POST", "/api/current_measure", {"values": lost_payload})
        lost_id = result["entry"]["id"]
        stop_server(proc, hard=True)  # 模拟迁移中止：响应没返回就断线
        proc = start_server(db_path)  # 重新打开工作台
        check("迁移中止后状态保持一致（仍暂停）", migration_state("current_measure") == "paused")
        status, result = req("POST", "/api/current_measure", {"values": lost_payload})
        check(
            "从原上报接口追回没返回的这笔记录（同一编号，不重复）",
            result.get("ok") is True and result["entry"]["id"] == lost_id,
            result.get("message", ""),
        )
        _, page = req("GET", "/api/current_measure", params={"测量站点": "hy_99"})
        check("追回的记录只出现一次", page["total"] == 1, f"total={page['total']}")

        print("== 阶段7：回切后两笔流速各计一次，旧记录链接可用 ==")
        req("POST", "/api/admin/migration/current_measure/rollback")
        req("POST", "/api/admin/migration/meteorological_obs/rollback")
        check("已回切到模块JSON", migration_state("current_measure") == "json"
              and migration_state("meteorological_obs") == "json")
        _, page = req("GET", "/api/current_measure", params={"测量站点": "hy_27"})
        speeds = [row["流速数据"] for row in page["items"]]
        check("0.4 与 0.8 两笔流速各计一次",
              speeds.count("0.4m/s") == 1 and speeds.count("0.8m/s") == 1 and page["total"] == 2,
              json.dumps(speeds, ensure_ascii=False))
        _, chain = req("GET", "/api/analysis/chain/station-to-model", params={"station_name": "hy_27"})
        check("回切后计算仍各计一次（均值0.6）",
              chain["avg_flow_speed"] == 0.6 and chain["current_records"] == 2,
              json.dumps(chain, ensure_ascii=False))
        status, entry = req("GET", f"/api/current_measure/{current_04}")
        check("旧记录链接打开 0.4 记录", status == 200 and entry["流速数据"] == "0.4m/s"
              and entry["测量时间"] == "2026-12-01")
        status, entry = req("GET", f"/api/current_measure/{current_08}")
        check("旧记录链接打开 0.8 记录", status == 200 and entry["流速数据"] == "0.8m/s")
        status, entry = req("GET", "/api/current_measure/1")
        check("迁移前的旧链接依然打开原记录", status == 200 and entry["测量站点"] == "黄海监测站A1"
              and entry["测量时间"] == "2026-09-02")
        status, result = req("POST", "/api/current_measure", {
            "values": {"测量站点": "hy_27", "流速数据": "0.7m/s", "流向数据": "东100°",
                       "测量层次": "表层", "测量方法": "ADCP锚系观测", "测量人": "王流速",
                       "测量时间": "2026-12-03", "备注说明": "回切后补报"}
        })
        check("回切后旧工作台照常补报", result.get("ok") is True)

        print("== 阶段7b：恢复迁移后逐条记录可逐条更新 ==")
        req("POST", "/api/admin/migration/current_measure/resume")
        check("恢复迁移回到逐条记录", migration_state("current_measure") == "sqlite")
        _, page = req("GET", "/api/current_measure", params={"测量站点": "hy_27"})
        check("恢复后记录不丢不重（hy_27 共3条）", page["total"] == 3, f"total={page['total']}")
        status, action = req("POST", f"/api/current_measure/{current_04}/actions", {"action": "提交数据"})
        check("逐条记录可逐条更新（提交数据->已校验）",
              action.get("ok") is True and action["entry"]["status"] == "已校验",
              action.get("message", ""))
        _, entry = req("GET", f"/api/current_measure/{current_04}")
        check("更新按条目生效且其他字段不变",
              entry["status"] == "已校验" and entry["流速数据"] == "0.4m/s"
              and entry["测量时间"] == "2026-12-01")
        _, entry1 = req("GET", "/api/current_measure/1")
        check("逐条更新不影响其他条目", entry1["status"] == "已校验" and entry1["流速数据"] == "0.35m/s")
        status, result = req("POST", "/api/meteorological_obs", {
            "values": {"观测站点": "hy_27", "风速读数": "5.0m/s", "风向数据": "北0°",
                       "气温读数": "18.0℃", "气压读数": "1010.0hPa", "相对湿度": "70%",
                       "观测时间": "2026-12-01", "备注说明": "气象重报"}
        })
        check("气象数据重报同样去重（同一编号）",
              result.get("ok") is True and result["entry"]["id"] == meteo_id)
        _, page = req("GET", "/api/meteorological_obs", params={"观测站点": "hy_27"})
        check("气象记录只计一次", page["total"] == 1, f"total={page['total']}")
        req("POST", "/api/admin/migration/current_measure/rollback")
        check("再次回切保持一致", migration_state("current_measure") == "json")

        print("== 阶段8：数据未齐全不能凑成完整配对 ==")
        req("POST", "/api/station_register", {
            "values": {"站点编号": "hy_31", "站点名称": "hy_31", "所属海域": "试验海域",
                       "站点类型": "浮标站", "建站日期": "2026-11-20", "登记人": "刘海流"}
        })
        req("POST", "/api/current_measure", {
            "values": {"测量站点": "hy_31", "流速数据": "0.9m/s", "流向数据": "南180°",
                       "测量层次": "表层", "测量方法": "ADCP走航", "测量人": "刘海流",
                       "测量时间": "2026-12-03", "备注说明": "只有海流没有气象"}
        })
        status, result = req("POST", "/api/model_simulation", {
            "values": {"模拟主题": "hy_31 潮流模拟", "模型类型": "FVCOM非结构化网格",
                       "输入参数": "hy_31 潮流", "操作人": "薛数值", "模拟日期": "2026-12-03"}
        })
        sim_31 = result["entry"]["id"]
        status, opened = req("POST", f"/api/model_simulation/{sim_31}/start-request")
        state = opened["state"]
        check("只有海流一侧时候选待补全（不算完整配对）",
              len(state["pairings"]) == 1 and not state["pairings"][0]["complete"]
              and state["pairings"][0]["status"] == "待补全",
              json.dumps(state["pairings"], ensure_ascii=False))
        rid_31 = state["request"]["id"]
        status, signed = req("POST", f"/api/model_simulation/start-requests/{rid_31}/sign")
        check("数据未齐全不能签认", signed.get("ok") is False, signed.get("message", ""))
        status, started = req("POST", f"/api/model_simulation/start-requests/{rid_31}/start")
        check("数据未齐全不能启跑", started.get("ok") is False, started.get("message", ""))

        print("== 阶段9：其余接口回归 ==")
        status, result = req("POST", "/api/current_measure", {"values": {"测量站点": "hy_27"}})
        check("缺必填字段仍被校验拦截", result.get("ok") is False and "流向数据" in result.get("message", ""))
        export_status, export_text = 0, ""
        try:
            with urllib.request.urlopen(BASE + "/api/current_measure/export", timeout=15) as response:
                export_status, export_text = response.status, response.read().decode("utf-8-sig")
        except Exception as error:
            export_text = str(error)
        check("导出接口正常且包含 hy_27 记录",
              export_status == 200 and "hy_27" in export_text and "0.4m/s" in export_text)
        _, overview = req("GET", "/api/overview")
        cm = next(m for m in overview["modules"] if m["name"] == "current_measure")
        check("概览记录数与逐条/JSON切换一致（9条）", cm["created"] == 9, f"created={cm['created']}")
        status, entry = req("GET", "/api/water_quality/1")
        check("未迁移模块不受影响", status == 200 and entry["监测站点"] == "黄海监测站A1")
    finally:
        if proc.poll() is None:
            stop_server(proc)

    print(f"\n结果：{checks['passed']} 通过，{checks['failed']} 失败")
    return 1 if checks["failed"] else 0


if __name__ == "__main__":
    sys.exit(main())
