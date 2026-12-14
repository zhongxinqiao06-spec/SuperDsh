"""整景分镜。只修复摄影机，绝不靠平移主体或移除遮挡物通过构图检查。"""

from math import atan, cos, degrees, radians, sin
from typing import Annotated, Literal, Self

import numpy as np
from pydantic import BaseModel, ConfigDict, Field, model_validator

from toolkits.studio_chat.art_movie import Shots, View
from toolkits.studio_chat.art_projection import Projection
from toolkits.studio_chat.creative_session import Record
from toolkits.studio_chat.scene_geometry import Camera, Geometry, Scene, prepare_rest
from toolkits.studio_chat.scene_motion import deform_geometry
from toolkits.studio_chat.scene_raster import project
from toolkits.studio_chat.scene_transparency import opacity_table, stacks
from toolkits.studio_chat.video_timeline import Track

MOTION_GUIDE = """
motion 是主角整组的独立动作。静物只写 {"type":"static"}。移动时写 {type:"rigid"刚体或"wave"柔性,travel:[dx,dy,dz]三秒内总位移世界单位,sway:[x,y,z]往复平移的单侧振幅世界单位,period:周期秒0.5~15,angle:最大偏转度数0~48,direction:[x,y,z]}。刚体direction是转轴。柔性另写spine:"+x"或"-x"/"+y"/"-y"/"+z"/"-z"表示从稳定端朝摆动端方向，direction为垂直于脊轴的弯曲方向，angle至少1，cycles为全长波数0~3，ramp为渐强指数0~4。避免穿过支撑物。镜头移动无法代替主体真实位移。"""
type _Vector = Annotated[
    list[Annotated[float, Field(ge=-10000, le=10000)]], Field(min_length=3, max_length=3)
]


class Motion(BaseModel):
    """模型只表达整组运动和脊轴方向。实际支点与脊长来自最终几何。"""

    model_config = ConfigDict(strict=True, extra="forbid", allow_inf_nan=False)
    type: Literal["wave", "rigid", "static"]
    travel: _Vector = Field(default_factory=lambda: [0.0, 0.0, 0.0])
    sway: _Vector = Field(default_factory=lambda: [0.0, 0.0, 0.0])
    period: float = Field(default=3, ge=0.5, le=15)
    angle: float = Field(default=0, ge=0, le=48)
    direction: _Vector = Field(default_factory=lambda: [0.0, 1.0, 0.0])
    spine: Literal["+x", "-x", "+y", "-y", "+z", "-z"] = "+x"
    cycles: float = Field(default=0.8, ge=0, le=3)
    ramp: float = Field(default=1.5, ge=0, le=4)

    @model_validator(mode="after")
    def verify(self) -> Self:
        if self.type == "static":
            if self.angle or any(self.travel) or any(self.sway):
                raise ValueError("静止主体不能同时指定位移或摆动")
            return self
        if not (self.angle or any(self.travel) or any(self.sway)):
            raise ValueError("运动主体需要实际位移或摆幅")
        axis = np.array(self.direction)
        if self.type == "wave":
            axis["xyz".index(self.spine[1])] = 0
            if self.angle < 1:
                raise ValueError("波动的切线角幅度至少1度")
        if np.linalg.norm(axis) < 1e-5:
            raise ValueError("转轴必须非零，弯曲方向不能与脊轴平行")
        return self


def _membership(scene: Scene, ids: list[str]) -> np.ndarray:
    names = {obj.id for obj in scene.objects}
    if not ids or len(set(ids)) != len(ids) or set(ids) - names:
        raise ValueError("请指定唯一、非空且已装配的主体实例ID")
    targets = set(ids)
    return np.array([obj.id in targets for obj in scene.objects])


def attach_motion(spec: Record, ids: list[str], data: Record) -> Record:
    """用选定物件的未变形包围盒绑定一条世界空间动作，不绑定环境或重复使用目标。"""
    gesture = Motion.model_validate(data)
    scene, rest = prepare_rest(spec)
    selected = _membership(scene, ids)
    if gesture.type == "static":
        return dict(spec)
    points = rest.triangles[selected[rest.owner]].reshape(-1, 3).astype(float)
    low, high = points.min(0), points.max(0)
    center = (low + high) / 2
    motion: Record = dict(
        type=gesture.type,
        objects=list(ids),
        angle=gesture.angle,
        period=gesture.period,
        offset=gesture.sway,
        travel=[value / 3 for value in gesture.travel],
    )
    if gesture.type == "wave":
        k = "xyz".index(gesture.spine[1])
        half = np.zeros(3)
        half[k] = (high[k] - low[k]) * (0.5 if gesture.spine[0] == "+" else -0.5)
        if abs(half[k]) < 1e-5:
            raise ValueError("主体沿脊轴无厚度，请更换摆动主轴")
        motion.update(
            start=(center - half).tolist(),
            end=(center + half).tolist(),
            direction=gesture.direction,
            cycles=gesture.cycles,
            ramp=gesture.ramp,
        )
    else:
        motion.update(pivot=center.tolist(), axis=gesture.direction)
    result = {**spec, "motions": [*spec.get("motions", []), motion]}
    Scene.model_validate(result)
    return result


