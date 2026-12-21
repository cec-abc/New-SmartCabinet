"""共享色环采样与匹配纯函数：标定软件写侧与生产读侧共用同一口径。"""
from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol

import numpy as np

## @file edge/modules/recognition/color_sampling.py
## @brief 纯计算模块：颜色区间匹配、单环投票、期望色诊断，不依赖 GUI 与任何引擎实例
## @author 袁燕

ARRAY_FIRST_INDEX: int = 0
HUE_INDEX: int = 0
SATURATION_INDEX: int = 1
VALUE_INDEX: int = 2
RED_COLOR_CODE: int = 0
YELLOW_GREEN_CODE: int = 2
GREEN_COLOR_CODE: int = 3
RED_RING_SECOND_MIN: int = 165
HSV_H_MAX: int = 179
## display_stable：实拍绿色右边缘 H=53 仍属绿色，黄绿上界收至49、绿下界扩至50
DISPLAY_YELLOW_GREEN_H_MAX: int = 49
DISPLAY_GREEN_H_MIN: int = 50
## @brief 小样本阈值：像素数不超过该值时用标量路径，避免numpy批量掩码的固定开销
SCALAR_SAMPLE_PIXEL_MAX: int = 32
## @brief 矩形兜底采样窗口边长（奇数）
RECT_FALLBACK_SIZE: int = 5


class ColorEntryLike(Protocol):
    ## @brief 色号（ColorEntry.code / ColorSpec.id 兼容）
    code: int
    hMin: int
    hMax: int
    sMin: int
    sMax: int
    vMin: int
    vMax: int


@dataclass(frozen=True)
class RingColorSample:
    ## @brief 0~5 色号；未命中/不可信为 None
    code: int | None
    ## @brief winner 命中票数 / 命中像素数
    agreement: float
    ## @brief 命中像素数 / 采样像素数
    validRatio: float
    matched: int
    total: int
    reason: str = ""


def _entryCode(entry: ColorEntryLike) -> int:
    code = getattr(entry, "code", None)
    if code is None:
        code = getattr(entry, "id", None)
    return int(code)


def hsvMatchesEntry(
    hsv: tuple[int, int, int], entry: ColorEntryLike, policy: str = "display_stable",
) -> bool:
    """判断单个 HSV 是否命中色号区间；display_stable 修正绿/黄绿边界。"""
    hue, saturation, value = (int(hsv[0]), int(hsv[1]), int(hsv[2]))
    code = _entryCode(entry)
    if code == YELLOW_GREEN_CODE and policy == "display_stable":
        hueOk = entry.hMin <= hue <= min(entry.hMax, DISPLAY_YELLOW_GREEN_H_MAX)
    elif code == GREEN_COLOR_CODE and policy == "display_stable":
        hueOk = min(entry.hMin, DISPLAY_GREEN_H_MIN) <= hue <= entry.hMax
    else:
        hueOk = entry.hMin <= hue <= entry.hMax
    if code == RED_COLOR_CODE and RED_RING_SECOND_MIN <= hue <= HSV_H_MAX:
        hueOk = True
    return (
        hueOk
        and entry.sMin <= saturation <= entry.sMax
        and entry.vMin <= value <= entry.vMax
    )


## @brief 归一化色表缓存上限；生产与标定各持一份色表，保留少量即可
NORMALIZED_ENTRY_CACHE_MAX: int = 4
## @brief 归一化色表缓存：保留对象强引用，避免对象ID复用并消除重复排序
_NORMALIZED_ENTRY_CACHE: dict[
    int, tuple[object, list[tuple[int, ColorEntryLike]]]
] = {}


