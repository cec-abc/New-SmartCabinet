"""e3 geometry.xml 骨架生成单元测试：位号映射、骨架结构、loader 自检、标定判定与写回。"""
## @file edge/tests/unit/test_stage_e3_geometry_skeleton.py
## @brief 依据 geometry.xml_依据mapping生成方案.md（10 摄像头规划版）验证：
##   cameraIndexForPosition 位号归属、buildSkeletonGeometry 骨架结构与色号照抄、
##   生产 RingGeometryLoader 装载、readCalibrationFlags 判定、validateRows 跳过未标定、
##   buildGeometryXml 写 isCalibration、CAMERA_MAX 提升到 10
## @author 袁燕
from __future__ import annotations

import importlib
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

import pytest

from edge.exceptions import EdgeError, ErrorCode
from edge.infra.mapping_loader import MappingLoader
from edge.infra.ring_geometry_loader import RingGeometryLoader
from edge.tools.config_manage import calibration_app as appmod
from edge.tools.config_manage.calibration_app import (
    RESERVED_COLOR_CODE,
    CalibrationRow,
    ColorEntry,
    RingPoint,
    buildGeometryXml,
    validateRows,
)

## @brief 工作区根下的生产配置目录（相对本文件定位，不依赖 pytest 工作目录）
CONFIG_DIR: Path = Path(__file__).resolve().parents[2] / "config"
## @brief 新生成脚本模块路径：由另一实施 Agent 交付，用例内延迟 import 以逐例报告
_GEN_MODULE: str = "edge.tools.config_manage.generate_geometry_from_mapping"

## @brief 10 路摄像头货位分配表：cameraIndex -> (层, 数量, 起位, 止位)
CAMERA_ALLOCATION: dict[int, tuple[str, int, str, str]] = {
    1: ("01", 22, "01-01", "01-22"),
    2: ("01", 22, "01-23", "01-44"),
    3: ("02", 22, "02-01", "02-22"),
    4: ("02", 22, "02-23", "02-44"),
    5: ("03", 22, "03-01", "03-22"),
    6: ("03", 22, "03-23", "03-44"),
    7: ("04", 22, "04-01", "04-22"),
    8: ("04", 22, "04-23", "04-44"),
    9: ("05", 20, "05-01", "05-20"),
    10: ("05", 20, "05-21", "05-40"),
}

## @brief cameraIndexForPosition 边界样例：位号 -> 期望相机号（方案 §2.2）
POSITION_CAMERA_CASES: dict[str, int] = {
    "01-01": 1,
    "01-22": 1,
    "01-23": 2,
    "01-44": 2,
    "02-01": 3,
    "04-44": 8,
    "05-01": 9,
    "05-20": 9,
    "05-21": 10,
    "05-40": 10,
}

## @brief 非法位号 / 越界样例：空串、格式错、层号越界、序号越界
INVALID_POSITIONS: tuple[str, ...] = (
    "",
    "bad",
    "1-1",
    "00-01",
    "01-00",
    "01-45",
    "05-41",
    "06-01",
    "99-99",
)


## @brief 取新生成脚本模块；模块尚未交付时由调用用例抛出 ImportError 如实记录
def _genModule() -> Any:
    return importlib.import_module(_GEN_MODULE)


## @brief 由真实生产 mapping.xml 生成骨架根节点
def _skeletonRoot() -> ET.Element:
    items = MappingLoader().load(str(CONFIG_DIR / "mapping.xml")).items
    return _genModule().buildSkeletonGeometry(items)


## @brief 由真实生产 mapping.xml 构造 position -> colorCodes 对照字典
def _mappingCodes() -> dict[str, tuple[int, ...]]:
    items = MappingLoader().load(str(CONFIG_DIR / "mapping.xml")).items
    return {item.position: item.colorCodes for item in items}


# 对应验收项 e3-骨架-1：cameraIndexForPosition 全边界归属（01-01→1 … 05-40→10）
def testCameraIndexForPositionBoundaries() -> None:
    fn = _genModule().cameraIndexForPosition
    for position, expected in POSITION_CAMERA_CASES.items():
        assert fn(position) == expected, f"{position} 应归属相机 {expected}"


