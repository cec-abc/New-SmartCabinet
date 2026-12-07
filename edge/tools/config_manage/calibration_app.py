"""色环识别改造 e3 阶段标定软件：只读配置、实时取帧、框选 ROI、采样 HSV、自检并导出两张 XML。"""
from __future__ import annotations

import configparser
import os
import re
import tempfile
import tkinter as tk
import tkinter.messagebox as messagebox
import tkinter.ttk as ttk
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import cv2  # type: ignore
import numpy as np
from PIL import Image, ImageTk  # type: ignore

from edge.exceptions import EdgeError, ErrorCode
from edge.infra.color_palette_loader import ColorPaletteLoader
from edge.infra.ring_geometry_loader import RingGeometryLoader

## @file edge/tools/config_manage/calibration_app.py
## @brief 色环识别改造 e3 阶段标定软件：ROI/色环圆心标定、颜色表维护、导出自检
## @author 袁燕

## @brief 本模块所在目录
MODULE_DIR: Path = Path(__file__).resolve().parent
## @brief edge 包目录相对本模块目录的父级下标
EDGE_PACKAGE_PARENT_INDEX: int = 1
## @brief edge 包目录
EDGE_PACKAGE_DIR: Path = MODULE_DIR.parents[EDGE_PACKAGE_PARENT_INDEX]
## @brief 生产配置目录（本软件只读 config.ini，运行时导出 XML 到此处）
OUTPUT_DIR: Path = EDGE_PACKAGE_DIR / "config"
## @brief 默认只读配置路径
DEFAULT_CONFIG_PATH: Path = OUTPUT_DIR / "config.ini"
## @brief 几何标定产物路径
GEOMETRY_PATH: Path = OUTPUT_DIR / "geometry.xml"
## @brief 颜色表产物路径
COLOR_PALETTE_PATH: Path = OUTPUT_DIR / "color_palette.xml"

## @brief 配置节名：相机参数
USB_SECTION: str = "usb"
## @brief 配置键：相机设备索引列表
CAMERA_INDICES_KEY: str = "camera_indices"
## @brief 配置键：采集宽度
FRAME_WIDTH_KEY: str = "frame_width"
## @brief 配置键：采集高度
FRAME_HEIGHT_KEY: str = "frame_height"
## @brief 配置文件编码
CONFIG_ENCODING: str = "UTF-8"

## @brief 物理相机路号下限（界面选择 1~8）
CAMERA_MIN: int = 1
## @brief 物理相机路号上限（界面选择 1~8）
CAMERA_MAX: int = 8
## @brief 默认相机路号列表
DEFAULT_CAMERA_INDICES: tuple[int, ...] = tuple(range(CAMERA_MIN, CAMERA_MAX + 1))
## @brief 下拉框默认选中项下标
DEFAULT_CAMERA_SELECTION_INDEX: int = 0
## @brief 每货位色环圆心个数
RING_COUNT: int = 5
## @brief 色环编号下限
RING_INDEX_MIN: int = 1
## @brief 预期色环编号集合
EXPECTED_RING_INDICES: tuple[int, ...] = tuple(range(RING_INDEX_MIN, RING_COUNT + 1))
## @brief 色环圆心默认半径
RING_RADIUS_DEFAULT: int = 6
## @brief HSV 中值采样邻域半径
RING_SAMPLE_RADIUS: int = 3
## @brief 相邻圆心最小间距（按横纵方向判定）
MIN_RING_DISTANCE: int = RING_RADIUS_DEFAULT * 2
## @brief 有效 ROI 的最小边长
MIN_ROI_SIZE: int = 10

## @brief 颜色码下限
COLOR_CODE_MIN: int = 0
## @brief 颜色码上限（10 号之前可用于标定）
COLOR_CODE_MAX: int = 9
## @brief 保留颜色码
RESERVED_COLOR_CODE: int = 10
## @brief 颜色码条目总数（0~9 + 10）
COLOR_CODE_COUNT: int = RESERVED_COLOR_CODE + 1
## @brief 0~9 号色的导出名称（界面不采集名称，按色号给默认中文名）
COLOR_NAMES: tuple[str, ...] = (
    "红色", "橙色", "黄色", "绿色", "青色", "蓝色", "紫色", "黑色", "白色", "灰色",
)
## @brief 10 号保留空位色的导出名称
RESERVED_COLOR_NAME: str = "空位色"
## @brief 0~9 号色的打印用 RGB（与默认名称对应，仅供打印参考）
COLOR_PRINT_RGB: tuple[tuple[int, int, int], ...] = (
    (255, 0, 0), (255, 165, 0), (255, 255, 0), (0, 255, 0), (0, 255, 255),
    (0, 0, 255), (128, 0, 128), (0, 0, 0), (255, 255, 255), (128, 128, 128),
)
## @brief 10 号保留空位色的打印用 RGB
RESERVED_PRINT_RGB: tuple[int, int, int] = (255, 255, 255)

## @brief OpenCV H 通道上限
HSV_H_MAX: int = 179
## @brief OpenCV S/V 通道上限
HSV_SV_MAX: int = 255
## @brief 数值下限
NUMERIC_MIN: int = 0
## @brief H 通道采样容差
H_TOLERANCE: int = 10
## @brief S 通道采样容差
S_TOLERANCE: int = 40
## @brief V 通道采样容差
V_TOLERANCE: int = 40

## @brief 货位号去前缀标记（D-21：色环 XML 去 A-）
POSITION_PREFIX: str = "A-"
## @brief 位置格式：层-货位，两位数字
POSITION_PATTERN: re.Pattern[str] = re.compile(r"^\d{2}-\d{2}$")
## @brief 位置输入框默认值
DEFAULT_POSITION: str = "01-01"

## @brief Windows 取帧后端名
BACKEND_WINDOWS: str = "CAP_DSHOW"
## @brief Linux 取帧后端名
BACKEND_LINUX: str = "CAP_V4L2"
## @brief 后端不可用时的兜底值
BACKEND_FALLBACK: int = 0

## @brief 交互模式：框选 ROI
MODE_ROI: str = "roi"
## @brief 交互模式：点选色环圆心
MODE_RING: str = "ring"
## @brief 模式提示文案：框选 ROI
MODE_LABEL_ROI: str = "当前模式：框选 ROI（左键按下-拖动-松开）"
## @brief 模式提示文案：点选色环圆心
MODE_LABEL_RING: str = "当前模式：点选色环圆心（左键点选 1~5）"

## @brief 主画面最大显示宽
MAX_DISPLAY_WIDTH: int = 960
## @brief 主画面最大显示高
MAX_DISPLAY_HEIGHT: int = 720
## @brief 掩码预览宽
MASK_DISPLAY_WIDTH: int = 240
## @brief 掩码预览高
MASK_DISPLAY_HEIGHT: int = 180
## @brief 画面刷新周期（毫秒）
FRAME_LOOP_MS: int = 33
## @brief 窗口宽
WINDOW_WIDTH: int = 1280
## @brief 窗口高
WINDOW_HEIGHT: int = 840
## @brief 布局间距
PADDING: int = 8
## @brief 输入框宽度
ENTRY_WIDTH: int = 10
## @brief 下拉框宽度
COMBO_WIDTH: int = 8
## @brief 状态栏换行宽度
STATUS_WRAP_LENGTH: int = 900
## @brief ROI 框线宽
OVERLAY_LINE_WIDTH: int = 2
## @brief 圆心编号文字相对圆的偏移
OVERLAY_TEXT_OFFSET: int = 12
## @brief 缩略后圆心最小显示半径
MIN_DISPLAY_RADIUS: int = 4
## @brief 显示缩放上限
DISPLAY_SCALE_MAX: float = 1.0
## @brief 显示尺寸下限
DISPLAY_MIN_SIZE: int = 1
## @brief numpy reshape 自动推导维度标记
RESHAPE_AUTO: int = -1
## @brief 索引步进
INDEX_STEP: int = 1

