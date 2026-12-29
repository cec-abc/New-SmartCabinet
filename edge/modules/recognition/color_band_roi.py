"""长窄ROI色带识别：单帧、H分类、S/V置信、灰隔优先、正逆序匹配。

本模块不依赖GUI或标定软件，可供生产代码直接移植使用。

## 模块导览（新人从上往下读，对应一次识别的五个步骤）

1. 配置与数据结构 —— `ColorBandRoiConfig`(可调参数) 与
   `ColorSample/ColorBandRun/ColorBandCandidate/ColorBandWindow/ColorBandRoiResult`
   五个结果对象；本模块所有常量(DEFAULT_*)集中在其上方。
2. 像素分类 —— `classifyHue`(H→六色码) 与 `_pixelConfidence`(S/V→置信度)，
   采样时每个像素只做这两件事。
3. 采样 —— `_collectScanWindows` 定扫描窗口，`_sampleAt`/`_sampleAtBatch`
   沿长边逐列取中位色，产出 ColorSample 序列（标量版与numpy向量化版并存）。
4. 色段净化 —— 灰隔优先策略：`_markRelativeGray`系列找灰色隔断，
   `_mergeRuns`合并分段，`_mergeShortGrayNoise`/`_filterNoisySamples`滤噪，
   `_markBodyRuns`区分本体色与色环色，最终得到有效色段序列。
5. 匹配与判定 —— `_buildMappingIndex`/`_matchCodesWithIndex`/`_buildWindows`
   把色段序列与mapping表比对产出候选窗口；
   `analyzeColorBandRoi`是识别总入口（串起1~5），
   `decideAlertType`是三态判定总入口（none/misplaced/missing，生产引擎与
   标定软件共用同一套规则与阈值）。

被谁调用：生产引擎 color_band_engine.py（每轮识别）、
标注软件 calibration_app.py（所见即所得预览）。
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from statistics import median
from typing import Any

from edge.modules.recognition.recognition_utils import (
    ALERT_MISPLACED,
    ALERT_MISSING,
    ALERT_NONE,
)

try:
    import numpy as np
except ImportError:
    np = None  # type: ignore[assignment]

## @file edge/modules/recognition/color_band_roi.py
## @brief 可移植的ROI色带识别核心：灰色隔断优先，在隔断之间提取五色序列
## @author 袁燕

## @brief 默认扫描窗口：沿ROI短边滑动取色带中心线
DEFAULT_SCAN_WINDOW: int = 10
## @brief 默认扫描步进：沿ROI长边每2像素取一个样本
DEFAULT_SCAN_STEP: int = 2
## @brief 默认最小色段宽度：过滤短过渡噪声
DEFAULT_MIN_RUN_LEN: int = 5
## @brief 默认暗点阈值：V低于该值视为无效像素
DEFAULT_LOW_V: int = 55
## @brief 默认低饱和阈值：S低于该值视为无颜色信息
DEFAULT_LOW_S: int = 12
## @brief 默认最大色环宽度：超过该宽度优先判定为本体颜色
DEFAULT_MAX_RING_WIDTH_PX: int = 24
## @brief 默认本体占ROI长度比例阈值
DEFAULT_BODY_RATIO: float = 0.35
## @brief 默认低置信阈值
DEFAULT_LOW_CONFIDENCE: float = 0.55
## @brief 默认五色窗口最低置信度
DEFAULT_MIN_WINDOW_CONFIDENCE: float = 0.25
## @brief 默认最大分节间隔
DEFAULT_MAX_GROUP_GAP: int = 12
## @brief 默认灰隔判断半径：按采样点计
DEFAULT_GRAY_LOCAL_WINDOW: int = 40
## @brief 默认灰隔饱和度比例
DEFAULT_GRAY_SAT_RATIO: float = 0.80
## @brief 灰隔饱和度下限
DEFAULT_GRAY_SAT_MIN: int = 12
## @brief 灰隔相对周围颜色的最小饱和度落差
DEFAULT_GRAY_SAT_DROP_MIN: int = 12
## @brief 灰隔相对亮度比例
DEFAULT_GRAY_V_RATIO: float = 0.92
## @brief 噪声色段并入灰带的最大宽度
DEFAULT_NOISE_COLOR_MAX_LEN: int = 4
## @brief 两侧同色时可合并的短灰噪声宽度
DEFAULT_NOISE_GRAY_MERGE_MAX: int = 2
## @brief 灰色硬阈值；饱和度低于该值不可能是可靠颜色
DEFAULT_GRAY_SAT_HARD_MAX: int = 24
## @brief 灰色软阈值；高于硬阈值但明显偏暗且低饱和仍视为灰
DEFAULT_GRAY_SAT_SOFT_MAX: int = 40
## @brief 灰色软判据的亮度比例
DEFAULT_GRAY_V_SOFT_RATIO: float = 0.85
## @brief 白光反光剔除的亮度下限：金属高光往往过亮且冲淡颜色
DEFAULT_SPECULAR_V_MIN: int = 235
## @brief 白光反光剔除的饱和度上限：只剔近乎纯白的高光，保留过曝彩色色环
DEFAULT_SPECULAR_S_MAX: int = 20
## @brief 过曝削顶阈值：V达到该值说明至少一个通道接近削顶，H/S已失真不可信
##   实测带色高光(如H=90,S=106,V=254)会污染段中位数导致五色码翻错；纯白高光由
##   specularVMin/specularSMax处理，本阈值拦"亮但带色"的削顶像素。
##   语义为"优先剔除、兜底保留"：列内还有未削顶像素时削顶像素不参与中位数，
##   整列全是削顶像素(整环过曝)时回退包含，保证过曝色环仍可识别
DEFAULT_CLIP_V: int = 250
## @brief 高光软阈值：V超过它进入线性惩罚区（标量/向量化两版共用，勿各自硬编码）
CLIP_V_SOFT: int = 205
## @brief 高光重罚下限置信：削顶像素列的置信不低于此值也不高于此值
CLIP_V_FLOOR: float = 0.35
## @brief 高光线性惩罚斜率：V从255降到软阈值时的置信恢复速率
CLIP_V_SLOPE: float = 50.0
## @brief 红色H绕回下界
RED_WRAP_H_MIN: int = 165

COLOR_NAMES: dict[int, str] = {
    0: '红', 1: '橙', 2: '黄绿', 3: '绿', 4: '青绿', 5: '青蓝',
}

FALLBACK_H_RANGES: tuple[tuple[int, int, int], ...] = (
    (0, 7, 0), (8, 30, 1), (31, 53, 2),
    (54, 72, 3), (73, 97, 4), (98, 135, 5),
)

WILDCARD_CODE: int = 255
## @brief 向量化排序时填补无效像素的哨兵，大于uint8通道上限255
INVALID_HSV_SENTINEL: int = 256
FORWARD_DIRECTION: str = '正序'
REVERSE_DIRECTION: str = '逆序'


def _clamp(value: float, lower: float, upper: float) -> float:
    return max(lower, min(upper, value))


@dataclass(frozen=True)
class ColorBandRoiConfig:
    """ROI色带识别配置；生产移植时只需要传一个配置对象。"""
    direction: str = '自动'
    scanWindow: int = DEFAULT_SCAN_WINDOW
    scanStep: int = DEFAULT_SCAN_STEP
    minRunLen: int = DEFAULT_MIN_RUN_LEN
    lowV: int = DEFAULT_LOW_V
    lowS: int = DEFAULT_LOW_S
    maxRingWidthPx: int = DEFAULT_MAX_RING_WIDTH_PX
    bodyRatio: float = DEFAULT_BODY_RATIO
    lowConfidence: float = DEFAULT_LOW_CONFIDENCE
    minWindowConfidence: float = DEFAULT_MIN_WINDOW_CONFIDENCE
    maxGroupGap: int = DEFAULT_MAX_GROUP_GAP
    grayLocalWindow: int = DEFAULT_GRAY_LOCAL_WINDOW
    graySatRatio: float = DEFAULT_GRAY_SAT_RATIO
    graySatMin: int = DEFAULT_GRAY_SAT_MIN
    graySatDropMin: int = DEFAULT_GRAY_SAT_DROP_MIN
    grayVRatio: float = DEFAULT_GRAY_V_RATIO
    noiseColorMaxLen: int = DEFAULT_NOISE_COLOR_MAX_LEN
    noiseGrayMergeMax: int = DEFAULT_NOISE_GRAY_MERGE_MAX
    graySatHardMax: int = DEFAULT_GRAY_SAT_HARD_MAX
    graySatSoftMax: int = DEFAULT_GRAY_SAT_SOFT_MAX
    grayVSoftRatio: float = DEFAULT_GRAY_V_SOFT_RATIO
    specularVMin: int = DEFAULT_SPECULAR_V_MIN
    specularSMax: int = DEFAULT_SPECULAR_S_MAX
    clipV: int = DEFAULT_CLIP_V

    def normalized(self) -> ColorBandRoiConfig:
        """返回夹取到合法范围后的配置副本。"""
        return replace(
            self,
            scanWindow=max(3, int(self.scanWindow)),
            scanStep=max(1, int(self.scanStep)),
            minRunLen=max(1, int(self.minRunLen)),
            lowS=max(0, int(self.lowS)),
            lowV=max(0, int(self.lowV)),
            maxRingWidthPx=max(1, int(self.maxRingWidthPx)),
            bodyRatio=float(_clamp(self.bodyRatio, 0.0, 1.0)),
            lowConfidence=float(_clamp(self.lowConfidence, 0.0, 1.0)),
            minWindowConfidence=float(_clamp(self.minWindowConfidence, 0.0, 1.0)),
            maxGroupGap=max(0, int(self.maxGroupGap)),
            grayLocalWindow=max(1, int(self.grayLocalWindow)),
            graySatRatio=float(_clamp(self.graySatRatio, 0.35, 0.98)),
            graySatMin=max(0, int(self.graySatMin)),
            graySatDropMin=max(0, int(self.graySatDropMin)),
            grayVRatio=float(_clamp(self.grayVRatio, 0.0, 1.0)),
            noiseColorMaxLen=max(0, int(self.noiseColorMaxLen)),
            noiseGrayMergeMax=max(0, int(self.noiseGrayMergeMax)),
            graySatHardMax=max(0, int(self.graySatHardMax)),
            graySatSoftMax=max(0, int(self.graySatSoftMax)),
            grayVSoftRatio=float(_clamp(self.grayVSoftRatio, 0.0, 1.0)),
            specularVMin=max(0, int(self.specularVMin)),
            specularSMax=max(0, int(self.specularSMax)),
            clipV=max(0, min(255, int(self.clipV))),
        )


@dataclass(frozen=True)
class ColorSample:
    """一个扫描位置的采样结果；替代原实现中的元组魔法下标。"""
    code: int | None
    hue: int
    saturation: int
    value: int
    position: int
    confidence: float
    rect: tuple[int, int, int, int]

    def withCode(self, code: int | None) -> ColorSample:
        return replace(self, code=code)


@dataclass(frozen=True)
class ColorBandRun:
    """合并后的连续色段或隔断带。"""
    code: int | None
    start: int
    end: int
    rect: tuple[int, int, int, int]
    hsv: tuple[int, int, int]
    confidence: float
    body: bool = False
    lowConfidence: bool = False
    bridgeNext: bool = False
    bridgePrev: bool = False
    reason: str = ''

    @property
    def width(self) -> int:
        return self.end - self.start + 1

    @property
    def name(self) -> str:
        return COLOR_NAMES.get(self.code, '-') if self.code is not None else '间隔'


@dataclass(frozen=True)
class ColorBandCandidate:
    """一个五色窗口反查到的库位候选。"""
    position: str
    toolId: str
    direction: str
    confidence: float


@dataclass(frozen=True)
class ColorBandWindow:
    """连续五个色段组成的匹配窗口。"""
    index: int
    codes: tuple[int, ...]
    start: int
    end: int
    confidence: float
    candidates: tuple[ColorBandCandidate, ...]


@dataclass(frozen=True)
class ColorBandRoiResult:
    """ROI色带识别结果；只含数据，不依赖GUI。"""
    direction: str
    scanWindow: int
    scanStep: int
    runs: tuple[ColorBandRun, ...]
    bodyRuns: tuple[ColorBandRun, ...]
    windows: tuple[ColorBandWindow, ...]
    uniqueCandidate: ColorBandCandidate | None
    summary: str
    separators: tuple[ColorBandRun, ...] = ()
    config: ColorBandRoiConfig = field(default_factory=ColorBandRoiConfig)


## @brief 取色卡条目的有效H区间；未配置或缺属性返回None（跳过该色）
def _entryHRange(entry: Any) -> tuple[int, int] | None:
    hMin = getattr(entry, 'hMin', None)
    hMax = getattr(entry, 'hMax', None)
    if hMin is None or hMax is None:
        return None
    if not getattr(entry, 'isConfigured', True):
        return None
    return int(hMin), int(hMax)


def classifyHue(hue: int, entries: Mapping[int, Any]) -> int | None:
    """按H分类0~5，红色支持0/179绕回。"""
    value = int(hue)
    if value >= RED_WRAP_H_MIN:
        return 0
    for code in range(6):
        entry = entries.get(code)
        colorRange = _entryHRange(entry) if entry is not None else None
        if colorRange is not None and colorRange[0] <= value <= colorRange[1]:
            return code
    for low, high, code in FALLBACK_H_RANGES:
        if low <= value <= high:
            return code
    return None


## @brief 取已排序序列的指定分位值；空序列返回0
def _percentile(values: Sequence[int], fraction: float) -> int:
    ordered = sorted(values)
    if not ordered:
        return 0
    index = min(len(ordered) - 1, int(len(ordered) * fraction))
    return int(ordered[index])


## @brief 样本组的H/S/V各自取中位数，抗单点噪色
def _medianHsv(values: Sequence[ColorSample]) -> tuple[int, int, int]:
    return (
        int(round(median([int(item.hue) for item in values]))),
        int(round(median([int(item.saturation) for item in values]))),
        int(round(median([int(item.value) for item in values]))),
    )


## @brief 单列置信度 = 覆盖率 × min(饱和度得分, 曝光得分)；
## @brief #        饱和度得分随 lowS 线性上升；曝光得分对削顶/高亮像素重罚
## @brief #        （削顶见 CLIP_V_FLOOR/CLIP_V_SOFT），防止高光把置信度抬高
def _pixelConfidence(saturation: int, value: int,
                     validCount: int, totalCount: int,
                     cfg: ColorBandRoiConfig) -> float:
    coverage = min(1.0, validCount / totalCount) if totalCount > 0 else 0.0
    sScore = max(0.0, min(1.0, (saturation - cfg.lowS) / 35.0))
    if value > cfg.clipV:
        vScore = CLIP_V_FLOOR
    elif value > CLIP_V_SOFT:
        vScore = max(CLIP_V_FLOOR, (255 - value) / CLIP_V_SLOPE)
    else:
        vScore = 1.0
    return round(max(0.0, min(1.0, (0.25 + 0.75 * min(sScore, vScore)) * coverage)), 3)


## @brief 沿长边生成步长为窗口一半的重叠扫描窗口；
## @brief #        ROI窄于窗口时整体作为一个窗口（保证小ROI也能采到样）
def _collectScanWindows(crossStart: int, crossEnd: int,
                        scanWindow: int) -> list[tuple[int, int]]:
    span = crossEnd - crossStart + 1
    size = min(span, max(3, scanWindow))
    step = max(1, size // 2)
    windows = [
        (low, min(crossEnd, low + size - 1))
        for low in range(crossStart, crossEnd - size + 2, step)
    ]
    return windows or [(crossStart, crossEnd)]


def _quickMedianInt(values: list[int]) -> int:
    """小样本中位数：一次排序取中点，等价于 statistics.median(int)。"""
    ordered = sorted(values)
    count = len(ordered)
    middle = count // 2
    if count % 2:
        return ordered[middle]
    return int(round((ordered[middle - 1] + ordered[middle]) / 2))


## @brief 标量版单列采样（numpy缺失时的回退路径）：
## @brief #        在每个扫描窗内过滤低饱和/低亮度/镜面高光像素，取最优窗口的中位色；
## @brief #        削顶像素优先剔除、整列全削顶时兜底包含（见DEFAULT_CLIP_V语义）
def _sampleAt(hsvFrame: Any, position: int,
              scanWindows: Sequence[tuple[int, int]], horizontal: bool,
              cfg: ColorBandRoiConfig) -> ColorSample:
    best: tuple[float, tuple[int, int, int], float] | None = None
    for low, high in scanWindows:
        patch = (
            hsvFrame[low:high + 1, position]
            if horizontal else hsvFrame[position, low:high + 1]
        )
        hValues: list[int] = []
        sValues: list[int] = []
        vValues: list[int] = []
        clipH: list[int] = []
        clipS: list[int] = []
        clipVal: list[int] = []
        ## 一次性转Python列表，避免逐像素numpy标量装箱（实测快2.7倍且等价）
        for hue, saturation, value in patch.tolist():
            ## 剔除金属反光造成的过亮低饱和高光点，保留正常高饱和色环
            if not (saturation > cfg.lowS and value > cfg.lowV
                    and not (value >= cfg.specularVMin and saturation <= cfg.specularSMax)):
                continue
            if cfg.clipV > 0 and value >= cfg.clipV:
                ## 削顶像素先缓存，仅在整列无未削顶像素时兜底使用
                clipH.append(hue)
                clipS.append(saturation)
                clipVal.append(value)
                continue
            hValues.append(hue)
            sValues.append(saturation)
            vValues.append(value)
        if not hValues and clipH:
            hValues, sValues, vValues = clipH, clipS, clipVal
        count = len(hValues)
        if not count:
            continue
        medianHsv = (
            _quickMedianInt(hValues),
            _quickMedianInt(sValues),
            _quickMedianInt(vValues),
        )
        confidence = _pixelConfidence(
            medianHsv[1], medianHsv[2], count, len(patch), cfg,
        )
        score = (count / len(patch)) * (
            0.4 + 0.6 * min(1.0, (sum(sValues) / count) / 80.0)
        )
        if best is None or score > best[0]:
            best = (score, medianHsv, confidence)
    if best is None:
        return ColorSample(None, 0, 0, 0, position, 0.0, (0, 0, 0, 0))
    _, medianHsv, confidence = best
    return ColorSample(
        code=None, hue=medianHsv[0], saturation=medianHsv[1],
        value=medianHsv[2], position=position, confidence=confidence,
        rect=(0, 0, 0, 0),
    )


def _quickMedianVec(sortedArr: Any, count: Any, nCols: int) -> Any:
    """对每列已升序的有效值求中位整数，与 _quickMedianInt 等价。"""
    cols = np.arange(nCols)
    lower = sortedArr[np.maximum((count - 1) // 2, 0), cols]
    upper = sortedArr[count // 2, cols]
    return np.round((lower + upper) / 2.0).astype(np.int32)


## @brief numpy向量化批量采样（生产主路径，整帧一次算完所有列）：
## @brief #        对全部扫描窗逐窗向量化过滤+中位数，输出与_sampleAt逐列等价；
## @brief #        判据改动必须两版同步（或确认标量版已无调用方后删除）
def _sampleAtBatch(
    hsvFrame: Any,
    axisStart: int, axisEnd: int,
    crossStart: int, crossEnd: int,
    horizontal: bool,
    scanWindows: Sequence[tuple[int, int]],
    cfg: ColorBandRoiConfig,
) -> list[ColorSample]:
    """一次向量化算出ROI沿轴所有扫描列的中位HSV与置信度，判据与 _sampleAt 完全一致。"""
    positions = list(range(axisStart, axisEnd + 1, cfg.scanStep))
    nCols = len(positions)
    if horizontal:
        blockAll = hsvFrame[crossStart:crossEnd + 1, axisStart:axisEnd + 1:cfg.scanStep]
    else:
        blockAll = hsvFrame[
            axisStart:axisEnd + 1:cfg.scanStep, crossStart:crossEnd + 1
        ].transpose(1, 0, 2)
    bestScore = np.full(nCols, -1.0)
    bestH = np.zeros(nCols, np.int32)
    bestS = np.zeros(nCols, np.int32)
    bestV = np.zeros(nCols, np.int32)
    bestConf = np.zeros(nCols, np.float64)
    bestCount = np.zeros(nCols, np.int32)
    for low, high in scanWindows:
        lo, hi = low - crossStart, high - crossStart + 1
        block = blockAll[lo:hi]
        winSize = hi - lo
        hue = block[:, :, 0].astype(np.int32)
        sat = block[:, :, 1].astype(np.int32)
        val = block[:, :, 2].astype(np.int32)
        specular = (val >= cfg.specularVMin) & (sat <= cfg.specularSMax)
        baseValid = (sat > cfg.lowS) & (val > cfg.lowV) & ~specular
        if cfg.clipV > 0:
            strictValid = baseValid & (val < cfg.clipV)
        else:
            strictValid = baseValid
        strictCount = strictValid.sum(axis=0)
        ## 优先用未削顶像素；整列全是削顶像素时按列回退包含削顶像素（整环过曝仍可识别）
        mask = np.where(strictCount > 0, strictValid, baseValid)
        count = mask.sum(axis=0)
        hSort = np.where(mask, hue, INVALID_HSV_SENTINEL).astype(np.int32)
        hSort.sort(axis=0)
        sSort = np.where(mask, sat, INVALID_HSV_SENTINEL).astype(np.int32)
        sSort.sort(axis=0)
        vSort = np.where(mask, val, INVALID_HSV_SENTINEL).astype(np.int32)
        vSort.sort(axis=0)
        medH = _quickMedianVec(hSort, count, nCols)
        medS = _quickMedianVec(sSort, count, nCols)
        medV = _quickMedianVec(vSort, count, nCols)
        sumS = (sat * mask).sum(axis=0)
        safeCount = np.maximum(count, 1)
        score = (count / winSize) * (0.4 + 0.6 * np.minimum(1.0, (sumS / safeCount) / 80.0))
        coverage = np.minimum(1.0, count / winSize)
        sScore = np.clip((medS - cfg.lowS) / 35.0, 0.0, 1.0)
        vScore = np.where(
            medV > cfg.clipV, CLIP_V_FLOOR,
            np.where(medV > CLIP_V_SOFT,
                     np.maximum(CLIP_V_FLOOR, (255 - medV) / CLIP_V_SLOPE), 1.0),
        )
        conf = np.clip((0.25 + 0.75 * np.minimum(sScore, vScore)) * coverage, 0.0, 1.0)
        better = (count > 0) & (score > bestScore)
        bestScore = np.where(better, score, bestScore)
        bestH = np.where(better, medH, bestH)
        bestS = np.where(better, medS, bestS)
        bestV = np.where(better, medV, bestV)
        bestConf = np.where(better, conf, bestConf)
        bestCount = np.where(better, count, bestCount)
    samples: list[ColorSample] = []
    for index, position in enumerate(positions):
        if bestCount[index] == 0:
            samples.append(ColorSample(None, 0, 0, 0, position, 0.0, (0, 0, 0, 0)))
        else:
            ## 用Python round保留与_pixelConfidence一致的半数边界舍入口径
            samples.append(ColorSample(
                None, int(bestH[index]), int(bestS[index]), int(bestV[index]),
                position, round(float(bestConf[index]), 3), (0, 0, 0, 0),
            ))
    return samples


## @brief 取样本色号；兼容ColorSample对象与元组两种形态
def _sampleCode(sample: ColorSample | Any) -> int | None:
    return sample.code if hasattr(sample, 'code') else sample[0]


## @brief 取样本在长边上的位置；兼容ColorSample对象与元组两种形态
def _samplePosition(sample: ColorSample | Any) -> int:
    return sample.position if hasattr(sample, 'position') else sample[4]


## @brief 按位置相邻且色号相同把样本聚组，返回(起点,终点,组内样本)
def _sampleGroupsWithIndex(
    samples: Sequence[ColorSample], step: int,
) -> list[tuple[int, int, list[ColorSample]]]:
    groups: list[tuple[int, int, list[ColorSample]]] = []
    start = 0
    for index in range(1, len(samples) + 1):
        broken = index < len(samples) and (
            _sampleCode(samples[index]) != _sampleCode(samples[start])
            or _samplePosition(samples[index]) - _samplePosition(samples[index - 1]) > step
        )
        if index == len(samples) or broken:
            groups.append((start, index, list(samples[start:index])))
            start = index
    return groups


## @brief 只取分组结果的样本列表（_sampleGroupsWithIndex的简化视图）
def _sampleGroups(samples: Sequence[ColorSample], step: int) -> list[list[ColorSample]]:
    return [group for _, _, group in _sampleGroupsWithIndex(samples, step)]


## @brief 收集灰色隔断段（code为None的组）：
## @brief #        灰隔是五色窗口切分的依据，见模块导览第4步
def _collectSeparatorRuns(samples: Sequence[ColorSample],
                          step: int) -> list[ColorBandRun]:
    separators: list[ColorBandRun] = []
    for group in _sampleGroups(samples, step):
        if group[0].code is not None:
            continue
        separators.append(ColorBandRun(
            code=None,
            start=group[0].position, end=group[-1].position,
            rect=group[0].rect, hsv=_medianHsv(group),
            confidence=0.0, reason='灰色/黑色隔断',
        ))
    return separators


## @brief 把同色号且达到最小长度的样本组固化为色段(ColorBandRun)
def _mergeRuns(samples: Sequence[ColorSample], step: int,
               minRunLen: int) -> list[ColorBandRun]:
    runs: list[ColorBandRun] = []
    for group in _sampleGroups(samples, step):
        first = group[0]
        if first.code is None or len(group) < minRunLen:
            continue
        runs.append(ColorBandRun(
            code=first.code, start=first.position, end=group[-1].position,
            rect=first.rect, hsv=_medianHsv(group),
            confidence=round(median([item.confidence for item in group]), 3),
        ))
    return runs


## @brief 相对灰判定的numpy向量化版（判据与标量版逐样本一致）
def _markRelativeGrayVec(samples: Sequence[ColorSample],
                         cfg: ColorBandRoiConfig) -> list[ColorSample]:
    """向量化相对灰判定，判据与 _markRelativeGraySamples 逐样本完全一致。"""
    from numpy.lib.stride_tricks import sliding_window_view
    count = len(samples)
    half = cfg.grayLocalWindow
    sat = np.array([item.saturation for item in samples], dtype=np.int32)
    val = np.array([item.value for item in samples], dtype=np.int32)
    conf = np.array([item.confidence for item in samples], dtype=np.float64)
    width = 2 * half + 1
    sPad = np.pad(sat, (half, half), constant_values=0)
    vPad = np.pad(val, (half, half), constant_values=0)
    sWin = sliding_window_view(sPad, width)
    vWin = sliding_window_view(vPad, width)
    rows = np.arange(count)

    def pct75(window: Any, fallback: Any) -> Any:
        mask = window > 0
        valid = mask.sum(axis=1)
        ordered = np.where(mask, window, INVALID_HSV_SENTINEL).astype(np.int32)
        ordered.sort(axis=1)
        index = np.minimum(valid - 1, (valid * 0.75).astype(np.int32))
        return np.where(valid > 0, ordered[rows, np.maximum(index, 0)], fallback)

    localHighS = pct75(sWin, sat).astype(np.float64)
    localHighV = pct75(vWin, val).astype(np.float64)
    threshold = np.maximum(cfg.graySatMin, np.round(localHighS * cfg.graySatRatio))
    softGray = (sat < cfg.graySatSoftMax) & (val < localHighV * cfg.grayVSoftRatio)
    satGray = (sat < cfg.graySatHardMax) | (
        softGray
        & (localHighS >= cfg.graySatMin + cfg.graySatDropMin)
        & (localHighS - sat >= cfg.graySatDropMin)
        & (sat < threshold)
    )
    valueGray = (
        (sat < cfg.graySatMin + cfg.graySatDropMin)
        & (localHighV >= cfg.lowV + cfg.graySatDropMin)
        & (val < localHighV * cfg.grayVRatio)
    )
    relativeGray = valueGray | (satGray & (val < localHighV * 0.97))
    gray = (conf <= 0) | (sat < cfg.graySatMin) | relativeGray
    return [item.withCode(None) if gray[index] else item for index, item in enumerate(samples)]


## @brief 相对灰判定入口：有numpy走向量化版，缺失时逐样本回退；
## @brief #        判据=局部窗口内饱和度显著低于邻域且低于绝对下限 → 判为灰隔
def _markRelativeGraySamples(samples: Sequence[ColorSample],
                             cfg: ColorBandRoiConfig) -> list[ColorSample]:
    if np is not None and samples:
        try:
            return _markRelativeGrayVec(samples, cfg)
        except ImportError:
            ## 老版本numpy无sliding_window_view时回退逐样本循环
            pass
    marked: list[ColorSample] = []
    half = cfg.grayLocalWindow
    for index, sample in enumerate(samples):
        low = max(0, index - half)
        high = min(len(samples), index + half + 1)
        local = samples[low:high]
        localSaturations = [item.saturation for item in local if item.saturation > 0]
        localValues = [item.value for item in local if item.value > 0]
        localHighS = _percentile(localSaturations, 0.75) if localSaturations else sample.saturation
        localHighV = _percentile(localValues, 0.75) if localValues else sample.value
        threshold = max(cfg.graySatMin, int(round(localHighS * cfg.graySatRatio)))
        softGray = (
            sample.saturation < cfg.graySatSoftMax
            and sample.value < localHighV * cfg.grayVSoftRatio
        )
        satGray = (
            sample.saturation < cfg.graySatHardMax
            or (
                softGray
                and localHighS >= cfg.graySatMin + cfg.graySatDropMin
                and localHighS - sample.saturation >= cfg.graySatDropMin
                and sample.saturation < threshold
            )
        )
        valueGray = (
            sample.saturation < cfg.graySatMin + cfg.graySatDropMin
            and localHighV >= cfg.lowV + cfg.graySatDropMin
            and sample.value < localHighV * cfg.grayVRatio
        )
        relativeGray = valueGray or (satGray and sample.value < localHighV * 0.97)
        if sample.confidence <= 0 or sample.saturation < cfg.graySatMin or relativeGray:
            marked.append(sample.withCode(None))
        else:
            marked.append(sample)
    return marked


## @brief 把夹在两段同色之间的短灰噪并回本体，避免色段被噪声切碎
def _mergeShortGrayNoise(samples: Sequence[ColorSample],
                         step: int, cfg: ColorBandRoiConfig) -> list[ColorSample]:
    merged = list(samples)
    groups = _sampleGroupsWithIndex(merged, step)
    for groupIndex, (_start, _end, group) in enumerate(groups):
        code = group[0].code
        if code is not None or len(group) > cfg.noiseGrayMergeMax:
            continue
        leftCode = groups[groupIndex - 1][2][0].code if groupIndex > 0 else None
        rightCode = (
            groups[groupIndex + 1][2][0].code
            if groupIndex + 1 < len(groups) else None
        )
        if leftCode is not None and leftCode == rightCode:
            for offset, item in enumerate(group):
                merged[_start + offset] = item.withCode(leftCode)
    return merged


## @brief 按最小色段长度滤除孤立噪色组，降低误窗口率
def _filterNoisySamples(samples: Sequence[ColorSample], step: int,
                        minColorLen: int,
                        cfg: ColorBandRoiConfig | None = None) -> list[ColorSample]:
    cfg = (cfg or ColorBandRoiConfig()).normalized()
    filtered = list(samples)
    for start, _end, group in _sampleGroupsWithIndex(filtered, step):
        code = _sampleCode(group[0])
        if code is not None and len(group) <= cfg.noiseColorMaxLen:
            for offset, item in enumerate(group):
                if hasattr(item, 'withCode'):
                    filtered[start + offset] = item.withCode(None)
                else:
                    filtered[start + offset] = (
                        None, item[1], item[2], item[3],
                        item[4], item[5], item[6],
                    )
    merged: list[ColorSample] = []
    for group in _sampleGroups(filtered, step):
        if _sampleCode(group[0]) is None or len(group) >= minColorLen:
            merged.extend(group)
    return merged


## @brief 把色段还原为原图矩形；横向ROI时用位置作x轴、纵向时作y轴
def _rectAt(run: ColorBandRun, position: int) -> tuple[int, int, int, int]:
    x1, y1, x2, y2 = run.rect
    if x1 == x2:
        return position, y1, position, y2
    return x1, position, x2, position


## @brief 区分本体色与色环色：按段宽中位数动态定色环宽度上限，
## @brief #        宽段=本体（不参与五色码），窄段=色环（参与编码）
def _markBodyRuns(runs: Sequence[ColorBandRun], axisLength: int,
                  cfg: ColorBandRoiConfig) -> tuple[
                      list[ColorBandRun], list[ColorBandRun]]:
    widths = [run.width for run in runs]
    medianWidth = int(round(median(widths))) if widths else cfg.minRunLen
    maxRingWidth = max(cfg.maxRingWidthPx, medianWidth * 2)
    bandWidth = max(cfg.minRunLen, min(medianWidth, maxRingWidth))
    valid: list[ColorBandRun] = []
    body: list[ColorBandRun] = []
    for index, run in enumerate(runs):
        reasons: list[str] = []
        if run.width > maxRingWidth:
            reasons.append(f'色段过长>{maxRingWidth}px')
        if axisLength > 0 and run.width / axisLength > cfg.bodyRatio:
            reasons.append(f'占ROI>{int(cfg.bodyRatio * 100)}%')
        if not reasons:
            valid.append(replace(
                run, lowConfidence=run.confidence < cfg.lowConfidence,
            ))
            continue
        splitCode: ColorBandRun | None = None
        bodyStart, bodyEnd = run.start, run.end
        if run.width > bandWidth * 2 and index == 0 and len(runs) > 1:
            splitCode = replace(
                run,
                start=run.start, end=run.start + bandWidth - 1,
                rect=_rectAt(run, run.start),
                lowConfidence=run.confidence < cfg.lowConfidence,
                bridgeNext=True,
            )
            bodyStart = run.start + bandWidth
        elif run.width > bandWidth * 2 and index == len(runs) - 1 and index > 0:
            splitCode = replace(
                run,
                start=run.end - bandWidth + 1, end=run.end,
                rect=_rectAt(run, run.end - bandWidth + 1),
                lowConfidence=run.confidence < cfg.lowConfidence,
                bridgePrev=True,
            )
            bodyEnd = run.end - bandWidth
        if splitCode is not None:
            valid.append(splitCode)
        if bodyStart <= bodyEnd:
            body.append(replace(
                run, start=bodyStart, end=bodyEnd,
                rect=_rectAt(run, bodyStart), body=True,
                reason='/'.join(reasons) + '/边缘拆分保留色环',
            ))
    return valid, body


## @brief 预计算mapping索引：精确五色直接字典查找，含255通配的预设有效位
def _buildMappingIndex(items: Sequence[Any]) -> tuple[
    dict[tuple[int, ...], list[ColorBandCandidate]],
    list[tuple[tuple[int, ...], tuple[int, ...], ColorBandCandidate]],
]:
    """预计算mapping索引：精确五色直接字典查找，含255通配的预设有效位。"""
    exact: dict[tuple[int, ...], list[ColorBandCandidate]] = {}
    wildcards: list[tuple[tuple[int, ...], tuple[int, ...], ColorBandCandidate]] = []
    for item in items:
        expected = tuple(int(value) for value in getattr(item, 'colorCodes', ()))
        candidate = ColorBandCandidate(
            position=str(getattr(item, 'position', '')),
            toolId=str(getattr(item, 'toolId', '')),
            direction='',
            confidence=0.0,
        )
        validIndexes = tuple(
            index for index, code in enumerate(expected) if code != WILDCARD_CODE
        )
        if not validIndexes:
            wildcards.append((expected, validIndexes, candidate))
        elif len(validIndexes) == len(expected):
            exact.setdefault(expected, []).append(candidate)
        else:
            wildcards.append((expected, validIndexes, candidate))
    return exact, wildcards


## @brief 用预建索引做色码匹配：正反序各查一次，返回候选窗口序列
def _matchCodesWithIndex(
    codes: tuple[int, ...],
    index: tuple[dict[tuple[int, ...], list[ColorBandCandidate]],
                 list[tuple[tuple[int, ...], tuple[int, ...], ColorBandCandidate]]],
    direction: str, confidence: float,
) -> tuple[ColorBandCandidate, ...]:
    exact, wildcards = index
    matched = list(exact.get(codes, ()))
    for _expected, validIndexes, candidate in wildcards:
        if all(codes[i] == _expected[i] for i in validIndexes):
            matched.append(candidate)
    return tuple(replace(candidate, direction=direction, confidence=round(confidence, 3))
                 for candidate in matched)


## @brief 把色段按灰隔切段组合成候选窗口并与mapping比对，产出候选
def _buildWindows(runs: Sequence[ColorBandRun], items: Sequence[Any],
                  cfg: ColorBandRoiConfig,
                  separators: Sequence[ColorBandRun],
                  mappingIndex: Any = None) -> tuple[ColorBandWindow, ...]:
    groups: list[list[ColorBandRun]] = []
    current: list[ColorBandRun] = []
    for run in runs:
        bridged = bool(current and (current[-1].bridgeNext or run.bridgePrev))
        separated = bool(current and any(
            separator.start >= current[-1].end
            and separator.end <= run.start
            for separator in separators
        ))
        if (
            current and not bridged and not separated
            and run.start - current[-1].end > cfg.maxGroupGap
        ):
            groups.append(current)
            current = []
        current.append(run)
    if current:
        groups.append(current)

    windows: list[ColorBandWindow] = []
    for group in groups:
        for index in range(len(group) - 4):
            selected = group[index:index + 5]
            confidence = round(median([run.confidence for run in selected]), 3)
            if confidence < cfg.minWindowConfidence:
                continue
            codes = tuple(int(run.code) for run in selected if run.code is not None)
            if len(codes) != 5:
                continue
            index = mappingIndex if mappingIndex is not None else _buildMappingIndex(items)
            candidates = (
                _matchCodesWithIndex(codes, index, FORWARD_DIRECTION, confidence)
                + _matchCodesWithIndex(tuple(reversed(codes)), index, REVERSE_DIRECTION, confidence)
            )
            windows.append(ColorBandWindow(
                index=len(windows) + 1, codes=codes,
                start=selected[0].start, end=selected[-1].end,
                confidence=confidence, candidates=candidates,
            ))
    return tuple(windows)


def analyzeColorBandRoi(
    frame: Any,
    hsvFrame: Any,
    roi: tuple[int, int, int, int],
    colorEntries: Mapping[int, Any],
    mappingItems: Sequence[Any],
    direction: str | None = None,
    scanWindow: int | None = None,
    scanStep: int | None = None,
    minRunLen: int | None = None,
    graySatRatio: float | None = None,
    config: ColorBandRoiConfig | None = None,
    mappingIndex: Any = None,
) -> ColorBandRoiResult:
    """单帧分析长窄ROI。

    ## 识别总入口（新人读这里，其余函数都是它的零件）

    一张照片 + 一个货位的拍照框 → 色段序列 + 五色窗口候选。
    内部按五步流水线执行（详见模块头部导览）：
      ①采样  _collectScanWindows/_sampleAtBatch —— 沿长边逐列取中位色；
      ②净化  _markRelativeGray/_mergeRuns —— 灰隔优先切出色段、滤噪；
      ③本体  _markBodyRuns —— 区分本体色与色环色；
      ④匹配  _buildWindows/_matchCodesWithIndex —— 色段码串正反序查 mapping；
      ⑤产出  ColorBandRoiResult（runs色段/windows候选窗口/separators灰隔）。
    拿到 Result 后由 decideAlertType 做三态判定（放对/放错/没有）。

    参数：frame=BGR原图（留色）、hsvFrame=HSV图（判色）、
          roi=(x1,y1,x2,y2)拍照框、colorEntries=色卡、mappingItems=登记表。
    生产移植建议只传 ``config``；旧调用方式保留以兼容标定软件。
    """
    cfg = (config or ColorBandRoiConfig()).normalized()
    overrides: dict[str, Any] = {}
    if direction is not None:
        overrides['direction'] = direction
    if scanWindow is not None:
        overrides['scanWindow'] = scanWindow
    if scanStep is not None:
        overrides['scanStep'] = scanStep
    if minRunLen is not None:
        overrides['minRunLen'] = minRunLen
    if graySatRatio is not None:
        overrides['graySatRatio'] = graySatRatio
    if overrides:
        cfg = replace(cfg, **overrides).normalized()

    x1, y1, x2, y2 = roi
    horizontal = (
        cfg.direction == '横向'
        or (cfg.direction == '自动' and (x2 - x1) >= (y2 - y1))
    )
    axisStart, axisEnd = (x1, x2) if horizontal else (y1, y2)
    crossStart, crossEnd = (y1, y2) if horizontal else (x1, x2)
    axisLength = max(1, axisEnd - axisStart)

    scanWindows = _collectScanWindows(crossStart, crossEnd, cfg.scanWindow)
    if np is not None and hasattr(hsvFrame, "shape"):
        baseSamples = _sampleAtBatch(
            hsvFrame, axisStart, axisEnd, crossStart, crossEnd,
            horizontal, scanWindows, cfg,
        )
    else:
        baseSamples = [
            _sampleAt(hsvFrame, position, scanWindows, horizontal, cfg)
            for position in range(axisStart, axisEnd + 1, cfg.scanStep)
        ]
    samples: list[ColorSample] = []
    for sample in baseSamples:
        code = classifyHue(sample.hue, colorEntries) if sample.confidence > 0 else None
        rect = (
            (sample.position, crossStart, sample.position, crossEnd)
            if horizontal else (crossStart, sample.position, crossEnd, sample.position)
        )
        samples.append(replace(sample, code=code, rect=rect))

    marked = _markRelativeGraySamples(samples, cfg)
    mergedGray = _mergeShortGrayNoise(marked, cfg.scanStep, cfg)
    cleaned = _filterNoisySamples(mergedGray, cfg.scanStep, cfg.minRunLen, cfg)
    separators = _collectSeparatorRuns(cleaned, cfg.scanStep)
    runs = _mergeRuns(cleaned, cfg.scanStep, cfg.minRunLen)
    validRuns, bodyRuns = _markBodyRuns(runs, axisLength, cfg)
    index = mappingIndex if mappingIndex is not None else _buildMappingIndex(mappingItems)
    windows = _buildWindows(validRuns, mappingItems, cfg, separators, index)

    allCandidates = [
        candidate for window in windows for candidate in window.candidates
    ]
    uniqueKeys = {
        (candidate.position, candidate.toolId, candidate.direction)
        for candidate in allCandidates
    }
    uniqueCandidate: ColorBandCandidate | None = None
    if len(uniqueKeys) == 1 and allCandidates:
        uniqueCandidate = sorted(
            allCandidates, key=lambda item: item.confidence, reverse=True,
        )[0]
        summary = (
            f"唯一匹配：{uniqueCandidate.position} / {uniqueCandidate.toolId} "
            f"（{uniqueCandidate.direction}）"
        )
    elif not allCandidates:
        summary = '未找到匹配库位'
    else:
        summary = f'存在{len(uniqueKeys)}个候选，需人工确认'

    return ColorBandRoiResult(
        direction='横向' if horizontal else '纵向',
        scanWindow=cfg.scanWindow,
        scanStep=cfg.scanStep,
        runs=tuple(validRuns),
        bodyRuns=tuple(bodyRuns),
        windows=windows,
        uniqueCandidate=uniqueCandidate,
        summary=summary,
        separators=tuple(separators),
        config=cfg,
    )


## @brief 放错判据默认：可信五色窗口的最低置信度门槛（生产与标定软件共用）
DEFAULT_MISPLACED_MIN_WINDOW_CONFIDENCE: float = 0.40
## @brief 放错判据默认：无完整五色窗口时至少需要的有效色段数
DEFAULT_MISPLACED_MIN_RUNS_WITHOUT_WINDOW: int = 4
## @brief 放错判据默认：无完整五色窗口时至少需要的内部灰隔数（不含首尾背景）
DEFAULT_MISPLACED_MIN_INNER_SEPARATORS: int = 3
## @brief 放错判据默认：无完整五色窗口时有效色段置信度下限，排除黑底噪声凑数
DEFAULT_MIN_STRUCTURE_CONFIDENCE: float = 0.30


## @brief 统计相邻有效色段之间的内部灰隔数，排除首尾背景与孤立噪声
#  @param result 色带ROI识别结果
#  @return 内部灰隔数量
def innerSeparatorCount(result: ColorBandRoiResult) -> int:
    runs = result.runs
    if len(runs) < 2:
        return 0
    separators = result.separators
    count = 0
    for prev, nxt in zip(runs, runs[1:]):
        if any(
            separator.start >= prev.end and separator.end <= nxt.start
            for separator in separators
        ):
            count += 1
    return count


## @brief 取有效色段置信度中位数作为该ROI的可信度，供三态条目输出
#  @param result 色带ROI识别结果
#  @return 夹在[0,1]的置信度；无有效色段返回0
def bandResultConfidence(result: ColorBandRoiResult) -> float:
    if not result.runs:
        return 0.0
    value = float(median([run.confidence for run in result.runs]))
    return min(max(value, 0.0), 1.0)


## @brief 生产三态判定：对外协议只有none/misplaced/missing三种，生产引擎与标定软件共用
#  @details 1) 五色滑窗反查到当前货位position的候选→none，tool_id填该货位工具号；
#           2) 未命中本货位且结构可信（有高置信完整五色窗口，或足够有效色段加内部灰隔
#              且色段置信度中位数达下限）→放错，tool_id留空；仅当可信窗口候选指向唯一
#              工具号时填detected_tool_id；
#           3) 其余（纯黑底/色段或内部灰隔不足/候选冲突）→没有工具。
#  @param result 色带ROI识别结果
#  @param position 当前货位号；空串按未命中本货位口径判定
#  @param minStructureConfidence 放错结构判据的色段置信度下限
#  @param minWindowConfidence 可信五色窗口的最低置信度门槛
#  @param minRunsWithoutWindow 无完整窗口时至少需要的有效色段数
#  @param minInnerSeparators 无完整窗口时至少需要的内部灰隔数
#  @return (对外告警类型, 置信度, 匹配工具号, 识别出的工具号)
def decideAlertType(
    result: ColorBandRoiResult,
    position: str,
    minStructureConfidence: float = DEFAULT_MIN_STRUCTURE_CONFIDENCE,
    minWindowConfidence: float = DEFAULT_MISPLACED_MIN_WINDOW_CONFIDENCE,
    minRunsWithoutWindow: int = DEFAULT_MISPLACED_MIN_RUNS_WITHOUT_WINDOW,
    minInnerSeparators: int = DEFAULT_MISPLACED_MIN_INNER_SEPARATORS,
) -> tuple[str, float, str, str]:
    candidates = [
        candidate
        for window in result.windows
        for candidate in window.candidates
    ]
    ## 命中当前货位期望才算放对；tool_id只放与当前货位匹配的工具号
    own = [candidate for candidate in candidates if candidate.position == position]
    if own:
        best = max(own, key=lambda item: item.confidence)
        return ALERT_NONE, best.confidence, best.toolId, ""
    ## 只认高置信完整五色窗口，避免低质量段数抖动把空货位误报成放错
    strongWindows = [
        window for window in result.windows
        if window.confidence >= minWindowConfidence
    ]
    confidence = bandResultConfidence(result)
    ## 结构判据要求色段本身够可信，避免黑底低置信噪声凑够段数与灰隔误报放错
    credibleStructure = (
        len(result.runs) >= minRunsWithoutWindow
        and confidence >= minStructureConfidence
        and innerSeparatorCount(result) >= minInnerSeparators
    )
    strongStructure = bool(strongWindows) or credibleStructure
    if not strongStructure:
        return ALERT_MISSING, confidence, "", ""
    ## 放错时只从可信五色窗口上报识别出的工具号，且候选唯一才报，抑制通配码抖动
    detectedToolId = ""
    tools = {
        candidate.toolId
        for window in strongWindows
        for candidate in window.candidates
        if candidate.toolId
    }
    if len(tools) == 1:
        detectedToolId = next(iter(tools))
    return ALERT_MISPLACED, confidence, "", detectedToolId


def formatRoiBandResult(result: ColorBandRoiResult) -> str:
    """把识别结果格式化为文本；标定软件和生产日志均可复用。"""
    lines = [
        f"方向={result.direction} 扫描窗口={result.scanWindow} 步进={result.scanStep}",
        f"结论：{result.summary}",
        '',
        '有效色段：',
    ]
    for run in result.runs:
        flag = ' [低置信]' if run.lowConfidence else ''
        lines.append(
            f"  {run.code} {run.name} 轴={run.start}-{run.end} "
            f"宽={run.width} HSV={run.hsv} 置信={run.confidence:.2f}{flag}"
        )
    if not result.runs:
        lines.append('  （无）')
    lines.append('')
    lines.append('灰色/黑色隔断带：')
    if not result.separators:
        lines.append('  （无）')
    for separator in result.separators:
        lines.append(
            f"  轴={separator.start}-{separator.end} 宽={separator.width} "
            f"HSV={separator.hsv}"
        )
    lines.append('')
    lines.append('排除的本体/无效长段：')
    if not result.bodyRuns:
        lines.append('  （无）')
    for run in result.bodyRuns:
        codeLabel = run.name if run.code is not None else '间隔'
        lines.append(
            f"  {codeLabel} 轴={run.start}-{run.end} 宽={run.width} "
            f"原因={run.reason}"
        )
    lines.append('')
    lines.append('五色滑窗与候选库位：')
    if not result.windows:
        lines.append('  （无有效五色窗口）')
    for window in result.windows:
        sequence = '-'.join(str(code) for code in window.codes)
        lines.append(
            f"  窗口{window.index} {sequence} 轴={window.start}-{window.end} "
            f"置信={window.confidence:.2f}"
        )
        if not window.candidates:
            lines.append('    无匹配')
        for candidate in window.candidates:
            lines.append(
                f"    {candidate.direction} {candidate.position} "
                f"{candidate.toolId} 置信={candidate.confidence:.2f}"
            )
    return '\n'.join(lines)
