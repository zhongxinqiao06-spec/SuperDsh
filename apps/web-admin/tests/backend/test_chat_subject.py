"""经真实装配、测量与三视渲染验证主体验收边界。仅对模型传输使用合成答复。"""

import json

import pytest

from toolkits.studio_chat import autonomous, craft
from toolkits.studio_chat.craft_design import Lens
from toolkits.studio_chat.craft_subject import SubjectRejected, build_subject
from toolkits.studio_chat.creative_session import CreativeSession, Record
from toolkits.studio_chat.workspace import sha


def _lens() -> Lens:
    return Lens.model_validate(
        dict(
            title="独立验收",
            concept="光滑的球",
            rect=[440, 190, 760, 510],
            silhouette="圆形",
            form="assembly",
            motion="rigid",
            horizonY=350,
            groundY=610,
            fov=45,
            sky="#111222",
            horizon="#557799",
            fog="#445566",
            extinction=0,
            ambient=0.3,
            sun={"direction": [1, 1, 0]},
            bloom=0,
            ground="water",
            floorColor="#554433",
            wave=0,
            reflection=0,
        )
    )


def _plan() -> Record:
    return {
        "members": [
            {
                "id": "primary",
                "shape": "球体",
                "show": True,
                "profile": "volume",
                "tier": "core",
                "faces": 880,
            }
        ],
        "proportions": "等径",
    }


def _targets() -> Record:
    return {
        "forms": [
            {
                "id": "primary",
                "axis": [0, 1, 0],
                "size": [120, 120, 120],
                "kind": "free",
                "sections": [[0.1, 0.6], [0.5, 1], [0.9, 0.6]],
                "cavity": "none",
            }
        ],
        "supports": [],
        "branches": [],
    }


def _expectations() -> Record:
    return {
        "roles": [{"id": "solid", "feature": "一个完整实心体", "count": 1, "core": True}],
        "relations": [],
        "ratios": [
            {"left": "solid", "dim": "max", "right": "solid", "ref": "min", "low": 1, "high": 1.1}
        ],
    }


def _review() -> Record:
    return {
        "bindings": {"solid": ["primary"]},
        "checks": {
            "anatomy": "单个完整件",
            "proportions": "各向等径",
            "branches": "无需分叉",
            "support": "悬空独立",
            "openings": "实心无孔",
        },
        "defects": [],
        "passed": True,
    }


def _solid(kind: str = "sphere", color: str = "#778899") -> Record:
    return {
        "materials": [{"id": "ink", "color": color}],
        "pieces": [
            {
                "id": "primary",
                "kind": kind,
                "at": [600, 350, 0],
                "size": [200, 200, 200] if kind == "sphere" else [400, 100, 100],
                "material": "ink",
            }
        ],
    }


def _vote(ok: bool = True) -> Record:
    return {
        "visible": {"primary": [0, 1, 2]},
        "observations": ["0、1、2 有完整外形"],
        "defects": [] if ok else ["0 号机位轮廓不对"],
        "passed": ok,
    }


def _task(
    *answers: Record, budget: int = 22
) -> tuple[CreativeSession, dict[str, bytes], list[Record]]:
    queue = iter(answers)
    archive: dict[str, bytes] = {}
    payloads: list[Record] = []

    def send(request: Record) -> Record:
        payloads.append(request)
        return {
            "model": "deepseek-flash",
            "choices": [{"finish_reason": "stop", "message": {"content": json.dumps(next(queue))}}],
        }

    return (
        CreativeSession("一颗球", send, journal=archive.__setitem__, budget=budget),
        archive,
        payloads,
    )


def test_rebuild_from_slices_and_views() -> None:
    task, files, requests = _task(
        _expectations(), _plan(), _targets(), _review(), _solid("box"), _vote(), _solid(), _vote()
    )
    accepted = build_subject(task, _lens())
    accepted.verify()
    receipt = accepted.decision
    assert task.calls == 8 and receipt["selected"] == 2
    assert receipt["preflight"] == sha(files["structure-decision.json"])
    assert receipt["targets"] == sha(files["subject-contract.json"])
    assert receipt["scene"] == sha(files["subject-2-scene.json"])
    assert receipt["design"] == sha(files["subject-2-design.json"])
    first, second = receipt["attempts"]
    assert not first["passed"] and first["model"]["passed"]
    assert any("截面" in s for s in first["issues"])
    assert second["passed"] and first["pictures"] != second["pictures"]
    content = requests[6]["messages"][1]["content"]
    assert len([v for v in content if v["type"] == "image_url"]) == 3
    details = json.loads(content[0]["text"])["上次未通过，按测量重做主体"]
    assert details["必须解决"] == first["issues"] and details["测量偏差"] == first["measurements"]
    assert any("控制点" in key for key in details)
    assert all("上次未通过" not in str(requests[i]) for i in (5, 7))
    accepted.spec["objects"][0]["position"][0] += 1
    with pytest.raises(ValueError, match="不一致"):
        accepted.verify()


