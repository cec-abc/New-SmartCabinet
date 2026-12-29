"""摄像头稳定身份解析：把逻辑CAMn绑定到SN/GUID/V4L2路径，而不是插入顺序。"""
from __future__ import annotations

import os
import re
import subprocess
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from threading import Lock
from time import monotonic
from typing import Any

from edge.exceptions import EdgeError, ErrorCode

## @file edge/infra/camera_identity.py
## @brief 摄像头稳定身份绑定；Windows按USB位置/PnP/GUID解析索引，Linux按V4L2路径直接使用
## @author 袁燕

CAMERA_IDENTITY_KEY_PREFIX: str = "camera_identity_"
CAMERA_IDENTITY_PROBE_MAX_KEY: str = "camera_identity_probe_max"
DEFAULT_CAMERA_IDENTITY_PROBE_MAX: int = 20
MAX_CAMERA_IDENTITY_PROBE: int = 64
EMPTY_IDENTITY_VALUES: frozenset[str] = frozenset({"", "-", "none", "auto", "0"})
LOCATION_ID_PATTERN: re.Pattern[str] = re.compile(r"^\d{4}\.\d{4}\.\d{4}(?:\.\d+)+$")
PNP_CACHE_TTL_SEC: float = 30.0
## @brief USB位置快照默认缓存秒数；运行期巡检复用快照，避免高频WMI查询
DEFAULT_USB_LOCATION_CACHE_TTL_SEC: float = 1.0
## @brief 枚举探测单索引首帧重试次数；重启瞬间相机起流慢需容忍
PROBE_FRAME_ATTEMPTS: int = 3
## @brief 枚举探测首帧重试间隔秒数
PROBE_FRAME_RETRY_SEC: float = 0.2
## @brief 稳定身份类型：USB位置当前缺失
IDENTITY_LOCATION_MISSING: str = "location-missing"
## @brief 稳定身份类型：PnP实例当前缺失
IDENTITY_PNP_MISSING: str = "pnp-missing"
## @brief 稳定身份类型：Linux固定设备路径当前缺失
IDENTITY_PATH_MISSING: str = "path-missing"
## @brief DirectShow设备枚举工具相对edge根目录的路径
DSHOW_ENUM_TOOL_REL: str = "tools/dshow_enum/enum_dshow.exe"
## @brief sysfs路径里的USB根控制器前缀（形如 .../usb1/1-1/...）
USB_BUS_PREFIX: str = "/usb"


@dataclass(frozen=True)
class CameraPnpDevice:
    ## @brief Windows PnP设备实例ID
    instanceId: str
    ## @brief USB物理位置；这是现场固定绑定首选
    locationInfo: str
    ## @brief 设备友好名
    friendlyName: str


_PNP_DEVICE_CACHE: tuple[float, tuple[CameraPnpDevice, ...]] | None = None
_PNP_CACHE_LOCK: Lock = Lock()
_USB_LOCATION_SNAPSHOT: tuple[float, tuple[str, ...]] = (0.0, ())
_USB_LOCATION_SNAPSHOT_LOCK: Lock = Lock()


@dataclass(frozen=True)
## @brief 一个CAM路号的最终绑定结果：路号→稳定身份→解析后设备地址
class CameraBinding:
    ## @brief 逻辑路号，CAM1为1
    cameraIndex: int
    ## @brief 配置中的稳定身份
    identity: str
    ## @brief 解析后的设备地址；Windows为数字索引字符串，Linux为/dev路径
    deviceAddr: str
    ## @brief 稳定身份类型：location/path/pnp/index/guid
    identityType: str


## @brief 判断当前是否运行在Windows平台
#  @return Windows返回True；其它平台返回False
def _isWindows() -> bool:
    return os.name == "nt" and not sys.platform.startswith("linux")


def _normalizeIdentity(value: object) -> str:
    text = str(value if value is not None else "").strip()
    return "" if text.lower() in EMPTY_IDENTITY_VALUES else text


## @brief 按身份文本形态判类型：/dev路径、USB位置、数字索引、PnP实例、GUID
def _identityType(identity: str) -> str:
    if identity.startswith("/dev/"):
        return "path"
    if LOCATION_ID_PATTERN.match(identity):
        return "location"
    if identity.isdigit():
        return "index"
    if identity.upper().startswith("USB\\"):
        return "pnp"
    return "guid"


