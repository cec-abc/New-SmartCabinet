"""色环识别改造 e3 阶段标定软件：只读配置、实时取帧、框选 ROI、采样 HSV、自检并导出两张 XML。"""
from __future__ import annotations

import configparser
import math
import os
import re
import shutil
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
from edge.infra.mapping_loader import MappingItem, MappingLoader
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
## @brief 映射表输入路径（启动时读取 position→toolId）
MAPPING_PATH: Path = OUTPUT_DIR / "mapping.xml"
## @brief 几何默认基准尺寸（geometry.xml 缺失时的占位图尺寸）
DEFAULT_REFERENCE_WIDTH: int = 640
DEFAULT_REFERENCE_HEIGHT: int = 480
## @brief config.ini 节标题行匹配
CONFIG_SECTION_PATTERN: re.Pattern[str] = re.compile(r"^\s*\[([^\]]+)\]\s*$")

## @brief 配置节名：相机参数
USB_SECTION: str = "usb"
## @brief 配置节名：标定参数
CALIBRATION_SECTION: str = "calibration"
## @brief 配置键：相机设备索引列表
CAMERA_INDICES_KEY: str = "camera_indices"
## @brief 配置键：全局采集宽度（未配置逐路宽度的回退）
FRAME_WIDTH_KEY: str = "frame_width"
## @brief 配置键：全局采集高度（未配置逐路高度的回退）
FRAME_HEIGHT_KEY: str = "frame_height"
## @brief 逐路采集宽/高/FOURCC 键名前缀，后接路号 1~8
FRAME_WIDTH_KEY_PREFIX: str = "frame_width_"
FRAME_HEIGHT_KEY_PREFIX: str = "frame_height_"
FRAME_FOURCC_KEY_PREFIX: str = "frame_fourcc_"
## @brief 配置键：逐路定焦位置（逗号分隔 8 值，生产口径）
FOCUS_POSITIONS_KEY: str = "focus_positions"
## @brief 配置键：逐路变焦位置（逗号分隔 8 值，生产口径）
ZOOM_POSITIONS_KEY: str = "zoom_positions"
## @brief 标定参数配置键：圆心写入半径 / 采样半径 / 最小圆心间距 / 标记最小显示半径
RING_RADIUS_KEY: str = "ring_radius"
SAMPLE_RADIUS_KEY: str = "sample_radius"
MIN_RING_DISTANCE_KEY: str = "min_ring_distance"
MARKER_MIN_RADIUS_KEY: str = "marker_min_radius"
## @brief 配置文件编码
CONFIG_ENCODING: str = "UTF-8"
## @brief 配置写回备份后缀
CONFIG_BACKUP_SUFFIX: str = ".bak"
## @brief 采集尺寸上限（与几何 loader 坐标上限对齐）
FRAME_SIZE_MAX: int = 8192
## @brief 标定参数上限：圆心半径 / 采样半径 / 最小间距 / 标记半径
RING_PARAM_MAX: int = 256
## @brief 配置行匹配：键名前缀 + 路号 + 等号（保留原注释与顺序）
CONFIG_LINE_PATTERN: str = r"^(\s*{0}\s*=\s*).*?(\s*(?:[#;].*)?)$"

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
## @brief 色环圆心默认半径（圆心小、图大；可被 config.ini 覆盖）
RING_RADIUS_DEFAULT: int = 3
## @brief HSV 中值采样邻域半径（可被 config.ini 覆盖）
RING_SAMPLE_RADIUS: int = 1
## @brief 相邻圆心最小间距（按横纵方向判定；可被 config.ini 覆盖）
MIN_RING_DISTANCE: int = 6
## @brief 缩略后圆心最小显示半径（可被 config.ini 覆盖）
MARKER_MIN_RADIUS_DEFAULT: int = 2
## @brief 有效 ROI 的最小边长
MIN_ROI_SIZE: int = 10

## @brief FOURCC 默认（空串=驱动默认档）/ 下拉可选项
FOURCC_DEFAULT: str = ""
FOURCC_MJPG: str = "MJPG"
FOURCC_YUY2: str = "YUY2"
FOURCC_OPTIONS: tuple[str, ...] = (FOURCC_DEFAULT, FOURCC_MJPG, FOURCC_YUY2)
## @brief FOURCC 字符数
FOURCC_CHAR_COUNT: int = 4
## @brief 每字节位数（CAP_PROP_FOURCC 整数解码用）
BITS_PER_BYTE: int = 8
## @brief 单字节掩码（CAP_PROP_FOURCC 整数解码用）
BYTE_MASK: int = 255
## @brief 实际像素档位下拉项（显示文案, 采集宽, 采集高）；首档回退全局 config.ini
FRAME_PRESETS: tuple[tuple[str, int, int], ...] = (
    ("回退全局(0x0)", 0, 0),
    ("640 x 480", 640, 480),
    ("1280 x 720", 1280, 720),
    ("1920 x 1080", 1920, 1080),
    ("2592 x 1944", 2592, 1944),
    ("3840 x 2160 (4K)", 3840, 2160),
)
## @brief 回退全局档在 FRAME_PRESETS 中的下标
FRAME_PRESET_FALLBACK_INDEX: int = 0
## @brief 选中 4K 及以上档自动切 MJPG 的宽阈值
FOURCC_MJPG_WIDTH_MIN: int = 3840
## @brief 选中 4K 及以上档自动切 MJPG 的高阈值
FOURCC_MJPG_HEIGHT_MIN: int = 2160
## @brief 设备绝对焦点位置范围（与 CameraDevice 一致）
FOCUS_POSITION_MIN: float = 0.0
FOCUS_POSITION_MAX: float = 125.0
## @brief 设备绝对变焦位置范围（与 CameraDevice 一致）
ZOOM_POSITION_MIN: float = 0.0
ZOOM_POSITION_MAX: float = 1020.0
## @brief 定焦/变焦写入前的浮点容差
POSITION_EPSILON: float = 1e-9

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
## @brief 画布操作提示：缩放与平移
CANVAS_HINT: str = "滚轮缩放（以鼠标为中心）· 右键拖动平移"
## @brief 颜色表全局固定 10 色的界面明示
COLOR_TABLE_HINT: str = "颜色表为全局 10 色色卡，与货位号无关，HSV 区间固定后所有货位共用"
## @brief 未分配摄像头的货位分组名
UNASSIGNED_CAMERA_LABEL: str = "未分配"
## @brief 货位清单全部镜头筛选项
ALL_CAMERA_LABEL: str = "全部"
## @brief 货位清单列名
POSITION_COLUMNS: tuple[str, ...] = ("货位号", "工具编号", "是否已标定")
## @brief 货位清单列宽
POSITION_COLUMN_WIDTHS: tuple[int, ...] = (100, 130, 90)
## @brief 货位清单可见行数
POSITION_TREE_HEIGHT: int = 8
## @brief 标定状态文案
CALIBRATED_YES: str = "是"
CALIBRATED_NO: str = "否"

## @brief 主画面可视窗口宽（适配窗口的基准）
MAX_DISPLAY_WIDTH: int = 1600
## @brief 主画面可视窗口高（适配窗口的基准）
MAX_DISPLAY_HEIGHT: int = 900
## @brief 掩码预览宽
MASK_DISPLAY_WIDTH: int = 240
## @brief 掩码预览高
MASK_DISPLAY_HEIGHT: int = 180
## @brief 画面刷新周期（毫秒）
FRAME_LOOP_MS: int = 33
## @brief 窗口宽
WINDOW_WIDTH: int = 1920
## @brief 窗口高
WINDOW_HEIGHT: int = 1080
## @brief 窗口最大化状态串
WINDOW_STATE_ZOOMED: str = "zoomed"
## @brief 布局间距
PADDING: int = 8
## @brief 输入框宽度
ENTRY_WIDTH: int = 10
## @brief 下拉框宽度
COMBO_WIDTH: int = 8
## @brief 像素档位下拉框宽度（需容纳 3840 x 2160 (4K)）
PRESET_COMBO_WIDTH: int = 20
## @brief 状态栏换行宽度
STATUS_WRAP_LENGTH: int = 900
## @brief ROI 框线宽
OVERLAY_LINE_WIDTH: int = 2
## @brief 圆心编号文字相对圆心的固定偏移（独立于标记半径）
OVERLAY_TEXT_OFFSET: int = 12
## @brief 显示缩放上限（ROI 局部放大标点最多放大到 16 倍）
DISPLAY_SCALE_MAX: float = 16.0
## @brief 显示缩放下限（防止缩到 0）
DISPLAY_SCALE_MIN: float = 0.05
## @brief 滚轮放大/缩小倍率
ZOOM_IN_FACTOR: float = 1.25
ZOOM_OUT_FACTOR: float = 0.8
## @brief Windows 滚轮一格 delta / Linux 滚轮上下键号
WHEEL_DELTA_PER_NOTCH: int = 120
WHEEL_BUTTON_UP: int = 4
WHEEL_BUTTON_DOWN: int = 5
## @brief 缩放比例显示小数位
ZOOM_LABEL_DIGITS: int = 2
## @brief 显示尺寸下限
DISPLAY_MIN_SIZE: int = 1
## @brief 滚动位置合法区间
SCROLL_MIN: float = 0.0
SCROLL_MAX: float = 1.0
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
    ## @brief 采样/写入半径（来自 config.ini 的 ring_radius）
    radius: int
    ## @brief 对应颜色码（0~9）
    colorCode: int
    ## @brief 点选时的 HSV 采样建议值；仅供人工确认，不自动覆盖颜色表
    suggestedHsv: tuple[int, int, int] | None = None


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


## @brief 单路镜头配置：分辨率、FOURCC 与定焦/变焦
@dataclass
class CameraProfile:
    ## @brief 采集宽，0 表示驱动默认档
    frameWidth: int = NUMERIC_MIN
    ## @brief 采集高，0 表示驱动默认档
    frameHeight: int = NUMERIC_MIN
    ## @brief 视频编码四字符；空串表示驱动默认档
    frameFourcc: str = FOURCC_DEFAULT
    ## @brief 绝对焦点位置（0~125）
    focusPosition: float = FOCUS_POSITION_MIN
    ## @brief 绝对变焦位置（0~1020）
    zoomPosition: float = ZOOM_POSITION_MIN


## @brief 只读相机配置汇总：索引列表、全局回退与逐路配置
@dataclass
class CameraSettings:
    ## @brief 相机设备索引列表
    cameraIndices: list[int]
    ## @brief 全局采集宽（逐路未配置时的回退）
    frameWidth: int
    ## @brief 全局采集高（逐路未配置时的回退）
    frameHeight: int
    ## @brief 逐路镜头配置，键为路号 1~8
    profiles: dict[int, CameraProfile]


## @brief 标定参数：圆心半径、采样半径、最小圆心间距、标记最小显示半径
@dataclass
class CalibrationSettings:
    ## @brief 写入 geometry.xml 的圆心半径
    ringRadius: int = RING_RADIUS_DEFAULT
    ## @brief HSV 中值采样邻域半径
    sampleRadius: int = RING_SAMPLE_RADIUS
    ## @brief 相邻圆心最小间距
    minRingDistance: int = MIN_RING_DISTANCE
    ## @brief 圆心标记最小显示半径
    markerMinRadius: int = MARKER_MIN_RADIUS_DEFAULT


