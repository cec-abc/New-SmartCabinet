"""色环识别改造 e3 阶段标定软件：只读配置、实时取帧、框选 ROI、采样 HSV、自检并导出两张 XML。"""
from __future__ import annotations

import configparser
import math
import os
import re
import subprocess
import tkinter as tk
import tkinter.messagebox as messagebox
import tkinter.ttk as ttk
import xml.etree.ElementTree as ET
from collections import deque
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path
from typing import Any

import cv2  # type: ignore
import numpy as np
from PIL import Image, ImageTk  # type: ignore

from edge.exceptions import EdgeError, ErrorCode
from edge.infra.color_palette_loader import ColorPaletteLoader
from edge.infra.mapping_loader import MappingItem, MappingLoader
from edge.infra.ring_geometry_loader import RingGeometryLoader
from edge.modules.recognition.color_sampling import (
    RingColorSample,
    hsvMatchesEntry,
    sampleRingColor,
)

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
## @brief 拍照存盘目录（edge/output/capture/calibration，与生产采集帧同一根目录下）
CAPTURE_DIR: Path = EDGE_PACKAGE_DIR / "output" / "capture" / "calibration"
## @brief 拍照 JPEG 质量（4K 原图保留细节）
CAPTURE_JPEG_QUALITY: int = 95
## @brief 拍照文件名时间戳格式（含微秒，避免同秒连拍互相覆盖）
CAPTURE_TIME_FORMAT: str = "%Y%m%d_%H%M%S_%f"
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
## @brief 逐路采集宽/高/FOURCC 键名前缀，后接路号 1~10
FRAME_WIDTH_KEY_PREFIX: str = "frame_width_"
FRAME_HEIGHT_KEY_PREFIX: str = "frame_height_"
FRAME_FOURCC_KEY_PREFIX: str = "frame_fourcc_"
## @brief 配置键：逐路定焦位置（逗号分隔逐路值，生产口径）
FOCUS_POSITIONS_KEY: str = "focus_positions"
## @brief 配置键：逐路变焦位置（逗号分隔逐路值，生产口径）
ZOOM_POSITIONS_KEY: str = "zoom_positions"
## @brief 标定参数配置键：圆心写入半径 / 采样半径 / 最小圆心间距 / 标记最小显示半径
RING_RADIUS_KEY: str = "ring_radius"
SAMPLE_RADIUS_KEY: str = "sample_radius"
MIN_RING_DISTANCE_KEY: str = "min_ring_distance"
MARKER_MIN_RADIUS_KEY: str = "marker_min_radius"
## @brief 配置文件编码
CONFIG_ENCODING: str = "UTF-8"
## @brief 采集尺寸上限（与几何 loader 坐标上限对齐）
FRAME_SIZE_MAX: int = 8192
## @brief 标定参数上限：圆心半径 / 采样半径 / 最小间距 / 标记半径
RING_PARAM_MAX: int = 256
## @brief 配置行匹配：键名前缀 + 路号 + 等号（保留原注释与顺序）
CONFIG_LINE_PATTERN: str = r"^(\s*{0}\s*=\s*).*?(\s*(?:[#;].*)?)$"

## @brief 物理相机路号下限（界面选择 1~10）
CAMERA_MIN: int = 1
## @brief 物理相机路号上限（界面选择 1~10）
CAMERA_MAX: int = 10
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
## @brief 色环圆心预置半径：远端色环只有个位数像素，取最小可用值 1（圆心小、图大）
RING_RADIUS_DEFAULT: int = 1
## @brief HSV 中值采样邻域半径：0=单点、1=3x3，取 1 抗噪且仍覆盖小环
RING_SAMPLE_RADIUS: int = 1
## @brief 相邻圆心最小间距：远端色环密集，取 2 允许紧挨的两环分别点选
MIN_RING_DISTANCE: int = 1
## @brief 缩略后圆心最小显示半径：纯显示，取 1
MARKER_MIN_RADIUS_DEFAULT: int = 1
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
## @brief 实际可用的最大色号：只用0~5六色做编码（红橙黄绿青绿青蓝）
USABLE_COLOR_MAX: int = 5
## @brief 保留颜色码（上位机协议约定，保持不变）
RESERVED_COLOR_CODE: int = 10
## @brief 有效色号集合：0~5 六色 + 10 号保留空位色（6~9 已不存在）
VALID_COLOR_CODES: tuple[int, ...] = (0, 1, 2, 3, 4, 5, RESERVED_COLOR_CODE)
## @brief 未识别色号：仅作识别返回值/状态提示，绝不写入 geometry/mapping
COLOR_UNRECOGNIZED: int = -1
## @brief 颜色码条目数（0~5 六色 + 10 reserved）
COLOR_CODE_COUNT: int = len(VALID_COLOR_CODES)
## @brief 红色色号：打印红纸实拍H≈176偏粉，支持环形第二段[169,179]
RED_COLOR_CODE: int = 0
## @brief 红色环形第二段色相下界
RED_RING_SECOND_MIN: int = 169
## @brief 黄绿色号：显示判定边界按实拍调整到 H<=49
YELLOW_GREEN_COLOR_CODE: int = 2
## @brief 绿色色号：显示判定边界按实拍调整到 H>=50，避免绿色边缘跳黄绿
GREEN_COLOR_CODE: int = 3
## @brief 显示判定黄绿色相上界（实拍绿色右边缘 H=53，原色表边界会误判黄绿）
DISPLAY_YELLOW_GREEN_H_MAX: int = 49
## @brief 显示判定绿色相下界
DISPLAY_GREEN_H_MIN: int = 50
## @brief 0~5 号色的界面简称
COLOR_NAMES: tuple[str, ...] = (
    "红色", "橙色", "黄绿", "绿色", "青绿", "青蓝",
)
## @brief 0~5 号色写入 color_palette.xml 的全称，与生产色表 name 一致
COLOR_EXPORT_NAMES: tuple[str, ...] = (
    "红色", "橙色", "黄绿色", "绿色", "青绿色", "青蓝色",
)
## @brief 10 号保留空位色的导出名称
RESERVED_COLOR_NAME: str = "空位色"
## @brief 0~5 号色的打印用 RGB（与色卡 printRgb 对应，仅供打印参考）
COLOR_PRINT_RGB: tuple[tuple[int, int, int], ...] = (
    (255, 0, 0), (255, 170, 0), (178, 255, 0), (8, 255, 0), (0, 255, 153),
    (0, 187, 255),
)
## @brief 10 号保留空位色的打印用 RGB
RESERVED_PRINT_RGB: tuple[int, int, int] = (255, 255, 255)

## @brief OpenCV H 通道上限
HSV_H_MAX: int = 179
## @brief OpenCV S/V 通道上限
HSV_SV_MAX: int = 255
## @brief 数值下限
NUMERIC_MIN: int = 0
## @brief 浮点数值下限
NUMERIC_MIN_FLOAT: float = 0.0
## @brief 每秒毫秒数（等待画面稳定用）
MILLISECONDS_PER_SECOND: float = 1000.0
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

## @brief 中点计算除数
CENTER_DIVISOR: int = 2
## @brief 顶部常驻摘要行前缀：清单路径/已标定数量/色号来源一律显示在这里
SUMMARY_PREFIX: str = "清单状态"
## @brief 摘要行文字颜色与字号（醒目但不刺眼）
SUMMARY_COLOR: str = "#1B5E20"
SUMMARY_FONT: tuple[str, int, str] = ("Microsoft YaHei", 10, "bold")
## @brief 高级设置展开/收起按钮文案（半径/尺寸/HSV/镜头配置收纳其中，标注人员默认看不到）
ADVANCED_SHOW_TEXT: str = "维护参数（标注人员勿动） ▸"
ADVANCED_HIDE_TEXT: str = "收起维护参数 ▾"
## @brief 镜头配置折叠按钮文案（默认折叠，点开才看到4K档位/焦点/变焦）
LENS_SHOW_TEXT: str = "镜头配置（4K/焦点/变焦） ▸"
LENS_HIDE_TEXT: str = "收起镜头配置 ▾"
## @brief 未分配摄像头的货位分组名
## @brief 货位清单列名
POSITION_COLUMNS: tuple[str, ...] = ("货位号", "工具编号", "是否已标定", "预制颜色")
## @brief 货位清单列宽
POSITION_COLUMN_WIDTHS: tuple[int, ...] = (100, 130, 90, 220)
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
## @brief 布局完成后测量画布真实尺寸的延迟（毫秒）
CANVAS_MEASURE_DELAY_MS: int = 120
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
## @brief 采样邻域框颜色（4K 下显示实际采样像素区域）
SAMPLE_AREA_COLOR: str = "#FF4500"
## @brief 拖动中的 ROI 框颜色
DRAG_COLOR: str = "#00FFFF"
## @brief 主画布图片标签
CANVAS_IMAGE_TAG: str = "frameImage"
## @brief 主画布叠加层标签
CANVAS_OVERLAY_TAG: str = "overlay"
## @brief 圆心期望色块旁的短标签
EXPECTED_SWATCH_LABEL: str = "期"
## @brief 圆心实际色块旁的短标签
ACTUAL_SWATCH_LABEL: str = "实"
## @brief 圆心下方期望块与实际块的边长（固定屏幕像素，不随画面缩放）
SWATCH_SIZE_PX: int = 18
## @brief 期望块与实际块的上下间距（显示像素）
SWATCH_GAP_PX: int = 4
## @brief 未识别色号时实际块的灰色填充
SWATCH_UNRECOGNIZED_FILL: str = "#808080"
## @brief 未识别色号时实际块旁的标注文字
SWATCH_UNRECOGNIZED_TEXT: str = "未识别"
## @brief 显示用实际色识别的基准半径：半径2取内圈5点十字邻域等权投票，需3/5票同色
ACTUAL_SAMPLE_RADIUS: int = 3
## @brief 基准未识别时的补充半径：半径3取内圈9点方块邻域等权投票，需6/9票同色
ACTUAL_FALLBACK_RADIUS: int = 4
## @brief 实际色号连续确认帧数，末尾连续一致帧数达标才更新稳定显示值
ACTUAL_CONFIRM_FRAMES: int = 5
## @brief 实际色号缓存帧数，保留历史窗口供连续确认判定使用
ACTUAL_COLOR_CACHE_FRAMES: int = 9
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
## @brief 几何 ring 期望色号属性名（e1 ring_geometry_loader 约定）
XML_COLOR_INDEX_ATTR: str = "color_Index"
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
## @brief 圆盘投票默认一致率门限（与生产引擎一致）
RING_VOTE_CONFIDENCE_MIN: float = 0.6
## @brief 命中色表像素占采样总数的下限：低于此比例判未识别，避免零星反光独自胜出
RING_VOTE_VALID_RATIO_MIN: float = 0.6
## @brief 实际色采样内圈比例：与生产引擎 color_ring_core_ratio 一致
##   只作用于标定显示判定，与生产引擎同口径；内圈采样避开色带边缘混色
ACTUAL_CORE_RATIO: float = 0.6
## @brief 圆盘投票采样半径下限（远端色环仅个位数像素，取 1 与生产引擎同口径）
RING_VOTE_RADIUS_MIN: int = 1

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


