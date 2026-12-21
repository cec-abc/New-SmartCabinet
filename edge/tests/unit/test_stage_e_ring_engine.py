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
from edge.infra.ring_geometry_loader import RingGeometry, RingSpec
from edge.modules.recognition.color_ring_decision import DEFAULT_EMPTY_COLOR_ID
from edge.modules.recognition.color_ring_engine import (
    ColorRingEngine,
    FrameContext,
)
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
        text = text.replace('colorCodes="0,1,0,0,6"', f'colorCodes="{firstCodes}"')
        mappingPath.write_text(text, encoding="utf-8")
    return str(tmpPath)


## @brief 生成 640x480 红色帧（HSV H=5 落在 0 号红 H[0,9] 区间）并编码为 JPEG 字节
def _redJpeg() -> bytes:
    hsv = np.zeros((480, 640, 3), dtype=np.uint8)
    hsv[:, :] = (5, 255, 255)
    frame = cv2.cvtColor(hsv, cv2.COLOR_HSV2BGR)
    buffer = cv2.imencode(".jpg", frame, [int(cv2.IMWRITE_JPEG_QUALITY), 100])[1]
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
    assert palette.colorOf(5, 255, 255) == 0  # 红色区间 H[0,9]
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


# 对应验收项 e3-失焦防护：构造参数非法时抛 CONFIG，不进入采样
def testRingRobustnessRejectsInvalidParams() -> None:
    with pytest.raises(EdgeError) as ratioRaised:
        ColorRingEngine(ringCoreRatio=0.0)
    assert ratioRaised.value.code == ErrorCode.CONFIG
    with pytest.raises(EdgeError) as ratioHighRaised:
        ColorRingEngine(ringCoreRatio=1.5)
    assert ratioHighRaised.value.code == ErrorCode.CONFIG
    with pytest.raises(EdgeError) as sharpRaised:
        ColorRingEngine(minSharpness=float("nan"))
    assert sharpRaised.value.code == ErrorCode.CONFIG


# 对应验收项 e3-失焦防护：内圈采样只取中心色，忽略边缘混入的底色
def testCoreSamplingIgnoresEdgeBackground(tmp_path: Path) -> None:
    engine = ColorRingEngine(ringCoreRatio=0.5)
    engine.loadModel(_tables(tmp_path))
    palette = cast(Any, engine._palette)
    hsv = np.zeros((100, 100, 3), dtype=np.uint8)
    ## 圆心红色、外圈绿色：半径 20 的环，内圈 0.5 只取半径 10 以内的红色
    gridY, gridX = np.ogrid[0:100, 0:100]
    insideCore = (gridX - 50) ** 2 + (gridY - 50) ** 2 <= 10 ** 2
    hsv[:, :] = (71, 147, 127)  # 绿色背景
    hsv[insideCore] = (6, 147, 127)  # 红色中心
    frame = FrameContext(1.0, 1.0, 100, 100, hsv, np)
    ring = RingSpec(index=1, cx=50, cy=50, radius=20, colorIndex=0)
    code = engine._sampleOneRing(palette, frame, ring)
    assert code == 0  # 内圈红色胜出，未被外圈绿色稀释


# 对应验收项 e3-失焦防护：清晰度低于下限时归一为空位色，不硬判成错误工具
def testLowSharpnessFallsBackToEmpty(tmp_path: Path) -> None:
    engine = ColorRingEngine(minSharpness=1e9)  # 阈值拉满，任何画面都视为失焦
    engine.loadModel(_tables(tmp_path))
    palette = cast(Any, engine._palette)
    hsv = np.zeros((100, 100, 3), dtype=np.uint8)
    hsv[:, :] = (6, 147, 127)
    frame = FrameContext(1.0, 1.0, 100, 100, hsv, np)
    ring = RingSpec(index=1, cx=50, cy=50, radius=20, colorIndex=0)
    code = engine._sampleOneRing(palette, frame, ring)
    assert code == DEFAULT_EMPTY_COLOR_ID


# 对应验收项 e3-失焦防护：部分环失焦判低置信、全环失焦判未检出，均不误报错误工具
def testBlurredRingVerdictIsLowConfidenceOrMissing() -> None:
    from edge.modules.recognition.color_ring_decision import (
        ALERT_LOW_CONFIDENCE,
        ALERT_MISSING,
        classifyRingCode,
    )

    allSharp: tuple[int, ...] = (0, 1, 0, 0, 6)
    partBlurred: tuple[int, ...] = (0, DEFAULT_EMPTY_COLOR_ID, 0, 0, 6)
    allBlurred: tuple[int, ...] = (DEFAULT_EMPTY_COLOR_ID,) * 5
    assert classifyRingCode(partBlurred, allSharp, DEFAULT_EMPTY_COLOR_ID, 0.6).alertType \
        == ALERT_LOW_CONFIDENCE
    assert classifyRingCode(allBlurred, allSharp, DEFAULT_EMPTY_COLOR_ID, 0.6).alertType \
        == ALERT_MISSING
