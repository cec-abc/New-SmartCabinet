"""Linux/RK3588 V4L2 分时轮转采集后端：按轮开合 + 串行取帧，Windows 版镜像实现。

仅在 Linux 下启用（LINUX_V4L2_TIMESHARE），Windows 恒走 DirectShow 分时模块。
同一时刻只让一路相机推流，抓到首帧立即释放让出 USB 等时带宽，从而在
1080p 硬约束下让同 HUB 多路都能取到完整分辨率帧；与 Windows 版的差异仅在
常驻服务为 Python 脚本（v4l2_timeshare_server.py，按轮开合设备），
协议与 ds_timeshare_server.exe 逐字对齐。

实现方式为注入式虚拟采集句柄（V4l2TimeshareCapture）：
- read() 通过全局串行锁向常驻服务发 F <idx>，拿回 MJPG 帧并解码成 BGR ndarray，
  直接兼容 CameraDevice.grabDeviceFrame 的 imencode 流程，上层零改动。
- 常驻服务子进程在首次取帧时懒启动，跨请求复用，进程退出前发 Q 清理。
- 刻意不复用 Windows 会话类：Windows 路径已充分验证，独立成文件隔离风险。
"""
from __future__ import annotations

import os
import subprocess
from pathlib import Path
from threading import Lock
from time import sleep

## @file edge/modules/usb/v4l2_timeshare_backend.py
## @brief Linux V4L2 分时轮转后端；虚拟句柄与常驻 Python 服务，Windows 版镜像
## @author 袁燕

## @brief 平台宏：仅 Linux/RK3588 启用 V4L2 分时轮转；Windows 走 DirectShow 模块
LINUX_V4L2_TIMESHARE: bool = (os.name != "nt")

## @brief 常驻服务C版可执行文件名（常驻fd+STREAMON/OFF；同目录，板端gcc编译产物）
SERVER_BIN_NAME: str = "v4l2_timeshare_server"
## @brief 服务启动等待 READY 的最大读取行数
READY_MAX_LINES: int = 80
## @brief 单帧最大字节数（2MB，与服务端 MAX_FRAME_BYTES 对齐）
MAX_FRAME_BYTES: int = 2 * 1024 * 1024
## @brief 分时服务默认采集分辨率；设备未指定分辨率时使用
DEFAULT_TIMESHARE_WIDTH: int = 1920
DEFAULT_TIMESHARE_HEIGHT: int = 1080
## @brief 重启服务前等待设备节点恢复的最长秒数
RESTART_WAIT_SEC: float = 10.0
## @brief 日志模块名
MODULE_NAME: str = "V4l2Timeshare"

## @brief 全局锁：仅保护会话字典的并发创建/关闭，不再串行取帧
_SESSION_LOCK: Lock = Lock()
## @brief USB根控制器目录前缀；sysfs形如 platform/fc800000.usb/usb1/1-1/...
USB_BUS_PREFIX: str = "/usb"
## @brief 无法识别根控制器时的默认域名（退化为单域串行，保证零回归）
DEFAULT_DOMAIN: str = "default"


## @brief 按 /dev/videoN 的sysfs路径解析所属USB根控制器，作为分时域键
#  @details 同一根控制器下所有HUB端口共享480M等时带宽，必须串行；不同根控制器
#            (如usb1与usb2/usb6)带宽独立，可各自起一个常驻server并行取帧。
#            sysfs真实路径形如 .../fc800000.usb/usb1/1-1/1-1.3/...，取首个/usbN。
#  @param index /dev/videoN 的N
#  @return 域名（如 'usb1'）；路径不可读或找不到时返回 DEFAULT_DOMAIN
def resolveVideoDomain(index: int) -> str:
    link = Path(f"/sys/class/video4linux/video{index}/device")
    try:
        path = str(link.resolve(strict=True)).replace("\\", "/")
    except (OSError, RuntimeError):
        return DEFAULT_DOMAIN
    pos = path.find(USB_BUS_PREFIX)
    if pos < 0:
        return DEFAULT_DOMAIN
    rest = path[pos + len(USB_BUS_PREFIX):]
    digits = ""
    for ch in rest:
        if ch.isdigit():
            digits += ch
        else:
            break
    return f"usb{digits}" if digits else DEFAULT_DOMAIN


