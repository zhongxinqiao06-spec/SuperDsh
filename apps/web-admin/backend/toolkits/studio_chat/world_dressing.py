"""整景环境细化。在最终装配和冻结运镜上工作，不重建主演或修改相机。"""

from collections import defaultdict
from copy import deepcopy
from dataclasses import replace
from random import Random

from pydantic import ValidationError

from toolkits.studio_chat.creative_session import Record
from toolkits.studio_chat.scene import scene_report
from toolkits.studio_chat.scene_geometry import Scene
from toolkits.studio_chat.world_camera import inspect_world
from toolkits.studio_chat.world_direction import Stage
from toolkits.studio_chat.world_dress_mesh import canopy, collars, relief
from toolkits.studio_chat.world_dress_palette import DressRule, frame, surface

DRESS_GUIDE = """
为已装配的次要组选择环境细节。返回 rules:[{id:现有组id,style:下列一种,color:可选#RRGGBB强调色,density:可选0.15~1,emission:可选0~3}]，每组最多一条，按重要程度排序。不选第一组、运动组、文字或全息特效。
优先处理可见面积大、表面单调或重复明显的组。facade 将立面细分为错落窗格和层线，夜景可指定发光窗色。lattice 给箱形长梁、板面加交叉格构。trim 给柱、铺板、墙面加收口边饰和分缝。foliage 将锥形或球形冠体细化为带透光间隙的分层枝叶。scatter 保留几何，仅打散重复体色调、纹理。不需要细化时给空数组。"""


def _measure(spec: Record) -> tuple[Record, dict[str, float]]:
    report = scene_report({**spec, "width": 288, "height": 168, "samples": 1})
    rows = report["objects"]
    assert isinstance(rows, list)
    counts = {name: len(spec[name]) for name in ("objects", "meshes", "materials")}
    return {**counts, "triangles": report["triangles"]}, {
        obj["id"]: obj["visiblePixels"] for obj in rows
    }


def _area(obj: Record) -> float:
    _, a, b = sorted(obj["scale"])
    return float(a * b)


def _unique(items: list[Record], prefix: str) -> str:
    reserved = {obj["id"] for obj in items}
    n = len(items)
    while f"{prefix}.{n}" in reserved:
        n += 1
    return f"{prefix}.{n}"