## @brief 画布底色
CANVAS_BG: str = "#1E1E1E"
## @brief 掩码预览底色
MASK_BG: str = "#000000"
## @brief ROI 框颜色
ROI_COLOR: str = "#00FF00"
## @brief 色环圆心颜色
RING_COLOR: str = "#FFD700"
## @brief 拖动中的 ROI 框颜色
DRAG_COLOR: str = "#00FFFF"
## @brief 警戒提示颜色
WARNING_COLOR: str = "#C00000"
## @brief 主画布图片标签
CANVAS_IMAGE_TAG: str = "frameImage"
## @brief 主画布叠加层标签
CANVAS_OVERLAY_TAG: str = "overlay"

## @brief 生产程序停止提示（需求强制明示）
PRODUCTION_WARNING: str = "标定前请先停止生产程序，避免抢占摄像头"

## @brief XML 编码
XML_ENCODING: str = "UTF-8"
## @brief XML 缩进
XML_INDENT: str = "  "
## @brief XML 版本号（与 e1 loader 的 SUPPORTED_VERSION 一致）
XML_VERSION: str = "1.0"
## @brief XML 几何根节点名（e1 ring_geometry_loader 约定）
XML_GEOMETRY_ROOT: str = "ringLayout"
## @brief XML 颜色表根节点名（e1 color_palette_loader 约定）
XML_PALETTE_ROOT: str = "colorPalette"
## @brief 调色板色彩空间（e1 color_palette_loader 约定）
XML_COLOR_SPACE: str = "HSV"
## @brief 调色板色相范围（e1 color_palette_loader 约定）
XML_H_RANGE: str = f"0-{HSV_H_MAX}"
## @brief 几何 camera 节点名
XML_CAMERA_NODE: str = "camera"
## @brief 几何 position 节点名
XML_POSITION_NODE: str = "position"
## @brief 几何 roi 节点名
XML_ROI_NODE: str = "roi"
## @brief 几何 rings 节点名
XML_RINGS_NODE: str = "rings"
## @brief 几何 ring 节点名
XML_RING_NODE: str = "ring"
## @brief 颜色节点名
XML_COLOR_NODE: str = "color"
## @brief hsv 子节点名
XML_HSV_NODE: str = "hsv"
## @brief 打印 RGB 子节点名
XML_PRINT_RGB_NODE: str = "printRgb"
## @brief XML 布尔真值
XML_BOOL_TRUE: str = "true"
## @brief XML 布尔假值
XML_BOOL_FALSE: str = "false"

## @brief 数组首元素下标
ARRAY_FIRST_INDEX: int = 0
## @brief 数组第二元素下标
ARRAY_SECOND_INDEX: int = 1
## @brief 数组第三元素下标
ARRAY_THIRD_INDEX: int = 2
## @brief HSV 通道数
HSV_CHANNEL_COUNT: int = 3
## @brief 像素区间步长
PIXEL_SPAN: int = 1

## @brief PIL 缩放滤波器：兼容新旧版本
IMAGE_RESAMPLE_FILTER: Any = getattr(getattr(Image, "Resampling", Image), "LANCZOS")

## @brief 颜色表可编辑字段顺序
COLOR_FIELD_KEYS: tuple[str, ...] = (
    "hMin",
    "hMax",
    "sMin",
    "sMax",
    "vMin",
    "vMax",
)
## @brief 颜色表字段中文标签
COLOR_FIELD_LABELS: tuple[str, ...] = (
    "hMin",
    "hMax",
    "sMin",
    "sMax",
    "vMin",
    "vMax",
)


## @brief 颜色码 HSV 范围条目
@dataclass
class ColorEntry:
    ## @brief 颜色码（0~10）
    code: int
    ## @brief H 下限
    hMin: int = NUMERIC_MIN
    ## @brief H 上限
    hMax: int = NUMERIC_MIN
    ## @brief S 下限
    sMin: int = NUMERIC_MIN
    ## @brief S 上限
    sMax: int = NUMERIC_MIN
    ## @brief V 下限
    vMin: int = NUMERIC_MIN
    ## @brief V 上限
    vMax: int = NUMERIC_MIN
    ## @brief 是否已完成标定（未标定条目不参与冲突自检）
    isConfigured: bool = False

    ## @brief 判断是否为保留颜色码
    #  @return True 表示 10 号 reserved
    @property
    def isReserved(self) -> bool:
        return self.code == RESERVED_COLOR_CODE


## @brief 单个色环圆心
@dataclass
class RingPoint:
    ## @brief 色环编号（1~5）
    index: int
    ## @brief 圆心 X（单路原图像素）
    cx: int
    ## @brief 圆心 Y（单路原图像素）
    cy: int
    ## @brief 采样半径
    radius: int
    ## @brief 对应颜色码（0~9）
    colorCode: int


## @brief 一个货位的完整标定记录
@dataclass
class CalibrationRow:
    ## @brief 物理相机路号（1~8，界面选择值）
    cameraIndex: int
    ## @brief 配置映射出的真实设备索引
    deviceIndex: int
    ## @brief 去 A- 后的货位号，格式 01-01
    position: str
    ## @brief ROI 四角点（单路原图像素）
    roi: tuple[int, int, int, int]
    ## @brief 5 个色环圆心
    rings: list[RingPoint]
    ## @brief 参考图宽
    referenceWidth: int
    ## @brief 参考图高
    referenceHeight: int


## @brief 求默认配置路径
#  @return edge/config/config.ini 路径
def resolveConfigPath() -> Path:
    return DEFAULT_CONFIG_PATH


## @brief 只读载入相机索引与采集分辨率
#  @param configPath 配置文件路径
#  @return （相机设备索引列表, 采集宽, 采集高）；宽高为 0 表示驱动默认档
#  @raises EdgeError 配置文件不可读时抛出
def readCameraSettings(configPath: Path) -> tuple[list[int], int, int]:
    parser = configparser.ConfigParser()
    if not parser.read(configPath, encoding=CONFIG_ENCODING):
        raise EdgeError(ErrorCode.CONFIG, f"只读配置失败：{configPath}")
    rawIndices: str = parser.get(USB_SECTION, CAMERA_INDICES_KEY, fallback="")
    cameraIndices: list[int] = [
        int(part.strip()) for part in rawIndices.split(",") if part.strip()
    ]
    if not cameraIndices:
        cameraIndices = list(DEFAULT_CAMERA_INDICES)
    frameWidth: int = parser.getint(
        USB_SECTION, FRAME_WIDTH_KEY, fallback=NUMERIC_MIN
    )
    frameHeight: int = parser.getint(
        USB_SECTION, FRAME_HEIGHT_KEY, fallback=NUMERIC_MIN
    )
    return (
        cameraIndices,
        max(NUMERIC_MIN, frameWidth),
        max(NUMERIC_MIN, frameHeight),
    )


## @brief 按平台选 OpenCV 取帧后端
#  @return cv2 后端枚举值；Windows 用 CAP_DSHOW，Linux 用 CAP_V4L2
def resolveCaptureBackend() -> int:
    if os.name == "nt":
        return int(getattr(cv2, BACKEND_WINDOWS, BACKEND_FALLBACK))
    return int(getattr(cv2, BACKEND_LINUX, BACKEND_FALLBACK))