def _extent(cam: Camera, points: np.ndarray) -> float:
    """返回未裁切顶点的最大标准化投影半径。大于 1 即出界。"""
    if np.linalg.norm(np.subtract(cam.eye, cam.target)) < 1e-5:
        raise ValueError("相机位置与目标重合")
    p = Projection(cam)
    xyz = (points - p.eye) @ p.axes
    if xyz[:, 2].min() <= 0.015:
        raise ValueError("主体越过相机近裁面")
    return float(np.max(np.abs(xyz[:, :2]) * [p.focal / 600, p.focal / 350] / xyz[:, 2:]))


def _mix(a: list[float], b: list[float], fraction: float) -> list[float]:
    return [x + (y - x) * fraction for x, y in zip(a, b, strict=True)]


class _Probe:
    """同一轮检查共享静态世界，只在时间或机位变化时重算必要的深度与投影。"""

    def __init__(self, spec: Record, ids: list[str]) -> None:
        self.scene, self.rest = prepare_rest({**spec, "width": 192, "height": 112, "samples": 1})
        self.selected = _membership(self.scene, ids)
        self.mask = self.selected[self.rest.owner]
        self.start = deform_geometry(self.scene, self.rest, self.scene.time)
        self.points = self.start.triangles[self.mask].reshape(-1, 3)
        self.center = (self.points.min(0) + self.points.max(0)).astype(float) / 2
        self.alpha = opacity_table(self.scene)
        water = self.scene.effects.water if self.scene.effects else None
        self.water = water.level if water else None
        self.frames, self.fps = (72, 24) if self.scene.motions else (60, 20)

    def measure(self, cam: Camera, geo: Geometry, *, panorama: bool = False) -> Record:
        """与正式渲染共用深度和透明层。用仅主体光栅的面积作分母，区分遮挡与距离。"""
        if self.water is not None and cam.eye[1] <= self.water:
            raise ValueError("相机进入水下")
        scene = self.scene.model_copy(update={"camera": cam})
        frame = project(scene, geo, opacity=self.alpha)
        through = np.ones(len(frame.face))
        counts = np.zeros(len(scene.objects))
        if self.alpha is not None:
            for stack in stacks(frame, self.alpha):
                through[stack.pixels[stack.first]] = stack.through
                counts += np.bincount(
                    frame.visible.owner[stack.face], weights=stack.weight, minlength=len(counts)
                )
        active = frame.face >= 0
        if active.any():
            counts += np.bincount(
                frame.visible.owner[frame.face[active]],
                weights=through[active],
                minlength=len(counts),
            )
        pixels = float(counts[self.selected].sum())
        total = len(frame.face)
        row: Record = {
            "pixels": round(pixels, 2),
            "coverage": round(pixels / total, 6),
            "geometry": round(float(counts.sum()) / total, 6),
            "visible": int(np.count_nonzero(counts)),
            "water": round(float(through[frame.face == -2].sum()) / total, 6),
            "dominant": scene.objects[int(counts.argmax())].id if counts.any() else None,
            "dominance": round(float(counts.max()) / total, 6),
        }
        if not panorama:
            # 单独投影主体仍按透明层累积透射，避免把玻璃自身的透光误当成遮挡。
            isolate = Geometry(
                geo.triangles[self.mask], geo.normals[self.mask], geo.owner[self.mask]
            )
            isolated = project(
                scene.model_copy(update={"effects": None}), isolate, opacity=self.alpha
            )
            possible = float(np.sum(isolated.face >= 0))
            if self.alpha is not None:
                for stack in stacks(isolated, self.alpha):
                    bare = isolated.face[stack.pixels[stack.first]] < 0
                    possible += float(np.sum(1 - stack.through[bare]))
            row["visibility"] = round(min(1.0, pixels / max(1.0, possible)), 4)
        return row

    def check(self, cam: Camera, geo: Geometry) -> Record:
        observed = self.measure(cam, geo)
        if observed["pixels"] < 32 or observed["visibility"] < 0.48:
            raise ValueError(
                f"主体可见 {observed['pixels']} 像素，保留率 {observed['visibility']}，请移开遮挡或靠近，画面占比最高对象 {observed['dominant']}"
            )
        return observed

    def still(self, cam: Camera, used: list[list[float]]) -> Camera:
        main = self.scene.camera
        eye = np.asarray(cam.eye)
        center = self.center.tolist()
        reason = "相机位置重复"
        # 先尝试原画框。只有越界、遮挡或重复才重新瞄准、移动观察点。
        right = Projection(main).axes[:, 0]
        scale = float(np.linalg.norm(np.subtract(main.eye, self.center)))
        sign = 1 if len(used) % 2 else -1
        options = [(cam.eye, cam.target), (cam.eye, center)]
        if used:
            options.extend(
                (_mix(main.eye, cam.eye, f), _mix(main.target, cam.target, f))
                for f in (0.75, 0.45, 0.2)
            )
        options.extend(
            ((np.asarray(main.eye) + scale * delta).tolist(), center)
            for delta in (
                right * 0.22 * sign,
                -right * 0.25 * sign,
                np.array([0, 0.23, 0]) + right * 0.12 * sign,
            )
        )
        # 最后沿原视线作尺度归一的推拉。过小陈设不能仅因远景低采样而被拒收。
        ray = eye - self.center
        if np.linalg.norm(ray) > 1e-5:
            half = np.ptp(self.points, axis=0) * 0.5
            size = max(half[1], half[0] * 7 / 12, half[2] * 7 / 12)
            distance = size / (np.tan(radians(cam.fov) / 2) * 0.35)
            options.extend(
                ((self.center + ray * factor).tolist(), center)
                for factor in (1.5, 0.70, distance / np.linalg.norm(ray))
            )
        for pos, target in options:
            if any(np.allclose(pos, p) for p in used):
                continue
            try:
                proposed = Camera(eye=pos, target=target, fov=cam.fov)
                radius = _extent(proposed, self.points)
                if radius > 0.91:
                    needed = degrees(2 * atan(radius * np.tan(radians(cam.fov) / 2) / 0.9))
                    if needed > 95:
                        raise ValueError("相机过近或视场过窄")
                    proposed.fov = needed
                self.check(proposed, self.start)
                return proposed
            except ValueError as exc:
                reason = str(exc)
        raise ValueError(f"机位 {cam.eye} 无法完整呈现主体，{reason}")


