"""色带ROI定位装载器：读取color_band_roi.xml，提供按worker的货位ROI查询。

本模块只依赖标准库，供生产ROI色带引擎使用，不依赖老五点圆心几何。
"""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field

from edge.exceptions import EdgeError, ErrorCode

## @file edge/modules/recognition/color_band_roi_loader.py
## @brief 色带ROI定位装载器；按workerId索引货位ROI，供生产色带识别引擎使用
## @author 袁燕

## @brief 色带ROI定位文件名
COLOR_BAND_ROI_FILE_NAME: str = "color_band_roi.xml"
## @brief 根节点名
ROOT_TAG: str = "colorBandRoiLayout"
## @brief 货位号格式（层号-位置号）
POSITION_PATTERN: str = r"^\d{2}-\d{2}$"
## @brief 最小 workerId
MIN_WORKER_ID: int = 1
## @brief 最大 workerId
MAX_WORKER_ID: int = 64
## @brief 最小坐标
MIN_COORDINATE: int = 0
## @brief 坐标上限（防止脏配置导致超大内存分配）
MAX_COORDINATE: int = 20000
## @brief 最小 ROI 边长
MIN_ROI_SIZE: int = 1


@dataclass(frozen=True)
class BandRoi:
    """单个货位的色带ROI四角点（参考分辨率坐标）与映射信息。"""
    position: str
    x1: int
    y1: int
    x2: int
    y2: int
    isCalibration: bool = True
    ## 映射信息：toolId/色号/互换组，随定位表一并承载（mapping.xml已融入）
    toolId: str = ""
    colorCodes: tuple[int, ...] = ()
    group: str = ""


@dataclass(frozen=True)
class CameraBandRois:
    """单路相机的色带ROI集合；layer 为该相机负责的层号(1~5)。"""
    workerId: int
    positions: tuple[BandRoi, ...]
    layer: int = 0


@dataclass(frozen=True)
class BandRoiLayout:
    """整份色带ROI定位：参考分辨率与按worker的相机集合。"""
    referenceWidth: int
    referenceHeight: int
    cameras: tuple[CameraBandRois, ...]
    _byWorker: dict[int, CameraBandRois] = field(
        init=False, repr=False, compare=False, default_factory=dict,
    )

    def __post_init__(self) -> None:
        object.__setattr__(
            self, "_byWorker",
            {camera.workerId: camera for camera in self.cameras},
        )

    def byWorker(self, workerId: int) -> CameraBandRois | None:
        """按workerId取该路相机配置；未命中返回None。"""
        return self._byWorker.get(workerId)


## @brief 解析必填整数属性，越界抛CONFIG
def _parseIntAttr(element: ET.Element, name: str, low: int,
                  high: int, context: str) -> int:
    text = element.get(name, "").strip()
    if not text:
        raise EdgeError(ErrorCode.CONFIG, f"色带ROI缺少属性 {name}: {context}")
    try:
        value = int(text)
    except ValueError as error:
        raise EdgeError(
            ErrorCode.CONFIG, f"色带ROI属性 {name} 非整数: {context}",
        ) from error
    if not low <= value <= high:
        raise EdgeError(
            ErrorCode.CONFIG,
            f"色带ROI属性 {name} 超出范围[{low},{high}]: {context}",
        )
    return value


## @brief 解析布尔属性（空值回退默认，识别1/true/yes与0/false/no）
def _parseBoolAttr(element: ET.Element, name: str, default: bool) -> bool:
    text = element.get(name, "").strip().lower()
    if text in ("1", "true", "yes"):
        return True
    if text in ("0", "false", "no"):
        return False
    return default


## @brief 解析货位的映射属性（toolId/色号/互换组）；缺省返回空值
def _parseMappingAttrs(element: ET.Element, position: str) -> tuple[str, tuple[int, ...], str]:
    toolId = element.get("toolId", "").strip()
    colorText = element.get("colorCodes", "").strip()
    codes: tuple[int, ...] = ()
    if colorText:
        parts = [part.strip() for part in colorText.split(",")]
        try:
            codes = tuple(int(part) for part in parts)
        except ValueError as error:
            raise EdgeError(
                ErrorCode.CONFIG, f"色带ROI货位 {position} 色号非法: {colorText}",
            ) from error
    group = element.get("group", "").strip()
    return toolId, codes, group


