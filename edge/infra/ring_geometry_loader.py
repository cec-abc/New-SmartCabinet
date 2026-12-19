"""环几何装载：把 XML 环布局表读成强类型相机/货位/色环几何，配置问题一律当场判错、阻断启动。"""
from __future__ import annotations

import math
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path

from edge.exceptions import EdgeError, ErrorCode
from edge.infra.color_code_constants import WILDCARD_CODE

## @file edge/infra/ring_geometry_loader.py
## @brief 环几何装载：XML 读成冻结相机/货位/色环几何，单路原图像素坐标，配置类问题一律当场判错
## @author 袁燕

## @brief 支持的环布局版本号
SUPPORTED_VERSION: str = "1.0"
## @brief 货位号格式：层号-位置号，去 A- 前缀
POSITION_PATTERN: re.Pattern[str] = re.compile(r"^\d{2}-\d{2}$")
## @brief 基准尺寸下界
MIN_REFERENCE_SIZE: int = 1
## @brief 基准尺寸上界
MAX_REFERENCE_SIZE: int = 8192
## @brief 坐标下界
MIN_COORDINATE: int = 0
## @brief 坐标上界
MAX_COORDINATE: int = 8192
## @brief 工作线程编号下界
MIN_WORKER_ID: int = 1
## @brief 工作线程编号上界
MAX_WORKER_ID: int = 64
## @brief 相机索引下界
MIN_CAMERA_INDEX: int = 1
## @brief 相机索引上界
MAX_CAMERA_INDEX: int = 64
## @brief 每个货位的色环数量
RING_COUNT: int = 5
## @brief 色环序号下界
MIN_RING_INDEX: int = 1
## @brief 色环序号上界
MAX_RING_INDEX: int = 5
## @brief 圆心 / 半径数值下界（含 0，允许同心环）
MIN_RING_VALUE: float = 0.0
## @brief 色环期望色号下界（0~5 六色，10 为保留空位色不上环）
MIN_COLOR_INDEX: int = 0
## @brief 色环期望色号上界：只用0~5六色编码
MAX_COLOR_INDEX: int = 5
## @brief 色环期望色号 XML 属性名
COLOR_INDEX_ATTR: str = "color_Index"
## @brief 货位标定状态 XML 属性名
IS_CALIBRATION_ATTR: str = "isCalibration"


## @brief 单个色环：序号、圆心、半径与期望色号（单路原图像素）
@dataclass(frozen=True)
class RingSpec:
    ## @brief 色环序号（1~5）
    index: int
    ## @brief 圆心横坐标
    cx: float
    ## @brief 圆心纵坐标
    cy: float
    ## @brief 环半径
    radius: float
    ## @brief 该环期望色号（0~9），与调色板 color id 对应
    colorIndex: int


## @brief 单个货位几何：ROI 四角点与 5 个色环
@dataclass(frozen=True)
class PositionGeometry:
    ## @brief 货位号（层号-位置号，如 01-01）
    position: str
    ## @brief ROI 左上角横坐标
    roiX1: int
    ## @brief ROI 左上角纵坐标
    roiY1: int
    ## @brief ROI 右下角横坐标
    roiX2: int
    ## @brief ROI 右下角纵坐标
    roiY2: int
    ## @brief 该货位的色环（按序号 1~5）
    rings: tuple[RingSpec, ...]
    ## @brief 该货位是否完成标定，骨架态为 False；老配置无此属性视作已标定
    isCalibration: bool = True


## @brief 单路相机几何：线程编号、相机索引与该相机下所有货位
@dataclass(frozen=True)
class CameraGeometry:
    ## @brief 采集线程编号
    workerId: int
    ## @brief 相机索引
    cameraIndex: int
    ## @brief 货位几何列表
    positions: tuple[PositionGeometry, ...]