## @brief 把色表归一成按色号升序的 0~5 列表
#  @param entries 色表序列或字典
#  @return 按色号排序的 (色号, 色表项) 列表
def _normalizedColorEntries(
    entries: Sequence[ColorEntryLike] | dict[int, ColorEntryLike],
) -> list[tuple[int, ColorEntryLike]]:
    cacheKey = id(entries)
    cached = _NORMALIZED_ENTRY_CACHE.get(cacheKey)
    if cached is not None and cached[ARRAY_FIRST_INDEX] is entries:
        return cached[1]
    if isinstance(entries, dict):
        items = [(int(code), entry) for code, entry in entries.items()]
    else:
        items = [(_entryCode(entry), entry) for entry in entries]
    normalized = sorted(
        (item for item in items if item[ARRAY_FIRST_INDEX] <= 5),
        key=lambda item: item[ARRAY_FIRST_INDEX],
    )
    if cacheKey not in _NORMALIZED_ENTRY_CACHE:
        while len(_NORMALIZED_ENTRY_CACHE) >= NORMALIZED_ENTRY_CACHE_MAX:
            _NORMALIZED_ENTRY_CACHE.pop(next(iter(_NORMALIZED_ENTRY_CACHE)))
    _NORMALIZED_ENTRY_CACHE[cacheKey] = (entries, normalized)
    return normalized


def colorOfHsv(
    hsv: tuple[int, int, int], entries: Sequence[ColorEntryLike] | dict[int, ColorEntryLike],
    policy: str = "display_stable",
) -> int | None:
    """HSV 查色号；序列按 id/code，字典按 key，命中第一个即返回。"""
    for code, entry in _normalizedColorEntries(entries):
        if hsvMatchesEntry(hsv, entry, policy):
            return code
    return None



def sampleRingColor(
    hsvFrame: np.ndarray, cx: float, cy: float, radius: float,
    entries: Sequence[ColorEntryLike] | dict[int, ColorEntryLike],
    coreRatio: float, confidenceMin: float, validRatioMin: float,
    policy: str = "display_stable",
) -> RingColorSample:
    """单环圆盘采样与等权投票；纯函数、无 GUI/状态，可被标定与生产共用。"""
    height, width = int(hsvFrame.shape[0]), int(hsvFrame.shape[1])
    safeRadius = max(1.0, float(radius))
    left = max(0, int(np.floor(cx - safeRadius)))
    top = max(0, int(np.floor(cy - safeRadius)))
    right = min(width - 1, int(np.ceil(cx + safeRadius)))
    bottom = min(height - 1, int(np.ceil(cy + safeRadius)))
    if left > right or top > bottom:
        return RingColorSample(None, 0.0, 0.0, 0, 0, "out_of_frame")
    gridY, gridX = np.ogrid[top:bottom + 1, left:right + 1]
    coreRadius = safeRadius * float(coreRatio)
    mask = (gridX - cx) ** 2 + (gridY - cy) ** 2 <= coreRadius ** 2
    pixels = hsvFrame[top:bottom + 1, left:right + 1][mask]
    total = int(len(pixels))
    if total == 0:
        return RingColorSample(None, 0.0, 0.0, 0, 0, "no_pixels")
    normalizedEntries = _normalizedColorEntries(entries)
    counts: dict[int, int] = {}
    if total <= SCALAR_SAMPLE_PIXEL_MAX:
        ## 小环只有十余个像素，逐像素查表比批量构建六个numpy掩码更快
        for pixel in pixels:
            sample = (
                int(pixel[HUE_INDEX]),
                int(pixel[SATURATION_INDEX]),
                int(pixel[VALUE_INDEX]),
            )
            for entryCode, entry in normalizedEntries:
                if hsvMatchesEntry(sample, entry, policy):
                    counts[entryCode] = counts.get(entryCode, 0) + 1
                    break
    else:
        hues = pixels[:, HUE_INDEX].astype(np.int16)
        saturations = pixels[:, SATURATION_INDEX].astype(np.int16)
        values = pixels[:, VALUE_INDEX].astype(np.int16)
        assigned = np.full(total, -1, dtype=np.int16)
        for entryCode, entry in normalizedEntries:
            hueMin = int(entry.hMin)
            hueMax = int(entry.hMax)
            if entryCode == YELLOW_GREEN_CODE and policy == "display_stable":
                hueMax = min(hueMax, DISPLAY_YELLOW_GREEN_H_MAX)
            elif entryCode == GREEN_COLOR_CODE and policy == "display_stable":
                hueMin = min(hueMin, DISPLAY_GREEN_H_MIN)
            hueOk = (hues >= hueMin) & (hues <= hueMax)
            if entryCode == RED_COLOR_CODE:
                hueOk |= (
                    (hues >= RED_RING_SECOND_MIN) & (hues <= HSV_H_MAX)
                )
            matches = (
                (assigned < 0)
                & hueOk
                & (saturations >= int(entry.sMin))
                & (saturations <= int(entry.sMax))
                & (values >= int(entry.vMin))
                & (values <= int(entry.vMax))
            )
            assigned[matches] = entryCode
        matchedCodes, matchedCounts = np.unique(
            assigned[assigned >= 0], return_counts=True,
        )
        counts = {
            int(code): int(count)
            for code, count in zip(matchedCodes, matchedCounts)
        }
    matched = int(sum(counts.values()))
    if matched == 0:
        return RingColorSample(None, 0.0, 0.0, 0, total, "no_color_match")
    validRatio = matched / total
    if validRatio < validRatioMin:
        return RingColorSample(None, 0.0, validRatio, matched, total, "low_valid_ratio")
    winner = max(counts, key=lambda code: (counts[code], -code))
    agreement = counts[winner] / matched
    if agreement < confidenceMin:
        return RingColorSample(None, agreement, validRatio, matched, total, "low_agreement")
    return RingColorSample(winner, agreement, validRatio, matched, total, "ok")


