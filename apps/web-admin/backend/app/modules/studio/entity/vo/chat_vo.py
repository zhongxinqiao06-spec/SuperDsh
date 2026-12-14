"""对话创作仅接受稳定操作键。账号、模型和运行位置均由服务端给出。"""

from pydantic import BaseModel, ConfigDict, Field


class CreateChatThread(BaseModel):
    """同一账号重试同一操作键时返回原会话。"""

    model_config = ConfigDict(extra="forbid", strict=True)
    requestKey: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,96}$")


class CreateChatRender(CreateChatThread):
    """只接受本次已复核的候选，画幅和机位由服务端重开。"""

    ref: str = Field(pattern=r"^(image|video|interaction)_[a-f0-9]{64}$")
    revision: int = Field(ge=0)
    seconds: int = Field(ge=2, le=12)
    fps: int = Field(ge=2, le=30)
    confirmed: bool


class PrepareChatWork(CreateChatThread):
    """仅选择实际候选；摘要和文件集合从真实回执取得。"""

    ref: str = Field(pattern=r"^(image|video|interaction)_[a-f0-9]{64}$")
    title: str = Field(min_length=1, max_length=100, pattern=r"\S")
    revision: int = Field(ge=0)


class ConfirmChatWork(BaseModel):
    """确认必须指向本人本次预检的完整方案。"""

    model_config = ConfigDict(extra="forbid", strict=True)
    planHash: str = Field(pattern=r"^[a-f0-9]{64}$")


class ArchiveChatWork(CreateChatThread):
    """按目录修订归档或恢复，不改变已交付版本号。"""

    archived: bool
    revision: int = Field(ge=1)
