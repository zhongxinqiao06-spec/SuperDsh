"""图层工程仅描述受限绘图指令。独立源稿可以离线重绘，不执行用户提供的程序。"""

from base64 import b64decode, b64encode
from io import BytesIO

from toolkits.studio_chat.graphics import GraphicResult, graphic_draw, raster_edit
from toolkits.studio_chat.media_decode import MAX_BYTES, decode_image


def normalized_png(data: bytes) -> bytes:
    """导出可编辑底图时只保留校正后的像素，不回写元数据或原始附件路径。"""
    with decode_image(data, max_side=4096, max_pixels=4_194_304) as image, BytesIO() as output:
        image.info.clear()
        image.save(output, "PNG")
        if output.tell() > MAX_BYTES:
            raise ValueError("底图过大，请减小尺寸")
        return output.getvalue()


def source_document(record: dict[str, object], base: bytes | None) -> dict[str, object]:
    """导出原始图层，局部修改另含可恢复底图。对照页与裁片不能冒充工程。"""
    action = record["action"]
    source = record["source"]
    if action in ("draw", "scene"):
        return {"action": action, "spec": source}
    if action == "edit" and isinstance(source, dict) and base is not None:
        return {
            "action": "edit",
            "basePng": b64encode(base).decode("ascii"),
            "region": source["region"],
            "spec": source["spec"],
        }
    raise ValueError("请选择可编辑的绘图或局部修改候选")


def reopen_document(document: dict[str, object]) -> GraphicResult:
    """从明确声明的画布或局部工程重绘，禁止外部资源和任意路径。"""
    spec = document.get("spec")
    if not isinstance(spec, dict):
        raise ValueError("源稿缺少图层规格")
    if document.get("action") == "draw" and set(document) == {"action", "spec"}:
        return graphic_draw(spec)
    if document.get("action") == "scene" and set(document) == {"action", "spec"}:
        from toolkits.studio_chat.scene import render_scene, validate_scene

        scene = validate_scene(spec)
        return GraphicResult(
            render_scene(scene), scene, int(str(scene["width"])), int(str(scene["height"]))
        )
    base = document.get("basePng")
    region = document.get("region")
    if (
        document.get("action") == "edit"
        and set(document) == {"action", "spec", "region", "basePng"}
        and isinstance(base, str)
        and len(base) <= (MAX_BYTES + 2) // 3 * 4
        and isinstance(region, list)
    ):
        return raster_edit(b64decode(base, validate=True), region, spec)
    raise ValueError("无法读取该图层工程")
