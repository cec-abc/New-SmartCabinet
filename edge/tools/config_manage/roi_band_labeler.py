"""窄ROI色带标注/验证工具（轻量版）。

用途：
  1. 打开相机，在实时画面上手工框选一条长窄ROI；
  2. 单击任意点查看该点颜色和HSV（含黑色分隔）；
  3. 识别ROI内的0~5色带，并按mapping.xml反查可能库位。

关键设计（新人维护请先读这里）：
  - 只读生产配置和色表，不写任何文件，不改任何生产代码；
  - 黑色分隔只在本工具内部定义：生产色表loader硬校验可识别色卡必须恰好0~5，
    往生产color_palette.xml加黑色会导致生产启动失败，因此黑色不进生产色表、
    不进五色序列、不参与mapping匹配，仅用于点击取色显示和隔断叠加；
  - 核心识别算法复用 edge/modules/recognition/color_band_roi.py，本文件只做界面。

鼠标操作（尽量简单，无模式切换）：
  左键单击 = 取色；左键拖动 = 框选/重画ROI；滚轮 = 缩放；右键拖动 = 平移。

运行：python -m edge.tools.config_manage.roi_band_labeler
"""
from __future__ import annotations

import configparser
import tkinter as tk
import tkinter.messagebox as messagebox
import tkinter.ttk as ttk
from pathlib import Path
from typing import Any

import cv2
from PIL import Image, ImageTk

from edge.infra.color_palette_loader import ColorPaletteLoader
from edge.infra.mapping_loader import MappingLoader
from edge.modules.recognition.color_band_roi import (
    COLOR_NAMES,
    DEFAULT_GRAY_SAT_RATIO,
    DEFAULT_SCAN_STEP,
    DEFAULT_SCAN_WINDOW,
    ColorBandRoiConfig,
    analyzeColorBandRoi,
    classifyHue,
    formatRoiBandResult,
)

# 生产配置目录（只读）：与生产使用同一份色表、mapping和镜头参数
CONFIG_DIR = Path(__file__).resolve().parents[2] / 'config'
CONFIG_PATH = CONFIG_DIR / 'config.ini'
PALETTE_PATH = CONFIG_DIR / 'color_palette.xml'
MAPPING_PATH = CONFIG_DIR / 'mapping.xml'

# 本工具内部黑色分隔判据：低饱和或过暗，只用于取色显示，不参与识别
BLACK_NAME = '黑色分隔'
BLACK_SAT_MAX = 45
BLACK_V_MAX = 75

# 画布显示常量
CANVAS_BG = '#1E1E1E'
ROI_COLOR = '#00FF00'
DRAG_COLOR = '#00FFFF'
BODY_COLOR = '#808080'
SEPARATOR_COLOR = '#555555'
TEXT_HEIGHT = 14
MIN_DRAG_PX = 3          # 小于该位移视为单击取色，否则视为拖框
MIN_ROI_SIZE = 8         # ROI短边最小像素，过滤误拖
ZOOM_MIN, ZOOM_MAX, ZOOM_STEP = 0.25, 16.0, 1.2
PADDING = 6


## @brief 读取config.ini为ConfigParser；失败抛错
def readConfig() -> configparser.ConfigParser:
    parser = configparser.ConfigParser()
    parser.read(CONFIG_PATH, encoding='utf-8')
    return parser


def readCameraIndices(parser: configparser.ConfigParser) -> list[int]:
    """从config.ini读取相机索引列表；只读。"""
    raw = parser.get('usb', 'camera_indices', fallback='1,2').strip()
    indices = [int(t) for t in raw.split(',') if t.strip().isdigit()]
    return indices or [1, 2]


## @brief 读镜头光学参数键（焦点/变焦），缺失回退默认
def readOpticalValue(parser: configparser.ConfigParser,
                     key: str, cameraIndex: int) -> float | None:
    """按相机路号读取焦点/变焦绝对值；路号1对应第1个逗号分隔值。"""
    raw = parser.get('usb', key, fallback='').strip()
    values = [t.strip() for t in raw.split(',')]
    if 1 <= cameraIndex <= len(values):
        try:
            return float(values[cameraIndex - 1])
        except ValueError:
            return None
    return None