## @brief 环布局总表：基准画布尺寸与相机列表
@dataclass(frozen=True)
class RingGeometry:
    ## @brief 基准画布宽度（单路原图）
    referenceWidth: int
    ## @brief 基准画布高度（单路原图）
    referenceHeight: int
    ## @brief 相机几何列表
    cameras: tuple[CameraGeometry, ...]

    ## @brief 按采集线程编号取相机几何
    #  @param workerId 采集线程编号
    #  @return 命中的相机几何，未命中为 None
    def byWorker(self, workerId: int) -> CameraGeometry | None:
        for camera in self.cameras:
            if camera.workerId == workerId:
                return camera
        return None


## @brief 校验数值有限且落在闭区间：先判有限再比上下界（D-19）
#  @param value 待校验数值
#  @param low 下界（含）
#  @param high 上界（含）
#  @param label 数值名称，用于报错定位
#  @return 校验后的浮点数
#  @raises EdgeError 非有限 / 越界时抛出，code=CONFIG
def requireFloat(value: float, low: float, high: float, label: str) -> float:
    if not math.isfinite(value):
        raise EdgeError(ErrorCode.CONFIG, f"环几何数值非有限: {label}={value}")
    if value < low or value > high:
        raise EdgeError(ErrorCode.CONFIG, f"环几何数值越界: {label}={value}")
    return value


## @brief 从 XML 属性读取整数；先转 float 判有限（D-19），再确认整数与范围
#  @param element 所属 XML 元素
#  @param name 属性名
#  @param low 下界（含）
#  @param high 上界（含）
#  @param context 报错定位上下文
#  @return 读取到的整数
#  @raises EdgeError 属性缺失 / 非法 / 越界时抛出，code=CONFIG
def parseAttrInt(element: ET.Element, name: str, low: int, high: int,
                 context: str) -> int:
    text = element.get(name, "").strip()
    if not text:
        raise EdgeError(ErrorCode.CONFIG, f"环几何缺少属性 {name}: {context}")
    try:
        value = float(text)
    except ValueError as error:
        raise EdgeError(
            ErrorCode.CONFIG, f"环几何属性非法 {name}={text}: {context}",
        ) from error
    checked = requireFloat(value, low, high, f"{context}.{name}")
    if float(int(checked)) != checked:
        raise EdgeError(
            ErrorCode.CONFIG, f"环几何属性非整数 {name}={text}: {context}",
        )
    return int(checked)


## @brief 从 XML 属性读取浮点；先判有限再比上下界（D-19）
#  @param element 所属 XML 元素
#  @param name 属性名
#  @param low 下界（含）
#  @param context 报错定位上下文
#  @return 读取到的浮点数
#  @raises EdgeError 属性缺失 / 非法 / 非有限 / 越界时抛出，code=CONFIG
def parseAttrFloat(element: ET.Element, name: str, low: float,
                   context: str) -> float:
    text = element.get(name, "").strip()
    if not text:
        raise EdgeError(ErrorCode.CONFIG, f"环几何缺少属性 {name}: {context}")
    try:
        value = float(text)
    except ValueError as error:
        raise EdgeError(
            ErrorCode.CONFIG, f"环几何属性非法 {name}={text}: {context}",
        ) from error
    return requireFloat(value, low, MAX_COORDINATE, f"{context}.{name}")


## @brief 从 XML 属性读取布尔；属性缺失返回默认值，1/true 为真，0/false 为假，其余判配置错误
#  @param element 所属 XML 元素
#  @param name 属性名
#  @param default 属性缺失时的默认布尔值
#  @param context 报错定位上下文
#  @return 读取到的布尔值
#  @raises EdgeError 属性非法时抛出，code=CONFIG
def parseAttrBool(element: ET.Element, name: str, default: bool,
                  context: str) -> bool:
    text = element.get(name)
    if text is None:
        return default
    value = text.strip()
    if value in ("1", "true", "True"):
        return True
    if value in ("0", "false", "False"):
        return False
    raise EdgeError(
        ErrorCode.CONFIG, f"环几何布尔属性非法 {name}={value}: {context}",
    )


