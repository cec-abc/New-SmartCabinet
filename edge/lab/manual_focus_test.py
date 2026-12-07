"""单人手动对焦 / 变焦测试：用方向键或字符键实时调摄像头对焦与变焦，看清画面。

复用生产 CameraDevice / CameraFactory，不另造设备逻辑，保证与生产行为一致。
支持一键探测：把焦点 / 变焦属性下到摄像头再回读，据此判断硬件到底支不支持。

用法：
    python edge/lab/manual_focus_test.py --device 0          # Windows 摄像头索引 0
    python edge/lab/manual_focus_test.py --device /dev/video0  # 麒麟固定路径
    python edge/lab/manual_focus_test.py --device 2 --wide    # 启动后直接拉到最广角
    python edge/lab/manual_focus_test.py --device 2 --zoom 357  # 启动后指定变焦值
    python edge/lab/manual_focus_test.py --device 2 --color-box 280,360,410,378  # 临时改颜色框

键位：
    对焦粗调： ← 或 [ 减小     → 或 ] 增大
    对焦微调： ↑ 增大          ↓ 减小      （每步约粗调的五分之一，便于落到清晰点）
    自动对焦： a 开启          m 关闭
    广角：     w 一键拉到最小变焦（视野最大）   t 一键拉到最大变焦（视野最小）
    变焦：     , 更广角         . 更远摄        （每步由 --zoom-step 指定，默认 50）
    通用：     r 回读对焦/变焦   c 立刻打印颜色框内颜色   q 退出

颜色框：程序启动时会画一个黄色框，框内颜色实时输出 BGR / RGB / HSV / 偏红像素。
        长期改框位置=改文件顶部 COLOR_BOX 四个数；临时改=加 --color-box x1,y1,x2,y2。
        坐标原点是摄像头画面左上角，不含窗口标题栏；改分辨率后框坐标要同比缩放。

识别效率：颜色识别只切框内 ROI，不做整图检测，也不跑模型。
          本机 640x480 帧、67x20 框实测：切图（坐标钳制+切片）约 0.002 毫秒/帧，
          识别框内颜色约 0.19 毫秒/帧；切图几乎不耗时，耗时集中在颜色统计。
          画黄框和文字约 2.8~3.1 毫秒/帧（约 320~360 次/秒）；瓶颈在取帧与显示。
          程序每 30 帧在控制台打印一次切图/识别的实际耗时和循环帧率，按 c 可打印本次耗时。

注意：变焦数值越小视野越广。定焦镜头拉不动变焦，只能换广角镜头；
      改视野后每个工具在画面里变小，必须整表重标 ROI 对照表。
"""

from __future__ import annotations

import sys
from pathlib import Path

## 允许从任意目录直接运行本调试脚本：把工程根（edge 包的父目录）加入模块搜索路径，
## 否则在 edge/lab 下直接 python manual_focus_test.py 会因找不到 edge 包而 ModuleNotFoundError
sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

import argparse
import contextlib
import time

import cv2
import numpy as np

try:
    from PIL import Image, ImageDraw, ImageFont
except ImportError:  # 无 Pillow 时中文无法渲染，自动回退英文提示
    Image = ImageDraw = ImageFont = None

from edge.modules.usb.usb_camera_device import (
    FOCUS_POSITION_MAX,
    FOCUS_POSITION_MIN,
    FRAME_SOURCE_CAMERA,
    ZOOM_POSITION_MAX,
    ZOOM_POSITION_MIN,
    CameraDevice,
    CameraFactory,
)

## @brief 颜色识别框：左上角 (x1,y1) 与右下角 (x2,y2)，原点在摄像头画面左上角，不含窗口标题栏
#  @note 要改框的位置就改这四个数；也可用命令行 --color-box x1,y1,x2,y2 临时覆盖
COLOR_BOX: tuple[int, int, int, int] = (182,293,249,313)
## @brief 颜色统计打印间隔帧数，避免控制台刷屏
COLOR_LOG_EVERY_FRAMES: int = 30

## 方向键原始键值：Windows 图形库返回高字节扩展码，Linux 用小键值，两套都要认
_ARROW_KEY_LEFT = frozenset((2424832, 81))
_ARROW_KEY_RIGHT = frozenset((2555904, 83))
_ARROW_KEY_UP = frozenset((2490368, 82))
_ARROW_KEY_DOWN = frozenset((2621440, 84))