## @brief 判断 HSV 采样值是否落在颜色条目的闭区间内
#  @param hsv 采样值（H, S, V）
#  @param entry 颜色条目
#  @return True 表示命中区间；未标定或 reserved 返回 False
def hsvInEntry(hsv: tuple[int, int, int], entry: ColorEntry) -> bool:
    if entry.isReserved or not entry.isConfigured:
        return False
    hue, saturation, value = hsv
    ## 红色支持环形两段：H[0,hMax] 或 H[169,179]，覆盖打印偏粉红纸
    hueMatches = (
        entry.hMin <= hue <= entry.hMax
        or (entry.code == RED_COLOR_CODE and RED_RING_SECOND_MIN <= hue <= HSV_H_MAX)
    )
    return (
        hueMatches
        and entry.sMin <= saturation <= entry.sMax
        and entry.vMin <= value <= entry.vMax
    )


## @brief 判断 HSV 是否命中显示判定用的颜色区间
#  @details 黄绿边界 H<=49、绿边界 H>=50 的实拍修正由共享 hsvMatchesEntry("display_stable") 执行，
#           与生产读侧共享同一策略；严格色表口径校验仍由 hsvInEntry 负责。
#  @param hsv 采样值（H, S, V）
#  @param entry 颜色条目
#  @return True 表示显示判定命中该颜色条目；未标定或 reserved 返回 False
def hsvInDisplayEntry(hsv: tuple[int, int, int], entry: ColorEntry) -> bool:
    if entry.isReserved or not entry.isConfigured:
        return False
    return hsvMatchesEntry(hsv, entry, "display_stable")


## @brief 圆盘内内圈逐像素识别色号并等权投票，含有效像素占比门限
#  @details 调用共享 sampleRingColor 的 display_stable 策略：只取内圈圆盘像素避开色带边缘混色；
#           命中 0~5 六色的像素每像素计 1 票，同票取小色号；
#           绿/黄绿边界与生产读侧共享，避免绿色块边缘 H=53 被硬区间判成黄绿；
#           有效占比 RING_VOTE_VALID_RATIO_MIN 与一致率 confidenceMin 门限均由共享模块执行，
#           未达门限时 code 为 None；-1 语义由 recognizeColorAt 维持。
#  @param hsvFrame 原图 HSV 三通道数组
#  @param cx 圆心 X
#  @param cy 圆心 Y
#  @param radius 圆盘半径（小于 RING_VOTE_RADIUS_MIN 时按该下限）
#  @param colors 0~9 颜色条目字典
#  @param confidenceMin 一致率门限
#  @return （识别色号, 一致率, 命中像素数）；无有效像素返回 (None, 0.0, 0)
def detectRingColorVote(
    hsvFrame: np.ndarray, cx: int, cy: int, radius: int,
    colors: dict[int, ColorEntry], confidenceMin: float = RING_VOTE_CONFIDENCE_MIN,
) -> tuple[int | None, float, int]:
    sample: RingColorSample = sampleRingColor(
        hsvFrame, cx, cy, radius, colors,
        ACTUAL_CORE_RATIO, confidenceMin, RING_VOTE_VALID_RATIO_MIN,
        "display_stable",
    )
    return (sample.code, sample.agreement, sample.matched)


## @brief 把任意色号夹到可用的 0~5 六色范围（非法/未识别一律回退 0，绝不外泄 -1 或 reserved）
#  @param code 待夹色号（可能是 detected、fallback 或 reserved）
#  @return 0~5 的合法色号
def safeUsableColor(code: int | None) -> int:
    if code is None or code < COLOR_CODE_MIN or code > USABLE_COLOR_MAX:
        return COLOR_CODE_MIN
    return int(code)


## @brief 识别画面某坐标点的颜色色号：0~5 六色之一，非六色或不可信返回 -1
#  @details 独立纯函数、不依赖 GUI，供标定软件内部调用；生产代码日后可直接复用同口径。
#           圆盘内采用与生产同口径的内圈等权投票，只有胜出色号在 0~5 且一致率达标才返回色号，
#           否则返回 -1 表示"没认出"；-1 只作返回值，不得写入 geometry/mapping。
#  @param hsvFrame 当前帧 HSV 三通道数组
#  @param cx 圆心 X（原图像素）
#  @param cy 圆心 Y（原图像素）
#  @param colors 0~9 颜色条目字典
#  @param radius 圆盘半径
#  @param confidenceMin 一致率门限
#  @return 色号 0~5；未识别/非六色返回 COLOR_UNRECOGNIZED(-1)
def recognizeColorAt(
    hsvFrame: np.ndarray, cx: int, cy: int, colors: dict[int, ColorEntry],
    radius: int = RING_VOTE_RADIUS_MIN,
    confidenceMin: float = RING_VOTE_CONFIDENCE_MIN,
) -> int:
    winner, agreement, voteCount = detectRingColorVote(
        hsvFrame, cx, cy, radius, colors, confidenceMin
    )
    if winner is None or agreement < confidenceMin or voteCount == NUMERIC_MIN:
        return COLOR_UNRECOGNIZED
    if winner < COLOR_CODE_MIN or winner > USABLE_COLOR_MAX:
        return COLOR_UNRECOGNIZED
    return winner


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
    ## @brief 该环期望色号（0~9），写入 geometry.xml 的 color_Index
    colorCode: int
    ## @brief 点选时的 HSV 采样值；用于校验是否落在期望色号区间内
    suggestedHsv: tuple[int, int, int] | None = None


## @brief 一个货位的完整标定记录
@dataclass
class CalibrationRow:
    ## @brief 物理相机路号（1~10，界面选择值）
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
    ## @brief 该货位是否已完成标定，骨架态为 False
    isCalibration: bool = field(default=True)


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
    ## @brief 逐路镜头配置，键为路号 1~10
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


## @brief 写回 config.ini；写后重新读回确认每一项值一致
#  @param configPath 配置文件路径
#  @param updates 键为 "节.键"，值为写入文本
#  @raises EdgeError 写盘或回读校验失败时抛出
def writeConfigValues(configPath: Path, updates: dict[str, str]) -> None:
    if not updates:
        return
    try:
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


## @brief 把相机原始帧按实际分辨率存成 JPEG，文件名带路号、实际尺寸与时间戳
#  @param frame 相机原始 BGR 帧（未缩放，尺寸即当前采集分辨率）
#  @param targetDir 存盘目录，不存在时自动创建
#  @param cameraIndex 物理相机路号（1~10），写入文件名便于辨认
#  @return 实际写盘路径
#  @raises EdgeError 空帧或写盘失败时抛出
#  @raises OSError 目录创建失败时抛出
def captureFrame(frame: np.ndarray[Any, Any], targetDir: Path, cameraIndex: int) -> Path:
    if frame is None or frame.size == NUMERIC_MIN:
        raise EdgeError(ErrorCode.CAPTURE, "拍照失败：当前帧为空")
    frameHeight: int = int(frame.shape[ARRAY_FIRST_INDEX])
    frameWidth: int = int(frame.shape[ARRAY_SECOND_INDEX])
    targetDir.mkdir(parents=True, exist_ok=True)
    fileName: str = (
        f"CAM{cameraIndex}_{frameWidth}x{frameHeight}_"
        f"{datetime.now().strftime(CAPTURE_TIME_FORMAT)}.jpg"
    )
    targetPath: Path = targetDir / fileName
    if not cv2.imwrite(
        str(targetPath), frame, [int(cv2.IMWRITE_JPEG_QUALITY), CAPTURE_JPEG_QUALITY]
    ):
        raise EdgeError(ErrorCode.CAPTURE, f"拍照写盘失败：{targetPath}")
    return targetPath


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


