"""无题材标识的组合摆件，验证局部旋转、支撑面和可选天穹。"""

from copy import deepcopy

import numpy as np

from toolkits.studio_chat.still_stage import solve_still
from toolkits.studio_chat.world_webgl import celestial_viewer


def test_rigid_still() -> None:
    def item(name: str, p: list[float], size: float = 1.0) -> dict:
        return {"id": name, "mesh": "round", "material": "mat", "position": p, "scale": [size] * 3}

    camera = {"eye": [0, 1, 8], "target": [0, 1, 0], "fov": 38}
    original = {
        "width": 960,
        "height": 540,
        "materials": [{"id": "mat", "color": "#999999"}],
        "meshes": [
            {"id": "round", "type": "sphere", "segments": 24},
            {"id": "loop", "type": "torus", "tube": 0.1},
        ],
        "objects": [
            item("stage", [0, -2, 0], 4),
            item("base", [0, 1, 0]),
            item("cap", [0, 1.6, 0]),
            item("pointer", [0.6, 1.6, 0], 0.24),
            item("orb", [0, 0, 0]),
            {**item("orbit", [0, 0, 0], 2), "mesh": "loop"},
        ],
        "camera": camera,
        "light": {"direction": [1, 2, 3]},
    }
    unchanged = deepcopy(original)
    plan = {
        "rods": [],
        "attach": [],
        "tilt": {"pivot": "cap", "group": ["cap", "pointer"], "angles": [0, 0, 90]},
        "surface": "stage",
        "grounded": [],
        "scatter": [],
        "stars": [],
        "seats": [{"members": ["base", "cap", "pointer"], "feet": ["base"]}],
        "cosmos": {
            "zenith": "#111133",
            "horizon": "#221122",
            "nebula": "#557788",
            "dust": "#445599",
            "density": 0.4,
        },
        "planet": {
            "body": "orb",
            "annulus": "orbit",
            "position": [1, 1, -4],
            "rotation": [4, 7, 9],
        },
        "views": [{"name": "整体", "include": ["cap", "base"], "camera": camera}],
    }
    spec, views = solve_still(original, plan)
    points = {p["id"]: np.asarray(p["position"]) for p in spec["objects"]}
    assert original == unchanged
    assert np.allclose(points["base"], [0, 0.5, 0], atol=1e-5)
    assert np.allclose(points["pointer"] - points["cap"], [0, 0.6, 0], atol=1e-5)
    assert np.allclose(points["orb"], points["orbit"])
    offline = celestial_viewer("摆件", spec, views, plan)
    assert b'"sky":{' in offline and b"<script src=" not in offline
