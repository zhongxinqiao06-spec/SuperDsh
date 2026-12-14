"""视频时间线只允许按标识修改白名单属性，每帧从不可变的原工程计算。"""

from copy import deepcopy
from math import isfinite
from typing import Annotated, Literal, cast

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

MAX_FRAME_PIXELS = 2_073_600
MAX_TOTAL_PIXELS = 64_000_000
MAX_FRAMES = 240

_Coordinate = Annotated[float, Field(ge=-100000, le=100000, allow_inf_nan=False)]
_Key = Annotated[list[_Coordinate], Field(min_length=2, max_length=4)]


class Track(BaseModel):
    """关键帧数组首位为整数帧号，后续为该属性的标量或向量。"""

    model_config = ConfigDict(extra="forbid", strict=True)
    target: str = Field(min_length=1, max_length=96, pattern=r"^(camera|(object|layer):[\w.-]+)$")
    property: Literal["offset", "position", "rotation", "scale", "eye", "target", "fov"]
    keys: list[_Key] = Field(min_length=2, max_length=32)
    easing: Literal["linear", "smooth", "spline"] = "linear"

    @model_validator(mode="after")
    def check_values(self) -> "Track":
        target = self.target.partition(":")[0]
        dimensions = {
            "layer": {"offset": 2},
            "object": {"position": 3, "rotation": 3, "scale": 3},
            "camera": {"eye": 3, "target": 3, "fov": 1},
        }[target].get(self.property)
        if not dimensions:
            raise ValueError("目标与动画属性不匹配")
        if self.easing == "spline" and target != "camera":
            raise ValueError("连续样条插值仅用于相机轨道")
        previous = -1.0
        for key in self.keys:
            if len(key) != dimensions + 1 or not key[0].is_integer() or key[0] <= previous:
                raise ValueError("关键帧维度或帧号顺序无效")
            if self.property == "scale" and not all(0.001 <= n <= 1000 for n in key[1:]):
                raise ValueError("三维缩放系数须在 0.001 到 1000 之间")
            if self.property == "fov" and not 20 <= key[1] <= 95:
                raise ValueError("相机视场角须在 20 至 95 度之间")
            bound = 36000 if self.property == "rotation" else 10000
            if any(abs(n) > bound for n in key[1:]):
                raise ValueError("动画坐标或旋转角度超出场景预算")
            previous = key[0]
        return self

    def _slope(self, index: int, axis: int) -> float:
        """单调分段三次插值的共享切线。首尾及转向处减速，内部同向关键帧连续通过。"""
        if index == 0 or index == len(self.keys) - 1:
            return 0.0
        left, center, right = self.keys[index - 1 : index + 2]
        a, b = center[0] - left[0], right[0] - center[0]
        before, after = (center[axis] - left[axis]) / a, (right[axis] - center[axis]) / b
        if before * after <= 0:
            return 0.0
        return 3 * (a + b) / ((2 * b + a) / before + (b + 2 * a) / after)

    def at(self, frame: int) -> list[float]:
        """在相邻键之间做线性或平滑插值。旋转直接插值角度，允许显式多周旋转。"""
        for index, (left, right) in enumerate(zip(self.keys, self.keys[1:], strict=False)):
            if frame > right[0]:
                continue
            interval = right[0] - left[0]
            t = (frame - left[0]) / interval
            if self.easing == "spline":
                h = t * t * (3 - 2 * t)
                return [
                    (1 - h) * left[axis]
                    + h * right[axis]
                    + interval
                    * t
                    * (1 - t)
                    * ((1 - t) * self._slope(index, axis) - t * self._slope(index + 1, axis))
                    for axis in range(1, len(left))
                ]
            if self.easing == "smooth":
                t = t * t * (3 - 2 * t)
            return [a + t * (b - a) for a, b in zip(left[1:], right[1:], strict=True)]
        raise ValueError("帧号超出时间线")


class Timeline(BaseModel):
    """固定帧率。总像素、秒数、轨道和关键帧四项预算独立生效。"""

    model_config = ConfigDict(extra="forbid", strict=True)
    width: int = Field(ge=16, le=1920, multiple_of=2)
    height: int = Field(ge=16, le=1920, multiple_of=2)
    fps: int = Field(ge=1, le=30)
    frames: int = Field(ge=2, le=MAX_FRAMES)
    tracks: list[Track] = Field(max_length=32)
    useMotions: bool | None = None
    toneHz: int | None = Field(default=None, ge=80, le=2000)

    @model_validator(mode="after")
    def check_budget(self) -> "Timeline":
        if not self.tracks and not self.useMotions:
            raise ValueError("时间线需要轨道或场景动作")
        pixels = self.width * self.height
        if pixels > MAX_FRAME_PIXELS or pixels * self.frames > MAX_TOTAL_PIXELS:
            raise ValueError("视频像素总量超限，请减少帧数或画面尺寸")
        if self.frames > 12 * self.fps:
            raise ValueError("视频时长超过 12 秒")
        if len({(t.target, t.property) for t in self.tracks}) != len(self.tracks):
            raise ValueError("同一属性只能有一条轨道")
        if len({t.target.startswith("layer:") for t in self.tracks}) > 1:
            raise ValueError("同一时间线不能混用平面和三维源稿")
        for track in self.tracks:
            if track.keys[0][0] != 0 or track.keys[-1][0] != self.frames - 1:
                raise ValueError("时间线须从第 0 帧开始并覆盖末帧")
        return self


