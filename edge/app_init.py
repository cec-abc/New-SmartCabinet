"""应用装配：只做 new + 注入 + 返回，不写业务流程。

## 模块导览（新人从上往下读，对应系统装配的六个阶段）

1. 装配句柄（L200~300）—— `CaptureTrigger`/`CameraStatusHandle`/`RecognitionCapability`
   三个"先占位后绑定"的句柄与 `AssemblyParts` 参数集合；装配期绑定真实门面，
   业务期只调用，是"装配与运行解耦"的关键。
2. 链路与通信接线（L380~800）—— TCP 链路启动、帧发送器、应答排空、
   mapping_sync 处理、异步处理器 `buildAsyncHandlers`（识别请求/映射同步的入口）、
   `buildSystem`（把三个门面 + EdgeControl new 出来）。
3. 采集装配（L850~1300）—— 磁盘用量、文件名序号、DSHOW 索引探测、
   相机设备与分组（`buildCameraDevices`/`buildCameraGroups`）、
   稳定绑定（USB 位置码/路径/PNP 三种身份解析）、定焦参数归一化。
4. 分时轮转开关（L1595~1640）—— Windows=DSHOW 常驻 graph；Linux=V4L2 分时
   （`timeshare_mode` 配置，双平台口径见 modules/usb/ 两个 backend）。
5. 识别装配（L1650~1780）—— 色环引擎（读三表：palette/mapping/geometry）、
   worker 分组、聚合策略，产出 `buildRecognitionEngine`/`assembleParts`。
6. 总入口（文件尾）—— `defaultParts(configPath)`：读 config.ini
   （经 IniConfigManager 按平台叠加 config_windows/linux.ini）后按 1~5 顺序装配。

业务流程不在本模块：请求分发在 control/edge_control.py，
采集执行在 modules/usb/usb_capture_worker.py，识别执行在 modules/recognition/。
"""
from __future__ import annotations

import math
import os
import re
import shutil
import sys
import xml.etree.ElementTree as ElementTree
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from threading import Lock
from time import monotonic
from typing import Any

from edge.control.edge_control import (
    DEFAULT_AGGREGATION_TIMEOUT_SEC,
    STOP_LOG,
    STOP_RECOGNITION,
    STOP_TCP,
    STOP_USB,
    WIRE_REQUEST_ID_KEY,
    AsyncHandler,
    CachedEvent,
    DegradedItemsProvider,
    EdgeControl,
    FailureFrameBuilder,
    FrameSender,
    ModuleWiring,
)
from edge.control.edge_dispatch_thread import EdgeDispatchThread
from edge.exceptions import EdgeError, ErrorCode
from edge.infra.camera_identity import (
    CAMERA_IDENTITY_KEY_PREFIX,
    CAMERA_IDENTITY_PROBE_MAX_KEY,
    DEFAULT_CAMERA_IDENTITY_PROBE_MAX,
    IDENTITY_LOCATION_MISSING,
    IDENTITY_PATH_MISSING,
    IDENTITY_PNP_MISSING,
    CameraBinding,
    bindingAddresses,
    bindingSummary,
    buildUsbLocationIndexMap,
    readCameraIdentities,
    readIdentityProbeMax,
    readUsbCameraLocations,
    resolveCameraBindings,
    resolvePnpIdentityToIndex,
)
from edge.infra.color_code_constants import WILDCARD_CODE
from edge.infra.config_manager import IniConfigManager
from edge.infra.log_manager import LogManager
from edge.interfaces.i_camera import ICameraDevice
from edge.interfaces.i_config import IConfig
from edge.interfaces.i_frame_sink import IFrameSink
from edge.interfaces.i_logger import ILogger
from edge.interfaces.i_recognition_engine import IRecognitionEngine
from edge.interfaces.i_sinks import DecodedSignal, ICaptureSink
from edge.interfaces.i_socket import ISocket
from edge.modules.recognition.color_band_engine import ColorBandEngine
from edge.modules.recognition.recognition_controller import RecognitionController
from edge.modules.tcp.tcp_comm import LINK_UP, TcpComm
from edge.modules.tcp.tcp_control_layer import TcpControlLayer
from edge.modules.tcp.tcp_socket import TcpSocket
from edge.modules.usb.dshow_timeshare_backend import WINDOWS_DSHOW_TIMESHARE
from edge.modules.usb.usb_camera_device import (
    FRAME_SOURCE_CAMERA,
    CameraFactory,
)
from edge.modules.usb.usb_controller import UsbController
from edge.modules.usb.v4l2_timeshare_backend import LINUX_V4L2_TIMESHARE

## @file edge/app_init.py
## @brief 应用装配：只做 new + 注入 + 返回，不写业务流程
## @author 袁燕

## @brief 边缘机工程目录；本文件所在目录，即 edge/
EDGE_MODULE_DIR: Path = Path(__file__).resolve().parent
## @brief 仓库根目录；边缘机工程目录的上一级
REPO_ROOT_DIR: Path = EDGE_MODULE_DIR.parent
## @brief 默认配置文件路径，按边缘机工程目录自锚定，与运行时工作目录无关
DEFAULT_CONFIG_PATH: str = str(EDGE_MODULE_DIR / "config" / "config.ini")
## @brief 配置文件所在的固定位置，报错信息里给用户指路用
CONFIG_FILE_HINT: str = "edge/config/config.ini"
## @brief 链路启动器（注入，便于测试替换线程启动）
LinkStarter = Callable[[TcpControlLayer], None]
## @brief 识别请求的信号键（协议原文）
RECOGNIZE_REQ_TYPE: str = "recognize_req"
## @brief 周期帧类型（协议原文 periodic，不是 heartbeat）
PERIODIC_FRAME_TYPE: str = "periodic"
## @brief 软件版本号，写入周期帧
SOFTWARE_VERSION: str = "edge-0.1.0"
## @brief 应答排空周期秒
DEFAULT_DISPATCH_INTERVAL_SEC: float = 0.01
## @brief 摄像头可达性探测的尝试次数
CAMERA_PROBE_ATTEMPTS: int = 2
## @brief 摄像头可达性探测两次尝试之间的等待秒数
CAMERA_PROBE_RETRY_SEC: float = 0.2
## @brief 日志模块名
MODULE_NAME: str = "AppInit"
## @brief 采集模式配置项名称
CAPTURE_MODE_KEY: str = "capture_mode"
## @brief 自动模式：1 路走单摄，偶数路走双摄，奇数路（3 及以上）明确报错
CAPTURE_MODE_AUTO: str = "auto"
## @brief 强制双摄模式
CAPTURE_MODE_DUAL: str = "dual"
## @brief 强制单摄模式
CAPTURE_MODE_SINGLE: str = "single"
## @brief 合法采集模式取值
CAPTURE_MODES: tuple[str, ...] = (
    CAPTURE_MODE_AUTO, CAPTURE_MODE_DUAL, CAPTURE_MODE_SINGLE,
)
## @brief 采集落盘开关键名；关闭时采集帧只走内存回调、不写单图
SAVE_FRAMES_KEY: str = "save_frames"
## @brief 逐路焦点配置键名；8 个值按 CAM1~CAM8 顺序
FOCUS_POSITIONS_KEY: str = "focus_positions"
## @brief 逐路变焦配置键名；8 个值按 CAM1~CAM8 顺序
ZOOM_POSITIONS_KEY: str = "zoom_positions"
## @brief 定焦后镜头稳定等待毫秒数配置键名
FOCUS_STABLE_MS_KEY: str = "focus_stable_ms"
## @brief 逐路光学配置的默认路数，与整柜相机数一致
OPTICAL_VALUE_COUNT: int = 10
## @brief 层模式配置项名称；单层=工装单抽屉 2 路相机，多层=常态 8 路相机
LAYER_MODE_KEY: str = "layer_mode"
## @brief 多层（默认）：按 camera_indices 实际路数分组为多个 worker
LAYER_MODE_MULTI: str = "multi"
## @brief 单层（工装测试）：只取前 2 路相机，强制构成 1 个双摄 worker
LAYER_MODE_SINGLE: str = "single"
## @brief 合法层模式取值
LAYER_MODES: tuple[str, ...] = (LAYER_MODE_MULTI, LAYER_MODE_SINGLE)
## @brief 单摄模式的相机索引个数
SINGLE_CAMERA_INDEX_COUNT: int = 1
## @brief camera_indices 允许的最小个数
WORKER_ID_MIN: int = 1
MIN_CAMERA_INDEX_COUNT: int = 1
## @brief camera_indices 允许的最大个数
MAX_CAMERA_INDEX_COUNT: int = 10
## @brief 相机索引配置项名称
CAMERA_INDICES_KEY: str = "camera_indices"
## @brief 双摄一组的相机台数
DUAL_CAMERA_PAIR_SIZE: int = 2
## @brief 汇总去重策略配置项名称
DEDUP_STRATEGY_KEY: str = "dedup_strategy"
## @brief 汇总去重策略合法值
DEDUP_STRATEGIES: tuple[str, ...] = ("first", "best_confidence")
## @brief 默认汇总去重策略
DEFAULT_DEDUP_STRATEGY: str = "best_confidence"
## @brief 采集分辨率宽度配置键；0 或缺省 = 相机驱动默认档
FRAME_WIDTH_KEY: str = "frame_width"
## @brief 采集分辨率高度配置键；0 或缺省 = 相机驱动默认档
FRAME_HEIGHT_KEY: str = "frame_height"
## @brief 视频编码配置键：MJPG/YUY2；空串 = 相机驱动默认档
FRAME_FOURCC_KEY: str = "frame_fourcc"
## @brief 色环三表配置目录配置键
COLOR_RING_CONFIG_DIR_KEY: str = "color_ring_config_dir"
## @brief 色环三表配置目录缺省值
DEFAULT_COLOR_RING_CONFIG_DIR: str = "./config"
## @brief 映射同步请求帧型（协议原文）
MAPPING_SYNC_REQ_TYPE: str = "mapping_sync_req"
## @brief 映射同步回执帧型（协议原文）
MAPPING_SYNC_ACK_TYPE: str = "mapping_sync_ack"
## @brief 映射表文件路径；相对工作区根，由 resolveConfigPath 解析
MAPPING_TABLE_PATH: str = "./config/mapping.xml"
## @brief 映射表 schema 版本属性值，与三表装载口径一致
MAPPING_TABLE_SCHEMA_VERSION: str = "1"
## @brief 映射货位号正则：layer-position 两位-两位，如 01-05
MAPPING_POSITION_PATTERN: str = r"\d{2}-\d{2}"
## @brief 映射期望色码个数，与环数一致
MAPPING_COLOR_CODE_COUNT: int = 5
## @brief 单个色码合法下界
MAPPING_COLOR_CODE_MIN: int = 0
## @brief 单个色码合法上界：只用0~5六色编码
MAPPING_COLOR_CODE_MAX: int = 5
## @brief 映射同步回执成功结果码
MAPPING_SYNC_RESULT_OK: int = 1
## @brief 映射同步回执失败结果码
MAPPING_SYNC_RESULT_FAIL: int = 0
## @brief 映射同步回执成功消息
MAPPING_SYNC_MESSAGE_OK: str = "ok"
## @brief 映射表原子写临时文件后缀
MAPPING_TABLE_TMP_SUFFIX: str = ".tmp"
## @brief USB位置快照缓存秒数配置键；运行期巡检复用，避免每次请求触发WMI
USB_LOCATION_CACHE_TTL_KEY: str = "usb_location_cache_ttl_sec"
## @brief USB位置快照缓存缺省秒数
DEFAULT_USB_LOCATION_CACHE_TTL_SEC: float = 1.0
## @brief 摄像头巡检周期配置键
CAMERA_PROBE_INTERVAL_KEY: str = "camera_probe_interval_sec"
## @brief 摄像头巡检周期缺省秒数
DEFAULT_CAMERA_PROBE_INTERVAL_SEC: float = 0.5
## @brief 采集中是否额外取帧探测配置键
PROBE_READ_FRAME_DURING_CAPTURE_KEY: str = "probe_read_frame_during_capture"

