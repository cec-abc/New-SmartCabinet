"""生产色带ROI识别引擎：裁唯一ROI识别色环，反查mapping，输出协议四键条目。

设计要点（低耦合）：
- 实现 RecognitionWorker 所需的局部协议 recognizeFrameByWorker(image, workerId)
- 只依赖 color_band_roi 核心、color_band_roi.xml、mapping.xml、color_palette.xml
- 不依赖老五点圆心几何、白名单、圆盘采样
- 对外三态判据：
    none       = 五色序列在mapping命中本货位
    misplaced  = 未命中本货位 且 有可信五色窗口或足够完整的色环结构
    missing    = 其余，以及采集超时/失败的离线降级条目
"""
from __future__ import annotations

from pathlib import Path
from statistics import median
from time import monotonic
from typing import Any

from edge.exceptions import EdgeError, ErrorCode
from edge.infra.color_palette_loader import ColorPalette, ColorPaletteLoader
from edge.infra.mapping_loader import MappingLoader, MappingTable
from edge.interfaces.i_camera import FrameImage
from edge.interfaces.i_logger import ILogger
from edge.modules.recognition.color_band_roi import (
    DEFAULT_GRAY_SAT_HARD_MAX,
    DEFAULT_LOW_S,
    ColorBandRoiConfig,
    ColorBandRoiResult,
    _buildMappingIndex,
    analyzeColorBandRoi,
)
from edge.modules.recognition.color_band_roi_loader import (
    COLOR_BAND_ROI_FILE_NAME,
    BandRoi,
    BandRoiLayout,
    BandRoiLoader,
)
from edge.modules.recognition.recognition_utils import (
    ALERT_MISPLACED,
    ALERT_MISSING,
    ALERT_NONE,
    CONFIDENCE_MAX,
    CONFIDENCE_MIN,
    AckItem,
    buildAckItem,
)

## @file edge/modules/recognition/color_band_engine.py
## @brief 生产ROI色带识别引擎：单货位唯一ROI→色带识别→三态判定→四键条目
## @author 袁燕

## @brief 引擎读取的三份配置文件名（与生产config目录一致）
COLOR_PALETTE_FILE_NAME: str = "color_palette.xml"
MAPPING_FILE_NAME: str = "mapping.xml"
## @brief 色带ROI识别默认参数；与标定软件口径一致
DEFAULT_SCAN_WINDOW: int = 10
DEFAULT_SCAN_STEP: int = 2
DEFAULT_GRAY_SAT_RATIO: float = 0.80
## @brief 放错判据：可信五色窗口的最低置信度门槛
MISPLACED_MIN_WINDOW_CONFIDENCE: float = 0.40
## @brief 放错判据：无完整五色窗口时至少需要的有效色段数
MISPLACED_MIN_RUNS_WITHOUT_WINDOW: int = 4
## @brief 放错判据：无完整五色窗口时至少需要的内部灰隔数（不含首尾背景）
MISPLACED_MIN_INNER_SEPARATORS: int = 3
## @brief 放错判据：无完整五色窗口时有效色段置信度下限，排除黑底噪声凑数
DEFAULT_MIN_STRUCTURE_CONFIDENCE: float = 0.30
## @brief 默认图像解码标志
FALLBACK_IMREAD_COLOR: int = 1
## @brief 默认BGR转HSV标志
FALLBACK_COLOR_BGR2HSV: int = 41
## @brief 图像宽高最小像素
MIN_IMAGE_SIZE: int = 2
## @brief 秒转毫秒
MILLISECONDS_PER_SECOND: int = 1000


## @brief 把参考分辨率下的ROI等比换算并夹到当前帧内
#  @param bandRoi 参考分辨率下的货位ROI
#  @param scaleX 横向缩放系数（当前帧宽/参考宽）
#  @param scaleY 纵向缩放系数（当前帧高/参考高）
#  @param imgWidth 当前帧宽
#  @param imgHeight 当前帧高
#  @return 换算后的整数ROI；退化或全在帧外返回None
#  @note 夹到[0, imgSize-1]避免边界坐标恰好等于宽/高导致扫描越界
def _scaleRoi(bandRoi: BandRoi, scaleX: float, scaleY: float,
              imgWidth: int, imgHeight: int) -> tuple[int, int, int, int] | None:
    x1 = min(max(0, int(round(bandRoi.x1 * scaleX))), imgWidth - 1)
    y1 = min(max(0, int(round(bandRoi.y1 * scaleY))), imgHeight - 1)
    x2 = min(max(0, int(round(bandRoi.x2 * scaleX))), imgWidth - 1)
    y2 = min(max(0, int(round(bandRoi.y2 * scaleY))), imgHeight - 1)
    if x2 <= x1 or y2 <= y1:
        return None
    return x1, y1, x2, y2


