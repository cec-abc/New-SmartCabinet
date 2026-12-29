"""USB 摄像头设备与工厂：按地址形态选后端，对焦与变焦指令收敛在设备层。"""
from __future__ import annotations

import sys
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from threading import Event, Lock, RLock
from time import monotonic
from typing import Any

from edge.exceptions import EdgeError, ErrorCode
from edge.interfaces.i_camera import CameraStatus, FrameImage, ICameraDevice
from edge.interfaces.i_camera_focus import ICameraFocus
from edge.interfaces.i_logger import ILogger
from edge.modules.usb.dshow_timeshare_backend import (
    DEFAULT_TIMESHARE_HEIGHT,
    DEFAULT_TIMESHARE_WIDTH,
    WINDOWS_DSHOW_TIMESHARE,
    DshowTimeshareCapture,
)
from edge.modules.usb.v4l2_timeshare_backend import (
    LINUX_V4L2_TIMESHARE,
    V4l2TimeshareCapture,
)

## @file edge/modules/usb/usb_camera_device.py
## @brief USB 摄像头设备与工厂：按地址形态选后端，对焦指令收敛在设备层
## @author 袁燕

## @brief Windows 后端标识：索引 + CAP_DSHOW
BACKEND_DSHOW = "CAP_DSHOW"
## @brief Linux 后端标识：固定路径 + CAP_V4L2（麒麟 / RK3588 真实后端）
BACKEND_V4L2 = "CAP_V4L2"
## @brief Windows 摄像头索引个数上限（用于地址形态判定）
INDEX_CHARS = frozenset("0123456789")
## @brief 设备绝对焦点位置下限
FOCUS_POSITION_MIN: float = 0.0
## @brief 设备绝对焦点位置上限，以现场实测为准
FOCUS_POSITION_MAX: float = 125.0
## @brief 设备绝对变焦位置下限
ZOOM_POSITION_MIN: float = 0.0
## @brief 设备绝对变焦位置上限，以现场实测为准
ZOOM_POSITION_MAX: float = 1020.0
## @brief 日志模块名
MODULE_NAME: str = "UsbCameraDevice"
## @brief 秒转毫秒系数
MILLISECONDS_PER_SECOND: int = 1000
## @brief 图像处理库静默日志级别：0 表示不输出原生日志
IMAGE_LIBRARY_LOG_LEVEL_SILENT: int = 0
## @brief 打开相机动作的串行锁：保证临时压日志期间不被并发打开穿插
CAMERA_OPEN_LOCK: Lock = Lock()
## @brief 帧来源：真实相机，open 时建采集句柄，readFrame 真取帧并编码
FRAME_SOURCE_CAMERA: str = "camera"
## @brief 真实抓帧的 JPEG 编码后缀
JPEG_EXTENSION: str = ".jpg"
## @brief 真实取图重试次数：设备刚起流时首帧可能未就绪
REAL_CAPTURE_ATTEMPTS: int = 3
## @brief 真实取图两次尝试之间的等待秒数
REAL_CAPTURE_RETRY_SEC: float = 0.05
## @brief 真实抓帧重试共用的等待对象；只做短超时等待，不置位，也不参与线程停机
RETRY_WAIT_EVENT: Event = Event()
## @brief 连续成功取帧达到该次数才把通信状态恢复为正常；现场要求插回后立即可用，取一帧即恢复
COMM_RECOVERY_FRAMES: int = 1

## @brief 帧读取回调，真实采集后端由上层注入，本模块不引入硬件依赖
FrameReader = Callable[[], "FrameImage | None"]
## @brief 对焦属性写入回调，参数为（属性号, 属性值）
FocusPropertySetter = Callable[[int, float], None]
## @brief 可达性探测回调；返回 True 表示设备真的能打开并发图
ReachabilityProbe = Callable[[], bool]
## @brief 设备地址重解析回调；返回本次打开应使用的实际地址
AddressResolver = Callable[[], str]


## @brief 打开图像处理库采集句柄；后端常量缺失时退回默认后端
#  @param imageLibrary 图像处理库模块
#  @param target 设备地址：Windows为数字索引，Linux为/dev/video节点
#  @param backendName 后端常量名：CAP_DSHOW 或 CAP_V4L2
#  @return 采集句柄
def openImageCapture(imageLibrary: Any, target: Any, backendName: str) -> Any:
    backend = getattr(imageLibrary, backendName, None)
    if backend is None:
        ## 麒麟系统自带OpenCV可能未暴露后端常量，默认后端通常仍可选择V4L2
        return imageLibrary.VideoCapture(target)
    return imageLibrary.VideoCapture(target, backend)