## @brief 映射同步幂等缓存：request_id -> 已成功处理的回执帧，重复请求直接复用
MAPPING_SYNC_ACK_CACHE: dict[str, dict[str, object]] = {}
## @brief 映射表版本号；仅成功写盘后递增，坏帧不推进
MAPPING_TABLE_VERSION: int = 0


## @brief 未绑定采集门面时的占位动作
#  @param requestId 请求标识
#  @return 恒为 False
def rejectCaptureRequest(requestId: str, layer: int = 0) -> bool:
    del layer
    return False


## @brief 未绑定摄像头状态时的占位读取
#  @return 空列表
def emptyCameraStatus() -> list[dict[str, object]]:
    return []


## @brief 采集触发句柄：装配期绑定真实采集门面，业务期只调用
class CaptureTrigger:
    ## @brief 构造；未绑定时触发恒失败
    #  @return 无
    def __init__(self) -> None:
        ## @brief 绑定的采集动作
        self._action: Callable[[str, int], bool] = rejectCaptureRequest

    ## @brief 绑定采集动作
    #  @param action 采集动作（注入）
    #  @return 无
    def bind(self, action: Callable[[str, int], bool]) -> None:
        self._action = action

    ## @brief 触发一次扫描
    #  @param requestId 上位机请求标识
    #  @param layer 查询层号(0=全柜，1~5=指定层)
    #  @return 触发成功返回 True
    def triggerCapture(self, requestId: str, layer: int = 0) -> bool:
        return self._action(requestId, layer)


## @brief 摄像头状态句柄：装配期绑定真实采集门面，业务期只调用
class CameraStatusHandle:
    ## @brief 构造；未绑定时返回空状态列表
    #  @return 无
    def __init__(self) -> None:
        ## @brief 绑定的状态读取动作
        self._reader: Callable[[], list[dict[str, object]]] = emptyCameraStatus

    ## @brief 绑定状态读取动作
    #  @param reader 状态读取动作（注入）
    #  @return 无
    def bindReader(self, reader: Callable[[], list[dict[str, object]]]) -> None:
        self._reader = reader

    ## @brief 读取摄像头状态
    #  @return 摄像头状态列表
    def readStatus(self) -> list[dict[str, object]]:
        return self._reader()


## @brief 未绑定识别能力时的空应答出口占位
#  @param requestId 请求标识
#  @return 无
def ignoreEmptyAck(requestId: str) -> None:
    return None


## @brief 识别能力句柄：装配期判定可用性并绑定空清单应答出口，业务期只查询与触发
class RecognitionCapability:
    ## @brief 构造；默认识别能力可用
    #  @return 无
    def __init__(self) -> None:
        ## @brief 识别能力是否可用
        self._available: bool = True
        ## @brief 空清单应答出口，装配期绑定控制层
        self._emptyAckEmitter: Callable[[str], None] = ignoreEmptyAck

    ## @brief 标记识别能力不可用；进程照常启动，识别请求只回空清单
    #  @return 无
    def markUnavailable(self) -> None:
        self._available = False

    ## @brief 查询识别能力是否可用
    #  @return 可用返回 True
    def isAvailable(self) -> bool:
        return self._available

    ## @brief 绑定空清单应答出口
    #  @param emitter 空应答发送动作（注入）
    #  @return 无
    def bindEmptyAckEmitter(self, emitter: Callable[[str], None]) -> None:
        self._emptyAckEmitter = emitter

    ## @brief 按识别可用性决定请求出口：不可用回空清单，可用则触发采集
    #  @param requestId 上位机请求标识
    #  @param trigger 采集触发句柄（注入）
    #  @param layer 查询层号(0=全柜，1~5=指定层)
    #  @return 无
    def routeCapture(self, requestId: str, trigger: CaptureTrigger,
                     layer: int = 0) -> None:
        if not self._available:
            ## 识别能力不可用时立刻回空清单，让上位机马上看到结果而非干等重发超时
            self._emptyAckEmitter(requestId)
            return
        trigger.triggerCapture(requestId, layer)


## @brief 全部构造注入参数集合；app_init 不读全局状态、不做业务判断
@dataclass
class AssemblyParts:
    ## @brief 日志器
    logger: ILogger
    ## @brief 套接字
    socket: ISocket
    ## @brief 每个采集线程的相机组，单摄 1 路、双摄 2 路
    cameraPairs: Sequence[tuple[ICameraDevice, ...]]
    ## @brief 采集目录
    captureDirs: list[str]
    ## @brief 识别目录
    recognitionDirs: list[str]
    ## @brief 色环识别引擎
    engine: IRecognitionEngine
    ## @brief 滚动删旧阈值
    rollThreshold: float
    ## @brief 磁盘占用比例提供器
    usageRatio: Callable[[], float]
    ## @brief 时间戳提供器
    clock: Callable[[], str]
    ## @brief 退避序列
    backoffSeq: list[float]
    ## @brief 单帧字节上限
    maxFrameSize: int
    ## @brief 心跳周期秒
    heartIntervalSec: float
    ## @brief 心跳帧构造器
    buildHeartbeat: Callable[[], dict[str, object]]
    ## @brief 注入的信号键到处理器映射
    asyncHandlers: dict[str, AsyncHandler]
    ## @brief 失败应答构造器
    failureFrameBuilder: FailureFrameBuilder
    ## @brief 帧发送器
    frameSender: FrameSender
    ## @brief 链路启动器
    linkStarter: LinkStarter
    ## @brief 日志消费者启动器
    logStarter: Callable[[], None]
    ## @brief 日志消费者停机器
    logStopper: Callable[[], None]
    ## @brief 摄像头索引列表（8 路）
    cameraIndices: list[int] = field(default_factory=list)
    ## @brief 按相机索引排序的设备列表
    cameraDevices: list[ICameraDevice] = field(default_factory=list)
    ## @brief 对焦模式：auto 或 fixed
    focusMode: str = "fixed"
    ## @brief 逐路焦点位置，下标 = 物理路号 - 1
    focusPositions: list[float] = field(default_factory=list)
    ## @brief 逐路变焦位置，下标 = 物理路号 - 1
    zoomPositions: list[float] = field(default_factory=list)
    ## @brief 定焦后镜头稳定等待毫秒数
    focusStableMs: int = 200
    ## @brief 采集触发句柄，装配期绑定真实采集门面
    captureTrigger: CaptureTrigger = field(default_factory=CaptureTrigger)
    ## @brief 摄像头状态句柄，装配期绑定真实采集门面
    cameraStatus: CameraStatusHandle = field(default_factory=CameraStatusHandle)
    ## @brief 识别能力句柄，装配期判定对照表是否装载成功
    recognitionCapability: RecognitionCapability = field(
        default_factory=RecognitionCapability,
    )
    ## @brief 应答排空周期秒
    dispatchIntervalSec: float = DEFAULT_DISPATCH_INTERVAL_SEC
    ## @brief 聚合等待上限秒数，超过该时长仍未收齐就降级出帧
    aggregationTimeoutSec: float = DEFAULT_AGGREGATION_TIMEOUT_SEC
    ## @brief 配置里的 capture_mode 原值
    captureMode: str = CAPTURE_MODE_AUTO
    ## @brief 装配期判定的最终采集模式：single 或 dual
    resolvedCaptureMode: str = CAPTURE_MODE_DUAL
    ## @brief 汇总去重策略：first=保留首条；best_confidence=同货位取高置信度
    dedupStrategy: str = DEFAULT_DEDUP_STRATEGY
    ## @brief 出网单帧安全阈值字节数；为空时按单帧上限派生
    safeFrameLimitBytes: int | None = None
    ## @brief USB位置快照缓存秒数
    usbLocationCacheTtlSec: float = DEFAULT_USB_LOCATION_CACHE_TTL_SEC
    ## @brief 摄像头巡检周期秒数
    cameraProbeIntervalSec: float = DEFAULT_CAMERA_PROBE_INTERVAL_SEC
    ## @brief 采集中是否额外取帧探测设备
    probeReadFrameDuringCapture: bool = False