## @brief 向相机下发焦点/变焦绝对位置（UVC属性）
def applyFocusZoom(capture: Any, focus: float | None,
                   zoom: float | None) -> None:
    """下发现场固定对焦/变焦，保证取景清晰度和生产一致。"""
    if getattr(cv2, 'CAP_PROP_AUTOFOCUS', None) is not None:
        capture.set(cv2.CAP_PROP_AUTOFOCUS, 0.0)
    if focus is not None and getattr(cv2, 'CAP_PROP_FOCUS', None) is not None:
        capture.set(cv2.CAP_PROP_FOCUS, focus)
    if zoom is not None and getattr(cv2, 'CAP_PROP_ZOOM', None) is not None:
        capture.set(cv2.CAP_PROP_ZOOM, zoom)


def loadColorEntries() -> dict[int, Any]:
    """读生产色表0~5；黑色由本工具另行判断，不改生产文件。"""
    palette = ColorPaletteLoader().load(str(PALETTE_PATH))
    return {spec.id: spec for spec in palette.colors}


def loadMappingItems() -> list[Any]:
    """读mapping.xml，供五色序列反查库位。"""
    return list(MappingLoader().load(str(MAPPING_PATH)).items)


def readFrame(capture: Any) -> Any:
    """取一帧，失败时重试几次。"""
    for _ in range(3):
        ok, frame = capture.read()
        if ok and frame is not None:
            return frame
    return None


