"""同场景的多机位导演、逐帧动画与离线交互。模型只能指定相机和白名单轨道。"""

from math import atan, degrees, radians, tan
from tempfile import TemporaryDirectory

import numpy as np
from pydantic import BaseModel, ConfigDict, Field

from toolkits.studio_chat.art_projection import Projection
from toolkits.studio_chat.creative_session import CreativeSession, InvalidCandidate, Record
from toolkits.studio_chat.interaction import build_interaction, check_interaction
from toolkits.studio_chat.scene import render_scene, scene_report, validate_scene
from toolkits.studio_chat.scene_geometry import Camera, prepare_rest
from toolkits.studio_chat.scene_motion import deform_geometry
from toolkits.studio_chat.video import render_video, review_video, sample_video
from toolkits.studio_chat.video_timeline import Track, parse_timeline, project_frame
from toolkits.studio_chat.workspace import encode, sha
from toolkits.studio_chat.world_film import Rasterize, render_webgl_film

_SHOTS = """
你是摄影指导。根据主画面和真实工程世界坐标，设计两台不同辅助机位和一条3秒的连续摄影轨道。
只输出 {main:主机位短名,views:[{name:机位短名,camera:{eye:[x,y,z],target:[x,y,z],fov:20~95}},另一项],tracks:[{target:"camera",property:"eye",easing:"spline",keys:[[0,x,y,z],[30,x,y,z],[59,x,y,z]]}]}。
辅助机位可取斜侧、近景、低角度；保持主体清晰可见，不要被前景遮挡或没入水中，三台名字均不同。不要直接穿越楼面或地面。所有坐标均为真实世界位置。
连续镜头从主机位出发，明显平移、推进并伴随视线跟随。动画20 fps，共60帧。必须有camera.eye轨道，可加camera的target轨道，均用spline。不要把相机轨道误写为camera.eye字符串。
合适时可另加独立部件的转动，target写object:现有ID、property写rotation、easing写linear或smooth，keys为[帧号,rx,ry,rz]，从物件原有角度开始。不可拆散联接部件。
所有轨道必须从第0帧覆盖至第59帧。粒子、水面和光点随时间自动变化。无需返回任何宽高或时间线头字段。
"""


class View(BaseModel):
    """相机名称和投影参数。"""

    model_config = ConfigDict(strict=True, extra="forbid", str_strip_whitespace=True)
    name: str = Field(min_length=1, max_length=40)
    camera: Camera


class Shots(BaseModel):
    """辅助机位与摄影轨道共用所选工程的世界坐标。"""

    model_config = ConfigDict(strict=True, extra="forbid", str_strip_whitespace=True)
    main: str = Field(min_length=1, max_length=40)
    views: list[View] = Field(min_length=2, max_length=2)
    tracks: list[Track] = Field(min_length=1, max_length=8)


def _film(spec: Record, shots: Shots) -> tuple[Record, Record]:
    moving = bool(spec.get("motions"))
    timeline: Record = {
        "width": 864 if moving else 768,
        "height": 504 if moving else 448,
        "frames": 72 if moving else 60,
        "fps": 24 if moving else 20,
        "tracks": [track.model_dump() for track in shots.tracks],
    }
    source = {
        "action": "scene",
        "spec": validate_scene(
            {**spec, "width": timeline["width"], "height": timeline["height"], "samples": 1}
        ),
    }
    return source, timeline