## @brief 系统初始化：初始化模块并提前拉起在线路常驻采集线程，避免首轮请求触发相机 open
#  @param usb 采集门面
#  @param recognition 识别门面
#  @param logStarter 日志消费者启动器
#  @param logger 日志器
#  @param onlineWorkerProbe 在线worker探针；须在usb.init()探测后才求值，None表示全部
#  @return 无
def initializeModules(usb: UsbController, recognition: RecognitionController,
                      logStarter: Callable[[], None], logger: ILogger,
                      onlineWorkerProbe: Callable[[], list[int]] | None = None) -> None:
    logStarter()
    usb.init()
    reportCameraProbeSummary(usb, logger)
    ## 链路启动前完成相机预热，避免首轮请求读到曝光未稳定的帧
    usb.prepareCapture()
    recognition.init()
    ## 开机即拉起在线路常驻采集worker：相机句柄保持打开、空闲期零抓帧，
    #   首轮请求走 setRequestId 直接取帧，不再触发 2s 级 DSHOW open
    onlineIds = onlineWorkerProbe() if onlineWorkerProbe is not None else None
    ## 开机探测全失败(如相机被占用)时不拉起常驻，避免置_capturing却无worker导致请求锁死；
    #   退回原逻辑由首帧请求按在线worker补建
    if onlineIds is None or onlineIds:
        usb.startCapture(workerIds=onlineIds)
        ## 同步等常驻worker完成open与定焦，链路UP前相机已就绪，首帧请求不再等2s级open
        usb.waitCaptureReady()


## @brief 打印一行相机探测摘要；现场没接相机时给一句明白话，不再刷图像处理库的原生警告
#  @param usb 采集门面
#  @param logger 日志器，摘要与采集失败信息写入滚动日志
#  @return 无
def reportCameraProbeSummary(usb: UsbController, logger: ILogger) -> None:
    addresses = usb.getUnreachableAddresses()
    if not addresses:
        return
    indexes = "、".join(addresses)
    logger.info(
        "app_init",
        f"相机打开失败：索引 {indexes}；本机没接相机属正常现象，周期帧照发",
    )


## @brief 默认链路启动器：只拉起 TCP 重连线程
#  @param tcp 通信门面
#  @return 无
def startTcpLink(tcp: TcpControlLayer) -> None:
    tcp.start()


## @brief 构造加锁的帧发送器；出网键名由调用方按协议原文组装
#  @param comm TCP 通信封装
#  @return 帧发送器
def buildFrameSender(comm: TcpComm) -> FrameSender:
    sendLock = Lock()

    ## @brief 加锁组帧并发送
    #  @param frame 已按协议键名组装的帧
    #  @return 发送结果
    def sendFrame(frame: CachedEvent) -> bool:
        with sendLock:
            try:
                return comm.send(comm.encodeFrame(frame))
            except Exception:
                ## 组帧/发送异常不能穿透到排空线程顶层，否则该线程死亡后再无人发应答；
                ## 返回 False 交给链路断开逻辑处理
                return False

    return sendFrame


## @brief 应答排空动作：把待发应答送出，条数由控制层自行统计
#  @param control 控制层门面
#  @return 无
def drainOutbox(control: EdgeControl) -> None:
    control.dispatchOutbox()


## @brief 链路就绪探针：读通信门面的链路状态，供控制层感知断链
#  @param tcp 通信门面
#  @return 链路就绪返回 True
def probeLinkUp(tcp: TcpControlLayer) -> bool:
    return tcp.getState() == LINK_UP


## @brief 把配置值判成开关键；兼容布尔与字符串两种口径
#  @param value 配置原值，可能是 bool 或字符串
#  @return false/0/off/no/空值判关闭，其余判开启
def flagEnabled(value: object) -> bool:
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() not in ("false", "0", "off", "no", "")


## @brief 读取整型配置；非法值转业务异常，避免内置异常穿越装配边界
#  @param config 配置读取门面
#  @param section 配置节名
#  @param key 配置键名
#  @param default 缺失时的默认值
#  @return 整型配置值
#  @raises EdgeError 值无法转成整数时抛出，code=CONFIG
def readInt(config: IConfig, section: str, key: str, default: int | None = None) -> int:
    value = config.get(section, key, default=default)
    try:
        return int(value)
    except (TypeError, ValueError) as error:
        raise EdgeError(
            ErrorCode.CONFIG, f"配置项 {section}.{key} 应为整数，实际为 {value!r}",
        ) from error


## @brief 读取浮点配置；非法值转业务异常，避免内置异常穿越装配边界
#  @param config 配置读取门面
#  @param section 配置节名
#  @param key 配置键名
#  @param default 缺失时的默认值
#  @return 浮点配置值
#  @raises EdgeError 值无法转成浮点数时抛出，code=CONFIG
def readFloat(config: IConfig, section: str, key: str,
              default: float | None = None) -> float:
    value = config.get(section, key, default=default)
    try:
        result = float(value)
    except (TypeError, ValueError) as error:
        raise EdgeError(
            ErrorCode.CONFIG, f"配置项 {section}.{key} 应为数值，实际为 {value!r}",
        ) from error
    if not math.isfinite(result):
        ## nan/inf 会让阈值比较失效或产出非法 JSON，按配置错误阻断启动
        raise EdgeError(
            ErrorCode.CONFIG, f"配置项 {section}.{key} 必须是有限数值，实际为 {value!r}",
        )
    return result


## @brief 调用采集门面的启动采集接口；请求标识原样透传给采集线程
#  @param usb 采集门面
#  @param requestId 上位机请求标识
#  @return 触发成功返回 True
def invokeStartCapture(usb: UsbController, requestId: str,
                       workerIds: list[int] | None = None) -> bool:
    return usb.beginScan(requestId, workerIds=workerIds)


## @brief 无参采集触发适配：供只关心开始采集的旧接线使用
#  @param usb 采集门面
#  @return 无
def startCaptureWithoutRequest(usb: UsbController) -> None:
    usb.startCapture()


## @brief 构造采集门面；请求标识由启动接口原样透传给采集线程
#  @param parts 全部构造注入参数
#  @param sink 采集事件回调（注入）
#  @param frameSink 帧流回调（注入，为空表示只落盘）
#  @return 采集门面
def buildUsbController(parts: AssemblyParts, sink: ICaptureSink,
                       frameSink: IFrameSink | None = None) -> UsbController:
    return UsbController(
        parts.cameraPairs, parts.captureDirs, sink, parts.logger,
        parts.rollThreshold, parts.usageRatio, parts.clock,
        focusMode=parts.focusMode,
        focusPositions=parts.focusPositions,
        zoomPositions=parts.zoomPositions,
        focusStableMs=parts.focusStableMs,
        cameraCount=len(parts.cameraIndices),
        frameSink=frameSink,
        probeIntervalSec=parts.cameraProbeIntervalSec,
        probeReadFrameDuringCapture=parts.probeReadFrameDuringCapture,
    )


## @brief 读取摄像头真实状态；状态取自采集门面的相机状态查询，不做硬编码
#  @param usb 采集门面
#  @return 摄像头状态列表
def readCameraStatus(usb: UsbController) -> list[dict[str, object]]:
    return usb.getCameraStatus()


## @brief 构造降级条目提供器；色环引擎按 geometry/mapping 生成未识别条目
#  @param engine 色环引擎；必须提供 degradedItemsForWorker
#  @return 降级条目提供器
def buildDegradedItemsProviderFromEngine(engine: IRecognitionEngine) -> DegradedItemsProvider:
    provider = getattr(engine, "degradedItemsForWorker", None)
    if not callable(provider):
        raise EdgeError(ErrorCode.CONFIG, "色环引擎缺少降级条目提供能力")
    return provider


## @brief 构造周期帧构造器；按协议输出 periodic 帧，并带上实时的摄像头状态列表
#  @param cameraStatusProvider 摄像头状态提供器（注入）
#  @param startedAt 进程启动时刻（单调时钟秒）
#  @param softwareVersion 软件版本号
#  @return 周期帧构造器
def buildPeriodicFrame(
    cameraStatusProvider: Callable[[], list[dict[str, object]]],
    startedAt: float,
    softwareVersion: str,
) -> Callable[[], dict[str, object]]:
    ## @brief 组装一帧周期帧：帧类型、启动秒数、软件版本与实时摄像头状态
    #  @return 周期帧字典
    def buildPeriodic() -> dict[str, object]:
        return {
            "type": PERIODIC_FRAME_TYPE,
            "uptime_sec": int(monotonic() - startedAt),
            "software_version": softwareVersion,
            "camera_status": cameraStatusProvider(),
        }

    return buildPeriodic


## @brief 识别请求处理器：取协议 request_id，识别能力不可用时立即回空清单应答
#  @param signal 已解码信号帧
#  @param trigger 采集触发句柄（注入）
#  @param capability 识别能力句柄（注入）
#  @return 无
def handleRecognizeReq(signal: DecodedSignal, trigger: CaptureTrigger,
                       capability: RecognitionCapability) -> None:
    requestId = str(signal.get(WIRE_REQUEST_ID_KEY, ""))
    layer = int(signal.get("layer", 0) or 0)
    capability.routeCapture(requestId, trigger, layer)


## @brief 校验并归一化 color_codes：恰 5 个 255（不判断位）或 0~5，非法返回 None
#  @param rawCodes 帧内 color_codes 原值
#  @return 归一化后的 5 位色码元组；非法返回 None
def normalizeColorCodes(rawCodes: object) -> tuple[int, ...] | None:
    if not isinstance(rawCodes, (list, tuple)):
        return None
    if len(rawCodes) != MAPPING_COLOR_CODE_COUNT:
        return None
    codes: list[int] = []
    for raw in rawCodes:
        if isinstance(raw, bool):
            return None
        if isinstance(raw, int):
            code = raw
        elif isinstance(raw, str):
            try:
                code = int(raw)
            except ValueError:
                return None
        else:
            return None
        if code != WILDCARD_CODE and not MAPPING_COLOR_CODE_MIN <= code <= MAPPING_COLOR_CODE_MAX:
            return None
        codes.append(code)
    return tuple(codes)


## @brief 校验单条映射条目：position 格式、air_force_no 非空、color_codes 合法
#  @param rawItem 帧内 items 的单条原值
#  @return (position, airForceNo, colorCodes)；非法返回 None
def validateMappingItem(rawItem: object) -> tuple[str, str, tuple[int, ...]] | None:
    if not isinstance(rawItem, dict):
        return None
    position = rawItem.get("position")
    airForceNo = rawItem.get("air_force_no")
    if not isinstance(position, str) or re.fullmatch(MAPPING_POSITION_PATTERN, position) is None:
        return None
    if not isinstance(airForceNo, str) or not airForceNo.strip():
        return None
    colorCodes = normalizeColorCodes(rawItem.get("color_codes"))
    if colorCodes is None:
        return None
    return position, airForceNo.strip(), colorCodes


