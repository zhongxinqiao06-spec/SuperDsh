"""从隔离浏览器的 Three.js 场景采样生成有界诊断，不修改作品和用户的建模决定。"""

import json
import math
import re
from pathlib import Path
from typing import Any

import numpy as np

from toolkits.studio_chat.program_contacts import inspect_connections
from toolkits.studio_chat.world_evidence_geometry import surface_separation

_ASSETS = Path(__file__).with_name("assets")
SCRIPT = "\n".join(
    (_ASSETS / name).read_text("utf8") for name in ("program-sight.js", "program-geometry.js")
)
_LABEL = re.compile(r"[\w .-]{0,42}")
_ROLES = {"primary", "solid", "terrain", "effect", "free", "anchor"}
_COUNTERS = ("scenes", "meshes", "vertices", "instances", "skipped", "unsupported")
_LIGHT_FIELDS = {
    "lightIntensity",
    "lightColor",
    "lightGroundColor",
    "lightMatrixWorld",
    "lightTarget",
}
_ATTRIBUTES = {
    *_LIGHT_FIELDS,
    "position",
    "uv",
    "normal",
    "color",
    "instanceColor",
    "index",
    "worldPosition",
    "positionLayout",
    "indexLayout",
    "matrixWorld",
    "instanceCount",
    "instanceMatrix",
}
Row = dict[str, Any]


def _int(value: object) -> int:
    if type(value) is not int or value < 0 or value > 2**53 - 1:
        raise ValueError("invalid geometry number")
    return value


def _coords(values: object, n: int) -> list[float]:
    if (
        not isinstance(values, list)
        or len(values) != n
        or not all(type(v) in (int, float) and -1e30 < v < 1e30 for v in values)
    ):
        raise ValueError("invalid geometry coordinates")
    return values


def _identity(data: Row, offset: int) -> Row:
    row: Row = {k: _int(data[k]) for k in ("id", "parent", "group")}
    for k in ("kind", "name", "groupName"):
        if not isinstance(data[k], str) or not _LABEL.fullmatch(data[k]):
            raise ValueError("invalid geometry label")
        row[k] = data[k]
    # 只提取用户脚本行号。跳过封装层、引擎栈帧和本机路径。
    lines = [_int(i) - offset for i in [data["line"], *data["calls"][:2]]]
    lines = [i for i in lines if i > 0]
    row["line"] = lines[0] if lines else 0
    if len(lines) > 1:
        row["callerLine"] = lines[1]
    return row


def _node(data: Row, offset: int, *, invalid: bool) -> Row:
    row = _identity(data, offset)
    if invalid:
        if data["attribute"] not in _ATTRIBUTES:
            raise ValueError("invalid geometry attribute")
        return dict(row, attribute=data["attribute"], index=_int(data["index"]))
    if data["role"] not in _ROLES:
        raise ValueError("invalid geometry role")
    return dict(
        row,
        count=_int(data["count"]),
        role=data["role"],
        attachTo=None if data["attachTo"] is None else _int(data["attachTo"]),
        lo=_coords(data["lo"], 3),
        hi=_coords(data["hi"], 3),
        axes=_coords(data["axes"], 12),
    )


def _example(row: Row) -> Row:
    summary = {k: v for k, v in row.items() if k not in {"axes", "lo", "hi"} and v is not None}
    for key in ("lo", "hi"):
        summary[key] = [float(f"{v:.6g}") for v in row[key]]
    return summary


def _surfaces(raw: list[Row], nodes: list[Row], frame: int) -> list[Row]:
    """紧凑装配中整体投影重叠时，按完整面簇再次核实。包含关系仍交由模型判断。"""
    if not isinstance(raw, list) or len(raw) > 12:
        raise ValueError("invalid surface samples")
    if len(raw) < 2:
        return []
    index = {}
    faces: list[np.ndarray] = []
    remaining = 1800 * 9
    for item in raw:
        key = _int(item["id"])
        n = len(item["points"])
        if not 0 < n <= remaining or n % 9 or key in index:
            raise ValueError("invalid geometry faces")
        remaining -= n
        index[key] = len(faces)
        faces.append(np.asarray(_coords(item["points"], n), dtype=float).reshape(-1, 3, 3))
    lower = surface_separation(faces)
    notes = []
    for row in nodes:
        a, b = row["id"], row["attachTo"]
        if a not in index or b not in index or a == b:
            continue
        i, j = index[a], index[b]
        tol = max(1e-10, 2e-6 * max(np.abs(faces[i]).max(), np.abs(faces[j]).max()))
        gap = float(lower[i, j] - tol)
        if gap > 0:
            notes.append(
                {
                    "id": a,
                    "other": b,
                    "frame": frame,
                    "gap": float(f"{gap:.6g}"),
                    "name": row["name"],
                    "line": row["line"],
                }
            )
    return notes[:4]


