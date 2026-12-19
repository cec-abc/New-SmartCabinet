"""摄像头稳定身份解析：把逻辑CAMn绑定到SN/GUID/V4L2路径，而不是插入顺序。"""
from __future__ import annotations

import os
import re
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


@dataclass(frozen=True)
class CameraBinding:
    ## @brief 逻辑路号，CAM1为1
    cameraIndex: int
    ## @brief 配置中的稳定身份
    identity: str
    ## @brief 解析后的设备地址；Windows为数字索引字符串，Linux为/dev路径
    deviceAddr: str
    ## @brief 稳定身份类型：location/path/pnp/index/guid
    identityType: str


def _normalizeIdentity(value: object) -> str:
    text = str(value if value is not None else "").strip()
    return "" if text.lower() in EMPTY_IDENTITY_VALUES else text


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


def readCameraGuid(deviceAddr: str, imageLibrary: Any) -> str:
    """读取当前设备GUID；Windows DirectShow可用，Linux通常返回空串。"""
    if os.name == "nt":
        instances = _readPnpCameraInstances()
        try:
            index = int(deviceAddr)
        except (TypeError, ValueError):
            index = -1
        if 0 <= index < len(instances):
            return instances[index]
    guidProperty = getattr(imageLibrary, "CAP_PROP_GUID", None)
    if guidProperty is None:
        return ""
    backend = getattr(imageLibrary, "CAP_DSHOW", None)
    address: Any = int(deviceAddr) if deviceAddr.isdigit() else deviceAddr
    try:
        capture = (
            imageLibrary.VideoCapture(address, backend)
            if backend is not None
            else imageLibrary.VideoCapture(address)
        )
        try:
            if not capture.isOpened():
                return ""
            return str(capture.get(guidProperty) or "").strip()
        finally:
            capture.release()
    except Exception:
        return ""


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


def _normalizeGuid(value: str) -> str:
    return "".join(char for char in value.lower() if char.isalnum())


def _normalizePnpId(value: str) -> str:
    return re.sub(r"[^a-z0-9]", "", value.lower())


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


def _readPnpCameraInstances() -> list[str]:
    """读取Windows当前摄像头PnP实例ID，按设备实例路径排序。"""
    return sorted(
        (device.instanceId for device in _readPnpCameraDevices()),
        key=_normalizePnpId,
    )


def resolveUsbLocationToIndex(identity: str, fallbackIndex: int) -> int:
    """Windows下按USB LocationInfo映射到OpenCV索引。"""
    del fallbackIndex
    target = identity.strip().lower()
    devices = _readPnpCameraDevices()
    matched = next(
        (
            index for index, device in enumerate(devices)
            if device.locationInfo.strip().lower() == target
        ),
        None,
    )
    if matched is None:
        devices = _readPnpCameraDevices(forceRefresh=True)
        matched = next(
            (
                index for index, device in enumerate(devices)
                if device.locationInfo.strip().lower() == target
            ),
            None,
        )
    if matched is None:
        raise EdgeError(
            ErrorCode.CONFIG,
            f"CAM绑定USB位置未找到: {identity}",
        )
    return matched


def resolvePnpIdentityToIndex(identity: str, fallbackIndex: int) -> int:
    """Windows下把PnP实例ID映射到OpenCV索引；目标设备不存在时抛错。"""
    del fallbackIndex
    instances = _readPnpCameraInstances()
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
    if hasGuidIdentity and os.name == "nt" and not sys.platform.startswith("linux"):
        guidToIndex = probeCameraGuids(imageLibrary, probeMax)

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
                raise EdgeError(
                    ErrorCode.CONFIG,
                    f"CAM{position} 绑定设备路径不存在: {identity}",
                )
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
            resolvedIndex = resolveUsbLocationToIndex(identity, fallbackIndex)
            _claimBindingIndex(usedIndexes, resolvedIndex, position)
            bindings.append(CameraBinding(
                position, identity, str(resolvedIndex), "location",
            ))
            continue
        if identityType == "pnp":
            resolvedIndex = resolvePnpIdentityToIndex(identity, fallbackIndex)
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


def bindingAddresses(bindings: Sequence[CameraBinding]) -> list[str]:
    return [binding.deviceAddr for binding in bindings]


def bindingSummary(bindings: Sequence[CameraBinding]) -> str:
    parts: list[str] = []
    for binding in bindings:
        identity = binding.identity or "index"
        parts.append(f"CAM{binding.cameraIndex}={identity}→{binding.deviceAddr}")
    return " ".join(parts)