# 对应验收项 e3-骨架-1：cameraIndexForPosition 对非法位号 / 越界抛 EdgeError(CONFIG)
def testCameraIndexForPositionRejectsInvalid() -> None:
    fn = _genModule().cameraIndexForPosition
    for position in INVALID_POSITIONS:
        with pytest.raises(EdgeError) as raised:
            fn(position)
        assert raised.value.code == ErrorCode.CONFIG, f"{position!r} 应抛 CONFIG"


# 对应验收项 e3-骨架-2：骨架含 10 camera / 216 position，每 position 5 ring
# （index 1..5、坐标全 0、color_Index 照抄 colorCodes、isCalibration=0）
def testBuildSkeletonGeometryStructureAndCodes() -> None:
    root = _skeletonRoot()
    cameras = root.findall("camera")
    assert len(cameras) == 10
    positions = root.findall("camera/position")
    assert len(positions) == 216
    codesByPosition = _mappingCodes()
    assert len(codesByPosition) == 216
    seen: set[str] = set()
    for camera in cameras:
        for node in camera.findall("position"):
            pid = node.get("id", "")
            assert pid in codesByPosition, f"骨架出现 mapping 之外的货位 {pid}"
            assert pid not in seen, f"货位 {pid} 重复"
            seen.add(pid)
            assert node.get("isCalibration") == "0", f"{pid} 骨架应为未标定"
            rings = node.findall("rings/ring")
            assert len(rings) == 5, f"{pid} 应恰 5 个 ring"
            assert [ring.get("index") for ring in rings] == ["1", "2", "3", "4", "5"]
            for ring in rings:
                assert (ring.get("cx"), ring.get("cy"), ring.get("radius")) == ("0", "0", "0")
            assert [int(ring.get("color_Index", "-1")) for ring in rings] == list(
                codesByPosition[pid]
            ), f"{pid} color_Index 未逐位照抄 colorCodes"
    assert seen == set(codesByPosition), "骨架 position 集合与 mapping 不一致"


# 对应验收项 e3-骨架-2：每个 camera 的 workerId/cameraIndex、层号、货位数量与区间符合 10 路分配表
def testBuildSkeletonGeometryCameraAllocation() -> None:
    root = _skeletonRoot()
    byIndex = {int(camera.get("cameraIndex", "-1")): camera for camera in root.findall("camera")}
    assert set(byIndex) == set(CAMERA_ALLOCATION), "cameraIndex 应为 1~10 且齐全"
    for idx, (layer, count, first, last) in CAMERA_ALLOCATION.items():
        camera = byIndex[idx]
        assert int(camera.get("workerId", "-1")) == idx, f"CAM{idx} 的 workerId 应等于 cameraIndex"
        nodes = camera.findall("position")
        assert len(nodes) == count, f"CAM{idx} 应含 {count} 个货位"
        lo = int(first.split("-")[1])
        hi = int(last.split("-")[1])
        assert [node.get("id") for node in nodes] == [
            f"{layer}-{seq:02d}" for seq in range(lo, hi + 1)
        ], f"CAM{idx} 货位区间应为 {first}~{last}"


# 对应验收项 e3-骨架-3：生成物写盘后能被生产 RingGeometryLoader.load() 一次装载通过
def testSkeletonLoadsByProductionLoader(tmp_path: Path) -> None:
    geometryPath = tmp_path / "geometry.xml"
    ET.ElementTree(_skeletonRoot()).write(
        str(geometryPath), encoding="UTF-8", xml_declaration=True
    )
    table = RingGeometryLoader().load(str(geometryPath))
    assert (table.referenceWidth, table.referenceHeight) == (1280, 720)
    assert len(table.cameras) == 10
    assert sum(len(camera.positions) for camera in table.cameras) == 216
    for camera in table.cameras:
        for pos in camera.positions:
            assert len(pos.rings) == 5, f"{pos.position} 装载后应 5 环"
            assert [ring.index for ring in pos.rings] == [1, 2, 3, 4, 5]
            assert all(
                (ring.cx, ring.cy, ring.radius) == (0.0, 0.0, 0.0)
                for ring in pos.rings
            ), f"{pos.position} 装载后环坐标应全 0"


