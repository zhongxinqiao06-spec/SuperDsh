"""离线复核冻结总图、局部分支和资源回收；不调模型或渲染器。"""

import asyncio
import json
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from threading import Barrier, get_ident

import pytest

from app.workers.processes import ProcessWorkers, WorkFunction
from toolkits.studio_chat.art_movie import Shots
from toolkits.studio_chat.creative_session import CreativeSession, Record
from toolkits.studio_chat.workspace import encode, sha
from toolkits.studio_chat.world_assembly import Prototype, assemble, assignments, revision
from toolkits.studio_chat.world_asset import compile_asset
from toolkits.studio_chat.world_direction import Cut, Stage, revise
from toolkits.studio_chat.world_plan import WorldPlan
from toolkits.studio_chat.world_workshop import build_groups, single_unit


def _plan(count: int = 3) -> WorldPlan:
    shared: Record = {
        "design": "固定装配组",
        "color": "#856241",
        "size": [2, 2, 2],
        "base": [0, 0, 0],
    }
    row: Record = {
        **shared,
        "base": [-4, 1, -3],
        "count": count,
        "step": [4, 0, 0],
        "jitter": [0.8, 0.2, 0.7],
        "variation": 0.25,
    }
    return WorldPlan.model_validate(
        {
            "title": "台架",
            "concept": "台上展示",
            "action": "静止",
            "seed": 2048,
            "cameras": [{"eye": [x, 4, 14], "target": [0, 1, 0]} for x in [0, 4, -4, 2]],
            "light": {"direction": [1, 1, 0]},
            "effects": {},
            "ambient": 0.25,
            "background": "#234567",
            "horizon": "#aabbcc",
            "slots": [
                {**shared, "id": "actor", "detail": True},
                {**row, "id": "base", "detail": True},
                {**row, "id": "cap", "size": [2, 0.5, 2], "base": [-4, 200, -3], "on": "base"},
            ],
        }
    )


def _design(count: int = 1) -> Record:
    return {
        "materials": [{"id": "coat", "color": "#225588"}],
        "parts": [
            {
                "id": "unit",
                "kind": "box",
                "size": [1, 1, 1],
                "mat": "coat",
                "count": count,
                "step": [0, 1, 0],
            }
        ],
    }


def _part(p: WorldPlan, name: str) -> Prototype:
    data = compile_asset(_design(), **assignments(p)[name])
    return Prototype(revision(p), name, sha(encode(data)), data)


def _scene(plan: WorldPlan) -> Stage:
    spec, ids = assemble(plan, [])
    shots = Shots.model_validate(
        {
            "main": "主视",
            "views": [{"name": str(i), "camera": plan.cameras[i]} for i in (1, 2)],
            "tracks": [
                {"target": "camera", "property": "eye", "keys": [[0, 0, 4, 14], [59, 2, 4, 14]]}
            ],
        }
    )
    return Stage(plan, spec, ids, shots, {})


def _cut(**fields: object) -> Cut:
    return Cut.model_validate(
        {"motion": {"type": "static"}, "choice": "A", "reason": "优化布景", **fields}
    )


def test_assembled_in_plan_order_reuses_geometry_without_losing_anchors() -> None:
    plan = _plan()
    actor, base = _part(plan, "actor"), _part(plan, "base")
    frozen = deepcopy([actor, base])
    spec, focus = assemble(plan, [base, actor])
    assert (spec, focus) == assemble(plan, [actor, base])
    assert [actor, base] == frozen and focus == ["actor.unit"]
    assert len(spec["meshes"]) == 1
    assert len({o["mesh"] for o in spec["objects"]}) == 1
    assert len({o["material"] for o in spec["objects"]}) == 3
    by_id = {o["id"]: o for o in spec["objects"]}
    assert len(by_id) == 7
    for i in range(3):
        lower, upper = by_id[f"base.unit.{i}"], by_id[f"cap.proxy.{i}"]
        assert upper["position"][::2] == pytest.approx(lower["position"][::2])
        top = lower["position"][1] + lower["scale"][1] / 2
        assert upper["position"][1] - upper["scale"][1] / 2 == pytest.approx(top)


