"""参考图统计仅用于多次未通过审美评审时排序，不参与生成像素或判断语义达标。"""

from io import BytesIO

import numpy as np
from PIL import Image


def reference_distance(reference: bytes, image: bytes) -> dict[str, float]:
    """固定网格比较大面积构图色块、明暗分布和局部结构，避免单纯以亮度或细节量取胜。"""

    def features(data: bytes) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        with Image.open(BytesIO(data)) as source:
            rgb = source.convert("RGB")
            fine = np.asarray(rgb.resize((384, 224), Image.Resampling.BOX), np.float32) / 255
            grid = np.asarray(rgb.resize((12, 7), Image.Resampling.BOX), np.float32) / 255
            distribution = np.quantile(fine.reshape(-1, 3), np.linspace(0.01, 0.99, 32), axis=0)
            contrast = fine.reshape(7, 32, 12, 32, 3).std(axis=(1, 3))
            return grid, distribution, contrast

    components = {
        name: float(np.abs(a - b).mean())
        for name, a, b in zip(
            ("layout", "palette", "contrast"), features(reference), features(image), strict=True
        )
    }
    return {**components, "total": sum(components.values())}
