"""从冻结的装配身份派生重建范围，补件只可来自明确缺失、可独立证明的设计条目。"""

from dataclasses import dataclass

from toolkits.studio_chat.craft_identity import _families, identity_report
from toolkits.studio_chat.craft_rebuild import _compile, catalogue
from toolkits.studio_chat.creative_session import Record
from toolkits.studio_chat.scene_contacts import joint_gaps, snap_parts

_PROFILE_KINDS = {
    "rod": {"tube", "loft", "box", "cylinder", "cone"},
    "sheet": {"patch", "loft", "box"},
    "ring": {"torus"},
    "basin": {"lathe"},
    "volume": {"loft", "sphere", "box", "cylinder", "cone"},
}


@dataclass
class Scope:
    """本轮可操作集合。首件、仅可联动的邻件和可单独补建的缺件使用不同许可。"""

    directory: Record
    contacts: list[list[str]]
    issues: list[Record]
    missing: dict[str, str]

    def validate(self, data: Record) -> tuple[list[str], dict[str, str]]:
        """禁止把一项可修缺陷当成改动其他无关几何的许可。"""
        pieces = data.get("pieces")
        if (
            not isinstance(pieces, list)
            or not 1 <= len(pieces) <= 4
            or not all(isinstance(p, dict) and isinstance(p.get("id"), str) for p in pieces)
        ):
            raise ValueError("pieces 只写同一组1至4件，每件必须有字符串id")
        names = [p["id"] for p in pieces]
        chosen = set(names)
        if len(chosen) != len(names):
            raise ValueError("请勿重复提交同一零件")
        if chosen.intersection(self.missing):
            if len(names) != 1:
                raise ValueError("本轮只补建一个 missing 件，其余实体固定")
            return names, {names[0]: self.missing[names[0]]}
        # 以其中一个问题件为起点，其他改件必须通过本次选择的实际装配边连通。
        anchors = sorted(chosen.intersection(self.directory["editable"]))
        if not anchors:
            raise ValueError("至少要包含一个 editable 的实例ID，或单独补建一个 missing 设计ID")
        connected = {anchors[0]}
        for _ in range(len(chosen) - 1):
            for a, b in self.directory["linked"]:
                if a in chosen and b in chosen and (a in connected or b in connected):
                    connected.update((a, b))
        if connected != chosen:
            raise ValueError(
                "改件组必须在 linked 中连通，请去掉无关件 " + str(sorted(chosen - connected))
            )
        return names, {}


def scope_for(
    plan: Record, hero: Record, identity: Record, initial: Record, contacts: Record
) -> Scope:
    """只给独立实体联动许可，缺件必须有单一设计、未占用 ID、明确轮廓和唯一硬连接母件。"""
    members = {m["id"]: m for m in identity["members"]}
    ids = {key for m in members.values() for key in m["instances"]}
    directory = catalogue(hero, ids)
    active = set(directory["editable"])
    existing, families = _families(hero)
    # 对于曾经删除的实例，identity_report 会暂时撤销对应关系。其旧名仍被原始冻结表占用，
    # 否则补建同名新件会错误地让另一条已撤销的 alias 或 merged 记录重新生效。
    frozen = plan.get("identity") or []
    occupied = {name for m in frozen for name in m["instances"]}
    occupied.update(m["containedIn"] for m in frozen if m.get("containedIn"))
    missing: dict[str, str] = {}
    links = {tuple(pair) for pair in identity["pairs"]}
    links.update((row["child"], row["parent"]) for row in contacts["contacts"])
    linked = set(links)
    designs: Record = {}
    for part in plan["members"]:
        key = part["id"]
        parent = members.get(part.get("parent"), {})
        state = members[key]
        note = {k: part[k] for k in ("shape", "tier", "faces", "profile") if part.get(k)}
        for name in state["instances"]:
            if name in active:
                designs[name] = note
        if len(parent.get("instances", [])) != 1:
            continue
        support = parent["instances"][0]
        if part["joint"] in {"inside", "clearance", "insert"}:
            linked.update((name, support) for name in state["instances"])
        if (
            frozen
            and sum(m["id"] == key for m in frozen) == 1
            and state["status"] == "missing"
            and not state["instances"]
            and not state.get("containedIn")
            and key not in existing | families.keys() | occupied
            and part.get("count") in {None, 1}
            and part["joint"] == "touch"
            and part.get("profile") in _PROFILE_KINDS
            and parent["status"] in {"direct", "alias"}
        ):
            missing[key] = support
            kinds = sorted(
                "rail" if kind == "patch" else kind for kind in _PROFILE_KINDS[part["profile"]]
            )
            designs[key] = {**note, "parent": support, "kinds": kinds}
    problems = [
        row
        for row in initial["issues"] + contacts["issues"]
        if row["id"] in active | missing.keys() and row["code"] not in {"count", "unverified"}
    ]
    focus = ({row["id"] for row in problems} | set(initial["hidden"])) & active
    allowed = focus or (set() if missing else active)
    connected = sorted([a, b] for a, b in linked if a in active and b in active)
    related = set(active) | set(missing.values())
    pairs = sorted([a, b] for a, b in links if {a, b} & related)
    relevant = related.union(*(set(pair) for pair in pairs))
    directory.update(
        editable=sorted(allowed),
        linked=connected,
        missing={key: designs[key] for key in missing},
        design={k: v for k, v in designs.items() if k not in missing},
        parts=[p for p in directory["parts"] if p["id"] in relevant],
    )
    return Scope(directory, pairs, problems, missing)


