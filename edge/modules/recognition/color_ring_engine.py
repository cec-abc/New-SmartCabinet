"""色环识别引擎：e1 三表强类型装载、单路帧 HSV 环采样与协议四键条目产出。"""
from __future__ import annotations

import math
import xml.etree.ElementTree as ET
from collections import defaultdict
from pathlib import Path
from time import monotonic
from typing import TYPE_CHECKING, Any, NamedTuple

from edge.exceptions import EdgeError, ErrorCode
from edge.infra.color_code_constants import WILDCARD_CODE
from edge.interfaces.i_camera import FrameImage
from edge.interfaces.i_logger import ILogger
from edge.interfaces.i_recognition_engine import DetectionItem, IRecognitionEngine
from edge.modules.recognition.color_ring_decision import (
    ALERT_LOW_CONFIDENCE,
    COLOR_ID_MAX,
    COLOR_ID_MIN,
    DEFAULT_CONFIDENCE_MIN,
    DEFAULT_EMPTY_COLOR_ID,
    RING_CODE_LENGTH,
    ClassifyResult,
    RingRead,
    buildRingAckItem,
    classifyRingCode,
)
from edge.modules.recognition.color_sampling import (
    RingColorSample,
    sampleRectColor,
    sampleRingColor,
)
from edge.modules.recognition.recognition_utils import (
    ALERT_MISSING,
    ALERT_NONE,
    ALERT_UNKNOWN,
    CONFIDENCE_MAX,
    CONFIDENCE_MIN,
    DETECTION_BOX_FIELD,
    DETECTION_CLASS_FIELD,
    DETECTION_CONFIDENCE_FIELD,
    DETECTION_ROI_FIELD,
    POSITION_FIELD,
    TOOL_ID_FIELD,
    AckItem,
    buildAckItem,
    wireAlertType,
)

if TYPE_CHECKING:
    from edge.infra.color_palette_loader import ColorPalette
    from edge.infra.mapping_loader import MappingItem, MappingTable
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
## @brief 可选颜色例外配置文件名；不存在时不启用例外
RING_COLOR_EXCEPTIONS_FILE_NAME: str = "color_ring_exceptions.xml"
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
## @brief numpy数组第一维下标
ARRAY_FIRST_INDEX: int = 0
## @brief 色环采样内圈比例：只取半径该比例以内的像素，避开边缘与底色交界
DEFAULT_RING_CORE_RATIO: float = 0.6
## @brief 色环区域清晰度下限（拉普拉斯方差）；0 表示不检查，须现场实测后注入
DEFAULT_MIN_SHARPNESS: float = 0.0
## @brief 无 cv2 属性时的解码标志兜底值
FALLBACK_IMREAD_COLOR: int = 1
## @brief 无 cv2 属性时的 BGR 转 HSV 标志兜底值
FALLBACK_COLOR_BGR2HSV: int = 40
## @brief 共享采样口径默认值：命中像素占采样像素比例下限
DEFAULT_VALID_RATIO_MIN: float = 0.6
## @brief 共享采样口径默认值：基准采样半径（配置像素）
DEFAULT_SAMPLE_RADIUS: int = 3
## @brief 共享采样口径默认值：兜底采样半径（配置像素）
DEFAULT_FALLBACK_RADIUS: int = 4
## @brief 共享采样口径默认值：色号匹配策略
DEFAULT_MATCH_POLICY: str = "display_stable"
## @brief 合法色号匹配策略集合
VALID_MATCH_POLICIES: tuple[str, ...] = ("display_stable", "palette_strict")
## @brief 色号对应颜色名称，仅用于日志，不参与协议与判定
COLOR_NAMES: tuple[str, ...] = ("红", "橙", "黄绿", "绿", "青绿", "青蓝")
## @brief 秒转毫秒系数
MILLISECONDS_PER_SECOND: int = 1000
## @brief 色环序号下界，用于日志
RING_INDEX_MIN: int = 1
## @brief 每轮打印期望色/实际色/HSV中值的重点货位；用于现场纠偏采样边界
TRACKED_COLOR_POSITIONS: frozenset[str] = frozenset({
    "01-01", "01-02", "01-03", "01-04", "01-05",
    "01-06", "01-07", "01-13", "01-18", "01-21", "01-39",
    "01-11", "01-19", "01-28", "01-35", "01-31",
})


## @brief 单个货位单个环的颜色例外规则；命中时固定为指定色号
class RingColorException(NamedTuple):
    position: str
    ringIndex: int
    colorCode: int
    hMin: int
    hMax: int
    sMin: int
    sMax: int
    vMin: int
    vMax: int
    toolId: str = ""

    ## @brief 判断HSV中值是否命中该例外规则
    #  @param hsv HSV中值
    #  @return 命中返回True
    def matches(self, hsv: tuple[int, int, int]) -> bool:
        h, s, v = hsv
        return (
            self.hMin <= h <= self.hMax
            and self.sMin <= s <= self.sMax
            and self.vMin <= v <= self.vMax
        )

    ## @brief 例外规则的紧凑日志文本
    def text(self) -> str:
        toolText: str = f" tool={self.toolId}" if self.toolId else ""
        return (
            f"H{self.hMin}-{self.hMax} S{self.sMin}-{self.sMax} "
            f"V{self.vMin}-{self.vMax}{toolText}"
        )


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