## @brief 环几何装载器：只读 XML，任何配置问题当场抛业务异常
class RingGeometryLoader:
    ## @brief 装载环布局；文件缺失、版本不符、货位号非法、色环数量 / 序号不符均判配置错误
    #  @param xmlPath 环布局 XML 文件路径
    #  @return 冻结环布局总表
    #  @raises EdgeError 配置不可用时抛出，code=CONFIG
    def load(self, xmlPath: str) -> RingGeometry:
        return self.loadRoot(self.readRoot(xmlPath), xmlPath)

    ## @brief 从内存根节点装载环布局；版本不符、货位号非法、色环数量 / 序号不符均判配置错误
    #  @param root 环布局 XML 根节点
    #  @param context 报错定位上下文，加载文件时为文件路径
    #  @return 冻结环布局总表
    #  @raises EdgeError 配置不可用时抛出，code=CONFIG
    def loadRoot(self, root: ET.Element, context: str = "环布局根节点") -> RingGeometry:
        version = self.requireAttr(root, "version", context)
        if version != SUPPORTED_VERSION:
            raise EdgeError(ErrorCode.CONFIG, f"环布局版本不支持: {version}")
        refWidth = parseAttrInt(
            root, "referenceWidth", MIN_REFERENCE_SIZE, MAX_REFERENCE_SIZE, context,
        )
        refHeight = parseAttrInt(
            root, "referenceHeight", MIN_REFERENCE_SIZE, MAX_REFERENCE_SIZE, context,
        )
        cameras: list[CameraGeometry] = []
        for cameraElement in root.findall("camera"):
            cameras.append(self.buildCamera(cameraElement, refWidth, refHeight))
        if not cameras:
            raise EdgeError(ErrorCode.CONFIG, "环布局没有相机配置")
        return RingGeometry(refWidth, refHeight, tuple(cameras))

    ## @brief 读取并解析 XML 根节点
    #  @param xmlPath 环布局 XML 文件路径
    #  @return 根节点
    #  @raises EdgeError 文件缺失 / 解析失败时抛出，code=CONFIG
    def readRoot(self, xmlPath: str) -> ET.Element:
        path = Path(xmlPath)
        if not path.is_file():
            raise EdgeError(ErrorCode.CONFIG, f"环布局文件不存在: {xmlPath}")
        try:
            tree = ET.parse(str(path))
        except (ET.ParseError, OSError, UnicodeError) as error:
            raise EdgeError(ErrorCode.CONFIG, f"环布局解析失败: {error}") from error
        return tree.getroot()

    ## @brief 读取必填属性文本
    #  @param element XML 元素
    #  @param name 属性名
    #  @param context 报错定位上下文
    #  @return 非空属性文本
    #  @raises EdgeError 属性缺失时抛出，code=CONFIG
    def requireAttr(self, element: ET.Element, name: str, context: str) -> str:
        text = element.get(name, "").strip()
        if not text:
            raise EdgeError(ErrorCode.CONFIG, f"环布局缺少属性 {name}: {context}")
        return text

    ## @brief 把 camera 元素读成相机几何；编号越界 / 无货位均判配置错误
    #  @param element camera 元素
    #  @param refWidth 基准画布宽度
    #  @param refHeight 基准画布高度
    #  @return 冻结相机几何
    #  @raises EdgeError 相机内容非法时抛出，code=CONFIG
    def buildCamera(self, element: ET.Element, refWidth: int,
                    refHeight: int) -> CameraGeometry:
        workerId = parseAttrInt(
            element, "workerId", MIN_WORKER_ID, MAX_WORKER_ID, "camera",
        )
        cameraIndex = parseAttrInt(
            element, "cameraIndex", MIN_CAMERA_INDEX, MAX_CAMERA_INDEX, "camera",
        )
        positions: list[PositionGeometry] = []
        for positionElement in element.findall("position"):
            positions.append(
                self.buildPosition(positionElement, refWidth, refHeight),
            )
        if not positions:
            raise EdgeError(
                ErrorCode.CONFIG, f"相机 workerId={workerId} 没有货位配置",
            )
        return CameraGeometry(workerId, cameraIndex, tuple(positions))

    ## @brief 把 position 元素读成货位几何；货位号格式 / ROI / 色环非法均判配置错误
    #  @param element position 元素
    #  @param refWidth 基准画布宽度
    #  @param refHeight 基准画布高度
    #  @return 冻结货位几何
    #  @raises EdgeError 货位内容非法时抛出，code=CONFIG
    def buildPosition(self, element: ET.Element, refWidth: int,
                      refHeight: int) -> PositionGeometry:
        position = element.get("id", "").strip()
        if not POSITION_PATTERN.fullmatch(position):
            raise EdgeError(ErrorCode.CONFIG, f"环布局货位号格式非法: {position}")
        roi = element.find("roi")
        if roi is None:
            raise EdgeError(ErrorCode.CONFIG, f"环布局货位 {position} 缺少 roi")
        x1 = parseAttrInt(roi, "x1", MIN_COORDINATE, refWidth, position)
        y1 = parseAttrInt(roi, "y1", MIN_COORDINATE, refHeight, position)
        x2 = parseAttrInt(roi, "x2", MIN_COORDINATE, refWidth, position)
        y2 = parseAttrInt(roi, "y2", MIN_COORDINATE, refHeight, position)
        if x1 >= x2 or y1 >= y2:
            raise EdgeError(
                ErrorCode.CONFIG,
                f"环布局货位 {position} ROI 非法: ({x1},{y1})-({x2},{y2})",
            )
        ringsElement = element.find("rings")
        if ringsElement is None:
            raise EdgeError(ErrorCode.CONFIG, f"环布局货位 {position} 缺少 rings")
        rings = self.buildRings(ringsElement, position)
        isCalibration = parseAttrBool(
            element, IS_CALIBRATION_ATTR, True, position,
        )
        return PositionGeometry(
            position, x1, y1, x2, y2, rings, isCalibration,
        )

    ## @brief 把 rings 元素读成 5 个色环；数量不足 / 序号非 1~5 唯一均判配置错误
    #  @param element rings 元素
    #  @param position 货位号，用于报错定位
    #  @return 冻结色环列表（按序号升序）
    #  @raises EdgeError 色环内容非法时抛出，code=CONFIG
    def buildRings(self, element: ET.Element, position: str) -> tuple[RingSpec, ...]:
        rings: list[RingSpec] = []
        for ringElement in element.findall("ring"):
            rings.append(self.buildRing(ringElement, position))
        indices = [ring.index for ring in rings]
        expected = set(range(MIN_RING_INDEX, MAX_RING_INDEX + 1))
        if len(rings) != RING_COUNT or set(indices) != expected:
            raise EdgeError(
                ErrorCode.CONFIG,
                f"环布局货位 {position} 色环必须恰 5 个且序号 1~5 唯一: {indices}",
            )
        return tuple(sorted(rings, key=lambda ring: ring.index))

    ## @brief 把 ring 元素读成单个色环；序号 / 圆心半径 / 期望色号非法均判配置错误
    #  @param element ring 元素
    #  @param position 货位号，用于报错定位
    #  @return 冻结色环
    #  @raises EdgeError 色环内容非法时抛出，code=CONFIG
    def buildRing(self, element: ET.Element, position: str) -> RingSpec:
        index = parseAttrInt(
            element, "index", MIN_RING_INDEX, MAX_RING_INDEX, position,
        )
        context = f"{position}.ring{index}"
        cx = parseAttrFloat(element, "cx", MIN_RING_VALUE, context)
        cy = parseAttrFloat(element, "cy", MIN_RING_VALUE, context)
        radius = parseAttrFloat(element, "radius", MIN_RING_VALUE, context)
        colorIndex = parseAttrInt(
            element, COLOR_INDEX_ATTR, MIN_COLOR_INDEX, WILDCARD_CODE, context,
        )
        if colorIndex != WILDCARD_CODE and colorIndex > MAX_COLOR_INDEX:
            raise EdgeError(
                ErrorCode.CONFIG,
                f"geometry色号越界: {colorIndex} ({context})",
            )
        return RingSpec(
            index=index, cx=cx, cy=cy, radius=radius, colorIndex=colorIndex,
        )