## @brief 打开相机设备
#  @param deviceIndex 配置映射出的真实设备索引
#  @param frameWidth 采集宽，0 表示不设置
#  @param frameHeight 采集高，0 表示不设置
#  @return OpenCV 采集句柄
#  @raises EdgeError 设备打不开时抛出
def openCamera(deviceIndex: int, frameWidth: int, frameHeight: int) -> Any:
    capture: Any = cv2.VideoCapture(deviceIndex, resolveCaptureBackend())
    if not capture.isOpened():
        capture.release()
        raise EdgeError(ErrorCode.CAPTURE, f"相机设备索引 {deviceIndex} 打开失败")
    if frameWidth > NUMERIC_MIN:
        capture.set(cv2.CAP_PROP_FRAME_WIDTH, frameWidth)
    if frameHeight > NUMERIC_MIN:
        capture.set(cv2.CAP_PROP_FRAME_HEIGHT, frameHeight)
    return capture


## @brief 读取一帧图像
#  @param capture OpenCV 采集句柄
#  @return BGR 帧
#  @raises EdgeError 取图失败时抛出
def readFrame(capture: Any) -> np.ndarray:
    ok: bool
    frame: np.ndarray
    ok, frame = capture.read()
    if not ok or frame is None or frame.size == NUMERIC_MIN:
        raise EdgeError(ErrorCode.CAPTURE, "相机取图失败或返回空帧")
    return frame


## @brief 把数值夹到闭区间
#  @param value 待处理数值
#  @param lowerBound 下限
#  @param upperBound 上限
#  @return 夹取后的整数
def clamp(value: int, lowerBound: int, upperBound: int) -> int:
    return max(lowerBound, min(upperBound, value))


## @brief 规范一对上下限，避免 inRange 下限大于上限
#  @param minValue 下限原值
#  @param maxValue 上限原值
#  @param upperBound 通道上限
#  @return 规范后的（下限, 上限）
def normalizeRange(minValue: int, maxValue: int, upperBound: int) -> tuple[int, int]:
    low: int = clamp(minValue, NUMERIC_MIN, upperBound)
    high: int = clamp(maxValue, NUMERIC_MIN, upperBound)
    if low > high:
        low, high = high, low
    return low, high


## @brief 采样圆心邻域 HSV 三通道中值
#  @param hsvFrame 当前帧 HSV 图
#  @param cx 圆心 X
#  @param cy 圆心 Y
#  @return （H 中值, S 中值, V 中值）
#  @raises EdgeError 圆心越界或邻域为空时抛出
def sampleMedianHsv(hsvFrame: np.ndarray, cx: int, cy: int) -> tuple[int, int, int]:
    height: int = int(hsvFrame.shape[ARRAY_FIRST_INDEX])
    width: int = int(hsvFrame.shape[ARRAY_SECOND_INDEX])
    if cx < NUMERIC_MIN or cx >= width or cy < NUMERIC_MIN or cy >= height:
        raise EdgeError(ErrorCode.CONFIG, f"采样点越界：({cx}, {cy})")
    x1: int = max(NUMERIC_MIN, cx - RING_SAMPLE_RADIUS)
    y1: int = max(NUMERIC_MIN, cy - RING_SAMPLE_RADIUS)
    x2: int = min(width - PIXEL_SPAN, cx + RING_SAMPLE_RADIUS)
    y2: int = min(height - PIXEL_SPAN, cy + RING_SAMPLE_RADIUS)
    patch: np.ndarray = hsvFrame[y1:y2 + PIXEL_SPAN, x1:x2 + PIXEL_SPAN]
    if patch.size == NUMERIC_MIN:
        raise EdgeError(ErrorCode.CONFIG, "采样邻域为空")
    median: np.ndarray = np.median(
        patch.reshape(RESHAPE_AUTO, HSV_CHANNEL_COUNT), axis=ARRAY_FIRST_INDEX
    ).astype(int)
    return (
        int(median[ARRAY_FIRST_INDEX]),
        int(median[ARRAY_SECOND_INDEX]),
        int(median[ARRAY_THIRD_INDEX]),
    )


## @brief 由 HSV 中值生成颜色码初始范围
#  @param medianHsv HSV 中值三元组
#  @return （hMin, hMax, sMin, sMax, vMin, vMax）
def buildColorRange(
    medianHsv: tuple[int, int, int],
) -> tuple[int, int, int, int, int, int]:
    hMedian, sMedian, vMedian = medianHsv
    hMin, hMax = normalizeRange(
        hMedian - H_TOLERANCE, hMedian + H_TOLERANCE, HSV_H_MAX
    )
    sMin, sMax = normalizeRange(
        sMedian - S_TOLERANCE, sMedian + S_TOLERANCE, HSV_SV_MAX
    )
    vMin, vMax = normalizeRange(
        vMedian - V_TOLERANCE, vMedian + V_TOLERANCE, HSV_SV_MAX
    )
    return hMin, hMax, sMin, sMax, vMin, vMax


## @brief 去 A- 前缀并校验货位号格式
#  @param rawPosition 输入框原始货位号
#  @return 01-01 形式的货位号
#  @raises EdgeError 格式不合要求时抛出
def normalizePosition(rawPosition: str) -> str:
    normalized: str = rawPosition.strip()
    if normalized.startswith(POSITION_PREFIX):
        normalized = normalized[len(POSITION_PREFIX):]
    if not POSITION_PATTERN.fullmatch(normalized):
        raise EdgeError(
            ErrorCode.CONFIG,
            f"货位号格式非法：{rawPosition}，应为 01-01（可带 A- 前缀）",
        )
    return normalized


## @brief 判断点是否落在 ROI 内（含边界）
#  @param point 图像像素点
#  @param roi ROI 四角点
#  @return True 表示在 ROI 内
def pointInsideRoi(point: tuple[int, int], roi: tuple[int, int, int, int]) -> bool:
    x1, y1, x2, y2 = roi
    cx, cy = point
    return x1 <= cx <= x2 and y1 <= cy <= y2


## @brief 判断两个颜色码的 HSV 闭区间是否相交
#  @param first 第一个颜色条目
#  @param second 第二个颜色条目
#  @return True 表示三通道区间均重叠（即存在冲突）
def rangesOverlap(first: ColorEntry, second: ColorEntry) -> bool:
    hOverlap: bool = first.hMin <= second.hMax and second.hMin <= first.hMax
    sOverlap: bool = first.sMin <= second.sMax and second.sMin <= first.sMax
    vOverlap: bool = first.vMin <= second.vMax and second.vMin <= first.vMax
    return hOverlap and sOverlap and vOverlap


