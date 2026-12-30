"""色环识别改造 e3 阶段标定软件：只读配置、实时取帧、框选 ROI、采样 HSV、自检并导出两张 XML。"""
from __future__ import annotations

import sys
from pathlib import Path

## 直接双击/直接运行本文件时 sys.path 不含项目根；补入后 edge.* 绝对导入才能解析
_PROJECT_ROOT = str(Path(__file__).resolve().parents[3])
if _PROJECT_ROOT not in sys.path:
    sys.path.insert(0, _PROJECT_ROOT)

import configparser
import math
import os
import re
import subprocess
import tkinter as tk
import tkinter.messagebox as messagebox
import tkinter.ttk as ttk
import xml.etree.ElementTree as ET
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from time import monotonic
from typing import Any

import cv2  # type: ignore
import numpy as np
from PIL import Image, ImageTk  # type: ignore

from edge.exceptions import EdgeError, ErrorCode
from edge.infra.camera_identity import (
    CAMERA_IDENTITY_KEY_PREFIX,
    CAMERA_IDENTITY_PROBE_MAX_KEY,
    CameraBinding,
    listUsbVideoDevices,
    readCameraIdentities,
    resolveCameraBindings,
)
from edge.infra.color_code_constants import WILDCARD_CODE
from edge.infra.color_palette_loader import ColorPaletteLoader
from edge.infra.config_manager import resolvePlatformOverridePath
from edge.infra.mapping_loader import MappingItem, MappingLoader
from edge.infra.mapping_loader import normalizePosition as normalizeMappingPosition
from edge.modules.recognition.color_band_roi import (
    DEFAULT_MISPLACED_MIN_WINDOW_CONFIDENCE,
    ColorBandRoiConfig,
    ColorBandRoiResult,
    analyzeColorBandRoi,
    decideAlertType,
    formatRoiBandResult,
)
from edge.modules.recognition.color_sampling import (
    RingColorSample,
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
## @brief 颜色表产物路径
COLOR_PALETTE_PATH: Path = OUTPUT_DIR / "color_palette.xml"
## @brief 色带ROI定位产物路径；唯一事实源，含全部货位归属/层号/映射与已标定ROI
COLOR_BAND_ROI_PATH: Path = OUTPUT_DIR / "color_band_roi.xml"
## @brief 映射表路径：已融入 color_band_roi.xml，复用同一文件
MAPPING_PATH: Path = COLOR_BAND_ROI_PATH
## @brief 默认基准尺寸（定位文件缺失时的占位图尺寸）
DEFAULT_REFERENCE_WIDTH: int = 640
DEFAULT_REFERENCE_HEIGHT: int = 480
## @brief config.ini 节标题行匹配
CONFIG_SECTION_PATTERN: re.Pattern[str] = re.compile(r"^\s*\[([^\]]+)\]\s*$")

## @brief 配置节名：相机参数
USB_SECTION: str = "usb"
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
## @brief 有效 ROI 的最小边长
MIN_ROI_SIZE: int = 10
## @brief ROI色带辅助识别细框ROI最小边长；允许只框很窄的一条色带
ROI_BAND_MIN_SIZE: int = 2
## @brief ROI色带辅助识别结果文本高度
ROI_BAND_TEXT_HEIGHT: int = 12
## @brief 点击取色：低于该饱和度或亮度判为黑色分隔
PICK_BLACK_SAT_MAX: int = 45
PICK_BLACK_V_MAX: int = 75
## @brief 点击取色的采样半径
PICK_SAMPLE_RADIUS: int = 3
## @brief ROI色带识别固定参数（宏，不再暴露UI设置）
ROI_BAND_DIRECTION: str = "自动"
ROI_BAND_SCAN_WINDOW: int = 10
ROI_BAND_SCAN_STEP: int = 2
ROI_BAND_GRAY_SAT_RATIO: float = 0.80
## @brief 生产口径判定阈值：从config.ini [recognition]读取，缺省与生产默认一致
PROD_SECTION_RECOGNITION: str = "recognition"
PROD_KEY_LOW_S: str = "color_band_low_s"
PROD_KEY_GRAY_SAT_HARD_MAX: str = "color_band_gray_sat_hard_max"
PROD_KEY_MIN_STRUCTURE_CONFIDENCE: str = "color_band_min_structure_confidence"
DEFAULT_PROD_LOW_S: int = 60
DEFAULT_PROD_GRAY_SAT_HARD_MAX: int = 60
DEFAULT_PROD_MIN_STRUCTURE_CONFIDENCE: float = 0.30
## @brief ROI短边建议下限；低于该值时生产口径下抗噪余量不足，仅提示不阻断
ROI_BAND_RECOMMENDED_MIN_SIDE: int = 20
## @brief 生产三态判定结果的显示文案
PROD_ALERT_TEXT: dict[str, str] = {
    "none": "放对",
    "misplaced": "放错",
    "missing": "没有",
}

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
RED_RING_SECOND_MIN: int = 165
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
## @brief USB设备绑定面板折叠按钮文案
BIND_SHOW_TEXT: str = "USB设备绑定（CAM1~CAM10） ▸"
BIND_HIDE_TEXT: str = "收起设备绑定 ▾"
## @brief 设备绑定可选的最大CAM路数
BIND_MAX_CAMERAS: int = 10
## @brief 绑定下拉里的"不绑定"占位项
BIND_NONE_OPTION: str = "不绑定"
## @brief 绑定面板滚动区高度（适配小屏幕，10路下拉在此区滚动，保存按钮常驻区外）
BIND_SCROLL_HEIGHT: int = 280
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
## @brief 单次取帧的空帧重试次数；切换相机头几帧偶发空帧属正常
READ_FRAME_RETRIES: int = 3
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
## @brief ROI色带辅助识别中本体/无效长段排除颜色
BODY_EXCLUDE_COLOR: str = "#808080"
## @brief ROI色带辅助识别中灰色/黑色隔断带颜色
ROI_BAND_SEPARATOR_COLOR: str = "#555555"
## @brief ROI色带辅助识别色段显示颜色
ROI_BAND_COLORS: dict[int | None, str] = {
    0: "#FF3333", 1: "#FFAA00", 2: "#CCFF00", 3: "#33FF33",
    4: "#33FFCC", 5: "#66CCFF", None: "#FFFFFF",
}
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
## @brief 点圆心后的局部微调搜索半径
CENTER_REFINE_SEARCH_RADIUS: int = 2
## @brief 圆心微调评分窗口边长，5×5共25像素
CENTER_REFINE_WINDOW_SIZE: int = 5
## @brief 圆心微调最小增益；不超过该增益时不移动，避免噪声拖动圆心
CENTER_REFINE_MIN_GAIN: int = 2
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
## @brief 色带ROI定位根节点名
XML_COLOR_BAND_ROI_ROOT: str = "colorBandRoiLayout"
## @brief 调色板色相范围（e1 color_palette_loader 约定）
XML_H_RANGE: str = f"0-{HSV_H_MAX}"
## @brief 几何 camera 节点名
XML_CAMERA_NODE: str = "camera"
## @brief 几何 position 节点名
XML_POSITION_NODE: str = "position"
## @brief 几何 roi 节点名
XML_ROI_NODE: str = "roi"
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
    ## @brief 颜色码（0~5与保留空位色10）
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
#  @param colors 0~5 颜色条目字典，255 表示不判断位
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




## @brief 识别画面某坐标点的颜色色号：0~5 六色之一，非六色或不可信返回 -1
#  @details 独立纯函数、不依赖 GUI，复用 color_sampling 的生产同口径实现。
#           圆盘内采用与生产同口径的内圈等权投票，只有胜出色号在 0~5 且一致率达标才返回色号，
#           否则返回 -1 表示"没认出"；-1 只作返回值，不得写入 geometry/mapping。
#  @param hsvFrame 当前帧 HSV 三通道数组
#  @param cx 圆心 X（原图像素）
#  @param cy 圆心 Y（原图像素）
#  @param colors 0~5 颜色条目字典，255 表示不判断位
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
    ## 与生产IniConfigManager同源：按平台宏叠加同目录平台配置覆盖文件
    from edge.infra.config_manager import resolvePlatformOverridePath
    override = resolvePlatformOverridePath(configPath)
    if override is not None:
        parser.read(override, encoding=CONFIG_ENCODING)
    return parser


## @brief 读取生产判色阈值；config.ini缺键或不可读时回退生产默认，保证与生产同源
#  @param configPath config.ini路径
#  @return (lowS低饱和阈值, graySatHardMax灰色硬阈值, minStructureConfidence结构置信度下限)
def readProductionBandThresholds(configPath: Path) -> tuple[int, int, float]:
    parser = configparser.ConfigParser()
    try:
        parser.read(configPath, encoding=CONFIG_ENCODING)
    except (OSError, configparser.Error):
        parser = configparser.ConfigParser()

    ## 缺键或类型非法一律回退默认，判定仍可与生产对齐
    def getInt(key: str, fallback: int) -> int:
        try:
            return int(parser.get(PROD_SECTION_RECOGNITION, key, fallback=fallback))
        except (ValueError, configparser.Error):
            return fallback

    def getFloat(key: str, fallback: float) -> float:
        try:
            return float(parser.get(PROD_SECTION_RECOGNITION, key, fallback=fallback))
        except (ValueError, configparser.Error):
            return fallback

    return (
        getInt(PROD_KEY_LOW_S, DEFAULT_PROD_LOW_S),
        getInt(PROD_KEY_GRAY_SAT_HARD_MAX, DEFAULT_PROD_GRAY_SAT_HARD_MAX),
        getFloat(
            PROD_KEY_MIN_STRUCTURE_CONFIDENCE,
            DEFAULT_PROD_MIN_STRUCTURE_CONFIDENCE,
        ),
    )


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
    fourccText = normalizeFourcc(frameFourcc)
    if fourccText:
        fourccCode: int = int(cv2.VideoWriter_fourcc(*fourccText))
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
def openCamera(deviceIndex: str, frameWidth: int, frameHeight: int,
               frameFourcc: str = FOURCC_DEFAULT) -> Any:
    address: Any = int(deviceIndex) if str(deviceIndex).isdigit() else str(deviceIndex)
    capture: Any = cv2.VideoCapture(address, resolveCaptureBackend())
    if not capture.isOpened():
        capture.release()
        raise EdgeError(ErrorCode.CAPTURE, f"相机设备 {deviceIndex} 打开失败")
    applyFrameSettings(capture, frameWidth, frameHeight, frameFourcc)
    return capture


## @brief 位置绑定探测的占位相机句柄：假装可打开，但从不真正占用设备
class _PlaceholderProbeCapture:
    def isOpened(self) -> bool:
        return True

    def read(self) -> tuple[bool, np.ndarray]:
        return True, np.zeros((1, 1, 3), dtype=np.uint8)

    def get(self, _property: Any) -> float:
        return 0.0

    def release(self) -> None:
        return None


## @brief 标定软件专用cv2代理：位置绑定探测期间不真正打开本机内置摄像头
#  @details 设计意图：位置绑定解析(buildUsbLocationIndexMap)读取 DirectShow 真实
#           枚举表并按 DevicePath 关联 USB 位置，无需探测打开设备；但绑定解析内部
#           仍会以低索引调用 VideoCapture 试开。本代理把低于 minCameraIndex 的
#           试开请求替换为占位句柄，避免探测动作真实抢占内置摄像头；
#           正式打开相机不走本代理，仍走原生 cv2。
class _BindingProbeCv2Proxy:
    def __init__(self, minCameraIndex: int) -> None:
        self._minCameraIndex: int = minCameraIndex

    def __getattr__(self, name: str) -> Any:
        return getattr(cv2, name)

    def VideoCapture(self, index: Any, *args: Any, **kwargs: Any) -> Any:
        try:
            numeric = int(index)
        except (TypeError, ValueError):
            numeric = -1
        if 0 <= numeric < self._minCameraIndex:
            return _PlaceholderProbeCapture()
        return cv2.VideoCapture(index, *args, **kwargs)


def bindingProbeImageLibrary(cameraIndices: Sequence[int]) -> _BindingProbeCv2Proxy:
    """构造位置绑定探测用的cv2代理；保序跳过本机摄像头，不改生产模块。"""
    minIndex: int = min(cameraIndices) if cameraIndices else CAMERA_MIN
    return _BindingProbeCv2Proxy(minIndex)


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
## @brief 切换相机后允许连续空帧的最大次数，超过才提示采集异常
EMPTY_FRAME_TOLERANCE: int = 15


def readFrame(capture: Any) -> np.ndarray:
    ok: bool
    frame: np.ndarray
    for _ in range(READ_FRAME_RETRIES):
        ok, frame = capture.read()
        if ok and frame is not None and frame.size > NUMERIC_MIN:
            return frame
    raise EdgeError(ErrorCode.CAPTURE, "相机取图失败或返回空帧")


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














## @brief 去 A- 前缀并校验货位号格式
#  @param rawPosition 输入框原始货位号
#  @return 01-01 形式的货位号
#  @raises EdgeError 格式不合要求时抛出
def normalizePosition(rawPosition: str) -> str:
    return normalizeMappingPosition(rawPosition)




## @brief 按色号取安全显示名；255和越界色号不再索引COLOR_NAMES
#  @param code 色号
#  @return 显示文本
def colorNameForCode(code: int) -> str:
    if code == WILDCARD_CODE:
        return "任意"
    if 0 <= code < len(COLOR_NAMES):
        return COLOR_NAMES[code]
    return "未识别"


















## @brief 读取色带ROI定位；文件不存在或非法时返回空字典
#  @param path 色带ROI定位路径
#  @return key为(货位,相机路号)，value为ROI四元组
def loadColorBandRoiLocations(path: Path) -> dict[tuple[str, int], tuple[int, int, int, int]]:
    locations: dict[tuple[str, int], tuple[int, int, int, int]] = {}
    if not path.exists():
        return locations
    try:
        root = ET.parse(path).getroot()
    except (OSError, ET.ParseError):
        return locations
    for cameraNode in root.iter(XML_CAMERA_NODE):
        cameraIndex = parseFiniteInt(
            cameraNode.get("cameraIndex", ""), NUMERIC_MIN, CAMERA_MIN, CAMERA_MAX,
        )
        for positionNode in cameraNode.iter(XML_POSITION_NODE):
            position = positionNode.get("id", "").strip()
            roiNode = positionNode.find(XML_ROI_NODE)
            if not position or roiNode is None:
                continue
            try:
                x1 = int(roiNode.get("x1", ""))
                y1 = int(roiNode.get("y1", ""))
                x2 = int(roiNode.get("x2", ""))
                y2 = int(roiNode.get("y2", ""))
            except ValueError:
                continue
            if x1 < NUMERIC_MIN or y1 < NUMERIC_MIN or x2 <= x1 or y2 <= y1:
                continue
            locations[(position, cameraIndex)] = (x1, y1, x2, y2)
    return locations


## @brief 读取色带ROI各库位的标定标志，供保存时保留原有标定位
#  @param path 色带ROI定位路径
#  @return key为(货位,相机路号)，value为是否已标定；缺属性或非法值按未标定处理
def loadColorBandRoiCalibrationFlags(path: Path) -> dict[tuple[str, int], bool]:
    flags: dict[tuple[str, int], bool] = {}
    if not path.exists():
        return flags
    try:
        root = ET.parse(path).getroot()
    except (OSError, ET.ParseError):
        return flags
    for cameraNode in root.iter(XML_CAMERA_NODE):
        cameraIndex = parseFiniteInt(
            cameraNode.get("cameraIndex", ""), NUMERIC_MIN, CAMERA_MIN, CAMERA_MAX,
        )
        for positionNode in cameraNode.iter(XML_POSITION_NODE):
            position = positionNode.get("id", "").strip()
            if not position:
                continue
            raw = positionNode.get("isCalibration", "").strip().lower()
            flags[(position, cameraIndex)] = raw in ("1", "true", "yes")
    return flags


## @brief 读取色带ROI定位的参考分辨率；文件缺失或非法返回None
#  @param path 色带ROI定位路径
#  @return (参考宽, 参考高)；无法读取时为None
def readColorBandRoiReference(path: Path) -> tuple[int, int] | None:
    if not path.exists():
        return None
    try:
        root = ET.parse(path).getroot()
        width = int(root.get("referenceWidth", ""))
        height = int(root.get("referenceHeight", ""))
    except (OSError, ET.ParseError, ValueError):
        return None
    if width <= NUMERIC_MIN or height <= NUMERIC_MIN:
        return None
    return width, height


## @brief 把参考分辨率下的ROI等比换算到当前帧分辨率
#  @param roi 参考分辨率下的ROI
#  @param reference 参考分辨率(宽,高)
#  @param frameWidth 当前帧宽
#  @param frameHeight 当前帧高
#  @return 换算后的整数ROI
def scaleRoiToFrame(
    roi: tuple[int, int, int, int],
    reference: tuple[int, int],
    frameWidth: int,
    frameHeight: int,
) -> tuple[int, int, int, int]:
    refWidth, refHeight = reference
    if frameWidth <= NUMERIC_MIN or frameHeight <= NUMERIC_MIN:
        return roi
    scaleX = frameWidth / refWidth
    scaleY = frameHeight / refHeight
    x1, y1, x2, y2 = roi
    return (
        int(round(x1 * scaleX)), int(round(y1 * scaleY)),
        int(round(x2 * scaleX)), int(round(y2 * scaleY)),
    )


## @brief 构建色带ROI定位XML根节点
#  @param locations 色带ROI定位字典
#  @param referenceWidth 参考图宽
#  @param referenceHeight 参考图高
#  @param calibrationFlags 各库位标定标志；缺省时全部按未标定处理
#  @return ElementTree根节点
def buildColorBandRoiXml(
    locations: dict[tuple[str, int], tuple[int, int, int, int]],
    referenceWidth: int,
    referenceHeight: int,
    calibrationFlags: dict[tuple[str, int], bool] | None = None,
    ownership: dict[str, int] | None = None,
    layerByCamera: dict[int, int] | None = None,
    mappingByPosition: dict[str, dict[str, str]] | None = None,
) -> ET.Element:
    root = ET.Element(XML_COLOR_BAND_ROI_ROOT, {
        "version": XML_VERSION,
        "referenceWidth": str(referenceWidth),
        "referenceHeight": str(referenceHeight),
    })
    grouped: dict[int, list[tuple[str, tuple[int, int, int, int]]]] = defaultdict(list)
    for (position, cameraIndex), roi in locations.items():
        grouped[cameraIndex].append((position, roi))
    ## 骨架货位归属：已标定货位按locations的相机，其余按ownership保留
    skeletonByCamera: dict[int, list[str]] = defaultdict(list)
    known = {position for position, _camera in locations}
    for position, cameraIndex in (ownership or {}).items():
        if position not in known:
            grouped[cameraIndex]
            skeletonByCamera[cameraIndex].append(position)
    flags = calibrationFlags or {}
    mappings = mappingByPosition or {}
    for cameraIndex in sorted(grouped):
        cameraAttr = {
            "workerId": str(cameraIndex),
            "cameraIndex": str(cameraIndex),
        }
        if cameraIndex in (layerByCamera or {}):
            cameraAttr["layer"] = str(layerByCamera[cameraIndex])
        cameraNode = ET.SubElement(root, XML_CAMERA_NODE, cameraAttr)
        for position in sorted(skeletonByCamera[cameraIndex]):
            ET.SubElement(cameraNode, XML_POSITION_NODE, {
                "id": position, "isCalibration": "0", **mappings.get(position, {}),
            })
        for position, roi in sorted(grouped[cameraIndex]):
            positionNode = ET.SubElement(cameraNode, XML_POSITION_NODE, {
                "id": position,
                "isCalibration": "1" if flags.get((position, cameraIndex), False) else "0",
                **mappings.get(position, {}),
            })
            x1, y1, x2, y2 = roi
            ET.SubElement(positionNode, XML_ROI_NODE, {
                "x1": str(x1), "y1": str(y1),
                "x2": str(x2), "y2": str(y2),
            })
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


## @brief 写入色带ROI定位；先写临时文件自检通过再原子替换
#  @param path 色带ROI定位路径
#  @param locations 色带ROI定位字典
#  @param referenceWidth 参考图宽
#  @param referenceHeight 参考图高
#  @param calibrationFlags 各库位标定标志；缺省时全部按未标定处理
def writeColorBandRoiLocations(
    path: Path,
    locations: dict[tuple[str, int], tuple[int, int, int, int]],
    referenceWidth: int,
    referenceHeight: int,
    calibrationFlags: dict[tuple[str, int], bool] | None = None,
) -> None:
    ## 以现有定位文件为基底：骨架货位归属、相机层号、货位映射(toolId/色号/组)
    #  保存ROI时都必须原样保留，否则一次保存就抹掉216货位的归属与映射
    ownership: dict[str, int] = {}
    layerByCamera: dict[int, int] = {}
    mappingByPosition: dict[str, dict[str, str]] = {}
    try:
        oldRoot = ET.parse(str(path)).getroot()
        for camera in oldRoot.findall("camera"):
            camIdx = parseFiniteInt(
                camera.get("cameraIndex", ""), CAMERA_MIN, CAMERA_MIN, CAMERA_MAX,
            )
            layerText = camera.get("layer", "").strip()
            if layerText.isdigit():
                layerByCamera[camIdx] = int(layerText)
            for position in camera.findall("position"):
                pid = position.get("id", "").strip()
                if pid:
                    ownership[pid] = camIdx
                    attrs = {
                        key: position.get(key)
                        for key in ("toolId", "colorCodes", "group")
                        if position.get(key)
                    }
                    if attrs:
                        mappingByPosition[pid] = attrs
    except (OSError, ET.ParseError):
        pass
    root = buildColorBandRoiXml(
        locations, referenceWidth, referenceHeight, calibrationFlags,
        ownership, layerByCamera, mappingByPosition,
    )
    tempPath = path.with_suffix(path.suffix + ".tmp")
    try:
        writeXmlFile(root, tempPath)
        ET.parse(tempPath)
        os.replace(tempPath, path)
    finally:
        if tempPath.exists():
            tempPath.unlink()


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
        self._cameraBindingWarning: str = ""
        ## 设备绑定面板：扫描到的在线USB摄像头 + CAM1~CAM10 每路绑定选择框
        self._onlineDevices: list = []
        self._bindDeviceVars: dict[int, tk.StringVar] = {}
        self._bindDeviceCombos: dict[int, ttk.Combobox] = {}
        self._bindStatusVar: tk.StringVar = tk.StringVar(value="尚未扫描在线摄像头")
        self._bindVisible: bool = False
        self._bindScrollCanvas: tk.Canvas | None = None
        identityConfig: dict[str, str] = self._readCameraIdentityConfig()
        self._cameraBindingSignature: str = self._cameraConfigSignature(identityConfig)
        self._cameraBindingsStrict: bool = False
        self._cameraBindingTextVar: tk.StringVar = tk.StringVar(
            value=self._formatCameraBindingText(
                identityConfig, self._cameraIndices[ARRAY_FIRST_INDEX]
                if self._cameraIndices else CAMERA_MIN,
            ),
        )
        try:
            self._cameraBindings = resolveCameraBindings(
                self._cameraIndices,
                readCameraIdentities(identityConfig, len(self._cameraIndices)),
                bindingProbeImageLibrary(self._cameraIndices),
                identityConfig,
            )
            self._cameraBindingsStrict = True
        except EdgeError as error:
            ## 标定软件必须先能启动；绑定失效时降级到camera_indices并明确提示。
            self._cameraBindingWarning = str(error)
            self._cameraBindings = tuple(
                CameraBinding(index + CAMERA_MIN, "", str(fallback), "index")
                for index, fallback in enumerate(self._cameraIndices)
            )
        self._frameWidth: int = self._cameraSettings.frameWidth
        self._frameHeight: int = self._cameraSettings.frameHeight
        self._cameraProfiles: dict[int, CameraProfile] = dict(
            self._cameraSettings.profiles
        )
        self._capture: Any | None = None
        self._emptyFrameCount: int = 0
        ## @brief 相机重开/切档位期间为True，阻止_updateFrame并发读半初始化句柄
        self._switchingCamera: bool = False
        self._openCameraIndex: int | None = None
        self._currentFrame: np.ndarray | None = None
        self._hsvFrame: np.ndarray | None = None
        self._photoImage: ImageTk.PhotoImage | None = None
        self._displayScale: float = DISPLAY_SCALE_MAX
        self._canvasViewportWidth: int = MAX_DISPLAY_WIDTH
        self._canvasViewportHeight: int = MAX_DISPLAY_HEIGHT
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
        ## @brief 细框ROI模式：放大后允许重新拖一个很窄的ROI用于色带识别
        self._roiFineEditMode: bool = False
        self._referenceWidth: int = DEFAULT_REFERENCE_WIDTH
        self._referenceHeight: int = DEFAULT_REFERENCE_HEIGHT
        self._roi: tuple[int, int, int, int] | None = None
        self._dragStart: tuple[int, int] | None = None
        self._dragCurrent: tuple[int, int] | None = None
        self._positionEntries: list[PositionEntry] = []
        ## @brief ROI色带辅助识别结果；只用于显示
        self._roiBandResult: ColorBandRoiResult | None = None
        ## @brief 货位号到 mapping.xml 五位色号元组的映射，是标定色号的唯一来源
        self._mappingItemsByPosition: dict[str, MappingItem] = {}
        ## @brief 同group的可互换工具集合；货位清单据此显示多个工具ID与多套颜色
        self._mappingGroups: dict[str, tuple[MappingItem, ...]] = {}
        ## @brief 货位清单：显示每个摄像头照哪些货位，右键可改摄像头归属
        self._positionTree: ttk.Treeview | None = None
        self._positionFilterVar: tk.StringVar = tk.StringVar(
            value=f"CAM{CAMERA_MIN}"
        )
        ## 只建0~5六色+10reserved，不再凭空造6~9假条目
        self._colorEntries: dict[int, ColorEntry] = {
            code: ColorEntry(code=code) for code in VALID_COLOR_CODES
        }
        self._loadPresetPalette()
        self._statusVar: tk.StringVar = tk.StringVar(
            value=self._cameraBindingWarning or "就绪",
        )
        self._summaryVar: tk.StringVar = tk.StringVar(value=f"{SUMMARY_PREFIX}：读取中…")
        self._lensVisible: bool = False
        self._lensWidthVar: tk.StringVar = tk.StringVar(value=str(NUMERIC_MIN))
        self._lensHeightVar: tk.StringVar = tk.StringVar(value=str(NUMERIC_MIN))
        self._lensFocusVar: tk.StringVar = tk.StringVar(value=str(FOCUS_POSITION_MIN))
        self._lensZoomVar: tk.StringVar = tk.StringVar(value=str(ZOOM_POSITION_MIN))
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

    ## @brief 展开/收起USB设备绑定面板
    #  @return 无
    def _toggleBindPanel(self) -> None:
        self._bindVisible = not self._bindVisible
        if self._bindVisible:
            self._bindFrame.pack(fill=tk.X, pady=PADDING)
            self._bindButton.config(text=BIND_HIDE_TEXT)
        else:
            self._bindFrame.pack_forget()
            self._bindButton.config(text=BIND_SHOW_TEXT)

    ## @brief 搭建USB设备绑定面板：扫描在线摄像头→逐路绑定CAM1~CAM10→写回平台配置
    #  @param parent 父容器
    #  @return 无
    def _buildBindPanel(self, parent: ttk.Frame) -> None:
        box = ttk.LabelFrame(parent, text="USB摄像头绑定", padding=PADDING)
        box.pack(fill=tk.X)
        ## 扫描与保存并排放在最顶部、文字简短：展开面板第一眼就看到两个按钮
        btnRow = ttk.Frame(box)
        btnRow.pack(fill=tk.X, pady=(NUMERIC_MIN, PADDING))
        ttk.Button(
            btnRow, text="扫描设备", command=self._onScanDevices,
        ).pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(NUMERIC_MIN, PADDING))
        ttk.Button(
            btnRow, text="保存绑定", command=self._onSaveBindings,
        ).pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(PADDING, NUMERIC_MIN))
        ## 滚动区：状态说明 + CAM1~CAM10 下拉，高度受限、滚轮/滚动条可翻
        scrollArea = ttk.Frame(box)
        scrollArea.pack(fill=tk.X)
        canvas = tk.Canvas(
            scrollArea, height=BIND_SCROLL_HEIGHT, highlightthickness=0,
        )
        scrollbar = ttk.Scrollbar(
            scrollArea, orient=tk.VERTICAL, command=canvas.yview,
        )
        canvas.configure(yscrollcommand=scrollbar.set)
        canvas.pack(side=tk.LEFT, fill=tk.X, expand=True)
        scrollbar.pack(side=tk.RIGHT, fill=tk.Y)
        inner = ttk.Frame(canvas)
        innerId = canvas.create_window((0, 0), window=inner, anchor=tk.NW)
        inner.bind(
            "<Configure>",
            lambda _event: canvas.configure(scrollregion=canvas.bbox("all")),
        )
        canvas.bind(
            "<Configure>",
            lambda event: canvas.itemconfigure(innerId, width=event.width),
        )
        ## 同时支持 Windows 滚轮与 Linux 按键4/5滚轮
        canvas.bind(
            "<MouseWheel>",
            lambda event: canvas.yview_scroll(int(-1 * (event.delta / 120)), "units"),
        )
        canvas.bind("<Button-4>", lambda _event: canvas.yview_scroll(-3, "units"))
        canvas.bind("<Button-5>", lambda _event: canvas.yview_scroll(3, "units"))
        self._bindScrollCanvas = canvas
        ttk.Label(
            inner, textvariable=self._bindStatusVar, wraplength=300,
            anchor=tk.W, foreground=SUMMARY_COLOR, justify=tk.LEFT,
        ).pack(fill=tk.X, pady=(NUMERIC_MIN, PADDING))
        for camIndex in range(CAMERA_MIN, BIND_MAX_CAMERAS + CAMERA_MIN):
            row = ttk.Frame(inner)
            row.pack(fill=tk.X, pady=1)
            ttk.Label(row, text=f"CAM{camIndex}：", width=8).pack(side=tk.LEFT)
            var = tk.StringVar(value=BIND_NONE_OPTION)
            combo = ttk.Combobox(
                row, textvariable=var, values=[BIND_NONE_OPTION],
                state="readonly", width=22,
            )
            combo.pack(side=tk.LEFT, fill=tk.X, expand=True)
            self._bindDeviceVars[camIndex] = var
            self._bindDeviceCombos[camIndex] = combo
        ttk.Label(
            inner,
            text="逐个插上摄像头后点扫描，把设备分给 CAM1~CAM10 再保存；"
                 "绑定写入平台配置，生产与本页面共用。",
            wraplength=300, anchor=tk.W, foreground="#555555", justify=tk.LEFT,
        ).pack(fill=tk.X, pady=(PADDING, NUMERIC_MIN))

    ## @brief 扫描在线USB摄像头，刷新每路CAM的下拉选项并回填当前已绑定设备
    #  @return 无
    def _onScanDevices(self) -> None:
        devices = listUsbVideoDevices()
        self._onlineDevices = devices
        options = [BIND_NONE_OPTION] + [
            f"{d.devicePath}（{d.usbPort}）" for d in devices
        ]
        optionByPath = {
            f"{d.devicePath}（{d.usbPort}）": d.devicePath for d in devices
        }
        identityConfig = self._readCameraIdentityConfig()
        for camIndex, combo in self._bindDeviceCombos.items():
            combo["values"] = options
            bound = identityConfig.get(f"{CAMERA_IDENTITY_KEY_PREFIX}{camIndex}", "")
            matched = next(
                (opt for opt, path in optionByPath.items() if path == bound),
                BIND_NONE_OPTION,
            )
            self._bindDeviceVars[camIndex].set(matched)
        if not devices:
            self._bindStatusVar.set(
                "未检测到USB摄像头（仅Linux有效；请确认摄像头已插好）"
            )
        else:
            detail = "; ".join(f"{d.devicePath}@{d.usbPort}" for d in devices)
            self._bindStatusVar.set(f"检测到 {len(devices)} 个USB摄像头：{detail}")
        ## 状态文案换行后刷新滚动区范围，保证底部下拉也能滚到
        canvas = getattr(self, "_bindScrollCanvas", None)
        if canvas is not None:
            canvas.configure(scrollregion=canvas.bbox("all"))

    ## @brief 保存CAM1~CAM10绑定到平台配置，并刷新相机下拉与绑定状态
    #  @return 无
    def _onSaveBindings(self) -> None:
        optionByPath = {
            f"{d.devicePath}（{d.usbPort}）": d.devicePath for d in self._onlineDevices
        }
        updates: dict[str, str] = {}
        boundCameras: list[int] = []
        for camIndex, var in self._bindDeviceVars.items():
            selected = var.get().strip()
            path = optionByPath.get(selected, "")
            if path:
                boundCameras.append(camIndex)
                updates[f"{USB_SECTION}.{CAMERA_IDENTITY_KEY_PREFIX}{camIndex}"] = path
            elif selected == BIND_NONE_OPTION:
                updates[f"{USB_SECTION}.{CAMERA_IDENTITY_KEY_PREFIX}{camIndex}"] = ""
        if not updates:
            self._bindStatusVar.set("请先扫描并选择要绑定的摄像头")
            return
        ## 绑定写入平台覆盖文件(生产按平台叠加读取)，公共config.ini不动
        target = resolvePlatformOverridePath(self._configPath)
        if target is None:
            target = self._configPath
        try:
            writeConfigValues(target, updates)
        except (OSError, EdgeError) as error:
            self._bindStatusVar.set(f"保存绑定失败：{error}")
            return
        if boundCameras:
            self._cameraIndices = sorted(boundCameras)
            self._cameraCombo["values"] = [str(i) for i in self._cameraIndices]
            if self._cameraCombo.get() not in [str(i) for i in self._cameraIndices]:
                self._cameraCombo.current(DEFAULT_CAMERA_SELECTION_INDEX)
        ## 绑定已变更，下一路打开相机时重新解析设备绑定
        self._cameraBindingsStrict = False
        self._cameraBindingTextVar.set(
            self._formatCameraBindingText(
                self._readCameraIdentityConfig(),
                self._cameraIndices[0] if self._cameraIndices else CAMERA_MIN,
            )
        )
        self._bindStatusVar.set(
            f"已保存 {len(boundCameras)} 路绑定到 {target.name}，相机下拉已更新"
        )
        self._setStatus(f"已保存摄像头绑定到 {target.name}：{self._cameraIndices}")

    ## @brief 刷新顶部摘要：清单路径 + 已标定/骨架/清单数 + 色号来源说明
    #  @details 色号由 mapping.xml 自动带入，无需逐位比对
    def _refreshSummary(self) -> None:
        total: int = 0
        try:
            total = len(MappingLoader().load(str(MAPPING_PATH)).items)
        except (EdgeError, OSError, ET.ParseError):
            pass
        countText = f"清单 {total} 条" if total else "清单读取失败"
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
        ## 镜头配置(4K档位/焦点/变焦)默认折叠
        self._lensButton = ttk.Button(
            rightFrame, text=LENS_SHOW_TEXT, command=self._toggleLens
        )
        self._lensButton.pack(fill=tk.X)
        self._lensFrame = ttk.Frame(rightFrame)
        self._buildLensPanel(self._lensFrame)
        ## USB设备绑定(CAM1~CAM10)默认折叠，维护人员逐个插摄像头时展开使用
        self._bindButton = ttk.Button(
            rightFrame, text=BIND_SHOW_TEXT, command=self._toggleBindPanel,
        )
        self._bindButton.pack(fill=tk.X, pady=(PADDING, NUMERIC_MIN))
        self._bindFrame = ttk.Frame(rightFrame)
        self._buildBindPanel(self._bindFrame)
        self._bindFrame.pack_forget()
        self._buildControlPanel(rightFrame)
        self._buildRoiBandPanel(rightFrame)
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
            values=[str(index) for index in self._cameraIndices],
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
        ttk.Label(
            cameraFrame,
            textvariable=self._cameraBindingTextVar,
            wraplength=STATUS_WRAP_LENGTH,
            anchor=tk.W,
            foreground=SUMMARY_COLOR,
        ).pack(fill=tk.X, pady=(PADDING, NUMERIC_MIN))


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
        self._canvas.bind("<Motion>", self._onCanvasHover)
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


    ## @brief 搭建标定操作区
    #  @param parent 父容器
    def _buildControlPanel(self, parent: ttk.Frame) -> None:
        controlFrame: ttk.LabelFrame = ttk.LabelFrame(
            parent, text="视图操作", padding=PADDING
        )
        controlFrame.pack(fill=tk.X)
        for labelText, command in (
            ("返回全图", self._exitRoiZoom),
            ("清空当前", self._clearCurrent),
        ):
            ttk.Button(
                controlFrame, text=labelText, command=command
            ).pack(fill=tk.X, pady=PADDING // 2)

    ## @brief 搭建货位清单：显示每个摄像头照哪些货位，右键可改摄像头归属
    #  @param parent 父容器
    def _buildPositionPanel(self, parent: ttk.Frame) -> None:
        positionFrame: ttk.LabelFrame = ttk.LabelFrame(
            parent, text="货位清单（右键可改摄像头归属）", padding=PADDING
        )
        positionFrame.pack(fill=tk.X)
        treeFrame: ttk.Frame = ttk.Frame(positionFrame)
        treeFrame.pack(fill=tk.X)
        self._positionTree = ttk.Treeview(
            treeFrame, columns=POSITION_COLUMNS, show="headings",
            height=POSITION_TREE_HEIGHT,
        )
        for columnName, columnWidth in zip(POSITION_COLUMNS, POSITION_COLUMN_WIDTHS):
            self._positionTree.heading(columnName, text=columnName)
            self._positionTree.column(columnName, width=columnWidth, anchor=tk.W)
        treeScroll: ttk.Scrollbar = ttk.Scrollbar(
            treeFrame, orient=tk.VERTICAL, command=self._positionTree.yview,
        )
        self._positionTree.configure(yscrollcommand=treeScroll.set)
        self._positionTree.pack(side=tk.LEFT, fill=tk.X, expand=True)
        treeScroll.pack(side=tk.RIGHT, fill=tk.Y)
        self._positionTree.bind("<<TreeviewSelect>>", self._onPositionSelected)
        self._positionTree.bind("<Button-3>", self._onPositionRightClick)

    ## @brief 读取 color_band_roi.xml 中每个货位的摄像头归属（含骨架货位）
    #  @return 货位号→相机路号字典；文件缺失或非法返回空字典
    def _geometryCameraByPosition(self) -> dict[str, int]:
        try:
            root: ET.Element = ET.parse(str(COLOR_BAND_ROI_PATH)).getroot()
        except (OSError, ET.ParseError):
            return {}
        result: dict[str, int] = {}
        for camera in root.findall("camera"):
            cameraIndex: int = parseFiniteInt(
                camera.get("cameraIndex", ""), CAMERA_MIN, CAMERA_MIN, CAMERA_MAX,
            )
            for position in camera.findall(".//position"):
                positionId: str = position.get("id", "").strip()
                if positionId:
                    result[positionId] = cameraIndex
        return result

    ## @brief 取某货位可放的工具ID文本；同group可互换时显示多个（/分隔）
    #  @param position 货位号
    #  @return 单个工具ID或group内所有工具ID
    def _toolIdsForPosition(self, position: str) -> str:
        item: MappingItem | None = self._mappingItemsByPosition.get(position)
        if item is None:
            return ""
        if not item.group:
            return item.toolId
        groupItems = self._mappingGroups.get(item.group, ())
        if not groupItems:
            return item.toolId
        return "/".join(groupItem.toolId for groupItem in groupItems)

    ## @brief 取某货位可放的颜色序列文本；同group时显示多套（/分隔）
    #  @param position 货位号
    #  @return 单套或多套颜色序列
    def _colorCodesForPosition(self, position: str) -> str:
        item: MappingItem | None = self._mappingItemsByPosition.get(position)
        if item is None:
            return "—"
        items = (
            self._mappingGroups.get(item.group, ())
            if item.group else (item,)
        )
        if not items:
            items = (item,)
        sequences = [
            "-".join(f"{code}{colorNameForCode(code)}" for code in groupItem.colorCodes)
            for groupItem in items
        ]
        return " / ".join(sequences) if len(sequences) > 1 else sequences[0]

    ## @brief 按当前CAM筛选刷新货位清单
    def _refreshPositionTree(self) -> None:
        if self._positionTree is None:
            return
        self._positionTree.delete(*self._positionTree.get_children())
        filterLabel: str = self._positionFilterVar.get()
        selectedCamera: int = parseFiniteInt(
            filterLabel[len("CAM"):], CAMERA_MIN, CAMERA_MIN, CAMERA_MAX,
        )
        cameraByPosition: dict[str, int] = self._geometryCameraByPosition()
        for entry in self._positionEntries:
            if cameraByPosition.get(entry.position, entry.cameraIndex) != selectedCamera:
                continue
            self._positionTree.insert(
                "", tk.END,
                values=(
                    entry.position,
                    self._toolIdsForPosition(entry.position),
                    CALIBRATED_YES,
                    self._colorCodesForPosition(entry.position),
                ),
            )

    ## @brief 读取货位清单当前选中行的位置id；未选中返回None
    #  @return 选中位置的货位号（如 03-07），未选中为None
    def _selectedPositionId(self) -> str | None:
        if self._positionTree is None:
            return None
        selection = self._positionTree.selection()
        if not selection:
            return None
        values: tuple[str, ...] = tuple(
            self._positionTree.item(selection[0], "values")
        )
        if not values:
            return None
        return str(values[ARRAY_FIRST_INDEX]).strip() or None

    ## @brief 选中货位：带入货位号，并回显该位号已标注的ROI框
    def _onPositionSelected(self, event: tk.Event[ttk.Treeview]) -> None:
        position: str | None = self._selectedPositionId()
        if position is None:
            return
        self._showSavedRoi(position)
        self._drawOverlay()

    ## @brief 回显已标注位号的ROI框；未标注则清空当前ROI避免误显示
    #  @param position 货位号
    def _showSavedRoi(self, position: str) -> None:
        cameraIndex: int = parseFiniteInt(
            self._cameraCombo.get(), CAMERA_MIN, CAMERA_MIN, CAMERA_MAX,
        )
        locations = loadColorBandRoiLocations(COLOR_BAND_ROI_PATH)
        savedRoi: tuple[int, int, int, int] | None = locations.get(
            (position, cameraIndex)
        )
        self._clearRoiBandResult()
        if savedRoi is None:
            self._roi = None
            self._exitRoiZoom(redraw=False)
            self._setStatus(f"货位 {position} 在 CAM{cameraIndex} 尚未标注ROI")
            return
        displayRoi = savedRoi
        scaleNote = ""
        reference = readColorBandRoiReference(COLOR_BAND_ROI_PATH)
        if reference is not None and self._currentFrame is not None:
            frameHeight, frameWidth = self._currentFrame.shape[:2]
            if (frameWidth, frameHeight) != reference:
                displayRoi = scaleRoiToFrame(
                    savedRoi, reference, int(frameWidth), int(frameHeight)
                )
                scaleNote = "（已按当前分辨率等比换算）"
        self._roi = displayRoi
        self._exitRoiZoom(redraw=False)
        x1, y1, x2, y2 = displayRoi
        self._setStatus(
            f"已显示货位 {position} / CAM{cameraIndex} 标注ROI："
            f"({x1},{y1})-({x2},{y2}){scaleNote}"
        )

    ## @brief 货位清单右键：显示“移动到 CAMn”菜单
    #  @param event 右键事件
    def _onPositionRightClick(self, event: tk.Event[ttk.Treeview]) -> None:
        if self._positionTree is None:
            return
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

    ## @brief 把货位移动到目标相机：在 color_band_roi.xml 中迁移<position>节点
    #  @param position 货位号
    #  @param cameraIndex 目标相机路号
    def _movePositionToCamera(self, position: str, cameraIndex: int) -> None:
        try:
            root: ET.Element = ET.parse(str(COLOR_BAND_ROI_PATH)).getroot()
        except (OSError, ET.ParseError) as error:
            self._setStatus(f"读取定位表失败：{error}")
            return
        cameras = root.findall("camera")
        sourceCamera: ET.Element | None = None
        targetCamera: ET.Element | None = None
        positionElement: ET.Element | None = None
        for camera in cameras:
            index: int = parseFiniteInt(
                camera.get("cameraIndex", ""), CAMERA_MIN, CAMERA_MIN, CAMERA_MAX,
            )
            if index == cameraIndex:
                targetCamera = camera
            for child in camera.findall("position"):
                if child.get("id", "").strip() == position:
                    sourceCamera = camera
                    positionElement = child
        if sourceCamera is None or positionElement is None:
            self._setStatus(f"定位表中未找到货位 {position}，不能移动")
            return
        if targetCamera is None:
            self._setStatus(f"定位表中未找到 CAM{cameraIndex}，不能移动")
            return
        if sourceCamera is targetCamera:
            self._setStatus(f"货位 {position} 已在 CAM{cameraIndex}")
            return
        sourceCamera.remove(positionElement)
        targetCamera.append(positionElement)
        try:
            COLOR_BAND_ROI_PATH.parent.mkdir(parents=True, exist_ok=True)
            ET.indent(root, space=XML_INDENT)
            ET.ElementTree(root).write(
                str(COLOR_BAND_ROI_PATH), encoding=XML_ENCODING, xml_declaration=True,
            )
        except OSError as error:
            self._setStatus(f"保存定位表失败：{error}")
            return
        for entry in self._positionEntries:
            if entry.position == position:
                entry.cameraIndex = cameraIndex
                break
        self._positionFilterVar.set(f"CAM{cameraIndex}")
        self._setCameraComboSilently(cameraIndex)
        self._refreshPositionTree()
        self._setStatus(f"货位 {position} 已移动到 CAM{cameraIndex}")

    ## @brief 静默设置相机下拉框，避免触发二次相机切换
    #  @param cameraIndex 相机路号
    def _setCameraComboSilently(self, cameraIndex: int) -> None:
        self._cameraCombo.unbind("<<ComboboxSelected>>")
        try:
            self._cameraCombo.set(str(cameraIndex))
        finally:
            self._cameraCombo.bind("<<ComboboxSelected>>", self._onCameraSelected)

    ## @brief 搭建ROI色带辅助识别区；该区只显示结果，不写入任何XML
    #  @param parent 父容器
    def _buildRoiBandPanel(self, parent: ttk.Frame) -> None:
        bandFrame: ttk.LabelFrame = ttk.LabelFrame(
            parent, text="ROI色带辅助识别", padding=PADDING
        )
        bandFrame.pack(fill=tk.X, pady=PADDING)
        fineFrame: ttk.Frame = ttk.Frame(bandFrame)
        fineFrame.pack(fill=tk.X)
        ttk.Button(
            fineFrame, text="放大细框ROI", command=self._zoomRoiFineEdit,
        ).pack(side=tk.LEFT, padx=(NUMERIC_MIN, PADDING))
        ttk.Button(
            fineFrame, text="保存ROI定位", command=self._saveRoiBandLocation,
        ).pack(side=tk.LEFT, padx=(NUMERIC_MIN, PADDING))
        self._roiBandElapsedVar: tk.StringVar = tk.StringVar(value="耗时：-- ms")
        ttk.Label(
            fineFrame, textvariable=self._roiBandElapsedVar,
        ).pack(side=tk.LEFT)
        ttk.Button(
            bandFrame, text="识别当前ROI色带", command=self._runRoiBandRecognition,
        ).pack(fill=tk.X)
        textFrame: ttk.Frame = ttk.Frame(bandFrame)
        textFrame.pack(fill=tk.X)
        self._roiBandText: tk.Text = tk.Text(
            textFrame, height=ROI_BAND_TEXT_HEIGHT, wrap=tk.WORD,
        )
        textScroll: ttk.Scrollbar = ttk.Scrollbar(
            textFrame, orient=tk.VERTICAL, command=self._roiBandText.yview,
        )
        self._roiBandText.configure(yscrollcommand=textScroll.set)
        self._roiBandText.pack(side=tk.LEFT, fill=tk.X, expand=True)
        textScroll.pack(side=tk.RIGHT, fill=tk.Y)
        self._roiBandText.insert(tk.END, "尚未识别。")
        self._roiBandText.configure(state=tk.DISABLED)

    ## @brief 进入细框ROI模式：在当前画面重新拖一个很窄的ROI用于色带识别
    def _startRoiFineEdit(self) -> None:
        if not self._requireOpenCameraForEdit("细框ROI"):
            return
        self._roiFineEditMode = True
        self._dragStart = None
        self._dragCurrent = None
        self._clearRoiBandResult()
        self._drawOverlay()
        self._setStatus(
            "已进入细框ROI模式：请在当前画面拖拽细窄ROI；"
            "双击画面也可重新进入本模式"
        )

    ## @brief 放大当前ROI并进入细框模式，方便在放大图上修窄ROI
    def _zoomRoiFineEdit(self) -> None:
        if not self._requireOpenCameraForEdit("放大细框ROI"):
            return
        if self._roi is None:
            self._setStatus("请先粗框一个ROI，再点『放大细框ROI』")
            return
        self._dragStart = None
        self._dragCurrent = None
        self._clearRoiBandResult()
        self._enterRoiZoom(self._roi)
        self._roiFineEditMode = True
        self._drawOverlay()
        self._setStatus(
            "已进入放大细框ROI：在放大画面拖拽修窄ROI；"
            "双击画面可重新细框，点『返回全图』退出"
        )


    ## @brief 保存当前细框ROI到独立定位文件；不写geometry.xml
    def _saveRoiBandLocation(self) -> None:
        if self._roi is None:
            self._setStatus("请先框选或细框ROI，再保存ROI定位")
            return
        if self._currentFrame is None:
            self._setStatus("请先打开相机，再保存ROI定位")
            return
        ## 位置id严格取自货位清单当前选中行，不用识别结果、不回退默认值
        selectedPosition: str | None = self._selectedPositionId()
        if selectedPosition is None:
            self._setStatus("请先在货位清单中选中位置，再保存ROI定位")
            return
        try:
            position = normalizePosition(selectedPosition)
        except EdgeError as error:
            self._setStatus(f"保存ROI定位失败：{error}")
            return
        cameraIndex = parseFiniteInt(
            self._cameraCombo.get(), CAMERA_MIN, CAMERA_MIN, CAMERA_MAX,
        )
        locations = loadColorBandRoiLocations(COLOR_BAND_ROI_PATH)
        calibrationFlags = loadColorBandRoiCalibrationFlags(COLOR_BAND_ROI_PATH)
        locations[(position, cameraIndex)] = self._roi
        ## 仅把当前选中的库位置为已标定，其余库位保留原有标志
        calibrationFlags[(position, cameraIndex)] = True
        referenceWidth = int(self._currentFrame.shape[ARRAY_SECOND_INDEX])
        referenceHeight = int(self._currentFrame.shape[ARRAY_FIRST_INDEX])
        try:
            writeColorBandRoiLocations(
                COLOR_BAND_ROI_PATH, locations, referenceWidth, referenceHeight,
                calibrationFlags,
            )
        except OSError as error:
            self._setStatus(f"保存ROI定位失败：{error}")
            return
        x1, y1, x2, y2 = self._roi
        message = (
            f"已保存 {position} / CAM{cameraIndex} 色带ROI定位：\n"
            f"({x1},{y1})-({x2},{y2})\n"
            f"文件：{COLOR_BAND_ROI_PATH.name}"
        )
        self._setStatus(message.replace("\n", "；"))
        messagebox.showinfo("保存成功", message)

    ## @brief 按生产口径对当前ROI做三态判定并生成提示文本；阈值从config.ini读取与生产同源
    #  @param mappingItems mapping表条目
    #  @return 判定提示文本；无帧/无ROI时返回空串
    def _buildProductionBandVerdict(
        self, mappingItems: tuple[MappingItem, ...],
    ) -> str:
        if self._currentFrame is None or self._hsvFrame is None or self._roi is None:
            return ""
        prodLowS, prodGrayHard, prodMinStructure = readProductionBandThresholds(
            resolveConfigPath(),
        )
        prodConfig = ColorBandRoiConfig(
            direction=ROI_BAND_DIRECTION,
            scanWindow=ROI_BAND_SCAN_WINDOW,
            scanStep=ROI_BAND_SCAN_STEP,
            graySatRatio=ROI_BAND_GRAY_SAT_RATIO,
            lowS=prodLowS,
            graySatHardMax=prodGrayHard,
        ).normalized()
        prodResult = analyzeColorBandRoi(
            self._currentFrame,
            self._hsvFrame,
            self._roi,
            self._colorEntries,
            mappingItems,
            config=prodConfig,
        )
        position: str | None = self._selectedPositionId()
        alertType, confidence, toolId, _detected = decideAlertType(
            prodResult, position or "", prodMinStructure,
        )
        alertText = PROD_ALERT_TEXT.get(alertType, alertType)
        lines = [
            f"—— 生产口径判定（lowS={prodLowS} 灰硬阈={prodGrayHard}）——",
        ]
        if position:
            if alertType == "none":
                lines.append(
                    f"生产判定：放对（命中 {position} / {toolId}，置信{confidence:.2f}）",
                )
            else:
                lines.append(
                    f"生产判定：{alertText}（相对货位 {position}，置信{confidence:.2f}）",
                )
        else:
            lines.append(
                f"生产判定：{alertText}（未选中货位，按未命中本货位口径，置信{confidence:.2f}）",
            )
        strongCount = sum(
            1 for window in prodResult.windows
            if window.confidence >= DEFAULT_MISPLACED_MIN_WINDOW_CONFIDENCE
        )
        if alertType == "misplaced" and strongCount == 0:
            lines.append(
                "提示：无置信达标的五色窗口，本次放错靠结构判据兜底，"
                "建议加大ROI或补光提高信号余量",
            )
        elif alertType == "missing" and confidence > 0:
            lines.append("提示：五色窗口与色段结构均未达生产门槛，信号余量不足")
        x1, y1, x2, y2 = self._roi
        shortSide = min(x2 - x1, y2 - y1)
        if shortSide < ROI_BAND_RECOMMENDED_MIN_SIDE:
            lines.append(
                f"提示：ROI短边仅{shortSide}px，建议≥{ROI_BAND_RECOMMENDED_MIN_SIDE}px"
                "（把两侧灰色隔断框进来）；不自动外扩，过窄时抗噪余量不足",
            )
        return "\n".join(lines)

    ## @brief 执行ROI色带辅助识别；识别失败只提示，不影响原标定流程
    def _runRoiBandRecognition(self) -> None:
        if self._currentFrame is None or self._hsvFrame is None:
            self._setStatus("请先打开相机，再识别ROI色带")
            return
        if self._roi is None:
            self._setStatus("请先框选长窄ROI，再识别色带")
            return
        mappingItems = tuple(self._mappingItemsByPosition.values())
        config = ColorBandRoiConfig(
            direction=ROI_BAND_DIRECTION,
            scanWindow=ROI_BAND_SCAN_WINDOW,
            scanStep=ROI_BAND_SCAN_STEP,
            graySatRatio=ROI_BAND_GRAY_SAT_RATIO,
        )
        startedAt = monotonic()
        self._roiBandResult = analyzeColorBandRoi(
            self._currentFrame,
            self._hsvFrame,
            self._roi,
            self._colorEntries,
            mappingItems,
            config=config,
        )
        ## 生产口径判定文本：与生产引擎同一套阈值与三态规则，所见即所得
        prodVerdictText = self._buildProductionBandVerdict(mappingItems)
        elapsedMs = (monotonic() - startedAt) * MILLISECONDS_PER_SECOND
        elapsedText = f"耗时：{elapsedMs:.1f} ms"
        elapsedVar: tk.StringVar | None = self.__dict__.get("_roiBandElapsedVar")
        if elapsedVar is not None:
            elapsedVar.set(elapsedText)
        self._roiBandText.configure(state=tk.NORMAL)
        self._roiBandText.delete("1.0", tk.END)
        verdictSuffix = f"\n\n{prodVerdictText}" if prodVerdictText else ""
        self._roiBandText.insert(
            tk.END,
            f"{elapsedText}\n" + formatRoiBandResult(self._roiBandResult)
            + verdictSuffix,
        )
        self._roiBandText.configure(state=tk.DISABLED)
        self._drawOverlay()
        statusSuffix = f"；{prodVerdictText.splitlines()[1]}" if prodVerdictText else ""
        self._setStatus(
            f"ROI色带辅助识别完成：{self._roiBandResult.summary}；{elapsedText}"
            f"{statusSuffix}"
        )

    ## @brief 取ROI色带色号对应的画布叠加颜色
    #  @param code 色号；None表示无效段
    #  @return 画布颜色字符串
    def _roiBandColor(self, code: int | None) -> str:
        return ROI_BAND_COLORS.get(code, ROI_BAND_COLORS[None])

    ## @brief 清除ROI色带辅助识别结果；只清显示，不改标定记录
    def _clearRoiBandResult(self) -> None:
        self._roiBandResult = None
        textWidget: tk.Text | None = self.__dict__.get("_roiBandText")
        if textWidget is not None:
            textWidget.configure(state=tk.NORMAL)
            textWidget.delete("1.0", tk.END)
            textWidget.insert(tk.END, "尚未识别。")
            textWidget.configure(state=tk.DISABLED)

    ## @brief 写状态栏
    #  @param message 提示文本
    def _setStatus(self, message: str) -> None:
        self._statusVar.set(message)


    ## @brief 标注编辑门禁：相机未打开时禁止重标、拖拽、清空与写盘
    #  @param action 操作名称，仅用于状态提示
    #  @return 允许编辑返回 True；相机未打开返回 False
    def _requireOpenCameraForEdit(self, action: str) -> bool:
        capture = self.__dict__.get("_capture")
        currentFrame = self.__dict__.get("_currentFrame")
        if capture is not None and currentFrame is not None:
            return True
        self._setStatus(f"请先打开相机，再{action}")
        return False

    ## @brief 释放当前相机句柄；同一时刻只保留一个设备，避免多句柄占用USB带宽
    #  @return 无
    def _releaseOpenCamera(self) -> None:
        if self._capture is not None:
            try:
                self._capture.release()
            except Exception:
                pass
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
        identityConfig: dict[str, str] = self._readCameraIdentityConfig()
        signature: str = self._cameraConfigSignature(identityConfig)
        if not self._cameraBindingsStrict or signature != self._cameraBindingSignature:
            try:
                self._cameraBindings = resolveCameraBindings(
                    self._cameraIndices,
                    readCameraIdentities(identityConfig, len(self._cameraIndices)),
                    bindingProbeImageLibrary(self._cameraIndices),
                    identityConfig,
                )
                self._cameraBindingSignature = signature
                self._cameraBindingsStrict = True
                self._cameraBindingWarning = ""
            except EdgeError as error:
                self._cameraBindingsStrict = False
                self._cameraBindingWarning = str(error)
                self._setStatus(
                    f"无法打开 CAM{cameraIndex}：{error}；"
                    "请检查摄像头是否插在配置的USB位置"
                )
                return
        binding: Any = self._cameraBindings[cameraIndex - CAMERA_MIN]
        ## 稳定身份(USB位置/PnP/路径)当前未插时，禁止用fallback索引顶替打开别的相机
        if str(binding.identityType).endswith("-missing"):
            self._setStatus(
                f"无法打开 CAM{cameraIndex}：绑定位置 {binding.identity} 当前未插入，"
                "不使用其它相机顶替；请检查摄像头是否插在配置的USB位置"
            )
            return
        deviceIndex: str = binding.deviceAddr
        profile: CameraProfile = self._cameraProfiles[cameraIndex]
        self._switchingCamera = True
        try:
            try:
                self._capture = openCamera(
                    deviceIndex, profile.frameWidth, profile.frameHeight,
                    profile.frameFourcc,
                )
                applyFocusZoom(
                    self._capture, profile.focusPosition, profile.zoomPosition,
                )
            except EdgeError as error:
                self._setStatus(str(error))
                return
        finally:
            self._switchingCamera = False
        self._openCameraIndex = cameraIndex
        self._emptyFrameCount = 0
        self._roiFineEditMode = False
        self._clearRoiBandResult()
        self._exitRoiZoom(redraw=False)
        self._syncLensInputs(cameraIndex)
        self._setStatus(
            f"已打开 CAM{cameraIndex}（设备 {deviceIndex}，"
            f"身份 {binding.identity or 'index'}，"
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

    ## @brief 周期刷新画面；切换相机期间跳过，空帧静默容忍，渲染异常不中断循环
    def _updateFrame(self) -> None:
        try:
            if self._capture is not None and not self._switchingCamera:
                try:
                    frame: np.ndarray = readFrame(self._capture)
                    self._emptyFrameCount = 0
                    self._currentFrame = frame
                    self._hsvFrame = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)
                    self._renderFrameOnCanvas(frame)
                except EdgeError:
                    self._emptyFrameCount += 1
                    if self._emptyFrameCount == EMPTY_FRAME_TOLERANCE:
                        self._setStatus(
                            f"相机持续无画面（连续{EMPTY_FRAME_TOLERANCE}次空帧），"
                            "请检查相机连接或重新打开"
                        )
        except Exception as error:
            ## 渲染/取帧出现非预期异常时只提示，确保定时循环持续运行、画面可自愈
            self._setStatus(f"画面刷新异常：{error}")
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
            fitScale = self._fitScale(self._viewWidth, self._viewHeight)
            self._displayScale = max(DISPLAY_SCALE_MIN, fitScale)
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
        self._displayScale = scale
        self._canvas.xview_moveto(SCROLL_MIN)
        self._canvas.yview_moveto(SCROLL_MIN)
        self._renderFrameOnCanvas(frame)
        self._setStatus(
            f"已进入 ROI 局部放大标点（{roiWidth}x{roiHeight}，"
        )

    ## @brief 退出 ROI 放大态并恢复全图显示
    #  @param redraw 是否立即重绘全图；切换相机/清空时可延后到下一帧
    def _exitRoiZoom(self, redraw: bool = True) -> None:
        if not self._roiZoomActive and not redraw:
            return
        self._roiZoomActive = False
        self._roiFineEditMode = False
        self._roiZoomOrigin = (NUMERIC_MIN, NUMERIC_MIN)
        self._displaySourceImage = None
        self._canvas.xview_moveto(SCROLL_MIN)
        self._canvas.yview_moveto(SCROLL_MIN)
        if redraw:
            if self._currentFrame is None:
                self._renderPlaceholderFrame()
            else:
                self._renderFrameOnCanvas(self._currentFrame)
            self._canvas.xview_moveto(SCROLL_MIN)
            self._canvas.yview_moveto(SCROLL_MIN)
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
        fitScale = self._fitScale(image.width, image.height)
        self._displayScale = max(DISPLAY_SCALE_MIN, fitScale)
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
        photo: ImageTk.PhotoImage = ImageTk.PhotoImage(resized)
        ## 先构建新图和滚动区成功，再替换画布图像；异常时保留旧图，避免删空黑屏
        self._canvas.configure(
            scrollregion=(NUMERIC_MIN, NUMERIC_MIN, displayWidth, displayHeight)
        )
        self._photoImage = photo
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
        if self.__dict__.get("_roiFineEditMode", False):
            self._canvas.create_text(
                OVERLAY_TEXT_OFFSET, OVERLAY_TEXT_OFFSET,
                text="细框ROI模式：拖拽修窄ROI", fill=DRAG_COLOR,
                anchor=tk.NW, tags=CANVAS_OVERLAY_TAG,
            )
        roiBandResult: ColorBandRoiResult | None = self.__dict__.get("_roiBandResult")
        if roiBandResult is not None:
            for run in roiBandResult.runs:
                startX, startY = run.rect[ARRAY_FIRST_INDEX], run.rect[ARRAY_SECOND_INDEX]
                endX, endY = run.rect[ARRAY_THIRD_INDEX], run.rect[ARRAY_THIRD_INDEX + PIXEL_SPAN]
                x1, y1 = self._scalePoint((startX, startY))
                x2, y2 = self._scalePoint((endX, endY))
                color = self._roiBandColor(run.code)
                self._canvas.create_rectangle(
                    x1, y1, x2 + INDEX_STEP, y2 + INDEX_STEP,
                    outline=color, width=OVERLAY_LINE_WIDTH,
                    tags=CANVAS_OVERLAY_TAG,
                )
                self._canvas.create_text(
                    x1, max(NUMERIC_MIN, y1 - OVERLAY_TEXT_OFFSET),
                    text=str(run.code), fill=color, anchor=tk.SW,
                    tags=CANVAS_OVERLAY_TAG,
                )
            for run in roiBandResult.separators:
                startX, startY = run.rect[ARRAY_FIRST_INDEX], run.rect[ARRAY_SECOND_INDEX]
                endX, endY = run.rect[ARRAY_THIRD_INDEX], run.rect[ARRAY_THIRD_INDEX + PIXEL_SPAN]
                x1, y1 = self._scalePoint((startX, startY))
                x2, y2 = self._scalePoint((endX, endY))
                self._canvas.create_rectangle(
                    x1, y1, x2 + INDEX_STEP, y2 + INDEX_STEP,
                    outline=ROI_BAND_SEPARATOR_COLOR, width=OVERLAY_LINE_WIDTH,
                    tags=CANVAS_OVERLAY_TAG,
                )
            for run in roiBandResult.bodyRuns:
                startX, startY = run.rect[ARRAY_FIRST_INDEX], run.rect[ARRAY_SECOND_INDEX]
                endX, endY = run.rect[ARRAY_THIRD_INDEX], run.rect[ARRAY_THIRD_INDEX + PIXEL_SPAN]
                x1, y1 = self._scalePoint((startX, startY))
                x2, y2 = self._scalePoint((endX, endY))
                self._canvas.create_rectangle(
                    x1, y1, x2 + INDEX_STEP, y2 + INDEX_STEP,
                    outline=BODY_EXCLUDE_COLOR, width=OVERLAY_LINE_WIDTH,
                    tags=CANVAS_OVERLAY_TAG,
                )
    ## @brief 双击画布：进入放大细框ROI模式，便于在当前放大画面修窄ROI
    #  @details 全图态双击直接放大当前ROI并进入细框；放大态双击重置细框拖拽状态
    #  @param event 画布鼠标事件
    def _onRedrawRoi(self, event: tk.Event[tk.Canvas]) -> None:
        if self._roiZoomActive:
            self._startRoiFineEdit()
        else:
            self._zoomRoiFineEdit()

    ## @brief 左键按下：开始拖拽框选ROI，同时显示该点颜色
    #  @param event 画布鼠标事件
    def _onMouseDown(self, event: tk.Event[tk.Canvas]) -> None:
        if not self._requireOpenCameraForEdit("画布标注"):
            return
        point: tuple[int, int] = self._canvasToImage(event.x, event.y)
        self._dragStart = point
        self._dragCurrent = point
        self._drawOverlay()

    ## @brief 鼠标悬停画布某点，自动识别色表颜色并显示到状态栏
    #  @param event 画布鼠标移动事件
    def _onCanvasHover(self, event: tk.Event[tk.Canvas]) -> None:
        if self._hsvFrame is None:
            return
        self._pickColorAt(self._canvasToImage(event.x, event.y))

    ## @brief 识别某点颜色：显示HSV、色号与颜色名，未识别显示原因
    #  @param point 原图像素点
    def _pickColorAt(self, point: tuple[int, int]) -> None:
        if self._hsvFrame is None:
            return
        height, width = self._hsvFrame.shape[:2]
        x, y = point
        if not (0 <= x < width and 0 <= y < height):
            return
        hue, saturation, value = [int(v) for v in self._hsvFrame[y, x]]
        ## 黑色分隔须同时低饱和且低亮度；仅偏暗或仅低饱和不算黑色
        isBlack = (
            saturation < PICK_BLACK_SAT_MAX and value < PICK_BLACK_V_MAX
        )
        code = -1
        if not isBlack:
            code = recognizeColorAt(
                self._hsvFrame, x, y, self._colorEntries, radius=PICK_SAMPLE_RADIUS
            )
        if code >= 0:
            resultText = f"色码 {code}  {colorNameForCode(code)}"
        elif isBlack:
            resultText = "黑色分隔"
        else:
            resultText = "未识别"
        self._setStatus(f"({x},{y}) HSV=({hue},{saturation},{value})  {resultText}")

    ## @brief 左键拖动：更新 ROI 预览
    #  @param event 画布鼠标事件
    def _onMouseMove(self, event: tk.Event[tk.Canvas]) -> None:
        if self._capture is None or self._dragStart is None:
            return
        self._dragCurrent = self._canvasToImage(event.x, event.y)
        self._drawOverlay()

    ## @brief 左键松开：提交 ROI 并进入 ROI 局部放大细修态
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
        minSize = ROI_BAND_MIN_SIZE if self._roiFineEditMode else MIN_ROI_SIZE
        if x2 - x1 < minSize or y2 - y1 < minSize:
            self._setStatus(f"ROI 太小，边长至少 {minSize} 像素")
            self._drawOverlay()
            return
        self._roi = (x1, y1, x2, y2)
        self._clearRoiBandResult()
        self._enterRoiZoom(self._roi)
        self._roiFineEditMode = True
        self._drawOverlay()
        self._setStatus(
            f"ROI已更新：{x2 - x1}x{y2 - y1}；拖拽可细修，"
            "双击重新框选，点“识别当前ROI色带”查看结果"
        )







    ## @brief 清空当前 ROI、圆心与拖动状态
    def _clearCurrent(self) -> None:
        if not self._requireOpenCameraForEdit("清空当前标定"):
            return
        # 换货位/换帧序列，清空实际色缓存避免串味
        self._exitRoiZoom(redraw=False)
        self._roi = None
        self._dragStart = None
        self._dragCurrent = None
        self._roiFineEditMode = False
        self._clearRoiBandResult()
        if self._currentFrame is None:
            self._renderPlaceholderFrame()
        else:
            self._drawOverlay()
        self._setStatus("当前 ROI 已清空，可重新框选")



    ## @brief 生成相机绑定配置签名，用于避免每次切CAM重复解析
    #  @param identityConfig config.ini中的摄像头身份配置
    #  @return 可比较的字符串签名
    def _cameraConfigSignature(self, identityConfig: dict[str, str]) -> str:
        keys = sorted(identityConfig)
        return "|".join(f"{key}={identityConfig[key]}" for key in keys)

    ## @brief 生成相机区显示的USB位置绑定摘要
    #  @param identityConfig config.ini中的摄像头身份配置
    #  @return 显示文本
    def _formatCameraBindingText(
        self, identityConfig: dict[str, str], cameraIndex: int,
    ) -> str:
        key: str = f"{CAMERA_IDENTITY_KEY_PREFIX}{cameraIndex}"
        location: str = str(identityConfig.get(key, "")).strip()
        return f"USB位置绑定：CAM{cameraIndex}={location or '未绑定'}"

    ## @brief 读取config.ini中的摄像头稳定身份配置
    #  @return 键到值的字典
    def _readCameraIdentityConfig(self) -> dict[str, str]:
        try:
            parser = loadConfigParser(self._configPath)
        except (OSError, configparser.Error, EdgeError):
            return {}
        if not parser.has_section(USB_SECTION):
            return {}
        result: dict[str, str] = {}
        for key, value in parser.items(USB_SECTION):
            if key.startswith(CAMERA_IDENTITY_KEY_PREFIX) or key == CAMERA_IDENTITY_PROBE_MAX_KEY:
                result[key] = value.strip()
        return result

    ## @brief 启动时只读 mapping.xml，供ROI色带识别反查候选库位
    def _loadPositionList(self) -> None:
        mappingItems: tuple[MappingItem, ...] = ()
        try:
            mappingItems = MappingLoader().load(str(MAPPING_PATH)).items
        except EdgeError as error:
            self._setStatus(f"映射表读取失败：{error}")
        self._mappingItemsByPosition = {
            item.position: item for item in mappingItems
        }
        grouped: dict[str, list[MappingItem]] = defaultdict(list)
        for item in mappingItems:
            if item.group:
                grouped[item.group].append(item)
        self._mappingGroups = {
            name: tuple(items) for name, items in grouped.items()
        }
        cameraByPosition: dict[str, int] = self._geometryCameraByPosition()
        self._positionEntries = [
            PositionEntry(
                position=item.position, toolId=item.toolId,
                cameraIndex=cameraByPosition.get(item.position),
            )
            for item in mappingItems
        ]
        self._refreshPositionTree()
        if self._currentFrame is None:
            self._renderPlaceholderFrame()

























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
        self._cameraBindingTextVar.set(
            self._formatCameraBindingText(
                self._readCameraIdentityConfig(), cameraIndex,
            ),
        )
        self._syncLensInputs(cameraIndex)
        self._positionFilterVar.set(f"CAM{cameraIndex}")
        self._refreshPositionTree()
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
        lensBinding: Any = self._cameraBindings[cameraIndex - CAMERA_MIN]
        if str(lensBinding.identityType).endswith("-missing"):
            self._setStatus(
                f"无法应用 CAM{cameraIndex}：绑定位置 {lensBinding.identity} 当前未插入，"
                "不使用其它相机顶替；请检查摄像头是否插在配置的USB位置"
            )
            return
        deviceIndex: str = lensBinding.deviceAddr
        ## 切档位期间置互斥标志，避免_updateFrame并发读半初始化句柄；finally保证一定复位
        self._switchingCamera = True
        try:
            self._releaseOpenCamera()
            try:
                openedCapture = openCamera(deviceIndex, width, height, fourcc)
            except EdgeError as error:
                self._setStatus(str(error))
                return
            self._capture = openedCapture
            self._openCameraIndex = cameraIndex
            self._emptyFrameCount = 0
            self._setCameraComboSilently(cameraIndex)
            zoomApplied: bool = applyFocusZoom(self._capture, focus, zoom)
            try:
                frame: np.ndarray = readFrame(self._capture)
            except EdgeError as error:
                self._setStatus(
                    f"{error}；新档位首帧暂未就绪，正在等待画面，"
                    "若持续无画面请检查分辨率/FOURCC是否相机支持"
                )
                self._emptyFrameCount = 0
                return
            self._currentFrame = frame
            self._hsvFrame = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)
            # 换分辨率后重绘全图（始终适应窗口）
            self._exitRoiZoom(redraw=False)
            self._renderFrameOnCanvas(frame)
            self._canvas.xview_moveto(SCROLL_MIN)
            self._canvas.yview_moveto(SCROLL_MIN)
        finally:
            self._switchingCamera = False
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
        try:
            writeConfigValues(self._configPath, updates)
        except EdgeError as error:
            messagebox.showerror("配置写回失败", str(error))
            self._setStatus(str(error))
            return
        self._setStatus(f"config.ini 写回并回读校验通过（{len(updates)} 项）")

    ## @brief 关闭窗口前释放相机
    def _onClose(self) -> None:
        self._releaseOpenCamera()
        self.destroy()


## @brief 启动 e3 标定软件
def runCalibrationApp() -> None:
    app: CalibrationApp = CalibrationApp(resolveConfigPath())
    app.mainloop()


if __name__ == "__main__":
    runCalibrationApp()
