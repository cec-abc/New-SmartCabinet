"""色环识别引擎：e1 三表强类型装载、单路帧 HSV 环采样与协议四键条目产出。"""
from __future__ import annotations

import math
import statistics
from pathlib import Path
from typing import TYPE_CHECKING, Any, NamedTuple

from edge.exceptions import EdgeError, ErrorCode
from edge.infra.roi_binding_loader import (
    DETECTION_BOX_FIELD,
    DETECTION_CLASS_FIELD,
    DETECTION_CONFIDENCE_FIELD,
    DETECTION_ROI_FIELD,
)
from edge.interfaces.i_camera import FrameImage
from edge.interfaces.i_logger import ILogger
from edge.interfaces.i_recognition_engine import DetectionItem, IRecognitionEngine
from edge.modules.recognition.color_ring_decision import (
    DEFAULT_CONFIDENCE_MIN,
    DEFAULT_EMPTY_COLOR_ID,
    RING_CODE_LENGTH,
    ClassifyResult,
    RingRead,
    buildRingAckItem,
    classifyRingCode,
)
from edge.modules.recognition.recognition_utils import (
    ALERT_MISSING,
    CONFIDENCE_MAX,
    CONFIDENCE_MIN,
    POSITION_FIELD,
    TOOL_ID_FIELD,
    AckItem,
)

if TYPE_CHECKING:
    from edge.infra.color_palette_loader import ColorPalette
    from edge.infra.mapping_loader import MappingTable
    from edge.infra.ring_geometry_loader import (
        PositionGeometry,
        RingGeometry,
        RingSpec,
    )

## @file edge/modules/recognition/color_ring_engine.py
## @brief 色环识别引擎：直接对接 e1 三个 loader 的冻结 dataclass，无候选字段探测与 Any 兼容层
## @author 袁燕

## @brief 日志模块名
MODULE_NAME: str = "ColorRingEngine"
## @brief 调色板配置文件名
COLOR_PALETTE_FILE_NAME: str = "color_palette.xml"
## @brief 几何配置文件名
RING_GEOMETRY_FILE_NAME: str = "geometry.xml"
## @brief 映射配置文件名
RING_MAPPING_FILE_NAME: str = "mapping.xml"
## @brief 检测项内部扩展字段：实际色环码
DETECTION_RING_CODES_FIELD: str = "ringCodes"
## @brief 检测项内部扩展字段：告警类型
DETECTION_ALERT_TYPE_FIELD: str = "alertType"
## @brief 检测项内部扩展字段：期望色环码
DETECTION_EXPECTED_CODES_FIELD: str = "expectedCodes"
## @brief HSV 色相通道下标
HUE_INDEX: int = 0
## @brief HSV 饱和度通道下标
SATURATION_INDEX: int = 1
## @brief HSV 明度通道下标
VALUE_INDEX: int = 2
## @brief 图像形状高度下标
IMAGE_HEIGHT_INDEX: int = 0
## @brief 图像形状宽度下标
IMAGE_WIDTH_INDEX: int = 1
## @brief 像素索引步长
PIXEL_STEP: int = 1
## @brief 无 cv2 属性时的解码标志兜底值
FALLBACK_IMREAD_COLOR: int = 1
## @brief 无 cv2 属性时的 BGR 转 HSV 标志兜底值
FALLBACK_COLOR_BGR2HSV: int = 40


## @brief 单帧解码与缩放上下文：集中承载缩放系数、尺寸与可选图像处理库对象
class FrameContext(NamedTuple):
    ## @brief 横向缩放系数 = 当前帧宽 / 基准宽
    scaleX: float
    ## @brief 纵向缩放系数 = 当前帧高 / 基准高
    scaleY: float
    ## @brief 当前帧像素宽
    imageWidth: int
    ## @brief 当前帧像素高
    imageHeight: int
    ## @brief HSV 图像（numpy 数组，图像处理库对象按局部 Any 使用）
    hsv: Any
    ## @brief 数值计算库模块（numpy）
    numpy: Any


## @brief 单货位识别中间结果，供 infer 与四键入口共用
class RingDetection(NamedTuple):
    ## @brief 货位号
    position: str
    ## @brief 工具编号，空串表示该货位无映射
    toolId: str
    ## @brief 判定结果
    result: ClassifyResult
    ## @brief 实际色环码
    ringCodes: RingRead
    ## @brief 期望色环码
    expectedCodes: tuple[int, ...]
    ## @brief 缩放后的 ROI 四角点检测框
    box: tuple[float, float, float, float]