## @brief 单环矩形窗口兜底采样与等权投票；用于圆形小样本失败后的二次证据
#  @param hsvFrame 原图HSV三通道数组
#  @param cx 圆心X
#  @param cy 圆心Y
#  @param entries 颜色条目序列或字典
#  @param confidenceMin 一致率下限
#  @param validRatioMin 有效像素占比下限
#  @param policy 色号匹配策略
#  @return 采样证据；矩形窗口超出画面时按实际可见像素统计
def sampleRectColor(
    hsvFrame: np.ndarray, cx: float, cy: float,
    entries: Sequence[ColorEntryLike] | dict[int, ColorEntryLike],
    confidenceMin: float, validRatioMin: float,
    policy: str = "display_stable",
    size: int = RECT_FALLBACK_SIZE,
) -> RingColorSample:
    height, width = int(hsvFrame.shape[0]), int(hsvFrame.shape[1])
    half: int = max(0, (int(size) - 1) // 2)
    xCenter = int(round(cx))
    yCenter = int(round(cy))
    left = max(0, xCenter - half)
    top = max(0, yCenter - half)
    right = min(width - 1, xCenter + half)
    bottom = min(height - 1, yCenter + half)
    if left > right or top > bottom:
        return RingColorSample(None, 0.0, 0.0, 0, 0, "out_of_frame")
    pixels = hsvFrame[top:bottom + 1, left:right + 1]
    total = int(pixels.shape[0] * pixels.shape[1])
    if total == 0:
        return RingColorSample(None, 0.0, 0.0, 0, 0, "no_pixels")
    counts: dict[int, int] = {}
    for pixel in pixels.reshape(-1, 3):
        sample = (int(pixel[HUE_INDEX]), int(pixel[SATURATION_INDEX]),
                  int(pixel[VALUE_INDEX]))
        for entryCode, entry in _normalizedColorEntries(entries):
            if hsvMatchesEntry(sample, entry, policy):
                counts[entryCode] = counts.get(entryCode, 0) + 1
                break
    matched = int(sum(counts.values()))
    if matched == 0:
        return RingColorSample(None, 0.0, 0.0, 0, total, "no_color_match")
    validRatio = matched / total
    if validRatio < validRatioMin:
        return RingColorSample(None, 0.0, validRatio, matched, total, "low_valid_ratio")
    winner = max(counts, key=lambda code: (counts[code], -code))
    agreement = counts[winner] / matched
    if agreement < confidenceMin:
        return RingColorSample(None, agreement, validRatio, matched, total, "low_agreement")
    return RingColorSample(winner, agreement, validRatio, matched, total, "ok")