## @brief 统计相邻有效色段之间的内部灰隔数，排除首尾背景与孤立噪声
#  @param result 色带ROI识别结果
#  @return 内部灰隔数量
def _innerSeparatorCount(result: ColorBandRoiResult) -> int:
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
#  @return 夹在[0,1]的置信度；无有效色段返回下限
def _resultConfidence(result: ColorBandRoiResult) -> float:
    if not result.runs:
        return CONFIDENCE_MIN
    value = float(median([run.confidence for run in result.runs]))
    return min(max(value, CONFIDENCE_MIN), CONFIDENCE_MAX)


class ColorBandEngine:
    """ROI色带识别引擎，满足 RecognitionWorker 的 IColorRingDirectEngine 局部协议。"""

    def __init__(self, configDir: str = "",
                 logger: ILogger | None = None,
                 scanWindow: int = DEFAULT_SCAN_WINDOW,
                 scanStep: int = DEFAULT_SCAN_STEP,
                 graySatRatio: float = DEFAULT_GRAY_SAT_RATIO,
                 lowS: int | None = None,
                 graySatHardMax: int | None = None,
                 minStructureConfidence: float = DEFAULT_MIN_STRUCTURE_CONFIDENCE) -> None:
        #  @param lowS 低饱和阈值注入；None 用默认，抬高可排除黑色哑光底反光
        #  @param graySatHardMax 灰色硬阈值注入；None 用默认，抬高可排除黑色哑光底反光
        #  @param minStructureConfidence 放错结构判据的色段置信度下限，排除低置信噪声凑数
        self._configDir: str = configDir
        self._logger: ILogger | None = logger
        ## 黑底排除阈值按构造注入；哑光黑底反光S约20~55，现场抬高以排除为有效色段
        self._roiConfig: ColorBandRoiConfig = ColorBandRoiConfig(
            direction='自动',
            scanWindow=scanWindow,
            scanStep=scanStep,
            graySatRatio=graySatRatio,
            lowS=DEFAULT_LOW_S if lowS is None else lowS,
            graySatHardMax=DEFAULT_GRAY_SAT_HARD_MAX if graySatHardMax is None else graySatHardMax,
        ).normalized()
        ## @brief 放错结构判据的色段置信度下限（构造注入）
        self._minStructureConfidence: float = minStructureConfidence
        self._palette: ColorPalette | None = None
        self._mapping: MappingTable | None = None
        self._mappingIndex: Any = None
        self._layout: BandRoiLayout | None = None
        self._imageLibraries: tuple[Any, Any] | None = None
        self._loaded: bool = False

    ## @brief 装载三份配置；同一实例重复调用幂等
    #  @param path 配置目录（构造未给configDir时以此为准）
    #  @return 无
    def loadModel(self, path: str) -> None:
        if self._loaded:
            return
        configDir = self._configDir if self._configDir else path
        base = Path(configDir)
        try:
            palette = ColorPaletteLoader().load(str(base / COLOR_PALETTE_FILE_NAME))
            mapping = MappingLoader().load(str(base / MAPPING_FILE_NAME))
            layout = BandRoiLoader().load(str(base / COLOR_BAND_ROI_FILE_NAME))
        except EdgeError:
            raise
        except (OSError, ValueError, TypeError) as error:
            raise EdgeError(
                ErrorCode.CONFIG, f"色带ROI配置装载失败: {error}",
            ) from error
        self._palette = palette
        self._mapping = mapping
        ## 预建一次mapping索引供整帧多ROI复用，避免每ROI重复建216条
        self._mappingIndex = _buildMappingIndex(mapping.items)
        self._layout = layout
        self._loaded = True
        self._loadImageLibraries()
        self._logInfo("色带ROI配置装载完成")

    ## @brief 预热并缓存图像库（cv2, numpy）
    def _loadImageLibraries(self) -> tuple[Any, Any]:
        if self._imageLibraries is not None:
            return self._imageLibraries
        try:
            import cv2  # type: ignore
            import numpy  # type: ignore
        except ImportError as error:
            raise EdgeError(
                ErrorCode.CONFIG, f"图像处理库不可用: {error}",
            ) from error
        self._imageLibraries = (cv2, numpy)
        return self._imageLibraries

    ## @brief 按worker生成离线降级四键条目，供采集超时/失败时按没有补齐应答货位
    #  @param workerId 采集线程编号
    #  @return 该路已标定货位的未识别条目（alert_type=missing）；未装载或非法worker返回空列表
    def degradedItemsForWorker(self, workerId: int) -> list[AckItem]:
        if not self._loaded:
            self.loadModel("")
        camera = self._layout.byWorker(int(workerId)) if self._layout else None
        if camera is None:
            return []
        return [
            buildAckItem(bandRoi.position, "", CONFIDENCE_MIN, ALERT_MISSING)
            for bandRoi in camera.positions
            if bandRoi.isCalibration
        ]

    ## @brief 解码JPEG并转HSV；按ROI基准分辨率给出缩放系数
    def _decodeFrame(self, image: FrameImage) -> tuple[Any, Any, float, float]:
        cv2, numpy = self._loadImageLibraries()
        buffer = numpy.frombuffer(image, dtype=numpy.uint8)
        imreadFlag = getattr(cv2, "IMREAD_COLOR", FALLBACK_IMREAD_COLOR)
        frame = cv2.imdecode(buffer, imreadFlag)
        if frame is None:
            raise EdgeError(ErrorCode.CAPTURE, "JPEG 图像解码失败")
        colorFlag = getattr(cv2, "COLOR_BGR2HSV", FALLBACK_COLOR_BGR2HSV)
        hsv = cv2.cvtColor(frame, colorFlag)
        height, width = int(hsv.shape[0]), int(hsv.shape[1])
        if height < MIN_IMAGE_SIZE or width < MIN_IMAGE_SIZE:
            raise EdgeError(ErrorCode.CAPTURE, "图像尺寸非法")
        assert self._layout is not None
        scaleX = width / self._layout.referenceWidth
        scaleY = height / self._layout.referenceHeight
        if scaleX <= 0 or scaleY <= 0:
            raise EdgeError(ErrorCode.CONFIG, "色带ROI缩放系数非法")
        return frame, hsv, scaleX, scaleY

    ## @brief 按worker处理单帧，产出该路所有货位的协议四键条目
    #  @param image JPEG 图像字节
    #  @param workerId 采集线程编号
    #  @return 协议条目列表
    def recognizeFrameByWorker(self, image: FrameImage,
                               workerId: int) -> list[AckItem]:
        if not self._loaded:
            self.loadModel("")
        assert self._layout is not None
        assert self._mapping is not None
        assert self._palette is not None
        camera = self._layout.byWorker(int(workerId))
        if camera is None:
            return []
        startedAt = monotonic()
        frame, hsv, scaleX, scaleY = self._decodeFrame(image)
        imgHeight, imgWidth = int(hsv.shape[0]), int(hsv.shape[1])
        entries = {spec.id: spec for spec in self._palette.colors}
        items: list[AckItem] = []
        ## 同一帧内多个货位共用相同ROI时只识别一次，按换算后ROI缓存识别结果
        roiCache: dict[tuple[int, int, int, int], ColorBandRoiResult] = {}
        for bandRoi in camera.positions:
            ## 未标定骨架货位不参与识别（与老引擎口径一致，且避免整帧占位ROI拖慢）
            if not bandRoi.isCalibration:
                continue
            roi = _scaleRoi(bandRoi, scaleX, scaleY, imgWidth, imgHeight)
            if roi is None:
                ## 换算后ROI退化（全在帧外或尺寸为零），按无工具处理
                items.append(buildAckItem(bandRoi.position, "", CONFIDENCE_MIN, ALERT_MISSING))
                continue
            result = roiCache.get(roi)
            if result is None:
                result = analyzeColorBandRoi(
                    frame, hsv, roi, entries, self._mapping.items,
                    config=self._roiConfig, mappingIndex=self._mappingIndex,
                )
                roiCache[roi] = result
            alertType, confidence, toolId, detectedToolId = self._decide(
                result, bandRoi.position,
            )
            items.append(buildAckItem(
                bandRoi.position, toolId, confidence, alertType, detectedToolId,
            ))
        elapsedMs = (monotonic() - startedAt) * MILLISECONDS_PER_SECOND
        self._logInfo(
            f"worker={workerId} 色带ROI识别耗时={elapsedMs:.2f}ms 货位={len(items)}",
        )
        return items

    ## @brief 三态判据（对外协议只有none/misplaced/missing三种）
    #  @details 1) 五色滑窗反查到当前货位position的候选→none，tool_id填该货位工具号；
    #           2) 未命中本货位且结构可信（有高置信完整五色窗口，或足够有效色段加内部灰隔
    #              且色段置信度中位数达下限）→放错，tool_id留空；仅当可信窗口候选指向唯一
    #              工具号时填detected_tool_id；
    #           3) 其余（纯黑底/色段或内部灰隔不足/候选冲突）→没有工具。
    #  @param result 色带ROI识别结果
    #  @param position 当前货位号
    #  @return (对外告警类型, 置信度, 匹配工具号, 识别出的工具号)
    def _decide(self, result: ColorBandRoiResult,
                position: str) -> tuple[str, float, str, str]:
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
            if window.confidence >= MISPLACED_MIN_WINDOW_CONFIDENCE
        ]
        confidence = _resultConfidence(result)
        ## 结构判据要求色段本身够可信，避免黑底低置信噪声凑够段数与灰隔误报放错
        credibleStructure = (
            len(result.runs) >= MISPLACED_MIN_RUNS_WITHOUT_WINDOW
            and confidence >= self._minStructureConfidence
            and _innerSeparatorCount(result) >= MISPLACED_MIN_INNER_SEPARATORS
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

    ## @brief 记录信息日志
    def _logInfo(self, message: str) -> None:
        if self._logger is not None:
            self._logger.info("ColorBandEngine", message)