class RoiBandLabeler(tk.Tk):
    """窄ROI色带标注窗口；单文件、无写盘、无复杂状态。"""

    def __init__(self) -> None:
        super().__init__()
        self.title('窄ROI色带标注工具（只读配置，不写盘）')
        self.geometry('1600x900')

        self._config = readConfig()
        self._cameraIndices = readCameraIndices(self._config)
        self._colorEntries = loadColorEntries()
        self._mappingItems = loadMappingItems()

        self._capture: Any | None = None
        self._frame: Any | None = None
        self._hsv: Any | None = None
        self._photo: ImageTk.PhotoImage | None = None

        # 视图变换：画布坐标 = 图像坐标 * zoom + pan
        self._zoom, self._panX, self._panY = 1.0, 0.0, 0.0

        # 鼠标状态：单击取色与拖框ROI靠位移区分，不设模式切换
        self._dragStart: tuple[int, int] | None = None
        self._dragCurrent: tuple[int, int] | None = None
        self._dragMoved = False
        self._panStart: tuple[float, float] | None = None

        self._roi: tuple[int, int, int, int] | None = None
        self._result: Any | None = None

        self._cameraVar = tk.StringVar(value=str(self._cameraIndices[0]))
        self._directionVar = tk.StringVar(value='自动')
        self._windowVar = tk.StringVar(value=str(DEFAULT_SCAN_WINDOW))
        self._stepVar = tk.StringVar(value=str(DEFAULT_SCAN_STEP))
        self._grayVar = tk.StringVar(value=str(int(DEFAULT_GRAY_SAT_RATIO * 100)))
        self._statusVar = tk.StringVar(value='就绪：打开相机后左键拖框，单击取色')
        self._pickVar = tk.StringVar(value='单击画面查看颜色')

        self._buildLayout()
        self.protocol('WM_DELETE_WINDOW', self._onClose)

    # ------------------------------------------------------------------
    # 界面
    # ------------------------------------------------------------------
    def _buildLayout(self) -> None:
        body = ttk.Frame(self, padding=PADDING)
        body.pack(fill=tk.BOTH, expand=True)
        left = ttk.Frame(body)
        left.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        right = ttk.Frame(body, width=330)
        right.pack(side=tk.RIGHT, fill=tk.Y, padx=PADDING)

        cam = ttk.LabelFrame(left, text='相机', padding=PADDING)
        cam.pack(fill=tk.X)
        ttk.Combobox(
            cam, values=[str(i) for i in self._cameraIndices],
            textvariable=self._cameraVar, state='readonly', width=6,
        ).pack(side=tk.LEFT)
        for text, cmd in (('打开', self._openCamera), ('关闭', self._closeCamera)):
            ttk.Button(cam, text=text, command=cmd).pack(side=tk.LEFT, padx=PADDING)
        ttk.Button(cam, text='适应全图', command=self._fitView).pack(side=tk.RIGHT)
        ttk.Label(
            cam, text='左键拖框=选ROI；单击=取色；滚轮=缩放；右键拖动=平移',
        ).pack(side=tk.LEFT, padx=PADDING)

        self._canvas = tk.Canvas(left, bg=CANVAS_BG, highlightthickness=0)
        self._canvas.pack(fill=tk.BOTH, expand=True, pady=PADDING)
        for seq, handler in (
            ('<ButtonPress-1>', self._onLeftDown),
            ('<B1-Motion>', self._onLeftMove),
            ('<ButtonRelease-1>', self._onLeftUp),
            ('<ButtonPress-3>', self._onRightDown),
            ('<B3-Motion>', self._onRightMove),
            ('<ButtonRelease-3>', self._onRightUp),
            ('<MouseWheel>', self._onWheel),
        ):
            self._canvas.bind(seq, handler)

        panel = ttk.LabelFrame(right, text='ROI色带识别', padding=PADDING)
        panel.pack(fill=tk.X, pady=PADDING)
        ttk.Label(panel, text='方向：自动 / 横向 / 纵向').pack(anchor=tk.W)
        ttk.Combobox(
            panel, values=('自动', '横向', '纵向'),
            textvariable=self._directionVar, state='readonly', width=10,
        ).pack(fill=tk.X)
        for label, var, low, high in (
            ('扫描窗口(行)', self._windowVar, 3, 100),
            ('扫描步进(px)', self._stepVar, 1, 10),
            ('灰隔%(50~98)', self._grayVar, 50, 98),
        ):
            ttk.Label(panel, text=label).pack(anchor=tk.W, pady=(PADDING, 0))
            ttk.Spinbox(panel, from_=low, to=high, textvariable=var, width=8).pack(fill=tk.X)
        ttk.Button(
            panel, text='识别当前ROI色带', command=self._runRecognition,
        ).pack(fill=tk.X, pady=PADDING)

        pick = ttk.LabelFrame(right, text='点击取色', padding=PADDING)
        pick.pack(fill=tk.X, pady=PADDING)
        ttk.Label(pick, textvariable=self._pickVar, wraplength=300).pack(fill=tk.X)

        result = ttk.LabelFrame(right, text='识别结果', padding=PADDING)
        result.pack(fill=tk.BOTH, expand=True, pady=PADDING)
        self._text = tk.Text(result, height=TEXT_HEIGHT, wrap=tk.WORD)
        scroll = ttk.Scrollbar(result, orient=tk.VERTICAL, command=self._text.yview)
        self._text.configure(yscrollcommand=scroll.set)
        self._text.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        scroll.pack(side=tk.RIGHT, fill=tk.Y)
        self._setText('尚未识别。')

        tk.Label(self, textvariable=self._statusVar, anchor=tk.W).pack(fill=tk.X)

    # ------------------------------------------------------------------
    # 相机
    # ------------------------------------------------------------------
    def _openCamera(self) -> None:
        self._closeCamera()
        try:
            index = int(self._cameraVar.get())
        except ValueError:
            messagebox.showerror('相机', '相机索引非法')
            return
        capture = cv2.VideoCapture(index, cv2.CAP_DSHOW)
        if not capture.isOpened():
            messagebox.showerror('相机', f'无法打开相机 {index}')
            capture.release()
            return
        # 下发现场固定镜头参数，保证拍到的画面与生产同口径
        applyFocusZoom(
            capture,
            readOpticalValue(self._config, 'focus_positions', index),
            readOpticalValue(self._config, 'zoom_positions', index),
        )
        self._capture = capture
        self._statusVar.set(f'相机 {index} 已打开')
        self._tick()
        self.after(50, self._fitView)  # 首帧到达后自动适应画布

    def _closeCamera(self) -> None:
        if self._capture is not None:
            self._capture.release()
        self._capture = None
        self._frame = self._hsv = self._result = self._roi = None
        self._canvas.delete('all')
        self._zoom, self._panX, self._panY = 1.0, 0.0, 0.0

    def _tick(self) -> None:
        if self._capture is not None:
            frame = readFrame(self._capture)
            if frame is not None:
                self._frame = frame
                self._hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)
                self._render()
        self.after(33, self._tick)

    def _onClose(self) -> None:
        self._closeCamera()
        self.destroy()

    # ------------------------------------------------------------------
    # 视图坐标变换与缩放
    # ------------------------------------------------------------------
    def _toCanvas(self, x: float, y: float) -> tuple[float, float]:
        return x * self._zoom + self._panX, y * self._zoom + self._panY

    def _toImage(self, cx: float, cy: float) -> tuple[int, int]:
        return (
            int(round((cx - self._panX) / self._zoom)),
            int(round((cy - self._panY) / self._zoom)),
        )

    def _fitView(self) -> None:
        if self._frame is None:
            return
        h, w = self._frame.shape[:2]
        cw = max(1, self._canvas.winfo_width())
        ch = max(1, self._canvas.winfo_height())
        self._zoom = max(ZOOM_MIN, min(ZOOM_MAX, min(cw / w, ch / h)))
        self._panX = self._panY = 0.0
        self._render()

    def _zoomAt(self, cx: float, cy: float, factor: float) -> None:
        """以光标为中心缩放：保持光标下的图像点不动。"""
        ix, iy = self._toImage(cx, cy)
        self._zoom = max(ZOOM_MIN, min(ZOOM_MAX, self._zoom * factor))
        self._panX, self._panY = cx - ix * self._zoom, cy - iy * self._zoom
        self._render()

    # ------------------------------------------------------------------
    # 鼠标
    # ------------------------------------------------------------------
    def _onLeftDown(self, event: tk.Event[tk.Canvas]) -> None:
        if self._frame is None:
            self._setStatus('请先打开相机')
            return
        self._dragStart = self._dragCurrent = self._toImage(event.x, event.y)
        self._dragMoved = False

    def _onLeftMove(self, event: tk.Event[tk.Canvas]) -> None:
        if self._dragStart is None:
            return
        self._dragCurrent = self._toImage(event.x, event.y)
        if (abs(self._dragCurrent[0] - self._dragStart[0]) >= MIN_DRAG_PX
                or abs(self._dragCurrent[1] - self._dragStart[1]) >= MIN_DRAG_PX):
            self._dragMoved = True
        self._render()

    def _onLeftUp(self, event: tk.Event[tk.Canvas]) -> None:
        if self._dragStart is None or self._dragCurrent is None:
            return
        start, end, moved = self._dragStart, self._dragCurrent, self._dragMoved
        self._dragStart = self._dragCurrent = None
        self._dragMoved = False
        if not moved:
            self._pickColor(start[0], start[1])
            return
        x1, x2 = sorted((start[0], end[0]))
        y1, y2 = sorted((start[1], end[1]))
        if x2 - x1 < MIN_ROI_SIZE or y2 - y1 < MIN_ROI_SIZE:
            self._setStatus('ROI太小，请重新拖动')
            self._render()
            return
        self._roi = (x1, y1, x2, y2)
        self._result = None
        self._setText('尚未识别。')  # 重画ROI后清掉上一次结果，避免误读
        self._setStatus(f'ROI={x2-x1}×{y2-y1}px，点“识别当前ROI色带”')
        self._render()

    def _onRightDown(self, event: tk.Event[tk.Canvas]) -> None:
        self._panStart = (event.x - self._panX, event.y - self._panY)

    def _onRightMove(self, event: tk.Event[tk.Canvas]) -> None:
        if self._panStart is not None:
            self._panX, self._panY = (
                event.x - self._panStart[0], event.y - self._panStart[1],
            )
            self._render()

    def _onRightUp(self, event: tk.Event[tk.Canvas]) -> None:
        self._panStart = None

    def _onWheel(self, event: tk.Event[tk.Canvas]) -> None:
        self._zoomAt(event.x, event.y, ZOOM_STEP if event.delta > 0 else 1.0 / ZOOM_STEP)

    # ------------------------------------------------------------------
    # 取色 / 识别
    # ------------------------------------------------------------------
    def _pickColor(self, x: int, y: int) -> None:
        if self._hsv is None:
            return
        h, w = self._hsv.shape[:2]
        if not (0 <= x < w and 0 <= y < h):
            return
        hue, sat, val = [int(v) for v in self._hsv[y, x]]
        if sat < BLACK_SAT_MAX or val < BLACK_V_MAX:
            code, name = '-', BLACK_NAME
        else:
            colorCode = classifyHue(hue, self._colorEntries)
            code = str(colorCode) if colorCode is not None else '-'
            name = COLOR_NAMES.get(colorCode, '未识别') if colorCode is not None else '未识别'
        self._pickVar.set(
            f'点({x},{y})  H={hue} S={sat} V={val}\n色码={code}  {name}'
        )

    def _runRecognition(self) -> None:
        if self._frame is None or self._hsv is None:
            self._setStatus('请先打开相机')
            return
        if self._roi is None:
            self._setStatus('请先左键拖框选ROI')
            return
        try:
            config = ColorBandRoiConfig(
                direction=self._directionVar.get(),
                scanWindow=int(self._windowVar.get()),
                scanStep=int(self._stepVar.get()),
                graySatRatio=int(self._grayVar.get()) / 100.0,
            )
        except ValueError:
            self._setStatus('参数非法')
            return
        self._result = analyzeColorBandRoi(
            self._frame, self._hsv, self._roi,
            self._colorEntries, self._mappingItems, config=config,
        )
        self._setText(formatRoiBandResult(self._result))
        self._setStatus(self._result.summary + '（未写盘）')
        self._render()

    def _setText(self, value: str) -> None:
        self._text.configure(state=tk.NORMAL)
        self._text.delete('1.0', tk.END)
        self._text.insert(tk.END, value)
        self._text.configure(state=tk.DISABLED)

    def _setStatus(self, message: str) -> None:
        self._statusVar.set(message)

    # ------------------------------------------------------------------
    # 绘制
    # ------------------------------------------------------------------
    def _drawRect(self, rect: tuple[int, int, int, int],
                  color: str, width: int = 1) -> None:
        x1, y1 = self._toCanvas(rect[0], rect[1])
        x2, y2 = self._toCanvas(rect[2], rect[3])
        self._canvas.create_rectangle(x1, y1, x2, y2, outline=color, width=width)

    def _render(self) -> None:
        self._canvas.delete('all')
        if self._frame is None:
            return
        h, w = self._frame.shape[:2]
        resized = Image.fromarray(cv2.cvtColor(self._frame, cv2.COLOR_BGR2RGB)).resize(
            (max(1, int(w * self._zoom)), max(1, int(h * self._zoom))),
            Image.Resampling.BILINEAR,
        )
        self._photo = ImageTk.PhotoImage(resized)  # 保持引用，防止被GC回收
        self._canvas.create_image(self._panX, self._panY, anchor=tk.NW, image=self._photo)

        if self._roi is not None:
            self._drawRect(self._roi, ROI_COLOR, 2)
        if self._dragStart is not None and self._dragCurrent is not None and self._dragMoved:
            x1, x2 = sorted((self._dragStart[0], self._dragCurrent[0]))
            y1, y2 = sorted((self._dragStart[1], self._dragCurrent[1]))
            self._drawRect((x1, y1, x2, y2), DRAG_COLOR, 2)
        if self._result is not None:
            # 有效色段绿、隔断深灰、排除本体灰，颜色与文本框对应
            for group, color in (
                (self._result.runs, ROI_COLOR),
                (self._result.separators, SEPARATOR_COLOR),
                (self._result.bodyRuns, BODY_COLOR),
            ):
                for run in group:
                    self._drawRect(run.rect, color, 1)


## @brief ROI色带标注工具入口
def main() -> None:
    RoiBandLabeler().mainloop()


if __name__ == '__main__':
    main()