## @brief 解析单个货位ROI；骨架货位(isCalibration=0且无roi节点)仅保留归属、坐标置0
def _buildBandRoi(element: ET.Element) -> BandRoi:
    position = element.get("id", "").strip()
    if not re.fullmatch(POSITION_PATTERN, position):
        raise EdgeError(ErrorCode.CONFIG, f"色带ROI货位号格式非法: {position}")
    isCalibration = _parseBoolAttr(element, "isCalibration", True)
    toolId, codes, group = _parseMappingAttrs(element, position)
    roiNode = element.find("roi")
    if roiNode is None:
        ## 未标定骨架货位：只承载"货位→相机"归属与映射，不参与识别
        if not isCalibration:
            return BandRoi(position, 0, 0, 0, 0, False, toolId, codes, group)
        raise EdgeError(ErrorCode.CONFIG, f"色带ROI货位 {position} 缺少 roi")
    x1 = _parseIntAttr(roiNode, "x1", MIN_COORDINATE, MAX_COORDINATE, position)
    y1 = _parseIntAttr(roiNode, "y1", MIN_COORDINATE, MAX_COORDINATE, position)
    x2 = _parseIntAttr(roiNode, "x2", MIN_COORDINATE, MAX_COORDINATE, position)
    y2 = _parseIntAttr(roiNode, "y2", MIN_COORDINATE, MAX_COORDINATE, position)
    if x2 - x1 < MIN_ROI_SIZE or y2 - y1 < MIN_ROI_SIZE:
        raise EdgeError(
            ErrorCode.CONFIG,
            f"色带ROI货位 {position} 尺寸非法: ({x1},{y1})-({x2},{y2})",
        )
    return BandRoi(position, x1, y1, x2, y2, isCalibration, toolId, codes, group)


## @brief 解析单路相机（含层号 layer 属性）
def _buildCamera(element: ET.Element) -> CameraBandRois:
    workerId = _parseIntAttr(
        element, "workerId", MIN_WORKER_ID, MAX_WORKER_ID, "camera",
    )
    layerText = element.get("layer", "").strip()
    layer = int(layerText) if layerText.isdigit() else 0
    positions = tuple(
        _buildBandRoi(node) for node in element.findall("position")
    )
    if not positions:
        raise EdgeError(
            ErrorCode.CONFIG, f"色带ROI相机 workerId={workerId} 没有货位",
        )
    return CameraBandRois(workerId, positions, layer)


## @brief 色带ROI定位装载器
class BandRoiLoader:
    """只读装载color_band_roi.xml；文件缺失、格式或范围非法均抛CONFIG。"""

    def load(self, xmlPath: str) -> BandRoiLayout:
        """从路径装载色带ROI定位。"""
        try:
            root = ET.parse(xmlPath).getroot()
        except (OSError, ET.ParseError) as error:
            raise EdgeError(
                ErrorCode.CONFIG, f"色带ROI定位读取失败: {error}",
            ) from error
        return self.loadRoot(root, xmlPath)

    def loadRoot(self, root: ET.Element,
                 context: str = "色带ROI根节点") -> BandRoiLayout:
        """从内存根节点装载色带ROI定位。"""
        if root.tag != ROOT_TAG:
            raise EdgeError(
                ErrorCode.CONFIG, f"色带ROI根节点非法: {root.tag} ({context})",
            )
        refWidth = _parseIntAttr(
            root, "referenceWidth", MIN_ROI_SIZE, MAX_COORDINATE, context,
        )
        refHeight = _parseIntAttr(
            root, "referenceHeight", MIN_ROI_SIZE, MAX_COORDINATE, context,
        )
        cameraNodes = root.findall("camera")
        if not cameraNodes:
            raise EdgeError(ErrorCode.CONFIG, f"色带ROI无相机配置: {context}")
        cameras = tuple(_buildCamera(node) for node in cameraNodes)
        workerIds = [camera.workerId for camera in cameras]
        if len(set(workerIds)) != len(workerIds):
            raise EdgeError(ErrorCode.CONFIG, "色带ROI存在重复workerId")
        return BandRoiLayout(refWidth, refHeight, cameras)