## @brief 货位清单条目：货位号、工具编号、所属相机路号
@dataclass
class PositionEntry:
    ## @brief 去 A- 的货位号
    position: str
    ## @brief 工具编号
    toolId: str
    ## @brief 所属相机路号；None 表示 geometry.xml 尚未分配
    cameraIndex: int | None


## @brief 求默认配置路径
#  @return edge/config/config.ini 路径
def resolveConfigPath() -> Path:
    return DEFAULT_CONFIG_PATH


## @brief 只读载入 ConfigParser；任何解析失败均按配置错误抛出
#  @param configPath 配置文件路径
#  @return ConfigParser 实例
#  @raises EdgeError 配置文件不可读时抛出
def loadConfigParser(configPath: Path) -> configparser.ConfigParser:
    parser = configparser.ConfigParser()
    if not parser.read(configPath, encoding=CONFIG_ENCODING):
        raise EdgeError(ErrorCode.CONFIG, f"只读配置失败：{configPath}")
    return parser


## @brief 读整数前先转 float 判有限（D-19），非法值回退到默认值并夹到闭区间
#  @param rawText 原始配置文本
#  @param fallback 非法时回退值
#  @param lowerBound 下界（含）
#  @param upperBound 上界（含）
#  @return 有限且落在闭区间的整数
def parseFiniteInt(rawText: str, fallback: int, lowerBound: int,
                   upperBound: int) -> int:
    text: str = rawText.strip()
    if not text:
        return fallback
    try:
        value: float = float(text)
    except ValueError:
        return fallback
    if not math.isfinite(value) or float(int(value)) != value:
        return fallback
    return clamp(int(value), lowerBound, upperBound)


## @brief 读浮点前先判有限（D-19），非法值回退到默认值并夹到闭区间
#  @param rawText 原始配置文本
#  @param fallback 非法时回退值
#  @param lowerBound 下界（含）
#  @param upperBound 上界（含）
#  @return 有限且落在闭区间的浮点数
def parseFiniteFloat(rawText: str, fallback: float, lowerBound: float,
                     upperBound: float) -> float:
    text: str = rawText.strip()
    if not text:
        return fallback
    try:
        value: float = float(text)
    except ValueError:
        return fallback
    if not math.isfinite(value):
        return fallback
    return max(lowerBound, min(upperBound, value))


## @brief 规范 FOURCC 文本：只接受空串或 4 个 ASCII 字符，其余按默认档处理
#  @param rawText 原始配置文本
#  @return 规范后的 FOURCC
def normalizeFourcc(rawText: str) -> str:
    fourcc: str = rawText.strip().upper()
    if not fourcc:
        return FOURCC_DEFAULT
    if len(fourcc) != FOURCC_CHAR_COUNT or not fourcc.isascii():
        return FOURCC_DEFAULT
    return fourcc


## @brief 读逗号分隔的逐路浮点配置（定焦/变焦）
#  @param rawText 原始配置文本
#  @param valueCount 期望路数
#  @param lowerBound 下界（含）
#  @param upperBound 上界（含）
#  @return 长度固定为 valueCount 的浮点列表
def parseOpticalValues(rawText: str, valueCount: int, lowerBound: float,
                       upperBound: float) -> list[float]:
    parts: list[str] = [part.strip() for part in rawText.split(",")]
    return [
        parseFiniteFloat(
            parts[index] if index < len(parts) else "",
            lowerBound, lowerBound, upperBound,
        )
        for index in range(valueCount)
    ]


## @brief 只读载入相机索引、全局回退档与逐路镜头配置
#  @param configPath 配置文件路径
#  @return 相机配置汇总
#  @raises EdgeError 配置文件不可读时抛出
def readCameraSettings(configPath: Path) -> CameraSettings:
    parser: configparser.ConfigParser = loadConfigParser(configPath)
    rawIndices: str = parser.get(USB_SECTION, CAMERA_INDICES_KEY, fallback="")
    cameraIndices: list[int] = [
        parsed for part in rawIndices.split(",")
        if (parsed := parseFiniteInt(part, -INDEX_STEP, CAMERA_MIN, CAMERA_MAX)) > NUMERIC_MIN
    ]
    if not cameraIndices:
        cameraIndices = list(DEFAULT_CAMERA_INDICES)
    frameWidth: int = parseFiniteInt(
        parser.get(USB_SECTION, FRAME_WIDTH_KEY, fallback=str(NUMERIC_MIN)),
        NUMERIC_MIN, NUMERIC_MIN, FRAME_SIZE_MAX,
    )
    frameHeight: int = parseFiniteInt(
        parser.get(USB_SECTION, FRAME_HEIGHT_KEY, fallback=str(NUMERIC_MIN)),
        NUMERIC_MIN, NUMERIC_MIN, FRAME_SIZE_MAX,
    )
    focusValues: list[float] = parseOpticalValues(
        parser.get(USB_SECTION, FOCUS_POSITIONS_KEY, fallback=""),
        CAMERA_MAX, FOCUS_POSITION_MIN, FOCUS_POSITION_MAX,
    )
    zoomValues: list[float] = parseOpticalValues(
        parser.get(USB_SECTION, ZOOM_POSITIONS_KEY, fallback=""),
        CAMERA_MAX, ZOOM_POSITION_MIN, ZOOM_POSITION_MAX,
    )
    profiles: dict[int, CameraProfile] = {}
    for cameraIndex in range(CAMERA_MIN, CAMERA_MAX + 1):
        perWidth: int = parseFiniteInt(
            parser.get(
                USB_SECTION, f"{FRAME_WIDTH_KEY_PREFIX}{cameraIndex}",
                fallback=str(NUMERIC_MIN),
            ),
            NUMERIC_MIN, NUMERIC_MIN, FRAME_SIZE_MAX,
        )
        perHeight: int = parseFiniteInt(
            parser.get(
                USB_SECTION, f"{FRAME_HEIGHT_KEY_PREFIX}{cameraIndex}",
                fallback=str(NUMERIC_MIN),
            ),
            NUMERIC_MIN, NUMERIC_MIN, FRAME_SIZE_MAX,
        )
        perFourcc: str = normalizeFourcc(
            parser.get(
                USB_SECTION, f"{FRAME_FOURCC_KEY_PREFIX}{cameraIndex}", fallback="",
            )
        )
        opticalIndex: int = cameraIndex - CAMERA_MIN
        profiles[cameraIndex] = CameraProfile(
            frameWidth=perWidth if perWidth > NUMERIC_MIN else frameWidth,
            frameHeight=perHeight if perHeight > NUMERIC_MIN else frameHeight,
            frameFourcc=perFourcc,
            focusPosition=focusValues[opticalIndex],
            zoomPosition=zoomValues[opticalIndex],
        )
    return CameraSettings(
        cameraIndices=cameraIndices,
        frameWidth=frameWidth,
        frameHeight=frameHeight,
        profiles=profiles,
    )


## @brief 只读标定参数（圆心半径/采样半径/最小间距/标记最小半径）
#  @param configPath 配置文件路径
#  @return 标定参数
#  @raises EdgeError 配置文件不可读时抛出
def readCalibrationSettings(configPath: Path) -> CalibrationSettings:
    parser: configparser.ConfigParser = loadConfigParser(configPath)
    return CalibrationSettings(
        ringRadius=parseFiniteInt(
            parser.get(CALIBRATION_SECTION, RING_RADIUS_KEY,
                       fallback=str(RING_RADIUS_DEFAULT)),
            RING_RADIUS_DEFAULT, INDEX_STEP, RING_PARAM_MAX,
        ),
        sampleRadius=parseFiniteInt(
            parser.get(CALIBRATION_SECTION, SAMPLE_RADIUS_KEY,
                       fallback=str(RING_SAMPLE_RADIUS)),
            RING_SAMPLE_RADIUS, INDEX_STEP, RING_PARAM_MAX,
        ),
        minRingDistance=parseFiniteInt(
            parser.get(CALIBRATION_SECTION, MIN_RING_DISTANCE_KEY,
                       fallback=str(MIN_RING_DISTANCE)),
            MIN_RING_DISTANCE, INDEX_STEP, RING_PARAM_MAX,
        ),
        markerMinRadius=parseFiniteInt(
            parser.get(CALIBRATION_SECTION, MARKER_MIN_RADIUS_KEY,
                       fallback=str(MARKER_MIN_RADIUS_DEFAULT)),
            MARKER_MIN_RADIUS_DEFAULT, INDEX_STEP, RING_PARAM_MAX,
        ),
    )


## @brief 按平台选 OpenCV 取帧后端
#  @return cv2 后端枚举值；Windows 用 CAP_DSHOW，Linux 用 CAP_V4L2
def resolveCaptureBackend() -> int:
    if os.name == "nt":
        return int(getattr(cv2, BACKEND_WINDOWS, BACKEND_FALLBACK))
    return int(getattr(cv2, BACKEND_LINUX, BACKEND_FALLBACK))


## @brief 按 CameraDevice 同款顺序下发分辨率与 FOURCC：先宽高再 FOURCC
#  @param capture OpenCV 采集句柄
#  @param frameWidth 采集宽，0 表示不设置
#  @param frameHeight 采集高，0 表示不设置
#  @param frameFourcc 视频编码四字符，空串表示不设置
def applyFrameSettings(capture: Any, frameWidth: int, frameHeight: int,
                       frameFourcc: str) -> None:
    if math.isfinite(frameWidth) and frameWidth > NUMERIC_MIN:
        capture.set(cv2.CAP_PROP_FRAME_WIDTH, frameWidth)
    if math.isfinite(frameHeight) and frameHeight > NUMERIC_MIN:
        capture.set(cv2.CAP_PROP_FRAME_HEIGHT, frameHeight)
    if normalizeFourcc(frameFourcc):
        fourccCode: int = int(cv2.VideoWriter_fourcc(*normalizeFourcc(frameFourcc)))
        capture.set(cv2.CAP_PROP_FOURCC, fourccCode)


## @brief 下发定焦/变焦：先关自动对焦，再焦点，再变焦
#  @param capture OpenCV 采集句柄
#  @param focusPosition 绝对焦点位置（0~125）
#  @param zoomPosition 绝对变焦位置（0~1020）
#  @return 是否成功下发变焦（图像处理库缺 CAP_PROP_ZOOM 时返回 False）
def applyFocusZoom(capture: Any, focusPosition: float, zoomPosition: float) -> bool:
    focusValue: float = parseFiniteFloat(
        str(focusPosition), FOCUS_POSITION_MIN, FOCUS_POSITION_MIN, FOCUS_POSITION_MAX,
    )
    zoomValue: float = parseFiniteFloat(
        str(zoomPosition), ZOOM_POSITION_MIN, ZOOM_POSITION_MIN, ZOOM_POSITION_MAX,
    )
    autoFocusProperty: Any = getattr(cv2, "CAP_PROP_AUTOFOCUS", None)
    if autoFocusProperty is not None:
        capture.set(int(autoFocusProperty), 0.0)
    focusProperty: int = int(
        getattr(cv2, "CAP_PROP_FOCUS_ABSOLUTE", getattr(cv2, "CAP_PROP_FOCUS", 0))
    )
    capture.set(focusProperty, focusValue)
    zoomProperty: Any = getattr(cv2, "CAP_PROP_ZOOM", None)
    if zoomProperty is None:
        return False
    capture.set(int(zoomProperty), zoomValue)
    return True