## @brief 构造 mapping_sync_ack 帧
#  @param requestId 上位机请求标识
#  @param result 结果码：1 成功，0 失败
#  @param message 人读消息
#  @param tableVersion 当前映射表版本号
#  @return 回执帧字典
def buildMappingSyncAck(requestId: str, result: int, message: str,
                        tableVersion: int) -> dict[str, object]:
    return {
        "type": MAPPING_SYNC_ACK_TYPE,
        "request_id": requestId,
        "result": result,
        "message": message,
        "table_version": tableVersion,
    }


## @brief 原子写 mapping.xml：先写临时文件再 os.replace 覆盖
#  @param items 已校验的 (position, airForceNo, colorCodes) 列表
#  @return 无
#  @raises EdgeError 写盘失败时抛出，code=CONFIG
def writeMappingTable(items: list[tuple[str, str, tuple[int, ...]]]) -> None:
    root = ElementTree.Element("mappingTable", {"version": MAPPING_TABLE_SCHEMA_VERSION})
    for position, airForceNo, colorCodes in items:
        ElementTree.SubElement(root, "item", {
            "position": position,
            "toolId": airForceNo,
            "colorCodes": ",".join(str(code) for code in colorCodes),
        })
    targetPath = resolveConfigPath(MAPPING_TABLE_PATH)
    tmpPath = targetPath + MAPPING_TABLE_TMP_SUFFIX
    try:
        ElementTree.ElementTree(root).write(
            tmpPath, encoding="utf-8", xml_declaration=True,
        )
        os.replace(tmpPath, targetPath)
    except (OSError, ValueError, TypeError) as error:
        raise EdgeError(ErrorCode.CONFIG, f"映射表写入失败: {error}") from error


## @brief 处理 mapping_sync_req：校验后更新 mapping.xml 并按 request_id 幂等回执
#  @param frame 已解码信号帧
#  @return mapping_sync_ack 帧；type 不匹配时返回 None
def handleMappingSync(frame: dict[str, object]) -> dict[str, object] | None:
    global MAPPING_TABLE_VERSION
    if frame.get("type") != MAPPING_SYNC_REQ_TYPE:
        return None
    rawRequestId = frame.get("request_id")
    requestId = rawRequestId if isinstance(rawRequestId, str) else ""
    cached = MAPPING_SYNC_ACK_CACHE.get(requestId)
    if cached is not None:
        return dict(cached)
    if not requestId:
        return buildMappingSyncAck(
            requestId, MAPPING_SYNC_RESULT_FAIL, "request_id 缺失或非法", MAPPING_TABLE_VERSION,
        )
    rawItems = frame.get("items")
    if not isinstance(rawItems, list) or not rawItems:
        return buildMappingSyncAck(
            requestId, MAPPING_SYNC_RESULT_FAIL, "items 非法或为空", MAPPING_TABLE_VERSION,
        )
    validated: list[tuple[str, str, tuple[int, ...]]] = []
    for rawItem in rawItems:
        item = validateMappingItem(rawItem)
        if item is None:
            return buildMappingSyncAck(
                requestId, MAPPING_SYNC_RESULT_FAIL, "items 存在非法条目", MAPPING_TABLE_VERSION,
            )
        validated.append(item)
    writeMappingTable(validated)
    MAPPING_TABLE_VERSION += 1
    ack = buildMappingSyncAck(
        requestId, MAPPING_SYNC_RESULT_OK, MAPPING_SYNC_MESSAGE_OK, MAPPING_TABLE_VERSION,
    )
    MAPPING_SYNC_ACK_CACHE[requestId] = dict(ack)
    return ack


## @brief 构造注入的信号键到处理器映射；识别请求走采集触发句柄，映射同步直接回执
#  @param trigger 采集触发句柄（注入）
#  @param capability 识别能力句柄（注入）
#  @param ackSender 映射同步回执的发送器（注入）；None 时只落盘不回执
#  @return 信号键到处理器映射
def buildAsyncHandlers(trigger: CaptureTrigger,
                       capability: RecognitionCapability,
                       ackSender: FrameSender | None = None) -> dict[str, AsyncHandler]:
    def sendMappingAck(frame: dict[str, object]) -> None:
        ack = handleMappingSync(frame)
        if ack is not None and ackSender is not None:
            ackSender(ack)

    return {
        RECOGNIZE_REQ_TYPE: partial(handleRecognizeReq, trigger=trigger,
                                    capability=capability),
        MAPPING_SYNC_REQ_TYPE: sendMappingAck,
    }


## @brief 计算当前在线worker编号；从未打开成功或明确通信失败都按离线处理
#  @param parts 装配参数
#  @return 在线worker编号列表
def onlineWorkerIds(parts: AssemblyParts) -> list[int]:
    result: list[int] = []
    for workerId, cameras in enumerate(parts.cameraPairs, start=WORKER_ID_MIN):
        statuses = [camera.getStatus() for camera in cameras]
        knownOffline = any(
            (
                not bool(status.get("opened", False))
                and not bool(status.get("everOpened", False))
            )
            or not bool(status.get("commOk", True))
            for status in statuses
        )
        if not knownOffline:
            result.append(workerId)
    return result


## @brief 请求开始时把已离线worker登记为失败，避免聚合等满兜底超时
#  @param control 控制层门面
#  @param parts 装配参数
#  @return 无
def bindFastOfflineFailure(control: EdgeControl, parts: AssemblyParts) -> None:
    original = parts.asyncHandlers.get(RECOGNIZE_REQ_TYPE)
    if original is None:
        return

    def handleWithOfflineFailure(signal: DecodedSignal) -> None:
        requestId = str(signal.get(WIRE_REQUEST_ID_KEY, ""))
        online = set(onlineWorkerIds(parts))
        for workerId in range(
            WORKER_ID_MIN, WORKER_ID_MIN + len(parts.cameraPairs)
        ):
            if workerId not in online:
                control.markWorkerFailed(workerId, requestId)
        if not control.isRequestAnswered(requestId):
            original(signal)

    parts.asyncHandlers[RECOGNIZE_REQ_TYPE] = handleWithOfflineFailure


## @brief 识别能力不可用时的空清单应答出口；只入队，发送由应答排空线程负责
#  @param control 控制层门面
#  @param requestId 上位机请求标识
#  @return 无
## @brief 取引擎中负责指定层的worker集合；引擎不支持时返回空集(退化为全柜抓)
#  @param engine 识别引擎(IRecognitionEngine)
#  @param layer 层号(1~5)
#  @return workerId 集合
def _engineWorkerIdsForLayer(engine: IRecognitionEngine, layer: int) -> set[int]:
    probe = getattr(engine, "workerIdsForLayer", None)
    return set(probe(layer)) if callable(probe) else set()


## @brief 经控制层回一份空清单应答（识别不可用/该层无相机的出口）
def emitEmptyAck(control: EdgeControl, requestId: str) -> None:
    control.completeWithEmptyAck(requestId)


## @brief 装配系统：new 三个门面 + EdgeControl，显式注入后返回
#  @param parts 全部构造注入参数
#  @return 控制层门面
def buildSystem(parts: AssemblyParts) -> EdgeControl:
    wiring = ModuleWiring()
    control = EdgeControl(
        parts.logger, parts.asyncHandlers, wiring,
        parts.frameSender, parts.failureFrameBuilder,
        expectedWorkerCount=len(parts.cameraPairs),
        degradedItemsProvider=buildDegradedItemsProviderFromEngine(parts.engine),
        aggregationTimeoutSec=parts.aggregationTimeoutSec,
        dedupStrategy=parts.dedupStrategy,
    )
    usb = buildUsbController(parts, control, control)
    recognition = RecognitionController(
        parts.engine, parts.recognitionDirs, control, parts.logger,
        capabilityAvailable=parts.recognitionCapability.isAvailable(),
        queueWhileBusy=True,
    )
    tcp = TcpControlLayer(
        parts.socket, parts.logger, parts.backoffSeq, parts.maxFrameSize,
        parts.heartIntervalSec, parts.buildHeartbeat,
        control, safeFrameLimitBytes=parts.safeFrameLimitBytes,
    )
    def startCaptureForOnlineWorkers(requestId: str, layer: int = 0) -> bool:
        online = set(onlineWorkerIds(parts))
        if layer > 0:
            ## 按层抓：只抓负责该层的在线 worker；交叉表来自ROI归属(零额外配置)
            layerWorkers = _engineWorkerIdsForLayer(parts.engine, layer)
            online &= layerWorkers
        if not online:
            ## 该层无在线相机：直接回空清单，不让上位机干等聚合超时
            emitEmptyAck(control, requestId)
            return True
        ## 告知聚合层本轮只等这些worker收敛，否则按层抓会一直等未抓的worker到超时
        control.setRequestExpectedWorkers(requestId, online)
        return invokeStartCapture(usb, requestId, workerIds=sorted(online))

    parts.captureTrigger.bind(startCaptureForOnlineWorkers)
    parts.cameraStatus.bindReader(partial(readCameraStatus, usb))
    parts.recognitionCapability.bindEmptyAckEmitter(partial(emitEmptyAck, control))
    bindFastOfflineFailure(control, parts)
    wiring.initializeModules = partial(
        initializeModules, usb, recognition, parts.logStarter, parts.logger,
        onlineWorkerProbe=partial(onlineWorkerIds, parts),
    )
    wiring.startLink = partial(parts.linkStarter, tcp)
    wiring.startCapture = partial(startCaptureWithoutRequest, usb)
    wiring.triggerRecognition = recognition.trigger
    wiring.triggerRecognitionByFrames = recognition.trigger
    wiring.droppedFrameCountProbe = recognition.getDroppedFrameCount
    wiring.linkUpProbe = partial(probeLinkUp, tcp)
    wiring.stopActions = {
        STOP_USB: usb.stopCapture,
        STOP_RECOGNITION: recognition.stop,
        STOP_TCP: tcp.stop,
        STOP_LOG: parts.logStopper,
    }
    dispatchThread = EdgeDispatchThread(
        partial(drainOutbox, control), parts.logger, parts.dispatchIntervalSec,
    )
    control.attachDispatchThread(dispatchThread)
    return control