class _Workshop:
    """每个装配组只处理大面。主体面、文字、绑定运动及跨组共用材质完全保留。"""

    def __init__(self, scene: Stage, counts: Record, pixels: dict[str, float]) -> None:
        self.spec = deepcopy(scene.spec)
        self.seed = scene.plan.seed
        self.pixels = pixels
        self.left = 40000 - counts["triangles"]
        self.reserve = self.left // 3
        self.materials = {m["id"]: m for m in self.spec["materials"]}
        self.shape = {m["id"]: m["type"] for m in self.spec["meshes"]}
        self.templates: dict[tuple[object, ...], Record] = {}
        self.users: dict[str, list[Record]] = defaultdict(list)
        self.protected = set((self.spec.get("effects") or {}).get("hologram", []))
        fixed = set(scene.ids)
        for motion in self.spec.get("motions", []):
            fixed.update(motion["objects"])
        for item in self.spec["objects"]:
            self.users[item["material"]].append(item)
            if item["id"] in fixed:
                self.protected.add(item["material"])
        self.changed: set[str] = set()
        self.added: set[str] = set()
        self.pending: list[tuple[DressRule, Record, Record]] = []

    def paint(self, rule: DressRule, row: Record) -> None:
        options = []
        for key, items in self.users.items():
            mat = self.materials[key]
            pattern = (mat.get("surface") or {}).get("kind")
            if key in self.protected or pattern in {"label", "band"} or mat.get("opacity", 1) < 1:
                continue
            if not all(o["id"].startswith(rule.id + ".") for o in items):
                continue
            if rule.style == "foliage" and not all(
                self.shape[o["mesh"]] in {"cone", "sphere"} for o in items
            ):
                continue
            options.append((max(_area(o) for o in items), items, mat))
        if not options:
            row["reason"] = "没有可独立细化的匹配表面"
            return
        largest = max(area for area, _, _ in options)
        visible = sum(self.pixels[o["id"]] for _, items, _ in options for o in items)
        row["pixelsBefore"] = round(visible, 2)
        if not visible:
            row["reason"] = "主视不可见"
            return
        for area, items, mat in options:
            if area < largest * 0.12 and not any(self.pixels[o["id"]] > 48 for o in items):
                continue
            major = max(items, key=_area)
            mat.update(surface(rule, mat, major["scale"], self.seed))
            row["materials"] += 1
            self.changed.update(o["id"] for o in items)
            if rule.style == "scatter":
                self._scatter(rule, items, mat, row)
            else:
                self.pending.extend((rule, o, row) for o in items if _area(o) >= 0.1 * area)

    def _scatter(self, rule: DressRule, items: list[Record], mat: Record, row: Record) -> None:
        if len(items) < 2 or len(self.spec["materials"]) >= 64:
            return
        name = _unique(self.spec["materials"], "dress.m")
        gain = max(0.0625, mat.get("gain", 1) * (1 - 0.49 * rule.density))
        self.spec["materials"].append({**mat, "id": name, "gain": gain})
        order = list(items)
        Random(f"{self.seed}/{mat['id']}").shuffle(order)
        for o in order[::2]:
            o["material"] = name
        row["variants"] += 1

    def _mesh(self, rule: DressRule, obj: Record) -> Record | None:
        shape = self.shape[obj["mesh"]]
        style = rule.style
        scale = obj["scale"]
        if style == "foliage":
            count = round(3 + rule.density * 3)
            variant = Random(f"{self.seed}/{obj['id']}").randrange(3)
            key: tuple[object, ...] = (style, shape, count, variant)
            if key not in self.templates:
                self.templates[key] = canopy(self.seed + variant, shape == "sphere", count)
            return self.templates[key]
        if (
            shape == "cylinder"
            and style in {"facade", "trim"}
            and scale[1] >= 0.4 * max(scale[0], scale[2])
        ):
            count = round(2 + 3 * rule.density)
            key = (shape, count)
            if key not in self.templates:
                self.templates[key] = collars(count)
            return self.templates[key]
        if shape != "box":
            return None
        a, b, c = sorted(range(3), key=lambda i: -scale[i])
        if style == "facade":
            if scale[1] < 0.16 * max(scale[0], scale[2]):
                return None
            a, b, c = (0, 1, 2) if scale[0] >= scale[2] else (2, 1, 0)
            rows = self.materials[obj["material"]]["surface"]["repeat"][1]
            count = min(24, max(2, rows // 2))
        else:
            count = min(10, max(1, round((scale[a] / scale[b]) ** 0.72 * (0.9 + rule.density))))
        key = (style, a, b, c, count)
        if key not in self.templates:
            self.templates[key] = relief(style, (a, b, c), count)
        return self.templates[key]

    def build(self) -> None:
        spec = self.spec
        border: dict[str, str] = {}
        # 按实际像素而非原型编号分配剩余预算。远处副本不足以分配网格时仍共享纹理。
        for rule, obj, row in sorted(self.pending, key=lambda t: -self.pixels[t[1]["id"]]):
            mesh = self._mesh(rule, obj)
            if mesh is None:
                continue
            replace_shape = rule.style == "foliage"
            cost = len(mesh["faces"])
            if (
                cost > self.left
                or (not self.pixels[obj["id"]] and self.left - cost < self.reserve)
                or ("id" not in mesh and len(spec["meshes"]) >= 48)
                or (
                    not replace_shape
                    and (
                        len(spec["objects"]) >= 512
                        or (rule.id not in border and len(spec["materials"]) >= 64)
                    )
                )
            ):
                row["limited"] += 1
                continue
            if "id" not in mesh:
                mesh["id"] = _unique(spec["meshes"], "dress.g")
                spec["meshes"].append(mesh)
            self.left -= cost
            row["geometry"] += 1
            if replace_shape:
                obj["mesh"] = mesh["id"]
                self.added.add(obj["id"])
                continue
            if rule.id not in border:
                name = _unique(spec["materials"], "dress.m")
                spec["materials"].append(frame(rule, self.materials[obj["material"]], name))
                border[rule.id] = name
            name = _unique(spec["objects"], f"{rule.id}.dress")
            spec["objects"].append(
                {**obj, "id": name, "material": border[rule.id], "mesh": mesh["id"]}
            )
            self.added.add(name)


def _visibility(scene: Stage, evidence: Record) -> Record:
    """同机位、同关键帧复测。逐帧比较，禁止用平均值掩盖某一帧的遮挡。"""
    old = scene.evidence["metrics"]
    new = evidence["metrics"]
    prior = [v["visibility"] for k in ("views", "frames") for v in old[k]]
    final = [v["visibility"] for k in ("views", "frames") for v in new[k]]
    loss = max(x - y for x, y in zip(prior, final, strict=True))
    if (
        loss > 0.005
        or new["blockedViews"] > old["blockedViews"]
        or set(evidence["issues"]) - set(scene.evidence["issues"])
    ):
        raise ValueError("细节使主体受遮挡或增加近景障碍")
    return dict(before=prior, after=final, maxLoss=round(max(0.0, loss), 5))


def dress_world(scene: Stage, rules: list[Record]) -> tuple[Stage, Record]:
    """按模型选定的装配组细化，几何验收失败只保留材质，不污染原稿。"""
    before, pixels = _measure(scene.spec)
    workshop = _Workshop(scene, before, pixels)
    allowed = {s.id for s in scene.plan.slots[1:]}
    seen: set[str] = set()
    rows: list[Record] = []
    report: Record = dict(
        before=before,
        after=before,
        rules=rows,
        ignored=max(0, len(rules) - 23),
        visibility=_visibility(scene, scene.evidence),
        mode="original",
    )
    for raw in rules[:23]:
        try:
            rule = DressRule.model_validate(raw)
        except ValidationError:
            rows.append(dict(reason="无效的细节规则"))
            continue
        row: Record = dict(
            id=rule.id, style=rule.style, materials=0, variants=0, geometry=0, limited=0
        )
        rows.append(row)
        if rule.id not in allowed or rule.id in seen:
            row["reason"] = "未知、重复或主演槽位"
            continue
        seen.add(rule.id)
        workshop.paint(rule, row)
    if not workshop.changed:
        return scene, report
    painted = deepcopy(workshop.spec)
    Scene.model_validate(painted)
    workshop.build()
    if workshop.added:
        try:
            after, screen = _measure(workshop.spec)
            visible = sum(screen[key] for key in workshop.added)
            if visible < 1:
                raise ValueError("新增几何在主视不可见")
            evidence = inspect_world(workshop.spec, scene.ids, scene.shots)
            checks = _visibility(scene, evidence)
            report.update(
                mode="geometry", after=after, visibility=checks, geometryPixels=round(visible, 2)
            )
            return replace(scene, spec=workshop.spec, evidence=evidence), report
        except ValueError as exc:
            report["fallback"] = str(exc)[:180]
            for row in rows:
                if row.get("geometry"):
                    row["rolledBack"] = row["geometry"]
                    row["geometry"] = 0
    # 仅色彩和纹理改变，不碰透明度、对象顺序和模型，原深度证据保持有效。
    report.update(mode="surface", after={**before, "materials": len(painted["materials"])})
    return replace(scene, spec=painted), report
