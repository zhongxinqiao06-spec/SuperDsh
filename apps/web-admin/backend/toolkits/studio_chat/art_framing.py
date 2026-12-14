"""透视下将完整主体作为一个装配体构图，拒绝用拆散零件的方式调整其占比。"""

from copy import deepcopy
from math import dist
from typing import Annotated, Self

import numpy as np
from pydantic import BaseModel, ConfigDict, Field, model_validator

from toolkits.studio_chat.art_projection import Projection
from toolkits.studio_chat.creative_session import Record
from toolkits.studio_chat.scene_geometry import Camera, prepare


class Subject(BaseModel):
    """由导演给出目标包围框。与实际三角形投影比对，保留真实三维纵深和相对装配。"""

    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)
    rect: list[Annotated[float, Field(ge=0, le=1200)]] = Field(min_length=4, max_length=4)
    depth: float = Field(gt=0, le=5000)
    silhouette: str = Field(min_length=1, max_length=1200)

    @model_validator(mode="after")
    def dimensions(self) -> Self:
        left, top, right, bottom = self.rect
        if right - left < 40 or bottom - top < 40 or bottom > 700:
            raise ValueError("主体矩形应为画板内的左上右下四个像素边界，宽高至少40")
        return self


def frame_subject(spec: Record, subject: Subject) -> Record:
    """在目标深度求解最大等比缩放。整组共用相同的三维仿射变换，不拉伸网格。"""
    _, geometry = prepare(spec)
    camera = Camera.model_validate(spec["camera"])
    plane = Projection(camera)
    local = (geometry.triangles.reshape(-1, 3).astype(np.float64) - plane.eye) @ plane.axes
    center = (np.max(local, axis=0) + np.min(local, axis=0)) * 0.5
    if center[2] <= 0 or dist(camera.eye, camera.target) < 1e-5:
        raise ValueError("主体需要位于有效镜头前方")
    rel = local - center
    x0, y0, x1, y1 = subject.rect
    # 将每个顶点限制在由目标矩形生成的四个视锥半空间内。
    cx, cy = (x0 + x1) * 0.5, (y0 + y1) * 0.5
    target = np.array(plane.world([cx, cy, subject.depth]))
    factor = 0.0
    for axis, low, high, mid in ((0, x0, x1, cx), (1, 700 - y1, 700 - y0, 700 - cy)):
        origin = 600 if axis == 0 else 350
        for limit, sign in ((high, 1), (low, -1)):
            bounds = sign * (rel[:, axis] * plane.focal - (limit - origin) * rel[:, 2])
            factor = max(factor, float(bounds.max()) / (subject.depth * abs(limit - mid)))
    if factor <= 0:
        raise ValueError("主体几何退化")
    ratio = 1 / factor
    before = plane.eye + plane.axes @ center
    result = deepcopy(spec)
    for obj in result.get("objects", []) + result.get("arrays", []):
        obj["position"] = (target + (np.array(obj["position"]) - before) * ratio).round(6).tolist()
        for field in ("scale", "step", "rowStep"):
            if field == "scale" or field in obj:
                obj[field] = (np.array(obj.get(field, [1.0, 1.0, 1.0])) * ratio).round(6).tolist()
    prepare(result)
    return result


def locked_parts(spec: Record) -> list[str]:
    return [
        kind + ":" + part["id"]
        for kind, key in (("mesh", "meshes"), ("object", "objects"), ("array", "arrays"))
        for part in spec.get(key, [])
    ]