## @brief 磁盘占用缓存有效期秒；滚动删除每轮多次读取，节流避免高频系统调用
DISK_USAGE_CACHE_TTL_SEC: float = 5.0
## @brief 是否保留全部历史日志配置键
LOG_RETAIN_ALL_KEY: str = "log_retain_all"
## @brief 是否保留全部历史日志缺省值
DEFAULT_LOG_RETAIN_ALL: bool = True
## @brief 历史日志数量上限配置键；0表示不按数量清理
LOG_MAX_RETAINED_FILES_KEY: str = "log_max_retained_files"
## @brief 历史日志数量上限缺省值
DEFAULT_LOG_MAX_RETAINED_FILES: int = 0


## @brief 真实磁盘占用比例提供器；按各保存目录所在磁盘的已用比例取最大值
#  @param dirs 保存目录列表，取其中所在磁盘的最高占用比例
#  @param cacheTtlSec 缓存有效期秒，期内复用上次的占用比例
#  @return 0.0~1.0 的已用比例；目录不可用时按 0.0 处理，不阻断业务
def diskUsageRatio(dirs: Sequence[str],
                   cacheTtlSec: float = DISK_USAGE_CACHE_TTL_SEC) -> Callable[[], float]:
    cachedRatio: float = 0.0
    cachedAt: float = -cacheTtlSec

    def readUsage() -> float:
        nonlocal cachedRatio, cachedAt
        now = monotonic()
        if now - cachedAt < cacheTtlSec:
            ## 缓存有效期内直接返回，避免每轮采集对多目录重复系统调用
            return cachedRatio
        ratios: list[float] = []
        for directory in dirs:
            if not str(directory).strip():
                continue
            path = Path(directory)
            root = path if path.is_dir() else path.parent
            try:
                usage = shutil.disk_usage(str(root))
            except OSError:
                ## 目录或磁盘暂时不可读时跳过，本轮不做滚动删除，不中断采集
                continue
            if usage.total > 0:
                ratios.append(usage.used / usage.total)
        cachedRatio = max(ratios, default=0.0)
        cachedAt = now
        return cachedRatio

    return readUsage


## @brief 真实磁盘剩余比例提供器；按各保存目录所在磁盘的最低剩余比例取值
#  @param dirs 保存目录列表，取其中所在磁盘的最低剩余比例
#  @param cacheTtlSec 缓存有效期秒，期内复用上次的剩余比例
#  @return 0.0~1.0 的剩余比例；目录不可用时按 1.0 处理，不触发日志清理
def diskFreeRatio(dirs: Sequence[str],
                  cacheTtlSec: float = DISK_USAGE_CACHE_TTL_SEC) -> Callable[[], float]:
    def readFree() -> float:
        return max(0.0, 1.0 - diskUsageRatio(dirs, cacheTtlSec)())
    return readFree


## @brief 落盘文件名序号的补零位数
STAMP_SEQUENCE_DIGITS: int = 6
## @brief 落盘文件名序号锁；多个采集线程共用同一个时间戳提供器，取号要串行
STAMP_SEQUENCE_LOCK: Lock = Lock()
## @brief 落盘文件名序号，每取一次加一
STAMP_SEQUENCE: int = 0


## @brief 给每轮采集取一个不重复的文件名序号，避免后一张图把前一张覆盖掉
#  @return 补零后的递增序号
def defaultStamp() -> str:
    global STAMP_SEQUENCE
    with STAMP_SEQUENCE_LOCK:
        STAMP_SEQUENCE += 1
        return str(STAMP_SEQUENCE).zfill(STAMP_SEQUENCE_DIGITS)


## @brief 探测给定DSHOW索引中实际可打开的相机索引；用完立即释放，不占句柄
#  @param imageLibrary 图像处理库模块
#  @param indexes 候选DSHOW索引
#  @return 实际存在的索引列表
def _probeDshowIndexes(imageLibrary: Any, indexes: Sequence[int]) -> list[int]:
    backend = getattr(imageLibrary, "CAP_DSHOW", 0)
    result: list[int] = []
    for index in indexes:
        cap = None
        try:
            cap = imageLibrary.VideoCapture(index, backend)
            if cap.isOpened():
                result.append(index)
        except Exception:
            continue
        finally:
            if cap is not None:
                cap.release()
    return result


## @brief 按相机索引顺序创建设备列表（只走真实相机取帧）
#  @param cameraAddresses 已解析的设备地址：Windows数字索引或Linux固定路径
#  @param logger 可选日志器，设备层用它记对焦下发说明
#  @param frameWidth 请求的采集宽度；0 表示用相机驱动默认档
#  @param frameHeight 请求的采集高度；0 表示用相机驱动默认档
#  @param frameFourcc 请求的视频编码（MJPG/YUY2）；空串表示用驱动默认档
#  @param frameProfiles 逐路采集档位；None 时按 frameWidth/Height/Fourcc 统一
#  @param addressResolvers 逐路地址重解析回调；None 表示固定地址
#  @param timeshareIndexes 分时轮转的在线索引列表(双平台)；空表示不启用
#  @return 设备列表
def buildCameraDevices(cameraAddresses: Sequence[str],
                       logger: ILogger | None = None,
                       frameWidth: int = 0,
                       frameHeight: int = 0,
                       frameFourcc: str = "",
                       frameProfiles: Sequence[tuple[int, int, str]]
                       | None = None,
                       addressResolvers: Sequence[Callable[[], str] | None]
                       | None = None,
                       timeshareIndexes: list[int] | None = None) -> list[ICameraDevice]:
    profiles: Sequence[tuple[int, int, str]] = (
        frameProfiles
        if frameProfiles is not None
        else [(frameWidth, frameHeight, frameFourcc) for _ in cameraAddresses]
    )
    devices: list[ICameraDevice] = []
    resolvers = addressResolvers or [None] * len(cameraAddresses)
    for index, (address, (profileWidth, profileHeight, profileFourcc)) in enumerate(
        zip(cameraAddresses, profiles)
    ):
        devices.append(CameraFactory.createDevice(
            str(address), None,
            logger=logger,
            addressResolver=resolvers[index] if index < len(resolvers) else None,
            frameSource=FRAME_SOURCE_CAMERA,
            frameWidth=profileWidth,
            frameHeight=profileHeight,
            frameFourcc=profileFourcc,
            timeshareIndexes=timeshareIndexes,
        ))
    return devices


## @brief 构造运行期地址重解析回调；热插拔后按稳定身份重新定位当前OpenCV索引
#  @param binding 稳定身份绑定
#  @param fallbackAddress 开机解析出的地址，仅用于固定索引/路径类型回退
#  @return 地址重解析回调；无稳定身份时返回None
def buildCameraAddressResolver(binding: CameraBinding,
                               fallbackAddress: str,
                               identities: Mapping[int, str] | None = None,
                               imageLibrary: Any | None = None,
                               probeMax: int = DEFAULT_CAMERA_IDENTITY_PROBE_MAX,
                               locationCacheTtlSec: float = 1.0,
                               ) -> Callable[[], str] | None:
    identityType = binding.identityType
    if identityType in (
        IDENTITY_LOCATION_MISSING, IDENTITY_PNP_MISSING, IDENTITY_PATH_MISSING,
    ):
        def resolveMissing() -> str:
            if identityType == IDENTITY_PATH_MISSING and Path(binding.identity).exists():
                return binding.identity
            raise EdgeError(
                ErrorCode.CAPTURE,
                f"CAM{binding.cameraIndex} 绑定设备当前未接入: {binding.identity}",
            )
        return resolveMissing
    if identityType == "location":
        lastSignature: tuple[str, ...] = ()
        lastAddress: str = ""

        def resolveLocation() -> str:
            nonlocal lastSignature, lastAddress
            currentLocations = tuple(sorted(readUsbCameraLocations(
                cacheTtlSec=locationCacheTtlSec,
            )))
            identityKey = binding.identity.strip().lower()
            if identityKey not in currentLocations:
                raise EdgeError(
                    ErrorCode.CAPTURE,
                    f"CAM{binding.cameraIndex} 绑定USB位置当前不存在: {binding.identity}",
                )
            if currentLocations == lastSignature and lastAddress:
                return lastAddress
            locationMap = buildUsbLocationIndexMap(
                identities or {binding.cameraIndex: binding.identity},
                imageLibrary or loadImageLibrary(),
                probeMax,
                forceRefresh=True,
                cacheTtlSec=locationCacheTtlSec,
            )
            mappedAddress = locationMap.get(identityKey)
            if mappedAddress is None:
                raise EdgeError(
                    ErrorCode.CAPTURE,
                    f"CAM{binding.cameraIndex} 绑定USB位置当前无可用索引: {binding.identity}",
                )
            lastSignature = currentLocations
            lastAddress = mappedAddress
            return mappedAddress
        return resolveLocation
    if identityType == "pnp":
        def resolvePnp() -> str:
            return str(resolvePnpIdentityToIndex(
                binding.identity, int(fallbackAddress), forceRefresh=True,
            ))
        return resolvePnp
    return None

## @brief 懒加载cv2/numpy图像库；导入失败转配置错误
def loadImageLibrary() -> Any:
    try:
        ## 图像处理库是可选依赖，只能在函数体内导入
        import cv2  # type: ignore
    except ImportError as error:
        raise EdgeError(
            ErrorCode.CAPTURE, "未安装图像处理库 opencv-python, 无法确认摄像头可达",
        ) from error
    return cv2


## @brief 按左右两半拆分设备列表，构成每个 worker 的双路设备
#  @param devices 按相机索引排序的设备列表
#  @return 双路设备列表
def buildCameraPairs(devices: list[ICameraDevice]) -> list[tuple[ICameraDevice, ICameraDevice]]:
    half = len(devices) // DUAL_CAMERA_PAIR_SIZE
    return [(devices[index], devices[index + half]) for index in range(half)]


