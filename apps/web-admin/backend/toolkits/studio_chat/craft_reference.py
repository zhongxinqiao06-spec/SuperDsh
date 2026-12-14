"""从拍摄框向外取样，选择能保留边缘与小型附件的前景测量窗口。"""

from toolkits.studio_chat.craft_silhouette import silhouette
from toolkits.studio_chat.creative_session import Record


def contour_window(reference: bytes | None, rect: list[float]) -> list[float]:
    """扩框前要求前景与主体窗口相交，置信度相近时保留较小窗口。"""
    if not reference:
        return rect
    left, top, right, bottom = rect
    best, score = rect, 0.0
    for gain in (0.0, 0.05, 0.1, 0.2):
        dx, dy = (right - left) * gain, (bottom - top) * gain
        window = [
            max(0.0, left - dx),
            max(0.0, top - dy),
            min(1200.0, right + dx),
            min(700.0, bottom + dy),
        ]
        sample = silhouette(reference, window)
        if not sample:
            continue
        a, b, c, d = sample["bounds"]
        if not (left <= (a + c) / 2 <= right and top <= (b + d) / 2 <= bottom):
            continue
        quality = sample["confidence"] - gain * 0.25
        if quality > score:
            best, score = window, quality
    return best


def profile(reference: bytes | None, rect: list[float], spec: Record | None = None) -> Record:
    """所有候选在同一个窗口上测量。无可靠信号时不施加形状约束。"""
    return silhouette(reference, contour_window(reference, rect), spec)
