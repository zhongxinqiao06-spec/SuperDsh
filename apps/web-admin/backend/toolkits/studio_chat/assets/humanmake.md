# HumanMake 人体数据来源与离线重建

`humanmake.npz` 为 MakeHuman 社区 hm08 基础网格、标准骨架和蒙皮权重的派生数据。本目录的数据包按 [CC0 1.0](https://creativecommons.org/publicdomain/zero/1.0/) 提供。MakeHuman 社区在[授权说明](https://static.makehumancommunity.org/about/license.html)和[生成器复用说明](https://static.makehumancommunity.org/mpfb/faq/build_other_chargen.html)中明确区分了核心资产与软件源码。本包只使用下列三个数据文件，未收录上游软件、插件或第三方服装。

## 原始文件

固定到 [MakeHuman 提交 a8bc2d54](https://github.com/makehumancommunity/makehuman/tree/a8bc2d54ff0ac92e78ff71431b1023eda42bf482/makehuman/data)。三个文件分别在头部或 `license` 中标明 CC0。原作者为 Data Collection AB、Joel Palmius、Jonas Hauquier。网格和骨架版权年份为 2020，权重为 2021。

| 原始文件                                                                                                                                                               | SHA-256                                                            |
| ---------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------ |
| [base.obj](https://raw.githubusercontent.com/makehumancommunity/makehuman/a8bc2d54ff0ac92e78ff71431b1023eda42bf482/makehuman/data/3dobjs/base.obj)                     | `8e761e6624b8f54536409135d1636da63b32486a90d4897f84e121d144f6fb4c` |
| [default.mhskel](https://raw.githubusercontent.com/makehumancommunity/makehuman/a8bc2d54ff0ac92e78ff71431b1023eda42bf482/makehuman/data/rigs/default.mhskel)           | `99f179bce0aa850b45d4191a1d0d234c5851f881c057439470ded3bddf729a24` |
| [default_weights.mhw](https://raw.githubusercontent.com/makehumancommunity/makehuman/a8bc2d54ff0ac92e78ff71431b1023eda42bf482/makehuman/data/rigs/default_weights.mhw) | `0f3641d651ae3d00ad6b4ccee43142edb109d3bd909d27d9e4139ef1beed8625` |

## 数据边界

- `vertices` 保留 13,380 个 body 顶点的原始顺序，X 向画面右侧、Y 向上、Z 向正面。辅助组仅参与关节定位，不写入最终几何。
- `faces` 为 26,756 个三角形。`lod` 为 13,800 个三角形，两者索引同一组顶点。低面数版本只收缩相邻端点，按面积加权的二次误差和边长选边。检查一环邻接、面朝向、退化、反向边配对和欧拉示性数。算法参考 [Open3D 的曲面简化](https://github.com/isl-org/Open3D/blob/main/cpp/open3d/geometry/TriangleMeshSimplification.cpp)及 [libigl 的边收缩](https://github.com/libigl/libigl/blob/main/include/igl/collapse_edge.cpp)，使用 NumPy 独立实现。
- `names`、`parents`、`bone_heads` 和 `bone_tails` 保存 163 根骨骼，父骨先于子骨。根的父索引为 -1。头尾点取关节声明所引用顶点的平均坐标。
- `ids` 和 `weights` 为每个顶点存储至多 9 个骨骼索引与对应权重，降序排列并逐顶点归一。浮点数组使用 float32，索引使用 int32，名称使用定长 Unicode。读取时必须设置 `allow_pickle=False`。

## 离线复核

从仓库根目录运行。使用后端锁定依赖，将上述三个原文件按原名放在同一目录内，保持字节和换行不变。脚本不联网，先核验输入文件哈希，再重建并按字节比对归档。生产环境只需内置资源。

```powershell
$source = '.superdsh-work/web-admin-validation/humanmake/source'
$package = 'apps/web-admin/backend/toolkits/studio_chat/assets/humanmake.npz'
$builder = 'apps/web-admin/tests/tooling/build_humanmake.py'
& apps/web-admin/backend/.venv/Scripts/python.exe -B $builder $source $package --check
```

如需生成新文件，移除 `--check` 并指定尚不存在的输出路径。归档的文件次序、时间戳和压缩级别固定。当前构建环境为 CPython 3.12.16、NumPy 2.5.4、zlib 1.3.2，结果为 438,146 字节，SHA-256 为 `dd8c598bfea00af13754a1fb1f72536d0aec0b806964e2bc84ed01f3f9fe6b93`。复核字节一致性时请使用相同构建环境。