## @brief 一个分时域的常驻server进程封装：
## @brief #        持有子进程与域内串行锁，grab按轮取帧，close收口子进程
class _TimeshareSession:
    ## @brief 常驻 V4L2 分时服务会话，进程内单例，懒启动
    #  @param scriptPath 常驻服务脚本路径
    #  @param width 采集宽
    #  @param height 采集高
    #  @param indexes 需要服务的 /dev/videoN 索引列表
    def __init__(self, serverPath: Path, width: int, height: int,
                 indexes: list[int]) -> None:
        self._serverPath: Path = serverPath
        self._width: int = width
        self._height: int = height
        self._indexes: list[int] = sorted(set(indexes))
        self._proc: subprocess.Popen[bytes] | None = None
        self._ready: bool = False
        ## @brief 域内串行锁：同一域内同一时刻只有一路推流；不同域各自一把锁可并行
        self._lock: Lock = Lock()

    ## @brief 确保常驻服务已启动并就绪；已运行则直接复用
    #  @return 常驻服务子进程
    def _ensureStarted(self) -> subprocess.Popen[bytes]:
        if self._proc is not None and self._ready and self._proc.poll() is None:
            return self._proc
        idxArg = ",".join(str(i) for i in self._indexes)
        ## 只用C版常驻服务(常驻fd+STREAMON/OFF)：缺失时明确报错引导编译，
        #  不做静默回退——板端部署顺序固定为"编译C版再启动生产"
        binPath = self._serverPath
        if not (binPath.is_file() and os.access(binPath, os.X_OK)):
            raise FileNotFoundError(
                f"分时服务C版缺失: {binPath}；请在板端执行 "
                f"gcc -O2 -o {SERVER_BIN_NAME} v4l2_timeshare/v4l2_timeshare_server.c 编译",
            )
        command = [str(binPath), idxArg, str(self._width), str(self._height)]
        proc = subprocess.Popen(
            command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        for _ in range(READY_MAX_LINES):
            line = proc.stderr.readline().decode("utf-8", errors="replace") if proc.stderr else ""
            if not line:
                break
            if "READY" in line:
                self._proc = proc
                self._ready = True
                return proc
            if "BUILD_FAIL" in line:
                proc.kill()
                raise RuntimeError(f"分时服务建图失败: {line.strip()}")
        proc.kill()
        raise RuntimeError("分时服务启动超时，未收到 READY")

    ## @brief 杀掉并重启常驻服务；server 卡死/管道失效时用于进程级自愈
    #  @return 新启动的常驻服务子进程
    def _restart(self) -> subprocess.Popen[bytes]:
        proc = self._proc
        self._proc = None
        self._ready = False
        if proc is not None:
            try:
                proc.kill()
                proc.wait(timeout=2)
            except Exception:
                pass
        ## 服务启动时自行校验设备在位，这里不额外等枚举；重启短暂退避避免忙旋
        sleep(0.5)
        return self._ensureStarted()

    ## @brief 加全局锁串行取一帧，返回 MJPG/JPEG 字节；server 卡死时自动重启自愈一次
    #  @param index 目标 /dev/videoN 索引
    #  @return JPEG帧字节
    def grab(self, index: int) -> bytes:
        with self._lock:
            for attempt in range(2):
                proc = self._ensureStarted()
                assert proc.stdin is not None and proc.stdout is not None
                try:
                    proc.stdin.write(f"F {index}\n".encode("ascii"))
                    proc.stdin.flush()
                    header = proc.stdout.readline().decode("ascii", errors="replace").strip()
                    if not header.startswith("OK "):
                        raise RuntimeError(f"分时取帧失败 idx={index}: {header}")
                    length = int(header.split()[1])
                    if length <= 0 or length > MAX_FRAME_BYTES:
                        raise RuntimeError(f"分时帧长度非法 idx={index}: {length}")
                    data = b""
                    while len(data) < length:
                        chunk = proc.stdout.read(length - len(data))
                        if not chunk:
                            raise RuntimeError(f"分时帧读取中断 idx={index}")
                        data += chunk
                    return data
                except (OSError, RuntimeError, ValueError):
                    if attempt == 0:
                        ## 管道失效/空响应多为server卡死，重启进程后重试一次
                        self._restart()
                        continue
                    raise
        ## 循环必然以 return 或 raise 结束；显式抛错满足静态检查的返回完整性
        raise RuntimeError("分时取帧异常退出")

    ## @brief 关闭常驻服务子进程；重复调用安全
    #  @return 无
    def close(self) -> None:
        with self._lock:
            proc = self._proc
            self._proc = None
            self._ready = False
            if proc is not None and proc.poll() is None:
                try:
                    assert proc.stdin is not None
                    proc.stdin.write(b"Q\n")
                    proc.stdin.flush()
                    proc.wait(timeout=3)
                except Exception:
                    proc.kill()


## @brief 进程内分时会话表：按USB根控制器域名分域，每域一个常驻服务进程
_SESSIONS: dict[str, _TimeshareSession] = {}


## @brief 获取目标索引所属域的分时会话；首次调用懒构造，并发安全
#  @details 同一域(同USB根控制器)共用一个常驻server串行取帧；不同域各自独立server
#           可并行。传入的 indexes 为全量在位索引，按域筛选出本域子集交给server。
#  @param width 采集宽
#  @param height 采集高
#  @param indexes 需要服务的全量 /dev/videoN 索引列表
#  @param index 目标索引；决定返回哪个域的会话（默认取 indexes 首个）
#  @return 目标索引所属域的分时会话
def getSession(width: int, height: int, indexes: list[int],
               index: int | None = None) -> _TimeshareSession:
    target = index if index is not None else (indexes[0] if indexes else 0)
    domain = resolveVideoDomain(target)
    ## 并发首次调用需持全局锁建域会话，避免多个线程各自启动常驻服务抢占摄像头
    with _SESSION_LOCK:
        session = _SESSIONS.get(domain)
        if session is None:
            serverPath = Path(__file__).resolve().parent / SERVER_BIN_NAME
            domainIndexes = [
                i for i in indexes if resolveVideoDomain(i) == domain
            ] or [target]
            session = _TimeshareSession(serverPath, width, height, domainIndexes)
            _SESSIONS[domain] = session
        return session


## @brief 注入CameraDevice的虚拟采集句柄：readJpeg直透server的JPEG，
## @brief #        省去解码-重编码往返；isOpened恒真、release不关停常驻服务
class V4l2TimeshareCapture:
    ## @brief 注入到 CameraDevice._capture 的虚拟采集句柄；read() 走分时串行取帧
    #  @note 不实现 set()：对焦/变焦在 CameraDevice._setCameraControlProperty 中识别
    #        isTimeshare 标记后改走临时 cv2 句柄；本服务按轮开合设备、不常驻句柄，
    #        临时句柄在两次抓帧间隙可安全共存
    isTimeshare: bool = True

    #  @param index 本句柄对应的 /dev/videoN 索引
    #  @param indexes 常驻服务需要服务的索引列表
    #  @param width 采集宽
    #  @param height 采集高
    #  @param session 会话注入；None 时用进程内单例（生产口径），
    #          显式注入供互操作验证与将来多域并行复用
    def __init__(self, index: int, indexes: list[int], width: int, height: int,
                 session: _TimeshareSession | None = None) -> None:
        self._index: int = index
        self._indexes: list[int] = indexes
        self._width: int = width
        self._height: int = height
        self._session: _TimeshareSession | None = session

    ## @brief 虚拟句柄恒为已打开
    #  @return True
    def isOpened(self) -> bool:
        return True

    ## @brief 分时取一帧的原始JPEG字节；上层直传省去解码-重编码往返
    #  @return (是否取到帧, JPEG字节或None)
    def readJpeg(self) -> tuple[bool, bytes | None]:
        session = (
            self._session
            if self._session is not None
            else getSession(self._width, self._height, self._indexes, self._index)
        )
        jpeg = session.grab(self._index)
        return (True, jpeg) if jpeg else (False, None)

    ## @brief 单路句柄释放不关停常驻服务，跨请求复用
    #  @return 无
    def release(self) -> None:
        return