def test_corrected_dimensions_reach_first_mesh_and_real_projections() -> None:
    bad = _targets()
    bad["forms"][0]["size"] = [210, 120, 120]
    task, files, requests = _task(
        _expectations(),
        _plan(),
        bad,
        _review(),
        {"forms": _targets()["forms"]},
        _review(),
        _solid(),
        _vote(),
    )
    accepted = build_subject(task, _lens())
    accepted.verify()
    assert task.calls == 8
    assert json.loads(files["structure-initial-targets.json"])["forms"][0]["size"] == [
        210,
        120,
        120,
    ]
    final = json.loads(files["core-targets.json"])
    assert final["forms"][0]["size"] == [120, 120, 120]
    assert json.loads(requests[6]["messages"][1]["content"])["核心件验收约束"] == final
    assert len([f for f in files if f.startswith("subject-1-view-")]) == 3
    labels = list(files)
    assert (
        labels.index("structure-verdict-2.json")
        < labels.index("subject-contract.json")
        < labels.index("subject-1-sculpt-1.json")
    )
    assert json.loads(files["structure-decision.json"])["contract"] == accepted.decision["targets"]


def test_review_veto_and_material_only_retry_do_not_create_approval() -> None:
    task, files, _ = _task(
        _expectations(),
        _plan(),
        _targets(),
        _review(),
        _solid(),
        _vote(False),
        _solid(color="#abcdef"),
    )
    with pytest.raises(SubjectRejected) as error:
        build_subject(task, _lens())
    receipt = error.value.receipt
    assert not receipt["environmentStarted"] and not receipt["published"]
    assert receipt["attempts"][0]["issues"] == ["0 号机位轮廓不对"]
    assert "几何没有变化" in receipt["attempts"][1]["issues"][0]
    assert task.calls == 7 and "subject-2-core-review-1.json" not in files
    task.save("after", {})
    assert "after.json" in files


@pytest.mark.parametrize("rounds", [None, 1, 2])
def test_production_entry_never_runs_environment_on_denial(
    monkeypatch: pytest.MonkeyPatch, rounds: int | None
) -> None:
    def blocked(*args: object, **kwargs: object) -> None:
        pytest.fail("主体验收前触发后续制作")

    for module, name in (
        (craft, "choreograph"),
        (craft, "layout"),
        (autonomous, "compose"),
        (autonomous, "direct"),
        (autonomous, "produce"),
    ):
        monkeypatch.setattr(module, name, blocked)
    task, files, _ = _task(
        _lens().model_dump(),
        _expectations(),
        _plan(),
        _targets(),
        _review(),
        _solid("box"),
        _vote(),
        _solid("box"),
        _solid("box"),
        budget=12,
    )
    with pytest.raises(SubjectRejected):
        autonomous.create_experience(task, rounds=rounds)
    stop = json.loads(files["subject-decision.json"])
    assert stop["status"] == "subject_rejected" and not stop["environmentStarted"]
    assert len(stop["attempts"]) == (rounds or 1) + 1
    assert set(files).isdisjoint({"moving.json", "chosen.json", "experience.json", "master.png"})


@pytest.mark.parametrize("rounds", [True, 0, -1, 5])
def test_invalid_limit_before_model(rounds: int) -> None:
    task, _, _ = _task()
    with pytest.raises(ValueError, match="重做次数"):
        autonomous.create_experience(task, rounds=rounds)
    assert task.calls == 0


def test_no_budget_no_output_and_no_scene_work() -> None:
    task, files, _ = _task(budget=3)
    with pytest.raises(SubjectRejected) as error:
        build_subject(task, _lens())
    assert not error.value.receipt["attempts"] and task.calls == 0
    assert set(files) == {"subject-decision.json"}


def test_malformed_rebuild_rejected_without_fake_preview() -> None:
    task, files, _ = _task(_expectations(), _plan(), _targets(), _review(), {}, {}, {}, {}, {}, {})
    with pytest.raises(SubjectRejected) as error:
        build_subject(task, _lens())
    assert len(error.value.receipt["attempts"]) == 2
    assert all(a["model"] is None for a in error.value.receipt["attempts"])
    assert not any(f.endswith(".png") for f in files)


def test_transport_failure_is_not_a_geometry_failure() -> None:
    task, files, _ = _task(_expectations(), _plan(), _targets(), _review(), _solid())
    send = task.send_once

    def unreliable(request: Record) -> Record:
        if task.calls == 6:
            raise TimeoutError("断线")
        return send(request)

    task.send_once = unreliable
    journal = task.journal
    with pytest.raises(TimeoutError):
        build_subject(task, _lens())
    assert task.calls == 6 and task.journal is journal and "subject-decision.json" not in files


def test_passed_but_no_environment_budget() -> None:
    task, files, _ = _task(
        _lens().model_dump(),
        _expectations(),
        _plan(),
        _targets(),
        _review(),
        _solid(),
        _vote(),
        budget=7,
    )
    with pytest.raises(ValueError, match="剩余预算"):
        autonomous.create_experience(task)
    assert json.loads(files["subject-decision.json"])["passed"]
    assert not json.loads(files["budget-stop.json"])["environmentStarted"]
    assert "space.json" not in files
