"""将 Flash 设计的局部装配组编译成可重复摆放、受限的场景资产。"""

import re

import numpy as np

from toolkits.studio_chat.creative_session import Record
from toolkits.studio_chat.scene_geometry import Material
from toolkits.studio_chat.world_asset_geometry import assemble_asset
from toolkits.studio_chat.world_asset_shapes import Asset

ASSET_GUIDE = """
只设计交给你的一个完整局部资产，不生成相机、环境或代码。返回 {"materials":[...],"parts":[...]}。XYZ 顺序为宽、高、深，Y向上，+Z朝正面，局部原点在目标包围盒中心。所有中心、尺寸、半径和路径都用目标 size 相同的世界单位，切勿加世界坐标 origin。所有部件的联合外包络会自动匹配目标三轴全长。结构在局部真实连接，避免悬空、正面遮挡和重叠共面。轮廓、负形、材质分层要从多角度成立。
materials 项 {id,color:"#rrggbb"}，id 在所属表唯一，英文短名(≤24)。可选 roughness,metallic 均0~1，emission 0~3，opacity 0.05~1；可选 surface:{kind,color} 用于立面或曲面微细节。kind 可为 grid(窗格/铺石)、dots(点阵)、grain(纹理)、gradient(底色过渡)、stripes(横带)、label(牌匾，必须另加 text 1~12 字，只在正背面)。surface 内可加 repeat:[横,竖]各1~128整数，density:0~1，fill:0.01~1，emission:0~8。用图案表现细节，不要逐窗建模。
parts 每项都要 id,mat(本资产材质id),kind。形状从以下选择：
1) box/sphere/cylinder/cone/roof/torus 必加 center:[x,y,z],size:[宽,高,深] 三个正数全长，选填 rotation:[绕X,绕Y,绕Z]度。cylinder/cone/torus 轴是 Y，roof 为沿 Z 延伸的人字坡顶。相同形状共享网格。
2) loft 流线体/枝杈/弯曲翼面，只另加 sections:[[x,y,z,r1,r2],...] 和 axis:"x"或"y"或"z"。沿中心线依次给3~16个截面，两正半径分别沿 axis 和另一垂直方向，axis 不能平行于第一段路径。首尾可双零收尖。平滑厚度过渡，根部深入连接体。真正共根分叉让三条放样的非零端环中心完全一致且方向分开。细长管道可用 kind:"tube",path:[[x,y,z],...],radius:正数。
3) lathe 旋转体，另加 center 和 profile:[[半径,相对y],...]，沿Y轴从底到顶，内壁可折回。无需size。
每项可加 mirror:"x"或"y"或"z" 以对应坐标取反另生对称件，或 count:2~32 配 step:[dx,dy,dz] 重复排列。按展开件数算 objects 预算。圆体、曲面可加 segments:8~48、放样可加 steps:1~8 控制面数，工具按总预算自动降细分。每个box占12面；每个不同的放样、管、旋转体各用一个网格，镜像曲面也各占一个。若预算紧，用少数高辨识结构和表面纹理，切忌丢掉必要连接。
"""


def compile_asset(
    data: Record,
    *,
    prefix: str,
    size: list[float],
    origin: list[float],
    triangles: int,
    objects: int,
    meshes: int,
    materials: int,
) -> Record:
    """在固定世界槽位内编译一个装配组，先验展开预算再生成几何。失败不写入任何共享状态。"""
    if not re.fullmatch(r"[\w.-]{1,28}", prefix):
        raise ValueError("资产前缀长度须在1到28之间")
    limits = [triangles, objects, meshes, materials]
    if any(type(n) is not int or n < 1 for n in limits):
        raise ValueError("局部资产必须分到正整数预算")
    for vector in (size, origin):
        if len(vector) != 3 or any(
            type(x) not in (int, float) or not -10000 <= x <= 10000 for x in vector
        ):
            raise ValueError("槽位的尺寸和坐标须为三维有限数")
    if min(size) <= 0:
        raise ValueError("槽位尺寸必须都是正数")
    asset = Asset.model_validate(data)
    palette = {m.id: m for m in asset.materials}
    if len(palette) != len(asset.materials):
        raise ValueError("局部材质 id 必须唯一")
    used = {p.mat for p in asset.parts}
    if used - palette.keys():
        raise ValueError(f"缺少材质 {sorted(used - palette.keys())}")
    if len(used) > materials:
        raise ValueError(f"用了 {len(used)} 种材质，限 {materials} 种")
    count = sum(part.count * (2 if part.mirror else 1) for part in asset.parts)
    if count > min(objects, 512):
        raise ValueError(f"部件展开后 {count} 件，限 {objects} 件。请用 surface 替代重复微细节")
    colors = []
    for mat in asset.materials:
        if mat.id in used:
            color = Material.model_validate(
                {**mat.model_dump(exclude_none=True), "id": f"{prefix}.{mat.id}"}
            )
            colors.append(color.model_dump(exclude_none=True, exclude_defaults=True))
    return {
        "materials": colors,
        **assemble_asset(
            asset.parts,
            prefix,
            np.asarray(size),
            np.asarray(origin),
            min(triangles, 40000),
            min(meshes, 48),
        ),
    }