## @brief 打开相机设备并按 CameraDevice 顺序设置分辨率与 FOURCC
#  @param deviceIndex 配置映射出的真实设备索引
#  @param frameWidth 采集宽，0 表示不设置
#  @param frameHeight 采集高，0 表示不设置
#  @param frameFourcc 视频编码四字符，空串表示不设置
#  @return OpenCV 采集句柄
#  @raises EdgeError 设备打不开时抛出
def openCamera(deviceIndex: int, frameWidth: int, frameHeight: int,
               frameFourcc: str = FOURCC_DEFAULT) -> Any:
    capture: Any = cv2.VideoCapture(deviceIndex, resolveCaptureBackend())
    if not capture.isOpened():
        capture.release()
        raise EdgeError(ErrorCode.CAPTURE, f"相机设备索引 {deviceIndex} 打开失败")
    applyFrameSettings(capture, frameWidth, frameHeight, frameFourcc)
    return capture


## @brief 把 CAP_PROP_FOURCC 读出的整数还原为四字符编码文本
#  @param fourccCode 采集库返回的 FOURCC 整数
#  @return 四个 ASCII 字符组成的编码（如 MJPG）；无有效编码时返回空串
def decodeFourcc(fourccCode: int) -> str:
    return "".join(
        chr((fourccCode >> (BITS_PER_BYTE * shift)) & BYTE_MASK)
        for shift in range(FOURCC_CHAR_COUNT)
    )


## @brief 回读采集句柄当前实际生效的采集档位（驱动可能取最接近档位）
#  @param capture OpenCV 采集句柄
#  @return （实际宽, 实际高, 实际 FOURCC 文本）
def readCaptureProfile(capture: Any) -> tuple[int, int, str]:
    rawWidth: float = float(capture.get(cv2.CAP_PROP_FRAME_WIDTH))
    rawHeight: float = float(capture.get(cv2.CAP_PROP_FRAME_HEIGHT))
    rawFourcc: float = float(capture.get(cv2.CAP_PROP_FOURCC))
    width: int = (
        int(rawWidth) if math.isfinite(rawWidth) and rawWidth > NUMERIC_MIN
        else NUMERIC_MIN
    )
    height: int = (
        int(rawHeight) if math.isfinite(rawHeight) and rawHeight > NUMERIC_MIN
        else NUMERIC_MIN
    )
    fourcc: str = (
        decodeFourcc(int(rawFourcc))
        if math.isfinite(rawFourcc) and rawFourcc > NUMERIC_MIN
        else FOURCC_DEFAULT
    )
    return (width, height, fourcc)


## @brief 逐行替换 config.ini 指定键值并保留原注释与行序；缺键时补到对应节末尾
#  @param lines 原始文件行（含行尾）
#  @param updates 键为 "节.键"，值为写入文本
#  @return 更新后的文件行
def rewriteConfigLines(lines: list[str], updates: dict[str, str]) -> list[str]:
    text: str = "".join(lines)
    newline: str = "\r\n" if "\r\n" in text else "\n"
    section: str = ""
    sectionRanges: dict[str, tuple[int, int]] = {}
    sectionStarts: dict[str, int] = {}
    rewritten: list[str] = []
    seen: set[str] = set()
    for lineIndex, line in enumerate(lines):
        body: str = line.rstrip("\r\n")
        suffix: str = line[len(body):]
        sectionMatch: re.Match[str] | None = CONFIG_SECTION_PATTERN.match(body)
        if sectionMatch is not None:
            if section and section not in sectionRanges:
                sectionRanges[section] = (sectionStarts[section], lineIndex)
            section = sectionMatch.group(INDEX_STEP)
            sectionStarts[section] = lineIndex
        replaced: bool = False
        for compoundKey, value in updates.items():
            updateSection, key = compoundKey.split(".", INDEX_STEP)
            if updateSection != section:
                continue
            pattern: re.Pattern[str] = re.compile(
                CONFIG_LINE_PATTERN.format(re.escape(key))
            )
            match: re.Match[str] | None = pattern.match(body)
            if match is None:
                continue
            prefix: str = match.group(INDEX_STEP)
            if not prefix.endswith(" "):
                prefix = f"{prefix} "
            comment: str = match.group(ARRAY_THIRD_INDEX)
            if comment and not comment.startswith(" "):
                comment = f" {comment}"
            rewritten.append(f"{prefix}{value}{comment}{suffix}")
            seen.add(compoundKey)
            replaced = True
            break
        if not replaced:
            rewritten.append(line)
    if section and section not in sectionRanges:
        sectionRanges[section] = (sectionStarts[section], len(lines))
    insertions: dict[int, list[str]] = {}
    for compoundKey, value in updates.items():
        if compoundKey in seen:
            continue
        updateSection, key = compoundKey.split(".", INDEX_STEP)
        insertionLine: str = f"{key} = {value}{newline}"
        if updateSection in sectionRanges:
            insertionIndex: int = sectionRanges[updateSection][ARRAY_SECOND_INDEX]
        else:
            insertionIndex = len(lines)
            insertions.setdefault(insertionIndex, []).append(
                f"[{updateSection}]{newline}"
            )
        insertions.setdefault(insertionIndex, []).append(insertionLine)
    result: list[str] = []
    for lineIndex, line in enumerate(rewritten):
        for extra in insertions.get(lineIndex, []):
            result.append(extra)
        result.append(line)
    for extra in insertions.get(len(rewritten), []):
        result.append(extra)
    return result


## @brief 备份并写回 config.ini；写后重新读回确认每一项值一致
#  @param configPath 配置文件路径
#  @param updates 键为 "节.键"，值为写入文本
#  @raises EdgeError 备份、写盘或回读校验失败时抛出
def writeConfigValues(configPath: Path, updates: dict[str, str]) -> None:
    if not updates:
        return
    backupPath: Path = configPath.with_name(configPath.name + CONFIG_BACKUP_SUFFIX)
    try:
        shutil.copy2(configPath, backupPath)
        originalLines: list[str] = configPath.read_text(
            encoding=CONFIG_ENCODING
        ).splitlines(keepends=True)
        configPath.write_text(
            "".join(rewriteConfigLines(originalLines, updates)), encoding=CONFIG_ENCODING
        )
    except OSError as error:
        raise EdgeError(ErrorCode.CONFIG, f"config.ini 写回失败：{error}") from error
    verifyConfigValues(configPath, updates)


## @brief 写后回读校验：用支持行内注释的 ConfigParser 逐项比对
#  @param configPath 配置文件路径
#  @param updates 键为 "节.键"，值为期望文本
#  @raises EdgeError 任一项回读不一致时抛出
def verifyConfigValues(configPath: Path, updates: dict[str, str]) -> None:
    parser = configparser.ConfigParser(inline_comment_prefixes=("#", ";"))
    if not parser.read(configPath, encoding=CONFIG_ENCODING):
        raise EdgeError(ErrorCode.CONFIG, f"config.ini 回读失败：{configPath}")
    for compoundKey, expected in updates.items():
        section, key = compoundKey.split(".", INDEX_STEP)
        actual: str | None = parser.get(section, key, fallback=None)
        if actual is None or actual.strip() != expected.strip():
            raise EdgeError(
                ErrorCode.CONFIG,
                f"config.ini 回读校验失败：{section}.{key} 期望 {expected!r}，实得 {actual!r}",
            )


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


## @brief 把浮点数夹到闭区间
#  @param value 待处理浮点
#  @param lowerBound 下限
#  @param upperBound 上限
#  @return 夹取后的浮点数
def clampFloat(value: float, lowerBound: float, upperBound: float) -> float:
    return max(lowerBound, min(upperBound, value))


## @brief 按采集宽高精确反查像素档位下拉下标，查不到回退全局档
#  @param width 采集宽
#  @param height 采集高
#  @return FRAME_PRESETS 中匹配项下标，未匹配回 FRAME_PRESET_FALLBACK_INDEX
def findFramePresetIndex(width: int, height: int) -> int:
    for index, (_label, presetWidth, presetHeight) in enumerate(FRAME_PRESETS):
        if presetWidth == width and presetHeight == height:
            return index
    return FRAME_PRESET_FALLBACK_INDEX