## @brief 导出前自检：货位、色环、颜色码、reserved
#  @param rows 待导出标定记录
#  @param colors 颜色表
#  @raises EdgeError 任一自检不通过时抛出
def validateRows(
    rows: list[CalibrationRow], colors: dict[int, ColorEntry]
) -> None:
    if not rows:
        raise EdgeError(ErrorCode.CONFIG, "自检失败：至少需要一个货位标定结果")
    positions: set[str] = set()
    for row in rows:
        if row.position in positions:
            raise EdgeError(ErrorCode.CONFIG, f"自检失败：货位号重复 {row.position}")
        positions.add(row.position)
        x1, y1, x2, y2 = row.roi
        if x1 < NUMERIC_MIN or y1 < NUMERIC_MIN or x2 <= x1 or y2 <= y1:
            raise EdgeError(
                ErrorCode.CONFIG, f"自检失败：货位 {row.position} 的 ROI 非法"
            )
        indices: list[int] = [ring.index for ring in row.rings]
        if sorted(indices) != list(EXPECTED_RING_INDICES):
            raise EdgeError(
                ErrorCode.CONFIG,
                f"自检失败：货位 {row.position} 的 5 个色环编号不唯一或缺失",
            )
        coordList: list[tuple[int, int]] = [
            (ring.cx, ring.cy) for ring in row.rings
        ]
        if len(set(coordList)) != len(coordList):
            raise EdgeError(
                ErrorCode.CONFIG, f"自检失败：货位 {row.position} 的色环圆心重复"
            )
        for ring in row.rings:
            if not pointInsideRoi((ring.cx, ring.cy), row.roi):
                raise EdgeError(
                    ErrorCode.CONFIG,
                    f"自检失败：货位 {row.position} 的色环 {ring.index} 不在 ROI 内",
                )
            if ring.colorCode < COLOR_CODE_MIN or ring.colorCode >= RESERVED_COLOR_CODE:
                raise EdgeError(
                    ErrorCode.CONFIG,
                    f"自检失败：色环 {ring.index} 使用了保留或非法颜色码 {ring.colorCode}",
                )
    for firstCode in range(COLOR_CODE_MIN, RESERVED_COLOR_CODE):
        first: ColorEntry | None = colors.get(firstCode)
        if first is None or not first.isConfigured or first.isReserved:
            continue
        for secondCode in range(firstCode + INDEX_STEP, RESERVED_COLOR_CODE):
            second: ColorEntry | None = colors.get(secondCode)
            if second is None or not second.isConfigured or second.isReserved:
                continue
            if rangesOverlap(first, second):
                raise EdgeError(
                    ErrorCode.CONFIG,
                    f"自检失败：颜色码 {firstCode} 与 {secondCode} 的 HSV 范围冲突",
                )
    reserved: ColorEntry | None = colors.get(RESERVED_COLOR_CODE)
    if reserved is None or not reserved.isReserved or reserved.isConfigured:
        raise EdgeError(ErrorCode.CONFIG, "自检失败：10 号颜色码必须为 reserved")


## @brief 构造 geometry.xml 根节点（结构逐字对齐 e1 RingGeometryLoader）
#  @param rows 已校验的标定记录
#  @return ElementTree 根节点
def buildGeometryXml(rows: list[CalibrationRow]) -> ET.Element:
    firstRow: CalibrationRow = rows[ARRAY_FIRST_INDEX]
    root: ET.Element = ET.Element(
        XML_GEOMETRY_ROOT,
        {
            "version": XML_VERSION,
            "referenceWidth": str(firstRow.referenceWidth),
            "referenceHeight": str(firstRow.referenceHeight),
        },
    )
    groups: dict[int, list[CalibrationRow]] = {}
    for row in rows:
        groups.setdefault(row.cameraIndex, []).append(row)
    for cameraIndex, groupRows in groups.items():
        ## 单摄模式下线程号与相机路号一一对应，workerId 由 cameraIndex 推导
        cameraNode: ET.Element = ET.SubElement(
            root,
            XML_CAMERA_NODE,
            {"workerId": str(cameraIndex), "cameraIndex": str(cameraIndex)},
        )
        for row in groupRows:
            positionNode: ET.Element = ET.SubElement(
                cameraNode, XML_POSITION_NODE, {"id": row.position}
            )
            x1, y1, x2, y2 = row.roi
            ET.SubElement(
                positionNode,
                XML_ROI_NODE,
                {"x1": str(x1), "y1": str(y1), "x2": str(x2), "y2": str(y2)},
            )
            ringsNode: ET.Element = ET.SubElement(positionNode, XML_RINGS_NODE)
            for ring in row.rings:
                ET.SubElement(
                    ringsNode,
                    XML_RING_NODE,
                    {
                        "index": str(ring.index),
                        "cx": str(ring.cx),
                        "cy": str(ring.cy),
                        "radius": str(ring.radius),
                    },
                )
    return root


## @brief 构造 color_palette.xml 根节点（结构逐字对齐 e1 ColorPaletteLoader）
#  @param colors 颜色表
#  @return ElementTree 根节点
def buildColorPaletteXml(colors: dict[int, ColorEntry]) -> ET.Element:
    root: ET.Element = ET.Element(
        XML_PALETTE_ROOT,
        {
            "version": XML_VERSION,
            "colorSpace": XML_COLOR_SPACE,
            "hRange": XML_H_RANGE,
        },
    )
    for code in range(COLOR_CODE_MIN, COLOR_CODE_COUNT):
        entry: ColorEntry = colors[code]
        reserved: bool = entry.isReserved
        attributes: dict[str, str] = {
            "id": str(code),
            "name": RESERVED_COLOR_NAME if reserved else COLOR_NAMES[code],
        }
        if reserved:
            attributes["reserved"] = XML_BOOL_TRUE
        colorNode: ET.Element = ET.SubElement(root, XML_COLOR_NODE, attributes)
        if reserved:
            red, green, blue = RESERVED_PRINT_RGB
            hMin, hMax = NUMERIC_MIN, HSV_H_MAX
            sMin, sMax = NUMERIC_MIN, HSV_SV_MAX
            vMin, vMax = NUMERIC_MIN, HSV_SV_MAX
        else:
            hMin, hMax = entry.hMin, entry.hMax
            sMin, sMax = entry.sMin, entry.sMax
            vMin, vMax = entry.vMin, entry.vMax
            red, green, blue = COLOR_PRINT_RGB[code]
        ET.SubElement(
            colorNode,
            XML_HSV_NODE,
            {
                "hMin": str(hMin),
                "hMax": str(hMax),
                "sMin": str(sMin),
                "sMax": str(sMax),
                "vMin": str(vMin),
                "vMax": str(vMax),
            },
        )
        ET.SubElement(
            colorNode,
            XML_PRINT_RGB_NODE,
            {"r": str(red), "g": str(green), "b": str(blue)},
        )
    return root