## @brief 把 waitKey 的原始返回值翻译成方向名；非方向键返回空串
#  @param rawKey waitKey 原始返回值，未做 0xFF 截断
#  @return left/right/up/down 之一，非方向键返回空串
def _arrowDirection(rawKey):
    if rawKey in _ARROW_KEY_LEFT:
        return "left"
    if rawKey in _ARROW_KEY_RIGHT:
        return "right"
    if rawKey in _ARROW_KEY_UP:
        return "up"
    if rawKey in _ARROW_KEY_DOWN:
        return "down"
    return ""


## @brief 解析命令行传进来的颜色框坐标；格式 x1,y1,x2,y2
#  @param text 用户输入的四个整数，逗号分隔
#  @return 解析成功的框坐标；格式不对时回退到程序内默认框
def _parseColorBox(text: str) -> tuple[int, int, int, int]:
    try:
        values = tuple(int(part.strip()) for part in text.split(","))
    except ValueError:
        print(f"颜色框格式不对：{text}，应为 x1,y1,x2,y2；用默认框 {COLOR_BOX}")
        return COLOR_BOX
    if len(values) != 4 or values[0] >= values[2] or values[1] >= values[3]:
        print(f"颜色框坐标不对：{text}，必须 x1<x2 且 y1<y2；用默认框 {COLOR_BOX}")
        return COLOR_BOX
    return values  # type: ignore[return-value]


## @brief 探测摄像头硬件是否支持对焦 / 变焦：下发一个测试值再回读，两者接近视为支持
#  @param deviceAddr 设备地址：Windows 写索引、Linux 写 /dev/... 固定路径
#  @param isWindows 是否 Windows 平台
#  @return 能力字典：每项含 supported 标志与下发 / 回读原始值
def probeCapabilities(deviceAddr, isWindows):
    backend = cv2.CAP_DSHOW if isWindows else cv2.CAP_V4L2
    try:
        index = int(deviceAddr) if isWindows else deviceAddr
    except ValueError:
        index = deviceAddr
    capability = {"focus": {"supported": False}, "zoom": {"supported": False}}
    with contextlib.suppress(Exception):
        capture = cv2.VideoCapture(index, backend)
        try:
            if not capture.isOpened():
                return capability
            focusId = getattr(cv2, "CAP_PROP_FOCUS_ABSOLUTE", None)
            if focusId is None:
                focusId = getattr(cv2, "CAP_PROP_FOCUS", None)
            if focusId is not None:
                capability["focus"] = _probeOneControl(capture, int(focusId))
            zoomId = getattr(cv2, "CAP_PROP_ZOOM", None)
            if zoomId is not None:
                capability["zoom"] = _probeOneControl(capture, int(zoomId))
        finally:
            capture.release()
    return capability


## @brief 对单个控制属性做下发 + 回读探测
#  @param capture 已打开的 VideoCapture 句柄
#  @param propertyId 属性号
#  @return 探测结果字典
def _probeOneControl(capture, propertyId):
    ## 取一个与当前值不同的测试值，能看出回读是否真的跟着变
    current = capture.get(propertyId)
    testValue = 0.0 if abs(current - 0.0) > 1e-6 else 1.0
    capture.set(propertyId, testValue)
    readback = capture.get(propertyId)
    ## 部分驱动静默忽略不支持的控制，下发后回读不跟随；两者接近才认为支持
    supported = abs(readback - testValue) <= max(1e-3, abs(testValue) * 0.1)
    return {
        "supported": bool(supported),
        "testValue": float(testValue),
        "readback": float(readback),
    }


## @brief 下发变焦值并打印结果；数值越小视野越广
#  @param device 已打开的生产摄像头设备
#  @param zoomSupported 能力探测是否认定硬件支持变焦
#  @param target 目标变焦值，自动钳制到设备合法范围
#  @param reason 操作说明，仅用于打印
#  @return 实际下发的变焦值
def _applyZoom(device: CameraDevice, zoomSupported: bool, target: float,
               reason: str) -> float:
    value = min(max(target, ZOOM_POSITION_MIN), ZOOM_POSITION_MAX)
    if not zoomSupported:
        print("注意：能力探测认为本机不支持变焦，下面只更新程序显示值，画面不会变宽")
    try:
        device.setZoomPosition(value)
    except Exception as error:  # noqa: BLE001 实验室脚本：驱动拒绝时给出明确原因即可
        print(f"变焦下发失败：{error}；可检查设备占用与驱动，或直接换广角镜头")
        return device.getZoomPosition()
    print(f"{reason}：变焦={value:.1f}（越小视野越广；改完请重新调焦）")
    return value


