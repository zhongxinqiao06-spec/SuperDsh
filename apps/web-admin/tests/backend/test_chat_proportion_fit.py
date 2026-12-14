"""比例求解需要同时保护轴向、切面、接点和身份，不按缺陷总数单独放行。"""

import json
from copy import deepcopy

import numpy as np
import pytest

from toolkits.studio_chat.craft_core_check import measure_core
from toolkits.studio_chat.craft_proportion_fit import _protected, _solve, fit_proportions
from toolkits.studio_chat.craft_targets import Structure
from toolkits.studio_chat.creative_session import CreativeSession, Record
from toolkits.studio_chat.scene_geometry import _rotation, prepare_rest
from toolkits.studio_chat.workspace import sha


def _model() -> tuple[Record, Record, Structure]:
    scene: Record = {
        "width": 192,
        "height": 112,
        "camera": {"eye": [0, 0, 8], "target": [0, 0, 0]},
        "materials": [{"id": "ink", "color": "#556677"}],
        "meshes": [{"id": "block", "type": "box"}],
        "objects": [
            {
                "id": "trunk",
                "mesh": "block",
                "material": "ink",
                "position": [-1, 0, 0],
                "scale": [2, 1, 2],
            },
            {"id": "cap", "mesh": "block", "material": "ink", "position": [-1, 1, 0]},
        ],
    }
    plan = {
        "members": [
            {"id": "trunk", "tier": "core", "joint": "free", "show": True, "shape": "等边块"},
            {
                "id": "cap",
                "tier": "detail",
                "joint": "touch",
                "parent": "trunk",
                "show": True,
                "shape": "附件",
            },
        ]
    }
    design = Structure.model_validate(
        {
            "forms": [
                {
                    "id": "trunk",
                    "axis": [0, 1, 0],
                    "kind": "free",
                    "size": [1, 1, 1],
                    "sections": [[0.1, 1], [0.5, 1], [0.9, 1]],
                    "cavity": "none",
                }
            ],
            "branches": [],
            "supports": [],
        }
    )
    return scene, plan, design


def test_true_envelope_and_attachment_pivot() -> None:
    data: dict[str, bytes] = {}
    task = CreativeSession("尺寸测试", lambda _: {}, journal=data.__setitem__)
    scene, plan, targets = _model()
    original = deepcopy(scene)
    candidate = fit_proportions(task, [20, 10, 160, 90], scene, plan, targets)
    assert scene == original
    note = json.loads(data["proportion-fit.json"])
    assert note["adopted"] and note["after"] == 0 and note["before"] == 1
    assert sha(data["proportion-original.json"]) == note["original"]
    assert not measure_core(candidate, plan, targets)["issues"]
    assert candidate["objects"][0]["scale"] == pytest.approx([2, 2, 2])
    assert candidate["objects"][1]["position"] == pytest.approx([-1, 1.5, 0])
    assert candidate["meshes"] == scene["meshes"]


@pytest.mark.parametrize("angles", [[0, 0, 0], [0, 90, 0], [8, 23, 5]])
def test_local_axes_world_extrema(angles: list[float]) -> None:
    scene, _, _ = _model()
    rot = _rotation(angles).astype(float)
    rest = prepare_rest(scene)[1]
    local = rest.triangles[rest.owner == 0].reshape(-1, 3) + [1, 0, 0]
    desired = np.ptp((local * [0.7, 1.7, 1.2]) @ rot.T, axis=0)
    result = _solve(local @ rot.T, rot, desired)
    assert result == pytest.approx([0.7, 1.7, 1.2], abs=1e-5)


@pytest.mark.parametrize(
    "defect", ["angle", "cavity", "section", "identity", "semantic", "load", "joints", "core"]
)
def test_hiding_one_error_with_another_is_not_a_fix(defect: str) -> None:
    scene, plan, targets = _model()
    original = measure_core(scene, plan, targets)
    candidate = deepcopy(original)
    candidate["issues"] = []
    row = candidate["forms"][0]
    row["sizeRatio"] = [1, 1, 1]
    assert _protected(original, candidate)
    if defect == "section":
        row["sections"][1]["actual"] = 0.1
    elif defect == "angle":
        row["axis"]["angle"] = 69
    elif defect == "cavity":
        candidate["issues"] = ["未测得正轴开口凹腔"]
    elif defect in {"semantic", "load", "joints"}:
        candidate[defect]["issues"].append("接点丢失")
    else:
        candidate[defect] = {}
    assert not _protected(original, candidate)