## @brief 写出格式化 XML 文件
#  @param root ElementTree 根节点
#  @param path 目标路径
def writeXmlFile(root: ET.Element, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    ET.indent(root, space=XML_INDENT)
    ET.ElementTree(root).write(
        path, encoding=XML_ENCODING, xml_declaration=True
    )


## @brief 导出前自检：用 e1 生产 loader 加载临时产物，确认标定产物可被生产加载
#  @param geometryRoot geometry.xml 根节点
#  @param paletteRoot color_palette.xml 根节点
#  @raises EdgeError 任一 loader 拒绝临时产物时抛出
def verifyWithProductionLoaders(geometryRoot: ET.Element,
                                paletteRoot: ET.Element) -> None:
    with tempfile.TemporaryDirectory() as tempDir:
        geometryPath: Path = Path(tempDir) / GEOMETRY_PATH.name
        palettePath: Path = Path(tempDir) / COLOR_PALETTE_PATH.name
        writeXmlFile(geometryRoot, geometryPath)
        writeXmlFile(paletteRoot, palettePath)
        RingGeometryLoader().load(str(geometryPath))
        ColorPaletteLoader().load(str(palettePath))


## @brief e3 标定软件主窗口
class CalibrationApp(tk.Tk):
    ## @brief 构造主窗口
    #  @param configPath 只读配置路径
    def __init__(self, configPath: Path) -> None:
        super().__init__()
        self._configPath: Path = configPath
        self._cameraIndices: list[int]
        self._frameWidth: int
        self._frameHeight: int
        self._cameraIndices, self._frameWidth, self._frameHeight = readCameraSettings(
            configPath
        )
        self._capture: Any | None = None
        self._currentFrame: np.ndarray | None = None
        self._hsvFrame: np.ndarray | None = None
        self._photoImage: ImageTk.PhotoImage | None = None
        self._maskPhoto: ImageTk.PhotoImage | None = None
        self._displayScale: float = DISPLAY_SCALE_MAX
        self._mode: str = MODE_ROI
        self._roi: tuple[int, int, int, int] | None = None
        self._rings: list[RingPoint] = []
        self._dragStart: tuple[int, int] | None = None
        self._dragCurrent: tuple[int, int] | None = None
        self._lastRingPoint: tuple[int, int] | None = None
        self._calibrationRows: list[CalibrationRow] = []
        self._warnedProductionStopped: bool = False
        self._updatingColorInputs: bool = False
        self._selectedColorCode: int = COLOR_CODE_MIN
        self._colorEntries: dict[int, ColorEntry] = {
            code: ColorEntry(code=code) for code in range(COLOR_CODE_MIN, COLOR_CODE_COUNT)
        }
        self._colorVars: dict[str, tk.StringVar] = {
            key: tk.StringVar(value=str(NUMERIC_MIN)) for key in COLOR_FIELD_KEYS
        }
        self._colorEntryWidgets: dict[str, ttk.Entry] = {}
        self._statusVar: tk.StringVar = tk.StringVar(value=PRODUCTION_WARNING)
        self._modeVar: tk.StringVar = tk.StringVar(value=MODE_LABEL_ROI)
        self._positionVar: tk.StringVar = tk.StringVar(value=DEFAULT_POSITION)
        self.title(f"色环标定软件 e3（只读 {configPath.name}）")
        self.geometry(f"{WINDOW_WIDTH}x{WINDOW_HEIGHT}")
        self._buildLayout()
        self.protocol("WM_DELETE_WINDOW", self._onClose)
        self.after(FRAME_LOOP_MS, self._updateFrame)

    ## @brief 搭建整体布局
    def _buildLayout(self) -> None:
        mainFrame: ttk.Frame = ttk.Frame(self, padding=PADDING)
        mainFrame.pack(fill=tk.BOTH, expand=True)
        tk.Label(
            mainFrame,
            text=PRODUCTION_WARNING,
            foreground=WARNING_COLOR,
            wraplength=STATUS_WRAP_LENGTH,
            anchor=tk.W,
        ).pack(fill=tk.X)
        bodyFrame: ttk.Frame = ttk.Frame(mainFrame)
        bodyFrame.pack(fill=tk.BOTH, expand=True, pady=PADDING)
        leftFrame: ttk.Frame = ttk.Frame(bodyFrame)
        leftFrame.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        rightFrame: ttk.Frame = ttk.Frame(bodyFrame)
        rightFrame.pack(side=tk.RIGHT, fill=tk.Y, padx=PADDING)
        self._buildCameraPanel(leftFrame)
        self._buildCanvasPanel(leftFrame)
        self._buildControlPanel(rightFrame)
        self._buildColorPanel(rightFrame)
        ttk.Label(
            mainFrame,
            textvariable=self._statusVar,
            wraplength=STATUS_WRAP_LENGTH,
            anchor=tk.W,
        ).pack(fill=tk.X)

    ## @brief 搭建相机选择区
    #  @param parent 父容器
    def _buildCameraPanel(self, parent: ttk.Frame) -> None:
        cameraFrame: ttk.LabelFrame = ttk.LabelFrame(parent, text="相机选择", padding=PADDING)
        cameraFrame.pack(fill=tk.X)
        self._cameraCombo: ttk.Combobox = ttk.Combobox(
            cameraFrame,
            values=[str(index) for index in DEFAULT_CAMERA_INDICES],
            state="readonly",
            width=COMBO_WIDTH,
        )
        self._cameraCombo.current(DEFAULT_CAMERA_SELECTION_INDEX)
        self._cameraCombo.pack(side=tk.LEFT, padx=PADDING)
        ttk.Button(
            cameraFrame, text="打开相机", command=self._openCamera
        ).pack(side=tk.LEFT, padx=PADDING)
        ttk.Button(
            cameraFrame, text="关闭相机", command=self._closeCamera
        ).pack(side=tk.LEFT, padx=PADDING)
        ttk.Label(
            cameraFrame,
            text=f"配置映射：{self._cameraIndices}；采集档：{self._frameWidth}x{self._frameHeight}（0=驱动默认）",
        ).pack(side=tk.LEFT, padx=PADDING)

    ## @brief 搭建主画面区
    #  @param parent 父容器
    def _buildCanvasPanel(self, parent: ttk.Frame) -> None:
        canvasFrame: ttk.LabelFrame = ttk.LabelFrame(
            parent, text="实时画面（单路原图，坐标基准）", padding=PADDING
        )
        canvasFrame.pack(fill=tk.BOTH, expand=True, pady=PADDING)
        self._canvas: tk.Canvas = tk.Canvas(
            canvasFrame,
            width=MAX_DISPLAY_WIDTH,
            height=MAX_DISPLAY_HEIGHT,
            bg=CANVAS_BG,
        )
        self._canvas.pack(fill=tk.BOTH, expand=True)
        self._canvas.bind("<ButtonPress-1>", self._onMouseDown)
        self._canvas.bind("<B1-Motion>", self._onMouseMove)
        self._canvas.bind("<ButtonRelease-1>", self._onMouseUp)

    ## @brief 搭建标定操作区
    #  @param parent 父容器
    def _buildControlPanel(self, parent: ttk.Frame) -> None:
        controlFrame: ttk.LabelFrame = ttk.LabelFrame(
            parent, text="标定操作", padding=PADDING
        )
        controlFrame.pack(fill=tk.X)
        ttk.Label(controlFrame, textvariable=self._modeVar).pack(fill=tk.X)
        ttk.Button(
            controlFrame, text="框选 ROI", command=lambda: self._setMode(MODE_ROI)
        ).pack(fill=tk.X, pady=PADDING)
        ttk.Button(
            controlFrame,
            text="点选色环圆心",
            command=lambda: self._setMode(MODE_RING),
        ).pack(fill=tk.X, pady=PADDING)
        ttk.Label(controlFrame, text="货位号（可填 A-01-01，导出自动去 A-）").pack(
            fill=tk.X
        )
        ttk.Entry(controlFrame, textvariable=self._positionVar, width=ENTRY_WIDTH).pack(
            fill=tk.X
        )
        ttk.Button(
            controlFrame, text="加入货位清单", command=self._addCurrentRow
        ).pack(fill=tk.X, pady=PADDING)
        ttk.Button(controlFrame, text="清空当前", command=self._clearCurrent).pack(
            fill=tk.X
        )
        ttk.Button(
            controlFrame, text="导出自检并保存", command=self._exportFiles
        ).pack(fill=tk.X, pady=PADDING)

    ## @brief 搭建颜色表与掩码预览区
    #  @param parent 父容器
    def _buildColorPanel(self, parent: ttk.Frame) -> None:
        colorFrame: ttk.LabelFrame = ttk.LabelFrame(
            parent, text="颜色表 0~9 + 10（reserved）", padding=PADDING
        )
        colorFrame.pack(fill=tk.BOTH, expand=True)
        self._colorListbox: tk.Listbox = tk.Listbox(
            colorFrame, height=COLOR_CODE_COUNT, exportselection=False
        )
        self._colorListbox.pack(fill=tk.X)
        self._colorListbox.bind("<<ListboxSelect>>", self._onColorSelected)
        entryFrame: ttk.Frame = ttk.Frame(colorFrame)
        entryFrame.pack(fill=tk.X, pady=PADDING)
        for rowIndex, (fieldKey, fieldLabel) in enumerate(
            zip(COLOR_FIELD_KEYS, COLOR_FIELD_LABELS)
        ):
            ttk.Label(entryFrame, text=fieldLabel).grid(
                row=rowIndex, column=ARRAY_FIRST_INDEX, sticky=tk.W
            )
            entry: ttk.Entry = ttk.Entry(
                entryFrame,
                textvariable=self._colorVars[fieldKey],
                width=ENTRY_WIDTH,
            )
            entry.grid(row=rowIndex, column=ARRAY_SECOND_INDEX, sticky=tk.E)
            self._colorVars[fieldKey].trace_add("write", self._onColorVarChanged)
            self._colorEntryWidgets[fieldKey] = entry
        ttk.Button(
            colorFrame, text="用最后圆心重采样到选中码", command=self._resampleSelectedCode
        ).pack(fill=tk.X)
        ttk.Label(colorFrame, text="inRange 掩码预览（当前选中颜色码）").pack(fill=tk.X)
        self._maskCanvas: tk.Canvas = tk.Canvas(
            colorFrame,
            width=MASK_DISPLAY_WIDTH,
            height=MASK_DISPLAY_HEIGHT,
            bg=MASK_BG,
        )
        self._maskCanvas.pack(fill=tk.X)
        self._refreshColorList()
        self._refreshColorInputs()

    ## @brief 写状态栏
    #  @param message 提示文本
    def _setStatus(self, message: str) -> None:
        self._statusVar.set(message)

    ## @brief 切换鼠标交互模式
    #  @param mode MODE_ROI 或 MODE_RING
    def _setMode(self, mode: str) -> None:
        self._mode = mode
        if mode == MODE_ROI:
            self._modeVar.set(MODE_LABEL_ROI)
        else:
            self._modeVar.set(MODE_LABEL_RING)
        self._setStatus(self._modeVar.get())

    ## @brief 首次打开相机前确认生产程序已停止
    #  @return True 表示允许打开
    def _confirmProductionStopped(self) -> bool:
        if self._warnedProductionStopped:
            return True
        accepted: bool = messagebox.askokcancel(
            "摄像头占用确认",
            f"{PRODUCTION_WARNING}。\n请确认生产程序已停止后继续。",
        )
        if accepted:
            self._warnedProductionStopped = True
        else:
            self._setStatus(PRODUCTION_WARNING)
        return accepted

    ## @brief 打开当前界面选中的相机路号
    def _openCamera(self) -> None:
        if not self._confirmProductionStopped():
            return
        if self._capture is not None:
            self._setStatus("相机已打开，请先关闭")
            return
        cameraIndex: int = int(self._cameraCombo.get())
        if cameraIndex < CAMERA_MIN or cameraIndex > len(self._cameraIndices):
            self._setStatus(
                f"配置 camera_indices 仅 {len(self._cameraIndices)} 路，无法选择第 {cameraIndex} 路"
            )
            return
        deviceIndex: int = self._cameraIndices[cameraIndex - CAMERA_MIN]
        try:
            self._capture = openCamera(
                deviceIndex, self._frameWidth, self._frameHeight
            )
        except EdgeError as error:
            self._setStatus(str(error))
            return
        self._setStatus(
            f"已打开 CAM{cameraIndex}（设备索引 {deviceIndex}）；{PRODUCTION_WARNING}"
        )

    ## @brief 关闭当前相机并释放句柄
    def _closeCamera(self) -> None:
        if self._capture is None:
            self._setStatus("相机未打开")
            return
        self._capture.release()
        self._capture = None
        self._currentFrame = None
        self._hsvFrame = None
        self._setStatus("相机已关闭")

    ## @brief 周期刷新画面与掩码预览
    def _updateFrame(self) -> None:
        if self._capture is not None:
            try:
                frame: np.ndarray = readFrame(self._capture)
                self._currentFrame = frame
                self._hsvFrame = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)
                self._renderFrameOnCanvas(frame)
                self._refreshMaskPreview()
            except EdgeError as error:
                self._setStatus(str(error))
        self.after(FRAME_LOOP_MS, self._updateFrame)

    ## @brief 把当前帧缩放显示到主画布
    #  @param frame 当前 BGR 帧
    def _renderFrameOnCanvas(self, frame: np.ndarray) -> None:
        rgbFrame: np.ndarray = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
        image: Image.Image = Image.fromarray(rgbFrame)
        scale: float = min(
            MAX_DISPLAY_WIDTH / image.width,
            MAX_DISPLAY_HEIGHT / image.height,
            DISPLAY_SCALE_MAX,
        )
        displayWidth: int = max(DISPLAY_MIN_SIZE, int(image.width * scale))
        displayHeight: int = max(DISPLAY_MIN_SIZE, int(image.height * scale))
        resized: Image.Image = image.resize(
            (displayWidth, displayHeight), IMAGE_RESAMPLE_FILTER
        )
        self._displayScale = scale
        self._photoImage = ImageTk.PhotoImage(resized)
        self._canvas.delete(CANVAS_IMAGE_TAG)
        self._canvas.create_image(
            NUMERIC_MIN,
            NUMERIC_MIN,
            anchor=tk.NW,
            image=self._photoImage,
            tags=CANVAS_IMAGE_TAG,
        )
        self._drawOverlay()

    ## @brief 把画布坐标换算到原图像素坐标
    #  @param canvasX 画布 X
    #  @param canvasY 画布 Y
    #  @return （原图 X, 原图 Y）
    def _canvasToImage(self, canvasX: int, canvasY: int) -> tuple[int, int]:
        safeScale: float = (
            self._displayScale
            if self._displayScale > NUMERIC_MIN
            else DISPLAY_SCALE_MAX
        )
        return int(canvasX / safeScale), int(canvasY / safeScale)

    ## @brief 把原图像素点换算到画布坐标
    #  @param point 原图像素点
    #  @return （画布 X, 画布 Y）
    def _scalePoint(self, point: tuple[int, int]) -> tuple[int, int]:
        return (
            int(point[ARRAY_FIRST_INDEX] * self._displayScale),
            int(point[ARRAY_SECOND_INDEX] * self._displayScale),
        )

    ## @brief 在主画布叠加 ROI 框、圆心编号与拖动预览
    def _drawOverlay(self) -> None:
        self._canvas.delete(CANVAS_OVERLAY_TAG)
        if self._roi is not None:
            x1, y1 = self._scalePoint(
                (self._roi[ARRAY_FIRST_INDEX], self._roi[ARRAY_SECOND_INDEX])
            )
            x2, y2 = self._scalePoint(
                (self._roi[ARRAY_THIRD_INDEX], self._roi[ARRAY_THIRD_INDEX + PIXEL_SPAN])
            )
            self._canvas.create_rectangle(
                x1, y1, x2, y2, outline=ROI_COLOR, width=OVERLAY_LINE_WIDTH,
                tags=CANVAS_OVERLAY_TAG,
            )
        if self._dragStart is not None and self._dragCurrent is not None:
            dragX1, dragY1 = self._scalePoint(self._dragStart)
            dragX2, dragY2 = self._scalePoint(self._dragCurrent)
            self._canvas.create_rectangle(
                dragX1, dragY1, dragX2, dragY2, outline=DRAG_COLOR,
                width=OVERLAY_LINE_WIDTH, tags=CANVAS_OVERLAY_TAG,
            )
        for ring in self._rings:
            centerX, centerY = self._scalePoint((ring.cx, ring.cy))
            radius: int = max(
                MIN_DISPLAY_RADIUS, int(ring.radius * self._displayScale)
            )
            self._canvas.create_oval(
                centerX - radius,
                centerY - radius,
                centerX + radius,
                centerY + radius,
                outline=RING_COLOR,
                width=OVERLAY_LINE_WIDTH,
                tags=CANVAS_OVERLAY_TAG,
            )
            self._canvas.create_text(
                centerX,
                centerY - radius - OVERLAY_TEXT_OFFSET,
                text=str(ring.index),
                fill=RING_COLOR,
                tags=CANVAS_OVERLAY_TAG,
            )

    ## @brief 左键按下：开始框选或直接点选色环
    #  @param event 画布鼠标事件
    def _onMouseDown(self, event: tk.Event[tk.Canvas]) -> None:
        if self._currentFrame is None:
            self._setStatus("请先打开相机")
            return
        point: tuple[int, int] = self._canvasToImage(event.x, event.y)
        if self._mode == MODE_ROI:
            self._dragStart = point
            self._dragCurrent = point
            self._drawOverlay()
        else:
            self._onRingClick(point)

    ## @brief 左键拖动：更新 ROI 预览
    #  @param event 画布鼠标事件
    def _onMouseMove(self, event: tk.Event[tk.Canvas]) -> None:
        if self._dragStart is None:
            return
        self._dragCurrent = self._canvasToImage(event.x, event.y)
        self._drawOverlay()

    ## @brief 左键松开：提交 ROI 并切换到点选色环模式
    #  @param event 画布鼠标事件
    def _onMouseUp(self, event: tk.Event[tk.Canvas]) -> None:
        if self._dragStart is None:
            return
        endPoint: tuple[int, int] = self._canvasToImage(event.x, event.y)
        startX, startY = self._dragStart
        endX, endY = endPoint
        x1, x2 = sorted((startX, endX))
        y1, y2 = sorted((startY, endY))
        if x2 - x1 < MIN_ROI_SIZE or y2 - y1 < MIN_ROI_SIZE:
            self._setStatus(f"ROI 太小，边长至少 {MIN_ROI_SIZE} 像素")
        else:
            self._roi = (x1, y1, x2, y2)
            self._rings.clear()
            self._lastRingPoint = None
            self._setMode(MODE_RING)
            self._setStatus(f"ROI 已记录：{self._roi}，请点选 5 个色环圆心")
        self._dragStart = None
        self._dragCurrent = None
        self._drawOverlay()

    ## @brief 点选一个色环圆心：校验位置、采样 HSV 并写入对应颜色码
    #  @param point 原图像素点
    def _onRingClick(self, point: tuple[int, int]) -> None:
        if self._hsvFrame is None or self._roi is None:
            self._setStatus("请先打开相机并框选 ROI")
            return
        if len(self._rings) >= RING_COUNT:
            self._setStatus(f"已点满 {RING_COUNT} 个圆心，如需重来请重新框选 ROI")
            return
        if not pointInsideRoi(point, self._roi):
            self._setStatus("圆心必须落在 ROI 内")
            return
        cx, cy = point
        for ring in self._rings:
            if (
                abs(ring.cx - cx) <= MIN_RING_DISTANCE
                and abs(ring.cy - cy) <= MIN_RING_DISTANCE
            ):
                self._setStatus("该位置与已有圆心过近，请换一个点")
                return
        try:
            medianHsv: tuple[int, int, int] = sampleMedianHsv(self._hsvFrame, cx, cy)
        except EdgeError as error:
            self._setStatus(str(error))
            return
        colorCode: int = len(self._rings) + RING_INDEX_MIN
        hMin, hMax, sMin, sMax, vMin, vMax = buildColorRange(medianHsv)
        self._rings.append(
            RingPoint(
                index=len(self._rings) + RING_INDEX_MIN,
                cx=cx,
                cy=cy,
                radius=RING_RADIUS_DEFAULT,
                colorCode=colorCode,
            )
        )
        self._lastRingPoint = point
        self._colorEntries[colorCode] = ColorEntry(
            code=colorCode,
            hMin=hMin,
            hMax=hMax,
            sMin=sMin,
            sMax=sMax,
            vMin=vMin,
            vMax=vMax,
            isConfigured=True,
        )
        self._selectedColorCode = colorCode
        self._refreshColorList()
        self._refreshColorInputs()
        self._refreshMaskPreview()
        self._drawOverlay()
        self._setStatus(
            f"色环 {colorCode} 已采样 HSV={medianHsv}，写入颜色码 {colorCode}"
        )

    ## @brief 用最后点选的圆心重采样到当前选中的颜色码
    def _resampleSelectedCode(self) -> None:
        if self._hsvFrame is None or self._lastRingPoint is None:
            self._setStatus("请先点选色环圆心")
            return
        code: int = self._selectedColorCode
        if code == RESERVED_COLOR_CODE:
            self._setStatus("10 号为 reserved，不可采样")
            return
        try:
            medianHsv: tuple[int, int, int] = sampleMedianHsv(
                self._hsvFrame,
                self._lastRingPoint[ARRAY_FIRST_INDEX],
                self._lastRingPoint[ARRAY_SECOND_INDEX],
            )
        except EdgeError as error:
            self._setStatus(str(error))
            return
        hMin, hMax, sMin, sMax, vMin, vMax = buildColorRange(medianHsv)
        self._colorEntries[code] = ColorEntry(
            code=code,
            hMin=hMin,
            hMax=hMax,
            sMin=sMin,
            sMax=sMax,
            vMin=vMin,
            vMax=vMax,
            isConfigured=True,
        )
        for ring in self._rings:
            if (ring.cx, ring.cy) == self._lastRingPoint:
                ring.colorCode = code
        self._refreshColorList()
        self._refreshColorInputs()
        self._refreshMaskPreview()
        self._setStatus(f"最后圆心已重采样到颜色码 {code}，HSV={medianHsv}")

    ## @brief 生成颜色表条目显示文本
    #  @param entry 颜色条目
    #  @return listbox 单行文本
    def _formatColorLabel(self, entry: ColorEntry) -> str:
        if entry.isReserved:
            return f"{entry.code:02d}  reserved"
        if not entry.isConfigured:
            return f"{entry.code:02d}  未标定"
        return (
            f"{entry.code:02d}  H[{entry.hMin},{entry.hMax}] "
            f"S[{entry.sMin},{entry.sMax}] V[{entry.vMin},{entry.vMax}]"
        )

    ## @brief 刷新颜色表列表并保持选中项
    def _refreshColorList(self) -> None:
        self._colorListbox.delete(NUMERIC_MIN, tk.END)
        for code in range(COLOR_CODE_MIN, COLOR_CODE_COUNT):
            self._colorListbox.insert(
                tk.END, self._formatColorLabel(self._colorEntries[code])
            )
        self._colorListbox.selection_clear(NUMERIC_MIN, tk.END)
        self._colorListbox.selection_set(self._selectedColorCode)
        self._colorListbox.activate(self._selectedColorCode)

    ## @brief 选中颜色码后同步编辑框与掩码预览
    #  @param event listbox 选择事件
    def _onColorSelected(self, event: tk.Event[tk.Listbox]) -> None:
        selection: tuple[int, ...] = self._colorListbox.curselection()
        if not selection:
            return
        code: int = int(selection[ARRAY_FIRST_INDEX])
        self._selectedColorCode = code
        self._refreshColorInputs()
        self._refreshMaskPreview()

    ## @brief 把选中颜色码的值写入编辑框
    def _refreshColorInputs(self) -> None:
        entry: ColorEntry = self._colorEntries[self._selectedColorCode]
        self._updatingColorInputs = True
        try:
            for fieldKey in COLOR_FIELD_KEYS:
                self._colorVars[fieldKey].set(str(getattr(entry, fieldKey)))
            state: str = tk.DISABLED if entry.isReserved else tk.NORMAL
            for widget in self._colorEntryWidgets.values():
                widget.configure(state=state)
        finally:
            self._updatingColorInputs = False

    ## @brief 编辑框变化时实时应用 HSV 范围
    #  @param args trace 回调参数（忽略）
    def _onColorVarChanged(self, *args: object) -> None:
        if not self._updatingColorInputs:
            self._applyColorInputs()

    ## @brief 读取编辑框并更新颜色表
    def _applyColorInputs(self) -> None:
        code: int = self._selectedColorCode
        if code == RESERVED_COLOR_CODE:
            self._setStatus("10 号为 reserved，不可修改")
            return
        try:
            rawValues: dict[str, int] = {
                fieldKey: int(self._colorVars[fieldKey].get())
                for fieldKey in COLOR_FIELD_KEYS
            }
        except ValueError:
            self._setStatus("HSV 范围必须为整数")
            return
        hMin, hMax = normalizeRange(
            rawValues["hMin"], rawValues["hMax"], HSV_H_MAX
        )
        sMin, sMax = normalizeRange(
            rawValues["sMin"], rawValues["sMax"], HSV_SV_MAX
        )
        vMin, vMax = normalizeRange(
            rawValues["vMin"], rawValues["vMax"], HSV_SV_MAX
        )
        self._colorEntries[code] = ColorEntry(
            code=code,
            hMin=hMin,
            hMax=hMax,
            sMin=sMin,
            sMax=sMax,
            vMin=vMin,
            vMax=vMax,
            isConfigured=True,
        )
        self._refreshColorList()
        self._refreshMaskPreview()

    ## @brief 实时刷新 inRange 掩码预览
    def _refreshMaskPreview(self) -> None:
        if self._hsvFrame is None:
            mask: np.ndarray = np.zeros(
                (MASK_DISPLAY_HEIGHT, MASK_DISPLAY_WIDTH), dtype=np.uint8
            )
        else:
            entry: ColorEntry = self._colorEntries[self._selectedColorCode]
            if entry.isReserved or not entry.isConfigured:
                mask = np.zeros(
                    (self._hsvFrame.shape[ARRAY_FIRST_INDEX],
                     self._hsvFrame.shape[ARRAY_SECOND_INDEX]),
                    dtype=np.uint8,
                )
            else:
                lower: np.ndarray = np.array(
                    [entry.hMin, entry.sMin, entry.vMin], dtype=np.uint8
                )
                upper: np.ndarray = np.array(
                    [entry.hMax, entry.sMax, entry.vMax], dtype=np.uint8
                )
                mask = cv2.inRange(self._hsvFrame, lower, upper)
        preview: Image.Image = Image.fromarray(mask).resize(
            (MASK_DISPLAY_WIDTH, MASK_DISPLAY_HEIGHT), IMAGE_RESAMPLE_FILTER
        )
        self._maskPhoto = ImageTk.PhotoImage(preview)
        self._maskCanvas.delete(CANVAS_IMAGE_TAG)
        self._maskCanvas.create_image(
            NUMERIC_MIN,
            NUMERIC_MIN,
            anchor=tk.NW,
            image=self._maskPhoto,
            tags=CANVAS_IMAGE_TAG,
        )

    ## @brief 由当前界面状态构造一条标定记录
    #  @return 已去 A- 的货位标定记录
    #  @raises EdgeError ROI 或圆心不足时抛出
    def _buildCurrentRow(self) -> CalibrationRow:
        if self._roi is None:
            raise EdgeError(ErrorCode.CONFIG, "请先框选 ROI")
        if len(self._rings) != RING_COUNT:
            raise EdgeError(
                ErrorCode.CONFIG, f"需要 {RING_COUNT} 个色环圆心，当前 {len(self._rings)} 个"
            )
        if self._currentFrame is None:
            raise EdgeError(ErrorCode.CONFIG, "请先打开相机取一帧作为坐标基准")
        cameraIndex: int = int(self._cameraCombo.get())
        if cameraIndex < CAMERA_MIN or cameraIndex > len(self._cameraIndices):
            raise EdgeError(
                ErrorCode.CONFIG,
                f"配置 camera_indices 仅 {len(self._cameraIndices)} 路，第 {cameraIndex} 路不可用",
            )
        deviceIndex: int = self._cameraIndices[cameraIndex - CAMERA_MIN]
        return CalibrationRow(
            cameraIndex=cameraIndex,
            deviceIndex=deviceIndex,
            position=normalizePosition(self._positionVar.get()),
            roi=self._roi,
            rings=list(self._rings),
            referenceWidth=int(self._currentFrame.shape[ARRAY_SECOND_INDEX]),
            referenceHeight=int(self._currentFrame.shape[ARRAY_FIRST_INDEX]),
        )

    ## @brief 把当前货位标定结果加入待导出清单
    def _addCurrentRow(self) -> None:
        try:
            row: CalibrationRow = self._buildCurrentRow()
        except EdgeError as error:
            messagebox.showerror("加入清单失败", str(error))
            return
        self._calibrationRows.append(row)
        self._setStatus(
            f"已加入货位 {row.position}，当前清单 {len(self._calibrationRows)} 条"
        )

    ## @brief 清空当前 ROI、圆心与拖动状态
    def _clearCurrent(self) -> None:
        self._roi = None
        self._rings.clear()
        self._dragStart = None
        self._dragCurrent = None
        self._lastRingPoint = None
        self._setMode(MODE_ROI)
        self._drawOverlay()
        self._setStatus("当前 ROI 与色环已清空，已加入的清单不受影响")

    ## @brief 导出前弹确认框
    #  @param rowCount 待导出货位数
    #  @return True 表示用户确认写入
    def _confirmExport(self, rowCount: int) -> bool:
        return messagebox.askyesno(
            "导出确认",
            f"自检通过：{rowCount} 个货位、5 色环/货位、10 号 reserved。\n"
            f"即将写入：\n{GEOMETRY_PATH}\n{COLOR_PALETTE_PATH}\n确认继续？",
        )

    ## @brief 自检通过后写出 geometry.xml 与 color_palette.xml
    def _exportFiles(self) -> None:
        rows: list[CalibrationRow] = list(self._calibrationRows)
        if not rows and self._roi is not None and len(self._rings) == RING_COUNT:
            try:
                rows.append(self._buildCurrentRow())
            except EdgeError as error:
                messagebox.showerror("导出自检失败", str(error))
                return
        try:
            validateRows(rows, self._colorEntries)
        except EdgeError as error:
            messagebox.showerror("导出自检失败", str(error))
            return
        geometryRoot: ET.Element = buildGeometryXml(rows)
        paletteRoot: ET.Element = buildColorPaletteXml(self._colorEntries)
        try:
            verifyWithProductionLoaders(geometryRoot, paletteRoot)
        except (EdgeError, OSError) as error:
            messagebox.showerror(
                "导出自检失败", f"标定产物无法被生产加载，未写盘：{error}"
            )
            return
        if not self._confirmExport(len(rows)):
            self._setStatus("用户取消导出")
            return
        try:
            writeXmlFile(geometryRoot, GEOMETRY_PATH)
            writeXmlFile(paletteRoot, COLOR_PALETTE_PATH)
        except OSError as error:
            messagebox.showerror("写入失败", str(error))
            return
        self._setStatus(
            f"导出完成：{GEOMETRY_PATH.name}、{COLOR_PALETTE_PATH.name}（{len(rows)} 个货位）"
        )

    ## @brief 关闭窗口前释放相机
    def _onClose(self) -> None:
        if self._capture is not None:
            self._capture.release()
            self._capture = None
        self.destroy()


## @brief 启动 e3 标定软件
def runCalibrationApp() -> None:
    app: CalibrationApp = CalibrationApp(resolveConfigPath())
    app.mainloop()


if __name__ == "__main__":
    runCalibrationApp()