def _decodeFrame(frameBytes):
    ## readFrame 走生产链路返回 JPEG 字节，这里解回 numpy 数组用于本地预览
    if not frameBytes:
        return None
    array = np.frombuffer(frameBytes, dtype=np.uint8)
    return cv2.imdecode(array, cv2.IMREAD_COLOR)


## 常见中文字体候选：Windows 与麒麟 Linux 下各列几个，命中第一个存在的即可
_FONT_CANDIDATES = (
    "C:/Windows/Fonts/msyh.ttc",
    "C:/Windows/Fonts/simhei.ttf",
    "C:/Windows/Fonts/simsun.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
)


## @brief 查找可用中文字体：按候选列表取第一个存在的字体文件
#  @param size 字号像素
#  @return Pillow 字体实例；无 Pillow 或找不到字体时返回 None
def _loadChineseFont(size):
    if ImageFont is None:
        return None
    for path in _FONT_CANDIDATES:
        if Path(path).exists():
            try:
                return ImageFont.truetype(path, size)
            except OSError:
                continue
    return None


## @brief 在帧上绘制文字：cv2.putText 内置字体不支持中文（画成问号），有字体时改用 Pillow
#  @param frame BGR 帧
#  @param text 要显示的文本
#  @param fallbackText 无中文字体时的 ASCII 回退文本
#  @param org 文字左上角坐标 (x, y)
#  @param colorBgr BGR 颜色
#  @param font Pillow 字体；None 时走 OpenCV 回退
#  @return 绘制后的帧
def _putText(frame, text, fallbackText, org, colorBgr, font):
    if font is None:
        cv2.putText(frame, fallbackText, org, cv2.FONT_HERSHEY_SIMPLEX, 0.8, colorBgr, 2)
        return frame
    image = Image.fromarray(cv2.cvtColor(frame, cv2.COLOR_BGR2RGB))
    ImageDraw.Draw(image).text(org, text, font=font, fill=(colorBgr[2], colorBgr[1], colorBgr[0]))
    return cv2.cvtColor(np.asarray(image), cv2.COLOR_RGB2BGR)


## @brief 统计颜色框内的 OpenCV 颜色：整体均值、偏红像素均值，并分别记切图与识别耗时
#  @param frame BGR 帧
#  @param box 颜色框 (x1,y1,x2,y2)，超界部分自动钳制到画面内
#  @return 颜色统计字典，含 sliceMs 切图耗时与 colorMs 识别耗时；框完全落在画面外时返回 None
def _boxColorStats(frame: np.ndarray, box: tuple[int, int, int, int]) -> dict[str, object] | None:
    sliceStart = time.perf_counter()
    height, width = frame.shape[:2]
    x1 = max(0, min(box[0], width - 1))
    y1 = max(0, min(box[1], height - 1))
    x2 = max(0, min(box[2], width))
    y2 = max(0, min(box[3], height))
    if x2 <= x1 or y2 <= y1:
        return None
    ## 只切框内区域：numpy 切片是视图，不复制整张图，后面的统计也只处理这点像素
    roi = frame[y1:y2, x1:x2]
    sliceMs = (time.perf_counter() - sliceStart) * 1000.0
    colorStart = time.perf_counter()
    bgrMean = roi.reshape(-1, 3).mean(axis=0)
    rgbMean = cv2.cvtColor(roi, cv2.COLOR_BGR2RGB).reshape(-1, 3).mean(axis=0)
    hsvMean = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV).reshape(-1, 3).mean(axis=0)
    ## 偏红判据：红通道显著高于绿、蓝通道，避免整框被灰白背景稀释
    redChannel = roi[:, :, 2].astype(np.int16)
    greenChannel = roi[:, :, 1].astype(np.int16)
    blueChannel = roi[:, :, 0].astype(np.int16)
    redMask = (redChannel > greenChannel + 30) & (redChannel > blueChannel + 30)
    redCount = int(redMask.sum())
    redBgr = roi[redMask].mean(axis=0) if redCount else bgrMean
    colorMs = (time.perf_counter() - colorStart) * 1000.0
    return {
        "bgr": tuple(round(float(value), 1) for value in bgrMean),
        "rgb": tuple(round(float(value), 1) for value in rgbMean),
        "hsv": tuple(round(float(value), 1) for value in hsvMean),
        "redBgr": tuple(round(float(value), 1) for value in redBgr),
        "redRatio": round(redCount / float(roi.shape[0] * roi.shape[1]), 3),
        "sliceMs": round(sliceMs, 4),
        "colorMs": round(colorMs, 4),
    }