def test_revision_does_not_mutate_frozen_plan_and_rejects_old_output() -> None:
    plan = _plan()
    part = _part(plan, "actor")
    original = revision(plan)
    changed = revise(plan, _cut(edits=[{"id": "actor", "base": [2, 0, 1]}], world={"ambient": 0.4}))
    assert revision(plan) == original and revision(changed) != original
    assert changed.slots[0].base == [2, 0, 1] and plan.slots[0].base == [0, 0, 0]
    with pytest.raises(ValueError, match="过期"):
        assemble(changed, [part])
    part.fragment["objects"][0]["position"][0] = 42
    with pytest.raises(ValueError, match="变更"):
        assemble(plan, [part])


@pytest.mark.parametrize(
    "fields",
    [
        {"remove": ["actor"]},
        {"remove": ["base"]},
        {"remove": ["cap"], "edits": [{"id": "cap"}]},
        {"edits": [{"id": "base"}, {"id": "base"}]},
        {"edits": [{"id": "outside"}]},
        {"add": [{"id": "actor"}]},
        {"world": {"slots": []}},
    ],
)
def test_revise_refuses_invalid_graph(fields: Record) -> None:
    with pytest.raises(ValueError):
        revise(_plan(), _cut(**fields))


def test_fresh_hash_does_not_grant_foreign_scope() -> None:
    p = _plan()
    actor = _part(p, "actor")
    with pytest.raises(ValueError, match="重复"):
        assemble(p, [actor, actor])
    with pytest.raises(ValueError, match="未知"):
        assemble(p, [replace(actor, slot="cap")])
    for field in ["mesh", "material", "id"]:
        frag = deepcopy(actor.fragment)
        frag["objects"][0][field] = "base.foreign"
        with pytest.raises(ValueError, match="越权|其他组"):
            assemble(p, [replace(actor, source=sha(encode(frag)), fragment=frag)])


def test_repeated_unit_does_not_remove_independent_local_repeat() -> None:
    slot = _plan().slots[1]
    raw = _design(slot.count)
    assert single_unit(raw, slot) == raw
    raw["parts"][0]["step"] = slot.step
    unit = single_unit(raw, slot)
    assert "count" not in unit["parts"][0] and "step" not in unit["parts"][0]
    assert raw["parts"][0]["count"] == slot.count


class _Inline(ProcessWorkers):
    """只在当前临时目录执行正式编译回调，进程池调度由其专门测试覆盖。"""

    async def _run(self, function: WorkFunction, payload: Record, duration: float) -> Record:
        return function(payload, str(self.root / "offline"))


def _answer(data: Record) -> Record:
    return {
        "model": "deepseek-flash",
        "choices": [{"finish_reason": "stop", "message": {"content": json.dumps(data)}}],
    }


def _slot(request: Record) -> str:
    content = request["messages"][1]["content"][0]["text"]
    return str(json.JSONDecoder().raw_decode(content)[0]["当前委托"]["id"])


@pytest.mark.asyncio
async def test_parallel_branches_join_in_order_and_charge_failed_attempts(tmp_path: Path) -> None:
    # 两个线程在首次请求互相等待，确保实际重叠。父线程按委托顺序落盘。
    sync = Barrier(2, timeout=5)
    caller = get_ident()
    journal: dict[str, bytes] = {}

    def save(name: str, blob: bytes) -> None:
        assert caller == get_ident() and name not in journal
        journal[name] = blob

    def send(request: Record) -> Record:
        key = _slot(request)
        if "上版未通过" not in request["messages"][1]["content"][0]["text"]:
            sync.wait()
        return _answer(_design() if key == "actor" else {"materials": [], "parts": []})

    task = CreativeSession("主体与基座", send, journal=save, budget=10)
    built = await build_groups(task, _Inline(tmp_path), _scene(_plan()), b"sheet", parallel=True)
    assert task.calls == 3
    assert list(built.failed) == ["base"]
    assert [p.slot for p in built.parts] == ["actor"]
    assert list(journal) == [
        "asset-contracts.json",
        "world-asset-0-1.json",
        "world-asset-1-1-invalid.json",
        "world-asset-1-2-invalid.json",
        "asset-outputs.json",
    ]
    assert not await asyncio.to_thread(lambda: list(tmp_path.iterdir()))


