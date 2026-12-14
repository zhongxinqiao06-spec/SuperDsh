"""把 Flash 先行给出的明确角色与串联顺序编译为装配表，歧义、闭环仍交设计者另行说明。"""

from toolkits.studio_chat.creative_session import Record
from toolkits.studio_chat.workspace import encode


def role_graph(brief: Record | None) -> Record | None:
    """只处理单一父件的显式有向图，多个支点、跨角色混接等仍使用完整装配协议。"""
    if not brief:
        return None
    roles = brief["roles"]
    if not any(r.get("parts") for r in roles) and not any(
        r["kind"] in ("fork", "insert") for r in brief["relations"]
    ):
        return None
    parents: dict[str, tuple[str, str]] = {}
    names = {r["id"]: r.get("parts") or [r["id"]] for r in roles}
    paths = [r["parts"] for r in roles if r.get("parts")]
    if any(r.get("segments") and not r.get("parts") for r in roles):
        return None
    for path in paths:
        for a, b in zip(path[:-1], path[1:], strict=True):
            parents[b] = (a, "touch")
    forks = []
    supports = []
    for edge in brief["relations"]:
        base = names[edge["base"]][-1]
        kind = edge["kind"]
        children = [names[k][0] for k in edge["members"]]
        if kind == "support":
            if len(names[edge["base"]]) > 1 or any(len(names[k]) > 1 for k in edge["members"]):
                return None
            supports.append(dict(load=base, bases=children))
            if len(children) != 1:
                return None
            base, children = children[0], [base]
        if kind == "fork":
            forks.append(dict(root=base, arms=children, sharedRoot=bool(edge.get("sharedRoot"))))
        for k, child in zip(edge["members"], children, strict=True):
            joint = "touch" if kind in ("support", "chain", "fork") else kind
            if parents.setdefault(child, (base, joint)) != (base, joint):
                return None
            if kind == "chain":
                base = names[k][-1]
    nodes: dict[str, Record] = {}
    for r in roles:
        for key in names[r["id"]]:
            parent, joint = parents.get(key, (None, "free"))
            node: Record = dict(id=key, parent=parent, joint=joint)
            if r["core"]:
                node["tier"] = "core"
            if r["count"] != 1:
                node["count"] = r["count"]
            if r.get("cavity") == "open":
                node["profile"] = "vessel"
            nodes[key] = node
    if len(nodes) > 26:
        return None
    result: list[Record] = []
    while nodes:
        roots = [k for k, m in nodes.items() if m["parent"] not in nodes]
        if not roots:
            return None
        result.extend(nodes.pop(k) for k in roots)
    return dict(members=result, chains=paths, branches=forks, supports=supports)


DETAILS = """
你已经独立确定角色、连接、各节身份和数量。现在设计每个具体零件。下列“可执行装配”已把链式角色展开为有序实体。只返回一个 JSON 对象
{proportions:比例和总体轮廓,details:{每个实体ID:{shape:位置尺寸和外形,faces:整数,show:布尔,profile:类别}}}。
每个ID恰好一次。已列明的 parent、joint、tier、count 和关节接点由程序复用，不要再写 members、chains、joints。未定 tier 的部件由你选 core（核心）、support（支撑）或 detail（细节）。profile 可省略或选 volume、sheet、rod、ring、basin、vessel。自然曲面细节可填 features:[{kind:"region"或"surface",label:描述,zone:"whole"}]，表面效果不能另起构件。
每个 chains 里的节段在自己的 details 中另写 length 为其轴长。数值按1200×700画板，x右、y下、z正指向观者。只为 insert 件写 insertPose:{depth:[最浅,最深],offset:[x,z],tilt:[下限,上限]}。深度是口沿到最低点占容器外高的比例，须在0和1之间；入口偏移相对内口半径，平方和<1；倾角相对竖直，单位度，下限非负上限小于90，允许合理调整。后两项可省略。
控制篇幅。每个 shape 在70字内，faces 自定4至18500，所有件合计目标18500面。重要曲面获得更多面数。仅当必须改变原装配或补件时，改为返回全量 {proportions,members:[{id,shape,faces,tier,show,profile,parent,joint}],joints:[],chains:[{parts,lengths}]}，不能混用两套格式。
"""


def expand_details(raw: Record, graph: Record | None) -> Record:
    """按唯一 ID 合并设计。既有接点不得被第二份同名字段覆盖，原始模型输出留在独立收据中。"""
    if graph is None or "details" not in raw:
        return raw
    if (
        set(raw) - {"proportions", "details", "insertPose"}
        or "proportions" not in raw
        or not isinstance(raw["details"], dict)
    ):
        raise ValueError("精简装配只写 proportions 和按实体ID索引的 details 对象")
    poses = raw.get("insertPose", {})
    available = {m["id"] for m in graph["members"] if m["joint"] == "insert"}
    if not isinstance(poses, dict) or poses.keys() - available:
        raise ValueError("独立 insertPose 表只能引用已声明的插入物 ID")
    proportions = raw["proportions"]
    if isinstance(proportions, dict) and proportions:
        # 等价的结构化尺寸说明按原值存档，绝不丢弃个别数值或截短文字。
        proportions = encode(proportions).decode("utf-8")
    supplied = raw["details"]
    ids = {m["id"] for m in graph["members"]}
    if ids != set(supplied):
        raise ValueError(
            f"请逐件填写，缺 {sorted(ids - supplied.keys())}，多 {sorted(supplied.keys() - ids)}"
        )
    lengths: dict[str, float] = {}
    parts = {key for path in graph["chains"] for key in path}
    members = []
    for template in graph["members"]:
        key = template["id"]
        if not isinstance(supplied[key], dict):
            raise ValueError(f"{key} 需要对象格式的设计字段")
        values = supplied[key].copy()
        if key in poses:
            if "insertPose" in values:
                raise ValueError(f"{key} 不得重复声明 insertPose")
            values["insertPose"] = poses[key]
        for name in template.keys() & values.keys():
            if template[name] != values[name]:
                raise ValueError(f"{key}.{name} 与原装配冲突，确须改变时请给出完整装配方案")
        if key in parts:
            if "length" not in values:
                raise ValueError(f"{key} 是关节链的一段，须指定 length")
            lengths[key] = values.pop("length")
        if template["joint"] == "insert" and not values.get("insertPose"):
            raise ValueError(f"{key} 须指定部分插入深度区间 insertPose.depth")
        members.append({**template, **values})
    return dict(
        proportions=proportions,
        members=members,
        joints=[],
        chains=[dict(parts=path, lengths=[lengths[k] for k in path]) for path in graph["chains"]],
    )