## @brief 把 OpenCV FOURCC 整数还原成四个字符
#  @param fourccValue OpenCV CAP_PROP_FOURCC 回值
#  @return 可读四字符；无法还原返回十六进制
def fourccText(fourccValue: object) -> str:
    try:
        value = int(fourccValue)
    except (TypeError, ValueError):
        return str(fourccValue)
    chars = tuple((value >> shift) & 0xFF for shift in (0, 8, 16, 24))
    if all(32 <= char <= 126 for char in chars):
        return "".join(chr(char) for char in chars)
    return f"0x{value:08X}"


## @brief 载入图像处理库的日志级别接口；缺库或缺接口时返回 None
#  @return 日志接口模块；不可用时返回 None
def _loadImageLibraryLogging() -> Any | None:
    try:
        ## 图像处理库是可选依赖，只能在函数体内导入
        from cv2.utils import logging  # type: ignore
        return logging
    except (ImportError, AttributeError):
        ## 没装图像处理库或该版本没有日志接口时不压日志，缺库问题由调用方按业务异常上报
        return None


## @brief 打开相机的动作期间压掉图像处理库的原生日志
#  @return 上下文管理器；进入期间图像处理库不输出原生日志，退出后恢复原日志级别
#  @note 只覆盖“打开相机”这一小段，识别推理阶段的图像处理库日志照常可见；
#        取级别、设级别、恢复级别都在同一把锁内，不会与别的打开动作穿插
@contextmanager
def quietImageLibraryLog() -> Iterator[None]:
    imageLogging = _loadImageLibraryLogging()
    if imageLogging is None:
        yield
        return
    with CAMERA_OPEN_LOCK:
        previousLevel: int = imageLogging.getLogLevel()
        try:
            imageLogging.setLogLevel(IMAGE_LIBRARY_LOG_LEVEL_SILENT)
            yield
        finally:
            ## 恢复动作自己报错时不能盖掉打开相机的真实异常；日志级别只影响原生日志
            ## 是否输出，不影响图像采集结果，所以这里只吞掉恢复自身的异常
            try:
                imageLogging.setLogLevel(previousLevel)
            except Exception:
                pass


## @brief 将设备标记为通信失败；设备未提供该能力时跳过
#  @param device 摄像头设备或测试桩
#  @return 无
#  @note 单路标记失败不能挡住其它路，异常在此处收敛
def markCameraCommFailed(device: object) -> None:
    marker = getattr(device, "markCommFailed", None)
    if not callable(marker):
        return
    try:
        marker()
    except Exception:
        return