## @brief 判定最终采集模式
#  @param configuredMode 配置里的 capture_mode
#  @param indexCount camera_indices 的个数
#  @return single 或 dual
#  @raises EdgeError 索引个数越界、模式非法或无法两两配对时抛出，code=CONFIG
#  @note 各取值行为：
#        auto   —— 1 路走单摄；偶数路双摄（五五分前后配对）；奇数路（3 及以上）明确报错，
#                  不静默丢路，也不把某一路悄悄改成单摄。
#        dual   —— 强制双摄，要求偶数且至少 2 路；1 路或奇数路报错。
#        single —— 强制单摄，每个索引单独成一个单摄 worker（N 路即 N 个 worker），
#                  每台相机出一帧全景，不拼接，任何一路都不丢。
def resolveCaptureMode(configuredMode: str, indexCount: int) -> str:
    if configuredMode not in CAPTURE_MODES:
        raise EdgeError(ErrorCode.CONFIG, f"capture_mode 非法: {configuredMode}")
    if not MIN_CAMERA_INDEX_COUNT <= indexCount <= MAX_CAMERA_INDEX_COUNT:
        raise EdgeError(
            ErrorCode.CONFIG,
            f"camera_indices 个数应在 {MIN_CAMERA_INDEX_COUNT}~"
            f"{MAX_CAMERA_INDEX_COUNT} 之间, 实得 {indexCount}",
        )
    if configuredMode == CAPTURE_MODE_SINGLE:
        return CAPTURE_MODE_SINGLE
    if indexCount == SINGLE_CAMERA_INDEX_COUNT:
        if configuredMode == CAPTURE_MODE_DUAL:
            raise EdgeError(ErrorCode.CONFIG, "dual 模式至少需要 2 路相机索引")
        return CAPTURE_MODE_SINGLE
    if indexCount % 2 != 0:
        raise EdgeError(
            ErrorCode.CONFIG,
            f"{configuredMode} 模式下 {indexCount} 路相机索引无法两两配对; "
            "请改成偶数路, 或设 capture_mode = single",
        )
    return CAPTURE_MODE_DUAL


## @brief 计算采集线程数：单摄每个索引一组，双摄每两个索引一组
#  @param indexCount camera_indices 的个数
#  @param mode resolveCaptureMode 的结果
#  @return 采集线程数
def resolveGroupCount(indexCount: int, mode: str) -> int:
    if mode == CAPTURE_MODE_SINGLE:
        return indexCount
    return indexCount // 2


## @brief 按最终模式把设备列表切成每个 worker 一组
#  @param devices 按相机索引排序的设备列表
#  @param mode resolveCaptureMode 的结果
#  @return 设备组列表，单摄组 1 路、双摄组 2 路
def buildCameraGroups(devices: list[ICameraDevice],
                      mode: str) -> list[tuple[ICameraDevice, ...]]:
    groups: list[tuple[ICameraDevice, ...]] = []
    if mode == CAPTURE_MODE_SINGLE:
        for device in devices:
            groups.append((device,))
        return groups
    for left, right in buildCameraPairs(devices):
        groups.append((left, right))
    return groups


## @brief 把逐路光学配置归一成 8 个浮点值；单值广播成 8 份，缺项按 0 补齐
#  @param raw 配置原值，可能是逗号字符串、列表、元组或单个数字
#  @param key 配置键名，用于错误信息定位
#  @return 长度为 OPTICAL_VALUE_COUNT 的浮点列表，下标 = 物理路号 - 1
#  @raises EdgeError 取值非法或个数既不是 1 也不是 8 时抛出，code=CONFIG
def normalizeOpticalValues(raw: object, key: str) -> list[float]:
    if isinstance(raw, bool):
        raise EdgeError(ErrorCode.CONFIG, f"{key} 取值非法: {raw}")
    if isinstance(raw, (int, float)):
        values: list[object] = [raw]
    elif isinstance(raw, str):
        values = [part.strip() for part in raw.split(",") if part.strip()]
    elif isinstance(raw, (list, tuple)):
        values = list(raw)
    else:
        raise EdgeError(ErrorCode.CONFIG, f"{key} 取值非法: {raw}")
    if len(values) == 1:
        values = values * OPTICAL_VALUE_COUNT
    if len(values) != OPTICAL_VALUE_COUNT:
        raise EdgeError(
            ErrorCode.CONFIG,
            f"{key} 应为 1 个或 {OPTICAL_VALUE_COUNT} 个值，实际 {len(values)} 个",
        )
    result: list[float] = []
    for value in values:
        try:
            result.append(float(str(value)))
        except (TypeError, ValueError) as error:
            raise EdgeError(ErrorCode.CONFIG, f"{key} 取值非法: {value}") from error
    return result


## @brief 把配置里的 camera_indices 归一成整数列表
#  @param raw 配置读取到的原值，单路时是 int，多路时是 list
#  @return 相机索引列表
#  @raises EdgeError 取值非法时抛出，code=CONFIG
def normalizeCameraIndices(raw: object) -> list[int]:
    if isinstance(raw, bool):
        raise EdgeError(ErrorCode.CONFIG, f"camera_indices 取值非法: {raw}")
    if isinstance(raw, int):
        values: list[object] = [raw]
    elif isinstance(raw, (list, tuple)):
        values = list(raw)
    else:
        raise EdgeError(ErrorCode.CONFIG, f"camera_indices 取值非法: {raw}")
    indices: list[int] = []
    for value in values:
        if isinstance(value, bool) or not isinstance(value, int):
            raise EdgeError(ErrorCode.CONFIG, f"相机索引必须是整数: {value}")
        if value < 0:
            raise EdgeError(ErrorCode.CONFIG, f"相机索引不能为负: {value}")
        indices.append(value)
    return indices


## @brief 把配置里的多值项归一成字符串列表
#  @param raw 配置读取到的原值，单值时是 str，多值时是 list
#  @return 字符串列表
#  @raises EdgeError 取值非法时抛出，code=CONFIG
def normalizePathList(raw: object) -> list[str]:
    if isinstance(raw, str):
        return [raw]
    if isinstance(raw, (list, tuple)):
        values: list[str] = []
        for item in raw:
            if not isinstance(item, str):
                raise EdgeError(ErrorCode.CONFIG, f"目录配置项非法: {item}")
            values.append(item)
        return values
    raise EdgeError(ErrorCode.CONFIG, f"目录配置项非法: {raw}")


## @brief 把配置里的退避序列归一成秒数列表，元素逐个转成浮点数
#  @param raw 配置读取到的原值，单值或逗号切出的多值列表
#  @return 秒数列表，元素都是浮点数
#  @raises EdgeError 取值不是数值或为空时抛出，code=CONFIG
def normalizeBackoffSeq(raw: object) -> list[float]:
    if isinstance(raw, bool):
        raise EdgeError(ErrorCode.CONFIG, f"退避序列取值非法: {raw}")
    if isinstance(raw, (int, float)):
        items: list[object] = [raw]
    elif isinstance(raw, (list, tuple)) and raw:
        items = list(raw)
    else:
        raise EdgeError(ErrorCode.CONFIG, f"退避序列取值非法: {raw}")
    seconds: list[float] = []
    for item in items:
        if isinstance(item, bool) or not isinstance(item, (int, float)):
            raise EdgeError(ErrorCode.CONFIG, f"退避秒数必须是数值: {item}")
        seconds.append(float(item))
    return seconds


## @brief 让采集/识别目录数量与采集线程数一致，不足时按同类目录补齐
#  @param dirs 配置里解析好的目录列表
#  @param groupCount 实际采集线程数
#  @return 与线程数等长的目录列表
def fitSaveDirs(dirs: list[str], groupCount: int) -> list[str]:
    if len(dirs) >= groupCount:
        return dirs[:groupCount]
    fitted = list(dirs)
    base = Path(fitted[-1]).parent if fitted else Path(".")
    for index in range(len(fitted) + 1, groupCount + 1):
        fitted.append(str(base / f"w{index}"))
    return fitted


## @brief 把边缘机工程目录从模块搜索路径里摘掉
#  @return 无
#  @note 本目录下的 platform 包会遮蔽标准库的 platform 模块；
#        在本目录里启动时，图像处理库与数值计算库导入标准库 platform 会取到本包，
#        导致导入失败。摘掉本目录后，标准库与第三方库都能正常导入，
#        而 edge 包自身靠包路径定位，不依赖模块搜索路径。
def detachEdgeModuleDirFromSearchPath() -> None:
    currentDir = Path.cwd()
    kept: list[str] = []
    for item in sys.path:
        target = Path(item) if item else currentDir
        try:
            resolved = target.resolve()
        except OSError:
            ## 路径无法解析时退回原路径比较，保持与 EDGE_MODULE_DIR 的判定可用
            resolved = target
        if resolved == EDGE_MODULE_DIR:
            continue
        kept.append(item)
    sys.path[:] = kept


## @brief 相对路径的候选解析位置：运行时工作目录、边缘机工程目录、仓库根目录
#  @param rawPath 配置里写的相对路径
#  @return 候选绝对路径列表，按优先级排列
def configPathCandidates(rawPath: str) -> list[Path]:
    return [
        Path.cwd() / rawPath,
        EDGE_MODULE_DIR / rawPath,
        REPO_ROOT_DIR / rawPath,
    ]


## @brief 解析配置文件路径；绝对路径直接用，相对路径逐级查找
#  @param rawPath 配置文件路径
#  @return 解析后的配置文件绝对路径
#  @raises EdgeError 各级候选都找不到配置文件时抛出，code=CONFIG
def resolveConfigFilePath(rawPath: str) -> str:
    if not rawPath:
        raise EdgeError(
            ErrorCode.CONFIG, f"配置文件路径为空；请在 {CONFIG_FILE_HINT} 配置",
        )
    candidate = Path(rawPath)
    if candidate.is_absolute():
        if candidate.is_file():
            return str(candidate)
        raise EdgeError(
            ErrorCode.CONFIG,
            f"配置文件缺失: {rawPath}；请在 {CONFIG_FILE_HINT} 配置",
        )
    for option in configPathCandidates(rawPath):
        if option.is_file():
            return str(option)
    raise EdgeError(
        ErrorCode.CONFIG,
        f"配置文件缺失: {rawPath}；请在 {CONFIG_FILE_HINT} 配置",
    )