def compile_candidate(
    plan: Record, hero: Record, scope: Scope, data: Record, trace: Record
) -> tuple[Record, Record]:
    """重建和邻近接点的刚性复位只操作提案副本；补建候选身份由编译结果产生。"""
    names, additions = scope.validate(data)
    trace.update(edited=names, added=sorted(additions))
    proposed = _compile(hero, set(names) - additions.keys(), data, additions)
    trial = plan
    if additions:
        key = names[0]
        if _families(proposed)[0] - _families(hero)[0] != {key}:
            raise ValueError("未生成独立补件")
        profile = scope.directory["missing"][key]["profile"]
        mesh = next(o["mesh"] for o in proposed["objects"] if o["id"] == key)
        kind = next(m["type"] for m in proposed["meshes"] if m["id"] == mesh)
        if kind not in _PROFILE_KINDS[profile]:
            raise ValueError(f"{kind} 不能独立证明 {profile} 的轮廓，按 missing 中的设计形态补建")
        trace["profile"] = profile
        trial = {
            **plan,
            "identity": [
                {**m, "status": "direct", "instances": [key]} if m["id"] == key else m
                for m in plan["identity"]
            ],
        }
    pairs = identity_report(trial, proposed)["pairs"]
    # 只允许小范围刚性贴合到唯一的固定母件，不带动未授权的邻件；多目标关系交由复测判决。
    targets = [(kid, base) for kid, base in pairs if kid in names and base not in names]
    gaps = joint_gaps(proposed, targets)
    # 锚定件须保留投影接点，移动它可能撕开模型已经声明的另一端。
    anchored = {
        piece["id"]
        for piece in data["pieces"]
        if "coaxial" in piece
        or "edges" in piece
        or any(isinstance(p, dict) for p in piece.get("points", []))
    }
    shifts = [
        (a, b)
        for (a, b), gap in zip(targets, gaps, strict=True)
        if a not in anchored and gap > 1e-6 and sum(x == a for x, _ in targets) == 1
    ]
    if shifts:
        try:
            proposed = snap_parts(proposed, shifts)
        except ValueError as exc:
            trace["seatingRejected"] = str(exc)[:150]
        else:
            trace["seated"] = shifts
    return proposed, trial


def prove_addition(
    hero: Record, added: list[str], after: Record, measured: Record, contacts: Record, trace: Record
) -> None:
    """复核补件的实际轮廓、独立身份、全部声明接点和至少一个视角的真实有效像素。"""
    if not added:
        return
    key = added[0]
    row = next(r for r in after["identity"]["members"] if r["id"] == key)
    joints = [r for r in after["joints"] if key in {r["child"], r["parent"]}]
    endpoints = [r for r in contacts["contacts"] if key in {r["child"], r["parent"]}]
    visible = {}
    for name in ("front", "side"):
        obj = next(o for o in after[name]["objects"] if o["id"] == key)
        visible[name] = round(obj["projected"] * obj["transmission"], 3)
    obj = next(o for o in hero["objects"] if o["id"] == key)
    kind = next(m["type"] for m in hero["meshes"] if m["id"] == obj["mesh"])
    trace["proof"] = {
        "identity": row,
        "kind": kind,
        "effective": visible,
        "joints": joints,
        "ends": endpoints,
    }
    if row["status"] != "direct" or row["instances"] != [key]:
        raise ValueError("无法确认补件独立身份")
    if (
        not joints
        or any(r["relative"] > 0.0001 for r in joints)
        or any(not r["satisfied"] for r in endpoints)
    ):
        raise ValueError("新增件必须贴合原设计的全部接点")
    if any(key in {r["id"], r.get("parent")} for r in measured["issues"] + contacts["issues"]):
        raise ValueError("新增件轮廓或装配关系仍未通过实测")
    if max(visible.values()) < 3:
        raise ValueError("补件两机位均不可辨")