## @brief 读config里的camera_identity_1..N，空值忽略，返回路号→身份表
def readCameraIdentities(
    config: Mapping[str, object], cameraCount: int,
) -> dict[int, str]:
    """读取camera_identity_1..N，忽略空值。"""
    result: dict[int, str] = {}
    for cameraIndex in range(1, cameraCount + 1):
        key = f"{CAMERA_IDENTITY_KEY_PREFIX}{cameraIndex}"
        identity = _normalizeIdentity(config.get(key, ""))
        if identity:
            result[cameraIndex] = identity
    return result


## @brief 读身份探测上限；越界回退默认值，防脏配置撑爆枚举
def readIdentityProbeMax(config: Mapping[str, object]) -> int:
    raw = config.get(CAMERA_IDENTITY_PROBE_MAX_KEY, DEFAULT_CAMERA_IDENTITY_PROBE_MAX)
    try:
        value = int(str(raw).strip())
    except (TypeError, ValueError) as error:
        raise EdgeError(
            ErrorCode.CONFIG,
            f"{CAMERA_IDENTITY_PROBE_MAX_KEY} 必须是整数: {raw}",
        ) from error
    if not 1 <= value <= MAX_CAMERA_IDENTITY_PROBE:
        raise EdgeError(
            ErrorCode.CONFIG,
            f"{CAMERA_IDENTITY_PROBE_MAX_KEY} 应在 1~{MAX_CAMERA_IDENTITY_PROBE}: {value}",
        )
    return value


## @brief 探测用途的cv2句柄：打开指定索引，失败返回None
def _openProbeCapture(imageLibrary: Any, index: int) -> Any | None:
    backend = getattr(imageLibrary, "CAP_DSHOW", None)
    try:
        return (
            imageLibrary.VideoCapture(index, backend)
            if backend is not None
            else imageLibrary.VideoCapture(index)
        )
    except Exception:
        return None


## @brief 解析DirectShow枚举器输出行→(索引,设备路径)；非法行返回None
def _parseDshowEnumLine(line: str) -> tuple[int, str] | None:
    if not line.startswith("DSHOW="):
        return None
    parts = line.strip().split("|")
    if len(parts) < 3:
        return None
    try:
        index = int(parts[0][len("DSHOW="):])
    except ValueError:
        return None
    return index, parts[2].strip()


## @brief 从DirectShow DevicePath提取Windows PnP实例ID
#  @param devicePath 形如"\\?\usb#vid_2757&pid_1303&mi_00#7&275f9af0&0&0000#{guid}\global"
#  @return 形如"USB\VID_2757&PID_1303&MI_00\7&275F9AF0&0&0000"，解析失败返回空串
def _devicePathToPnpInstance(devicePath: str) -> str:
    parts = devicePath.lower().split("#")
    if len(parts) < 3 or not parts[0].endswith("usb"):
        return ""
    return f"USB\\{parts[1]}\\{parts[2]}".upper()


