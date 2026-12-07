"""色环识别改造 e2 单元测试：合成 JPEG 经引擎采样、判定并产出协议四键条目。"""
## @file edge/tests/unit/test_stage_e_ring_engine.py
## @brief e2 引擎：三表临时 XML 装载、合成红色 JPEG 走 recognizeFrameByWorker / infer，
##  强类型直接对接 e1 loader 装载的几何/调色板/映射
## @author 袁燕
from __future__ import annotations

from pathlib import Path
from typing import Any, cast

import pytest

from edge.exceptions import EdgeError, ErrorCode
from edge.infra.ring_geometry_loader import RingGeometry
from edge.modules.recognition.color_ring_engine import ColorRingEngine
from edge.modules.recognition.recognition_utils import ALERT_NONE

## @brief 工作区根下的生产配置目录，作为临时三表的复制来源
CONFIG_DIR: Path = Path(__file__).resolve().parents[2] / "config"
## @brief 复制临时三表时首个货位的期望色号（与真实 mapping.xml 不同，用于验证 none 命中）
ALL_RED_CODES: str = "0,0,0,0,0"

np = pytest.importorskip("numpy")
cv2 = pytest.importorskip("cv2")


## @brief 把生产三表复制到临时目录，可替换首个货位的期望色号
def _tables(tmpPath: Path, firstCodes: str | None = None) -> str:
    for name in ("color_palette.xml", "geometry.xml", "mapping.xml"):
        (tmpPath / name).write_bytes((CONFIG_DIR / name).read_bytes())
    if firstCodes is not None:
        mappingPath = tmpPath / "mapping.xml"
        text = mappingPath.read_text(encoding="utf-8")
        text = text.replace('colorCodes="0,1,0,0,5"', f'colorCodes="{firstCodes}"')
        mappingPath.write_text(text, encoding="utf-8")
    return str(tmpPath)


## @brief 生成 640x480 纯红 BGR 帧并编码为 JPEG 字节
def _redJpeg() -> bytes:
    frame = np.zeros((480, 640, 3), dtype=np.uint8)
    frame[:, :] = (0, 0, 255)
    buffer = cv2.imencode(".jpg", frame)[1]
    assert len(buffer) > 0
    return bytes(buffer.tobytes())


# 对应验收项 e2-2：引擎从临时三表一次性装载三份配置，未装载态不得放行
def testLoadModelAcceptsThreeTempXmlTables(tmp_path: Path) -> None:
    engine = ColorRingEngine()
    with pytest.raises(EdgeError) as notLoaded:
        engine.recognizeFrameByWorker(_redJpeg(), 1)
    assert notLoaded.value.code == ErrorCode.CONFIG
    engine.loadModel(_tables(tmp_path, ALL_RED_CODES))
    assert engine._loaded is True
    palette = cast(Any, engine._palette)
    assert palette.colorOf(0, 255, 255) == 0
    mapping = cast(Any, engine._mapping)
    geometry = cast(RingGeometry, engine._geometry)
    assert mapping.byPosition("01-01").toolId == "C01-T0007"
    assert geometry.referenceWidth == 640


# 对应验收项 e2-2：临时目录缺 mapping.xml 时 loadModel 当场 Fail-Fast
def testLoadModelFailsFastOnMissingTable(tmp_path: Path) -> None:
    configDir = _tables(tmp_path)
    (tmp_path / "mapping.xml").unlink()
    with pytest.raises(EdgeError) as raised:
        ColorRingEngine().loadModel(configDir)
    assert raised.value.code == ErrorCode.CONFIG


# 对应验收项 e2-2：真实 e1 几何对象 + 合成红图按 worker 识别应返回五个四键条目
def testRecognizeFrameByWorkerWithRealLoadedGeometry(tmp_path: Path) -> None:
    engine = ColorRingEngine()
    engine.loadModel(_tables(tmp_path, ALL_RED_CODES))
    items = engine.recognizeFrameByWorker(_redJpeg(), 1)
    assert len(items) == 5
    assert items[0] == {
        "position": "01-01", "tool_id": "C01-T0007",
        "confidence": 1.0, "alert_type": "none",
    }


# 对应验收项 e2-2：合成红图经采样判定产出五个四键条目，键集精确且五货位齐全
def testRecognizeFrameByWorkerEmitsFourKeyItemsForAllPositions(tmp_path: Path) -> None:
    engine = ColorRingEngine()
    engine.loadModel(_tables(tmp_path, ALL_RED_CODES))
    items = engine.recognizeFrameByWorker(_redJpeg(), 1)
    assert len(items) == 5
    assert set(items[0].keys()) == {"position", "tool_id", "confidence", "alert_type"}
    assert items[0] == {
        "position": "01-01", "tool_id": "C01-T0007",
        "confidence": 1.0, "alert_type": "none",
    }
    assert [item["position"] for item in items] == [
        "01-01", "01-02", "01-03", "01-04", "01-05",
    ]


# 对应验收项 e2-2：infer 入口返回带内部扩展字段的检测项，实际色环码与期望码可核对，
#  box 为缩放后的 ROI 四角点
def testInferReturnsDetectionItemsWithRingCodes(tmp_path: Path) -> None:
    engine = ColorRingEngine()
    engine.loadModel(_tables(tmp_path, ALL_RED_CODES))
    detections = engine.infer(_redJpeg())
    assert len(detections) == 5
    first = detections[0]
    assert first["position"] == "01-01"
    assert first["tool_id"] == "C01-T0007"
    assert first["ringCodes"] == (0, 0, 0, 0, 0)
    assert first["expectedCodes"] == (0, 0, 0, 0, 0)
    assert first["alertType"] == ALERT_NONE
    assert first["confidence"] == 1.0
    assert first["box"] == [40.0, 40.0, 200.0, 200.0]


# 对应验收项 e2-2：workerId 非正整数时按约定抛 CONFIG，不进入采样
def testRecognizeFrameByWorkerRejectsNonPositiveWorkerId(tmp_path: Path) -> None:
    engine = ColorRingEngine()
    engine.loadModel(_tables(tmp_path))
    with pytest.raises(EdgeError) as raised:
        engine.recognizeFrameByWorker(_redJpeg(), 0)
    assert raised.value.code == ErrorCode.CONFIG