## @brief 色环识别引擎；普通构造可 new，不提供单例
class ColorRingEngine(IRecognitionEngine):
    ## @brief 构造引擎
    #  @param configDir 配置目录；为空时由 loadModel 的 path 提供
    #  @param logger 可选日志器
    #  @param confidenceMin 采样一致率下限与判定位信度下限，构造注入避免魔法数字
    #  @return 无
    def __init__(self, configDir: str = "",
                 logger: ILogger | None = None,
                 confidenceMin: float = DEFAULT_CONFIDENCE_MIN) -> None:
        if not math.isfinite(confidenceMin):
            raise EdgeError(ErrorCode.CONFIG, "色环判定位信度下限必须是有限数")
        self._configDir: str = configDir
        self._logger: ILogger | None = logger
        self._confidenceMin: float = min(
            max(float(confidenceMin), CONFIDENCE_MIN), CONFIDENCE_MAX,
        )
        self._palette: ColorPalette | None = None
        self._geometry: RingGeometry | None = None
        self._mapping: MappingTable | None = None
        self._loaded: bool = False

    ## @brief 装载三份色环配置；同一实例重复调用幂等
    #  @param path 配置目录；构造未给 configDir 时以本参数为准
    #  @return 无
    def loadModel(self, path: str) -> None:
        if self._loaded:
            return
        try:
            from edge.infra.color_palette_loader import ColorPaletteLoader
            from edge.infra.mapping_loader import MappingLoader
            from edge.infra.ring_geometry_loader import RingGeometryLoader
        except ImportError as error:
            raise EdgeError(ErrorCode.CONFIG, "色环配置装载模块不可用") from error
        configDir = self._configDir if self._configDir else path
        base = Path(configDir)
        palettePath = base / COLOR_PALETTE_FILE_NAME
        geometryPath = base / RING_GEOMETRY_FILE_NAME
        mappingPath = base / RING_MAPPING_FILE_NAME
        try:
            palette = ColorPaletteLoader().load(str(palettePath))
            geometry = RingGeometryLoader().load(str(geometryPath))
            mapping = MappingLoader().load(str(mappingPath))
        except EdgeError:
            raise
        except (OSError, ValueError, TypeError) as error:
            raise EdgeError(
                ErrorCode.CONFIG, f"色环配置装载失败: {error}",
            ) from error
        self._palette = palette
        self._geometry = geometry
        self._mapping = mapping
        self._loaded = True
        self._logInfo("色环配置装载完成")

    ## @brief 兼容 IRecognitionEngine 的全图推理入口
    #  @param image JPEG 图像字节
    #  @return 检测项列表；含 className/confidence/box/roiId 与色环内部扩展字段
    def infer(self, image: FrameImage) -> list[DetectionItem]:
        palette, geometry, mapping = self._ensureLoaded()
        frame = self._decodeFrame(image, geometry)
        detections: list[DetectionItem] = []
        for camera in geometry.cameras:
            workerId = int(camera.workerId)
            self._logInfo(f"色环全图识别 workerId={workerId}")
            for position in camera.positions:
                detections.append(self._detectionItemOf(
                    self._recognizePosition(palette, mapping, frame, position),
                ))
        return detections

    ## @brief 按 worker 直接产出协议四键条目
    #  @param image JPEG 图像字节
    #  @param workerId 采集线程编号（正整数）
    #  @return 恰好四键的协议条目列表
    def recognizeFrameByWorker(self, image: FrameImage,
                               workerId: int) -> list[AckItem]:
        palette, geometry, mapping = self._ensureLoaded()
        worker = self._toWorkerId(workerId)
        camera = geometry.byWorker(worker)
        if camera is None:
            return []
        frame = self._decodeFrame(image, geometry)
        return [
            buildRingAckItem(
                detected.position, detected.toolId, detected.result,
            )
            for position in camera.positions
            for detected in [self._recognizePosition(palette, mapping, frame, position)]
        ]

    ## @brief 读取三份已装载配置；未装载态统一抛 CONFIG
    #  @return (调色板, 几何, 映射)
    def _ensureLoaded(self) -> tuple[ColorPalette, RingGeometry, MappingTable]:
        if (not self._loaded or self._palette is None
                or self._geometry is None or self._mapping is None):
            raise EdgeError(ErrorCode.CONFIG, "色环配置未装载，请先调用 loadModel")
        return self._palette, self._geometry, self._mapping

    ## @brief 归一化 workerId：可转正整数，空值 / 非正 / 非法一律 CONFIG
    #  @param workerId 采集线程编号
    #  @return 正整数线程编号
    def _toWorkerId(self, workerId: int) -> int:
        try:
            value = int(workerId)
        except (TypeError, ValueError) as error:
            raise EdgeError(ErrorCode.CONFIG, "workerId 非法") from error
        if value <= 0:
            raise EdgeError(ErrorCode.CONFIG, "workerId 必须为正整数")
        return value

    ## @brief 载入可选图像处理库；缺失时按配置不可用抛 CONFIG
    #  @return (cv2 模块, numpy 模块)
    def _loadImageLibraries(self) -> tuple[Any, Any]:
        try:
            import cv2  # type: ignore
        except ImportError as error:
            raise EdgeError(
                ErrorCode.CONFIG, "未安装图像处理库 opencv-python，色环识别不可用",
            ) from error
        try:
            import numpy  # type: ignore
        except ImportError as error:
            raise EdgeError(
                ErrorCode.CONFIG, "未安装数值计算库 numpy，色环识别不可用",
            ) from error
        return cv2, numpy

    ## @brief 解码 JPEG 并转 HSV，计算缩放上下文
    #  @param image JPEG 图像字节
    #  @param geometry 环几何（提供基准宽高）
    #  @return 帧上下文
    def _decodeFrame(self, image: FrameImage,
                     geometry: RingGeometry) -> FrameContext:
        cv2, numpy = self._loadImageLibraries()
        buffer = numpy.frombuffer(bytearray(image), dtype=numpy.uint8)
        imreadFlag = getattr(cv2, "IMREAD_COLOR", FALLBACK_IMREAD_COLOR)
        frame = cv2.imdecode(buffer, imreadFlag)
        if frame is None:
            raise EdgeError(ErrorCode.CAPTURE, "JPEG 图像解码失败")
        colorFlag = getattr(cv2, "COLOR_BGR2HSV", FALLBACK_COLOR_BGR2HSV)
        hsv = cv2.cvtColor(frame, colorFlag)
        height = self._finiteNumber(hsv.shape[IMAGE_HEIGHT_INDEX], "图像高度")
        width = self._finiteNumber(hsv.shape[IMAGE_WIDTH_INDEX], "图像宽度")
        if height < PIXEL_STEP or width < PIXEL_STEP:
            raise EdgeError(ErrorCode.CAPTURE, "图像尺寸非法")
        refWidth = self._finiteNumber(geometry.referenceWidth, "基准宽度")
        refHeight = self._finiteNumber(geometry.referenceHeight, "基准高度")
        if refWidth <= 0 or refHeight <= 0:
            raise EdgeError(ErrorCode.CONFIG, "环几何基准尺寸非法")
        scaleX = self._finiteNumber(width / refWidth, "横向缩放")
        scaleY = self._finiteNumber(height / refHeight, "纵向缩放")
        if scaleX <= 0 or scaleY <= 0:
            raise EdgeError(ErrorCode.CONFIG, "色环缩放系数非法")
        return FrameContext(
            scaleX, scaleY, int(width), int(height), hsv, numpy,
        )

    ## @brief 采样并判定单个货位；映射缺失时按 missing + 空 toolId 降级
    #  @param palette 调色板
    #  @param mapping 映射表
    #  @param frame 帧上下文
    #  @param position 货位几何
    #  @return 单货位识别中间结果
    def _recognizePosition(self, palette: ColorPalette, mapping: MappingTable,
                           frame: FrameContext,
                           position: PositionGeometry) -> RingDetection:
        ringCodes = self._samplePosition(palette, frame, position)
        item = mapping.byPosition(position.position)
        box = self._boxOfPosition(position, frame)
        if item is None:
            return RingDetection(
                position.position, "",
                ClassifyResult(ALERT_MISSING, CONFIDENCE_MIN),
                ringCodes, (), box,
            )
        result = classifyRingCode(
            ringCodes, item.colorCodes, DEFAULT_EMPTY_COLOR_ID,
            self._confidenceMin,
        )
        return RingDetection(
            position.position, item.toolId, result,
            ringCodes, item.colorCodes, box,
        )

    ## @brief 采样单货位的五个色环；按 index 1~5 顺序
    #  @param palette 调色板
    #  @param frame 帧上下文
    #  @param position 货位几何
    #  @return 五个色号读数
    def _samplePosition(self, palette: ColorPalette, frame: FrameContext,
                        position: PositionGeometry) -> RingRead:
        rings = sorted(position.rings, key=lambda ring: ring.index)
        codes: list[int | None] = [
            self._sampleOneRing(palette, frame, ring) for ring in rings
        ]
        while len(codes) < RING_CODE_LENGTH:
            codes.append(DEFAULT_EMPTY_COLOR_ID)
        return tuple(codes[:RING_CODE_LENGTH])

    ## @brief 单个色环的半径内采样与中位色号归一
    #  @param palette 调色板
    #  @param frame 帧上下文
    #  @param ring 色环几何（单路原图坐标）
    #  @return 中位色号；无匹配色号 / 一致性不足归一为 DEFAULT_EMPTY_COLOR_ID，
    #          环形区域完全越界 / 无像素时返回 None
    def _sampleOneRing(self, palette: ColorPalette, frame: FrameContext,
                       ring: RingSpec) -> int | None:
        cx = self._finiteNumber(ring.cx * frame.scaleX, "缩放圆心 x")
        cy = self._finiteNumber(ring.cy * frame.scaleY, "缩放圆心 y")
        radius = self._finiteNumber(
            ring.radius * min(frame.scaleX, frame.scaleY), "缩放半径",
        )
        left = max(0, math.floor(cx - radius))
        top = max(0, math.floor(cy - radius))
        right = min(frame.imageWidth - PIXEL_STEP, math.ceil(cx + radius))
        bottom = min(frame.imageHeight - PIXEL_STEP, math.ceil(cy + radius))
        if left > right or top > bottom:
            return None
        gridY, gridX = frame.numpy.ogrid[
            top:bottom + PIXEL_STEP, left:right + PIXEL_STEP
        ]
        offsetX = gridX - cx
        offsetY = gridY - cy
        mask = offsetX * offsetX + offsetY * offsetY <= radius * radius
        region = frame.hsv[top:bottom + PIXEL_STEP, left:right + PIXEL_STEP]
        pixels = region[mask]
        if int(pixels.size) == 0:
            return None
        colorIds: list[int] = []
        for pixel in pixels:
            hue = int(pixel[HUE_INDEX])
            saturation = int(pixel[SATURATION_INDEX])
            value = int(pixel[VALUE_INDEX])
            colorId = palette.colorOf(hue, saturation, value)
            if colorId is not None:
                colorIds.append(colorId)
        if not colorIds:
            return DEFAULT_EMPTY_COLOR_ID
        medianId = int(statistics.median_low(colorIds))
        agreement = sum(1 for code in colorIds if code == medianId) / len(colorIds)
        if not math.isfinite(agreement) or agreement < self._confidenceMin:
            return DEFAULT_EMPTY_COLOR_ID
        return medianId

    ## @brief 取缩放后的 ROI 四角点作为检测框，恒等包含于 ROI
    #  @param position 货位几何
    #  @param frame 帧上下文
    #  @return (x1, y1, x2, y2)
    def _boxOfPosition(self, position: PositionGeometry,
                       frame: FrameContext) -> tuple[float, float, float, float]:
        x1 = self._finiteNumber(position.roiX1 * frame.scaleX, "ROI 左边")
        y1 = self._finiteNumber(position.roiY1 * frame.scaleY, "ROI 上边")
        x2 = self._finiteNumber(position.roiX2 * frame.scaleX, "ROI 右边")
        y2 = self._finiteNumber(position.roiY2 * frame.scaleY, "ROI 下边")
        return x1, y1, x2, y2

    ## @brief 中间结果转成带内部扩展字段的检测项
    #  @param detected 单货位识别中间结果
    #  @return 检测项
    def _detectionItemOf(self, detected: RingDetection) -> DetectionItem:
        return {
            DETECTION_CLASS_FIELD: detected.toolId or detected.result.alertType,
            DETECTION_CONFIDENCE_FIELD: detected.result.confidence,
            DETECTION_BOX_FIELD: [
                detected.box[0], detected.box[1],
                detected.box[2], detected.box[3],
            ],
            DETECTION_ROI_FIELD: detected.position,
            POSITION_FIELD: detected.position,
            TOOL_ID_FIELD: detected.toolId,
            DETECTION_RING_CODES_FIELD: detected.ringCodes,
            DETECTION_ALERT_TYPE_FIELD: detected.result.alertType,
            DETECTION_EXPECTED_CODES_FIELD: detected.expectedCodes,
        }

    ## @brief 数值先判有限再转 float
    #  @param value 原始数值
    #  @param label 异常标签
    #  @return 有限浮点数
    def _finiteNumber(self, value: float, label: str) -> float:
        number = float(value)
        if not math.isfinite(number):
            raise EdgeError(ErrorCode.CONFIG, f"色环数值非有限: {label}")
        return number

    ## @brief 可选日志出口
    #  @param message 日志内容
    #  @return 无
    def _logInfo(self, message: str) -> None:
        if self._logger is not None:
            self._logger.info(MODULE_NAME, message)