## @brief 读取DirectShow真实枚举的"索引 -> DevicePath"表
#  @return 索引到DevicePath的映射；工具缺失或执行失败时返回空字典
def _readDirectShowDevicePaths() -> dict[int, str]:
    if not _isWindows():
        return {}
    toolPath = Path(__file__).resolve().parent.parent / DSHOW_ENUM_TOOL_REL
    if not toolPath.is_file():
        return {}
    try:
        output = subprocess.check_output(
            [str(toolPath)], text=True, encoding="utf-8",
            errors="replace", timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        return {}
    result: dict[int, str] = {}
    for line in output.splitlines():
        parsed = _parseDshowEnumLine(line)
        if parsed is not None:
            result[parsed[0]] = parsed[1]
    return result


## @brief 按USB位置建立稳定身份到当前DSHOW索引的真实映射
#  @details DirectShow枚举顺序与OpenCV CAP_DSHOW索引顺序同源；通过DevicePath内的
#           PnP实例ID关联注册表LocationInformation，得到"物理USB口 -> 真实索引"。
#           工具缺失或解析不出时返回空，交给上层标记location-missing，绝不按排序猜测。
#  @param identities 逻辑路号到稳定身份的映射
#  @param probeMax 最大探测索引
#  @param forceRefresh 是否强制刷新PnP列表
#  @return 规范化USB位置到DSHOW索引的映射
def buildUsbLocationIndexMap(
    identities: Mapping[int, str], imageLibrary: Any, probeMax: int,
    forceRefresh: bool = False,
    cacheTtlSec: float = DEFAULT_USB_LOCATION_CACHE_TTL_SEC,
) -> dict[str, str]:
    if not _isWindows():
        return {}
    targets = {
        _normalizeIdentity(identity).strip().lower()
        for identity in identities.values()
        if _identityType(_normalizeIdentity(identity)) == "location"
    }
    if not targets:
        return {}
    allDevices = _readPnpCameraDevices(forceRefresh=True)
    locationByInstance = {
        device.instanceId.strip().upper(): device.locationInfo.strip().lower()
        for device in allDevices
    }
    result: dict[str, str] = {}
    for index, devicePath in _readDirectShowDevicePaths().items():
        instanceId = _devicePathToPnpInstance(devicePath)
        location = locationByInstance.get(instanceId, "")
        if location and location in targets:
            result[location] = str(index)
    return result


def probeCameraGuids(imageLibrary: Any, probeMax: int) -> dict[str, int]:
    """枚举Windows DirectShow设备GUID到当前OpenCV索引。"""
    guidToIndex: dict[str, int] = {}
    for index in range(probeMax):
        capture = _openProbeCapture(imageLibrary, index)
        if capture is None:
            continue
        try:
            if not capture.isOpened():
                continue
            guidProperty = getattr(imageLibrary, "CAP_PROP_GUID", None)
            if guidProperty is None:
                continue
            guid = str(capture.get(guidProperty) or "").strip()
            if guid:
                guidToIndex[guid] = index
        except Exception:
            continue
        finally:
            capture.release()
    return guidToIndex


## @brief GUID统一为大写去括号形态，保证比对一致
def _normalizeGuid(value: str) -> str:
    return "".join(char for char in value.lower() if char.isalnum())


## @brief PnP实例ID统一大写，保证比对一致
def _normalizePnpId(value: str) -> str:
    return re.sub(r"[^a-z0-9]", "", value.lower())


## @brief 从候选索引里挑一个未被占用的绑定索引，避免多路抢同一设备
def _claimBindingIndex(usedIndexes: set[int], index: int,
                       cameraIndex: int) -> None:
    """登记设备索引；重复绑定时立即报配置错误。"""
    if index in usedIndexes:
        raise EdgeError(
            ErrorCode.CONFIG,
            f"多个逻辑路号绑定到同一摄像头索引: {index}（CAM{cameraIndex}）",
        )
    usedIndexes.add(index)


def _readLocationInfoFromRegistry(instanceId: str) -> str:
    """从设备注册表读取USB LocationInfo。"""
    if os.name != "nt":
        return ""
    try:
        import winreg
        keyPath = f"SYSTEM\\CurrentControlSet\\Enum\\{instanceId}"
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, keyPath) as key:
            value, _kind = winreg.QueryValueEx(key, "LocationInformation")
            return str(value).strip()
    except Exception:
        return ""


def _readPnpCameraDevices(forceRefresh: bool = False) -> list[CameraPnpDevice]:
    """读取Windows当前摄像头PnP实例ID与USB LocationInfo。"""
    global _PNP_DEVICE_CACHE
    if os.name != "nt":
        return []
    now = monotonic()
    with _PNP_CACHE_LOCK:
        if (
            not forceRefresh
            and _PNP_DEVICE_CACHE is not None
            and now - _PNP_DEVICE_CACHE[0] <= PNP_CACHE_TTL_SEC
        ):
            return list(_PNP_DEVICE_CACHE[1])
    devices: list[CameraPnpDevice] = []
    try:
        import pythoncom  # type: ignore
        import win32com.client  # type: ignore
        pythoncom.CoInitialize()
        item = None
        items = None
        wmi = None
        try:
            wmi = win32com.client.GetObject("winmgmts:\\\\.\\root\\cimv2")
            query = (
                "SELECT Name, DeviceID, Status FROM Win32_PnPEntity "
                "WHERE PNPClass='Camera'"
            )
            items = wmi.ExecQuery(query)
            for item in items:
                instanceId = str(item.DeviceID or "").strip()
                if not instanceId.startswith("USB\\"):
                    continue
                locationInfo = _readLocationInfoFromRegistry(instanceId)
                devices.append(CameraPnpDevice(
                    instanceId, locationInfo, str(item.Name or "").strip(),
                ))
        finally:
            item = None
            items = None
            wmi = None
            pythoncom.CoUninitialize()
    except Exception:
        return []
    with _PNP_CACHE_LOCK:
        _PNP_DEVICE_CACHE = (monotonic(), tuple(devices))
    return devices


