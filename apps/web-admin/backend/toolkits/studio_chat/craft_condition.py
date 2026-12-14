"""对模型反复提交的翻折参数面做有限的几何恢复，不改变用户输入的原始工程。"""

from copy import deepcopy

import numpy as np

from toolkits.studio_chat.creative_session import Record


def regularize_panels(raw: Record, weight: float) -> Record:
    """沿两族参数线分别求均值，保留整体方向，向最小二乘平面收敛。拒绝退化轴。"""
    if not 0 < weight <= 1:
        raise ValueError("网格收敛比例越界")
    result = deepcopy(raw)
    for item in result["pieces"]:
        if item.get("kind") != "patch":
            continue
        grid = np.asarray(item["grid"])
        if (
            grid.shape not in {(3, 3, 3), (4, 3, 3), (3, 4, 3), (4, 4, 3)}
            or grid.dtype.kind not in "iuf"
            or not np.isfinite(grid).all()
            or np.abs(grid).max() > 10000
        ):
            raise ValueError("控制网坐标无效")
        rows, cols = np.indices(grid.shape[:2])
        design = np.stack(
            [rows.ravel(), cols.ravel(), np.ones(grid.shape[0] * grid.shape[1])], axis=1
        )
        coeff = np.linalg.lstsq(design, grid.reshape(-1, 3), rcond=None)[0]
        if np.linalg.norm(np.cross(coeff[0], coeff[1])) < 1e-4:
            raise ValueError("控制网缺少两个独立方向")
        template = (design @ coeff).reshape(grid.shape)
        item["grid"] = ((1 - weight) * grid + weight * template).round(5).tolist()
    return result