## @brief 在临时目录写一份含 4 种标定情形的 geometry.xml：属性 1 / 属性 0 / 缺属性全 0 / 缺属性非 0
def _writeFlagsGeometry(path: Path) -> None:
    root = ET.Element(
        "ringLayout", {"version": "1.0", "referenceWidth": "1280", "referenceHeight": "720"}
    )
    camera = ET.SubElement(root, "camera", {"workerId": "1", "cameraIndex": "1"})
    specs: tuple[tuple[str, str | None, int], ...] = (
        ("01-01", "1", 0),
        ("01-02", "0", 0),
        ("01-03", None, 0),
        ("01-04", None, 1),
    )
    for pid, flag, nonzero in specs:
        attrs = {"id": pid}
        if flag is not None:
            attrs["isCalibration"] = flag
        node = ET.SubElement(camera, "position", attrs)
        ET.SubElement(node, "roi", {"x1": "0", "y1": "0", "x2": "1280", "y2": "720"})
        ringsNode = ET.SubElement(node, "rings")
        for index in range(1, 6):
            value = str(index * 10 * nonzero)
            ET.SubElement(ringsNode, "ring", {
                "index": str(index), "cx": value, "cy": value,
                "radius": value, "color_Index": str(index - 1),
            })
    ET.ElementTree(root).write(str(path), encoding="UTF-8", xml_declaration=True)


# 对应验收项 e3-骨架-4：readCalibrationFlags 判定口径
# 属性1→True、属性0→False、缺属性全0→False、缺属性非0→True
def testReadCalibrationFlags(tmp_path: Path) -> None:
    path = tmp_path / "geometry.xml"
    _writeFlagsGeometry(path)
    flags = appmod.readCalibrationFlags(path)
    assert flags == {
        "01-01": True,
        "01-02": False,
        "01-03": False,
        "01-04": True,
    }


## @brief 构造一条 5 环圆心全 0 的骨架行（index 1..5、colorCode 0..4），isCalibration 可指定
def _zeroRow(isCalibration: bool) -> CalibrationRow:
    rings = [
        RingPoint(index=index, cx=0, cy=0, radius=0, colorCode=index - 1)
        for index in range(1, 6)
    ]
    return CalibrationRow(
        cameraIndex=1, deviceIndex=1, position="01-01",
        roi=(0, 0, 1280, 720), rings=rings,
        referenceWidth=1280, referenceHeight=720,
        isCalibration=isCalibration,
    )


## @brief 仅含 10 号 reserved 的色表：满足 validateRows 全局校验且不触发色号区间冲突
def _reservedOnlyColors() -> dict[int, ColorEntry]:
    return {RESERVED_COLOR_CODE: ColorEntry(code=RESERVED_COLOR_CODE)}


# 对应验收项 e3-骨架-5：validateRows 对 isCalibration=False 的全 0 骨架行跳过几何校验、不抛错
def testValidateRowsSkipsUncalibratedSkeleton() -> None:
    assert validateRows([_zeroRow(False)], _reservedOnlyColors()) is None


# 对应验收项 e3-骨架-5：isCalibration=True 的全 0 行仍因"圆心重复"抛 EdgeError(CONFIG)
def testValidateRowsStillRejectsCalibratedZeroRow() -> None:
    with pytest.raises(EdgeError) as raised:
        validateRows([_zeroRow(True)], _reservedOnlyColors())
    assert raised.value.code == ErrorCode.CONFIG
    assert "圆心重复" in str(raised.value)


## @brief 构造一条 5 环圆心互异的合法标定行，isCalibration 可指定
def _validRow(isCalibration: bool) -> CalibrationRow:
    rings = [
        RingPoint(index=index, cx=index * 40, cy=20, radius=6, colorCode=index - 1)
        for index in range(1, 6)
    ]
    return CalibrationRow(
        cameraIndex=1, deviceIndex=1, position="01-01",
        roi=(0, 0, 1280, 720), rings=rings,
        referenceWidth=1280, referenceHeight=720,
        isCalibration=isCalibration,
    )


# 对应验收项 e3-骨架-6：buildGeometryXml 写 isCalibration 属性且值随 row 变化
# True→"1"、False→"0"
def testBuildGeometryXmlWritesIsCalibration() -> None:
    rootCalibrated = buildGeometryXml([_validRow(True)])
    rootSkeleton = buildGeometryXml([_validRow(False)])
    assert rootCalibrated.find("camera/position").get("isCalibration") == "1"
    assert rootSkeleton.find("camera/position").get("isCalibration") == "0"


# 对应验收项 e3-骨架-7：CAMERA_MAX 提升到 10（否则 CAM9/CAM10 货位被界面过滤）
def testCameraMaxIsTen() -> None:
    assert appmod.CAMERA_MAX == 10
