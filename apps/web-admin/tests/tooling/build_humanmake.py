"""由已校验的 MakeHuman CC0 原始数据离线构建骨架包。无网络、插件或上游代码依赖。"""

import argparse
import json
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

import numpy as np
from numpy.typing import NDArray

type _Table = dict[str, NDArray[np.generic]]

_FILES = {
    "base.obj": "8e761e6624b8f54536409135d1636da63b32486a90d4897f84e121d144f6fb4c",
    "default.mhskel": "99f179bce0aa850b45d4191a1d0d234c5851f881c057439470ded3bddf729a24",
    "default_weights.mhw": "0f3641d651ae3d00ad6b4ccee43142edb109d3bd909d27d9e4139ef1beed8625",
}
_BODY = 13380


def _load(source: Path, name: str) -> bytes:
    data = (source / name).read_bytes()
    if sha256(data).hexdigest() != _FILES[name]:
        raise ValueError(f"{name} 与核准的 CC0 数据不符")
    return data


def _parse_mesh(raw: bytes) -> tuple[NDArray[np.float64], NDArray[np.int32]]:
    # 关节位置需要读取 helper 顶点，输出图元只允许来自 body 组的面。
    verts = []
    faces: list[tuple[int, int, int]] = []
    group = ""
    for line in raw.decode("utf-8").splitlines():
        if line.startswith("v "):
            verts.append([float(x) for x in line.split()[1:]])
        elif line.startswith("g "):
            group = line[2:].strip()
        elif group == "body" and line.startswith("f "):
            a, b, c, d = (int(token.partition("/")[0]) - 1 for token in line.split()[1:])
            faces.extend(((a, b, c), (a, c, d)))
    xyz = np.asarray(verts, dtype=np.float64)
    indices = np.asarray(faces, dtype="<i4")
    if xyz.shape != (19158, 3) or not np.isfinite(xyz).all():
        raise ValueError("基础拓扑与 hm08 不同")
    if indices.shape != (26756, 3) or not np.array_equal(np.unique(indices), np.arange(_BODY)):
        raise ValueError("body 组包含辅助顶点或漏面")
    return xyz, indices


def _check_closed(faces: NDArray[np.int32]) -> None:
    """hm08 的有向边各出现一次且成对，闭曲面欧拉示性数保持为 2。"""
    a = faces.ravel()
    b = faces[:, [1, 2, 0]].ravel()
    edges = a * _BODY + b
    if np.unique(edges).size != a.size or not np.array_equal(
        np.sort(edges), np.sort(b * _BODY + a)
    ):
        raise ValueError("面片出现裂缝、翻面或非流形边")
    if np.unique(faces).size * 2 - len(faces) != 4:
        raise ValueError("网格拓扑改变")