def fit_main(spec: Record, ids: list[str]) -> Record:
    """冻结总体布局前先检查主相机，必要时按主体真实画幅修正视锥和观察点。"""
    probe = _Probe(spec, ids)
    return {**spec, "camera": probe.still(probe.scene.camera, []).model_dump()}


def _camera_at(base: Camera, tracks: list[Track], frame: int) -> Camera:
    attrs: Record = {}
    for track in tracks:
        value = track.at(frame)
        attrs[track.property] = value[0] if track.property == "fov" else value
    return base.model_copy(update=attrs)


def _sample_frames(count: int) -> list[int]:
    return [*range(0, count, count // 6), count - 1]


def _tracks(probe: _Probe, end: Camera) -> list[Track]:
    start = probe.scene.camera
    last = probe.frames - 1
    reason = "没有有效路径"
    # 时间连续性先以关键帧作深度检查，再逐帧核实视锥。轨道整体修正以免构图抽动。
    for fraction in (1.0, 0.75, 0.5, 0.25, 0.1, 0.0):
        target = _mix(start.target, end.target, fraction)
        eye = _mix(start.eye, end.eye, fraction)
        if fraction == 0:
            # 原推进线路被挡时，改为轻微侧移并跟随主体自身位移，而非把物件绑到摄影机。
            final = deform_geometry(probe.scene, probe.rest, probe.scene.time + last / probe.fps)
            points = final.triangles[probe.mask].reshape(-1, 3)
            motion = (points.min(0) + points.max(0)) * 0.5 - probe.center
            target = (np.asarray(start.target) + motion).tolist()
            eye = (np.asarray(start.eye) + motion).tolist()
        if np.allclose(start.eye, eye):
            eye = (
                np.asarray(start.eye)
                + Projection(start).axes[:, 0] * np.linalg.norm(probe.center - start.eye) * 0.04
            ).tolist()
        tracks = [
            Track(
                target="camera",
                property="eye",
                easing="spline",
                keys=[[0.0, *start.eye], [float(last), *eye]],
            ),
            Track(
                target="camera",
                property="target",
                easing="spline",
                keys=[[0.0, *start.target], [float(last), *target]],
            ),
            Track(
                target="camera",
                property="fov",
                easing="spline",
                keys=[
                    [0.0, start.fov],
                    [float(last), start.fov + (end.fov - start.fov) * fraction],
                ],
            ),
        ]
        try:
            needed = 0.0
            samples = _sample_frames(probe.frames)
            for frame in [*samples, *(j for j in range(probe.frames) if j not in samples)]:
                camera = _camera_at(start, tracks, frame)
                geo = deform_geometry(probe.scene, probe.rest, probe.scene.time + frame / probe.fps)
                radius = _extent(camera, geo.triangles[probe.mask].reshape(-1, 3))
                if radius > 0.95:
                    required = degrees(2 * atan(radius * np.tan(radians(camera.fov) / 2) / 0.94))
                    # 首帧必须与主画面完全相同。两键单调样条末键的权重是 smoothstep，
                    # 用它反求能覆盖全部顶点的最小末端视角，过大的广角改用回收推进距离。
                    u = frame / last
                    if not u:
                        raise ValueError("主机位缺少安全边距，请先校验整景")
                    needed = max(needed, (required - camera.fov) / (u * u * (3 - 2 * u)))
                    if tracks[2].keys[1][1] + needed > 95 or needed > 12:
                        raise ValueError(f"第{frame}帧主体过近，需更远的摄影终点")
                if frame in samples:
                    probe.check(camera, geo)
            if needed:
                tracks[2].keys[1][1] += needed
                for frame in samples:
                    geo = deform_geometry(
                        probe.scene, probe.rest, probe.scene.time + frame / probe.fps
                    )
                    probe.check(_camera_at(start, tracks, frame), geo)
            return tracks
        except ValueError as exc:
            reason = str(exc)
    raise ValueError("镜头路径无法保障完整主体，" + reason)


def plan_shots(spec: Record, ids: list[str], cameras: list[Record]) -> Shots:
    """按两台副机位、一台末帧相机的固定顺序，生成可直接交给影片工具的镜头。"""
    if len(cameras) != 3:
        raise ValueError("需要两台副机位、一台运动末端机位")
    probe = _Probe(spec, ids)
    main = probe.scene.camera
    if _extent(main, probe.points) > 0.95:
        raise ValueError("主机位主体缺少边距或已裁切，请先调用 fit_main 修正观察点")
    probe.check(main, probe.start)
    views = []
    used = [main.eye]
    for name, raw in zip(("侧景", "次景"), cameras[:2], strict=True):
        camera = probe.still(Camera.model_validate(raw), used)
        used.append(camera.eye)
        views.append(View(name=name, camera=camera))
    return Shots(main="主景", views=views, tracks=_tracks(probe, Camera.model_validate(cameras[2])))


def inspect_world(spec: Record, ids: list[str], shots: Shots) -> Record:
    """复查三机位、七个关键帧及三个位置上的八向转身；开放水域与天空单独记账。"""
    p = _Probe(spec, ids)
    issues: list[str] = []
    views = []
    frames = []
    turns = []
    for name, cam in [(shots.main, p.scene.camera), *((v.name, v.camera) for v in shots.views)]:
        view = {"name": name, **p.measure(cam, p.start)}
        views.append(view)
        if _extent(cam, p.points) >= 1:
            issues.append(f"{name}主体出框")
        if view["pixels"] < 32 or view["visibility"] < 0.48:
            issues.append(f"{name}主体被遮挡或过小")
    max_move = 0.0
    for i in _sample_frames(p.frames):
        t = p.scene.time + i / p.fps
        camera = _camera_at(p.scene.camera, shots.tracks, i)
        pose = deform_geometry(p.scene, p.rest, t)
        actual = pose.triangles[p.mask].reshape(-1, 3)
        max_move = max(max_move, float(np.linalg.norm(actual - p.points, axis=1).max()))
        row = {"frame": i, **p.measure(camera, pose)}
        frames.append(row)
        if _extent(camera, actual) >= 1:
            issues.append(f"第{i}帧主体出框")
        if row["pixels"] < 32 or row["visibility"] < 0.48:
            issues.append(f"第{i}帧主体被遮挡或过小")
        if i not in (0, p.frames // 2, p.frames - 1):
            continue
        dx, dy, dz = np.subtract(camera.target, camera.eye)
        for deg in range(0, 360, 45):
            co, si = cos(radians(deg)), sin(radians(deg))
            target = np.add(camera.eye, [co * dx - si * dz, dy, si * dx + co * dz]).tolist()
            facing = camera.model_copy(update={"target": target})
            m = p.measure(facing, pose, panorama=True)
            turns.append({"frame": i, "yaw": deg, **m})
    empty = sum(r["visible"] == 0 for r in turns)
    water = sum(r["visible"] == 0 and r["water"] > 0 for r in turns)
    blocked = sum(r["dominance"] > 0.96 for r in turns)
    if blocked:
        issues.append(f"{blocked}个方向几乎被单一物件占满，检查近处障碍")
    # 空区是证据而非绝对失败条件。留白是否合理由主任务对照题意判断。
    return {
        "issues": issues,
        "metrics": {
            "views": views,
            "frames": frames,
            "turns": turns,
            "emptyViews": empty,
            "openWater": water,
            "skyOnly": empty - water,
            "blockedViews": blocked,
            "maxSubjectDisplacement": round(max_move, 6),
        },
    }