## @brief 解析配置里的路径；绝对路径直接用，相对路径逐级查找
#  @param rawPath 配置里写的路径
#  @return 解析后的绝对路径；各级都不存在时按边缘机工程目录给出待创建位置
#  @note 相对路径的三个候选位置依次是运行时工作目录、边缘机工程目录、仓库根目录
def resolveConfigPath(rawPath: str) -> str:
    if not rawPath:
        return rawPath
    candidate = Path(rawPath)
    if candidate.is_absolute():
        return str(candidate)
    for option in configPathCandidates(rawPath):
        if option.exists():
            return str(option)
    ## 各级候选都不存在时按边缘机工程目录给出位置，运行目录由装配阶段创建
    return str(EDGE_MODULE_DIR / rawPath)


## @brief 创建运行期目录；日志目录、采集目录与识别目录逐项建好
#  @param logDir 日志目录
#  @param captureDirs 采集目录列表
#  @param recognitionDirs 识别目录列表
#  @return 无
#  @raises EdgeError 目录创建失败时抛出，code=CONFIG
def ensureRuntimeDirs(logDir: str, captureDirs: list[str],
                       recognitionDirs: list[str]) -> None:
    for rawPath in [logDir, *captureDirs, *recognitionDirs]:
        if not rawPath:
            continue
        try:
            Path(rawPath).mkdir(parents=True, exist_ok=True)
        except OSError as error:
            raise EdgeError(
                ErrorCode.CONFIG, f"运行目录创建失败: {rawPath}",
            ) from error


## @brief 采集布局：配置解析出的目录、相机索引与最终采集模式；只读不改运行期状态
@dataclass
class CaptureLayout:
    ## @brief 日志目录
    logDir: str
    ## @brief 与采集线程数等长的采集目录
    captureDirs: list[str]
    ## @brief 与采集线程数等长的识别目录
    recognitionDirs: list[str]
    ## @brief 相机索引列表
    cameraIndices: list[int]
    ## @brief 配置里的 capture_mode 原值
    captureMode: str
    ## @brief 判定后的最终采集模式：single 或 dual
    resolvedMode: str


## @brief 运行基础设施：日志器单例、套接字与单帧字节上限
@dataclass
class Infrastructure:
    ## @brief 日志器单例
    logManager: LogManager
    ## @brief 套接字
    socket: ISocket
    ## @brief 单帧字节上限
    maxFrameSize: int
    ## @brief 出网单帧安全阈值字节数（配置注入）
    safeFrameLimitBytes: int | None = None


## @brief 识别装配输入：相机设备与分组、三个句柄与汇总策略
@dataclass
class RecognitionInputs:
    ## @brief 按相机索引排序的设备列表
    cameraDevices: list[ICameraDevice]
    ## @brief 按最终模式切好的设备组
    cameraPairs: list[tuple[ICameraDevice, ...]]
    ## @brief 摄像头状态句柄
    cameraStatus: CameraStatusHandle
    ## @brief 采集触发句柄
    captureTrigger: CaptureTrigger
    ## @brief 识别能力句柄
    recognitionCapability: RecognitionCapability
    ## @brief 进程启动时刻（单调时钟秒）
    startedAt: float
    ## @brief 汇总去重策略：first=保留首条；best_confidence=同货位取高置信度
    dedupStrategy: str = DEFAULT_DEDUP_STRATEGY


## @brief 读采集布局：目录、相机索引、采集模式，判定最终模式并把目录补足到线程数
#  @param config 配置读取门面（注入）
#  @return 解析好的采集布局
#  @raises EdgeError 采集模式非法或索引个数越界时抛出，code=CONFIG
def readCaptureLayout(config: IConfig) -> CaptureLayout:
    logDir = resolveConfigPath(str(config.get("log", "dir")))
    configuredCaptureDirs = [
        resolveConfigPath(item)
        for item in normalizePathList(config.get("usb", "save_dirs"))
    ]
    configuredRecognitionDirs = [
        resolveConfigPath(item)
        for item in normalizePathList(config.get("recognition", "save_dirs"))
    ]
    ## 相机配置：索引、层模式与采集模式决定单摄/双摄分组
    cameraIndices = normalizeCameraIndices(config.get("usb", CAMERA_INDICES_KEY))
    layerMode = str(config.get("usb", LAYER_MODE_KEY, default=LAYER_MODE_MULTI))
    if layerMode not in LAYER_MODES:
        raise EdgeError(ErrorCode.CONFIG, f"layer_mode 非法: {layerMode}")
    if layerMode == LAYER_MODE_SINGLE:
        ## 工装单层测试：只取前 2 路相机，强制构成 1 个双摄 worker
        ## 其余链路（周期帧 / 识别 / 聚合）一字不动
        cameraIndices = cameraIndices[:DUAL_CAMERA_PAIR_SIZE]
    captureMode = str(config.get(
        "usb", CAPTURE_MODE_KEY, default=CAPTURE_MODE_AUTO,
    ))
    resolvedMode = resolveCaptureMode(captureMode, len(cameraIndices))
    groupCount = resolveGroupCount(len(cameraIndices), resolvedMode)
    captureDirs = fitSaveDirs(configuredCaptureDirs, groupCount)
    recognitionDirs = fitSaveDirs(configuredRecognitionDirs, groupCount)
    ## 存图开关：关闭时把对应目录置空串，下游靠 bool(saveDir) 自动跳过落盘与滚动删旧。
    ## 缺键时按生产口径关闭；显式 true 才开启落盘。
    if not flagEnabled(config.get("usb", SAVE_FRAMES_KEY, default=False)):
        captureDirs = [""] * len(captureDirs)
    ## 色环主链不落盘拼接全景；识别目录作为worker目录保留，供controller按路登记结果
    return CaptureLayout(
        logDir=logDir,
        captureDirs=captureDirs,
        recognitionDirs=recognitionDirs,
        cameraIndices=cameraIndices,
        captureMode=captureMode,
        resolvedMode=resolvedMode,
    )


## @brief 建运行基础设施：建好运行目录，创建日志器单例与套接字，读出单帧字节上限
#  @param config 配置读取门面（注入）
#  @param layout 已解析的采集布局
#  @return 日志器、套接字与帧长上限
def buildInfrastructure(config: IConfig, layout: CaptureLayout) -> Infrastructure:
    ensureRuntimeDirs(layout.logDir, layout.captureDirs, layout.recognitionDirs)
    logManager = LogManager.instance(
        layout.logDir,
        readInt(config, "log", "max_file_size"),
        readInt(config, "log", "mode"),
        readFloat(config, "log", "disk_free_threshold"),
        readFloat(config, "log", "queue_poll_sec"),
        diskFreeRatio=diskFreeRatio(layout.captureDirs + layout.recognitionDirs),
        retainAll=flagEnabled(config.get(
            "log", LOG_RETAIN_ALL_KEY, default=DEFAULT_LOG_RETAIN_ALL,
        )),
        maxRetainedFiles=readInt(
            config, "log", LOG_MAX_RETAINED_FILES_KEY,
            default=DEFAULT_LOG_MAX_RETAINED_FILES,
        ),
    )
    socket: ISocket = TcpSocket(
        str(config.get("tcp", "host")),
        readInt(config, "tcp", "port"),
        readFloat(config, "tcp", "connect_timeout_sec"),
        readFloat(config, "tcp", "recv_timeout_sec"),
    )
    maxFrameSize = readInt(config, "tcp", "max_frame_size")
    safeFrameLimitBytes = readInt(
        config, "tcp", "safe_frame_limit_bytes", default=maxFrameSize // 2,
    )
    return Infrastructure(
        logManager=logManager, socket=socket, maxFrameSize=maxFrameSize,
        safeFrameLimitBytes=safeFrameLimitBytes,
    )


## @brief 备识别装配输入：建相机设备与三个句柄，切分设备组并读取识别配置
#  @param config 配置读取门面（注入）
#  @param layout 已解析的采集布局
#  @param infra 运行基础设施
#  @return 识别侧装配输入
def readCameraFrameProfile(config: IConfig, cameraIndex: int,
                           defaultWidth: int, defaultHeight: int) -> tuple[int, int, str]:
    width = int(config.get(
        "usb", f"{FRAME_WIDTH_KEY}_{cameraIndex}", default=defaultWidth,
    ))
    height = int(config.get(
        "usb", f"{FRAME_HEIGHT_KEY}_{cameraIndex}", default=defaultHeight,
    ))
    fourcc = str(config.get(
        "usb", f"{FRAME_FOURCC_KEY}_{cameraIndex}", default="",
    )).strip()
    return (max(0, width), max(0, height), fourcc)