## @brief 读取当前摄像头USB位置列表
#  @param forceRefresh 是否强制刷新PnP列表
#  @return 规范化后的USB位置列表
def readUsbCameraLocations(
    forceRefresh: bool = False,
    cacheTtlSec: float = DEFAULT_USB_LOCATION_CACHE_TTL_SEC,
) -> list[str]:
    global _USB_LOCATION_SNAPSHOT
    now = monotonic()
    with _USB_LOCATION_SNAPSHOT_LOCK:
        expiresAt, snapshot = _USB_LOCATION_SNAPSHOT
        if not forceRefresh and now < expiresAt and snapshot:
            return list(snapshot)
        devices = _readPnpCameraDevices(forceRefresh=True)
        locations = tuple(
            device.locationInfo.strip().lower()
            for device in devices
            if device.locationInfo.strip()
        )
        _USB_LOCATION_SNAPSHOT = (
            now + max(0.0, cacheTtlSec), locations,
        )
        return list(locations)


def _readPnpCameraInstances(forceRefresh: bool = False) -> list[str]:
    """读取Windows当前摄像头PnP实例ID，按设备实例路径排序。"""
    return sorted(
        (
            device.instanceId
            for device in _readPnpCameraDevices(forceRefresh=forceRefresh)
        ),
        key=_normalizePnpId,
    )

## @brief 按PnP实例ID把身份解析成数字索引；未命中回退fallback
def resolvePnpIdentityToIndex(identity: str, fallbackIndex: int,
                              forceRefresh: bool = False) -> int:
    """Windows下把PnP实例ID映射到OpenCV索引；目标设备不存在时抛错。"""
    del fallbackIndex
    instances = _readPnpCameraInstances(forceRefresh=forceRefresh)
    normalized = _normalizePnpId(identity)
    exact = next(
        (index for index, value in enumerate(instances)
         if _normalizePnpId(value) == normalized),
        None,
    )
    if exact is not None:
        return exact
    raise EdgeError(
        ErrorCode.CONFIG,
        f"CAM绑定PnP设备未找到: {identity}",
    )


## @brief 绑定总入口：把CAM1..N逐路解析成设备地址。
## @brief #        支持USB位置/PnP/GUID/路径四种稳定身份；身份当前缺失时
## @brief #        标记为*-missing（绝不拿别的相机顶替），现场按提示检查插位
def resolveCameraBindings(
    cameraIndices: Sequence[int],
    identities: Mapping[int, str],
    imageLibrary: Any,
    config: Mapping[str, object] | None = None,
) -> list[CameraBinding]:
    """按逻辑路号解析设备地址；身份缺失时保留旧索引回退。"""
    probeMax: int = readIdentityProbeMax(config or {})
    hasGuidIdentity = any(
        _identityType(identity) == "guid" for identity in identities.values()
    )
    guidToIndex: dict[str, int] = {}
    if hasGuidIdentity and _isWindows():
        guidToIndex = probeCameraGuids(imageLibrary, probeMax)
    locationIndexMap = buildUsbLocationIndexMap(
        identities, imageLibrary, probeMax,
    )

    bindings: list[CameraBinding] = []
    usedIndexes: set[int] = set()
    for position, fallbackIndex in enumerate(cameraIndices, start=1):
        identity = _normalizeIdentity(identities.get(position, ""))
        if not identity:
            bindings.append(CameraBinding(
                position, "", str(fallbackIndex), "index",
            ))
            continue
        identityType = _identityType(identity)
        if identityType == "path":
            if not Path(identity).exists():
                bindings.append(CameraBinding(
                    position, identity, str(fallbackIndex), IDENTITY_PATH_MISSING,
                ))
                continue
            bindings.append(CameraBinding(
                position, identity, identity, "path",
            ))
            continue
        if identityType == "index":
            bindings.append(CameraBinding(
                position, identity, identity, "index",
            ))
            continue
        if identityType == "location":
            mappedAddress = locationIndexMap.get(identity.strip().lower())
            if mappedAddress is None:
                bindings.append(CameraBinding(
                    position, identity, str(fallbackIndex), IDENTITY_LOCATION_MISSING,
                ))
                continue
            resolvedIndex = int(mappedAddress)
            _claimBindingIndex(usedIndexes, resolvedIndex, position)
            bindings.append(CameraBinding(
                position, identity, str(resolvedIndex), "location",
            ))
            continue
        if identityType == "pnp":
            try:
                resolvedIndex = resolvePnpIdentityToIndex(identity, fallbackIndex)
            except EdgeError:
                bindings.append(CameraBinding(
                    position, identity, str(fallbackIndex), IDENTITY_PNP_MISSING,
                ))
                continue
            _claimBindingIndex(usedIndexes, resolvedIndex, position)
            bindings.append(CameraBinding(
                position, identity, str(resolvedIndex), "pnp",
            ))
            continue
        target = _normalizeGuid(identity)
        matched = next(
            (
                index for guid, index in guidToIndex.items()
                if _normalizeGuid(guid) == target
            ),
            None,
        )
        if matched is None:
            raise EdgeError(
                ErrorCode.CONFIG,
                f"CAM{position} 绑定的摄像头身份未找到: {identity}",
            )
        _claimBindingIndex(usedIndexes, matched, position)
        bindings.append(CameraBinding(
            position, identity, str(matched), "guid",
        ))
    return bindings