def _sight(raw: Row | None, lookup: dict[int, Row], frame: int) -> list[Row]:
    """保留中心视线实测命中及覆盖最广的物体。射线只反映局部几何，不能推定设计意图。"""
    if raw is None:
        return []
    if not isinstance(raw, dict) or not isinstance(raw.get("nearest"), list):
        raise ValueError("invalid camera evidence")
    rays = _int(raw["rays"])
    hits = _int(raw["hits"])
    if not 0 < rays <= 25 or hits > rays or len(raw["nearest"]) > 3:
        raise ValueError("invalid ray count")
    center = None if raw["center"] is None else _int(raw["center"])
    rows = []
    pending = hits
    for item in raw["nearest"]:
        node = lookup[_int(item["id"])]
        count = _int(item["count"])
        distance = _coords([item["distance"]], 1)[0]
        if distance < 0 or not 0 < count <= pending:
            raise ValueError("invalid ray distance or count")
        pending -= count
        rows.append(
            {
                **{k: node[k] for k in ("id", "name", "line", "callerLine") if k in node},
                "frame": frame,
                "rays": rays,
                "count": count,
                "center": node["id"] == center,
                "distance": float(f"{distance:.6g}"),
                "limited": bool(raw["limited"]),
            }
        )
    rows.sort(key=lambda item: (not item["center"], -item["count"]))
    return rows[:2]


def _environment(raw: object, frame: int) -> list[Row]:
    """仅接收各档计数与三角面估算，信息来自作品内的标签，不作为通过条件。"""
    if raw is None:
        return []
    if not isinstance(raw, dict):
        raise ValueError("invalid environment metrics")
    row: Row = {"frame": frame, "faces": _int(raw["faces"])}
    for kind in ("tree", "rock", "terrain"):
        counts = raw[kind]
        if not isinstance(counts, list) or len(counts) != 3:
            raise ValueError("invalid LOD bucket")
        row[kind] = [_int(v) for v in counts]
    return [row] if row["faces"] else []


def collect_geometry(raw: str, offset: int, frame: int) -> Row:
    """不信任页面对象。只接受限长白名单数据，接触关系在 Python 侧根据实测投影独立推导。"""
    if not isinstance(raw, str) or len(raw) > 1500000:
        raise ValueError("invalid geometry payload")
    data = json.loads(raw)
    if (
        not isinstance(data, dict)
        or not isinstance(data.get("nodes"), list)
        or not isinstance(data.get("invalid"), list)
    ):
        raise ValueError("invalid geometry result")
    if len(data["nodes"]) > 1024 or len(data["invalid"]) > 8:
        raise ValueError("geometry limit")
    report: Row = {k: _int(data.get(k)) for k in _COUNTERS}
    report["environment"] = _environment(data.get("environment"), frame)
    report["detail"] = [
        dict(_identity(v, offset), faces=_int(v["faces"]), copies=_int(v["copies"]))
        for v in data.get("detail", [])[:4]
    ]
    failures = data.get("renderFailures", [])
    if not isinstance(failures, list) or len(failures) > 2:
        raise ValueError("invalid render evidence")
    report["renderFailures"] = []
    for fault in failures:
        if fault["pass"] not in ("screen", "offscreen") or not all(
            isinstance(fault.get(k), str) and _LABEL.fullmatch(fault[k]) for k in ("type", "at")
        ):
            raise ValueError("invalid render failure")
        message = fault["message"]
        if not isinstance(message, str) or not re.fullmatch(
            r"[A-Za-z0-9 _.$:()'?-]{0,110}", message
        ):
            raise ValueError("invalid render message")
        lines = [_int(i) - offset for i in fault["lines"][:10]]
        report["renderFailures"].append(
            {
                "pass": fault["pass"],
                "frame": frame,
                "type": fault["type"],
                "at": fault["at"],
                "message": message,
                "line": next((i for i in lines if i > 0), 0),
            }
        )
    nodes = [_node(v, offset, invalid=False) for v in data["nodes"]]
    report["invalid"] = [_node(v, offset, invalid=True) for v in data["invalid"]]
    connections = inspect_connections(nodes)
    connections["surfaceHints"] = _surfaces(data.get("surfaces", []), nodes, frame)
    lookup = {v["id"]: v for v in nodes}
    report["sight"] = _sight(data.get("sight"), lookup, frame)
    for finding in connections["detached"]:
        finding["frame"] = frame
        node = lookup.get(finding["id"], {})
        if "callerLine" in node:
            finding["callerLine"] = node["callerLine"]
    for issue in report["invalid"]:
        issue["frame"] = frame
    report["connections"] = connections
    report["boundsChecked"] = len(nodes)
    report["sampleFrame"] = frame
    report["truncated"] = bool(data["truncated"])
    report["status"] = (
        "unavailable"
        if not report["meshes"]
        else "partial"
        if report["truncated"]
        or report["skipped"]
        or report["unsupported"]
        or connections["truncated"]
        or connections["missing"]
        or connections["skipped"]
        else "measured"
    )
    # 只将少数代表件的空间证据交给模型，避免几千个背景实例占满上下文。
    nodes.sort(
        key=lambda v: (
            v["attachTo"] is None,
            v["role"] != "primary",
            not v["name"],
            -math.dist(v["lo"], v["hi"]),
        )
    )
    report["examples"] = [_example(v) for v in nodes[:3]]
    return report


