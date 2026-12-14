"""场所语义限定可生成的几何家族。所有装饰使用主体的真实相机、包围盒及可用预算。"""

from copy import deepcopy

from toolkits.studio_chat.art_project import assemble
from toolkits.studio_chat.craft_architecture import Structures, mix
from toolkits.studio_chat.craft_design import Lens
from toolkits.studio_chat.craft_layout import Layout
from toolkits.studio_chat.creative_session import Record
from toolkits.studio_chat.scene_geometry import prepare_rest


class SetBuilder(Structures):
    """场景原语共享实例与材质预算。优先完整地面和空间轮廓，再消耗剩余面数补细部。"""

    def __init__(self, hero: Record, lens: Lens, plan: Layout, reserve: int, pigments: int) -> None:
        scene, rest = prepare_rest(hero)
        solar = int(plan.solarDisc)
        if reserve < 0 or pigments < 0:
            raise ValueError("布景预留数量须为非负")
        n = min(493, 512 - reserve - solar) - len(scene.objects)
        colors = min(60, 64 - pigments - solar) - len(scene.materials)
        self.slots = 48 - len(scene.meshes) - solar - (4 if reserve else 0)
        self.limit = 39300 - len(rest.triangles) - reserve * 48
        if n < 5 or colors < 3 or self.slots < 1 or self.limit < 120:
            raise ValueError("剩余布景预算不足，请减少主体细分或附加道具")
        super().__init__(lens, plan, n, colors)
        self.low = rest.triangles.min(axis=(0, 1)).tolist()
        self.high = rest.triangles.max(axis=(0, 1)).tolist()
        self.meshes: list[Record] = [{"id": "unit.course", "type": "box"}]
        self.lens = lens
        self.sea: Record | None = None

    def box(
        self, m: str, x: float, y: float, z: float, w: float, h: float, d: float, yaw: float = 0
    ) -> None:
        """按中心、三轴全长和绕竖轴角度添加构件。"""
        if self.limit >= 12 and len(self.objects) < self.capacity:
            self.put(m, (x, y, z), (w, h, d), yaw)
            self.limit -= 12

    def place(
        self,
        m: str,
        mesh: Record,
        x: float = 0,
        y: float = 0,
        z: float = 0,
        size: float = 1,
        angle: float = 0,
    ) -> None:
        """自定义网格首次引用时才加入，实例展开后按实际面数扣减。"""
        cost = len(mesh["faces"])
        if self.limit < cost or len(self.objects) >= self.capacity:
            return
        if not any(r["id"] == mesh["id"] for r in self.meshes):
            if len(self.meshes) >= self.slots:
                return
            self.meshes.append(mesh)
        self.put(m, (x, y, z), (size, size, size), angle)
        self.objects[-1]["mesh"] = mesh["id"]
        self.limit -= cost

    def finish(self, hero: Record) -> Record:
        """保留主体编号，统一为新增构件选取不冲突的名字空间。"""
        from toolkits.studio_chat.craft_stage import _lights

        world = deepcopy(hero)
        if self.plan.setting == "interior" and world.get("effects", {}).get("fog"):
            # 封闭空间按光程约束均匀雾幕，清晰保留内墙和木作细节，仍允许逆光散射。
            fog = world["effects"]["fog"]
            fog["density"] = fog["density"] / (1 + 78 * fog["density"])
        if self.sea is not None:
            world["effects"]["water"] = self.sea
        used = {
            r["id"].split(".")[0]
            for cat in ("materials", "meshes", "objects", "arrays")
            for r in hero.get(cat, [])
        }
        prefix = next(f"set{i}." for i in range(len(used) + 1) if f"set{i}" not in used)
        extra = {"meshes": self.meshes, "materials": self.materials, "objects": self.objects}
        # 光源的可见几何也要在独立命名空间内，避免与主体中同名球体冲突。
        _lights(
            self.lens,
            self.plan,
            {**extra, "camera": world["camera"], "effects": world["effects"]},
            self,
        )
        for group in extra.values():
            for record in group:
                for name in ("id", "mesh", "material"):
                    if name in record:
                        record[name] = prefix + record[name]
        return assemble(world, extra)


def build_habitat(
    hero: Record, lens: Lens, layout: Layout, *, reserve: int = 0, pigments: int = 0
) -> Record:
    """从场所语义搭建有纵深的室内或自然空间，禁止沿用无关的城市构件与街道。"""
    from toolkits.studio_chat.craft_biome import landscape
    from toolkits.studio_chat.craft_interior import interior

    if layout.setting in {"legacy", "urban", "heritage"}:
        raise ValueError("自然与室内布景不能代替街区生成器")
    inside = layout.setting == "interior"
    if inside and layout.solarDisc:
        layout = layout.model_copy(update={"solarDisc": False})
    b = SetBuilder(hero, lens, layout, reserve, pigments)
    if lens.ground == "solid" and layout.setting != "coast":
        color = lens.floorColor
        material = b.material(
            color,
            roughness=0.69 if inside else 0.96,
            surface={
                "kind": "grain",
                "color": mix(color, lens.horizon, 0.29),
                "repeat": [128, 128],
                "seed": layout.seed,
            },
        )
        if inside:
            b.box(material, 0, -0.3, -15, max(2 * b.w, 58), 0.6, 86)
        else:
            b.box(material, 0, -0.3, -35, 220, 0.6, 240)
    if inside:
        interior(b)
    else:
        landscape(b)
    return b.finish(hero)
