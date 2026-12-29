"""Windows 分时轮转采集后端：DirectShow 常驻 graph + Run/Stop 串行取帧。

仅在 Windows 下启用（WINDOWS_DSHOW_TIMESHARE），Linux/麒麟恒不走本模块。
同一时刻只让一路 1080p 推流，取到首帧后立即 Stop 让出 USB 等时带宽，
从而在 1920x1080 硬约束下让同 HUB 多路都能取到完整分辨率帧。

实现方式为注入式虚拟采集句柄（DshowTimeshareCapture）：
- read() 通过全局串行锁向常驻服务发 F <idx>，拿回 MJPG 帧并解码成 BGR ndarray，
  直接兼容 CameraDevice.grabDeviceFrame 的 imencode 流程，上层零改动。
- 常驻服务子进程在首次取帧时懒启动，跨请求复用，进程退出前发 Q 清理。
"""
from __future__ import annotations

import os
import subprocess
from pathlib import Path
from threading import Lock
from time import monotonic, sleep
from typing import Any

## @brief 平台宏：仅 Windows 启用 DirectShow 分时轮转；Linux/麒麟走 V4L2 其它方案
WINDOWS_DSHOW_TIMESHARE: bool = (os.name == "nt")

## @brief 常驻服务可执行文件名（与源码同目录）
SERVER_EXE_NAME: str = "ds_timeshare_server.exe"
## @brief 服务启动等待 READY 的最大读取行数
READY_MAX_LINES: int = 80
## @brief 单帧最大字节数（2MB，与 C++ 侧 MAX_BYTES 对齐）
MAX_FRAME_BYTES: int = 2 * 1024 * 1024
## @brief 分时服务默认采集分辨率；设备未指定分辨率时使用
DEFAULT_TIMESHARE_WIDTH: int = 1920
DEFAULT_TIMESHARE_HEIGHT: int = 1080
## @brief DirectShow 枚举工具，重启服务前确认所有目标索引已恢复在位
DSHOW_ENUM_EXE: Path = (
    Path(__file__).resolve().parents[2] / "tools" / "dshow_enum" / "enum_dshow.exe"
)
## @brief 重启服务前等待设备瞬断恢复的最长秒数
RESTART_WAIT_SEC: float = 10.0
## @brief 日志模块名
MODULE_NAME: str = "DshowTimeshare"

## @brief 全局串行锁：保证同一时刻只有一路在 Run/Stop 推流
_SESSION_LOCK: Lock = Lock()


class _TimeshareSession:
    ## @brief 常驻 DirectShow 分时服务会话，进程内单例，懒启动
    #  @param exePath 常驻服务可执行文件路径
    #  @param width 采集宽
    #  @param height 采集高
    #  @param indexes 需要建常驻graph的DSHOW索引列表
    def __init__(self, exePath: Path, width: int, height: int,
                 indexes: list[int]) -> None:
        self._exePath: Path = exePath
        self._width: int = width
        self._height: int = height
        self._indexes: list[int] = sorted(set(indexes))
        self._proc: subprocess.Popen[bytes] | None = None
        self._ready: bool = False

    ## @brief 确保常驻服务已启动并就绪；已运行则直接复用
    #  @return 常驻服务子进程
    def _ensureStarted(self) -> subprocess.Popen[bytes]:
        if self._proc is not None and self._ready and self._proc.poll() is None:
            return self._proc
        if not self._exePath.is_file():
            raise FileNotFoundError(f"分时服务不存在: {self._exePath}")
        idxArg = ",".join(str(i) for i in self._indexes)
        proc = subprocess.Popen(
            [str(self._exePath), idxArg, str(self._width), str(self._height)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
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

    ## @brief 等待所有目标DSHOW索引在枚举中恢复在位，避免设备瞬断期间重启导致索引错位绑定
    #  @return 全部在位返回 True，超时返回 False
    def _waitIndexesPresent(self) -> bool:
        deadline = monotonic() + RESTART_WAIT_SEC
        while monotonic() < deadline:
            try:
                out = subprocess.check_output(
                    [str(DSHOW_ENUM_EXE)], text=True, timeout=5,
                )
                present: set[int] = set()
                for line in out.splitlines():
                    if line.startswith("DSHOW="):
                        present.add(int(line.split("=")[1].split("|")[0]))
                if all(index in present for index in self._indexes):
                    return True
            except Exception:
                pass
            sleep(0.3)
        return False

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
        ## 等设备瞬断恢复齐再建图，防止重启时某台不在枚举里被错位绑定
        self._waitIndexesPresent()
        return self._ensureStarted()

    ## @brief 加全局锁串行取一帧，返回 MJPG/JPEG 字节；server 卡死时自动重启自愈一次
    #  @param index 目标DSHOW索引
    #  @return JPEG帧字节
    def grab(self, index: int) -> bytes:
        with _SESSION_LOCK:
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

    ## @brief 关闭常驻服务子进程；重复调用安全
    #  @return 无
    def close(self) -> None:
        with _SESSION_LOCK:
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


## @brief 进程内单例会话；首次取帧时按实际分辨率懒建
_SESSION: _TimeshareSession | None = None


## @brief 获取进程内分时会话单例；首次调用懒构造，并发安全
#  @param width 采集宽
#  @param height 采集高
#  @param indexes 需要建常驻graph的DSHOW索引列表
#  @return 分时会话单例
def getSession(width: int, height: int, indexes: list[int]) -> _TimeshareSession:
    ## 并发首次调用需持锁建单例，避免多个线程各自启动一个常驻服务抢占摄像头
    global _SESSION
    with _SESSION_LOCK:
        if _SESSION is None:
            exePath = Path(__file__).resolve().parent / "dshow_timeshare" / SERVER_EXE_NAME
            _SESSION = _TimeshareSession(exePath, width, height, indexes)
        return _SESSION


## @brief Windows分时虚拟句柄：常驻graph串行Run/Stop取帧（Linux版镜像）
class DshowTimeshareCapture:
    ## @brief 注入到 CameraDevice._capture 的虚拟采集句柄；read() 走分时串行取帧
    #  @note 不实现 set()：对焦/变焦在 CameraDevice._setCameraControlProperty 中识别
    #        isTimeshare 标记后改走临时 cv2 句柄，与常驻 graph 共存
    isTimeshare: bool = True

    #  @param index 本句柄对应的DSHOW索引
    #  @param indexes 常驻服务需要建图的DSHOW索引列表
    #  @param width 采集宽
    #  @param height 采集高
    def __init__(self, index: int, indexes: list[int], width: int, height: int) -> None:
        self._index: int = index
        self._indexes: list[int] = indexes
        self._width: int = width
        self._height: int = height

    ## @brief 虚拟句柄恒为已打开
    #  @return True
    def isOpened(self) -> bool:
        return True

    ## @brief 分时取一帧并解码成 BGR 图像
    #  @return (是否取到帧, BGR图像或None)
    def read(self) -> tuple[bool, Any]:
        import cv2  # type: ignore
        import numpy as np  # type: ignore
        jpeg = getSession(self._width, self._height, self._indexes).grab(self._index)
        frame = cv2.imdecode(np.frombuffer(jpeg, dtype=np.uint8), cv2.IMREAD_COLOR)
        if frame is None:
            return False, None
        return True, frame

    ## @brief 单路句柄释放不关停常驻graph，跨请求复用
    #  @return 无
    def release(self) -> None:
        return
