"""e3 骨架配套改动单元测试：parseAttrBool、loader 标定标志、引擎跳过未标定货位与骨架端到端门禁。"""
## @file edge/tests/unit/test_stage_e3_skeleton_gate.py
## @brief 验证环几何 loader 新增 isCalibration 解析（含老 XML 兼容）、
##   ColorRingEngine 的 infer / recognizeFrameByWorker 跳过未标定货位，
##   以及 216 货位全未标定的骨架文件端到端识别结果为空
## @author 袁燕
from __future__ import annotations

import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from edge.exceptions import EdgeError, ErrorCode
from edge.infra.ring_geometry_loader import (
    IS_CALIBRATION_ATTR,
    RingGeometryLoader,
    parseAttrBool,
)
from edge.modules.recognition.color_ring_engine import ColorRingEngine
from edge.modules.recognition.recognition_utils import ALERT_NONE

np = pytest.importorskip("numpy")
cv2 = pytest.importorskip("cv2")

## @brief 工作区根下的生产配置目录（相对本文件定位，不依赖 pytest 工作目录）
CONFIG_DIR: Path = Path(__file__).resolve().parents[2] / "config"
## @brief 本轮生成的 216 货位骨架文件（只读）
SKELETON_XML: Path = (
    Path(__file__).resolve().parents[2]
    / "docs" / "refactor" / "geometry_skeleton" / "geometry.xml"
)
## @brief 统一环采样坐标 (index, cx, cy, radius, color_Index)：中心区域，红帧全命中 0 号红
SAMPLE_RINGS: tuple[tuple[int, int, int, int, int], ...] = (
    (1, 280, 80, 18, 0),
    (2, 330, 80, 18, 0),
    (3, 280, 130, 18, 0),
    (4, 330, 130, 18, 0),
    (5, 305, 105, 24, 0),
)


## @brief 生成 640x480 红色帧（HSV H=5 落在 0 号红 H[0,9]）并编码为 JPEG 字节
def _redJpeg() -> bytes:
    hsv = np.zeros((480, 640, 3), dtype=np.uint8)
    hsv[:, :] = (5, 255, 255)
    frame = cv2.cvtColor(hsv, cv2.COLOR_HSV2BGR)
    buffer = cv2.imencode(".jpg", frame, [int(cv2.IMWRITE_JPEG_QUALITY), 100])[1]
    assert len(buffer) > 0
    return bytes(buffer.tobytes())


## @brief 写最小合法 geometry.xml；specs 为 (货位号, isCalibration 文本或 None 表示缺属性)
def _writeGeometry(path: Path, specs: tuple[tuple[str, str | None], ...]) -> None:
    root = ET.Element("ringLayout", {
        "version": "1.0", "referenceWidth": "640", "referenceHeight": "480",
    })
    camera = ET.SubElement(root, "camera", {"workerId": "1", "cameraIndex": "1"})
    for position, flag in specs:
        attrs = {"id": position}
        if flag is not None:
            attrs["isCalibration"] = flag
        node = ET.SubElement(camera, "position", attrs)
        ET.SubElement(node, "roi", {"x1": "0", "y1": "0", "x2": "640", "y2": "480"})
        rings = ET.SubElement(node, "rings")
        for index, cx, cy, radius, colorIndex in SAMPLE_RINGS:
            ET.SubElement(rings, "ring", {
                "index": str(index), "cx": str(cx), "cy": str(cy),
                "radius": str(radius), "color_Index": str(colorIndex),
            })
    ET.ElementTree(root).write(str(path), encoding="UTF-8", xml_declaration=True)


## @brief 写 mapping.xml；每个货位期望色号全 0（与红帧采样一致，命中 none）
def _writeMapping(path: Path, positions: tuple[str, ...]) -> None:
    root = ET.Element("mappingTable", {"version": "1"})
    for index, position in enumerate(positions, start=1):
        ET.SubElement(root, "item", {
            "position": position, "toolId": f"T{index:04d}",
            "colorCodes": "0,0,0,0,0",
        })
    ET.ElementTree(root).write(str(path), encoding="UTF-8", xml_declaration=True)


## @brief 在 tmp_path 内准备引擎三表（生产色表 + 自定义几何/映射），返回配置目录
def _engineConfig(tmpPath: Path, specs: tuple[tuple[str, str | None], ...]) -> str:
    (tmpPath / "color_palette.xml").write_bytes((CONFIG_DIR / "color_palette.xml").read_bytes())
    _writeGeometry(tmpPath / "geometry.xml", specs)
    _writeMapping(tmpPath / "mapping.xml", tuple(position for position, _ in specs))
    return str(tmpPath)


## @brief 在 tmp_path 内准备骨架三表（生产色表 + 生产映射 + 只读骨架几何），返回配置目录
def _skeletonConfig(tmpPath: Path) -> str:
    (tmpPath / "color_palette.xml").write_bytes((CONFIG_DIR / "color_palette.xml").read_bytes())
    (tmpPath / "mapping.xml").write_bytes((CONFIG_DIR / "mapping.xml").read_bytes())
    (tmpPath / "geometry.xml").write_bytes(SKELETON_XML.read_bytes())
    return str(tmpPath)