## @brief 判断所选档位是否为 4K 及以上（需自动切 MJPG）
#  @param width 采集宽
#  @param height 采集高
#  @return True 表示宽高均达到 4K 阈值
def framePresetNeedsMjpg(width: int, height: int) -> bool:
    return width >= FOURCC_MJPG_WIDTH_MIN and height >= FOURCC_MJPG_HEIGHT_MIN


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
#  @param sampleRadius 采样邻域半径（来自 config.ini 的 sample_radius）
#  @return （H 中值, S 中值, V 中值）
#  @raises EdgeError 圆心越界或邻域为空时抛出
def sampleMedianHsv(hsvFrame: np.ndarray, cx: int, cy: int,
                    sampleRadius: int = RING_SAMPLE_RADIUS) -> tuple[int, int, int]:
    height: int = int(hsvFrame.shape[ARRAY_FIRST_INDEX])
    width: int = int(hsvFrame.shape[ARRAY_SECOND_INDEX])
    if cx < NUMERIC_MIN or cx >= width or cy < NUMERIC_MIN or cy >= height:
        raise EdgeError(ErrorCode.CONFIG, f"采样点越界：({cx}, {cy})")
    safeRadius: int = parseFiniteInt(
        str(sampleRadius), RING_SAMPLE_RADIUS, NUMERIC_MIN, RING_PARAM_MAX
    )
    x1: int = max(NUMERIC_MIN, cx - safeRadius)
    y1: int = max(NUMERIC_MIN, cy - safeRadius)
    x2: int = min(width - PIXEL_SPAN, cx + safeRadius)
    y2: int = min(height - PIXEL_SPAN, cy + safeRadius)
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
        self._cameraSettings: CameraSettings = readCameraSettings(configPath)
        self._cameraIndices: list[int] = self._cameraSettings.cameraIndices
        self._frameWidth: int = self._cameraSettings.frameWidth
        self._frameHeight: int = self._cameraSettings.frameHeight
        self._cameraProfiles: dict[int, CameraProfile] = dict(
            self._cameraSettings.profiles
        )
        self._calibrationSettings: CalibrationSettings = readCalibrationSettings(
            configPath
        )
        self._capture: Any | None = None
        self._openCameraIndex: int | None = None
        self._currentFrame: np.ndarray | None = None
        self._hsvFrame: np.ndarray | None = None
        self._photoImage: ImageTk.PhotoImage | None = None
        self._maskPhoto: ImageTk.PhotoImage | None = None
        self._displayScale: float = DISPLAY_SCALE_MAX
        self._userZoomed: bool = False
        self._displayWidth: int = MAX_DISPLAY_WIDTH
        self._displayHeight: int = MAX_DISPLAY_HEIGHT
        ## @brief 当前显示源图尺寸（全图态=原图，放大态=ROI 裁剪图）
        self._viewWidth: int = DEFAULT_REFERENCE_WIDTH
        self._viewHeight: int = DEFAULT_REFERENCE_HEIGHT
        ## @brief 当前显示源 PIL 图缓存，供滚轮重绘复用
        self._displaySourceImage: Image.Image | None = None
        ## @brief 是否处于 ROI 局部放大标点态
        self._roiZoomActive: bool = False
        ## @brief 放大态 ROI 左上角原图坐标（坐标反算原点）
        self._roiZoomOrigin: tuple[int, int] = (NUMERIC_MIN, NUMERIC_MIN)
        ## @brief 进入放大态时 ROI 填满画布的基准比例
        self._roiZoomScale: float = DISPLAY_SCALE_MAX
        self._referenceWidth: int = DEFAULT_REFERENCE_WIDTH
        self._referenceHeight: int = DEFAULT_REFERENCE_HEIGHT
        self._mode: str = MODE_ROI
        self._roi: tuple[int, int, int, int] | None = None
        self._rings: list[RingPoint] = []
        self._dragStart: tuple[int, int] | None = None
        self._dragCurrent: tuple[int, int] | None = None
        self._lastRingPoint: tuple[int, int] | None = None
        self._panStart: tuple[int, int] | None = None
        self._calibrationRows: list[CalibrationRow] = []
        self._positionEntries: list[PositionEntry] = []
        self._selectedRowPosition: str | None = None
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
        self._zoomVar: tk.StringVar = tk.StringVar(value=self._formatZoomLabel())
        self._ringRadiusVar: tk.StringVar = tk.StringVar(
            value=str(self._calibrationSettings.ringRadius)
        )
        self._sampleRadiusVar: tk.StringVar = tk.StringVar(
            value=str(self._calibrationSettings.sampleRadius)
        )
        self._minRingDistanceVar: tk.StringVar = tk.StringVar(
            value=str(self._calibrationSettings.minRingDistance)
        )
        self._markerMinRadiusVar: tk.StringVar = tk.StringVar(
            value=str(self._calibrationSettings.markerMinRadius)
        )
        self._lensWidthVar: tk.StringVar = tk.StringVar(value=str(NUMERIC_MIN))
        self._lensHeightVar: tk.StringVar = tk.StringVar(value=str(NUMERIC_MIN))
        self._lensFocusVar: tk.StringVar = tk.StringVar(value=str(FOCUS_POSITION_MIN))
        self._lensZoomVar: tk.StringVar = tk.StringVar(value=str(ZOOM_POSITION_MIN))
        self._lensFourccVar: tk.StringVar = tk.StringVar(value=FOURCC_DEFAULT)
        self._positionFilterVar: tk.StringVar = tk.StringVar(value=ALL_CAMERA_LABEL)
        self.title(f"色环标定软件 e3（只读 {configPath.name}）")
        self.geometry(f"{WINDOW_WIDTH}x{WINDOW_HEIGHT}")
        try:
            self.state(WINDOW_STATE_ZOOMED)
        except tk.TclError:
            pass
        self._buildLayout()
        self._loadPositionList()
        self._syncLensInputs(CAMERA_MIN)
        self.protocol("WM_DELETE_WINDOW", self._onClose)
        self.after(FRAME_LOOP_MS, self._updateFrame)

    ## @brief 格式化缩放比例标签文本
    #  @return 缩放比例文本
    def _formatZoomLabel(self) -> str:
        return f"缩放比例 {self._displayScale:.{ZOOM_LABEL_DIGITS}f}:1"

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
        self._buildPositionPanel(leftFrame)
        self._buildCanvasPanel(leftFrame)
        self._buildLensPanel(rightFrame)
        self._buildParamPanel(rightFrame)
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
        self._cameraCombo.bind("<<ComboboxSelected>>", self._onCameraSelected)
        ttk.Button(
            cameraFrame, text="打开相机", command=self._openCamera
        ).pack(side=tk.LEFT, padx=PADDING)
        ttk.Button(
            cameraFrame, text="关闭相机", command=self._closeCamera
        ).pack(side=tk.LEFT, padx=PADDING)
        ttk.Label(
            cameraFrame,
            text=f"配置映射：{self._cameraIndices}；全局回退档：{self._frameWidth}x{self._frameHeight}（0=驱动默认）",
        ).pack(side=tk.LEFT, padx=PADDING)

    ## @brief 搭建货位清单区（mapping.xml 驱动，按几何归属镜头分组）
    #  @param parent 父容器
    def _buildPositionPanel(self, parent: ttk.Frame) -> None:
        positionFrame: ttk.LabelFrame = ttk.LabelFrame(
            parent, text="货位清单（mapping.xml 驱动）", padding=PADDING
        )
        positionFrame.pack(fill=tk.X)
        filterRow: ttk.Frame = ttk.Frame(positionFrame)
        filterRow.pack(fill=tk.X)
        ttk.Label(filterRow, text="镜头分组").pack(side=tk.LEFT, padx=PADDING)
        cameraLabels: list[str] = [
            ALL_CAMERA_LABEL, UNASSIGNED_CAMERA_LABEL,
            *[f"CAM{index}" for index in DEFAULT_CAMERA_INDICES],
        ]
        self._positionFilterCombo: ttk.Combobox = ttk.Combobox(
            filterRow, values=cameraLabels, state="readonly", width=COMBO_WIDTH
        )
        self._positionFilterCombo.current(DEFAULT_CAMERA_SELECTION_INDEX)
        self._positionFilterCombo.pack(side=tk.LEFT, padx=PADDING)
        self._positionFilterCombo.bind("<<ComboboxSelected>>", self._onPositionFilterChanged)
        ttk.Button(
            filterRow, text="刷新清单", command=self._loadPositionList
        ).pack(side=tk.LEFT, padx=PADDING)
        treeFrame: ttk.Frame = ttk.Frame(positionFrame)
        treeFrame.pack(fill=tk.X)
        self._positionTree: ttk.Treeview = ttk.Treeview(
            treeFrame, columns=POSITION_COLUMNS, show="headings", height=POSITION_TREE_HEIGHT,
        )
        for columnName, columnWidth in zip(POSITION_COLUMNS, POSITION_COLUMN_WIDTHS):
            self._positionTree.heading(columnName, text=columnName)
            self._positionTree.column(columnName, width=columnWidth, anchor=tk.W)
        treeScroll: ttk.Scrollbar = ttk.Scrollbar(
            treeFrame, orient=tk.VERTICAL, command=self._positionTree.yview
        )
        self._positionTree.configure(yscrollcommand=treeScroll.set)
        self._positionTree.pack(side=tk.LEFT, fill=tk.X, expand=True)
        treeScroll.pack(side=tk.RIGHT, fill=tk.Y)
        self._positionTree.bind("<<TreeviewSelect>>", self._onPositionSelected)

    ## @brief 搭建主画面区：带滚动条的 Frame+Canvas，尺寸随缩放变化
    #  @param parent 父容器
    def _buildCanvasPanel(self, parent: ttk.Frame) -> None:
        canvasFrame: ttk.LabelFrame = ttk.LabelFrame(
            parent, text="实时画面（单路原图，坐标基准）", padding=PADDING
        )
        canvasFrame.pack(fill=tk.BOTH, expand=True, pady=PADDING)
        ttk.Label(canvasFrame, text=CANVAS_HINT).pack(fill=tk.X)
        ttk.Label(canvasFrame, textvariable=self._zoomVar).pack(fill=tk.X)
        canvasContainer: ttk.Frame = ttk.Frame(canvasFrame)
        canvasContainer.pack(fill=tk.BOTH, expand=True)
        self._canvas: tk.Canvas = tk.Canvas(
            canvasContainer,
            width=MAX_DISPLAY_WIDTH,
            height=MAX_DISPLAY_HEIGHT,
            bg=CANVAS_BG,
            highlightthickness=0,
        )
        self._canvasScrollX: ttk.Scrollbar = ttk.Scrollbar(
            canvasContainer, orient=tk.HORIZONTAL, command=self._canvas.xview
        )
        self._canvasScrollY: ttk.Scrollbar = ttk.Scrollbar(
            canvasContainer, orient=tk.VERTICAL, command=self._canvas.yview
        )
        self._canvas.configure(
            xscrollcommand=self._canvasScrollX.set,
            yscrollcommand=self._canvasScrollY.set,
        )
        self._canvas.grid(row=0, column=0, sticky=tk.NW)
        self._canvasScrollX.grid(row=1, column=0, sticky=tk.EW)
        self._canvasScrollY.grid(row=0, column=1, sticky=tk.NS)
        canvasContainer.grid_rowconfigure(INDEX_STEP, weight=NUMERIC_MIN)
        canvasContainer.grid_columnconfigure(INDEX_STEP, weight=INDEX_STEP)
        self._canvas.bind("<ButtonPress-1>", self._onMouseDown)
        self._canvas.bind("<B1-Motion>", self._onMouseMove)
        self._canvas.bind("<ButtonRelease-1>", self._onMouseUp)
        self._canvas.bind("<ButtonPress-3>", self._onPanStart)
        self._canvas.bind("<B3-Motion>", self._onPanMove)
        self._canvas.bind("<ButtonRelease-3>", self._onPanEnd)
        self._canvas.bind("<MouseWheel>", self._onMouseWheel)
        self._canvas.bind("<Button-4>", self._onMouseWheel)
        self._canvas.bind("<Button-5>", self._onMouseWheel)

    ## @brief 搭建镜头配置区：逐路分辨率/FOURCC 与定焦/变焦
    #  @param parent 父容器
    def _buildLensPanel(self, parent: ttk.Frame) -> None:
        lensFrame: ttk.LabelFrame = ttk.LabelFrame(
            parent, text="镜头配置（逐路）", padding=PADDING
        )
        lensFrame.pack(fill=tk.X)
        self._lensCameraCombo: ttk.Combobox = ttk.Combobox(
            lensFrame,
            values=[str(index) for index in DEFAULT_CAMERA_INDICES],
            state="readonly",
            width=COMBO_WIDTH,
        )
        self._lensCameraCombo.current(DEFAULT_CAMERA_SELECTION_INDEX)
        self._lensCameraCombo.pack(fill=tk.X)
        self._lensCameraCombo.bind("<<ComboboxSelected>>", self._onLensCameraSelected)
        ttk.Label(lensFrame, text="实际像素档位（下拉选择）").pack(fill=tk.X)
        self._lensPresetCombo: ttk.Combobox = ttk.Combobox(
            lensFrame,
            values=[presetLabel for presetLabel, _width, _height in FRAME_PRESETS],
            state="readonly",
            width=PRESET_COMBO_WIDTH,
        )
        self._lensPresetCombo.current(FRAME_PRESET_FALLBACK_INDEX)
        self._lensPresetCombo.pack(fill=tk.X)
        self._lensPresetCombo.bind("<<ComboboxSelected>>", self._onLensPresetSelected)
        for labelText, variable in (
            ("焦点 0~125", self._lensFocusVar),
            ("变焦 0~1020", self._lensZoomVar),
        ):
            ttk.Label(lensFrame, text=labelText).pack(fill=tk.X)
            ttk.Entry(lensFrame, textvariable=variable, width=ENTRY_WIDTH).pack(fill=tk.X)
        ttk.Label(lensFrame, text="FOURCC（4K 需 MJPG）").pack(fill=tk.X)
        self._lensFourccCombo: ttk.Combobox = ttk.Combobox(
            lensFrame, values=FOURCC_OPTIONS, state="readonly", width=COMBO_WIDTH
        )
        self._lensFourccCombo.current(DEFAULT_CAMERA_SELECTION_INDEX)
        self._lensFourccCombo.pack(fill=tk.X)
        ttk.Button(
            lensFrame, text="应用到预览", command=self._applyLensToPreview
        ).pack(fill=tk.X, pady=PADDING)
        ttk.Button(
            lensFrame, text="保存到配置", command=self._saveCameraConfig
        ).pack(fill=tk.X, pady=PADDING)
        ttk.Label(
            lensFrame,
            text="实测档位：640x480 / 1280x720 / 1920x1080 / 2592x1944 / 3840x2160",
            wraplength=STATUS_WRAP_LENGTH,
        ).pack(fill=tk.X)

    ## @brief 搭建标定参数区：圆心半径/采样半径/最小间距/标记最小半径
    #  @param parent 父容器
    def _buildParamPanel(self, parent: ttk.Frame) -> None:
        paramFrame: ttk.LabelFrame = ttk.LabelFrame(
            parent, text="标定参数（圆心小、图大）", padding=PADDING
        )
        paramFrame.pack(fill=tk.X)
        paramFields: tuple[tuple[str, tk.StringVar], ...] = (
            ("圆心半径 ring_radius", self._ringRadiusVar),
            ("采样半径 sample_radius", self._sampleRadiusVar),
            ("最小间距 min_ring_distance", self._minRingDistanceVar),
            ("标记下限 marker_min_radius", self._markerMinRadiusVar),
        )
        for labelText, variable in paramFields:
            ttk.Label(paramFrame, text=labelText).pack(fill=tk.X)
            ttk.Entry(paramFrame, textvariable=variable, width=ENTRY_WIDTH).pack(fill=tk.X)
        ttk.Button(
            paramFrame, text="应用标定参数", command=self._applyCalibrationParams
        ).pack(fill=tk.X, pady=PADDING)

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
        ttk.Button(
            controlFrame,
            text="返回全图（退出 ROI 放大）",
            command=self._exitRoiZoom,
        ).pack(fill=tk.X, pady=PADDING)
        ttk.Label(controlFrame, text="货位号（可填 A-01-01，导出自动去 A-）").pack(
            fill=tk.X
        )
        ttk.Entry(controlFrame, textvariable=self._positionVar, width=ENTRY_WIDTH).pack(
            fill=tk.X
        )
        ttk.Button(
            controlFrame, text="手填货号加入", command=self._addCurrentRow
        ).pack(fill=tk.X, pady=PADDING)
        ttk.Button(
            controlFrame, text="更新该货位", command=self._updateCurrentPosition
        ).pack(fill=tk.X, pady=PADDING)
        ttk.Button(
            controlFrame, text="删除该货位", command=self._deleteCurrentPosition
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
        ttk.Label(
            colorFrame, text=COLOR_TABLE_HINT, wraplength=STATUS_WRAP_LENGTH
        ).pack(fill=tk.X)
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
            colorFrame,
            text="用采样值更新该色号区间",
            command=self._resampleSelectedCode,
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
        profile: CameraProfile = self._cameraProfiles[cameraIndex]
        try:
            self._capture = openCamera(
                deviceIndex, profile.frameWidth, profile.frameHeight,
                profile.frameFourcc,
            )
            applyFocusZoom(
                self._capture, profile.focusPosition, profile.zoomPosition
            )
        except EdgeError as error:
            self._setStatus(str(error))
            return
        self._openCameraIndex = cameraIndex
        self._exitRoiZoom(redraw=False)
        self._syncLensInputs(cameraIndex)
        self._setStatus(
            f"已打开 CAM{cameraIndex}（设备索引 {deviceIndex}，"
            f"档位 {profile.frameWidth}x{profile.frameHeight} {profile.frameFourcc or '默认'}）；"
            f"{PRODUCTION_WARNING}"
        )

    ## @brief 关闭当前相机并释放句柄
    def _closeCamera(self) -> None:
        if self._capture is None:
            self._setStatus("相机未打开")
            return
        self._capture.release()
        self._capture = None
        self._openCameraIndex = None
        self._currentFrame = None
        self._hsvFrame = None
        self._exitRoiZoom(redraw=False)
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

    ## @brief 把当前帧缩放显示到带滚动条的主画布；放大态显示 ROI 裁剪图
    #  @param frame 当前 BGR 帧
    def _renderFrameOnCanvas(self, frame: np.ndarray) -> None:
        frameHeight: int = int(frame.shape[ARRAY_FIRST_INDEX])
        frameWidth: int = int(frame.shape[ARRAY_SECOND_INDEX])
        self._referenceWidth = frameWidth
        self._referenceHeight = frameHeight
        sourceFrame: np.ndarray = frame
        if self._roiZoomActive:
            if self._roi is None:
                self._exitRoiZoom(redraw=False)
            else:
                sourceFrame = self._cropRoiFrame(frame, self._roi)
        if self._roiZoomActive:
            self._viewWidth = int(sourceFrame.shape[ARRAY_SECOND_INDEX])
            self._viewHeight = int(sourceFrame.shape[ARRAY_FIRST_INDEX])
        else:
            self._viewWidth = frameWidth
            self._viewHeight = frameHeight
            if not self._userZoomed:
                self._displayScale = self._fitScale(self._viewWidth, self._viewHeight)
        rgbFrame: np.ndarray = cv2.cvtColor(sourceFrame, cv2.COLOR_BGR2RGB)
        image: Image.Image = Image.fromarray(rgbFrame)
        self._displaySourceImage = image
        self._applyDisplayedImage(image)

    ## @brief 按 ROI 四角点从原帧裁剪子图（坐标夹到帧边界）
    #  @param frame 原图 BGR 帧
    #  @param roi 原图 ROI 四角点
    #  @return ROI 子图
    def _cropRoiFrame(self, frame: np.ndarray, roi: tuple[int, int, int, int]) -> np.ndarray:
        frameHeight: int = int(frame.shape[ARRAY_FIRST_INDEX])
        frameWidth: int = int(frame.shape[ARRAY_SECOND_INDEX])
        rawX1, rawY1, rawX2, rawY2 = roi
        cropX1: int = clamp(rawX1, NUMERIC_MIN, frameWidth)
        cropX2: int = clamp(max(rawX2, cropX1), NUMERIC_MIN, frameWidth)
        cropY1: int = clamp(rawY1, NUMERIC_MIN, frameHeight)
        cropY2: int = clamp(max(rawY2, cropY1), NUMERIC_MIN, frameHeight)
        cropX2 = max(cropX2, cropX1 + DISPLAY_MIN_SIZE)
        cropY2 = max(cropY2, cropY1 + DISPLAY_MIN_SIZE)
        return frame[cropY1:cropY2, cropX1:cropX2]

    ## @brief 框完 ROI 后进入局部放大标点态：裁剪 ROI 并放大到填满主画布
    #  @param roi 原图 ROI 四角点
    def _enterRoiZoom(self, roi: tuple[int, int, int, int]) -> None:
        frame: np.ndarray | None = self._currentFrame
        if frame is None:
            return
        frameHeight: int = int(frame.shape[ARRAY_FIRST_INDEX])
        frameWidth: int = int(frame.shape[ARRAY_SECOND_INDEX])
        rawX1, rawY1, rawX2, rawY2 = roi
        x1: int = clamp(rawX1, NUMERIC_MIN, frameWidth)
        x2: int = clamp(max(rawX2, x1), NUMERIC_MIN, frameWidth)
        y1: int = clamp(rawY1, NUMERIC_MIN, frameHeight)
        y2: int = clamp(max(rawY2, y1), NUMERIC_MIN, frameHeight)
        x2 = max(x2, x1 + DISPLAY_MIN_SIZE)
        y2 = max(y2, y1 + DISPLAY_MIN_SIZE)
        clampedRoi: tuple[int, int, int, int] = (x1, y1, x2, y2)
        self._roi = clampedRoi
        roiWidth: int = max(DISPLAY_MIN_SIZE, x2 - x1)
        roiHeight: int = max(DISPLAY_MIN_SIZE, y2 - y1)
        scale: float = clampFloat(
            min(MAX_DISPLAY_WIDTH / roiWidth, MAX_DISPLAY_HEIGHT / roiHeight),
            DISPLAY_SCALE_MIN,
            DISPLAY_SCALE_MAX,
        )
        if not math.isfinite(scale):
            scale = DISPLAY_SCALE_MAX
        self._roiZoomActive = True
        self._roiZoomOrigin = (x1, y1)
        self._roiZoomScale = scale
        self._displayScale = scale
        self._userZoomed = True
        self._canvas.xview_moveto(SCROLL_MIN)
        self._canvas.yview_moveto(SCROLL_MIN)
        self._renderFrameOnCanvas(frame)
        self._setStatus(
            f"已进入 ROI 局部放大标点（{roiWidth}x{roiHeight}，"
            f"基准 {scale:.{ZOOM_LABEL_DIGITS}f}×）；点选 5 个圆心后点『返回全图』"
        )

    ## @brief 退出 ROI 放大态并恢复全图显示
    #  @param redraw 是否立即重绘全图；切换相机/清空时可延后到下一帧
    def _exitRoiZoom(self, redraw: bool = True) -> None:
        if not self._roiZoomActive and not redraw:
            return
        self._roiZoomActive = False
        self._roiZoomOrigin = (NUMERIC_MIN, NUMERIC_MIN)
        self._roiZoomScale = DISPLAY_SCALE_MAX
        self._displayScale = DISPLAY_SCALE_MAX
        self._userZoomed = False
        self._displaySourceImage = None
        self._canvas.xview_moveto(SCROLL_MIN)
        self._canvas.yview_moveto(SCROLL_MIN)
        if redraw:
            if self._currentFrame is None:
                self._renderPlaceholderFrame()
            else:
                self._renderFrameOnCanvas(self._currentFrame)
            self._setStatus("已返回全图显示")

    ## @brief 取当前显示源 PIL 图，供滚轮缩放重绘复用
    #  @return 当前显示源图
    def _currentDisplayImage(self) -> Image.Image:
        if self._displaySourceImage is not None:
            return self._displaySourceImage
        frame: np.ndarray | None = self._currentFrame
        if frame is None:
            return Image.new("RGB", (DISPLAY_MIN_SIZE, DISPLAY_MIN_SIZE))
        return Image.fromarray(cv2.cvtColor(frame, cv2.COLOR_BGR2RGB))

    ## @brief 计算适配窗口的缩放比例（4K 默认缩小到可视窗口）
    #  @param imageWidth 原图宽
    #  @param imageHeight 原图高
    #  @return 适配缩放比例
    def _fitScale(self, imageWidth: int, imageHeight: int) -> float:
        safeWidth: int = max(DISPLAY_MIN_SIZE, imageWidth)
        safeHeight: int = max(DISPLAY_MIN_SIZE, imageHeight)
        scale: float = min(
            MAX_DISPLAY_WIDTH / safeWidth,
            MAX_DISPLAY_HEIGHT / safeHeight,
            DISPLAY_SCALE_MAX,
        )
        return max(DISPLAY_SCALE_MIN, min(DISPLAY_SCALE_MAX, scale))

    ## @brief 按当前比例重绘图片并同步滚动区域与标签
    #  @param image 待显示 PIL 图像
    def _applyDisplayedImage(self, image: Image.Image) -> None:
        displayWidth: int = max(
            DISPLAY_MIN_SIZE, int(image.width * self._displayScale)
        )
        displayHeight: int = max(
            DISPLAY_MIN_SIZE, int(image.height * self._displayScale)
        )
        resized: Image.Image = image.resize(
            (displayWidth, displayHeight), IMAGE_RESAMPLE_FILTER
        )
        self._displayWidth = displayWidth
        self._displayHeight = displayHeight
        self._photoImage = ImageTk.PhotoImage(resized)
        ## 控件尺寸固定为可视窗口，滚动区设为缩放后整图尺寸，放大后才有有效滚动范围
        self._canvas.config(width=MAX_DISPLAY_WIDTH, height=MAX_DISPLAY_HEIGHT)
        self._canvas.configure(
            scrollregion=(NUMERIC_MIN, NUMERIC_MIN, displayWidth, displayHeight)
        )
        self._canvas.delete(CANVAS_IMAGE_TAG)
        self._canvas.create_image(
            NUMERIC_MIN,
            NUMERIC_MIN,
            anchor=tk.NW,
            image=self._photoImage,
            tags=CANVAS_IMAGE_TAG,
        )
        self._zoomVar.set(self._formatZoomLabel())
        self._drawOverlay()

    ## @brief 未打开相机时按几何基准尺寸显示占位图并叠加已载入货位
    def _renderPlaceholderFrame(self) -> None:
        width: int = max(DISPLAY_MIN_SIZE, self._referenceWidth)
        height: int = max(DISPLAY_MIN_SIZE, self._referenceHeight)
        placeholder: np.ndarray = np.zeros(
            (height, width, HSV_CHANNEL_COUNT), dtype=np.uint8
        )
        self._renderFrameOnCanvas(placeholder)

    ## @brief 读取当前画布滚动偏移（像素），用 canvasx/canvasy 取真实偏移
    #  @return （横向偏移, 纵向偏移）
    def _scrollOffset(self) -> tuple[float, float]:
        rawX: float = float(self._canvas.canvasx(NUMERIC_MIN))
        rawY: float = float(self._canvas.canvasy(NUMERIC_MIN))
        scrollX: float = rawX if math.isfinite(rawX) else SCROLL_MIN
        scrollY: float = rawY if math.isfinite(rawY) else SCROLL_MIN
        return (max(scrollX, SCROLL_MIN), max(scrollY, SCROLL_MIN))

    ## @brief 把画布控件坐标换算到当前显示源局部坐标（全图态即原图坐标）
    #  @param canvasX 画布控件 X
    #  @param canvasY 画布控件 Y
    #  @return （显示源局部 X, 显示源局部 Y）
    def _canvasToLocal(self, canvasX: int, canvasY: int) -> tuple[float, float]:
        safeScale: float = (
            self._displayScale
            if math.isfinite(self._displayScale) and self._displayScale > NUMERIC_MIN
            else DISPLAY_SCALE_MAX
        )
        scrollX, scrollY = self._scrollOffset()
        return ((canvasX + scrollX) / safeScale, (canvasY + scrollY) / safeScale)

    ## @brief 把画布控件坐标换算到原图像素坐标（放大态叠加 ROI 原点偏移）
    #  @param canvasX 画布控件 X
    #  @param canvasY 画布控件 Y
    #  @return （原图 X, 原图 Y）
    def _canvasToImage(self, canvasX: int, canvasY: int) -> tuple[int, int]:
        localX, localY = self._canvasToLocal(canvasX, canvasY)
        if self._roiZoomActive:
            originX, originY = self._roiZoomOrigin
            return (int(originX + localX), int(originY + localY))
        return (int(localX), int(localY))

    ## @brief 滚轮缩放：以鼠标所在原图点为中心，保持该点在屏幕位置不变
    #  @param event 画布滚轮事件
    def _onMouseWheel(self, event: tk.Event[tk.Canvas]) -> None:
        if self._currentFrame is None:
            return
        delta: int = int(getattr(event, "delta", NUMERIC_MIN))
        button: int = int(getattr(event, "num", NUMERIC_MIN))
        if delta > NUMERIC_MIN or button == WHEEL_BUTTON_UP:
            factor: float = ZOOM_IN_FACTOR
        elif delta < NUMERIC_MIN or button == WHEEL_BUTTON_DOWN:
            factor = ZOOM_OUT_FACTOR
        else:
            return
        anchorLocal: tuple[float, float] = self._canvasToLocal(event.x, event.y)
        targetScale: float = clampFloat(
            self._displayScale * factor, DISPLAY_SCALE_MIN, DISPLAY_SCALE_MAX
        )
        if abs(targetScale - self._displayScale) <= POSITION_EPSILON:
            return
        self._userZoomed = True
        self._displayScale = targetScale
        self._applyDisplayedImage(self._currentDisplayImage())
        safeWidth: int = max(DISPLAY_MIN_SIZE, self._displayWidth)
        safeHeight: int = max(DISPLAY_MIN_SIZE, self._displayHeight)
        targetX: float = anchorLocal[ARRAY_FIRST_INDEX] * targetScale - event.x
        targetY: float = anchorLocal[ARRAY_SECOND_INDEX] * targetScale - event.y
        self._canvas.xview_moveto(
            clampFloat(targetX / safeWidth, SCROLL_MIN, SCROLL_MAX)
        )
        self._canvas.yview_moveto(
            clampFloat(targetY / safeHeight, SCROLL_MIN, SCROLL_MAX)
        )
        self._setStatus(f"缩放比例 {self._formatZoomLabel()}")

    ## @brief 右键按下：记录平移起点
    #  @param event 画布鼠标事件
    def _onPanStart(self, event: tk.Event[tk.Canvas]) -> None:
        self._panStart = (int(event.x), int(event.y))

    ## @brief 右键拖动：按位移平移画布
    #  @param event 画布鼠标事件
    def _onPanMove(self, event: tk.Event[tk.Canvas]) -> None:
        if self._panStart is None:
            return
        deltaX: int = self._panStart[ARRAY_FIRST_INDEX] - int(event.x)
        deltaY: int = self._panStart[ARRAY_SECOND_INDEX] - int(event.y)
        scrollX, scrollY = self._scrollOffset()
        safeWidth: int = max(DISPLAY_MIN_SIZE, self._displayWidth)
        safeHeight: int = max(DISPLAY_MIN_SIZE, self._displayHeight)
        self._canvas.xview_moveto(
            clamp((scrollX + deltaX) / safeWidth, SCROLL_MIN, SCROLL_MAX)
        )
        self._canvas.yview_moveto(
            clamp((scrollY + deltaY) / safeHeight, SCROLL_MIN, SCROLL_MAX)
        )
        self._panStart = (int(event.x), int(event.y))

    ## @brief 右键松开：结束平移
    #  @param event 画布鼠标事件
    def _onPanEnd(self, event: tk.Event[tk.Canvas]) -> None:
        self._panStart = None

    ## @brief 把原图像素点换算到画布坐标（放大态先减 ROI 原点再乘当前比例）
    #  @param point 原图像素点
    #  @return （画布 X, 画布 Y）
    def _scalePoint(self, point: tuple[int, int]) -> tuple[int, int]:
        if self._roiZoomActive:
            originX, originY = self._roiZoomOrigin
            return (
                int((point[ARRAY_FIRST_INDEX] - originX) * self._displayScale),
                int((point[ARRAY_SECOND_INDEX] - originY) * self._displayScale),
            )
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
                self._calibrationSettings.markerMinRadius,
                int(ring.radius * self._displayScale),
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
                centerY - OVERLAY_TEXT_OFFSET,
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

    ## @brief 左键松开：提交 ROI、切到点选色环并进入 ROI 局部放大标点态
    #  @param event 画布鼠标事件
    def _onMouseUp(self, event: tk.Event[tk.Canvas]) -> None:
        if self._dragStart is None:
            return
        endPoint: tuple[int, int] = self._canvasToImage(event.x, event.y)
        startX, startY = self._dragStart
        endX, endY = endPoint
        x1, x2 = sorted((startX, endX))
        y1, y2 = sorted((startY, endY))
        self._dragStart = None
        self._dragCurrent = None
        if x2 - x1 < MIN_ROI_SIZE or y2 - y1 < MIN_ROI_SIZE:
            self._setStatus(f"ROI 太小，边长至少 {MIN_ROI_SIZE} 像素")
            self._drawOverlay()
            return
        self._roi = (x1, y1, x2, y2)
        self._rings.clear()
        self._lastRingPoint = None
        self._setMode(MODE_RING)
        self._enterRoiZoom(self._roi)

    ## @brief 点选一个色环圆心：校验位置、采样 HSV 作为建议值（不自动覆盖颜色表）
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
                abs(ring.cx - cx) <= self._calibrationSettings.minRingDistance
                and abs(ring.cy - cy) <= self._calibrationSettings.minRingDistance
            ):
                self._setStatus("该位置与已有圆心过近，请换一个点")
                return
        try:
            medianHsv: tuple[int, int, int] = sampleMedianHsv(
                self._hsvFrame, cx, cy, self._calibrationSettings.sampleRadius
            )
        except EdgeError as error:
            self._setStatus(str(error))
            return
        colorCode: int = len(self._rings) + RING_INDEX_MIN
        self._rings.append(
            RingPoint(
                index=len(self._rings) + RING_INDEX_MIN,
                cx=cx,
                cy=cy,
                radius=self._calibrationSettings.ringRadius,
                colorCode=colorCode,
                suggestedHsv=medianHsv,
            )
        )
        self._lastRingPoint = point
        self._selectedColorCode = colorCode
        self._refreshColorList()
        self._refreshColorInputs()
        self._refreshMaskPreview()
        self._drawOverlay()
        self._setStatus(
            f"色环 {colorCode} 采样建议值 HSV={medianHsv}；"
            "颜色表未改动，确认后点『用采样值更新该色号区间』"
        )

    ## @brief 人工确认后用选中色号对应色环的采样建议值更新该色号的 HSV 区间
    def _resampleSelectedCode(self) -> None:
        code: int = self._selectedColorCode
        if code == RESERVED_COLOR_CODE:
            self._setStatus("10 号为 reserved，不可采样")
            return
        if code not in EXPECTED_RING_INDICES:
            self._setStatus(f"色号 {code} 无对应色环，仅 1~{RING_COUNT} 号有采样建议")
            return
        ## 色号 1~5 对应环序号 1~5，只取当前编辑行该环的建议值，不读最后点选点
        targetRing: RingPoint | None = next(
            (ring for ring in self._rings if ring.index == code), None
        )
        medianHsv: tuple[int, int, int] | None = (
            targetRing.suggestedHsv if targetRing is not None else None
        )
        if medianHsv is None:
            self._setStatus("该环尚无采样值，请先点选圆心")
            return
        hMin, hMax, sMin, sMax, vMin, vMax = buildColorRange(medianHsv)
        accepted: bool = messagebox.askyesno(
            "采样值确认",
            f"色号 {code} 建议区间：H[{hMin},{hMax}] S[{sMin},{sMax}] V[{vMin},{vMax}]。\n"
            f"颜色表为全局 10 色色卡，确认后所有货位共用，是否覆盖当前区间？",
        )
        if not accepted:
            self._setStatus(f"已取消，色号 {code} 区间保持手调值")
            return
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
        if targetRing is not None:
            targetRing.colorCode = code
        self._refreshColorList()
        self._refreshColorInputs()
        self._refreshMaskPreview()
        self._setStatus(f"色号 {code} 已按采样建议值更新，HSV={medianHsv}")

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
            referenceWidth=self._referenceWidth,
            referenceHeight=self._referenceHeight,
        )

    ## @brief 把当前货位标定结果加入待导出清单
    def _addCurrentRow(self) -> None:
        try:
            row: CalibrationRow = self._buildCurrentRow()
        except EdgeError as error:
            messagebox.showerror("加入清单失败", str(error))
            return
        self._calibrationRows.append(row)
        self._selectedRowPosition = row.position
        self._refreshPositionTree()
        self._setStatus(
            f"已加入货位 {row.position}，当前清单 {len(self._calibrationRows)} 条"
        )

    ## @brief 清空当前 ROI、圆心与拖动状态
    def _clearCurrent(self) -> None:
        self._exitRoiZoom(redraw=False)
        self._roi = None
        self._rings.clear()
        self._dragStart = None
        self._dragCurrent = None
        self._lastRingPoint = None
        self._selectedRowPosition = None
        self._setMode(MODE_ROI)
        if self._currentFrame is None:
            self._renderPlaceholderFrame()
        else:
            self._drawOverlay()
        self._setStatus("当前 ROI 与色环已清空，已加入的清单不受影响")


    ## @brief 启动时读取 geometry.xml 已有的货位标定行
    #  @return 已标定行列表；几何文件缺失或非法时返回空列表
    def _loadGeometryRows(self) -> list[CalibrationRow]:
        try:
            geometry = RingGeometryLoader().load(str(GEOMETRY_PATH))
        except (EdgeError, OSError):
            return []
        mappingCodes: dict[str, tuple[int, ...]] = {}
        try:
            mapping = MappingLoader().load(str(MAPPING_PATH))
            mappingCodes = {
                item.position: item.colorCodes for item in mapping.items
            }
        except EdgeError:
            pass
        rows: list[CalibrationRow] = []
        for camera in geometry.cameras:
            for position in camera.positions:
                codes: tuple[int, ...] = mappingCodes.get(
                    position.position,
                    tuple(range(COLOR_CODE_MIN, COLOR_CODE_MIN + RING_COUNT)),
                )
                rings: list[RingPoint] = []
                for ring in position.rings:
                    codeIndex: int = int(ring.index) - RING_INDEX_MIN
                    rings.append(
                        RingPoint(
                            index=int(ring.index),
                            cx=int(ring.cx),
                            cy=int(ring.cy),
                            radius=int(ring.radius),
                            colorCode=(
                                codes[codeIndex]
                                if codeIndex < len(codes)
                                else COLOR_CODE_MIN
                            ),
                        )
                    )
                rows.append(
                    CalibrationRow(
                        cameraIndex=camera.cameraIndex,
                        deviceIndex=camera.cameraIndex,
                        position=position.position,
                        roi=(
                            position.roiX1, position.roiY1,
                            position.roiX2, position.roiY2,
                        ),
                        rings=rings,
                        referenceWidth=geometry.referenceWidth,
                        referenceHeight=geometry.referenceHeight,
                    )
                )
        return rows

    ## @brief 启动时用 MappingLoader 读 position→toolId，并按几何归属镜头分组
    def _loadPositionList(self) -> None:
        mappingItems: tuple[MappingItem, ...] = ()
        try:
            mappingItems = MappingLoader().load(str(MAPPING_PATH)).items
        except EdgeError as error:
            self._setStatus(f"映射表读取失败，货位清单为空：{error}")
        geometryRows: list[CalibrationRow] = self._loadGeometryRows()
        if geometryRows:
            self._calibrationRows = geometryRows
            firstRow: CalibrationRow = geometryRows[ARRAY_FIRST_INDEX]
            self._referenceWidth = firstRow.referenceWidth
            self._referenceHeight = firstRow.referenceHeight
        cameraByPosition: dict[str, int] = {
            row.position: row.cameraIndex for row in self._calibrationRows
        }
        self._positionEntries = [
            PositionEntry(
                position=item.position,
                toolId=item.toolId,
                cameraIndex=cameraByPosition.get(item.position),
            )
            for item in mappingItems
        ]
        knownPositions: set[str] = {
            entry.position for entry in self._positionEntries
        }
        for row in self._calibrationRows:
            if row.position not in knownPositions:
                self._positionEntries.append(
                    PositionEntry(
                        position=row.position, toolId="", cameraIndex=row.cameraIndex
                    )
                )
                knownPositions.add(row.position)
        self._refreshPositionTree()
        if self._currentFrame is None:
            self._renderPlaceholderFrame()

    ## @brief 按镜头筛选并刷新货位清单 Treeview
    def _refreshPositionTree(self) -> None:
        self._positionTree.delete(*self._positionTree.get_children())
        filterLabel: str = self._positionFilterCombo.get()
        selectedCamera: int | None = None
        if filterLabel not in (ALL_CAMERA_LABEL, UNASSIGNED_CAMERA_LABEL):
            selectedCamera = parseFiniteInt(
                filterLabel[len("CAM"):], NUMERIC_MIN, CAMERA_MIN, CAMERA_MAX
            )
        calibrated: set[str] = {row.position for row in self._calibrationRows}
        for entry in self._positionEntries:
            if filterLabel == UNASSIGNED_CAMERA_LABEL and entry.cameraIndex is not None:
                continue
            if selectedCamera is not None and entry.cameraIndex != selectedCamera:
                continue
            self._positionTree.insert(
                "", tk.END,
                values=(
                    entry.position,
                    entry.toolId,
                    CALIBRATED_YES if entry.position in calibrated else CALIBRATED_NO,
                ),
            )

    ## @brief 镜头分组筛选变化
    #  @param event Combobox 选择事件
    def _onPositionFilterChanged(self, event: tk.Event[ttk.Combobox]) -> None:
        self._refreshPositionTree()

    ## @brief 选中货位：载入已有 ROI/5 圆心到画面与输入框
    #  @param event Treeview 选择事件
    def _onPositionSelected(self, event: tk.Event[ttk.Treeview]) -> None:
        selection: tuple[str, ...] = self._positionTree.selection()
        if not selection:
            return
        values: tuple[str, ...] = tuple(
            self._positionTree.item(selection[ARRAY_FIRST_INDEX], "values")
        )
        position: str = str(values[ARRAY_FIRST_INDEX])
        self._positionVar.set(position)
        row: CalibrationRow | None = next(
            (item for item in self._calibrationRows if item.position == position), None
        )
        if row is None:
            self._selectedRowPosition = None
            ## 未标定货位没有可回载的 ROI/圆心，退出放大态并清空旧标定，避免把上一个
            ## 货位的坐标误写到新货位号上
            self._exitRoiZoom(redraw=False)
            self._roi = None
            self._rings = []
            self._dragStart = None
            self._dragCurrent = None
            self._setStatus(
                f"货位 {position} 尚未标定，请重新框选 ROI 后点『更新该货位』"
            )
            return
        self._selectedRowPosition = position
        self._exitRoiZoom(redraw=False)
        self._roi = row.roi
        self._rings = [
            RingPoint(
                index=ring.index, cx=ring.cx, cy=ring.cy, radius=ring.radius,
                colorCode=ring.colorCode, suggestedHsv=ring.suggestedHsv,
            )
            for ring in row.rings
        ]
        self._referenceWidth = row.referenceWidth
        self._referenceHeight = row.referenceHeight
        self._dragStart = None
        self._dragCurrent = None
        self._lastRingPoint = None
        if row.cameraIndex in self._cameraProfiles:
            self._cameraCombo.set(str(row.cameraIndex))
            self._syncLensInputs(row.cameraIndex)
        if self._currentFrame is None:
            self._renderPlaceholderFrame()
        else:
            self._drawOverlay()
        self._setStatus(
            f"已载入货位 {position}：ROI={row.roi}，"
            f"圆心 {len(row.rings)} 个，可编辑后『更新该货位』"
        )

    ## @brief 用当前 ROI/圆心新增或覆盖选中货位
    def _updateCurrentPosition(self) -> None:
        try:
            row: CalibrationRow = self._buildCurrentRow()
        except EdgeError as error:
            messagebox.showerror("更新货位失败", str(error))
            return
        replaced: bool = False
        for index, existing in enumerate(self._calibrationRows):
            if existing.position == row.position:
                self._calibrationRows[index] = row
                replaced = True
                break
        if not replaced:
            self._calibrationRows.append(row)
        self._selectedRowPosition = row.position
        self._refreshPositionTree()
        actionLabel: str = "更新" if replaced else "新增"
        self._setStatus(
            f"货位 {row.position} 已{actionLabel}，"
            f"当前清单 {len(self._calibrationRows)} 条"
        )

    ## @brief 删除当前货位及其 ROI/圆心记录
    def _deleteCurrentPosition(self) -> None:
        try:
            position: str = normalizePosition(self._positionVar.get())
        except EdgeError as error:
            messagebox.showerror("删除货位失败", str(error))
            return
        remaining: list[CalibrationRow] = [
            row for row in self._calibrationRows if row.position != position
        ]
        if len(remaining) == len(self._calibrationRows):
            self._setStatus(f"货位 {position} 不在清单中，无需删除")
            return
        self._calibrationRows = remaining
        self._refreshPositionTree()
        self._clearCurrent()
        self._setStatus(f"货位 {position} 已删除，当前清单 {len(self._calibrationRows)} 条")

    ## @brief 把逐路镜头配置同步到镜头配置区（精确反查像素档位下拉项）
    #  @param cameraIndex 物理相机路号
    def _syncLensInputs(self, cameraIndex: int) -> None:
        profile: CameraProfile | None = self._cameraProfiles.get(cameraIndex)
        if profile is None:
            return
        self._lensPresetCombo.current(
            findFramePresetIndex(profile.frameWidth, profile.frameHeight)
        )
        self._lensWidthVar.set(str(profile.frameWidth))
        self._lensHeightVar.set(str(profile.frameHeight))
        self._lensFocusVar.set(str(profile.focusPosition))
        self._lensZoomVar.set(str(profile.zoomPosition))
        self._lensFourccCombo.set(profile.frameFourcc or FOURCC_DEFAULT)

    ## @brief 像素档位下拉选中：回写宽高 StringVar，4K 及以上自动切 MJPG
    #  @param event Combobox 选择事件
    def _onLensPresetSelected(self, event: tk.Event[ttk.Combobox]) -> None:
        index: int = self._lensPresetCombo.current()
        if index < ARRAY_FIRST_INDEX or index >= len(FRAME_PRESETS):
            return
        width: int = FRAME_PRESETS[index][ARRAY_SECOND_INDEX]
        height: int = FRAME_PRESETS[index][ARRAY_THIRD_INDEX]
        self._lensWidthVar.set(str(width))
        self._lensHeightVar.set(str(height))
        if framePresetNeedsMjpg(width, height):
            self._lensFourccCombo.set(FOURCC_MJPG)
            self._setStatus(
                f"已选 {width}x{height} 档，FOURCC 自动设为 {FOURCC_MJPG}；"
                "点『应用到预览』生效"
            )
        else:
            self._setStatus(
                f"已选像素档位 {width}x{height}（0x0 表示回退全局），"
                "点『应用到预览』生效"
            )

    ## @brief 镜头配置路号变化
    #  @param event Combobox 选择事件
    def _onLensCameraSelected(self, event: tk.Event[ttk.Combobox]) -> None:
        self._syncLensInputs(int(self._lensCameraCombo.get()))

    ## @brief 主相机选择变化时同步镜头配置区
    #  @param event Combobox 选择事件
    def _onCameraSelected(self, event: tk.Event[ttk.Combobox]) -> None:
        self._syncLensInputs(int(self._cameraCombo.get()))

    ## @brief 把镜头配置区当前 UI 值解析成一路 profile
    #  @return （路号, 该路镜头配置）；数值先判有限再取范围
    def _currentLensProfile(self) -> tuple[int, CameraProfile]:
        cameraIndex: int = int(self._lensCameraCombo.get())
        width: int = parseFiniteInt(
            self._lensWidthVar.get(), self._frameWidth, NUMERIC_MIN, FRAME_SIZE_MAX
        )
        height: int = parseFiniteInt(
            self._lensHeightVar.get(), self._frameHeight, NUMERIC_MIN, FRAME_SIZE_MAX
        )
        focus: float = parseFiniteFloat(
            self._lensFocusVar.get(), FOCUS_POSITION_MIN,
            FOCUS_POSITION_MIN, FOCUS_POSITION_MAX,
        )
        zoom: float = parseFiniteFloat(
            self._lensZoomVar.get(), ZOOM_POSITION_MIN,
            ZOOM_POSITION_MIN, ZOOM_POSITION_MAX,
        )
        fourcc: str = normalizeFourcc(self._lensFourccCombo.get())
        profile: CameraProfile = CameraProfile(
            frameWidth=width, frameHeight=height, frameFourcc=fourcc,
            focusPosition=focus, zoomPosition=zoom,
        )
        return (cameraIndex, profile)

    ## @brief 把镜头配置按 CameraDevice 同款顺序应用到当前预览
    def _applyLensToPreview(self) -> None:
        cameraIndex, profile = self._currentLensProfile()
        self._cameraProfiles[cameraIndex] = profile
        if self._capture is not None and self._openCameraIndex != cameraIndex:
            self._setStatus("镜头配置路号与已打开相机不一致，请先关闭相机")
            return
        if cameraIndex > len(self._cameraIndices):
            self._setStatus(
                f"配置 camera_indices 仅 {len(self._cameraIndices)} 路，"
                f"无法选择第 {cameraIndex} 路"
            )
            return
        if self._capture is None and not self._confirmProductionStopped():
            return
        ## 从已同步的 profile 取回档位值（UI 解析已抽到 _currentLensProfile）
        width: int = profile.frameWidth
        height: int = profile.frameHeight
        fourcc: str = profile.frameFourcc
        focus: float = profile.focusPosition
        zoom: float = profile.zoomPosition
        deviceIndex: int = self._cameraIndices[cameraIndex - CAMERA_MIN]
        ## 切档位先释放旧句柄，再按 CameraDevice 顺序（宽→高→FOURCC）重开，最后下发定焦/变焦
        if self._capture is not None:
            self._capture.release()
            self._capture = None
        try:
            self._capture = openCamera(deviceIndex, width, height, fourcc)
        except EdgeError as error:
            self._setStatus(str(error))
            return
        self._openCameraIndex = cameraIndex
        self._cameraCombo.set(str(cameraIndex))
        zoomApplied: bool = applyFocusZoom(self._capture, focus, zoom)
        try:
            frame: np.ndarray = readFrame(self._capture)
        except EdgeError as error:
            self._setStatus(str(error))
            return
        self._currentFrame = frame
        self._hsvFrame = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)
        self._exitRoiZoom(redraw=False)
        self._renderFrameOnCanvas(frame)
        self._refreshMaskPreview()
        ## 回读驱动实际档位与首帧尺寸；与请求不符仅提示（驱动取最接近档位属正常），不阻断
        actualWidth: int
        actualHeight: int
        actualFourcc: str
        actualWidth, actualHeight, actualFourcc = readCaptureProfile(self._capture)
        frameHeight: int = int(frame.shape[ARRAY_FIRST_INDEX])
        frameWidth: int = int(frame.shape[ARRAY_SECOND_INDEX])
        mismatch: bool = (
            (width > NUMERIC_MIN and actualWidth != width)
            or (height > NUMERIC_MIN and actualHeight != height)
            or (fourcc != FOURCC_DEFAULT and normalizeFourcc(actualFourcc) != fourcc)
        )
        mismatchHint: str = (
            "（驱动取最接近档位，实际档位与请求不同）" if mismatch else ""
        )
        zoomHint: str = "" if zoomApplied else "（当前图像处理库不支持变焦属性）"
        self._setStatus(
            f"CAM{cameraIndex} 已重开 {width}x{height} {fourcc or '默认'}，"
            f"焦点 {focus:.1f}、变焦 {zoom:.1f}{zoomHint}，"
            f"实际档位 {actualWidth}x{actualHeight} {actualFourcc or '默认'}，"
            f"首帧 {frameWidth}x{frameHeight}{mismatchHint}，已重新取帧"
        )

    ## @brief 把当前 8 路镜头配置与标定参数写回 config.ini（写前备份、写后回读）
    def _saveCameraConfig(self) -> None:
        if not messagebox.askyesno(
            "配置写回确认",
            f"即将把 8 路分辨率/FOURCC/焦点/变焦与标定参数写入：\n{self._configPath}\n"
            f"写前备份为 {self._configPath.name}{CONFIG_BACKUP_SUFFIX}，确认继续？",
        ):
            self._setStatus("用户取消配置写回")
            return
        ## 保存前先同步镜头区当前选择：只改了档位/FOURCC 而未点"应用到预览"时，
        ## 也应按 UI 当前值写回，不能写旧 profile
        lensIndex, lensProfile = self._currentLensProfile()
        self._cameraProfiles[lensIndex] = lensProfile
        updates: dict[str, str] = {}
        for cameraIndex in range(CAMERA_MIN, CAMERA_MAX + 1):
            profile: CameraProfile = self._cameraProfiles[cameraIndex]
            updates[f"{USB_SECTION}.{FRAME_WIDTH_KEY_PREFIX}{cameraIndex}"] = str(
                profile.frameWidth
            )
            updates[f"{USB_SECTION}.{FRAME_HEIGHT_KEY_PREFIX}{cameraIndex}"] = str(
                profile.frameHeight
            )
            updates[f"{USB_SECTION}.{FRAME_FOURCC_KEY_PREFIX}{cameraIndex}"] = (
                profile.frameFourcc
            )
        updates[f"{USB_SECTION}.{FOCUS_POSITIONS_KEY}"] = ",".join(
            f"{self._cameraProfiles[index].focusPosition:.1f}"
            for index in range(CAMERA_MIN, CAMERA_MAX + 1)
        )
        updates[f"{USB_SECTION}.{ZOOM_POSITIONS_KEY}"] = ",".join(
            f"{self._cameraProfiles[index].zoomPosition:.1f}"
            for index in range(CAMERA_MIN, CAMERA_MAX + 1)
        )
        updates[f"{CALIBRATION_SECTION}.{RING_RADIUS_KEY}"] = str(
            self._calibrationSettings.ringRadius
        )
        updates[f"{CALIBRATION_SECTION}.{SAMPLE_RADIUS_KEY}"] = str(
            self._calibrationSettings.sampleRadius
        )
        updates[f"{CALIBRATION_SECTION}.{MIN_RING_DISTANCE_KEY}"] = str(
            self._calibrationSettings.minRingDistance
        )
        updates[f"{CALIBRATION_SECTION}.{MARKER_MIN_RADIUS_KEY}"] = str(
            self._calibrationSettings.markerMinRadius
        )
        try:
            writeConfigValues(self._configPath, updates)
        except EdgeError as error:
            messagebox.showerror("配置写回失败", str(error))
            self._setStatus(str(error))
            return
        self._setStatus(
            f"config.ini 写回并回读校验通过（{len(updates)} 项），"
            f"备份 {self._configPath.name}{CONFIG_BACKUP_SUFFIX}"
        )

    ## @brief 现场应用标定参数输入框的值
    def _applyCalibrationParams(self) -> None:
        self._calibrationSettings = CalibrationSettings(
            ringRadius=parseFiniteInt(
                self._ringRadiusVar.get(), RING_RADIUS_DEFAULT,
                INDEX_STEP, RING_PARAM_MAX,
            ),
            sampleRadius=parseFiniteInt(
                self._sampleRadiusVar.get(), RING_SAMPLE_RADIUS,
                INDEX_STEP, RING_PARAM_MAX,
            ),
            minRingDistance=parseFiniteInt(
                self._minRingDistanceVar.get(), MIN_RING_DISTANCE,
                INDEX_STEP, RING_PARAM_MAX,
            ),
            markerMinRadius=parseFiniteInt(
                self._markerMinRadiusVar.get(), MARKER_MIN_RADIUS_DEFAULT,
                INDEX_STEP, RING_PARAM_MAX,
            ),
        )
        for ring in self._rings:
            ring.radius = self._calibrationSettings.ringRadius
        self._drawOverlay()
        self._setStatus(
            f"标定参数已应用：圆心 {self._calibrationSettings.ringRadius}、"
            f"采样 {self._calibrationSettings.sampleRadius}、"
            f"间距 {self._calibrationSettings.minRingDistance}、"
            f"标记下限 {self._calibrationSettings.markerMinRadius}"
        )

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