def _lod(verts: NDArray[np.float64], faces: NDArray[np.int32]) -> NDArray[np.int32]:
    # 面积加权二次误差。收缩点必须是原有端点，保留骨骼权重和辅助配饰索引。
    _check_closed(faces)
    a, b, c = verts[faces].transpose(1, 0, 2)
    normals = np.cross(b - a, c - a)
    area = np.linalg.norm(normals, axis=1)
    if not np.all(area > 0):
        raise ValueError("原始网格含零面积三角形")
    normals /= area[:, None]
    planes = np.column_stack((normals, -np.sum(normals * a, axis=1)))
    quadrics = np.zeros((_BODY, 4, 4), dtype=np.float64)
    metric = np.einsum("ni,nj,n->nij", planes, planes, area)
    for ids in faces.T:
        np.add.at(quadrics, ids, metric)
    homogeneous = np.column_stack((verts, np.ones(_BODY)))
    desired = 13800
    while len(faces) > desired:
        # 网格是有向闭合曲面，每条边的两种收缩方向均恰好检查一次。
        src = faces.ravel()
        dst = faces[:, [1, 2, 0]].ravel()
        dest = homogeneous[dst]
        cost = np.einsum("ni,nij,nj->n", dest, quadrics[src] + quadrics[dst], dest)
        cost += np.sum((verts[src] - verts[dst]) ** 2, axis=1) * 1e-5
        incident: list[set[int]] = [set() for _ in verts]
        adjacent: list[set[int]] = [set() for _ in verts]
        for i, (s, t) in enumerate(zip(src.tolist(), dst.tolist(), strict=True)):
            incident[s].add(i // 3)
            adjacent[s].add(t)
        blocked: set[int] = set()
        mapping = np.arange(_BODY, dtype="<i4")
        before = len(faces)
        # 只让本批次较便宜且互不接触的候选边参与，收缩后重新计算邻接和成本。
        cap = min((before - desired) // 2, before // 20)
        taken = 0
        for k in np.argsort(np.round(cost, 15), kind="stable")[: len(src) // 4]:
            u = int(src[k])
            v = int(dst[k])
            if u in blocked or v in blocked:
                continue
            if min(len(adjacent[u]), len(adjacent[v])) < 4 or len(adjacent[u] & adjacent[v]) != 2:
                continue
            # 删除共边的两个面，其余一环的面积不可塌缩，法向不能翻转。
            local = faces[sorted(incident[u] - incident[v])]
            p, q, r = verts[local].transpose(1, 0, 2)
            old = np.cross(q - p, r - p)
            p, q, r = verts[np.where(local == u, v, local)].transpose(1, 0, 2)
            new = np.cross(q - p, r - p)
            x = np.sum(old**2, axis=1)
            y = np.sum(new**2, axis=1)
            if np.any((y < x * 0.01) | (np.sum(old * new, axis=1) < 0.5 * np.sqrt(x * y))):
                continue
            blocked.update(adjacent[u], adjacent[v])
            mapping[u] = v
            quadrics[v] += quadrics[u]
            taken += 1
            if taken == cap:
                break
        if taken == 0:
            raise ValueError("无法在保持结构的条件下达到指定面数")
        faces = mapping[faces]
        i0, i1, i2 = faces.T
        faces = faces[(i0 != i1) & (i1 != i2) & (i0 != i2)]
        if len(faces) != before - 2 * taken:
            raise ValueError("边收缩出现非局部退化")
    _check_closed(faces)
    return faces


def _prepare(source: Path) -> _Table:
    xyz, faces = _parse_mesh(_load(source, "base.obj"))
    rig = json.loads(_load(source, "default.mhskel"))
    weight_file = json.loads(_load(source, "default_weights.mhw"))
    if rig["license"] != "CC0" or weight_file["license"] != "CC0":
        raise ValueError("只允许核准的 CC0 数据")
    bones = rig["bones"]
    weights = weight_file["weights"]
    if weights.keys() - bones.keys():
        raise ValueError("存在未知骨骼权重")
    names: list[str] = []
    while len(names) < len(bones):
        pending = sorted(
            k for k, row in bones.items() if k not in names and row["parent"] in [None, *names]
        )
        if not pending:
            raise ValueError("骨骼声明含环或无效父件")
        names.extend(pending)
    index = {key: i for i, key in enumerate(names)}
    parents = np.array([index.get(bones[key]["parent"], -1) for key in names], dtype="<i4")
    if len(names) != 163 or names[0] != "root" or np.count_nonzero(parents < 0) != 1:
        raise ValueError("不是标准骨架")

    def endpoints(tag: str) -> NDArray[np.float32]:
        return np.asarray(
            [xyz[rig["joints"][bones[k][tag]]].mean(axis=0) for k in names], dtype="<f4"
        )

    heads, tails = endpoints("head"), endpoints("tail")
    if np.any(np.linalg.norm(heads - tails, axis=1) < 1e-7):
        raise ValueError("存在退化骨骼")
    # 至多九个非零影响，逐顶点归一，零填充只引用合法根骨索引。
    packed: list[list[tuple[float, int]]] = [[] for _ in range(_BODY)]
    for k, rows in weights.items():
        for vertex, value in rows:
            if not 0 <= vertex < len(xyz) or not 0 <= value <= 1:
                raise ValueError("骨骼权重超出有效范围")
            if vertex < _BODY and value > 0:
                packed[vertex].append((value, index[k]))
    ids = np.zeros((_BODY, 9), dtype="<i4")
    amounts = np.zeros_like(ids, dtype=np.float64)
    for v, entries in enumerate(packed):
        if not 1 <= len(entries) <= 9:
            raise ValueError("出现未绑定顶点或异常影响数量")
        for j, (strength, bone) in enumerate(sorted(entries, reverse=True)):
            amounts[v, j], ids[v, j] = strength, bone
    amounts /= amounts.sum(axis=1, keepdims=True)
    return {
        "vertices": xyz[:_BODY].astype("<f4"),
        "faces": faces,
        "lod": _lod(xyz[:_BODY], faces),
        "names": np.asarray(names, dtype="<U"),
        "parents": parents,
        "bone_heads": heads,
        "bone_tails": tails,
        "ids": ids,
        "weights": amounts.astype("<f4"),
    }


def build(source: Path) -> bytes:
    """校验原始输入并在内存构建固定顺序、固定时间戳且无对象数组的 NPZ。"""
    arrays = _prepare(source)
    blob = BytesIO()
    with ZipFile(blob, "w") as archive:
        for key in sorted(arrays):
            entry = ZipInfo(key + ".npy", date_time=(1980, 1, 1, 0, 0, 0))
            entry.create_system = 3
            entry.external_attr = 0o100644 << 16
            payload = BytesIO()
            np.save(payload, arrays[key], allow_pickle=False)
            archive.writestr(entry, payload.getvalue(), compress_type=ZIP_DEFLATED, compresslevel=9)
    result = blob.getvalue()
    with np.load(BytesIO(result), allow_pickle=False) as data:
        if set(data.files) != set(arrays) or any(
            not np.array_equal(data[k], v) for k, v in arrays.items()
        ):
            raise ValueError("归档回读与计算结果不一致")
    return result


def main() -> None:
    """显式指定离线输入目录及目标路径。校验模式不写文件。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    data = build(args.source)
    if args.check:
        if args.output.read_bytes() != data:
            raise ValueError("离线重建的文件与现有包不一致")
    else:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        with args.output.open("xb") as stream:
            stream.write(data)
    print(f"humanmake.npz  {sha256(data).hexdigest()}  {len(data)} bytes")


if __name__ == "__main__":
    main()