def parse_timeline(timeline: dict[str, object]) -> Timeline:
    """将模型输入转换为有界的时间轴，只返回安全的定位提示。"""
    try:
        return Timeline.model_validate(timeline)
    except ValidationError as error:
        issue = error.errors(include_input=False, include_url=False)[0]
        if issue["type"] == "value_error":
            raise ValueError(issue["msg"].removeprefix("Value error, ")) from None
        raise ValueError("请核对视频尺寸、帧率、轨道属性与关键帧参数") from None


def validate_timeline(timeline: dict[str, object]) -> dict[str, object]:
    """补齐默认缓动方式，返回可直接写入工程与再次校验的纯 JSON 数据。"""
    model = parse_timeline(timeline)
    normalized = model.model_dump(mode="json", exclude_none=True)
    for track in normalized["tracks"]:
        for key in track["keys"]:
            key[0] = int(key[0])
    return normalized


def _translate(layer: dict, dx: int, dy: int) -> None:
    """平移基于真实图元的坐标，不对整张图做光栅扭曲。出界由绘图器拒绝。"""
    if layer.get("type") == "text":
        layer["x"] += dx
        layer["y"] += dy
        return
    points = [layer["box"]] if "box" in layer else layer["points"]
    for point in points:
        point[0] += dx
        point[1] += dy


def project_frame(document: dict[str, object], timeline: Timeline, frame: int) -> dict[str, object]:
    """三维轨道改变对象变换或相机参数，调用方将每帧交由真实场景渲染器。"""
    if type(frame) is not int or not 0 <= frame < timeline.frames:
        raise ValueError("帧号超出时间线")
    result = deepcopy(document)
    action, spec = result.get("action"), result.get("spec")
    if action not in ("draw", "edit", "scene") or not isinstance(spec, dict):
        raise ValueError("请提供有效的平面或三维源稿")
    if action != "edit" and (spec.get("width"), spec.get("height")) != (
        timeline.width,
        timeline.height,
    ):
        raise ValueError("时间线尺寸必须与工程一致")
    field = "objects" if action == "scene" else "layers"
    if timeline.useMotions and (action != "scene" or not spec.get("motions")):
        raise ValueError("动作时间线需要包含动作的三维场景")
    if action == "scene" and "arrays" in spec:
        from toolkits.studio_chat.scene_geometry import expand_arrays

        spec = expand_arrays(spec)
        result["spec"] = spec
    if action == "scene" and ("time" in spec or spec.get("effects") or spec.get("motions")):
        # 以绝对时间计算，随机抽帧、返修和顺序渲染使用同一相位，避免累计误差。
        start = spec.get("time", 0)
        if (
            isinstance(start, bool)
            or not isinstance(start, (int, float))
            or not 0 <= start <= 3600
            or not isfinite(start)
            or start + frame / timeline.fps > 3600
        ):
            raise ValueError("场景起始时间须为有限秒数")
        spec["time"] = start + frame / timeline.fps
    items = spec.get(field)
    if not isinstance(items, list) or not all(isinstance(item, dict) for item in items):
        raise ValueError("源稿缺少可用的物体或图层")
    for track in timeline.tracks:
        category, _, identity = track.target.partition(":")
        value = track.at(frame)
        if category == "camera":
            camera = spec.get("camera")
            if action != "scene" or not isinstance(camera, dict):
                raise ValueError("相机轨道需要真实三维源稿")
            camera[track.property] = value[0] if track.property == "fov" else value
            continue
        if (category == "object") != (action == "scene"):
            raise ValueError("轨道目标不属于该类工程")
        targets = [item for item in items if item.get("id") == identity]
        if len(targets) != 1:
            raise ValueError("动画目标不存在或标识重复")
        if category == "layer":
            try:
                _translate(cast(dict, targets[0]), round(value[0]), round(value[1]))
            except (TypeError, KeyError, IndexError):
                raise ValueError("图层缺少有效位置") from None
        else:
            targets[0][track.property] = value
    return result


def frame_document(
    document: dict[str, object], timeline: dict[str, object], frame: int
) -> dict[str, object]:
    """按零基帧号提取可重绘的场景或图层工程，供对照和审图。"""
    return project_frame(document, parse_timeline(timeline), frame)