## @brief 把颜色统计拼成一行控制台输出
#  @param box 颜色框坐标
#  @param stats _boxColorStats 的统计结果
#  @return 可直接 print 的文本
def _formatColorLine(box: tuple[int, int, int, int], stats: dict[str, object]) -> str:
    return (
        f"颜色框 {box}  BGR={stats['bgr']}  RGB={stats['rgb']}  HSV={stats['hsv']}"
        f"  偏红像素BGR={stats['redBgr']}  红占比={float(stats['redRatio']):.1%}"
    )


## @brief 把切图与识别耗时拼成一行控制台输出
#  @param stats 含 sliceMs / colorMs 的颜色统计字典
#  @param loopFps 循环帧率；None 表示只打印本次耗时
#  @param isCurrent True 打印本次耗时，False 打印窗口平均耗时
#  @return 可直接 print 的文本
def _formatTimingLine(stats: dict[str, object], loopFps: float | None = None,
                      isCurrent: bool = False) -> str:
    prefix = "本次耗时" if isCurrent else "平均耗时"
    text = (f"{prefix}：切图 {float(stats['sliceMs']):.4f} 毫秒"
            f"  |  识别框内颜色 {float(stats['colorMs']):.4f} 毫秒")
    if loopFps is not None:
        text += f"  |  循环 {loopFps:.1f} 帧/秒"
    return text


## @brief 在画面上画出颜色框并叠加实时颜色文字
#  @param frame BGR 帧
#  @param box 颜色框 (x1,y1,x2,y2)
#  @param stats _boxColorStats 的统计结果
#  @param font 中文字体；None 时走 ASCII 回退
#  @return 绘制后的帧
def _drawColorBox(frame: np.ndarray, box: tuple[int, int, int, int],
                  stats: dict[str, object] | None, font) -> np.ndarray:
    cv2.rectangle(frame, (box[0], box[1]), (box[2], box[3]), (0, 255, 255), 2)
    if stats is None:
        return frame
    label = f"框内 BGR {stats['bgr']}  红占比 {float(stats['redRatio']):.0%}"
    fallback = f"box BGR {stats['bgr']} red {float(stats['redRatio']):.0%}"
    return _putText(frame, label, fallback, (box[0], max(0, box[1] - 34)),
                    (0, 255, 255), font)


def _loadConfigFrameSize():
    """读现场配置里的采集分辨率，与生产口径一致；缺省或 0 表示用驱动默认档。"""
    try:
        from edge.infra.config_manager import IniConfigManager
        configPath = Path(__file__).resolve().parent.parent / "config" / "config.ini"
        config = IniConfigManager(str(configPath))
        return int(config.get("usb", "frame_width", default=0)), int(
            config.get("usb", "frame_height", default=0),
        )
    except Exception:  # noqa: BLE001 配置读不到就按默认档，不挡对焦调试
        return 0, 0