## @brief 采样圆心邻域 HSV 三通道中值：按饱和度降序取前半像素，滤掉混进来的白底与邻色
#  @details 色环边缘模糊时会混入低饱和底色，按 S 排序取前半可保留色带本身；
#           白/浅灰色环所有像素 S 都低，取前半与全体中值一致，不受影响。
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
    pixels: np.ndarray = patch.reshape(RESHAPE_AUTO, HSV_CHANNEL_COUNT)
    saturationOrder: np.ndarray = np.argsort(
        -pixels[:, ARRAY_SECOND_INDEX], kind="stable"
    )
    keptCount: int = max(
        INDEX_STEP,
        (int(pixels.shape[ARRAY_FIRST_INDEX]) + INDEX_STEP) // CENTER_DIVISOR,
    )
    selected: np.ndarray = pixels[saturationOrder[:keptCount]]
    median: np.ndarray = np.median(selected, axis=ARRAY_FIRST_INDEX).astype(int)
    return (
        int(median[ARRAY_FIRST_INDEX]),
        int(median[ARRAY_SECOND_INDEX]),
        int(median[ARRAY_THIRD_INDEX]),
    )


## @brief 由 HSV 中值生成颜色码初始范围
#  @details 白色没有色相：低饱和时 H 是无意义噪声，绝不能用 hMedian±容差限 H，
#           否则白色只能命中某一小段 H、远景一漂就漏判；白色 H 固定全区间、只看 S/V。
#  @param medianHsv HSV 中值三元组
#  @param code 色号（保留参数，6色方案无白色特例）
#  @return （hMin, hMax, sMin, sMax, vMin, vMax）
def buildColorRange(
    medianHsv: tuple[int, int, int],
    code: int | None = None,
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


## @brief 将货位预制五位色号格式化为可读的色号加色名文本
#  @details 色号取自 mapping.xml 的 colorCodes，按环序号拼接
#  超出 0~5 的色号以问号标注；无数据时返回占位符
#  @param codes 货位预制的五位色号元组，可能为 None
#  @return 逗号分隔的色号加色名文本，示例：0红色,1橙色,0红色,0红色,0红色
def formatPresetColorCodes(codes: tuple[int, ...] | None) -> str:
    if not codes:
        return "—"
    parts: list[str] = []
    for code in codes:
        if 0 <= code < len(COLOR_NAMES):
            parts.append(f"{code}{COLOR_NAMES[code]}")
        else:
            parts.append(f"{code}?")
    return ",".join(parts)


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
        ## 仅校验已标定货位的 ROI、圆心与色号；骨架态货位不参与逐货位几何自检
        if not row.isCalibration:
            continue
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
            if ring.colorCode < COLOR_CODE_MIN or ring.colorCode > USABLE_COLOR_MAX:
                raise EdgeError(
                    ErrorCode.CONFIG,
                    f"自检失败：色环 {ring.index} 使用了非法颜色码 {ring.colorCode}，"
                    f"只允许 {COLOR_CODE_MIN}~{USABLE_COLOR_MAX} 六色（-1 未识别不得写入）",
                )
    for firstCode in range(COLOR_CODE_MIN, USABLE_COLOR_MAX + INDEX_STEP):
        first: ColorEntry | None = colors.get(firstCode)
        if first is None or not first.isConfigured or first.isReserved:
            continue
        for secondCode in range(firstCode + INDEX_STEP, USABLE_COLOR_MAX + INDEX_STEP):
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
    ## 空列表也要产出合法空 ringLayout：删掉最后一条货位时用它清空 geometry，否则旧货位残留
    refWidth: int = rows[ARRAY_FIRST_INDEX].referenceWidth if rows else DEFAULT_REFERENCE_WIDTH
    refHeight: int = rows[ARRAY_FIRST_INDEX].referenceHeight if rows else DEFAULT_REFERENCE_HEIGHT
    root: ET.Element = ET.Element(
        XML_GEOMETRY_ROOT,
        {
            "version": XML_VERSION,
            "referenceWidth": str(refWidth),
            "referenceHeight": str(refHeight),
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
            ## 标定状态随货位一并写回，供界面判定直接读取
            positionNode: ET.Element = ET.SubElement(
                cameraNode,
                XML_POSITION_NODE,
                {
                    "id": row.position,
                    "isCalibration": "1" if row.isCalibration else "0",
                },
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
                        XML_COLOR_INDEX_ATTR: str(ring.colorCode),
                    },
                )
    return root


## @brief 直接读取 geometry.xml 每个 position 的标定状态
#  @param xmlPath geometry.xml 路径
#  @return position 到是否已标定的映射；文件不可读时返回空映射
def readCalibrationFlags(xmlPath: Path) -> dict[str, bool]:
    flags: dict[str, bool] = {}
    try:
        root: ET.Element = ET.parse(xmlPath).getroot()
    except (OSError, ET.ParseError):
        return flags
    for positionNode in root.iter(XML_POSITION_NODE):
        position: str = positionNode.get("id", "")
        if not position:
            continue
        rawFlag: str | None = positionNode.get("isCalibration")
        if rawFlag == "1" or rawFlag == "0":
            flags[position] = rawFlag == "1"
            continue
        ## 属性缺省或取值非法时，按该 position 下所有环的 cx/cy/radius 是否全非 0 判定
        ringNodes: list[ET.Element] = [
            ringNode
            for ringsNode in positionNode.iter(XML_RINGS_NODE)
            for ringNode in ringsNode.iter(XML_RING_NODE)
        ]
        flags[position] = bool(ringNodes) and all(
            parseFiniteInt(
                ringNode.get(attr, ""), NUMERIC_MIN, NUMERIC_MIN, FRAME_SIZE_MAX
            )
            > NUMERIC_MIN
            for ringNode in ringNodes
            for attr in ("cx", "cy", "radius")
        )
    return flags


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
    for code in VALID_COLOR_CODES:
        entry: ColorEntry = colors[code]
        reserved: bool = entry.isReserved
        attributes: dict[str, str] = {
            "id": str(code),
            "name": RESERVED_COLOR_NAME if reserved else COLOR_EXPORT_NAMES[code],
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


## @brief 导出前自检：直接在内存用生产 loader 校验，不写临时文件、不依赖磁盘空间
#  @param geometryRoot geometry.xml 根节点
#  @param paletteRoot color_palette.xml 根节点
#  @raises EdgeError 任一 loader 拒绝标定产物时抛出
def verifyWithProductionLoaders(geometryRoot: ET.Element,
                                paletteRoot: ET.Element) -> None:
    RingGeometryLoader().loadRoot(geometryRoot, "geometry.xml")
    ColorPaletteLoader().loadRoot(paletteRoot, "color_palette.xml")


## @brief e3 标定软件主窗口
class CalibrationApp(tk.Tk):
    ## @brief 从预制 color_palette.xml 加载 0~5 六色区间；文件缺失或非法时保持未标定
    def _loadPresetPalette(self) -> None:
        try:
            palette = ColorPaletteLoader().load(str(COLOR_PALETTE_PATH))
        except (EdgeError, OSError):
            return
        for spec in palette.colors:
            self._colorEntries[spec.id] = ColorEntry(
                code=spec.id,
                hMin=spec.hMin, hMax=spec.hMax,
                sMin=spec.sMin, sMax=spec.sMax,
                vMin=spec.vMin, vMax=spec.vMax,
                isConfigured=True,
            )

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
        ## 标定参数按远端小色环预置固定值，不读 config.ini 旧值；界面只读展示
        self._calibrationSettings: CalibrationSettings = CalibrationSettings(
            ringRadius=RING_RADIUS_DEFAULT,
            sampleRadius=RING_SAMPLE_RADIUS,
            minRingDistance=MIN_RING_DISTANCE,
            markerMinRadius=MARKER_MIN_RADIUS_DEFAULT,
        )
        self._capture: Any | None = None
        self._openCameraIndex: int | None = None
        self._currentFrame: np.ndarray | None = None
        self._hsvFrame: np.ndarray | None = None
        self._photoImage: ImageTk.PhotoImage | None = None
        self._displayScale: float = DISPLAY_SCALE_MAX
        self._canvasViewportWidth: int = MAX_DISPLAY_WIDTH
        self._canvasViewportHeight: int = MAX_DISPLAY_HEIGHT
        self._displayWidth: int = MAX_DISPLAY_WIDTH
        self._displayHeight: int = MAX_DISPLAY_HEIGHT
        ## @brief 当前显示源图尺寸（全图态=原图，放大态=ROI 裁剪图）
        self._viewWidth: int = DEFAULT_REFERENCE_WIDTH
        self._viewHeight: int = DEFAULT_REFERENCE_HEIGHT
        ## @brief 当前显示源 PIL 图缓存，供画面重绘复用
        self._displaySourceImage: Image.Image | None = None
        ## @brief 是否处于 ROI 局部放大标点态
        self._roiZoomActive: bool = False
        ## @brief 放大态 ROI 左上角原图坐标（坐标反算原点）
        self._roiZoomOrigin: tuple[int, int] = (NUMERIC_MIN, NUMERIC_MIN)
        ## @brief 进入放大态时 ROI 填满画布的基准比例
        self._roiZoomScale: float = DISPLAY_SCALE_MAX
        self._referenceWidth: int = DEFAULT_REFERENCE_WIDTH
        self._referenceHeight: int = DEFAULT_REFERENCE_HEIGHT
        self._roi: tuple[int, int, int, int] | None = None
        self._rings: list[RingPoint] = []
        self._dragStart: tuple[int, int] | None = None
        self._dragCurrent: tuple[int, int] | None = None
        self._lastRingPoint: tuple[int, int] | None = None
        self._calibrationRows: list[CalibrationRow] = []
        self._positionEntries: list[PositionEntry] = []
        self._selectedRowPosition: str | None = None
        ## @brief 刷新货位清单期间抑制 Treeview 选中事件，避免刷新触发重复切换
        self._suppressPositionSelection: bool = False
        ## @brief 货位号到 mapping.xml 五位色号元组的映射，是标定色号的唯一来源
        self._mappingColorCodes: dict[str, tuple[int, ...]] = {}
        ## @brief 实际色号最近9帧缓存，按圆心坐标存，用于消除帧间闪烁；只用于显示
        self._actualColorCodeCache: dict[tuple[int, int], deque[int]] = {}
        ## @brief 每个圆心最近一次确认的稳定色号，用于连续确认期间维持显示
        self._actualColorStable: dict[tuple[int, int], int] = {}
        ## 只建0~5六色+10reserved，不再凭空造6~9假条目
        self._colorEntries: dict[int, ColorEntry] = {
            code: ColorEntry(code=code) for code in VALID_COLOR_CODES
        }
        self._loadPresetPalette()
        self._statusVar: tk.StringVar = tk.StringVar(value="就绪")
        self._summaryVar: tk.StringVar = tk.StringVar(value=f"{SUMMARY_PREFIX}：读取中…")
        self._advancedVisible: bool = False
        self._lensVisible: bool = False
        self._positionVar: tk.StringVar = tk.StringVar(value=DEFAULT_POSITION)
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
        self._positionFilterVar: tk.StringVar = tk.StringVar(
            value=f"CAM{CAMERA_MIN}"
        )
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
        self.after(CANVAS_MEASURE_DELAY_MS, self._measureCanvasViewport)
        self.after(FRAME_LOOP_MS, self._updateFrame)

    ## @brief 按当前 ROI 重新进入局部放大态，便于返回全图后查看已布的 5 个圆心
    def _zoomToCurrentRoi(self) -> None:
        if self._roi is None:
            self._setStatus("请先框选 ROI")
            return
        self._enterRoiZoom(self._roi)

    ## @brief 布局完成后采集画布真实可见尺寸并触发一次适配重绘
    def _measureCanvasViewport(self) -> None:
        width: int = int(self._canvas.winfo_width())
        height: int = int(self._canvas.winfo_height())
        if width <= NUMERIC_MIN or height <= NUMERIC_MIN:
            self.after(CANVAS_MEASURE_DELAY_MS, self._measureCanvasViewport)
            return
        self._canvasViewportWidth = width
        self._canvasViewportHeight = height
        image: Image.Image = self._currentDisplayImage()
        self._displayScale = self._fitScale(image.width, image.height)
        self._applyDisplayedImage(image)

    ## @brief 展开/收起高级设置（半径/HSV/镜头配置），标注人员默认看不到
    ## @brief 展开/收起镜头配置（4K档位/焦点/变焦），默认收起
    def _toggleLens(self) -> None:
        self._lensVisible = not self._lensVisible
        if self._lensVisible:
            self._lensFrame.pack(fill=tk.X, pady=PADDING)
            self._lensButton.config(text=LENS_HIDE_TEXT)
        else:
            self._lensFrame.pack_forget()
            self._lensButton.config(text=LENS_SHOW_TEXT)

    def _toggleAdvanced(self) -> None:
        ## 展开维护参数前先确认，避免标注人员误点看到/改动 HSV 与半径
        if not self._advancedVisible:
            confirmed: bool = messagebox.askokcancel(
                "维护参数",
                "这里只有研发手动调参时才用（半径等固定参数），标注人员请勿修改。"
                "确认您是维护人员并继续？",
            )
            if not confirmed:
                return
        self._advancedVisible = not self._advancedVisible
        if self._advancedVisible:
            self._advancedFrame.pack(fill=tk.X, pady=PADDING)
            self._advancedButton.config(text=ADVANCED_HIDE_TEXT)
        else:
            self._advancedFrame.pack_forget()
            self._advancedButton.config(text=ADVANCED_SHOW_TEXT)

    ## @brief 刷新顶部摘要：清单路径 + 已标定/骨架/清单数 + 色号来源说明
    #  @details 色号由 mapping.xml 自动带入，无需逐位比对
    def _refreshSummary(self) -> None:
        total: int = 0
        try:
            total = len(MappingLoader().load(str(MAPPING_PATH)).items)
        except (EdgeError, OSError, ET.ParseError):
            pass
        calibrated = sum(1 for row in self._calibrationRows if row.isCalibration)
        skeleton = sum(1 for row in self._calibrationRows if not row.isCalibration)
        countText = (
            f"已标定 {calibrated} 条 / 骨架 {skeleton} 条 / 清单 {total} 条"
            if total else f"已标定 {calibrated} 条 / 骨架 {skeleton} 条 / 清单读取失败"
        )
        self._summaryVar.set(
            f"{SUMMARY_PREFIX}：{MAPPING_PATH} | {countText} | "
            "色号来源：mapping.xml（自动带入）"
        )

    ## @brief 搭建整体布局
    def _buildLayout(self) -> None:
        mainFrame: ttk.Frame = ttk.Frame(self, padding=PADDING)
        mainFrame.pack(fill=tk.BOTH, expand=True)
        ## 顶部常驻摘要：标注人员一眼看到清单在哪、标了多少、色号是否一致
        tk.Label(
            mainFrame, textvariable=self._summaryVar, anchor=tk.W,
            foreground=SUMMARY_COLOR, font=SUMMARY_FONT,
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
        ## 镜头配置(4K档位/焦点/变焦)默认折叠；半径/HSV等维护项收进高级设置
        self._lensButton = ttk.Button(
            rightFrame, text=LENS_SHOW_TEXT, command=self._toggleLens
        )
        self._lensButton.pack(fill=tk.X)
        self._lensFrame = ttk.Frame(rightFrame)
        self._buildLensPanel(self._lensFrame)
        self._buildControlPanel(rightFrame)
        self._buildColorPanel(rightFrame)
        self._advancedButton = ttk.Button(
            rightFrame, text=ADVANCED_SHOW_TEXT, command=self._toggleAdvanced
        )
        self._advancedButton.pack(fill=tk.X, pady=PADDING)
        self._advancedFrame = ttk.Frame(rightFrame)
        self._buildParamPanel(self._advancedFrame)
        ttk.Label(
            mainFrame,
            textvariable=self._statusVar,
            wraplength=STATUS_WRAP_LENGTH,
            anchor=tk.W,
        ).pack(fill=tk.X)
        self._refreshSummary()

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
            cameraFrame, text="拍照", command=self._capturePhoto
        ).pack(side=tk.LEFT, padx=PADDING)
        ttk.Button(
            cameraFrame, text="打开照片目录", command=self._openCaptureDir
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
        ## 镜头分组由相机选择框驱动，默认CAM1；不提供独立筛选和刷新按钮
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
        self._positionTree.bind("<Button-3>", self._onPositionRightClick)

    ## @brief 搭建主画面区：带滚动条的 Frame+Canvas，尺寸随缩放变化
    #  @param parent 父容器
    def _buildCanvasPanel(self, parent: ttk.Frame) -> None:
        canvasFrame: ttk.LabelFrame = ttk.LabelFrame(
            parent, text="实时画面（单路原图，坐标基准）", padding=PADDING
        )
        canvasFrame.pack(fill=tk.BOTH, expand=True, pady=PADDING)
        canvasContainer: ttk.Frame = ttk.Frame(canvasFrame)
        canvasContainer.pack(fill=tk.BOTH, expand=True)
        self._canvas: tk.Canvas = tk.Canvas(
            canvasContainer,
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
        self._canvas.grid(row=0, column=0, sticky=tk.NSEW)
        self._canvasScrollX.grid(row=1, column=0, sticky=tk.EW)
        self._canvasScrollY.grid(row=0, column=1, sticky=tk.NS)
        canvasContainer.grid_rowconfigure(ARRAY_FIRST_INDEX, weight=INDEX_STEP)
        canvasContainer.grid_rowconfigure(INDEX_STEP, weight=NUMERIC_MIN)
        canvasContainer.grid_columnconfigure(ARRAY_FIRST_INDEX, weight=INDEX_STEP)
        canvasContainer.grid_columnconfigure(INDEX_STEP, weight=NUMERIC_MIN)
        self._canvas.bind("<ButtonPress-1>", self._onMouseDown)
        self._canvas.bind("<B1-Motion>", self._onMouseMove)
        self._canvas.bind("<ButtonRelease-1>", self._onMouseUp)
        self._canvas.bind("<Double-Button-1>", self._onRedrawRoi)
        self._canvas.bind("<Configure>", self._onCanvasConfigure)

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

    ## @brief 搭建标定参数区：预置为远端小色环优化的最小值，只读展示不可改
    #  @param parent 父容器
    def _buildParamPanel(self, parent: ttk.Frame) -> None:
        paramFrame: ttk.LabelFrame = ttk.LabelFrame(
            parent, text="标定参数（已预置最小值，适配远端小色环）", padding=PADDING
        )
        paramFrame.pack(fill=tk.X)
        ttk.Label(
            paramFrame, text="参数已按远处小色环预制为最小值，无需选择",
            wraplength=STATUS_WRAP_LENGTH,
        ).pack(fill=tk.X)
        paramFields: tuple[tuple[str, int], ...] = (
            ("圆心半径 ring_radius", RING_RADIUS_DEFAULT),
            ("采样半径 sample_radius", RING_SAMPLE_RADIUS),
            ("最小间距 min_ring_distance", MIN_RING_DISTANCE),
            ("标记下限 marker_min_radius", MARKER_MIN_RADIUS_DEFAULT),
        )
        for labelText, presetValue in paramFields:
            ttk.Label(
                paramFrame, text=f"{labelText}：{presetValue}（固定）"
            ).pack(fill=tk.X)

    ## @brief 搭建标定操作区
    #  @param parent 父容器
    def _buildControlPanel(self, parent: ttk.Frame) -> None:
        controlFrame: ttk.LabelFrame = ttk.LabelFrame(
            parent, text="标定操作", padding=PADDING
        )
        controlFrame.pack(fill=tk.X)
        ## 主流程：框 ROI、点 5 个圆心后，点"更新"即时写盘
        ## 辅助操作两列（视图/清空）
        auxGrid: ttk.Frame = ttk.Frame(controlFrame)
        auxGrid.pack(fill=tk.X)
        for index, (labelText, command) in enumerate([
            ("返回全图", self._exitRoiZoom), ("放大ROI", self._zoomToCurrentRoi),
            ("清空当前", self._clearCurrent),
        ]):
            ttk.Button(auxGrid, text=labelText, command=command).grid(
                row=index // 2, column=index % 2, sticky=tk.EW, padx=2, pady=2
            )
        auxGrid.columnconfigure(ARRAY_FIRST_INDEX, weight=INDEX_STEP)
        auxGrid.columnconfigure(ARRAY_SECOND_INDEX, weight=INDEX_STEP)
        ## 货位号由清单选中带入，仅保留更新按钮
        ttk.Button(
            controlFrame, text="更新", command=self._updateCurrentPosition
        ).pack(fill=tk.X, pady=PADDING)

    ## @brief 搭建色号说明区，色号按 mapping.xml 的 colorCodes 自动带入
    #  @param parent 父容器
    def _buildColorPanel(self, parent: ttk.Frame) -> None:
        colorFrame: ttk.LabelFrame = ttk.LabelFrame(
            parent, text="色号说明", padding=PADDING
        )
        colorFrame.pack(fill=tk.X)
        ttk.Label(
            colorFrame,
            text="色号按映射表自动带入，无需标注颜色",
            wraplength=STATUS_WRAP_LENGTH,
        ).pack(fill=tk.X)

    ## @brief 写状态栏
    #  @param message 提示文本
    def _setStatus(self, message: str) -> None:
        self._statusVar.set(message)

    ## @brief 标注编辑门禁：相机未打开时禁止重标、拖拽、清空与写盘
    #  @param action 操作名称，仅用于状态提示
    #  @return 允许编辑返回 True；相机未打开返回 False
    def _requireOpenCameraForEdit(self, action: str) -> bool:
        if self._capture is not None and self._currentFrame is not None:
            return True
        self._setStatus(f"请先打开相机，再{action}")
        return False

    ## @brief 释放当前相机句柄；内部切换使用，不写“相机已关闭”状态
    #  @return 无
    def _releaseOpenCamera(self) -> None:
        if self._capture is None:
            return
        self._capture.release()
        self._capture = None
        self._openCameraIndex = None
        self._currentFrame = None
        self._hsvFrame = None
        self._exitRoiZoom(redraw=False)

    ## @brief 打开指定相机路号；若已有相机先释放，避免切换时句柄占用
    #  @param cameraIndex 界面路号（1~10）
    #  @param switchFromOpen 是否由相机切换触发；手动打开为 False
    #  @return 无
    def _openCameraByIndex(self, cameraIndex: int,
                           switchFromOpen: bool = False) -> None:
        self._clearActualColorCache()
        if self._capture is not None:
            if not switchFromOpen:
                self._setStatus("相机已打开，请先关闭")
                return
            self._releaseOpenCamera()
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
            f"档位 {profile.frameWidth}x{profile.frameHeight} {profile.frameFourcc or '默认'}）"
        )

    ## @brief 打开当前界面选中的相机路号
    def _openCamera(self) -> None:
        self._openCameraByIndex(int(self._cameraCombo.get()))

    ## @brief 把当前原始帧按实际分辨率拍照存盘，并在状态栏给出完整路径
    def _capturePhoto(self) -> None:
        if self._capture is None or self._currentFrame is None:
            self._setStatus("请先打开相机，再拍照")
            return
        cameraIndex: int = self._openCameraIndex or int(self._cameraCombo.get())
        try:
            savedPath: Path = captureFrame(self._currentFrame, CAPTURE_DIR, cameraIndex)
        except (EdgeError, OSError) as error:
            messagebox.showerror("拍照失败", str(error))
            return
        frameHeight: int = int(self._currentFrame.shape[ARRAY_FIRST_INDEX])
        frameWidth: int = int(self._currentFrame.shape[ARRAY_SECOND_INDEX])
        self._setStatus(f"已拍照 {frameWidth}x{frameHeight}：{savedPath}")

    ## @brief 在系统文件管理器中打开拍照目录
    def _openCaptureDir(self) -> None:
        try:
            CAPTURE_DIR.mkdir(parents=True, exist_ok=True)
            if os.name == "nt":
                os.startfile(str(CAPTURE_DIR))  # type: ignore[attr-defined]
            else:
                subprocess.Popen(["xdg-open", str(CAPTURE_DIR)])
        except OSError as error:
            messagebox.showerror("打开目录失败", str(error))

    ## @brief 周期刷新画面
    def _updateFrame(self) -> None:
        if self._capture is not None:
            try:
                frame: np.ndarray = readFrame(self._capture)
                self._currentFrame = frame
                self._hsvFrame = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)
                self._renderFrameOnCanvas(frame)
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
        viewportWidth: int = max(
            DISPLAY_MIN_SIZE, int(self._canvas.winfo_width()) or self._canvasViewportWidth
        )
        viewportHeight: int = max(
            DISPLAY_MIN_SIZE, int(self._canvas.winfo_height()) or self._canvasViewportHeight
        )
        scale: float = clampFloat(
            min(viewportWidth / roiWidth, viewportHeight / roiHeight),
            DISPLAY_SCALE_MIN,
            DISPLAY_SCALE_MAX,
        )
        if not math.isfinite(scale):
            scale = DISPLAY_SCALE_MAX
        self._roiZoomActive = True
        self._roiZoomOrigin = (x1, y1)
        self._roiZoomScale = scale
        self._displayScale = scale
        self._canvas.xview_moveto(SCROLL_MIN)
        self._canvas.yview_moveto(SCROLL_MIN)
        self._renderFrameOnCanvas(frame)
        self._setStatus(
            f"已进入 ROI 局部放大标点（{roiWidth}x{roiHeight}，"
            f"基准 {scale:.2f}×）；点选 5 个圆心后点『返回全图』"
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
        self._displaySourceImage = None
        self._canvas.xview_moveto(SCROLL_MIN)
        self._canvas.yview_moveto(SCROLL_MIN)
        if redraw:
            if self._currentFrame is None:
                self._renderPlaceholderFrame()
            else:
                self._renderFrameOnCanvas(self._currentFrame)
            self._setStatus("已返回全图显示")

    ## @brief 取当前显示源 PIL 图，供画面重绘复用
    #  @return 当前显示源图
    def _currentDisplayImage(self) -> Image.Image:
        if self._displaySourceImage is not None:
            return self._displaySourceImage
        frame: np.ndarray | None = self._currentFrame
        if frame is None:
            return Image.new("RGB", (DISPLAY_MIN_SIZE, DISPLAY_MIN_SIZE))
        return Image.fromarray(cv2.cvtColor(frame, cv2.COLOR_BGR2RGB))

    ## @brief 计算适配实际视口的显示倍率（4K 缩到当前画布可用尺寸）
    #  @param imageWidth 原图宽
    #  @param imageHeight 原图高
    #  @return 适配显示倍率
    def _fitScale(self, imageWidth: int, imageHeight: int) -> float:
        safeWidth: int = max(DISPLAY_MIN_SIZE, imageWidth)
        safeHeight: int = max(DISPLAY_MIN_SIZE, imageHeight)
        actualWidth: int = int(self._canvas.winfo_width())
        actualHeight: int = int(self._canvas.winfo_height())
        viewportWidth: int = (
            actualWidth if actualWidth > NUMERIC_MIN else self._canvasViewportWidth
        )
        viewportHeight: int = (
            actualHeight if actualHeight > NUMERIC_MIN else self._canvasViewportHeight
        )
        viewportWidth = max(DISPLAY_MIN_SIZE, viewportWidth)
        viewportHeight = max(DISPLAY_MIN_SIZE, viewportHeight)
        scale: float = min(
            viewportWidth / safeWidth,
            viewportHeight / safeHeight,
            DISPLAY_SCALE_MAX,
        )
        return max(DISPLAY_SCALE_MIN, min(DISPLAY_SCALE_MAX, scale))

    ## @brief 画布尺寸变化：记录可用视口，未手动缩放时按新视口重算适配
    #  @param event Canvas Configure 事件
    def _onCanvasConfigure(self, event: tk.Event[tk.Canvas]) -> None:
        width: int = int(self._canvas.winfo_width())
        height: int = int(self._canvas.winfo_height())
        if width <= NUMERIC_MIN or height <= NUMERIC_MIN:
            return
        if width == self._canvasViewportWidth and height == self._canvasViewportHeight:
            return
        self._canvasViewportWidth = width
        self._canvasViewportHeight = height
        if self._roiZoomActive:
            return
        image: Image.Image = self._currentDisplayImage()
        self._displayScale = self._fitScale(image.width, image.height)
        self._applyDisplayedImage(image)

    ## @brief 按当前比例重绘图片并同步滚动区域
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
        ## 控件尺寸由容器自适应，滚动区设为缩放后整图尺寸，放大后才有有效滚动范围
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

    ## @brief 读取指定圆心处的实际色号：基准半径识别，未识别时放宽半径，连续确认
    #  @details 用 recognizeColorAt 按基准半径取内圈等权投票识别绝对色号；
    #           未识别时按补充半径重识一次；
    #           本帧色号入缓存窗口，末尾连续一致帧数达标才更新稳定值，否则维持上次稳定值。
    #  @param cx 圆心 X（原图像素）
    #  @param cy 圆心 Y（原图像素）
    #  @return 稳定色号 0~5；未识别返回 COLOR_UNRECOGNIZED(-1)，-1 同样参与确认
    def _actualColorCode(self, cx: int, cy: int) -> int:
        if self._hsvFrame is None:
            ## 无帧时保留既有缓存不清空，待下一帧继续累积
            return COLOR_UNRECOGNIZED
        center: tuple[int, int] = (cx, cy)
        frameCode: int = recognizeColorAt(
            self._hsvFrame, cx, cy, self._colorEntries, radius=ACTUAL_SAMPLE_RADIUS
        )
        if frameCode == COLOR_UNRECOGNIZED:
            ## 基准半径未识别：放宽到补充半径重识一次，覆盖色块中心偏移
            frameCode = recognizeColorAt(
                self._hsvFrame, cx, cy, self._colorEntries, radius=ACTUAL_FALLBACK_RADIUS
            )
        cache: deque[int] = self._actualColorCodeCache.setdefault(
            center, deque(maxlen=ACTUAL_COLOR_CACHE_FRAMES)
        )
        cache.append(frameCode)
        recent: list[int] = list(cache)[-ACTUAL_CONFIRM_FRAMES:]
        if (
            len(recent) >= ACTUAL_CONFIRM_FRAMES
            and all(code == recent[ARRAY_FIRST_INDEX] for code in recent)
        ):
            self._actualColorStable[center] = recent[ARRAY_FIRST_INDEX]
        return self._actualColorStable.get(center, frameCode)

    ## @brief 清空实际色号缓存及稳定值，换货位/换帧序列时一并清理，避免不同序列帧间串味
    def _clearActualColorCache(self) -> None:
        self._actualColorCodeCache.clear()
        ## 稳定值随缓存一并清空，换货位/换帧序列时不沿用旧序列确认结果，避免串味
        self._actualColorStable.clear()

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
            sampleRadius: int = max(
                DISPLAY_MIN_SIZE,
                int(self._calibrationSettings.sampleRadius * self._displayScale),
            )
            self._canvas.create_rectangle(
                centerX - sampleRadius, centerY - sampleRadius,
                centerX + sampleRadius, centerY + sampleRadius,
                outline=SAMPLE_AREA_COLOR, width=OVERLAY_LINE_WIDTH,
                tags=CANVAS_OVERLAY_TAG,
            )
            self._canvas.create_text(
                centerX,
                centerY - OVERLAY_TEXT_OFFSET,
                text=f"{ring.index}:{ring.colorCode} {COLOR_NAMES[ring.colorCode]}",
                fill=RING_COLOR,
                tags=CANVAS_OVERLAY_TAG,
            )
            self._canvas.create_text(
                centerX,
                centerY + OVERLAY_TEXT_OFFSET,
                text=f"({ring.cx},{ring.cy})",
                fill=RING_COLOR,
                tags=CANVAS_OVERLAY_TAG,
            )
            # 期望块在上、实际块在下：从坐标文字下方一个边长处起排，避免与坐标文字压叠；
            # 方块以圆心 X 为中心，短标签置于块右侧，亮度填充由 RGB 三元组转成 #RRGGBB。
            # 色块固定屏幕像素，不随画面缩放放大，避免高倍缩放时溢出。
            swatchSize: int = SWATCH_SIZE_PX
            swatchLeft: int = centerX - swatchSize // CENTER_DIVISOR
            swatchRight: int = swatchLeft + swatchSize
            expectedTop: int = centerY + OVERLAY_TEXT_OFFSET + swatchSize
            expectedBottom: int = expectedTop + swatchSize
            actualTop: int = expectedBottom + SWATCH_GAP_PX
            actualBottom: int = actualTop + swatchSize
            expectedCode: int = ring.colorCode
            expectedFill: str = SWATCH_UNRECOGNIZED_FILL
            expectedLabel: str = "期? 未识别"
            if COLOR_CODE_MIN <= expectedCode <= USABLE_COLOR_MAX:
                expectedRed, expectedGreen, expectedBlue = COLOR_PRINT_RGB[expectedCode]
                expectedFill = (
                    f"#{expectedRed:02X}{expectedGreen:02X}{expectedBlue:02X}"
                )
                expectedLabel = f"期{expectedCode} {COLOR_NAMES[expectedCode]}"
            self._canvas.create_rectangle(
                swatchLeft, expectedTop, swatchRight, expectedBottom,
                fill=expectedFill, outline=RING_COLOR,
                tags=CANVAS_OVERLAY_TAG,
            )
            self._canvas.create_text(
                swatchRight + OVERLAY_TEXT_OFFSET,
                expectedTop + swatchSize // CENTER_DIVISOR,
                text=expectedLabel, fill=RING_COLOR,
                tags=CANVAS_OVERLAY_TAG,
            )
            actualCode: int = self._actualColorCode(ring.cx, ring.cy)
            actualFill: str = SWATCH_UNRECOGNIZED_FILL
            actualLabel: str = SWATCH_UNRECOGNIZED_TEXT
            if COLOR_CODE_MIN <= actualCode <= USABLE_COLOR_MAX:
                actualRed, actualGreen, actualBlue = COLOR_PRINT_RGB[actualCode]
                actualFill = f"#{actualRed:02X}{actualGreen:02X}{actualBlue:02X}"
                actualLabel = f"实{actualCode} {COLOR_NAMES[actualCode]}"
            self._canvas.create_rectangle(
                swatchLeft, actualTop, swatchRight, actualBottom,
                fill=actualFill, outline=RING_COLOR,
                tags=CANVAS_OVERLAY_TAG,
            )
            self._canvas.create_text(
                swatchRight + OVERLAY_TEXT_OFFSET,
                actualTop + swatchSize // CENTER_DIVISOR,
                text=actualLabel, fill=RING_COLOR,
                tags=CANVAS_OVERLAY_TAG,
            )
    ## @brief 双击画布：清掉当前 ROI 与圆心以便重标，保留已选货位
    #  @details 双击的前两次单击最多写入临时圆心，这里统一清空；随后拖拽即可重新框 ROI
    #  @param event 画布鼠标事件
    def _onRedrawRoi(self, event: tk.Event[tk.Canvas]) -> None:
        if not self._requireOpenCameraForEdit("双击重标"):
            return
        self._clearActualColorCache()
        self._exitRoiZoom(redraw=False)
        self._roi = None
        self._rings.clear()
        self._dragStart = None
        self._dragCurrent = None
        self._lastRingPoint = None
        self._drawOverlay()
        self._setStatus("已清除当前 ROI，请拖拽框选新 ROI（框完放大后手动点 5 个圆心）")

    ## @brief 左键按下：无 ROI 时框选 ROI，有 ROI 时点选色环圆心
    #  @param event 画布鼠标事件
    def _onMouseDown(self, event: tk.Event[tk.Canvas]) -> None:
        if not self._requireOpenCameraForEdit("画布标注"):
            return
        point: tuple[int, int] = self._canvasToImage(event.x, event.y)
        if self._roi is None:
            self._dragStart = point
            self._dragCurrent = point
            self._drawOverlay()
        else:
            self._onRingClick(point)

    ## @brief 左键拖动：更新 ROI 预览
    #  @param event 画布鼠标事件
    def _onMouseMove(self, event: tk.Event[tk.Canvas]) -> None:
        if self._capture is None or self._dragStart is None:
            return
        self._dragCurrent = self._canvasToImage(event.x, event.y)
        self._drawOverlay()

    ## @brief 左键松开：提交 ROI 并进入 ROI 局部放大态，由人工逐次点选 5 个圆心
    #  @param event 画布鼠标事件
    def _onMouseUp(self, event: tk.Event[tk.Canvas]) -> None:
        if self._capture is None or self._dragStart is None:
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
        self._enterRoiZoom(self._roi)
        self._setStatus("已框选 ROI，请在放大画面中依次点选 5 个色环圆心")

    ## @brief 按货位号从映射表取出该货位的五位色号
    #  @details 色号以 mapping.xml 的 colorCodes 为唯一来源，五位合法性由 MappingLoader 校验
    #  @param position 货位号
    #  @return 该货位按环序号排列的五位色号元组
    #  @raises EdgeError 映射表缺少该货位时抛出
    def _colorCodesForPosition(self, position: str) -> tuple[int, ...]:
        colorCodes: tuple[int, ...] | None = self._mappingColorCodes.get(position)
        if colorCodes is None:
            raise EdgeError(
                ErrorCode.CONFIG,
                f"映射表 mapping.xml 缺少货位 {position} 的 colorCodes，无法带入色号",
            )
        return colorCodes

    ## @brief 点选一个色环圆心：校验位置并记录 XY 坐标，色号按映射表带入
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
        ringIndex: int = len(self._rings) + RING_INDEX_MIN
        position: str = normalizePosition(self._positionVar.get())
        try:
            mappingColorCodes: tuple[int, ...] = self._colorCodesForPosition(position)
        except EdgeError as error:
            self._setStatus(str(error))
            return
        colorCode: int = mappingColorCodes[ringIndex - RING_INDEX_MIN]
        ring: RingPoint = RingPoint(
            index=ringIndex,
            cx=cx,
            cy=cy,
            radius=self._calibrationSettings.ringRadius,
            colorCode=colorCode,
            suggestedHsv=medianHsv,
        )
        self._rings.append(ring)
        self._lastRingPoint = point
        self._drawOverlay()
        self._setStatus(
            f"色环 {ringIndex} 已记录坐标 ({cx},{cy})，"
            f"色号 {colorCode} 按映射表带入，中心 HSV={medianHsv}"
        )

    ## @brief 由当前界面状态构造一条标定记录
    #  @param preserveCamera 是否保留已有货位的原相机归属；普通保存为真，右键移动为假
    #  @return 已去 A- 的货位标定记录
    #  @raises EdgeError ROI 或圆心不足时抛出
    def _buildCurrentRow(self, preserveCamera: bool = True) -> CalibrationRow:
        if self._roi is None:
            raise EdgeError(ErrorCode.CONFIG, "请先框选 ROI")
        if len(self._rings) != RING_COUNT:
            raise EdgeError(
                ErrorCode.CONFIG, f"需要 {RING_COUNT} 个色环圆心，当前 {len(self._rings)} 个"
            )
        position: str = normalizePosition(self._positionVar.get())
        savedRow: CalibrationRow | None = self._savedRowForPosition(position)
        if preserveCamera and savedRow is not None:
            cameraIndex: int = savedRow.cameraIndex
            deviceIndex: int = savedRow.deviceIndex
        else:
            cameraIndex = int(self._cameraCombo.get())
            if cameraIndex < CAMERA_MIN or cameraIndex > len(self._cameraIndices):
                raise EdgeError(
                    ErrorCode.CONFIG,
                    f"配置 camera_indices 仅 {len(self._cameraIndices)} 路，"
                    f"第 {cameraIndex} 路不可用",

                )
            deviceIndex = self._cameraIndices[cameraIndex - CAMERA_MIN]
        return CalibrationRow(
            cameraIndex=cameraIndex,
            deviceIndex=deviceIndex,
            position=position,
            roi=self._roi,
            rings=list(self._rings),
            referenceWidth=self._referenceWidth,
            referenceHeight=self._referenceHeight,
            isCalibration=savedRow.isCalibration if savedRow is not None else True,
        )

    ## @brief 清空当前 ROI、圆心与拖动状态
    def _clearCurrent(self) -> None:
        if not self._requireOpenCameraForEdit("清空当前标定"):
            return
        # 换货位/换帧序列，清空实际色缓存避免串味
        self._clearActualColorCache()
        self._exitRoiZoom(redraw=False)
        self._roi = None
        self._rings.clear()
        self._dragStart = None
        self._dragCurrent = None
        self._lastRingPoint = None
        self._selectedRowPosition = None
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
        flags: dict[str, bool] = readCalibrationFlags(GEOMETRY_PATH)
        rows: list[CalibrationRow] = []
        for camera in geometry.cameras:
            for position in camera.positions:
                rings: list[RingPoint] = []
                try:
                    mappingColorCodes: tuple[int, ...] = self._colorCodesForPosition(
                        position.position
                    )
                except EdgeError:
                    mappingColorCodes = ()
                for ring in position.rings:
                    ringIndex: int = int(ring.index)
                    colorCode: int = int(ring.colorIndex)
                    if ringIndex - RING_INDEX_MIN < len(mappingColorCodes):
                        colorCode = mappingColorCodes[ringIndex - RING_INDEX_MIN]
                    rings.append(
                        RingPoint(
                            index=ringIndex,
                            cx=int(ring.cx),
                            cy=int(ring.cy),
                            radius=int(ring.radius),
                            colorCode=colorCode,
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
                        isCalibration=flags.get(position.position, True),
                    )
                )
        return rows

    ## @brief 启动时用 MappingLoader 读 position→toolId 与五位色号，并按几何归属镜头分组
    def _loadPositionList(self) -> None:
        mappingItems: tuple[MappingItem, ...] = ()
        try:
            mappingItems = MappingLoader().load(str(MAPPING_PATH)).items
        except EdgeError as error:
            self._setStatus(f"映射表读取失败，货位清单为空：{error}")
        self._mappingColorCodes = {
            mappingItem.position: mappingItem.colorCodes for mappingItem in mappingItems
        }
        # 换货位/换帧序列，清空实际色缓存避免串味
        self._clearActualColorCache()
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
        self._refreshSummary()

    ## @brief 按镜头筛选并刷新货位清单 Treeview
    def _refreshPositionTree(self) -> None:
        self._positionTree.delete(*self._positionTree.get_children())
        filterLabel: str = self._positionFilterVar.get()
        selectedCamera: int = parseFiniteInt(
            filterLabel[len("CAM"):], NUMERIC_MIN, CAMERA_MIN, CAMERA_MAX
        )
        calibrated: set[str] = {
            row.position for row in self._calibrationRows if row.isCalibration
        }
        known: set[str] = {entry.position for entry in self._positionEntries}
        for entry in self._positionEntries:
            if entry.cameraIndex != selectedCamera:
                continue
            self._positionTree.insert(
                "", tk.END,
                values=(
                    entry.position,
                    entry.toolId,
                    CALIBRATED_YES if entry.position in calibrated else CALIBRATED_NO,
                    formatPresetColorCodes(self._mappingColorCodes.get(entry.position)),
                ),
            )
        ## mapping 里没有但 geometry 已有的货位也补进清单，便于核对与清理
        for row in self._calibrationRows:
            if row.position in known:
                continue
            if row.cameraIndex != selectedCamera:
                continue
            self._positionTree.insert(
                "", tk.END,
                values=(
                    row.position, "",
                    CALIBRATED_YES if row.isCalibration else CALIBRATED_NO,
                    formatPresetColorCodes(self._mappingColorCodes.get(row.position)),
                ),
            )

    ## @brief 货位清单右键：显示“移动到 CAMn”菜单
    #  @param event 右键事件
    def _onPositionRightClick(self, event: tk.Event[ttk.Treeview]) -> None:
        itemId: str = self._positionTree.identify_row(event.y)
        if not itemId:
            return
        self._positionTree.selection_set(itemId)
        values: tuple[str, ...] = tuple(self._positionTree.item(itemId, "values"))
        if not values:
            return
        position: str = str(values[ARRAY_FIRST_INDEX])
        menu: tk.Menu = tk.Menu(self, tearoff=0)
        for cameraIndex in range(CAMERA_MIN, len(self._cameraIndices) + 1):
            menu.add_command(
                label=f"移动到 CAM{cameraIndex}",
                command=lambda target=cameraIndex: self._movePositionToCamera(
                    position, target,
                ),
            )
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()

    ## @brief 把指定货位移动到目标相机；只改归属，不复制ROI和圆心
    #  @param position 去 A- 的货位号
    #  @param cameraIndex 目标相机路号
    #  @return 无
    def _movePositionToCamera(self, position: str, cameraIndex: int) -> None:
        unsavedPosition: str | None = self._currentUnsavedPosition()
        if unsavedPosition is not None:
            answer: bool | None = messagebox.askyesnocancel(
                "未保存定位",
                f"货位 {unsavedPosition} 的定位尚未保存，是否保存后再移动？",
            )
            if answer is None:
                self._setStatus("已取消移动，当前定位保持不变")
                return
            if answer and not self._saveCurrentRowCore(refreshTree=False):
                self._setStatus("当前定位保存失败，已取消移动")
                return
        rowIndex: int | None = next(
            (
                index for index, row in enumerate(self._calibrationRows)
                if row.position == position
            ),
            None,
        )
        if rowIndex is None:
            self._setStatus(f"货位 {position} 尚无定位数据，不能移动")
            return
        currentRow: CalibrationRow = self._calibrationRows[rowIndex]
        if currentRow.cameraIndex == cameraIndex:
            self._setStatus(f"货位 {position} 已在 CAM{cameraIndex}")
            return
        if any(
            row.position == position and row.cameraIndex == cameraIndex
            for index, row in enumerate(self._calibrationRows)
            if index != rowIndex
        ):
            self._setStatus(f"CAM{cameraIndex} 已存在货位 {position}，不能重复移动")
            return
        originalRows: list[CalibrationRow] = list(self._calibrationRows)
        deviceIndex: int = self._cameraIndices[cameraIndex - CAMERA_MIN]
        movedRow: CalibrationRow = replace(
            currentRow, cameraIndex=cameraIndex, deviceIndex=deviceIndex,
        )
        self._calibrationRows[rowIndex] = movedRow
        if not self._writeConfigNow():
            self._calibrationRows = originalRows
            self._setStatus(f"货位 {position} 移动写盘失败，已保留原归属")
            return
        for entry in self._positionEntries:
            if entry.position == position:
                entry.cameraIndex = cameraIndex
                break
        self._clearActualColorCache()
        self._positionFilterVar.set(f"CAM{cameraIndex}")
        self._cameraCombo.set(str(cameraIndex))
        if self._capture is not None:
            self._openCameraByIndex(cameraIndex, switchFromOpen=True)
        self._refreshPositionTreeQuietly()
        self._refreshSummary()
        self._setStatus(
            f"货位 {position} 已移动到 CAM{cameraIndex}，geometry.xml 已更新"
        )

    ## @brief 在抑制 Treeview 选中事件的前提下刷新货位清单
    def _refreshPositionTreeQuietly(self) -> None:
        self._suppressPositionSelection = True
        try:
            self._refreshPositionTree()
        finally:
            self._suppressPositionSelection = False

    ## @brief 查找已保存的货位行
    #  @param position 去 A- 后的货位号
    #  @return 命中的标定行；未找到返回 None
    def _savedRowForPosition(self, position: str) -> CalibrationRow | None:
        return next(
            (row for row in self._calibrationRows if row.position == position), None
        )

    ## @brief 取当前界面上 5 个圆心的几何数据，用于判断定位是否已改动
    #  @return 每项为（环号, cx, cy, radius）的元组
    def _currentRingGeometry(self) -> tuple[tuple[int, int, int, int], ...]:
        return tuple(
            (int(ring.index), int(ring.cx), int(ring.cy), int(ring.radius))
            for ring in self._rings
        )

    ## @brief 判断当前货位是否存在尚未写入配置文件的定位改动
    #  @return 有改动时返回货位号；无改动返回 None
    def _currentUnsavedPosition(self) -> str | None:
        if self._roi is None and not self._rings:
            return None
        rawPosition: str = str(self._positionVar.get()).strip()
        if not rawPosition:
            return "当前货位" if self._roi is not None or self._rings else None
        try:
            position: str = normalizePosition(rawPosition)
        except EdgeError:
            position = rawPosition
        savedRow: CalibrationRow | None = self._savedRowForPosition(position)
        if savedRow is None:
            return position
        savedRings: tuple[tuple[int, int, int, int], ...] = tuple(
            (int(ring.index), int(ring.cx), int(ring.cy), int(ring.radius))
            for ring in savedRow.rings
        )
        ## 相机下拉只是查看上下文，切换相机不算定位修改；归属移动只能由右键菜单显式触发
        if self._roi != savedRow.roi or self._currentRingGeometry() != savedRings:
            return position
        return None

    ## @brief 恢复货位清单选中项，用于取消切换时留在原货位
    #  @param position 要恢复的货位号；空字符串表示清空选中
    def _restorePositionTreeSelection(self, position: str) -> None:
        self._suppressPositionSelection = True
        try:
            children: tuple[str, ...] = tuple(self._positionTree.get_children())
            if not position:
                if children:
                    self._positionTree.selection_remove(*children)
                return
            for item in children:
                values: tuple[str, ...] = tuple(self._positionTree.item(item, "values"))
                if values and str(values[ARRAY_FIRST_INDEX]) == position:
                    self._positionTree.selection_set(item)
                    return
            if children:
                self._positionTree.selection_remove(*children)
        finally:
            self._suppressPositionSelection = False

    ## @brief 保存当前货位定位到内存清单并写盘，不弹确认框
    #  @param refreshTree 是否在成功后刷新货位清单
    #  @return True 表示已写入配置文件；False 表示构造失败或写盘失败
    def _saveCurrentRowCore(self, *, refreshTree: bool = True) -> bool:
        if not self._requireOpenCameraForEdit("保存货位定位"):
            return False
        try:
            row: CalibrationRow = self._buildCurrentRow()
        except EdgeError as error:
            messagebox.showerror("更新货位失败", str(error))
            return False
        originalRows: list[CalibrationRow] = list(self._calibrationRows)
        originalSelected: str | None = self._selectedRowPosition
        replaced: bool = False
        for index, existing in enumerate(self._calibrationRows):
            if existing.position == row.position:
                self._calibrationRows[index] = row
                replaced = True
                break
        if not replaced:
            self._calibrationRows.append(row)
        self._selectedRowPosition = row.position
        saved: bool = self._writeConfigNow()
        if not saved:
            self._calibrationRows = originalRows
            self._selectedRowPosition = originalSelected
            if refreshTree:
                self._refreshPositionTreeQuietly()
            self._setStatus(f"货位 {row.position} 写盘失败，已保留原定位状态")
            return False
        if refreshTree:
            self._refreshPositionTreeQuietly()
        actionLabel: str = "更新" if replaced else "新增"
        self._setStatus(
            f"货位 {row.position} 已{actionLabel}，"
            f"当前清单 {len(self._calibrationRows)} 条；已即时写入配置文件"
        )
        return True

    ## @brief 选中货位：载入已有 ROI/5 圆心到画面与输入框
    #  @param event Treeview 选择事件
    def _onPositionSelected(self, event: tk.Event[ttk.Treeview]) -> None:
        if self._suppressPositionSelection:
            return
        selection: tuple[str, ...] = self._positionTree.selection()
        if not selection:
            return
        values: tuple[str, ...] = tuple(
            self._positionTree.item(selection[ARRAY_FIRST_INDEX], "values")
        )
        position: str = str(values[ARRAY_FIRST_INDEX])
        unsavedPosition: str | None = self._currentUnsavedPosition()
        if unsavedPosition is not None:
            answer: bool | None = messagebox.askyesnocancel(
                "未保存定位",
                f"货位 {unsavedPosition} 的定位尚未保存，是否保存？",
            )
            if answer is None:
                self._restorePositionTreeSelection(unsavedPosition)
                self._setStatus("已取消切换货位，当前定位保持不变")
                return
            if answer and not self._saveCurrentRowCore(refreshTree=False):
                self._restorePositionTreeSelection(unsavedPosition)
                return
        # 换货位/换帧序列，清空实际色缓存避免串味
        self._clearActualColorCache()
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
        try:
            mappingColorCodes: tuple[int, ...] = self._colorCodesForPosition(position)
        except EdgeError:
            mappingColorCodes = ()
        self._rings = [
            RingPoint(
                index=ring.index, cx=ring.cx, cy=ring.cy, radius=ring.radius,
                colorCode=(
                    mappingColorCodes[ring.index - RING_INDEX_MIN]
                    if ring.index - RING_INDEX_MIN < len(mappingColorCodes)
                    else ring.colorCode
                ),
                suggestedHsv=ring.suggestedHsv,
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
            ## 退出放大态后须按当前画面重算缩放再重绘，否则点位按旧倍率偏移
            self._renderFrameOnCanvas(self._currentFrame)
        self._setStatus(
            f"已载入货位 {position}：ROI={row.roi}，"
            f"圆心 {len(row.rings)} 个，可编辑后『更新该货位』"
        )

    ## @brief 用当前 ROI/圆心新增或覆盖选中货位，写盘前弹窗确认
    def _updateCurrentPosition(self) -> None:
        if not self._requireOpenCameraForEdit("更新货位"):
            return
        try:
            row: CalibrationRow = self._buildCurrentRow()
        except EdgeError as error:
            messagebox.showerror("更新货位失败", str(error))
            return
        if not messagebox.askyesno(
            "更新定位确认",
            f"确定保存货位 {row.position} 的新定位吗？",
        ):
            self._setStatus("已取消更新货位，未写入配置文件")
            return
        self._saveCurrentRowCore(refreshTree=True)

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

    ## @brief 主相机选择变化时同步镜头配置区、货位清单，并自动切换已打开相机
    #  @param event Combobox 选择事件
    def _onCameraSelected(self, event: tk.Event[ttk.Combobox]) -> None:
        cameraIndex: int = int(self._cameraCombo.get())
        self._syncLensInputs(cameraIndex)
        self._positionFilterVar.set(f"CAM{cameraIndex}")
        self._refreshPositionTreeQuietly()
        if self._capture is not None:
            self._openCameraByIndex(cameraIndex, switchFromOpen=True)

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
        # 换帧序列，清空实际色缓存避免串味
        self._clearActualColorCache()
        self._exitRoiZoom(redraw=False)
        self._renderFrameOnCanvas(frame)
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

    ## @brief 把当前 10 路镜头配置与标定参数写回 config.ini（写后回读）
    def _saveCameraConfig(self) -> None:
        if not messagebox.askyesno(
            "配置写回确认",
            f"即将把 10 路分辨率/FOURCC/焦点/变焦与标定参数写入：\n{self._configPath}\n"
            "是否修改？",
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
        self._setStatus(f"config.ini 写回并回读校验通过（{len(updates)} 项）")

    ## @brief 即时落盘：自检通过后立即写 geometry.xml 与 color_palette.xml（无确认弹窗）
    #  @return True 表示写盘成功
    def _writeConfigNow(self) -> bool:
        rows: list[CalibrationRow] = list(self._calibrationRows)
        if not rows:
            ## 生产 loader 要求至少1相机，空 geometry 不合法：拒绝写空、保留原文件
            return False
        try:
            validateRows(rows, self._colorEntries)
            geometryRoot: ET.Element = buildGeometryXml(rows)
            paletteRoot: ET.Element = buildColorPaletteXml(self._colorEntries)
            verifyWithProductionLoaders(geometryRoot, paletteRoot)
            writeXmlFile(geometryRoot, GEOMETRY_PATH)
            writeXmlFile(paletteRoot, COLOR_PALETTE_PATH)
        except (EdgeError, OSError):
            return False
        return True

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