## @brief 摄像头设备实现；帧来源、关闭动作与对焦、变焦写入全部构造注入
##
## 方法分组导览（新人按需查）：
## 1. 打开与寻址 —— open/openDeviceCapture：Windows 数字索引走 DSHOW，
##    Linux /dev/videoN 走 V4L2；分时开启时注入虚拟句柄(_createTimeshareCapture)，
##    真实句柄不常驻；_resolveDeviceAddress 支持热插拔后按稳定身份重寻地址
## 2. 取帧 —— readFrame/grabDeviceFrame：抓一帧编码成 JPEG 字节，
##    失败走 _handleCaptureFailure（分时托管不置离线，常规句柄失效重开）
## 3. 健康与状态 —— probeIdentityPresence/probeOpenHandle/markCommFailed/markCommSuccess：
##    身份消失立即离线，连续成功才恢复，避免单帧抖动误判
## 4. 对焦变焦 —— setFocusPosition/setZoomPosition 系列：UVC 绝对属性写入，
##    属性号缺失时降级相对属性
class CameraDevice(ICameraDevice, ICameraFocus):
    ## @brief 构造设备
    #  @param deviceAddr 设备地址：Windows 写索引、Linux 写 /dev/... 固定路径
    #  @param backend 后端标识
    #  @param frameReader 帧读取回调（测试桩用）
    #  @param logger 可选日志器
    #  @param focusPropertySetter 对焦属性写入回调，持有真实采集句柄的上层注入
    #  @param reachabilityProbe 可达性探测回调，为空表示不探测，设备可达性无法确认
    #  @param addressResolver 地址重解析回调；热插拔后按稳定身份重新找当前设备地址
    #  @param frameSource 帧来源，固定 camera
    #  @param frameWidth 请求的采集宽度；0 表示用驱动默认档
    #  @param frameHeight 请求的采集高度；0 表示用驱动默认档
    #  @param frameFourcc 请求的采集编码四字符；空串表示用驱动默认档
    #  @param timeshareIndexes 分时轮转的在线索引列表(双平台)；空表示走常规cv2
    #  @return 无
    def __init__(self, deviceAddr: str, backend: str, frameReader: FrameReader | None,
                 logger: ILogger | None = None,
                 focusPropertySetter: FocusPropertySetter | None = None,
                 reachabilityProbe: ReachabilityProbe | None = None,
                 addressResolver: AddressResolver | None = None,
                 frameSource: str = FRAME_SOURCE_CAMERA,
                 frameWidth: int = 0,
                 frameHeight: int = 0,
                 frameFourcc: str = "",
                 timeshareIndexes: list[int] | None = None) -> None:
        ## @brief 设备地址
        self._deviceAddr: str = deviceAddr
        ## @brief 后端标识
        self._backend: str = backend
        ## @brief 帧读取回调
        self._frameReader: FrameReader | None = frameReader
        ## @brief 可选日志器
        self._logger: ILogger | None = logger
        ## @brief 对焦属性写入回调
        self._focusPropertySetter: FocusPropertySetter | None = focusPropertySetter
        ## @brief 可达性探测回调
        self._reachabilityProbe: ReachabilityProbe | None = reachabilityProbe
        ## @brief 地址重解析回调；热插拔后用于重新定位同一稳定身份的设备
        self._addressResolver: AddressResolver | None = addressResolver
        ## @brief 帧来源
        self._frameSource: str = frameSource
        ## @brief 请求的采集宽度；0 表示不设置、用相机驱动默认档
        self._frameWidth: int = frameWidth
        ## @brief 请求的采集高度；0 表示不设置、用相机驱动默认档
        self._frameHeight: int = frameHeight
        ## @brief 请求的视频编码四字符（MJPG/YUY2）；空串表示不设置、用驱动默认档
        self._frameFourcc: str = frameFourcc
        ## @brief 分时轮转的在线索引列表；Windows=DSHOW索引，Linux=/dev/videoN的N；
        #         非空且平台对应（Windows或Linux）时启用分时代理
        self._timeshareIndexes: list[int] = (
            list(timeshareIndexes)
            if (WINDOWS_DSHOW_TIMESHARE or LINUX_V4L2_TIMESHARE) and timeshareIndexes
            else []
        )
        ## @brief 真实采集句柄
        self._capture: Any | None = None
        ## @brief 是否已打开
        self._opened: bool = False
        ## @brief 是否成功打开过，关闭后仍保留，供状态快照判断离线与否
        self._everOpened: bool = False
        ## @brief 通信是否正常，取图失败后置否
        self._commOk: bool = True
        ## @brief 连续成功取帧计数，达到阈值才恢复通信正常
        self._commRecoveryCount: int = 0
        ## @brief 是否成功取到过图像
        self._everCaptured: bool = False
        ## @brief 当前设备绝对焦点位置
        self._focusPosition: float = FOCUS_POSITION_MIN
        ## @brief 当前设备绝对变焦位置
        self._zoomPosition: float = ZOOM_POSITION_MIN
        ## @brief 是否已成功下发过对焦指令，供状态快照判断对焦是否生效
        self._focusApplied: bool = False
        ## @brief 设备IO状态锁；保护句柄、打开标志和通信状态，避免采集与巡检抢同一句柄
        self._ioLock: RLock = RLock()

    ## @brief 打开设备；真实帧源时建立采集句柄，探测到设备不可达时按采集失败阻断
    #  @return 无
    #  @raises EdgeError 设备不可达或未装图像处理库时抛出，code=CAPTURE
    def open(self) -> None:
        startedAt = monotonic()
        with self._ioLock:
            if self._opened and (
                self._frameReader is not None or self._capture is not None
            ):
                return
            resolvedAddr = self._resolveDeviceAddress()
            self.confirmReachable()
            ## 已有句柄先释放，避免拔插后旧句柄挡住新设备
            self.releaseDeviceCapture()
            ## 注入帧读取器（测试桩）时不碰真实采集句柄；生产 frameReader 为 None 才真开
            if self._frameReader is None:
                self.openDeviceCapture(resolvedAddr)
            self._opened = True
            self._everOpened = True
        if self._logger is not None:
            elapsedMs = (monotonic() - startedAt) * MILLISECONDS_PER_SECOND
            self._logger.info(
                MODULE_NAME,
                f"摄像头 {self._deviceAddr} 打开耗时={elapsedMs:.2f}ms",
            )

    ## @brief 解析本次打开使用的实际地址；无回调时沿用构造地址
    #  @return 当前设备地址
    def _resolveDeviceAddress(self) -> str:
        resolver = self._addressResolver
        if resolver is None:
            return self._deviceAddr
        resolved = str(resolver() or "").strip()
        if not resolved:
            raise EdgeError(
                ErrorCode.CAPTURE, f"稳定身份对应的设备当前不存在: {self._deviceAddr}",
            )
        return resolved

    ## @brief 探测设备是否真的可达；探测不到就按不可达处理
    #  @return 无
    #  @raises EdgeError 设备不可达时抛出，code=CAPTURE
    def confirmReachable(self) -> None:
        probe = self._reachabilityProbe
        if probe is None:
            ## 没配探测回调时无法确认可达性，按原骨架行为放行
            return
        if not probe():
            raise EdgeError(
                ErrorCode.CAPTURE, f"相机打开失败: {self._deviceAddr}",
            )

    ## @brief 建立真实采集句柄；Linux 走固定路径 + CAP_V4L2，Windows 走数字索引 + CAP_DSHOW
    #  @return 无
    #  @raises EdgeError 未装图像处理库、地址非法或打开失败时抛出，code=CAPTURE
    def openDeviceCapture(self, deviceAddr: str | None = None) -> None:
        imageLibrary = self._loadImageLibrary()
        targetAddr = deviceAddr if deviceAddr is not None else self._deviceAddr
        ## 分时轮转：Windows=常驻graph串行Run/Stop；Linux/RK3588=按轮开合V4L2。
        #  分辨率由常驻服务启动参数统一设定；Linux 不常驻句柄，定焦临时句柄可共存
        if self._timeshareIndexes:
            self.releaseDeviceCapture()
            self._capture = self._createTimeshareCapture(targetAddr)
            return
        if self._backend == BACKEND_V4L2:
            ## 麒麟 / RK3588：设备地址形如 /dev/video0，按节点 + V4L2 后端打开
            with quietImageLibraryLog():
                capture = openImageCapture(imageLibrary, targetAddr, "CAP_V4L2")
            if not capture.isOpened():
                capture.release()
                raise EdgeError(ErrorCode.CAPTURE, f"摄像头打开失败: {targetAddr}")
            self._applyFrameSize(capture, imageLibrary)
            self.releaseDeviceCapture()
            self._capture = capture
            return
        try:
            index = int(targetAddr)
        except ValueError as error:
            raise EdgeError(
                ErrorCode.CAPTURE, f"真实采集需要数字索引: {targetAddr}",
            ) from error
        ## 打开相机这一小段压掉图像处理库的原生日志，没接相机时也不刷屏
        with quietImageLibraryLog():
            capture = openImageCapture(imageLibrary, index, "CAP_DSHOW")
        if not capture.isOpened():
            capture.release()
            raise EdgeError(ErrorCode.CAPTURE, f"摄像头打开失败: {targetAddr}")
        self._applyFrameSize(capture, imageLibrary)
        self.releaseDeviceCapture()
        self._capture = capture

    ## @brief 从设备地址解析分时索引；Linux 形如 /dev/videoN，Windows 为纯数字
    #  @param targetAddr 当前设备地址
    #  @return 分时索引（/dev/videoN 的 N 或数字地址本身）
    #  @raises EdgeError 地址形态不支持分时索引时抛出，code=CAPTURE
    def _resolveTimeshareIndex(self, targetAddr: str) -> int:
        text = targetAddr.strip()
        if text.startswith("/dev/video"):
            suffix = text[len("/dev/video"):]
            if suffix.isdigit():
                return int(suffix)
        try:
            return int(text)
        except ValueError as error:
            raise EdgeError(
                ErrorCode.CAPTURE,
                f"分时采集需要数字索引或/dev/videoN地址: {targetAddr}",
            ) from error

    ## @brief 按平台创建分时虚拟采集句柄；分辨率由常驻服务启动参数统一设定
    #  @param targetAddr 当前设备地址
    #  @return 分时虚拟采集句柄（Windows=DshowTimeshareCapture，Linux=V4l2TimeshareCapture）
    def _createTimeshareCapture(self, targetAddr: str) -> Any:
        index = self._resolveTimeshareIndex(targetAddr)
        width = self._frameWidth or DEFAULT_TIMESHARE_WIDTH
        height = self._frameHeight or DEFAULT_TIMESHARE_HEIGHT
        if WINDOWS_DSHOW_TIMESHARE:
            return DshowTimeshareCapture(index, self._timeshareIndexes, width, height)
        return V4l2TimeshareCapture(index, self._timeshareIndexes, width, height)

    ## @brief 按构造注入的分辨率与编码设置采集档位；0/空串表示不设置、保持驱动默认档
    #  @param capture 已打开的真实采集句柄
    #  @param imageLibrary 图像处理库模块（提供 CAP_PROP 常量）
    #  @return 无
    #  @note 顺序铁律：先设分辨率再设 FOURCC——实测反过来设 FOURCC 会被分辨率重置，
    #        导致请求 MJPG 仍是 YUY2（720p 8fps vs MJPG 23fps）。
    #        设置值只是"请求"，驱动会取最接近的原生档位（如请求 2560x1440 实得 2592x1944）；
    #        改分辨率后拼接全景与 ROI 坐标基准随之变化，必须整表重标 ROI 对照表
    def _applyFrameSize(self, capture: Any, imageLibrary: Any) -> None:
        if self._frameWidth > 0:
            capture.set(imageLibrary.CAP_PROP_FRAME_WIDTH, self._frameWidth)
        if self._frameHeight > 0:
            capture.set(imageLibrary.CAP_PROP_FRAME_HEIGHT, self._frameHeight)
        if self._frameFourcc:
            capture.set(
                imageLibrary.CAP_PROP_FOURCC,
                imageLibrary.VideoWriter_fourcc(*self._frameFourcc),
            )
        if self._logger is None:
            return
        actualWidth = int(capture.get(imageLibrary.CAP_PROP_FRAME_WIDTH))
        actualHeight = int(capture.get(imageLibrary.CAP_PROP_FRAME_HEIGHT))
        actualFourcc = fourccText(capture.get(imageLibrary.CAP_PROP_FOURCC))
        self._logger.info(
            MODULE_NAME,
            f"摄像头 {self._deviceAddr} 采集档位: "
            f"请求={self._frameWidth}x{self._frameHeight}/{self._frameFourcc or '默认'} "
            f"实际={actualWidth}x{actualHeight}/{actualFourcc}",
        )

    ## @brief 读取一帧；固定抓真实相机帧并编码为 JPEG
    #  @return JPEG 图像字节
    #  @raises EdgeError 设备未打开或抓帧失败时抛出，code=CAPTURE
    def readFrame(self) -> FrameImage | None:
        with self._ioLock:
            if not self._opened:
                raise EdgeError(ErrorCode.CAPTURE, f"摄像头未打开: {self._deviceAddr}")
            if self._frameReader is not None:
                return self._frameReader()
            return self.grabDeviceFrame()

    ## @brief 真实抓一帧并编码成 JPEG 字节；抓不到就明确报错，不静默返回空
    #  @return JPEG 图像字节
    #  @raises EdgeError 句柄未就绪、抓帧失败或编码失败时抛出，code=CAPTURE
    #  @note 分时句柄提供 readJpeg 直传通道：server 产出的已是 JPEG，
    #        直接透传省去"解码成BGR再重编码"约40ms/路的无效往返
    def grabDeviceFrame(self) -> FrameImage:
        imageLibrary = self._loadImageLibrary()
        capture = self._capture
        if capture is None:
            raise EdgeError(ErrorCode.CAPTURE, f"采集句柄未就绪: {self._deviceAddr}")
        readJpeg = getattr(capture, "readJpeg", None)
        if readJpeg is not None:
            try:
                for _attempt in range(REAL_CAPTURE_ATTEMPTS):
                    grabbed, data = readJpeg()
                    if grabbed and data:
                        self._everCaptured = True
                        self.markCommSuccess()
                        return bytes(data)
                    RETRY_WAIT_EVENT.wait(REAL_CAPTURE_RETRY_SEC)
            except EdgeError:
                raise
            except Exception as error:
                self._handleCaptureFailure()
                raise EdgeError(
                    ErrorCode.CAPTURE, f"取图失败: {self._deviceAddr}: {error}",
                ) from error
            self._handleCaptureFailure()
            raise EdgeError(ErrorCode.CAPTURE, f"取图失败: {self._deviceAddr}")
        frame: Any | None = None
        try:
            for _attempt in range(REAL_CAPTURE_ATTEMPTS):
                grabbed, raw = capture.read()
                if grabbed and raw is not None:
                    frame = raw
                    break
                ## 首帧可能因设备刚起流而失败，短等一下再试；复用等待对象，不每帧新建
                RETRY_WAIT_EVENT.wait(REAL_CAPTURE_RETRY_SEC)
            if frame is None:
                self._handleCaptureFailure()
                raise EdgeError(ErrorCode.CAPTURE, f"取图失败: {self._deviceAddr}")
            encodedOk, encoded = imageLibrary.imencode(JPEG_EXTENSION, frame)
        except EdgeError:
            raise
        except Exception as error:
            ## 图像库异常都按通信失败处理并转业务异常；cv2.error 拔线典型异常在此兜底
            self._handleCaptureFailure()
            raise EdgeError(
                ErrorCode.CAPTURE, f"取图失败: {self._deviceAddr}: {error}",
            ) from error
        if not encodedOk:
            self._handleCaptureFailure()
            raise EdgeError(ErrorCode.CAPTURE, f"帧编码失败: {self._deviceAddr}")
        self._everCaptured = True
        self.markCommSuccess()
        return bytes(encoded.tobytes())

    ## @brief 检查稳定身份是否仍在线；身份消失立即离线并释放句柄
    #  @return True表示身份仍存在；False表示已拔线或身份不可达
    def probeIdentityPresence(self) -> bool:
        resolver = self._addressResolver
        if resolver is None:
            return True
        try:
            resolved = str(resolver() or "").strip()
        except Exception:
            self._markCommFailedAndInvalidate()
            return False
        if not resolved:
            self._markCommFailedAndInvalidate()
            return False
        with self._ioLock:
            self._deviceAddr = resolved
        return True

    ## @brief 取帧失败处理：分时托管路由常驻服务保活，单点失败不置离线、不释放虚拟句柄，
    #         让下一轮请求重试（server 内部会重建 graph）；常规句柄仍走失效重开
    #  @return 无
    def _handleCaptureFailure(self) -> None:
        if self._timeshareIndexes:
            return
        self._markCommFailedAndInvalidate()

    ## @brief 标记通信失败并释放失效句柄，让采集线程下一轮能立即重开
    #  @return 无
    def _markCommFailedAndInvalidate(self) -> None:
        with self._ioLock:
            self._commOk = False
            self._commRecoveryCount = 0
            self._opened = False
            self.releaseDeviceCapture()

    ## @brief 采集中健康探测：读一帧确认设备仍在线，不另开句柄
    #  @return True 表示设备可取帧；False 表示已拔线或失效
    #  @note isOpened() 在拔线后可能仍为真，所以必须实际读帧；设备IO锁保证与采集取帧串行
    def probeOpenHandle(self) -> bool:
        with self._ioLock:
            if not self._opened or self._capture is None:
                self._commOk = False
                self._commRecoveryCount = 0
                self._opened = False
                return False
            if self._frameReader is not None:
                return True
            try:
                grabbed, raw = self._capture.read()
            except Exception:
                grabbed, raw = False, None
            if grabbed and raw is not None:
                self._everCaptured = True
                self.markCommSuccess()
                return True
            self._commOk = False
            self._commRecoveryCount = 0
            self._opened = False
            self.releaseDeviceCapture()
            return False

    ## @brief 释放真实采集句柄，重复调用安全
    #  @return 无
    def releaseDeviceCapture(self) -> None:
        with self._ioLock:
            if self._capture is not None:
                self._capture.release()
                self._capture = None

    ## @brief 关闭设备；真实帧源同时释放采集句柄
    #  @return 无
    def close(self) -> None:
        with self._ioLock:
            self.releaseDeviceCapture()
            self._opened = False

    ## @brief 本路是否由分时服务托管(双平台)；托管路由常驻服务自行保活，巡检不抢句柄
    #  @return True 表示分时托管
    def isTimeshareManaged(self) -> bool:
        return bool(self._timeshareIndexes)

    ## @brief 标记本路通信失败：状态立即转离线，连续成功计数清零
    #  @return 无
    def markCommFailed(self) -> None:
        with self._ioLock:
            self._commOk = False
            self._commRecoveryCount = 0

    ## @brief 记录一次成功取帧：连续达标后才恢复通信正常，避免单帧抖动误判恢复
    #  @return 无
    def markCommSuccess(self) -> None:
        with self._ioLock:
            if self._commRecoveryCount < COMM_RECOVERY_FRAMES:
                self._commRecoveryCount += 1
            if self._commRecoveryCount >= COMM_RECOVERY_FRAMES:
                self._commOk = True

    ## @brief 返回状态快照
    #  @return 状态字典
    def getStatus(self) -> CameraStatus:
        with self._ioLock:
            status: CameraStatus = {
                "deviceAddr": self._deviceAddr,
                "backend": self._backend,
                "frameSource": self._frameSource,
                "opened": self._opened,
                "everOpened": self._everOpened,
                "commOk": self._commOk,
                "everCaptured": self._everCaptured,
                "focusPosition": self._focusPosition,
                "focusApplied": self._focusApplied,
            }
            return status

    ## @brief 开关自动对焦；Windows 侧走图像处理库的自动对焦属性
    #  @param enabled True 开自动对焦，False 关自动对焦
    #  @return 无
    #  @raises EdgeError 未装图像处理库或指令下发失败时抛出，code=CAPTURE
    def setAutoFocus(self, enabled: bool) -> None:
        with self._ioLock:
            if not self._opened:
                ## 设备还没打开，对焦指令下不去，这里只记一条说明并跳过，不另开采集句柄
                self._logDeviceInfo(f"设备未打开，无法下发对焦: {self._deviceAddr}")
                return
            imageLibrary = self._loadImageLibrary()
            self._setCameraControlProperty(
                imageLibrary.CAP_PROP_AUTOFOCUS,
                1.0 if enabled else 0.0,
                "自动对焦",
            )
            self._focusApplied = True

    ## @brief 设置设备绝对焦点位置；Windows 侧走图像处理库的绝对焦点属性
    #  @param position 设备绝对焦点值，范围由 FOCUS_POSITION_MIN/MAX 约束（0~125，实测为准）
    #  @return 无
    #  @raises EdgeError 位置越界、未装图像处理库或指令下发失败时抛出，code=CONFIG / CAPTURE
    def setFocusPosition(self, position: float) -> None:
        if position < FOCUS_POSITION_MIN or position > FOCUS_POSITION_MAX:
            raise EdgeError(ErrorCode.CONFIG, f"焦点位置越界: {position}")
        with self._ioLock:
            if not self._opened:
                ## 设备还没打开，对焦指令下不去，这里只记一条说明并跳过，不另开采集句柄
                self._logDeviceInfo(f"设备未打开，无法下发对焦: {self._deviceAddr}")
                return
            imageLibrary = self._loadImageLibrary()
            self._setCameraControlProperty(
                self._focusPositionPropertyId(imageLibrary),
                position,
                "对焦",
            )
            self._focusPosition = min(max(position, FOCUS_POSITION_MIN), FOCUS_POSITION_MAX)
            self._focusApplied = True

    ## @brief 读取当前设备绝对焦点位置
    #  @return 设备绝对焦点值
    def getFocusPosition(self) -> float:
        return min(max(self._focusPosition, FOCUS_POSITION_MIN), FOCUS_POSITION_MAX)

    ## @brief 设置设备绝对变焦位置；改变视野范围，多数定焦 USB 摄像头硬件不支持
    #  @param position 设备绝对变焦值，合法范围由 ZOOM_POSITION_MIN/MAX 约束（0~1020，以实测为准）
    #  @return 无
    #  @raises EdgeError 位置越界、未装图像处理库或指令下发失败时抛出，code=CONFIG / CAPTURE
    def setZoomPosition(self, position: float) -> None:
        if position < ZOOM_POSITION_MIN or position > ZOOM_POSITION_MAX:
            raise EdgeError(ErrorCode.CONFIG, f"变焦位置越界: {position}")
        with self._ioLock:
            if not self._opened:
                ## 设备还没打开，变焦指令下不去，这里只记一条说明并跳过，不另开采集句柄
                self._logDeviceInfo(f"设备未打开，无法下发变焦: {self._deviceAddr}")
                return
            imageLibrary = self._loadImageLibrary()
            self._setCameraControlProperty(
                self._zoomPositionPropertyId(imageLibrary), position, "变焦",
            )
            self._zoomPosition = min(max(position, ZOOM_POSITION_MIN), ZOOM_POSITION_MAX)

    ## @brief 读取当前设备绝对变焦位置
    #  @return 变焦位置
    def getZoomPosition(self) -> float:
        return min(max(self._zoomPosition, ZOOM_POSITION_MIN), ZOOM_POSITION_MAX)

    ## @brief 取变焦位置属性号；该版本图像处理库缺变焦属性时明确报错，由调用方先探测能力
    #  @param imageLibrary 图像处理库模块
    #  @return 属性号
    #  @raises EdgeError 图像处理库没有变焦属性时抛出，code=CAPTURE
    def _zoomPositionPropertyId(self, imageLibrary: Any) -> int:
        zoomId = getattr(imageLibrary, "CAP_PROP_ZOOM", None)
        if zoomId is not None:
            return int(zoomId)
        raise EdgeError(ErrorCode.CAPTURE, "该图像处理库不支持变焦属性 CAP_PROP_ZOOM")

    ## @brief 载入图像处理库；未安装时按可选依赖缺失抛业务异常
    #  @return 图像处理库模块
    #  @raises EdgeError 未安装图像处理库时抛出，code=CAPTURE
    def _loadImageLibrary(self) -> Any:
        try:
            ## 图像处理库是可选依赖，只能在函数体内导入
            import cv2  # type: ignore
        except ImportError as error:
            raise EdgeError(ErrorCode.CAPTURE, "未安装图像处理库 opencv-python") from error
        return cv2

    ## @brief 取焦点位置属性号；优先绝对焦点属性，版本缺该属性时退回相对焦点属性
    #  @param imageLibrary 图像处理库模块
    #  @return 属性号
    def _focusPositionPropertyId(self, imageLibrary: Any) -> int:
        absoluteId = getattr(imageLibrary, "CAP_PROP_FOCUS_ABSOLUTE", None)
        if absoluteId is not None:
            return int(absoluteId)
        return int(imageLibrary.CAP_PROP_FOCUS)

    ## @brief 写入控制属性（对焦 / 变焦通用）；优先用注入能力，缺失时临时开采集句柄下发
    #  @param propertyId 属性号
    #  @param value 属性值
    #  @param controlName 控制名标签：仅用于报错文案，说明正在下发的是哪一种控制
    #  @return 无
    #  @raises EdgeError 索引非法、设备打不开或指令下发失败时抛出，code=CONFIG / CAPTURE
    def _setCameraControlProperty(self, propertyId: int, value: float, controlName: str) -> None:
        if self._focusPropertySetter is not None:
            ## 上层持有真实采集句柄时由上层写属性，设备层不再另开句柄
            self._focusPropertySetter(propertyId, value)
            return
        if self._capture is not None and not getattr(self._capture, "isTimeshare", False):
            ## 已经握着真实采集句柄，直接写它，避免对同一路相机再开一个句柄；
            #  分时虚拟句柄没有 set()，留给下方临时cv2句柄下发（已实测与常驻graph共存）
            if not bool(self._capture.set(propertyId, value)):
                raise EdgeError(ErrorCode.CAPTURE, f"{controlName}指令下发失败: {self._deviceAddr}")
            return
        imageLibrary = self._loadImageLibrary()
        applied: bool = False
        ## 设备已经打开才走到这里，这时临时开一个采集句柄下发控制；
        ## 打开动作压掉原生日志，现场没接相机时也不刷屏
        with quietImageLibraryLog():
            if self._backend == BACKEND_V4L2:
                capture = openImageCapture(
                    imageLibrary, self._deviceAddr, "CAP_V4L2",
                )
            else:
                try:
                    index = int(self._deviceAddr)
                except ValueError as error:
                    raise EdgeError(
                        ErrorCode.CONFIG, f"摄像头索引非法: {self._deviceAddr}",
                    ) from error
                capture = openImageCapture(imageLibrary, index, "CAP_DSHOW")
            try:
                if not capture.isOpened():
                    raise EdgeError(ErrorCode.CAPTURE, f"摄像头打开失败: {self._deviceAddr}")
                applied = bool(capture.set(propertyId, value))
            finally:
                capture.release()
        if not applied:
            raise EdgeError(ErrorCode.CAPTURE, f"{controlName}指令下发失败: {self._deviceAddr}")

    ## @brief 记一条设备级说明日志
    #  @param message 日志内容
    #  @return 无
    def _logDeviceInfo(self, message: str) -> None:
        if self._logger is None:
            return
        self._logger.info(MODULE_NAME, message)


