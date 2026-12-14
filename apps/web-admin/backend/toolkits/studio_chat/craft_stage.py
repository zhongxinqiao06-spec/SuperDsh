"""统一组装地貌、结构、粒子和光源，按展开后预算生成多视角共用的世界。"""

from copy import deepcopy

import numpy as np

from toolkits.studio_chat.art_project import assemble
from toolkits.studio_chat.art_projection import Projection
from toolkits.studio_chat.craft_architecture import Structures
from toolkits.studio_chat.craft_design import Lens
from toolkits.studio_chat.craft_layout import Layout
from toolkits.studio_chat.craft_terrain import terrain
from toolkits.studio_chat.creative_session import Record
from toolkits.studio_chat.scene_geometry import Camera, prepare_rest


def _lights(lens: Lens, plan: Layout, world: Record, build: Structures) -> None:
    camera = Camera.model_validate(world["camera"])
    plane = Projection(camera)
    effects = world["effects"]
    effects["pointLights"] = build.lights
    fields = []
    count = sum(d.count for d in plan.dust)
    for i, field in enumerate(plan.dust):
        u, v, d = field.center
        factor = 20 * d / plane.focal
        center = plane.world([u, v, 20 * d])
        radius = max(0.001, factor * (1.12 if field.kind == "mist" else 1.88))
        fields.append(
            {
                "center": center,
                "size": [size * factor for size in field.size],
                "velocity": [n * factor for n in field.direction],
                "kind": field.kind,
                "count": max(1, int(field.count * min(1, 8186 / max(1, count)))),
                "color": field.color,
                "radius": radius,
                "intensity": 0.85 if field.kind == "mist" else 2.5,
                "seed": (plan.seed + 31 * i) % 1000000,
            }
        )
    effects["particles"] = fields
    if plan.solarDisc:
        # 把太阳沿主光方向置于远景，光晕、雾和遮挡仍由统一光栅器决定。
        direction = np.asarray(lens.sun.direction)
        direction[2] = -abs(direction[2])
        if np.linalg.norm(direction) > 1e-5:
            direction /= np.linalg.norm(direction)
            world["materials"].append(
                {"id": "solar.disc", "color": lens.sun.color, "emission": 3.0, "gain": 8.0}
            )
            world["meshes"].append({"id": "solar.orb", "type": "sphere", "segments": 16})
            world["objects"].append(
                {
                    "id": "solar",
                    "material": "solar.disc",
                    "mesh": "solar.orb",
                    "position": (np.asarray(camera.eye) + direction * 180).tolist(),
                    "scale": [9.0, 9.0, 9.0],
                }
            )


def construct(
    hero: Record, lens: Lens, plan: Layout, *, reserve: int = 0, pigments: int = 0
) -> Record:
    """全部尺寸由同一焦距反算，水体只使用物理反射面，禁止第二块实体水板。"""
    if plan.setting not in {"legacy", "urban", "heritage"}:
        from toolkits.studio_chat.craft_habitat import build_habitat

        return build_habitat(hero, lens, plan, reserve=reserve, pigments=pigments)
    if plan.setting in {"urban", "heritage"}:
        from toolkits.studio_chat.craft_district import neighborhoods

        plan = neighborhoods(lens, plan)
    partial = deepcopy(hero)
    if lens.ground == "solid":
        used = {x["id"] for key in ("objects", "materials", "meshes") for x in partial[key]}

        def fresh(name: str) -> str:
            if name not in used:
                return name
            return next(
                f"stage.{name}.{i}" for i in range(len(used) + 1) if f"stage.{name}.{i}" not in used
            )

        soil, ground = fresh("soil"), fresh("ground")
        partial["materials"].append({"id": soil, "color": lens.floorColor, "roughness": 0.94})
        partial["meshes"].append({"id": ground, "type": "box"})
        partial["objects"].append(
            {
                "id": ground,
                "material": soil,
                "mesh": ground,
                "position": [0, -1, -100],
                "scale": [800, 2, 500],
            }
        )
    natural = [r for r in plan.courses if r.kind in ("ridge", "grove")]
    scene, geometry = prepare_rest(partial)
    # 源稿保留紧凑的 arrays，实例预算则按展开后的全部主体部件扣除。
    # 地貌只增加独立对象，不改变已绑定的阵列，因此只需统计一次阵列的额外占用。
    array_count = len(scene.objects) - len(partial["objects"])
    budget = min(4500, (32500 - len(geometry.triangles)) // max(1, len(natural)))
    for i, course in enumerate(natural):
        addition = terrain(lens, plan, course, i, budget)
        if (
            len(partial["meshes"]) + len(addition["meshes"]) > 45
            or array_count + len(partial["objects"]) + len(addition["objects"]) > 460
            or len(partial["materials"]) + len(addition["materials"]) > 54
        ):
            raise ValueError("地貌预算不足，请减少重复地貌组")
        partial = assemble(partial, addition)
    if natural:
        scene, geometry = prepare_rest(partial)
    available = (39000 - len(geometry.triangles)) // 12
    capacity = min(498, 512 - int(plan.solarDisc) - reserve) - len(scene.objects)
    palette = min(62, 64 - int(plan.solarDisc) - pigments) - len(partial["materials"])
    if capacity < 0 or palette < 1:
        raise ValueError("道具超出布景可用实例或颜色，请减少数量")
    if plan.setting == "legacy":
        builder = Structures(lens, plan, min(capacity, available), palette)
    else:
        from toolkits.studio_chat.craft_district import District

        builder = District(lens, plan, min(capacity, available), palette)
    structures = builder.build()
    _lights(lens, plan, partial, builder)
    return assemble(partial, structures)
