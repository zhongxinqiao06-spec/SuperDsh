"""P2 实机验收。只连接 studio_chat_ui 的合成账号，模型凭据由临时平台保管。"""

import base64
import hashlib
import os
import time
from pathlib import Path
from uuid import uuid4

import httpx

CASES = {
    "tide": (
        "鲸渡",
        "《鲸渡》请参考附件的整体构图与光色。深夜的未来港城，透视消失点在河道尽头，高楼两岸密布窗灯和竖排霓虹招牌；下方横跨水面的高架列车，水中倒影、雾光与金色游鱼光带；上空一条巨大的半透明蓝鲸向左游动，要有饱满流线的头身、背鳍、双胸鳍、收细的尾柄与分叉尾叶，腹部发光，粒子环绕，游动自然。",
    ),
    "summit": (
        "云海天文站",
        "《云海天文站》无参考图。黄昏高空，暖铜配孔雀绿的山巅观测站，主角是一座有多层同心传动环、精密支架、带镜筒与发光透镜的大型天文望远镜。背后分瓣穹顶，外围悬空环形栈道、护栏、桁架桥通往远处大小与高度各异的岩石浮岛，暖窗、云雾与流动的萤火，星轨仪缓慢旋转。注意各结构有真实连接，远近有层次，能从侧面绕看。",
    ),
}
BRIEF = "请在三维空间自主完成完整场景，不要用平面插画。我要能看三维主场景、真实运动短片和带此短片的可自由漫游多机位交互作品。先建模复核，再制作运镜短片，最后从同一场景变换镜头做交互包，均要实际调用工具生成候选。你自主设计参数、构图与造型，不需要我确认中间步骤。不要自行发布。"


def login() -> httpx.Client:
    client = httpx.Client(
        base_url="http://127.0.0.1:18092/api/",
        headers={"Origin": "http://localhost:5186", "X-SuperDsh-Agent-Preparation": "deferred"},
        timeout=200,
        trust_env=False,
    )
    auth = client.post(
        "auth/login",
        json={
            "identifier": "test-director",
            "password": "Synthetic-director-123!",
            "clientType": "native",
        },
    )
    auth.raise_for_status()
    client.headers["Authorization"] = "Bearer " + auth.json()["accessToken"]
    return client


def checked(response: httpx.Response) -> dict:
    if response.status_code >= 400:
        raise AssertionError((response.status_code, response.text[:220]))
    return response.json()