def main():
    parser = argparse.ArgumentParser(description="手动对焦 / 变焦测试")
    parser.add_argument(
        "--device",
        default="1",
        help="摄像头地址：Windows 写索引，Linux 写 /dev/videoN",
    )
    parser.add_argument(
        "--frame-width", type=int, default=None,
        help="采集宽度；缺省读 config.ini 的 usb.frame_width，0 = 驱动默认档",
    )
    parser.add_argument(
        "--frame-height", type=int, default=None,
        help="采集高度；缺省读 config.ini 的 usb.frame_height，0 = 驱动默认档",
    )
    parser.add_argument(
        "--wide", action="store_true",
        help="启动后直接切到最广角（变焦拉到最小值 0）",
    )
    parser.add_argument(
        "--zoom", type=float, default=None,
        help="启动后直接设置变焦值（0~1020，越小视野越广）；与 --wide 同时给时以本项为准",
    )
    parser.add_argument(
        "--zoom-step", type=float, default=50.0,
        help=",/. 变焦按键每步变化量，默认 50",
    )
    parser.add_argument(
        "--color-box", default="",
        help="颜色识别框 x1,y1,x2,y2；不填用程序内 COLOR_BOX 常量",
    )
    args = parser.parse_args()

    colorBox = _parseColorBox(args.color_box) if args.color_box else COLOR_BOX
    print(f"颜色识别框（画面坐标，不含窗口标题栏）: {colorBox}")
    print("要长期改框位置，改文件顶部 COLOR_BOX 四个数；临时改加 --color-box x1,y1,x2,y2")

    configWidth, configHeight = _loadConfigFrameSize()
    frameWidth = args.frame_width if args.frame_width is not None else configWidth
    frameHeight = args.frame_height if args.frame_height is not None else configHeight

    isWindows = sys.platform.startswith("win")
    deviceAddr = args.device
    probe = probeCapabilities(deviceAddr, isWindows)
    print("==== 硬件能力探测 ====")
    for name, result in probe.items():
        flag = "支持" if result.get("supported") else "不支持 / 被驱动静默忽略"
        detail = ""
        if "testValue" in result:
            detail = f"（下发={result['testValue']}, 回读={result['readback']}）"
        print(f"  {name}: {flag}{detail}")
    print("=======================")

    ## 复用生产设备取真帧并下发对焦 / 变焦；camera 源必须传 None 才走真实抓帧
    device = CameraFactory.createDevice(
        deviceAddr, None, frameSource=FRAME_SOURCE_CAMERA,
        frameWidth=frameWidth, frameHeight=frameHeight,
    )
    try:
        device.open()
        sizeText = (
            f"{frameWidth}x{frameHeight}" if frameWidth > 0 and frameHeight > 0
            else "驱动默认档"
        )
        print(f"采集分辨率请求: {sizeText}（改分辨率后请整表重标 ROI 对照表）")
    except Exception as error:  # noqa: BLE001
        print(f"无法打开摄像头 {deviceAddr}：{error}")
        print("请确认设备号正确、摄像头已接入且未被其他程序占用后重试")
        return
    zoomReady = bool(probe.get("zoom", {}).get("supported", False))
    if args.zoom is not None:
        _applyZoom(device, zoomReady, args.zoom, "启动指定变焦")
    elif args.wide:
        _applyZoom(device, zoomReady, ZOOM_POSITION_MIN, "启动最广角")
    print("已打开摄像头，按方向键 / 字符键调对焦与变焦，按 q 退出")
    print("对焦粗调: ←/[ 减  →/] 增   对焦微调: ↑ 增  ↓ 减   a 自动  m 手动")
    print("广角: w 一键最广角   t 一键最长焦   变焦: , 更广角  . 更远摄")
    print("变焦数值越小视野越广；改视野后请重新调焦并重标 ROI；r 回读   q 退出")

    focusStep = 1   #(FOCUS_POSITION_MAX - FOCUS_POSITION_MIN) / 40.0
    fineStep = focusStep / 5.0
    zoomStep = abs(args.zoom_step) if args.zoom_step else 1.0
    focusManual = True
    focusOk = bool(probe["focus"]["supported"])
    zoomOk = bool(probe["zoom"]["supported"])
    capText = (
        f"能力: 对焦={'支持' if focusOk else '不支持'}"
        f"  变焦={'支持' if zoomOk else '不支持'}"
    )
    capFallback = f"cap: focus={'yes' if focusOk else 'no'}  zoom={'yes' if zoomOk else 'no'}"
    font = _loadChineseFont(24)
    if font is None:
        print("未找到中文字体，画面提示将以英文显示")
    frameCount = 0
    perfStart = time.perf_counter()
    sliceTotalMs = 0.0
    colorTotalMs = 0.0

    try:
        while True:
            frame = None
            with contextlib.suppress(Exception):
                frame = _decodeFrame(device.readFrame())
            if frame is None:
                time.sleep(0.03)
                continue
            focusText = (
                f"focus={device.getFocusPosition():.2f}"
                f"  zoom={device.getZoomPosition():.2f}"
                f"  auto={not focusManual}"
            )
            frame = _putText(frame, focusText, focusText, (10, 30), (0, 255, 0), font)
            frame = _putText(frame, capText, capFallback, (10, 60), (0, 255, 255), font)
            hintText = "w: 最广角  t: 最长焦  , 更广角  . 更远摄  c: 打印颜色和耗时"
            hintFallback = "w:wide t:tele ,/. zoom c:print color+cost"
            frame = _putText(frame, hintText, hintFallback, (10, 90), (0, 200, 255), font)
            colorStats = _boxColorStats(frame, colorBox)
            if colorStats is not None:
                sliceTotalMs += float(colorStats["sliceMs"])
                colorTotalMs += float(colorStats["colorMs"])
            frame = _drawColorBox(frame, colorBox, colorStats, font)
            frameCount += 1
            if colorStats is not None and frameCount % COLOR_LOG_EVERY_FRAMES == 0:
                elapsedSec = time.perf_counter() - perfStart
                loopFps = frameCount / elapsedSec if elapsedSec > 0.0 else 0.0
                averageStats = {
                    "sliceMs": sliceTotalMs / frameCount,
                    "colorMs": colorTotalMs / frameCount,
                }
                print(_formatColorLine(colorBox, colorStats))
                print(_formatTimingLine(averageStats, loopFps))
                frameCount = 0
                sliceTotalMs = 0.0
                colorTotalMs = 0.0
                perfStart = time.perf_counter()
            cv2.imshow("focus/zoom test", frame)
            rawKey = cv2.waitKey(30)
            key = rawKey & 0xFF
            if key in (ord("q"), 27):
                break
            currentFocus = device.getFocusPosition()
            currentZoom = device.getZoomPosition()
            direction = _arrowDirection(rawKey)
            ## 左右粗调、上下微调：统一走带边界钳制与失败兜底的焦点迁移
            focusDelta = 0.0
            if direction == "left" or key == ord("["):  # 左 / [ ：粗调减小
                focusDelta = -focusStep
            elif direction == "right" or key == ord("]"):  # 右 / ] ：粗调增大
                focusDelta = focusStep
            elif direction == "up":  # 上 ：微调增大
                focusDelta = fineStep
            elif direction == "down":  # 下 ：微调减小
                focusDelta = -fineStep
            if focusDelta != 0.0:
                focusManual = True
                target = min(max(currentFocus + focusDelta, FOCUS_POSITION_MIN), FOCUS_POSITION_MAX)
                try:
                    device.setFocusPosition(target)
                except Exception as error:  # noqa: BLE001
                    print(f"对焦迁移失败，可能已到硬件边界: {error}")
            elif key == ord("a"):  # a ：自动对焦
                focusManual = False
                with contextlib.suppress(Exception):
                    device.setAutoFocus(True)
            elif key == ord("m"):  # m ：回到手动对焦
                focusManual = True
                with contextlib.suppress(Exception):
                    device.setAutoFocus(False)
            elif key == ord("w"):  # w ：一键最广角
                _applyZoom(device, zoomOk, ZOOM_POSITION_MIN, "一键最广角")
            elif key == ord("t"):  # t ：一键最长焦
                _applyZoom(device, zoomOk, ZOOM_POSITION_MAX, "一键最长焦")
            elif key == ord(","):  # , ：减小变焦，画面更广
                if not zoomOk:
                    print("能力探测认为本机不支持变焦；如确认支持请检查设备占用与驱动")
                else:
                    _applyZoom(device, zoomOk, currentZoom - zoomStep, "变焦减小")
            elif key == ord("."):  # . ：增大变焦，拍得更远
                if not zoomOk:
                    print("能力探测认为本机不支持变焦；如确认支持请检查设备占用与驱动")
                else:
                    _applyZoom(device, zoomOk, currentZoom + zoomStep, "变焦增大")
            elif key == ord("r"):  # r ：回读显示
                print(f"对焦位置={currentFocus:.2f}  变焦位置={currentZoom:.2f}")
            elif key == ord("c"):  # c ：立刻打印一次框内颜色和本次切图/识别耗时
                if colorStats is None:
                    print(f"颜色框 {colorBox} 超出当前画面，请改 COLOR_BOX 或 --color-box")
                else:
                    print(_formatColorLine(colorBox, colorStats))
                    print(_formatTimingLine(colorStats, isCurrent=True))
    finally:
        device.close()
        cv2.destroyAllWindows()


if __name__ == "__main__":
    main()