## @brief 装配识别引擎的全部输入：三表装载、worker分组、聚合参数
def buildRecognitionInputs(config: IConfig, layout: CaptureLayout,
                           infra: Infrastructure) -> RecognitionInputs:
    ## 采集分辨率：逐路键优先，缺失时回退全局 0（相机驱动默认档）
    frameWidth = int(config.get("usb", FRAME_WIDTH_KEY, default=0))
    frameHeight = int(config.get("usb", FRAME_HEIGHT_KEY, default=0))
    frameProfiles = [
        readCameraFrameProfile(config, index, frameWidth, frameHeight)
        for index in layout.cameraIndices
    ]
    infra.logManager.info(
        MODULE_NAME,
        "采集分辨率请求: " + ", ".join(
            f"CAM{index}={width}x{height}/{fourcc or '默认'}"
            for index, (width, height, fourcc) in zip(
                layout.cameraIndices, frameProfiles,
            )
        ),
    )
    identityConfig: dict[str, object] = {}
    for cameraIndex in range(1, len(layout.cameraIndices) + 1):
        key = f"{CAMERA_IDENTITY_KEY_PREFIX}{cameraIndex}"
        identityConfig[key] = str(config.get("usb", key, default="")).strip()
    probeMaxRaw = config.get("usb", CAMERA_IDENTITY_PROBE_MAX_KEY, default="")
    if str(probeMaxRaw).strip():
        identityConfig[CAMERA_IDENTITY_PROBE_MAX_KEY] = probeMaxRaw
    identities = readCameraIdentities(identityConfig, len(layout.cameraIndices))
    imageLibrary = loadImageLibrary()
    bindings = resolveCameraBindings(
        layout.cameraIndices, identities, imageLibrary, identityConfig,
    )
    cameraAddresses = bindingAddresses(bindings)
    infra.logManager.info(
        MODULE_NAME,
        "摄像头稳定绑定: " + bindingSummary(bindings),
    )
    addressResolvers = [
        buildCameraAddressResolver(
            binding, address, identities, imageLibrary,
            readIdentityProbeMax(identityConfig),
            readFloat(
                config, "usb", USB_LOCATION_CACHE_TTL_KEY,
                default=DEFAULT_USB_LOCATION_CACHE_TTL_SEC,
            ),
        )
        for binding, address in zip(bindings, cameraAddresses)
    ]
    ## 分时轮转开关：Windows=常驻graph串行Run/Stop；Linux/RK3588=按轮开合V4L2分时。
    #  只给实际绑定且设备在位的索引建分时服务，读帧串行保住1080p同HUB多路
    timeshareIndexes: list[int] = []
    if readInt(config, "usb", "timeshare_mode", default=1) == 1:
        ## 兼容两种绑定地址：Windows纯数字索引('1')、Linux路径绑定('/dev/video74')
        boundIndexSet: set[int] = set()
        for addr in cameraAddresses:
            text = str(addr).strip()
            if text.isdigit():
                boundIndexSet.add(int(text))
            elif text.startswith("/dev/video"):
                suffix = text[len("/dev/video"):]
                if suffix.isdigit():
                    boundIndexSet.add(int(suffix))
        boundIndexes = sorted(boundIndexSet)
        if WINDOWS_DSHOW_TIMESHARE:
            presentIndexes = _probeDshowIndexes(imageLibrary, boundIndexes)
            timeshareIndexes = presentIndexes
            if timeshareIndexes:
                infra.logManager.info(
                    MODULE_NAME,
                    f"Windows分时轮转已启用：DSHOW索引{timeshareIndexes}，"
                    "常驻graph串行Run/Stop",
                )
        elif LINUX_V4L2_TIMESHARE:
            ## Linux按/dev/videoN节点在位过滤，不做cv2试开探测（避免与server启动验证重复抢设备）
            timeshareIndexes = [
                index for index in boundIndexes
                if Path(f"/dev/video{index}").exists()
            ]
            if timeshareIndexes:
                infra.logManager.info(
                    MODULE_NAME,
                    f"Linux分时轮转已启用：V4L2索引{timeshareIndexes}，"
                    "按轮开合串行取帧",
                )
    cameraDevices = buildCameraDevices(
        cameraAddresses, infra.logManager,
        frameWidth=frameWidth, frameHeight=frameHeight,
        frameProfiles=frameProfiles,
        addressResolvers=addressResolvers,
        timeshareIndexes=timeshareIndexes,
    )
    cameraStatus = CameraStatusHandle()
    captureTrigger = CaptureTrigger()
    recognitionCapability = RecognitionCapability()
    startedAt = monotonic()
    cameraPairs = buildCameraGroups(cameraDevices, layout.resolvedMode)
    if not cameraPairs:
        recognitionCapability.markUnavailable()
    dedupStrategy = str(config.get(
        "recognition", DEDUP_STRATEGY_KEY, default=DEFAULT_DEDUP_STRATEGY,
    ))
    if dedupStrategy not in DEDUP_STRATEGIES:
        raise EdgeError(ErrorCode.CONFIG, f"去重策略非法: {dedupStrategy}")
    return RecognitionInputs(
        cameraDevices=cameraDevices,
        cameraPairs=cameraPairs,
        cameraStatus=cameraStatus,
        captureTrigger=captureTrigger,
        recognitionCapability=recognitionCapability,
        startedAt=startedAt,
        dedupStrategy=dedupStrategy,
    )


## @brief 装配 ROI 色带识别引擎；生产代码只允许色带 ROI 一种算法
#  @param config 配置读取门面（注入）
#  @param infra 运行基础设施
#  @param inputs 识别侧装配输入（保留签名兼容，当前不参与色带引擎构造）
#  @return 识别引擎实例
def buildRecognitionEngine(config: IConfig, infra: Infrastructure,
                           inputs: RecognitionInputs) -> IRecognitionEngine:
    ## 生产采用ROI色带识别：按唯一ROI识别色环反查mapping，三态输出
    ## 扫描参数来自[recognition]配置，缺省用引擎默认值
    scanWindow = readInt(config, "recognition", "color_band_scan_window", 10)
    scanStep = readInt(config, "recognition", "color_band_scan_step", 2)
    graySatRatio = readFloat(config, "recognition", "color_band_gray_sat_ratio", 0.80)
    ## 黑底排除阈值按配置注入：哑光黑底反光S可达50~55，真色标最低约73，抬到60留出裕度
    lowS = readInt(config, "recognition", "color_band_low_s", 60)
    graySatHardMax = readInt(config, "recognition", "color_band_gray_sat_hard_max", 60)
    ## 放错结构判据色段置信度下限：排除黑底低置信噪声凑数，真色标0.9+不受影响
    minStructureConfidence = readFloat(
        config, "recognition", "color_band_min_structure_confidence", 0.30,
    )
    configDir = str(config.get(
        "recognition", COLOR_RING_CONFIG_DIR_KEY,
        default=DEFAULT_COLOR_RING_CONFIG_DIR,
    ))
    return ColorBandEngine(
        configDir=resolveConfigPath(configDir),
        logger=infra.logManager,
        scanWindow=scanWindow,
        scanStep=scanStep,
        graySatRatio=graySatRatio,
        lowS=lowS,
        graySatHardMax=graySatHardMax,
        minStructureConfidence=minStructureConfidence,
    )


## @brief 收口构造装配参数；配置里剩余的运行参数仍在本函数的构造表达式中按原顺序读取
#  @param config 配置读取门面（注入）
#  @param layout 已解析的采集布局
#  @param infra 运行基础设施
#  @param inputs 识别侧装配输入
#  @return 装配参数集合
def assembleParts(config: IConfig, layout: CaptureLayout,
                  infra: Infrastructure, inputs: RecognitionInputs) -> AssemblyParts:
    frameSender = buildFrameSender(TcpComm(
        infra.socket, infra.maxFrameSize, infra.logManager, infra.safeFrameLimitBytes,
    ))
    return AssemblyParts(
        logger=infra.logManager,
        socket=infra.socket,
        cameraPairs=inputs.cameraPairs,
        captureDirs=layout.captureDirs,
        recognitionDirs=layout.recognitionDirs,
        engine=buildRecognitionEngine(config, infra, inputs),
        rollThreshold=readFloat(config, "usb", "roll_threshold"),
        usageRatio=diskUsageRatio(layout.captureDirs + layout.recognitionDirs),
        clock=defaultStamp,
        dedupStrategy=inputs.dedupStrategy,
        backoffSeq=normalizeBackoffSeq(config.get("tcp", "backoff_seq")),
        maxFrameSize=infra.maxFrameSize,
        safeFrameLimitBytes=infra.safeFrameLimitBytes,
        heartIntervalSec=readFloat(config, "tcp", "heart_interval_sec"),
        buildHeartbeat=buildPeriodicFrame(
            inputs.cameraStatus.readStatus, inputs.startedAt, SOFTWARE_VERSION,
        ),
        asyncHandlers=buildAsyncHandlers(
            inputs.captureTrigger, inputs.recognitionCapability, ackSender=frameSender,
        ),
        failureFrameBuilder=lambda workerId, exception: {
            "type": "error", "workerId": workerId, "message": str(exception),
        },
        frameSender=frameSender,
        linkStarter=startTcpLink,
        logStarter=infra.logManager.start,
        logStopper=infra.logManager.stop,
        cameraIndices=layout.cameraIndices,
        cameraDevices=inputs.cameraDevices,
        focusMode=str(config.get("usb", "focus_mode")),
        focusPositions=normalizeOpticalValues(
            config.get("usb", FOCUS_POSITIONS_KEY, default=0.0), FOCUS_POSITIONS_KEY,
        ),
        zoomPositions=normalizeOpticalValues(
            config.get("usb", ZOOM_POSITIONS_KEY, default=0.0), ZOOM_POSITIONS_KEY,
        ),
        focusStableMs=readInt(config, "usb", FOCUS_STABLE_MS_KEY, default=200),
        captureTrigger=inputs.captureTrigger,
        cameraStatus=inputs.cameraStatus,
        recognitionCapability=inputs.recognitionCapability,
        aggregationTimeoutSec=readFloat(
            config, "recognition", "aggregation_timeout_sec",
            default=DEFAULT_AGGREGATION_TIMEOUT_SEC,
        ),
        captureMode=layout.captureMode,
        resolvedCaptureMode=layout.resolvedMode,
        usbLocationCacheTtlSec=readFloat(
            config, "usb", USB_LOCATION_CACHE_TTL_KEY,
            default=DEFAULT_USB_LOCATION_CACHE_TTL_SEC,
        ),
        cameraProbeIntervalSec=readFloat(
            config, "usb", CAMERA_PROBE_INTERVAL_KEY,
            default=DEFAULT_CAMERA_PROBE_INTERVAL_SEC,
        ),
        probeReadFrameDuringCapture=flagEnabled(config.get(
            "usb", PROBE_READ_FRAME_DURING_CAPTURE_KEY, default=False,
        )),
    )


## @brief 从 config.ini 读取参数并构造默认装配；相机模式、帧来源、ROI 归属都由此配置驱动
#  @param configPath 配置文件路径
#  @return 装配参数集合
def defaultParts(configPath: str = DEFAULT_CONFIG_PATH) -> AssemblyParts:
    ## 装配顺序固定：解析配置 → 读采集布局 → 建运行基础设施 → 备识别输入 → 收口构造
    ## 先摘掉工程目录，避免本目录下的 platform 包遮蔽标准库模块
    detachEdgeModuleDirFromSearchPath()
    resolvedConfigPath = resolveConfigFilePath(configPath)
    config: IConfig = IniConfigManager.instance(resolvedConfigPath)
    layout = readCaptureLayout(config)
    infra = buildInfrastructure(config, layout)
    if isinstance(config, IniConfigManager):
        ## 日志器在 buildInfrastructure 才创建，此刻注入以补记此前所有默认值提示
        config.setLogger(infra.logManager)
    inputs = buildRecognitionInputs(config, layout, infra)
    return assembleParts(config, layout, infra, inputs)