## @brief 摄像头工厂；Windows 索引与 Linux 固定路径的寻址差异收敛在此
class CameraFactory:
    ## @brief 按地址形态创建设备
    #  @param deviceAddr 设备地址
    #  @param frameReader 帧读取回调
    #  @param logger 可选日志器
    #  @param focusPropertySetter 对焦属性写入回调
    #  @param reachabilityProbe 可达性探测回调，为空表示不探测
    #  @param addressResolver 地址重解析回调，为空表示固定地址
    #  @param frameSource 帧来源，固定 camera
    #  @param frameWidth 请求的采集宽度；0 表示用驱动默认档
    #  @param frameHeight 请求的采集高度；0 表示用驱动默认档
    #  @param frameFourcc 请求的采集编码四字符；空串表示用驱动默认档
    #  @param timeshareIndexes 分时轮转的在线索引列表(双平台)；空表示走常规cv2
    #  @return 摄像头设备实例
    @staticmethod
    def createDevice(deviceAddr: str, frameReader: FrameReader | None,
                    logger: ILogger | None = None,
                    focusPropertySetter: FocusPropertySetter | None = None,
                    reachabilityProbe: ReachabilityProbe | None = None,
                    addressResolver: AddressResolver | None = None,
                    frameSource: str = FRAME_SOURCE_CAMERA,
                    frameWidth: int = 0,
                    frameHeight: int = 0,
                    frameFourcc: str = "",
                    timeshareIndexes: list[int] | None = None) -> CameraDevice:
        ## RK3588/麒麟：数字索引按 /dev/videoN 处理；Windows：数字索引走 DSHOW
        isIndex = bool(deviceAddr) and all(char in INDEX_CHARS for char in deviceAddr)
        isLinux = sys.platform.startswith("linux")
        if isLinux and isIndex:
            deviceAddr = f"/dev/video{deviceAddr}"
            isIndex = False
        backend = BACKEND_DSHOW if isIndex else BACKEND_V4L2
        return CameraDevice(
            deviceAddr, backend, frameReader, logger, focusPropertySetter,
            reachabilityProbe, addressResolver, frameSource, frameWidth, frameHeight,
            frameFourcc, timeshareIndexes,
        )
