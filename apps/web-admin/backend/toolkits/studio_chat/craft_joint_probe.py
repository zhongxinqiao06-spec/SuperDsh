"""解析多支撑关系并对真实端面取证。补充关系永远不能替换原始硬连接。"""

import numpy as np

from toolkits.studio_chat.craft_identity import identity_report
from toolkits.studio_chat.creative_session import Record
from toolkits.studio_chat.scene_bridge import _terminals
from toolkits.studio_chat.scene_contacts import _Array, _closest, _Shell, _shell
from toolkits.studio_chat.scene_geometry import _rotation, prepare_rest


class Probe:
    """缓存一次静态编译中的实例与表面；包围盒只参与筛选，不证明接触。"""

    def __init__(self, spec: Record) -> None:
        scene, geometry = prepare_rest(spec)
        self.items = {o.id: o for o in scene.objects}
        self.faces = {
            o.id: geometry.triangles[geometry.owner == i].astype(float)
            for i, o in enumerate(scene.objects)
        }
        self.meshes = {m["id"]: m for m in spec["meshes"]}
        self.cache: dict[tuple[str, str], _Shell] = {}
        self._joins: dict[tuple[str, str], str] = {}
        for edge in scene.seams:
            self._joins[edge.left, edge.leftEnd] = edge.right
            self._joins[edge.right, edge.rightEnd] = edge.left
        self.forks: dict[str, dict[str, str]] = {
            f.ports[0].id: {p.id: p.end for p in f.ports} for f in scene.forks
        }
        self._unfused = {**spec, "seams": [], "forks": []} if scene.seams or scene.forks else {}

    def fork_center(self, key: str, end: str) -> _Array:
        """将名义根端控制点映射到世界空间，仅供定位候选点，承认同根前仍需实测。"""
        obj = self.items[key]
        local = self.meshes[obj.mesh]["sections"][0 if end == "start" else -1][:3]
        return _rotation(obj.rotation) @ (np.asarray(local) * obj.scale) + obj.position

    def _fork_terminal(self, key: str, group: dict[str, str]) -> _Array:
        # 鞍部由多个归属面共同围成。只选在邻件中按反向实际出现的边，排除两端共享的内部对角线。
        own = self.faces[key]
        adjacent = [self.faces[k] for k in group if k != key]
        vertices, inverse = np.unique(
            np.vstack([own, *adjacent]).reshape(-1, 3), axis=0, return_inverse=True
        )
        ids = inverse.reshape(-1, 3).astype(np.int64)
        nxt = np.roll(ids, -1, axis=1)
        edges = ids * len(vertices) + nxt
        reverse = nxt * len(vertices) + ids
        rows, cols = np.nonzero(np.isin(edges[: len(own)], reverse[len(own) :]))
        starts, ends = ids[rows, cols], nxt[rows, cols]
        if (
            len(rows) < 3
            or len(np.unique(starts)) != len(rows)
            or not np.array_equal(np.sort(starts), np.sort(ends))
        ):
            raise ValueError("分叉连接带未形成封闭的共享边界")
        return own[rows[:, None], (cols[:, None] + [0, 1, 0]) % 3]

    def _terminal(self, key: str, end: str, mesh: Record) -> _Array:
        fork = next((group for group in self.forks.values() if key in group), None)
        if fork and fork[key] == end:
            return self._fork_terminal(key, fork)
        other = self._joins.get((key, end))
        if not other:
            faces = self.faces[key]
            if fork or any(k == key for k, _ in self._joins):
                # 局部补带会打乱旧端盖的索引，远离接缝的自由端仍与静止原型完全相同。
                scene, raw = prepare_rest(self._unfused)
                i = next(i for i, o in enumerate(scene.objects) if o.id == key)
                faces = raw.triangles[raw.owner == i].astype(float)
            return _terminals(mesh, faces)[int(end == "end")]
        # 融合端没有内盖。提取两个实例共享的有向边，以和开口放样相同的线段表示量测。
        own, adjacent = self.faces[key], self.faces[other]
        _, inverse = np.unique(
            np.vstack((own, adjacent)).reshape(-1, 3), axis=0, return_inverse=True
        )
        ids = inverse.reshape(-1, 3)
        shared = np.isin(ids[: len(own)], ids[len(own) :])
        rows, cols = np.nonzero(shared & np.roll(shared, -1, axis=1))
        expected = min(
            mesh.get("segments", 16), self.meshes[self.items[other].mesh].get("segments", 16)
        )
        if len(rows) != expected:
            raise ValueError("接缝实测边与声明的完整端环不符")
        return own[rows[:, None], (cols[:, None] + [0, 1, 0]) % 3]

    def shell(self, key: str, end: str = "body") -> _Shell:
        """端部以曲线控制点顺序或直杆主轴的局部负、正方向定义。"""
        token = key, end
        if token not in self.cache:
            faces = self.faces[key]
            if end in ("start", "end"):
                obj = self.items[key]
                mesh = self.meshes[obj.mesh]
                if mesh["type"] in ("loft", "tube"):
                    faces = self._terminal(key, end, mesh)
                elif mesh["type"] in ("cylinder", "box", "cone"):
                    axis = int(np.argmax(obj.scale)) if mesh["type"] == "box" else 1
                    coords = (faces - obj.position) @ _rotation(obj.rotation)[:, axis]
                    rim = coords.min() if end == "start" else coords.max()
                    at = np.abs(coords - rim) <= max(1e-6, 1e-5 * obj.scale[axis])
                    if np.any(at.all(axis=1)):
                        faces = faces[at.all(axis=1)]
                    else:
                        tip = faces[at][:1]
                        faces = np.repeat(tip, 3, axis=0).reshape(1, 3, 3)
                else:
                    raise ValueError("网格没有明确的首尾截面")
            self.cache[token] = _shell(faces)
        return self.cache[token]

    def vector(self, child: str, parent: str, end: str) -> _Array:
        """从子件指定端面向父件实测表面的局部最短平移向量。"""
        return _closest(self.shell(child, end), self.shell(parent), 4096)