def accumulate(result: Row, raw: str, offset: int, frame: int) -> None:
    """保留原始机位的代表件，后续机位合并新增的非法顶点和装配异常，明示不支持的采样。"""
    current = collect_geometry(raw, offset, frame)
    previous = result.get("geometry")
    if not previous:
        current["samples"] = 1
        result["geometry"] = current
        return
    if previous["status"] == "unavailable":
        current["samples"] = previous["samples"] + 1
        if current["status"] == "measured":
            current["status"] = "partial"
        result["geometry"] = current
        return
    previous["samples"] += 1
    previous["sight"] = (previous["sight"] + current["sight"])[:14]
    previous["environment"] = (previous["environment"] + current["environment"])[:7]
    if current["status"] != "measured":
        previous["status"] = "partial"
    previous["truncated"] |= current["truncated"]
    old = previous["connections"]
    new = current["connections"]
    old["checked"] += new["checked"]
    old["missing"] = max(old["missing"], new["missing"])
    surfaces = {(r["id"], r["other"]): r for r in new["surfaceHints"] + old["surfaceHints"]}
    old["surfaceHints"] = list(surfaces.values())[:4]
    old["truncated"] |= new["truncated"]
    old["skipped"] = max(old["skipped"], new["skipped"])
    old["explicitDetached"] = max(old["explicitDetached"], new["explicitDetached"])
    merged = {(r["id"], r["other"], r["explicit"]): r for r in new["detached"] + old["detached"]}
    if len(merged) > 5:
        old["truncated"] = True
        previous["status"] = "partial"
    old["detached"] = sorted(merged.values(), key=lambda r: (not r["explicit"], -r["ratio"]))[:5]
    # 同一网格可跨机位复现。保留首次采样，并优先呈现会影响后续绘制的结构错误。
    invalid = {
        (row["id"], row["attribute"], row["index"]): row
        for row in current["invalid"] + previous["invalid"]
    }
    previous["invalid"] = sorted(
        invalid.values(), key=lambda v: (v["attribute"] in _COLORS, v["frame"])
    )[:8]
    previous["renderFailures"] = current["renderFailures"]


_COLORS = {"color", "instanceColor"}


def evaluate_geometry(result: Row, *, final: bool = True) -> None:
    """仅确认非法几何和显式约束的确定分离，推断性风险交给模型结合源码判断。"""
    report = result.get("geometry")
    if not report:
        return
    issues = result["issues"]
    notes = result["observations"]
    if report["renderFailures"]:
        issues.append("geometry_render_interrupted")
        notes.append(
            "renderer.render 中断，见 geometry.renderFailures。检查材质、传入参数和调用栈，不可捕获后忽略。"
        )
    if report["invalid"]:
        if any(v["attribute"] in _LIGHT_FIELDS for v in report["invalid"]):
            notes.append(
                "可见光源的强度、颜色或变换含非法数值，可能使全场受光物体发黑。"
                "按 geometry.invalid 的光源类型、名称和创建位置检查逐帧赋值及输入状态，"
                "不要仅调整曝光，也不要删除光源。"
            )
        # 仅颜色异常时仍能观察其余机位。最终判定照常阻断，绝不吞掉首帧错误。
        if final or any(v["attribute"] not in _COLORS for v in report["invalid"]):
            issues.append("geometry_nonfinite_or_invalid")
        if any(v["attribute"] in _COLORS for v in report["invalid"]):
            notes.append(
                "顶点或实例颜色存在非法分量，可能使表面异常变暗。沿颜色属性的数据来源核实计算。"
            )
    if any(
        r["kind"] in {"SphereGeometry", "IcosahedronGeometry", "BoxGeometry", "ConeGeometry"}
        and r["copies"] >= 64
        for r in report.get("detail", [])
    ):
        notes.append(
            "geometry.detail 有大量复用的基础形体。结合可接近距离和实际画面核实轮廓是否雷同，"
            "保留有意重复和远景细节层次。面数与复用次数只供参考。"
        )
    connections = report["connections"]
    if any(v["center"] and 3 * v["count"] >= v["rays"] for v in report.get("sight", [])):
        notes.append(
            "同一实体覆盖多条中央视线。参照 geometry.sight 的帧号、距离和命中数，"
            "结合机位确认是预期特写还是近物遮挡。射线采样不能代替成图。"
        )
    if connections["explicitDetached"]:
        issues.append("geometry_required_contact_gap")
    elif connections["surfaceHints"]:
        notes.append(
            "明确连接的小件表面之间存在间隙，见 surfaceHints。核实是否设计为内嵌或穿过孔洞。"
        )
    if any(not f["explicit"] for f in connections["detached"]):
        notes.append(
            "geometry.connections.detached 含疑似悬空件，gap 为世界空间间距下界。核实刚性接缝和独立运动件，按需局部修正。"
        )
    if connections["missing"]:
        notes.append("存在未能核实的直接接触目标，检查 Mesh.id、可见性及采样范围。")
