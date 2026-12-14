"""私有工作稿使用不可变内容寻址。调用方在每次调用前重新授权，引用本身不授予访问权。"""

import hashlib
import json
import os
import re
from pathlib import Path
from uuid import uuid4

from app.infrastructure.errors import DomainError
from toolkits.studio_chat.media_decode import MAX_BYTES


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def encode(value: object) -> bytes:
    """只接受标准 JSON。相同版本的键顺序差异不能产生第二份文件。"""
    return json.dumps(
        value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False
    ).encode()


class Workspace:
    """每个用户和冻结绑定一份目录，外部只能传递类型化引用，不能传递文件名。"""

    def __init__(self, owner_root: Path, scope: str) -> None:
        if not re.fullmatch("[0-9a-f]{64}", scope):
            raise DomainError(403, "创作空间身份无效")
        self.root = owner_root.resolve()
        self.directory = self.root / "studio-chat" / scope

    def _path(self, key: str) -> Path:
        if not re.fullmatch(r"[0-9a-f]{64}\.(json|png|mp4|zip)", key):
            raise DomainError(422, "创作文件引用无效")
        path = self.directory / key
        # 根目录已由宿主核实。其下只接受固定目录名和十六进制摘要，每次读写均
        # 逐级拒绝符号链接及 Windows 目录联接，避免并发新建时解析尚不存在的路径。
        for node in (self.directory.parent, self.directory, path):
            if node.is_symlink() or node.is_junction():
                raise DomainError(403, "创作文件不在授权范围")
        return path

    def read(self, key: str, limit: int = MAX_BYTES) -> bytes:
        """读取前限尺寸，读取后重新核验摘要。"""
        path = self._path(key)
        if not path.is_file():
            raise DomainError(404, "创作文件不可用，请检查当前会话和版本")
        if path.stat().st_size > limit:
            raise DomainError(413, "创作文件超过限制")
        data = path.read_bytes()
        if sha(data) != key.split(".")[0]:
            raise DomainError(409, "创作文件已改变，请重新检查候选")
        return data

    def valid_prefix(self, keys: list[str]) -> int:
        """只用于任务独占的帧缓存。检测丢失及损坏，清理损坏帧，禁止触碰源稿。"""
        verified: set[str] = set()
        count = 0
        for index, key in enumerate(keys):
            if key not in verified:
                if not key.endswith(".png"):
                    raise DomainError(409, "帧缓存记录无效")
                try:
                    self.read(key)
                except DomainError as exc:
                    if exc.status not in {404, 409, 413}:
                        raise
                    self._path(key).unlink(missing_ok=True)
                    continue
                verified.add(key)
            if count == index:
                count += 1
        return count

    def discard_frames(self) -> None:
        """只清理独占的帧缓存目录。保留任何意外文件，拒绝联接和符号链接。"""
        self._path("0" * 64 + ".png")
        if self.directory.is_dir():
            for path in self.directory.iterdir():
                if re.fullmatch(r"[0-9a-f]{64}\.png", path.name):
                    self._path(path.name).unlink(missing_ok=True)
                elif (
                    re.fullmatch(r"[0-9a-f]{32}\.partial", path.name)
                    and not path.is_symlink()
                    and not path.is_junction()
                ):
                    path.unlink(missing_ok=True)
            self.directory.rmdir()

    def store(self, data: bytes, extension: str) -> str:
        """同摘要只复用已经验真的文件。写入中断不留下可读的半成品。"""
        key = f"{sha(data)}.{extension}"
        path = self._path(key)
        if path.exists():
            self.read(key, len(data))
            return key
        self.directory.mkdir(parents=True, exist_ok=True)
        temporary = self.directory / (uuid4().hex + ".partial")
        try:
            with temporary.open("xb") as output:
                output.write(data)
                output.flush()
                os.fsync(output.fileno())
            # 只允许原子首次发布。Windows 不能替换已被另一读取器打开的文件，
            # POSIX rename 又会覆盖已有目标，故分别使用不覆盖目标的同目录操作。
            try:
                if os.name == "nt":
                    temporary.rename(path)
                else:
                    os.link(temporary, path)
            except OSError:
                if not path.is_file():
                    raise
                self.read(key, len(data))
        finally:
            temporary.unlink(missing_ok=True)
        return key

    def put(self, kind: str, record: dict[str, object]) -> str:
        """草稿和候选的类型、来源、规格一起参与版本摘要。"""
        data = encode({**record, "kind": kind})
        if len(data) > 512 * 1024:
            raise DomainError(413, "工作稿内容过大，请减少图层或文字")
        key = self.store(data, "json")
        return kind + "_" + key.removesuffix(".json")

    def preview(self, ref: str) -> bytes:
        """仅返回本工作区生成的预览 PNG。拒绝原始附件、工作稿 JSON 和文件路径。"""
        key = str(self.get(ref, "image").get("png"))
        if not key.endswith(".png"):
            raise DomainError(409, "该候选没有可用的预览")
        return self.read(key)

    def get(self, ref: str, kind: str) -> dict[str, object]:
        """不同类型的引用不能互换，旧稿仍能通过原引用读取。"""
        if not ref.startswith(kind + "_"):
            raise DomainError(422, "请选择当前会话中匹配的工作稿或候选")
        raw = self.read(ref.removeprefix(kind + "_") + ".json", 512 * 1024)
        record = json.loads(raw)
        if not isinstance(record, dict) or record.get("kind") != kind:
            raise DomainError(409, "工作稿类型不匹配")
        return record
