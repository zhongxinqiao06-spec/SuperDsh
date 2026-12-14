"""绘制前处理几何边缘与像素下标的区别，不对一般越界做裁剪。"""

from copy import deepcopy


def align_edges(spec: dict[str, object]) -> tuple[dict[str, object], list[int]]:
    """仅在明确允许时将正好落在右、下画布外沿的顶点移至最后一个像素，返回变更图层序号。"""
    result = deepcopy(spec)
    layers = result.get("layers")
    width, height = result.get("width"), result.get("height")
    if type(width) is not int or type(height) is not int or not isinstance(layers, list):
        raise ValueError("画幅与图层格式无效")
    changed: list[int] = []
    for index, layer in enumerate(layers, 1):
        if not isinstance(layer, dict) or layer.get("type") not in ("polygon", "line"):
            continue
        points = layer.get("points")
        if not isinstance(points, list):
            raise ValueError("缺少顶点列表")
        for point in points:
            if not isinstance(point, list) or len(point) != 2:
                raise ValueError("顶点需要两个整数")
            for axis, edge in enumerate((width, height)):
                if type(point[axis]) is int and point[axis] == edge:
                    point[axis] -= 1
                    if not changed or changed[-1] != index:
                        changed.append(index)
    return result, changed