@pytest.mark.asyncio
async def test_parallel_preflight_blocks_insufficient_budget_and_foreign_slot(
    tmp_path: Path,
) -> None:
    task = CreativeSession("禁止未授权任务", lambda _: pytest.fail("不能发出请求"), budget=7)
    scene = _scene(_plan())
    with pytest.raises(ValueError, match="预算不足"):
        await build_groups(task, _Inline(tmp_path), scene, b"sheet", parallel=True)
    with pytest.raises(ValueError, match="无效"):
        await build_groups(task, _Inline(tmp_path), scene, b"sheet", fixes={"cap": "改色"})
    assert task.calls == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("overflow", [False, True])
async def test_reclaim_validates_expanded_world_not_just_template(
    tmp_path: Path, overflow: bool
) -> None:
    plan = _plan(count=60)
    limit = assignments(plan)["base"]["objects"]
    # 单个原型都能放下 8 件，但 8×60 加上另两组已经超出整景的 512 件。
    amount = 8 if overflow else limit + 1
    assert limit < amount <= 8

    def send(request: Record) -> Record:
        return _answer(_design(amount if _slot(request) == "base" else 1))

    task = CreativeSession("复用剩余配额", send, budget=8)
    result = await build_groups(task, _Inline(tmp_path), _scene(plan), b"sheet")
    assert task.calls == 2 and ("base" in result.failed) == overflow
    assert ("base" in result.designs) != overflow
    spec, _ = assemble(plan, result.parts)
    assert len(spec["objects"]) == 1 + 60 * (2 if overflow else amount + 1)


@pytest.mark.asyncio
async def test_conflict_during_build_prevents_late_output(tmp_path: Path) -> None:
    scene = _scene(_plan())

    def send(request: Record) -> Record:
        if _slot(request) == "actor":
            scene.plan.seed += 1
        return _answer(_design())

    journal: dict[str, bytes] = {}
    task = CreativeSession("过期委托", send, budget=8, journal=journal.__setitem__)
    with pytest.raises(ValueError, match="总图变更"):
        await build_groups(task, _Inline(tmp_path), scene, b"sheet")
    assert "asset-outputs.json" not in journal
    assert not await asyncio.to_thread(lambda: list(tmp_path.iterdir()))


@pytest.mark.asyncio
async def test_transport_failure_is_not_a_retryable_design_error(tmp_path: Path) -> None:
    attempts: list[str] = []
    journal: dict[str, bytes] = {}

    def disconnected(request: Record) -> Record:
        attempts.append(_slot(request))
        raise ConnectionError("transport interrupted")

    task = CreativeSession("中断不能自动重发", disconnected, journal=journal.__setitem__, budget=12)
    with pytest.raises(ConnectionError):
        await build_groups(task, _Inline(tmp_path), _scene(_plan()), b"sheet")
    assert attempts == ["actor"] and "asset-outputs.json" not in journal


@pytest.mark.asyncio
@pytest.mark.parametrize("had_design", [False, True])
async def test_refit_only_reopens_requested_slot_and_accepts_missing_prior(
    tmp_path: Path, had_design: bool
) -> None:
    # 前一轮某分支未产出可用设计时，仍应允许该项单独重建。不能误用相邻组的原型。
    prior = {"actor": _design()}
    if had_design:
        prior["base"] = _design(2)
    snapshot = deepcopy(prior)
    instruction = "替换受损承托件"

    def send(request: Record) -> Record:
        info = json.loads(request["messages"][1]["content"][0]["text"])
        assert info["当前委托"]["id"] == "base"
        assert info["原设计"] == prior.get("base")
        assert instruction in info.values()
        return _answer(_design())

    task = CreativeSession("单件返修", send, budget=7)
    result = await build_groups(
        task, _Inline(tmp_path), _scene(_plan()), b"sheet", fixes={"base": instruction}, prior=prior
    )
    assert task.calls == 1 and prior == snapshot and not result.failed
    assert [item.slot for item in result.parts] == ["base"]