# 对应验收项 e3-门禁-1：parseAttrBool 把 "1" / "true" / "True" 识别为 True
def testParseAttrBoolTrueTokens() -> None:
    for text in ("1", "true", "True"):
        element = ET.Element("position", {IS_CALIBRATION_ATTR: text})
        assert parseAttrBool(element, IS_CALIBRATION_ATTR, False, "01-01") is True


# 对应验收项 e3-门禁-1：parseAttrBool 把 "0" / "false" / "False" 识别为 False
def testParseAttrBoolFalseTokens() -> None:
    for text in ("0", "false", "False"):
        element = ET.Element("position", {IS_CALIBRATION_ATTR: text})
        assert parseAttrBool(element, IS_CALIBRATION_ATTR, True, "01-01") is False


# 对应验收项 e3-门禁-1：parseAttrBool 属性缺失时返回传入默认值（True 与 False 均验证）
def testParseAttrBoolMissingReturnsDefault() -> None:
    element = ET.Element("position")
    assert parseAttrBool(element, IS_CALIBRATION_ATTR, True, "01-01") is True
    assert parseAttrBool(element, IS_CALIBRATION_ATTR, False, "01-01") is False


# 对应验收项 e3-门禁-1：parseAttrBool 非法值一律抛 EdgeError(CONFIG)
def testParseAttrBoolRejectsInvalid() -> None:
    for text in ("yes", "2", "-1", "abc"):
        element = ET.Element("position", {IS_CALIBRATION_ATTR: text})
        with pytest.raises(EdgeError) as raised:
            parseAttrBool(element, IS_CALIBRATION_ATTR, True, "01-01")
        assert raised.value.code == ErrorCode.CONFIG


# 对应验收项 e3-门禁-2：loader 读 isCalibration=0→False、=1→True，老 XML 缺属性兼容为 True
def testLoaderReadsIsCalibrationWithLegacyDefault(tmp_path: Path) -> None:
    path = tmp_path / "geometry.xml"
    _writeGeometry(path, (("01-01", "0"), ("01-02", "1"), ("01-03", None)))
    table = RingGeometryLoader().load(str(path))
    positions = table.byWorker(1).positions
    assert [(pos.position, pos.isCalibration) for pos in positions] == [
        ("01-01", False),
        ("01-02", True),
        ("01-03", True),
    ]
    assert all(type(pos.isCalibration) is bool for pos in positions)


# 对应验收项 e3-门禁-3：recognizeFrameByWorker 跳过未标定货位，已标定货位照常产出四键条目
def testRecognizeFrameByWorkerSkipsUncalibrated(tmp_path: Path) -> None:
    specs: tuple[tuple[str, str | None], ...] = (
        ("01-01", "0"),
        ("01-02", "1"), ("01-03", "1"), ("01-04", "1"),
        ("01-05", "1"), ("01-06", "1"),
    )
    engine = ColorRingEngine()
    engine.loadModel(_engineConfig(tmp_path, specs))
    items = engine.recognizeFrameByWorker(_redJpeg(), 1)
    assert [item["position"] for item in items] == [
        "01-02", "01-03", "01-04", "01-05", "01-06",
    ]
    assert "01-01" not in [item["position"] for item in items]
    assert set(items[0].keys()) == {"position", "tool_id", "confidence", "alert_type"}
    assert all(item["alert_type"] == ALERT_NONE and item["confidence"] == 1.0 for item in items)


# 对应验收项 e3-门禁-3：infer 入口同样跳过未标定货位，已标定货位照常产出检测项
def testInferSkipsUncalibrated(tmp_path: Path) -> None:
    specs: tuple[tuple[str, str | None], ...] = (
        ("01-01", "0"),
        ("01-02", "1"), ("01-03", "1"), ("01-04", "1"),
        ("01-05", "1"), ("01-06", "1"),
    )
    engine = ColorRingEngine()
    engine.loadModel(_engineConfig(tmp_path, specs))
    detections = engine.infer(_redJpeg())
    positions = [item["position"] for item in detections]
    assert positions == ["01-02", "01-03", "01-04", "01-05", "01-06"]
    assert "01-01" not in positions
    assert all(
        item["alertType"] == ALERT_NONE and item["confidence"] == 1.0
        for item in detections
    )


# 对应验收项 e3-门禁-4：骨架 216 货位全未标定，recognizeFrameByWorker 对任意帧返回空且不抛异常
def testSkeletonGateRecognizesNothing(tmp_path: Path) -> None:
    if not SKELETON_XML.is_file():
        pytest.skip(f"骨架文件不存在: {SKELETON_XML}")
    engine = ColorRingEngine()
    engine.loadModel(_skeletonConfig(tmp_path))
    geometry = engine._geometry
    allPositions = [pos for camera in geometry.cameras for pos in camera.positions]
    assert len(allPositions) == 216
    assert all(pos.isCalibration is False for pos in allPositions)
    assert engine.recognizeFrameByWorker(_redJpeg(), 1) == []