## @brief 提取绑定结果里的设备地址列表（按CAM顺序）
def bindingAddresses(bindings: Sequence[CameraBinding]) -> list[str]:
    return [binding.deviceAddr for binding in bindings]


## @brief 绑定结果一行摘要：CAMn=身份→地址，供日志与界面显示
def bindingSummary(bindings: Sequence[CameraBinding]) -> str:
    parts: list[str] = []
    for binding in bindings:
        identity = binding.identity or "index"
        parts.append(f"CAM{binding.cameraIndex}={identity}→{binding.deviceAddr}")
    return " ".join(parts)


## @brief 在线USB摄像头设备信息（供标注软件"扫描设备→绑定CAM"功能使用）
@dataclass(frozen=True)
class UsbVideoDevice:
    ## @brief 设备节点路径，如 /dev/video75
    devicePath: str
    ## @brief 节点号，如 75
    index: int
    ## @brief 设备名称，如 "QHD CAMERA: FicVideo"
    name: str
    ## @brief USB物理端口路径，如 "1-1.3.4" 或 "7-1"；同一物理口两节点相同，用于去重
    usbPort: str
    ## @brief 所属USB根控制器，如 "usb1" / "usb7"
    bus: str


## @brief 扫描当前在线的USB摄像头（Linux V4L2；Windows 返回空列表）
#  @details 从 /sys/class/video4linux/videoN 读取 name 与 sysfs 路径，只保留
#           /usbN/ 下的真实USB摄像头（排除 rkcif/rkisp 等板载内部节点）；
#           同一物理摄像头会产生两个 video 节点(视频流+metadata)，按 usbPort 去重
#           取最小节点号（视频流节点）。
#  @return 按节点号升序的 UsbVideoDevice 列表
def listUsbVideoDevices() -> list[UsbVideoDevice]:
    if _isWindows():
        return []
    root = Path("/sys/class/video4linux")
    if not root.is_dir():
        return []
    byPort: dict[str, UsbVideoDevice] = {}
    for entry in root.glob("video[0-9]*"):
        match = re.fullmatch(r"video(\d+)", entry.name)
        if match is None:
            continue
        index = int(match.group(1))
        try:
            name = (entry / "name").read_text(encoding="utf-8", errors="replace").strip()
            devPath = str((entry / "device").resolve(strict=True)).replace("\\", "/")
        except (OSError, RuntimeError):
            continue
        ## 匹配 /usbN/ 形式的根控制器；避免误匹配 usbdrd3_0 等控制器名
        busMatch = re.search(r"/usb(\d+)/", devPath)
        if busMatch is None:
            ## 非 /usbN/ 路径（板载 rkcif/rkisp 等）跳过，只列真实USB摄像头
            continue
        bus = f"usb{busMatch.group(1)}"
        ## USB物理端口：取根控制器之后去掉 :1.0 接口后缀的路径，作为稳定身份
        rest = devPath[busMatch.end():].strip("/")
        portTail = re.sub(r":\d+\.\d+$", "", rest)
        usbPort = f"{bus}/{portTail}"
        device = UsbVideoDevice(
            devicePath=f"/dev/video{index}", index=index,
            name=name, usbPort=usbPort, bus=bus,
        )
        ## 同一物理口多节点取最小节点号（视频流节点在前）
        existing = byPort.get(usbPort)
        if existing is None or index < existing.index:
            byPort[usbPort] = device
    return sorted(byPort.values(), key=lambda item: item.index)