def check_shots(project: Record, shots: Shots) -> None:
    """检查水位与镜头连续性，实际计算机位和首中末帧的主要几何可见性。"""
    spec = project["spec"]
    source, timeline = _film(spec, shots)
    parsed = parse_timeline(timeline)
    names = {shots.main, *(view.name for view in shots.views)}
    positions = {tuple(spec["camera"]["eye"]), *(tuple(view.camera.eye) for view in shots.views)}
    if len(names) != 3 or len(positions) != 3:
        raise ValueError("需要三个不同的机位名称和位置")
    if not any(
        t.target == "camera" and t.property == "eye" and len({tuple(k[1:]) for k in t.keys}) > 1
        for t in shots.tracks
    ):
        raise ValueError("必须有实际移动的相机 eye 轨道")
    if any(t.target != "camera" and t.property != "rotation" for t in shots.tracks):
        raise ValueError("物体只可绕原轴旋转")
    main = {item[7:] for item in project["locked"] if item.startswith("object:")}
    arrays = tuple(item[6:] + "." for item in project["locked"] if item.startswith("array:"))
    water = spec.get("effects", {}).get("water")

    def check(proposal: Record, label: str) -> None:
        if water and proposal["camera"]["eye"][1] <= water["level"]:
            raise ValueError(label + "相机进入水下")
        report = scene_report({**proposal, "width": 192, "height": 112, "samples": 1})
        items = report["objects"]
        assert isinstance(items, list)
        if (main or arrays) and sum(
            row["visiblePixels"]
            for row in items
            if row["id"] in main or row["id"].startswith(arrays)
        ) < 32:
            raise ValueError(label + "主体被遮挡或出框，缩小与主相机的位移差")

        if spec.get("motions"):
            visible = [row for row in items if row["id"] in main and row["visiblePixels"] > 0]
            if any(row["touchesFrame"] for row in visible):
                raise ValueError(label + "主体出框，拉远机位并瞄准主体中心")

    if spec.get("motions") and any(t.target != "camera" for t in shots.tracks):
        raise ValueError("主体已绑定骨架，只能写相机轨道")
    for view in shots.views:
        check({**spec, "camera": view.camera.model_dump()}, view.name)
    for index in range(parsed.frames):
        frame = project_frame(source, parsed, index)["spec"]
        assert isinstance(frame, dict)
        camera = Camera.model_validate(frame["camera"])
        if camera.eye == camera.target or (water and camera.eye[1] <= water["level"]):
            raise ValueError("无效相机轨道")
        if index % (parsed.frames // 6) == 0 or index == parsed.frames - 1:
            check(frame, f"第{index}帧")


def _headroom(project: Record, candidate: Shots) -> Shots:
    """出框返修后按可见包围框留出安全边距。全片只用一个视场角，避免逐帧缩放抽动。"""
    spec = project["spec"]
    if not spec.get("motions") or any(t.property == "fov" for t in candidate.tracks):
        return candidate
    main = {item[7:] for item in project["locked"] if item.startswith("object:")}
    prefixes = tuple(item[6:] + "." for item in project["locked"] if item.startswith("array:"))
    src, raw = _film(spec, candidate)
    track = parse_timeline(raw)
    extent = 0.0
    for i in [*range(0, track.frames, max(1, track.frames // 6)), track.frames - 1]:
        scene = project_frame(src, track, i)["spec"]
        assert isinstance(scene, dict)
        objects = scene_report({**scene, "width": 192, "height": 112, "samples": 1})["objects"]
        assert isinstance(objects, list)
        for item in objects:
            if not item["bounds"] or (
                item["id"] not in main and not item["id"].startswith(prefixes)
            ):
                continue
            x, y, w, h = item["bounds"]
            extent = max(extent, 1 - min(x, 192 - x - w) / 96, 1 - min(y, 112 - y - h) / 56)
    if extent <= 0.90:
        return candidate
    base = spec["camera"]["fov"]
    needed = min(95, degrees(2 * atan(tan(radians(base) * 0.5) * extent / 0.9)))
    fixed = candidate.model_copy(deep=True)
    fixed.tracks.append(
        Track(
            target="camera", property="fov", keys=[[0.0, needed], [float(track.frames - 1), needed]]
        )
    )
    check_shots(project, fixed)
    return fixed


def _fit_projection(project: Record, candidate: Shots) -> Shots:
    """先在真实视锥内求取各机位视场角。轨迹只加一个恒定角度差，保留关键帧间的运动。"""
    spec = project["spec"]
    if not spec.get("motions") or any(t.target != "camera" for t in candidate.tracks):
        return candidate
    scene, rest = prepare_rest(spec)
    _, raw = _film(spec, candidate)
    parsed = parse_timeline(raw)
    main = {item[7:] for item in project["locked"] if item.startswith("object:")}
    prefixes = tuple(item[6:] + "." for item in project["locked"] if item.startswith("array:"))
    selected = np.array([o.id in main or o.id.startswith(prefixes) for o in scene.objects])
    mask = selected[rest.owner]
    if not mask.any():
        return candidate

    def needed(camera: Camera, points: np.ndarray) -> float:
        plane = Projection(camera)
        xyz = (points - plane.eye) @ plane.axes
        if np.min(xyz[:, 2]) <= 0.015:
            raise ValueError("主体越过摄影机近裁切面")
        # 直接使用投影前的全部主体顶点，屏幕裁剪或遮挡后的可见框无法推断丢失部分。
        # 下列两轴分别按 12:7 画幅和九成安全框计算所需的垂直半视角。
        radius = np.max(np.abs(xyz[:, :2]) * [7 / 12, 1] / xyz[:, 2:])
        angle = degrees(2 * atan(float(radius) / 0.90))
        if angle > 95:
            raise ValueError("所需视角超过摄影范围")
        return angle

    fixed = candidate.model_copy(deep=True)
    first = deform_geometry(scene, rest, scene.time).triangles[mask].reshape(-1, 3)
    for view in fixed.views:
        view.camera.fov = max(view.camera.fov, needed(view.camera, first))
    delta = 0.0
    # 在单帧内复用静态网格，不保存整段动画或渲染结果。所有帧均计入视场角上界。
    for i in range(parsed.frames):
        camera = scene.camera.model_copy(deep=True)
        for track in parsed.tracks:
            value = track.at(i)
            setattr(camera, track.property, value[0] if track.property == "fov" else value)
        pose = deform_geometry(scene, rest, scene.time + i / parsed.fps)
        delta = max(delta, needed(camera, pose.triangles[mask].reshape(-1, 3)) - camera.fov)
    if delta <= 0:
        return fixed
    zoom = next((t for t in fixed.tracks if t.property == "fov"), None)
    if zoom is None:
        fixed_angle = scene.camera.fov + delta
        fixed.tracks.append(
            Track(
                target="camera",
                property="fov",
                keys=[[0.0, fixed_angle], [parsed.frames - 1.0, fixed_angle]],
            )
        )
    else:
        zoom.keys = [[time, angle + delta] for time, angle in zoom.keys]
    return Shots.model_validate(fixed.model_dump())


def fit_cameras(project: Record, original: Shots) -> tuple[Shots, float]:
    """尽量保留模型轨迹。先独立修复视场角，仍有遮挡时再向主镜头等比收敛。"""
    anchor = Camera.model_validate(project["spec"]["camera"])
    for factor in (1.0, 0.84, 0.68, 0.52, 0.36, 0.24, 0.12):

        def blend(start: list[float], end: list[float], ratio: float = factor) -> list[float]:
            if ratio == 1.0:
                return list(end)
            return [a + (b - a) * ratio for a, b in zip(start, end, strict=True)]

        candidate = original.model_copy(deep=True)
        for view in candidate.views:
            view.camera.eye = blend(anchor.eye, view.camera.eye)
            view.camera.target = blend(anchor.target, view.camera.target)
            view.camera.fov = anchor.fov + (view.camera.fov - anchor.fov) * factor
        for track in candidate.tracks:
            if track.target == "camera":
                start = {"eye": anchor.eye, "target": anchor.target, "fov": [anchor.fov]}[
                    track.property
                ]
                track.keys = [[k[0], *blend(start, k[1:])] for k in track.keys]
        try:
            candidate = _fit_projection(project, candidate)
            check_shots(project, candidate)
            candidate = _headroom(project, candidate)
        except ValueError:
            continue
        return candidate, factor
    raise ValueError("无法找到主体完整入画的安全摄影轨迹")


def _parse_shots(data: Record, anchor: Record) -> Shots:
    """仅去除名称与投影均复述主机位的一项。保护原始回执，拒绝擅自裁掉第三台辅助机位。"""
    views = data.get("views")
    if isinstance(views, list) and len(views) == 3:
        main = Camera.model_validate(anchor)
        items = [View.model_validate(v) for v in views]

        def identical(v: View) -> bool:
            return v.name == data.get("main") and bool(
                np.allclose(
                    [*v.camera.eye, *v.camera.target, v.camera.fov],
                    [*main.eye, *main.target, main.fov],
                    rtol=0,
                    atol=1e-6,
                )
            )

        data = {**data, "views": [item.model_dump() for item in items if not identical(item)]}
    return Shots.model_validate(data)


def direct(task: CreativeSession, project: Record) -> Shots:
    """把最终底图和主体坐标交给同一模型。环境只发送统计，不传入临时路径。"""
    spec = project["spec"]
    proposals: list[tuple[int, Shots]] = []
    start = task.calls

    def validate(data: Record) -> None:
        shots = _parse_shots(data, spec["camera"])
        proposals.append((task.calls - start, shots))
        check_shots(project, shots)

    report = scene_report({**spec, "width": 384, "height": 224, "samples": 1})
    items = report["objects"]
    assert isinstance(items, list)
    main = {x[7:] for x in project["locked"] if x.startswith("object:")}
    context = {
        "主相机": spec["camera"],
        "水面": spec.get("effects", {}).get("water"),
        "主体世界包围盒": [
            [obj["id"], obj["worldMin"], obj["worldMax"]] for obj in items if obj["id"] in main
        ][:32],
        "主体角度": {
            obj["id"]: obj.get("rotation", [0, 0, 0])
            for obj in spec["objects"]
            if obj["id"] in main
        },
    }
    guide = _SHOTS
    if spec.get("motions"):
        guide = (
            guide.replace("59", "71")
            .replace("30,x", "36,x")
            .replace("20 fps，共60帧", "24 fps，共72帧")
        )
        guide = (
            guide[: guide.index("合适时")]
            + "本工程主体已有完整的时间骨架，只需要camera的eye和target轨道，帧号0、36、71。保持完整轮廓始终入画。主角处于世界坐标中，注意主镜头实际位置和下列世界包围盒。镜头与主体保持足够距离，推进和横移均要克制，辅助机位注意避开遮挡。"
        )
        context["运动"] = spec["motions"]
    try:
        data = task.ask(
            "camera",
            guide,
            context,
            validate,
            (("定稿主机位", render_scene(spec)),),
            # 预留一次逐件复核及一次格式纠正。已有有效复核意见时不追加投票。
            attempts=max(1, min(4, task.budget - task.calls - 2)),
        )
    except InvalidCandidate:
        # 最后一次可能只有截断 JSON。只重用本轮通过类型校验的候选，仍需完整机位复核。
        for attempt, proposal in reversed(proposals):
            try:
                fitted, ratio = fit_cameras(project, proposal)
            except ValueError:
                continue
            task.save(
                "camera-fit", {"attempt": attempt, "factor": ratio, "shots": fitted.model_dump()}
            )
            return fitted
        raise
    return _parse_shots(data, spec["camera"])


class SampleReview(BaseModel):
    """抽样审片仅提供可定位的缺陷，不能代替时间连续性检查或人工批准。"""

    model_config = ConfigDict(strict=True, extra="forbid", str_strip_whitespace=True)
    observations: str | list[str]
    remaining: list[str | list[str]] = Field(max_length=8)
    blocking: bool


def _sample_issue(row: object) -> object:
    """只接收定义明确的中英文字段，随后按真实解码帧号统一校验。"""
    if isinstance(row, dict):
        for fields in (("帧号", "位置", "问题"), ("frame", "position", "issue")):
            if set(row) == set(fields):
                row = [row[key] for key in fields]
                break
    if isinstance(row, list) and row and type(row[0]) is int:
        return [str(row[0]), *row[1:]]
    return row


def audit_frames(
    task: CreativeSession, frames: list[tuple[int, bytes]], *, interactive: bool = False
) -> Record:
    """将重解码的首、中、尾帧交给同一模型。没有足够重试预算时明确记录未审。"""
    if len(frames) != 3 or not 0 == frames[0][0] < frames[1][0] < frames[2][0]:
        raise ValueError("需要按序提供首中末三帧")
    if task.calls + 4 > task.budget:
        return {"reviewed": False, "reason": "调用预算不足"}

    def validate(data: Record) -> None:
        # 回执保留模型原文。仅对校验视图的帧号统一类型，数字不能混入问题描述。
        issues = data.get("remaining")
        if isinstance(issues, list):
            data = {
                **data,
                "remaining": [_sample_issue(row) for row in issues],
            }
        vote = SampleReview.model_validate(data)
        if vote.blocking and not vote.remaining:
            raise ValueError("阻塞项需要明确位置及理由")
        notes = [vote.observations] if isinstance(vote.observations, str) else vote.observations
        if not 1 <= len(notes) <= 12 or not all(notes) or sum(map(len, notes)) > 900:
            raise ValueError("请用简短文字归纳实际变化")
        for issue in vote.remaining:
            if isinstance(issue, list):
                if not 2 <= len(issue) <= 5 or issue[0] not in {
                    "全局",
                    *(str(index) for index, _ in frames),
                }:
                    raise ValueError("分组意见应按实际抽样帧号和问题文字提交")
                details = issue[1:]
            else:
                details = [issue]
            if any(not item or len(item) > 240 for item in details):
                raise ValueError("每一项需提供简明可定位的问题")

    try:
        result = task.ask(
            "film-audit",
            "你是独立的成片质检员。只根据实际抽样帧检查主体结构、轮廓留白、姿态变化、"
            "前景穿插、光影细节和题意一致性。有参考时严格对照。不得臆测未采样的时间或声轨。"
            "输出 {observations:可证实的变化,remaining:[帧号、位置和问题，至多8项],"
            "blocking:存在严重失真、明显出框或主要题意未达成则为true}。",
            {
                "抽样帧号": [i for i, _ in frames],
                **(
                    {
                        "验收范围": "抽帧来自无界面的离线影片。控件、按键、切换与漫游由独立网页测试，禁止据影片判断有无这些功能。只评影片本身。",
                        "缺陷格式": "remaining 是数组，每项为 [抽样帧号字符串,画面位置字符串,问题字符串]。每项只给一个帧号。",
                    }
                    if interactive
                    else {}
                ),
            },
            validate,
            tuple((f"解码帧 {i}", data) for i, data in frames),
        )
    except InvalidCandidate:
        return {"reviewed": False, "reason": "未得到有效的抽帧意见"}
    return {"reviewed": True, "scope": "samples", **result}


def _supporting_stills(
    task: CreativeSession, project: Record, shots: Shots
) -> list[tuple[str, bytes]]:
    """交付分辨率独立复测辅助镜头。严重遮挡或栅格超限时沿原视差回收，不降分辨率。"""
    from toolkits.studio_chat.craft_readability import probe

    spec = project["spec"]
    scope = project["audit"]
    raw = {**spec, "width": 1152, "height": 672, "samples": 1}
    anchor = Camera.model_validate(spec["camera"])
    ids = set(scope["ids"])
    groups = scope["groups"]
    main = probe(spec, ids, groups)
    pictures = [(shots.main, render_scene(raw))]
    revised = shots.model_copy(deep=True)
    evidence: list[Record] = []
    for view in revised.views:
        requested = view.camera.model_copy(deep=True)
        trials: list[Record] = []
        for factor in (1.0, 0.8, 0.6, 0.4, 0.25, 0.125):
            cam = anchor.model_copy(deep=True)
            cam.eye = [a + (b - a) * factor for a, b in zip(anchor.eye, requested.eye, strict=True)]
            cam.target = [
                a + (b - a) * factor for a, b in zip(anchor.target, requested.target, strict=True)
            ]
            cam.fov = anchor.fov + (requested.fov - anchor.fov) * factor
            if factor == 1:
                cam = requested
            proposal = {**raw, "camera": cam.model_dump()}
            trial: Record = {"factor": factor}
            trials.append(trial)
            try:
                score = probe(proposal, ids, groups)
                trial["visibility"] = score
                if (
                    score["through"] < main["through"] * 0.52
                    or score["score"] < main["score"] * 0.55
                    or score["effective"] < main["effective"] * 0.24
                ):
                    trial["reason"] = "关键特征或主体投影大幅丢失"
                    continue
                if factor != 1:
                    view.camera = cam
                    try:
                        check_shots(project, revised)
                    except ValueError as error:
                        view.camera = requested
                        trial["reason"] = str(error)[:120]
                        continue
                image = render_scene(proposal)
            except ValueError as error:
                if not str(error).startswith("场景过度重叠"):
                    raise
                trial["reason"] = "交付分辨率栅格超限"
                continue
            pictures.append((view.name, image))
            evidence.append(
                {
                    "view": view.name,
                    "requested": requested.model_dump(),
                    "factor": factor,
                    "trials": trials,
                }
            )
            break
        else:
            raise ValueError("无法修复交付机位遮挡或栅格超限")
    task.save("supporting-views", {"views": evidence})
    # 两个候选都真正出图才提交，确保派生的时间线、交互和导演记录一致。
    shots.views = revised.views
    return pictures


def produce(
    task: CreativeSession,
    project: Record,
    shots: Shots,
    *,
    include_movie: bool = True,
    webgl: bool = False,
    rasterize: Rasterize | None = None,
) -> Record:
    """在独立临时目录生成候选并重解码。仅通过技术检查的媒体可进入离线交互稿。"""
    check_shots(project, shots)
    spec = project["spec"]
    pictures = []
    samples = 1
    if "audit" in project and not include_movie:
        pictures = _supporting_stills(task, project, shots)
    cameras = [
        (shots.main, spec["camera"]),
        *((v.name, v.camera.model_dump()) for v in shots.views),
    ]
    if webgl and rasterize is not None and not pictures:
        # 影片、漫游和实拍使用同一套着色器，避免用不同的光照路径复核同一份工程。
        from toolkits.studio_chat.world_film import sample_views

        raw = {**spec, "width": 1152, "height": 672, "samples": 1}
        actual = sample_views(raw, [cam for _, cam in cameras], rasterize)
        pictures = list(zip([name for name, _ in cameras], actual, strict=True))
    # 漫游单独交付时使用单采样和轮廓滤波，避免批量预览占用电影级超采样内存。
    for samples in () if pictures else (4, 1) if include_movie else (1,):
        try:
            pictures = [
                (
                    label,
                    render_scene(
                        {**spec, "camera": camera, "width": 1152, "height": 672, "samples": samples}
                    ),
                )
                for label, camera in cameras
            ]
            break
        except ValueError as error:
            if samples == 1 or "场景过度重叠" not in str(error):
                raise
    for i, (_, image) in enumerate(pictures):
        task.journal(f"view-{i}.png", image)
    source, timeline = _film(spec, shots)
    task.save(
        "cinema",
        {
            "source": source,
            "timeline": timeline,
            "shots": shots.model_dump(),
            "imageSize": [1152, 672],
            "samples": samples,
        },
    )
    movie = None
    video: Record | None = None
    if include_movie:
        movie, video, frames = _encode_clip(task, source, timeline, rasterize=rasterize)
    html = build_interaction(
        project["title"],
        pictures,
        movie,
        scene={**spec, "width": 1152, "height": 672, "samples": samples},
    )
    verification = check_interaction(html)
    if not verification["passed"]:
        raise ValueError("交互作品核验失败")
    task.journal("index.html", html)
    report: Record = {
        "project": sha(encode(spec)),
        "views": {name: sha(data) for name, data in pictures},
        "video": video,
        "interaction": verification,
    }
    if webgl:
        from toolkits.studio_chat.world_webgl import build_world_viewer

        viewer = build_world_viewer(
            project["title"], spec, [v.model_dump() for v in shots.views], html
        )
        task.journal("world.html", viewer)
        report["filmRenderer"] = ("webgl2" if rasterize else "cpu") if include_movie else None
        report["stillRenderer"] = (
            "webgl2" if rasterize and ("audit" not in project or include_movie) else "cpu"
        )
        report["webgl"] = {"file": "world.html", "sha256": sha(viewer), "fallback": "index.html"}
    if include_movie and spec.get("motions"):
        report["sampleReview"] = audit_frames(task, frames, interactive=webgl)
    if "audit" in project:
        from toolkits.studio_chat.craft_verification import verify_delivery

        report["quality"] = verify_delivery(task, project, cameras, pictures)
    task.save("delivery", report)
    return report


def _encode_clip(
    task: CreativeSession, source: Record, timeline: Record, *, rasterize: Rasterize | None = None
) -> tuple[bytes, Record, list[tuple[int, bytes]]]:
    with TemporaryDirectory() as directory:
        movie = (
            render_webgl_film(source, timeline, directory, rasterize)
            if rasterize
            else render_video(source, timeline, directory, timeout=480)
        )
        video = review_video(movie, timeline, directory)
        task.save("video-review", video)
        if not video["passed"]:
            raise ValueError("短片未通过解码核验")
        frames = [
            (i, sample_video(movie, i, directory))
            for i in (0, timeline["frames"] // 2, timeline["frames"] - 1)
        ]
        for i, pixels in frames:
            task.journal(f"frame-{i}.png", pixels)
    task.journal("film.mp4", movie)
    return movie, video, frames