def run() -> None:
    key = os.environ["P2_CASE"]
    title, brief = CASES[key]
    out = Path(os.environ["WEB_ADMIN_VALIDATION_DIR"]) / key
    out.mkdir(exist_ok=True)
    client = login()
    base = "studio/chat/threads"
    assert "scene" in checked(client.get("studio/chat/capabilities"))["outputs"]
    if os.getenv("P2_READ_ONLY") or os.getenv("P2_FOLLOW"):
        sid = (out / "session.txt").read_text()
        assert sid.startswith("sess_") and sid[5:].isalnum()
    else:
        sid = checked(client.post(base, json={"requestKey": "p2-" + key}))["sessionId"]
    url = base + "/" + sid
    (out / "session.txt").write_text(sid)
    if not os.getenv("P2_READ_ONLY"):
        checked(client.post(url + "/runtime/prepare"))
        for _ in range(120):
            state = checked(client.get(url + "/runtime"))["agent"]["status"]
            if state == "running":
                break
            assert state != "error"
            time.sleep(1)
    prompt = brief + BRIEF
    attachments = []
    follow = os.getenv("P2_FOLLOW")
    if follow:
        prompt = follow
    elif key == "tide" and not os.getenv("P2_READ_ONLY"):
        img = Path(os.environ["P2_REFERENCE"]).read_bytes()
        item = checked(
            client.post(
                "sessions/" + sid + "/attachments",
                json={
                    "name": "reference.png",
                    "mediaType": "image/png",
                    "contentBase64": base64.b64encode(img).decode(),
                },
            )
        )["attachment"]
        attachments.append({k: item[k] for k in ("fileId", "size", "mediaType", "name", "sha256")})
        assert hashlib.sha256(img).hexdigest() == item["sha256"]
        prompt += (
            "\n\n【画面操作】本轮参考图请先调用 studio_chat_media，attachmentId="
            + item["fileId"]
            + "。读图不成功时停止并提示，不能猜测。"
        )
    if os.getenv("P2_READ_ONLY") != "1":
        checked(
            client.post(
                "sessions/" + sid + "/runtime/messages",
                json={"text": prompt, "attachments": attachments, "clientMessageId": uuid4().hex},
            )
        )
        print("已提交", title, flush=True)
    last = ""
    start = time.monotonic()
    while time.monotonic() - start < 1200:
        time.sleep(3)
        state = checked(client.get("sessions/" + sid + "/snapshot"))["session"]["status"]
        data = checked(client.get(url))
        cards = data["candidates"]
        status = str((state, [(c["kind"], c["checked"]) for c in cards]))
        if status != last:
            last = status
            print(round(time.monotonic() - start), status, flush=True)
        for i, c in enumerate(cards):
            path = out / (str(i + 1) + "-" + c["kind"])
            for role, ext in {
                "scene": [("cover", "png"), ("viewer", "html")],
                "interaction": [("page", "html"), ("viewer", "webgl.html")],
                "video": [("video", "mp4")],
                "image": [("cover", "png")],
            }[c["kind"]]:
                target = path.with_suffix("." + ext)
                if target.exists():
                    continue
                r = client.get(url + "/candidates/" + c["ref"] + "/media/" + role)
                if r.status_code == 200:
                    target.write_bytes(r.content)
                else:
                    print("预览失败", role, r.status_code, r.text[:90], flush=True)
        if state in ("idle", "error") and time.monotonic() - start > 4:
            break
    assert state == "idle"
    if os.getenv("P2_SAVE") != "1":
        return
    walk = next(
        c
        for c in reversed(cards)
        if c["kind"] == "interaction" and c.get("movieRef") and c["checked"] is True
    )
    movie = next(c for c in cards if c["ref"] == walk["movieRef"])
    picks = {"scene": movie["parentRef"], "video": movie["ref"], "interaction": walk["ref"]}
    for kind, ext, role in (
        ("scene", "png", "image"),
        ("video", "mp4", "video"),
        ("interaction", "zip", "interaction"),
    ):
        selected = next(c for c in cards if c["ref"] == picks[kind] and c["kind"] == kind)
        current = checked(client.get(url))
        if (
            any(v["candidate"]["ref"] == selected["ref"] for v in current["versions"])
            and (out / (kind + ".json")).exists()
        ):
            continue
        revision = current["revision"]
        prepared = checked(
            client.post(
                url + "/deliveries",
                json={
                    "ref": selected["ref"],
                    "title": title,
                    "revision": revision,
                    "requestKey": "save-" + uuid4().hex,
                },
            )
        )
        saved = checked(
            client.post(
                url + "/deliveries/" + prepared["id"] + "/confirm",
                json={"planHash": prepared["planHash"]},
            )
        )
        assert saved["state"] == "committed"
        (out / "work.txt").write_text(saved["workId"])
        link = "studio/chat/works/" + saved["workId"] + "/versions/" + saved["id"] + "/"
        for name, suffix in ((role, ext), ("source", "json")):
            file = client.get(link + name)
            file.raise_for_status()
            if name == role:
                assert hashlib.sha256(file.content).hexdigest() == selected["sha256"]
            (out / (kind + "." + suffix)).write_bytes(file.content)
        for view in {"scene": ["viewer"], "video": [], "interaction": ["page", "viewer"]}[kind]:
            content = client.get(link + view)
            content.raise_for_status()
            (out / (kind + "-" + view + ".html")).write_bytes(content.content)
        info = checked(
            client.get("studio/works", params={"mode": "chat", "focusId": saved["workId"]})
        )
        assert info["focusFound"] and any(
            w["versionId"] == saved["id"] and w["mediaKind"] == kind for w in info["items"]
        )
        print("确认入库", kind, saved["version"], flush=True)
    client.close()


if __name__ == "__main__":
    run()