## @brief 单环采样证据：环号 + 首次/兜底采样明细
RingSampleEvidence = tuple[
    tuple[int, tuple[RingColorSample, ...]],
    ...,
]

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
    ## @brief 重点货位的采样证据；普通货位为空元组避免开销
    sampleEvidence: RingSampleEvidence = ()


## @brief 判断实际色码是否匹配期望色码；期望为255的位置不参与比较
#  @param expected 期望色码
#  @param actual 实际色码
#  @return 长度一致且所有非255位相等时返回True
def _colorCodesMatchWildcard(expected: tuple[int, ...],
                             actual: tuple[int, ...]) -> bool:
    return len(expected) == len(actual) and all(
        expectedCode == WILDCARD_CODE or expectedCode == actual[index]
        for index, expectedCode in enumerate(expected)
    )


## @brief 色环识别引擎；普通构造可 new，不提供单例
class ColorRingEngine(IRecognitionEngine):
    ## @brief 构造引擎
    #  @param configDir 配置目录；为空时由 loadModel 的 path 提供
    #  @param logger 可选日志器
    #  @param confidenceMin 采样一致率下限与判定位信度下限，构造注入避免魔法数字
    #  @param ringCoreRatio 色环采样内圈比例，取 (0,1]；内圈避开边缘底色交界，默认 0.6
    #  @param minSharpness 色环区域清晰度下限（拉普拉斯方差）；小于等于 0 表示不检查
    #  @param validRatioMin 命中像素占采样像素的比例下限，[0,1]
    #  @param sampleRadius 基准采样半径（配置像素），按缩放系数换算到当前帧
    #  @param fallbackRadius 兜底采样半径（配置像素），不小于基准半径
    #  @param matchPolicy 共享色号匹配策略（display_stable / palette_strict）
    #  @return 无
    def __init__(self, configDir: str = "",
                 logger: ILogger | None = None,
                 confidenceMin: float = DEFAULT_CONFIDENCE_MIN,
                 ringCoreRatio: float = DEFAULT_RING_CORE_RATIO,
                 minSharpness: float = DEFAULT_MIN_SHARPNESS,
                 validRatioMin: float = DEFAULT_VALID_RATIO_MIN,
                 sampleRadius: int = DEFAULT_SAMPLE_RADIUS,
                 fallbackRadius: int = DEFAULT_FALLBACK_RADIUS,
                 matchPolicy: str = DEFAULT_MATCH_POLICY) -> None:
        if not math.isfinite(confidenceMin):
            raise EdgeError(ErrorCode.CONFIG, "色环判定位信度下限必须是有限数")
        if not math.isfinite(ringCoreRatio) or not 0 < ringCoreRatio <= 1:
            raise EdgeError(ErrorCode.CONFIG, "色环采样内圈比例必须是 (0,1] 之间的有限数")
        if not math.isfinite(minSharpness):
            raise EdgeError(ErrorCode.CONFIG, "色环清晰度下限必须是有限数")
        if not math.isfinite(validRatioMin) or not 0 <= validRatioMin <= 1:
            raise EdgeError(ErrorCode.CONFIG, "色环有效像素占比下限必须是 [0,1] 之间的有限数")
        if (not math.isfinite(sampleRadius)
                or float(int(sampleRadius)) != sampleRadius
                or not 1 <= sampleRadius <= 20):
            raise EdgeError(ErrorCode.CONFIG, "色环基准采样半径必须是 1~20 的整数")
        if (not math.isfinite(fallbackRadius)
                or float(int(fallbackRadius)) != fallbackRadius
                or not 1 <= fallbackRadius <= 30):
            raise EdgeError(ErrorCode.CONFIG, "色环兜底采样半径必须是 1~30 的整数")
        if fallbackRadius < sampleRadius:
            raise EdgeError(ErrorCode.CONFIG, "色环兜底采样半径不能小于基准采样半径")
        if matchPolicy not in VALID_MATCH_POLICIES:
            raise EdgeError(ErrorCode.CONFIG, f"色环匹配策略非法: {matchPolicy}")
        self._configDir: str = configDir
        self._logger: ILogger | None = logger
        self._confidenceMin: float = min(
            max(float(confidenceMin), CONFIDENCE_MIN), CONFIDENCE_MAX,
        )
        self._ringCoreRatio: float = float(ringCoreRatio)
        self._minSharpness: float = float(minSharpness)
        self._validRatioMin: float = float(validRatioMin)
        self._sampleRadius: int = int(sampleRadius)
        self._fallbackRadius: int = int(fallbackRadius)
        self._matchPolicy: str = matchPolicy
        self._palette: ColorPalette | None = None
        self._geometry: RingGeometry | None = None
        self._mapping: MappingTable | None = None
        self._colorExceptions: dict[str, tuple[RingColorException, ...]] = {}
        self._colorExceptionsByRing: dict[
            tuple[str, int], tuple[RingColorException, ...]
        ] = {}
        self._colorExceptionsByToolRing: dict[
            tuple[str, str, int], tuple[RingColorException, ...]
        ] = {}
        self._loaded: bool = False
        self._imageLibraries: tuple[Any, Any] | None = None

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
        self._validateTables(palette, geometry, mapping)
        exceptions = self._loadColorExceptions(
            base / RING_COLOR_EXCEPTIONS_FILE_NAME,
        )
        self._palette = palette
        self._geometry = geometry
        self._mapping = mapping
        self._colorExceptions = exceptions
        self._colorExceptionsByRing = self._buildColorExceptionIndexes(exceptions)
        self._colorExceptionsByToolRing = self._buildColorExceptionToolIndexes(
            exceptions,
        )
        self._loaded = True
        ## 启动期预热图像库，避免10个worker首次识别时并发导入
        self._loadImageLibraries()
        self._logInfo("色环配置装载完成")

    ## @brief 读取可选环级颜色例外配置；文件不存在时返回空表
    #  @param path 例外配置路径
    #  @return 以货位为键的例外规则表
    #  @raises EdgeError 配置格式或范围非法
    def _loadColorExceptions(
        self, path: Path,
    ) -> dict[str, tuple[RingColorException, ...]]:
        if not path.exists():
            return {}
        try:
            root = ET.parse(path).getroot()
        except (ET.ParseError, OSError, ValueError) as error:
            raise EdgeError(
                ErrorCode.CONFIG, f"颜色例外配置解析失败: {error}",
            ) from error
        buckets: dict[str, list[RingColorException]] = defaultdict(list)
        for node in root.findall("rule"):
            position = str(node.get("position", "")).strip()
            if not position:
                raise EdgeError(ErrorCode.CONFIG, "颜色例外规则缺少 position")
            ringIndex = self._parseExceptionInt(
                node.get("ring", ""), "ring", RING_INDEX_MIN, RING_CODE_LENGTH,
            )
            colorCode = self._parseExceptionInt(
                node.get("color", ""), "color", COLOR_ID_MIN, COLOR_ID_MAX,
            )
            hMin = self._parseExceptionInt(node.get("hMin", ""), "hMin", 0, 179)
            hMax = self._parseExceptionInt(node.get("hMax", ""), "hMax", 0, 179)
            sMin = self._parseExceptionInt(node.get("sMin", ""), "sMin", 0, 255)
            sMax = self._parseExceptionInt(node.get("sMax", ""), "sMax", 0, 255)
            vMin = self._parseExceptionInt(node.get("vMin", ""), "vMin", 0, 255)
            vMax = self._parseExceptionInt(node.get("vMax", ""), "vMax", 0, 255)
            if hMin > hMax or sMin > sMax or vMin > vMax:
                raise EdgeError(
                    ErrorCode.CONFIG,
                    f"颜色例外规则区间非法: position={position} ring={ringIndex}",
                )
            toolId = str(node.get("toolId", "")).strip()
            buckets[position].append(RingColorException(
                position, ringIndex, colorCode,
                hMin, hMax, sMin, sMax, vMin, vMax,
                toolId,
            ))
        result = {
            position: tuple(rules) for position, rules in buckets.items()
        }
        self._logInfo(f"颜色例外配置装载完成: {sum(len(x) for x in result.values())}条")
        return result

    ## @brief 建立(货位,环号)白名单索引
    #  @param exceptions 货位级白名单表
    #  @return 以(货位,环号)为键的规则表
    def _buildColorExceptionIndexes(
        self, exceptions: dict[str, tuple[RingColorException, ...]],
    ) -> dict[tuple[str, int], tuple[RingColorException, ...]]:
        buckets: dict[tuple[str, int], list[RingColorException]] = defaultdict(list)
        for position, rules in exceptions.items():
            for rule in rules:
                buckets[(position, rule.ringIndex)].append(rule)
        return {key: tuple(rules) for key, rules in buckets.items()}

    ## @brief 建立(货位,工具号,环号)白名单索引
    #  @param exceptions 货位级白名单表
    #  @return 以(货位,工具号,环号)为键的规则表；legacy规则不进入该索引
    def _buildColorExceptionToolIndexes(
        self, exceptions: dict[str, tuple[RingColorException, ...]],
    ) -> dict[tuple[str, str, int], tuple[RingColorException, ...]]:
        buckets: dict[tuple[str, str, int], list[RingColorException]] = defaultdict(list)
        for position, rules in exceptions.items():
            for rule in rules:
                if not rule.toolId:
                    continue
                buckets[(position, rule.toolId, rule.ringIndex)].append(rule)
        return {key: tuple(rules) for key, rules in buckets.items()}

    ## @brief 解析颜色例外规则整数字段
    #  @param raw 原始文本
    #  @param name 字段名
    #  @param lower 下界
    #  @param upper 上界
    #  @return 合法整数
    #  @raises EdgeError 字段非法
    def _parseExceptionInt(self, raw: str, name: str,
                           lower: int, upper: int) -> int:
        try:
            value = int(str(raw).strip())
        except (TypeError, ValueError) as error:
            raise EdgeError(
                ErrorCode.CONFIG, f"颜色例外规则 {name} 非法: {raw}",
            ) from error
        if not lower <= value <= upper:
            raise EdgeError(
                ErrorCode.CONFIG,
                f"颜色例外规则 {name} 越界: {value}，允许 {lower}~{upper}",
            )
        return value

    ## @brief 三表强一致校验：色表覆盖 0~5 与保留空位色、货位集合双向一致且逐位同色号
    #  @param palette 调色板
    #  @param geometry 环几何
    #  @param mapping 映射表
    #  @return 无
    #  @raises EdgeError 任一维度不一致时抛 CONFIG，消息指出第一个不一致货位
    def _validateTables(self, palette: ColorPalette, geometry: RingGeometry,
                        mapping: MappingTable) -> None:
        colorIds = {spec.id for spec in palette.colors}
        requiredIds = set(range(COLOR_ID_MIN, COLOR_ID_MAX + 1))
        missingIds = sorted(requiredIds - colorIds)
        if missingIds:
            raise EdgeError(
                ErrorCode.CONFIG, f"三表强一致校验失败：调色板缺少色号 {missingIds}",
            )
        reserved = palette.reservedId
        if not isinstance(reserved, int) or reserved in requiredIds or reserved < 0:
            raise EdgeError(
                ErrorCode.CONFIG, f"三表强一致校验失败：保留空位色非法 {reserved}",
            )
        geometryCodes: dict[str, tuple[int, ...]] = {}
        for camera in geometry.cameras:
            for position in camera.positions:
                geometryCodes[position.position] = tuple(
                    ring.colorIndex
                    for ring in sorted(position.rings, key=lambda ring: ring.index)
                )
        mappingCodes = {item.position: item.colorCodes for item in mapping.items}
        for position in geometryCodes:
            if position not in mappingCodes:
                raise EdgeError(
                    ErrorCode.CONFIG,
                    f"三表强一致校验失败：货位 {position} 在映射表中缺失",
                )
            if mappingCodes[position] == geometryCodes[position]:
                continue
            if _colorCodesMatchWildcard(
                mappingCodes[position], geometryCodes[position],
            ):
                continue
            mappingItem = mapping.byPosition(position)
            if mappingItem is not None and mappingItem.group:
                allowed = tuple(item.colorCodes for item in mapping.byGroup(mappingItem.group))
                if any(
                    _colorCodesMatchWildcard(candidate, geometryCodes[position])
                    for candidate in allowed
                ):
                    continue
            raise EdgeError(
                ErrorCode.CONFIG,
                f"三表强一致校验失败：货位 {position} 色号不一致，"
                f"geometry={geometryCodes[position]} "
                f"mapping={mappingCodes[position]}",
            )
        for position in mappingCodes:
            if position not in geometryCodes:
                raise EdgeError(
                    ErrorCode.CONFIG,
                    f"三表强一致校验失败：货位 {position} 在环几何中缺失",
                )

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
                ## 未标定骨架货位不参与识别
                if not position.isCalibration:
                    continue
                detections.append(self._detectionItemOf(
                    self._recognizePosition(palette, mapping, frame, position),
                ))
        return detections

    ## @brief 按 worker 生成离线降级四键条目，替代旧 roi_binding.csv 降级源
    #  @param workerId 采集线程编号
    #  @return 该 worker 已标定货位的未识别条目；未装载或非法 worker 返回空列表
    def degradedItemsForWorker(self, workerId: int) -> list[AckItem]:
        try:
            _palette, geometry, _mapping = self._ensureLoaded()
            camera = geometry.byWorker(self._toWorkerId(workerId))
        except EdgeError:
            return []
        return [
            buildAckItem(
                position.position, "", CONFIDENCE_MIN, wireAlertType(ALERT_UNKNOWN),
            )
            for position in camera.positions
            if position.isCalibration
        ]

    ## @brief 按 worker 直接产出协议四键条目
    #  @param image JPEG 图像字节
    #  @param workerId 采集线程编号（正整数）
    #  @return 恰好四键的协议条目列表
    def recognizeFrameByWorker(self, image: FrameImage,
                               workerId: int) -> list[AckItem]:
        startedAt = monotonic()
        palette, geometry, mapping = self._ensureLoaded()
        worker = self._toWorkerId(workerId)
        camera = geometry.byWorker(worker)
        if camera is None:
            return []
        decodeStart = monotonic()
        frame = self._decodeFrame(image, geometry)
        decodeMs = (monotonic() - decodeStart) * MILLISECONDS_PER_SECOND
        sampleStart = monotonic()
        ackItems: list[AckItem] = []
        normalCount: int = 0
        abnormalCount: int = 0
        for position in camera.positions:
            ## 未标定骨架货位不参与识别
            if not position.isCalibration:
                continue
            detected = self._recognizePosition(palette, mapping, frame, position)
            if detected.result.alertType == ALERT_NONE:
                normalCount += 1
            else:
                ## 120 货位规模下逐条打印会拖慢识别；仅重点货位输出颜色与HSV明细
                abnormalCount += 1
            mappingItem = mapping.byPosition(detected.position)
            expectedToolId: str = "" if mappingItem is None else mappingItem.toolId
            toolAbnormal = (
                not detected.toolId or detected.toolId != expectedToolId
            )
            if (
                detected.position in TRACKED_COLOR_POSITIONS
                and (toolAbnormal or detected.result.alertType != ALERT_NONE)
            ):
                ## 白名单采集已由标定软件承担；生产只在异常轮输出HSV证据
                self._logRingColors(
                    worker, palette, frame, position, detected,
                    expectedToolId, toolAbnormal,
                )
            ackItems.append(buildRingAckItem(
                detected.position, detected.toolId, detected.result,
            ))
        sampleMs = (monotonic() - sampleStart) * MILLISECONDS_PER_SECOND
        totalMs = (monotonic() - startedAt) * MILLISECONDS_PER_SECOND
        self._logInfo(
            f"worker={worker} 色环识别耗时: 解码={decodeMs:.2f}ms "
            f"采样判定={sampleMs:.2f}ms 合计={totalMs:.2f}ms "
            f"货位={len(ackItems)} 环数={len(ackItems) * RING_CODE_LENGTH} "
            f"正常={normalCount} 异常={abnormalCount}",
        )
        return ackItems

    ## @brief 输出重点货位五个色环的期望色/实际色/HSV中值
    #  @param workerId 采集线程编号
    #  @param palette 调色板
    #  @param frame 当前帧上下文
    #  @param position 货位几何
    #  @param detected 单货位识别中间结果
    #  @param expectedToolId mapping中该货位的期望工具号
    #  @param toolAbnormal 工具号是否为空或与期望不一致
    #  @return 无
    def _logRingColors(self, workerId: int, palette: ColorPalette,
                       frame: FrameContext, position: PositionGeometry,
                       detected: RingDetection, expectedToolId: str,
                       toolAbnormal: bool) -> None:
        parts: list[str] = []
        rings = sorted(position.rings, key=lambda ring: ring.index)
        for ringIndex, (ring, actualCode, expectedCode) in enumerate(
            zip(rings, detected.ringCodes, detected.expectedCodes),
            start=RING_INDEX_MIN,
        ):
            hsv = self._medianHsvAtRing(frame, ring)
            expectedRange = self._expectedHsvRange(palette, expectedCode)
            evidence = self._formatSampleEvidence(
                detected.sampleEvidence, ringIndex,
            )
            parts.append(
                f"环{ringIndex}:期望{self._colorLabel(expectedCode)}"
                f"{expectedRange}/实际{self._colorLabel(actualCode)}"
                f"/HSV={hsv}/证据={evidence}"
            )
        self._logInfo(
            f"worker={workerId} 货位 {detected.position} 色环颜色HSV "
            f"tool_id={detected.toolId or '空'}/期望={expectedToolId or '空'}"
            f"/异常={'是' if toolAbnormal else '否'} "
            + " ".join(parts)
            + f" 判定={detected.result.alertType} "
            + f"置信度={detected.result.confidence:.2f}",
        )

    ## @brief 把单环采样证据格式化成紧凑日志文本
    #  @param evidence 单货位采样证据
    #  @param ringIndex 环号，从1开始
    #  @return 证据文本
    def _formatSampleEvidence(self, evidence: RingSampleEvidence,
                              ringIndex: int) -> str:
        samples = next(
            (items for index, items in evidence if index == ringIndex), (),
        )
        if not samples:
            return "无"
        parts: list[str] = []
        for sampleIndex, sample in enumerate(samples, start=RING_INDEX_MIN):
            parts.append(
                f"s{sampleIndex}:{self._colorLabel(sample.code)}"
                f"/{sample.reason}"
                f"/a={sample.agreement:.2f}"
                f"/v={sample.validRatio:.2f}"
                f"/n={sample.matched}:{sample.total}"
            )
        return "|".join(parts)

    ## @brief 取单环采样圆的HSV中值；只用于诊断，不参与判定
    #  @param frame 当前帧上下文
    #  @param ring 色环几何
    #  @return (H,S,V) 中值；无像素时为 None
    def _medianHsvAtRing(self, frame: FrameContext,
                         ring: RingSpec) -> tuple[int, int, int] | None:
        cx = self._finiteNumber(ring.cx * frame.scaleX, "缩放圆心 x")
        cy = self._finiteNumber(ring.cy * frame.scaleY, "缩放圆心 y")
        minScale = min(frame.scaleX, frame.scaleY)
        radius = self._finiteNumber(
            self._sampleRadius * minScale * self._ringCoreRatio,
            "诊断采样半径",
        )
        if radius <= 0:
            return None
        left = max(0, math.floor(cx - radius))
        top = max(0, math.floor(cy - radius))
        right = min(frame.imageWidth - PIXEL_STEP, math.ceil(cx + radius))
        bottom = min(frame.imageHeight - PIXEL_STEP, math.ceil(cy + radius))
        if left > right or top > bottom:
            return None
        gridY, gridX = frame.numpy.ogrid[top:bottom + 1, left:right + 1]
        mask = (gridX - cx) ** 2 + (gridY - cy) ** 2 <= radius ** 2
        pixels = frame.hsv[top:bottom + 1, left:right + 1][mask]
        if len(pixels) == 0:
            return None
        median = frame.numpy.median(pixels, axis=ARRAY_FIRST_INDEX).astype(int)
        return (int(median[HUE_INDEX]), int(median[SATURATION_INDEX]),
                int(median[VALUE_INDEX]))

    ## @brief 取期望色号在色表中的HSV闭区间文本
    #  @param palette 调色板
    #  @param expectedCode 期望色号
    #  @return 区间文本；未命中色表时返回空串
    def _expectedHsvRange(self, palette: ColorPalette,
                          expectedCode: int | None) -> str:
        if expectedCode is None:
            return ""
        spec = next(
            (item for item in palette.colors if int(item.id) == expectedCode),
            None,
        )
        if spec is None:
            return ""
        return (
            f"[H{spec.hMin}-{spec.hMax} S{spec.sMin}-{spec.sMax} "
            f"V{spec.vMin}-{spec.vMax}]"
        )

    ## @brief 把色号转成日志文本；空位/未识别单独标注
    #  @param code 色号或 None
    #  @return 日志文本
    def _colorLabel(self, code: int | None) -> str:
        if code is None:
            return "未识别"
        if code == DEFAULT_EMPTY_COLOR_ID:
            return "空位"
        if 0 <= code < len(COLOR_NAMES):
            return f"{code}{COLOR_NAMES[code]}"
        return f"{code}越界"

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
        if self._imageLibraries is not None:
            return self._imageLibraries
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
        self._imageLibraries = (cv2, numpy)
        return self._imageLibraries

    ## @brief 解码 JPEG 并转 HSV，计算缩放上下文
    #  @param image JPEG 图像字节
    #  @param geometry 环几何（提供基准宽高）
    #  @return 帧上下文
    def _decodeFrame(self, image: FrameImage,
                     geometry: RingGeometry) -> FrameContext:
        cv2, numpy = self._loadImageLibraries()
        buffer = numpy.frombuffer(image, dtype=numpy.uint8)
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

    ## @brief 统一构造单货位识别结果，避免判定分支重复拼装
    def _detection(self, position: PositionGeometry, toolId: str,
                   result: ClassifyResult, ringCodes: RingRead,
                   expectedCodes: tuple[int, ...],
                   box: tuple[float, float, float, float],
                   evidence: RingSampleEvidence) -> RingDetection:
        return RingDetection(
            position.position, toolId, result,
            ringCodes, expectedCodes, box, evidence,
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
        rings = sorted(position.rings, key=lambda ring: ring.index)
        collectEvidence = position.position in TRACKED_COLOR_POSITIONS
        ringCodes, evidence = self._sampleRings(
            palette, frame, rings, collectEvidence,
        )
        item = mapping.byPosition(position.position)
        box = self._boxOfPosition(position, frame)
        if item is None:
            ringCodes = self._applyColorExceptions(
                frame, position, rings, ringCodes,
            )
            return self._detection(
                position, "", ClassifyResult(ALERT_MISSING, CONFIDENCE_MIN),
                ringCodes, (), box, evidence,
            )
        geometryCodes: tuple[int, ...] = tuple(
            ring.colorIndex for ring in rings
        )
        if item.group:
            return self._recognizeInterchangeable(
                frame, position, rings, item, mapping, ringCodes,
                geometryCodes, box, evidence,
            )
        ringCodes = self._applyColorExceptions(
            frame, position, rings, ringCodes, item.toolId,
            expectedCodes=item.colorCodes,
        )
        if item.colorCodes != geometryCodes:
            self._logInfo(
                f"货位 {position.position} 色号双源不一致：geometry={geometryCodes} "
                f"mapping={item.colorCodes}，按 mapping 判定"
            )
        result = classifyRingCode(
            ringCodes, item.colorCodes, DEFAULT_EMPTY_COLOR_ID,
            self._confidenceMin,
        )
        ## 非group货位只允许本position的toolId；
        ## 有效色码但不属于本position时，alert_type=misplaced，tool_id留空。
        toolId: str = ""
        if result.alertType == ALERT_NONE:
            toolId = item.toolId
        return self._detection(
            position, toolId, result, ringCodes, item.colorCodes, box, evidence,
        )

    ## @brief 互换组货位识别：先找组内工具候选，再按工具级白名单解歧
    def _recognizeInterchangeable(self, frame: FrameContext,
                                  position: PositionGeometry,
                                  rings: tuple[RingSpec, ...] | list[RingSpec],
                                  item: MappingItem, mapping: MappingTable,
                                  rawCodes: RingRead,
                                  geometryCodes: tuple[int, ...],
                                  box: tuple[float, float, float, float],
                                  evidence: RingSampleEvidence) -> RingDetection:
        candidates = mapping.byGroup(item.group)
        if any(
            rawCodes[index] is None
            and any(
                candidate.colorCodes[index] != WILDCARD_CODE
                for candidate in candidates
            )
            for index in range(RING_CODE_LENGTH)
        ):
            return self._detection(
                position, "",
                ClassifyResult(ALERT_LOW_CONFIDENCE, CONFIDENCE_MIN),
                rawCodes, item.colorCodes, box, evidence,
            )
        resolved: list[tuple[MappingItem, RingRead, int]] = []
        hsvCache: dict[int, tuple[int, int, int] | None] = {}
        for candidate in candidates:
            corrected = self._applyColorExceptions(
                frame, position, rings, rawCodes, candidate.toolId, True,
                hsvCache, expectedCodes=candidate.colorCodes,
            )
            diff = self._ringCodeDiff(corrected, candidate.colorCodes)
            if diff <= 1:
                resolved.append((candidate, corrected, diff))
        exact = [entry for entry in resolved if entry[2] == 0]
        if len(exact) == 1:
            candidate, ringCodes, _diff = exact[ARRAY_FIRST_INDEX]
            result = ClassifyResult(ALERT_NONE, CONFIDENCE_MAX)
            self._logInfo(
                f"货位 {position.position} 互换组命中：group={item.group} "
                f"tool={candidate.toolId}/codes={candidate.colorCodes}"
            )
            return self._detection(
                position, candidate.toolId, result,
                ringCodes, candidate.colorCodes, box, evidence,
            )
        if len(exact) > 1:
            self._logInfo(
                f"货位 {position.position} 互换组多工具完全匹配，低置信不猜："
                f"tools={[entry[0].toolId for entry in exact]}"
            )
            return self._detection(
                position, "",
                ClassifyResult(ALERT_LOW_CONFIDENCE, CONFIDENCE_MIN),
                rawCodes, item.colorCodes, box, evidence,
            )
        near = [entry for entry in resolved if entry[2] == 1]
        if len(near) == 1:
            candidate, ringCodes, _diff = near[ARRAY_FIRST_INDEX]
            result = ClassifyResult(ALERT_NONE, self._confidenceMin)
            self._logInfo(
                f"货位 {position.position} 互换组单环容错命中：group={item.group} "
                f"tool={candidate.toolId}/codes={candidate.colorCodes}"
            )
            return self._detection(
                position, candidate.toolId, result,
                ringCodes, candidate.colorCodes, box, evidence,
            )
        if near:
            self._logInfo(
                f"货位 {position.position} 互换组候选冲突，低置信不猜："
                f"tools={[entry[0].toolId for entry in near]}"
            )
            return self._detection(
                position, "",
                ClassifyResult(ALERT_LOW_CONFIDENCE, CONFIDENCE_MIN),
                rawCodes, item.colorCodes, box, evidence,
            )
        result = classifyRingCode(
            rawCodes, item.colorCodes, DEFAULT_EMPTY_COLOR_ID,
            self._confidenceMin,
        )
        ## 互换组未命中组内任何候选时，不允许返回组外工具号。
        toolId: str = ""
        if item.colorCodes != geometryCodes:
            self._logInfo(
                f"货位 {position.position} 色号双源不一致：geometry={geometryCodes} "
                f"mapping={item.colorCodes}，互换组按组内候选判定"
            )
        return self._detection(
            position, toolId, result, rawCodes, item.colorCodes, box, evidence,
        )

    ## @brief 计算实际色码与期望色码不一致的环数；None按不一致计
    def _ringCodeDiff(self, actual: RingRead,
                      expected: tuple[int, ...]) -> int:
        return sum(
            1 for index in range(RING_CODE_LENGTH)
            if expected[index] != WILDCARD_CODE
            and (index >= len(actual) or actual[index] != expected[index])
        )

    ## @brief 对指定货位指定环应用HSV颜色例外；只改环色码，不直接改tool_id
    #  @param frame 帧上下文
    #  @param position 货位几何
    #  @param rings 已按index排序的色环几何
    #  @param ringCodes 原始色环码
    #  @param toolId 当前候选工具号
    #  @param groupMode 是否互换组模式
    #  @param hsvCache 本次识别共享的每环HSV中值缓存
    #  @param expectedCodes 期望色；255位跳过例外
    #  @return 应用例外后的色环码
    def _applyColorExceptions(self, frame: FrameContext,
                              position: PositionGeometry,
                              rings: tuple[RingSpec, ...] | list[RingSpec],
                              ringCodes: RingRead,
                              toolId: str = "",
                              groupMode: bool = False,
                              hsvCache: dict[int, tuple[int, int, int] | None]
                              | None = None,
                              expectedCodes: tuple[int, ...] | None = None) -> RingRead:
        rulesByPosition = self._colorExceptions.get(position.position, ())
        if not rulesByPosition:
            return ringCodes
        result = list(ringCodes)
        cache: dict[int, tuple[int, int, int] | None] = (
            {} if hsvCache is None else hsvCache
        )
        for codeIndex, (ring, originalCode) in enumerate(zip(rings, result)):
            if (
                expectedCodes is not None
                and codeIndex < len(expectedCodes)
                and expectedCodes[codeIndex] == WILDCARD_CODE
            ):
                continue
            if groupMode:
                rules = self._colorExceptionsByToolRing.get(
                    (position.position, toolId, ring.index),
                )
                if rules is None:
                    rules = tuple(
                        rule for rule in rulesByPosition
                        if rule.toolId == toolId and rule.ringIndex == ring.index
                    )
            else:
                rules = self._colorExceptionsByRing.get(
                    (position.position, ring.index),
                )
                if rules is None:
                    rules = tuple(
                        rule for rule in rulesByPosition
                        if rule.ringIndex == ring.index
                    )
            for rule in rules:
                if not groupMode and rule.toolId and rule.toolId != toolId:
                    continue
                if rule.colorCode == originalCode:
                    continue
                if ring.index not in cache:
                    cache[ring.index] = self._medianHsvAtRing(frame, ring)
                hsv = cache[ring.index]
                if hsv is None or not rule.matches(hsv):
                    continue
                result[codeIndex] = rule.colorCode
                self._logInfo(
                    f"货位 {position.position} 颜色例外命中 "
                    f"环{rule.ringIndex}:原={self._colorLabel(originalCode)}"
                    f"/固定={self._colorLabel(rule.colorCode)}"
                    f"/HSV={hsv}/规则={rule.text()}"
                )
                break
        return tuple(result[:RING_CODE_LENGTH])

    ## @brief 采样单货位的五个色环；按 index 1~5 顺序
    #  @param palette 调色板
    #  @param frame 帧上下文
    #  @param rings 色环几何
    #  @param collectEvidence 是否收集采样证据；仅重点货位为真
    #  @return (五个色号读数, 采样证据)
    def _sampleRings(self, palette: ColorPalette, frame: FrameContext,
                     rings: tuple[RingSpec, ...] | list[RingSpec],
                     collectEvidence: bool = False
                     ) -> tuple[RingRead, RingSampleEvidence]:
        codes: list[int | None] = []
        evidence: list[tuple[int, tuple[RingColorSample, ...]]] = []
        for ring in rings:
            if ring.colorIndex == WILDCARD_CODE:
                codes.append(WILDCARD_CODE)
                if collectEvidence:
                    evidence.append((ring.index, ()))
                continue
            code, samples = self._sampleOneRing(
                palette, frame, ring, collectEvidence,
            )
            codes.append(code)
            if collectEvidence:
                evidence.append((ring.index, samples))
        while len(codes) < RING_CODE_LENGTH:
            codes.append(DEFAULT_EMPTY_COLOR_ID)
        return tuple(codes[:RING_CODE_LENGTH]), tuple(evidence)

    ## @brief 单个色环的共享口径采样：内圈圆盘等权投票，首次不可信时按兜底半径重采
    #  @param palette 调色板
    #  @param frame 帧上下文
    #  @param ring 色环几何（单路原图坐标）
    #  @param collectEvidence 是否返回采样证据
    #  @return (票选色号, 采样证据)；票选色号语义保持不变
    def _sampleOneRing(self, palette: ColorPalette, frame: FrameContext,
                       ring: RingSpec,
                       collectEvidence: bool = False
                       ) -> tuple[int | None, tuple[RingColorSample, ...]]:
        cx = self._finiteNumber(ring.cx * frame.scaleX, "缩放圆心 x")
        cy = self._finiteNumber(ring.cy * frame.scaleY, "缩放圆心 y")
        minScale = min(frame.scaleX, frame.scaleY)
        baseRadius = self._finiteNumber(
            self._sampleRadius * minScale, "缩放基准采样半径",
        )
        if self._minSharpness > 0:
            ## 只在内圈外接矩形上算清晰度：圆外四角是底色，计入会抬高方差导致失焦漏检。
            ## 失焦时该环归一为空位色：部分环失焦判低置信，全部环失焦判未检出，均不硬判错色。
            coreRadius = baseRadius * self._ringCoreRatio
            coreLeft = max(0, math.floor(cx - coreRadius))
            coreTop = max(0, math.floor(cy - coreRadius))
            coreRight = min(frame.imageWidth - PIXEL_STEP, math.ceil(cx + coreRadius))
            coreBottom = min(frame.imageHeight - PIXEL_STEP, math.ceil(cy + coreRadius))
            if coreLeft <= coreRight and coreTop <= coreBottom:
                coreV = frame.hsv[
                    coreTop:coreBottom + PIXEL_STEP,
                    coreLeft:coreRight + PIXEL_STEP,
                    VALUE_INDEX,
                ]
                if int(coreV.size) > 0:
                    gray = frame.numpy.array(coreV, dtype=frame.numpy.float64)
                    cv2, _numpy = self._loadImageLibraries()
                    sharpness = float(cv2.Laplacian(gray, cv2.CV_64F).var())
                    if not math.isfinite(sharpness) or sharpness < self._minSharpness:
                        lowSharp = RingColorSample(
                            DEFAULT_EMPTY_COLOR_ID, 0.0, 0.0, 0, 0, "low_sharpness",
                        )
                        return DEFAULT_EMPTY_COLOR_ID, (lowSharp,) if collectEvidence else ()
        first = sampleRingColor(
            frame.hsv, cx, cy, baseRadius, palette.colors,
            self._ringCoreRatio, self._confidenceMin, self._validRatioMin,
            self._matchPolicy,
        )
        if first.code is not None:
            return first.code, (first,) if collectEvidence else ()
        fallbackRadius = self._finiteNumber(
            self._fallbackRadius * minScale, "缩放兜底采样半径",
        )
        second = sampleRingColor(
            frame.hsv, cx, cy, fallbackRadius, palette.colors,
            self._ringCoreRatio, self._confidenceMin, self._validRatioMin,
            self._matchPolicy,
        )
        third = sampleRectColor(
            frame.hsv, cx, cy, palette.colors,
            self._confidenceMin, self._validRatioMin,
            self._matchPolicy,
        )
        evidence = (first, second, third) if collectEvidence else ()
        if first.total == 0 and second.total == 0 and third.total == 0:
            return None, evidence
        if third.code is not None:
            return third.code, evidence
        return (
            second.code if second.code is not None else DEFAULT_EMPTY_COLOR_ID,
            evidence,
        )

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