def _match(
    probe: Probe, a: list[str], b: list[str], frozen: list[list[str]]
) -> list[tuple[str, str]]:
    if not a or not b or set(a) & set(b):
        raise ValueError("缺件、合并或自连接")
    if len(b) == 1:
        return [(k, b[0]) for k in a]
    if len(a) == 1:
        return [(a[0], k) for k in b]
    if (
        len(a) == len(b) == len(frozen)
        and {x for x, _ in frozen} == set(a)
        and {y for _, y in frozen} == set(b)
    ):
        return [(x, y) for x, y in frozen]
    if len(a) != len(b) or len(a) > 24:
        raise ValueError("多组数量不同或超过双射预算")
    # 只有包围盒能排除其余支撑、所有配对均有唯一目标时才允许推断。
    result = []
    for key in a:
        source = probe.shell(key)
        possible = []
        for target in b:
            anchor = probe.shell(target)
            bound = np.maximum(0, np.maximum(source.low - anchor.high, anchor.low - source.high))
            if np.linalg.norm(bound) < 0.2 * min(source.size, anchor.size):
                possible.append(target)
        if len(possible) != 1:
            raise ValueError("阵列缺少唯一邻接证据")
        result.append((key, possible[0]))
    if {p for _, p in result} != set(b):
        raise ValueError("阵列不是一一对应")
    return result


def joint_report(diagram: Record, hero: Record) -> Record:
    """额外端接与跨支撑量测。未经验证的关系单独登记，不记为贴合。"""
    identity = identity_report(diagram, hero)
    ids = {r["id"]: r["instances"] for r in identity["members"]}
    requests: list[tuple[str, str, str, str]] = []
    for j in diagram.get("joints", []):
        mid = j.get("via")
        requests.append((j["child"], mid or j["parent"], j.get("end", "auto"), "plan"))
        if mid:
            requests.append((mid, j["parent"], "auto", "plan"))
    for link in identity["links"]:
        a, b = link["child"], link["parent"]
        if not link["instances"] and ids.get(a) and len(ids.get(b, [])) > 1:
            requests.append((a, b, "body", "inferred"))
    contacts: list[Record] = []
    unverified: list[Record] = []
    issues: list[Record] = []
    seen: set[tuple[str, str, str]] = set()
    probe = Probe(hero)
    for child, parent, end, source in dict.fromkeys(requests):
        try:
            pairs = _match(
                probe,
                ids.get(child, []),
                ids.get(parent, []),
                diagram.get("repeatedLinks", {}).get(child, []),
            )
            if len(contacts) + len(pairs) > 64:
                raise ValueError("超出多端测量预算，整组保留未核实")
            batch: list[Record] = []
            for a, b in pairs:
                if (a, b, end) in seen:
                    continue
                distance = float(np.linalg.norm(probe.vector(a, b, end)))
                relative = distance / max(1e-7, min(probe.shell(a).size, probe.shell(b).size))
                batch.append(
                    dict(
                        child=a,
                        parent=b,
                        end=end,
                        source=source,
                        gap=distance,
                        relative=relative,
                        satisfied=relative <= 0.005,
                    )
                )
        except ValueError as exc:
            entry = dict(
                id=child,
                parent=parent,
                end=end,
                code="unverified",
                reason=str(exc),
                blocking=False,
                source=source,
            )
            unverified.append(entry)
            issues.append(entry)
            continue
        for row in batch:
            seen.add((row["child"], row["parent"], end))
            contacts.append(row)
            if not row["satisfied"]:
                issues.append(
                    dict(
                        code="endpoint" if end in ("start", "end") else "joint",
                        id=row["child"],
                        parent=row["parent"],
                        end=end,
                        reason="指定接触面未证实贴合",
                        blocking=False,
                        source=source,
                        relative=row["relative"],
                    )
                )
    return dict(contacts=contacts, unverified=unverified, issues=issues)


def joint_regressions(before: Record, after: Record) -> list[str]:
    """逐对验证不可失去真实接点，未达标的接缝也不得进一步扩大。"""
    table = {(r["child"], r["parent"], r["end"]): r for r in after["contacts"]}
    reasons = []
    for row in before["contacts"]:
        key = row["child"], row["parent"], row["end"]
        new = table.get(key)
        if (
            not new
            or new["gap"] > row["gap"] + 1e-5
            or new["relative"] > max(0.005, row["relative"] + 0.0001)
        ):
            reasons.append(f"{key[0]} 的 {key[2]} 与 {key[1]} 间隙扩大或接点丢失")
    problem_keys = {(r["id"], r["parent"], r["end"], r["code"]) for r in before["issues"]}
    for issue in after["issues"]:
        if (issue["id"], issue["parent"], issue["end"], issue["code"]) not in problem_keys:
            reasons.append(f"{issue['id']} 与 {issue['parent']} 新增未核实连接")
    return reasons
