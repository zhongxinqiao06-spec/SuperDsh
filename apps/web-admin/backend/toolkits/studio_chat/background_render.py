"""从同版候选生成有界 CPU 短片。每批只传引用和摘要，不把本地路径交给模型。"""

from pathlib import Path
from typing import cast

from app.infrastructure.errors import DomainError
from toolkits.studio_chat.interaction_candidate import (
    audit_interaction,
    make_interaction,
    preview_interaction,
)
from toolkits.studio_chat.motion import audit_motion, editable
from toolkits.studio_chat.scene_mesh_cache import geometry_cache
from toolkits.studio_chat.video import render_source, rgb_frame
from toolkits.studio_chat.video_codec import encode_movie
from toolkits.studio_chat.video_timeline import parse_timeline, project_frame, validate_timeline
from toolkits.studio_chat.workspace import Workspace, encode, sha


def _camera_tracks(cameras: list[dict], frames: int) -> list[dict]:
    """依照已复核机位依次巡游，末帧回首机位。单镜头仅沿自身视线平滑推进。"""
    first = cameras[0]
    if len(cameras) == 1:
        end = [a + (b - a) * 0.08 for a, b in zip(first["eye"], first["target"], strict=True)]
        return [
            {
                "target": "camera",
                "property": "eye",
                "easing": "smooth",
                "keys": [[0, *first["eye"]], [frames - 1, *end]],
            }
        ]
    if len(cameras) < 3 or frames <= len(cameras):
        raise ValueError("巡游需至少三个机位，且总帧数须大于机位数")
    tracks = []
    for prop in ("eye", "target", "fov"):
        keys = []
        for index, camera in enumerate([*cameras, first]):
            values = [camera[prop]] if prop == "fov" else camera[prop]
            keys.append([round((frames - 1) * index / len(cameras)), *values])
        if any(key[1:] != keys[0][1:] for key in keys):
            tracks.append({"target": "camera", "property": prop, "easing": "spline", "keys": keys})
    return tracks


def build_recipe(space: Workspace, source: dict, seconds: int, fps: int) -> dict:
    """从冻结记录读取尺寸、对象和动作。禁止传入任意工程、文件路径或替换机位。"""
    kind, ref = source["kind"], source["ref"]
    frames = seconds * fps
    old: dict = {}
    cameras: list[dict] = []
    parent = ref
    if kind == "interaction":
        _, project = preview_interaction(space, ref, source["sha256"])
        cameras = [v["camera"] for v in cast(list[dict], project["views"])]
        old = cast(dict, project.get("movie", {})).get("timeline", {})
        parent = source["parentRef"]
    elif kind == "video":
        movie = space.get(ref, "video")
        if sha(space.read(str(movie["mp4"]))) != source["sha256"]:
            raise DomainError(409, "短片摘要不匹配")
        old = cast(dict, movie["timeline"])
        parent = movie["parentRef"]
    elif kind != "scene" or sha(space.preview(parent)) != source["sha256"]:
        raise DomainError(409, "请先选择通过复核的场景、视频或漫游")
    record = space.get(parent, "image")
    draft = space.get(str(record["draftRef"]), "draft")
    document = editable(space, record)
    spec = cast(dict, document["spec"])
    if kind == "scene":
        cameras = [spec["camera"]]
    tracks = _camera_tracks(cameras, frames) if cameras else []
    for track in old.get("tracks", []):
        if cameras and track["target"] == "camera":
            continue
        keys = [
            [round(key[0] * (frames - 1) / (old["frames"] - 1)), *key[1:]] for key in track["keys"]
        ]
        if len({key[0] for key in keys}) != len(keys):
            raise ValueError("压缩后关键帧发生重叠，请增加时长或帧率")
        tracks.append({**track, "keys": keys})
    timeline = validate_timeline(
        {
            "width": draft["width"],
            "height": draft["height"],
            "frames": frames,
            "fps": fps,
            "tracks": tracks,
            "toneHz": old.get("toneHz"),
            "useMotions": old.get("useMotions", bool(spec.get("motions"))),
        }
    )
    project_frame(document, parse_timeline(timeline), 0)
    return {"parent": parent, "source": ref, "inputDigest": source["sha256"], "timeline": timeline}


def cache_space(space: Workspace, job: str, digest: str) -> Workspace:
    """缓存按会话、任务及配方三重隔开，不能误删候选或其它并发任务。"""
    return Workspace(space.root, sha(encode([space.directory.name, job, digest])))


def _finish(
    space: Workspace, cache: Workspace, recipe: dict, keys: list[str], directory: str
) -> dict:
    timeline = recipe["timeline"]
    track = parse_timeline(timeline)
    if len(keys) != track.frames:
        raise DomainError(409, "短片帧数与计划不一致")
    pixels = (rgb_frame(cache.read(key), track) for key in keys)
    data = encode_movie(pixels, track, directory, timeout=120)
    parent = recipe["parent"]
    movie = space.put(
        "video",
        {
            "parentRef": parent,
            "draftRef": space.get(parent, "image")["draftRef"],
            "timeline": timeline,
            "mp4": space.store(data, "mp4"),
        },
    )
    result: dict = {
        "ref": movie,
        "kind": "video",
        "sha256": sha(data),
        "parentRef": parent,
        "width": track.width,
        "height": track.height,
        "frames": track.frames,
        "fps": track.fps,
    }
    if recipe["source"].startswith("interaction_"):
        request = cast(dict, space.get(recipe["source"], "interaction")["request"])
        item = make_interaction(space, {**request, "movieRef": movie})
        _, _, _, report = audit_interaction(space, str(item["ref"]), directory)
        if report["videoSha256"] != sha(data) or cast(int, report["views"]) < 3:
            raise DomainError(409, "漫游包与短片的版本不一致")
        result.update(
            {k: item[k] for k in ("ref", "sha256", "views", "hasVideo", "movieRef")},
            kind="interaction",
        )
    else:
        _, _, _, report = audit_motion(space, movie, directory)
    if report.get("passed") is not True or report.get("sourceReopened") is not True:
        raise DomainError(422, "机位或短片复核未通过，请调整源稿后重新制作")
    return {**result, "checked": True, "issues": []}


def run_batch(payload: dict[str, object], directory: str) -> dict[str, object]:
    """在受管进程中分批重新投影。编码前校验每帧摘要，再独立解码抽帧和重开源稿。"""
    space = Workspace(Path(str(payload["root"])), str(payload["scope"]))
    recipe = cast(dict, payload["recipe"])
    digest = sha(encode(recipe))
    if digest != payload["digest"]:
        raise DomainError(409, "制作方案已变化")
    cache = cache_space(space, str(payload["job"]), digest)
    keys = cast(list[str], payload["keys"])
    track = parse_timeline(recipe["timeline"])
    try:
        with geometry_cache():
            if len(keys) == track.frames:
                return {"candidate": _finish(space, cache, recipe, keys, directory)}
            doc = editable(space, space.get(recipe["parent"], "image"))
            batch = []
            for index in range(len(keys), min(len(keys) + 6, track.frames)):
                png = render_source(project_frame(doc, track, index))
                batch.append(cache.store(png, "png"))
            return {"batch": batch}
    except ValueError as exc:
        raise DomainError(422, "无法完成短片，请检查源稿动作、机位和画幅") from exc
