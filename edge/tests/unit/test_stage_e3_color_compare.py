"""e3 标定软件"点选后双色块对比显示"功能配套单测。"""
## @file edge/tests/unit/test_stage_e3_color_compare.py
## @brief 验证 _actualColorCode 在无帧/有帧下按真实 color_palette.xml
##   返回 0~5 色号或 -1；_drawOverlay 对每个环在圆心下方画期望色/实际色两个带 overlay 标签的
##   矩形色块，且只读显示、不把实际色写回 ring.colorCode；并校验新增色块常量取值合理。
##   另覆盖生产识别口径统一（内圈比例 0.6 + 等权投票）：绿/青绿边界、边缘像素数不改判定、常量取值。
##   GUI 用轻量 CanvasStub 记录 create_rectangle/create_text/create_oval/create_line 调用，
##   不依赖真实 tk 事件循环；新增常量与方法在被测实现尚未落地时表现为单个用例失败而非收集错误。
## @author 袁燕
from __future__ import annotations

from collections import deque
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from edge.infra.color_palette_loader import ColorPaletteLoader
from edge.tools.config_manage import calibration_app as appmod
from edge.tools.config_manage.calibration_app import (
    CANVAS_OVERLAY_TAG,
    COLOR_PRINT_RGB,
    COLOR_UNRECOGNIZED,
    RESERVED_COLOR_CODE,
    CalibrationApp,
    ColorEntry,
    RingPoint,
    detectRingColorVote,
    recognizeColorAt,
)

## @brief 工作区根下的生产配置目录（相对本文件定位，不依赖 pytest 工作目录）
CONFIG_DIR: Path = Path(__file__).resolve().parents[2] / "config"

## @brief 生产色表各色区间中点采样值：H 取区间中点，S/V 取彩色区间中点
##   0红 1橙 2黄绿 3绿 4青绿 5青蓝（6色编码）；白/黑为非六色，识别应返回 -1
CENTER_SAMPLES: dict[int, tuple[int, int, int]] = {
    0: (5, 147, 127),
    1: (20, 147, 127),
    2: (42, 147, 127),
    3: (63, 147, 127),
    4: (83, 147, 127),
    5: (114, 147, 127),
}
## @brief 白色（低饱和高亮）与黑色（全零）：均不命中 0~5 六色区间
WHITE_SAMPLE: tuple[int, int, int] = (0, 20, 230)
BLACK_SAMPLE: tuple[int, int, int] = (0, 0, 0)


## @brief 用真实 color_palette.xml 装载 0~5 已标定条目 + 10 号 reserved 色表
def _productionEntries() -> dict[int, ColorEntry]:
    palette = ColorPaletteLoader().load(str(CONFIG_DIR / "color_palette.xml"))
    entries: dict[int, ColorEntry] = {
        spec.id: ColorEntry(
            code=spec.id,
            hMin=spec.hMin,
            hMax=spec.hMax,
            sMin=spec.sMin,
            sMax=spec.sMax,
            vMin=spec.vMin,
            vMax=spec.vMax,
            isConfigured=True,
        )
        for spec in palette.colors
        if spec.id != RESERVED_COLOR_CODE
    }
    entries[RESERVED_COLOR_CODE] = ColorEntry(code=RESERVED_COLOR_CODE)
    return entries


## @brief 造一帧 HSV：按 discs=(cx,cy,hsv) 在若干位置填半径 discRadius 的纯色圆盘
def _discFrame(
    shape: tuple[int, int],
    discs: tuple[tuple[int, int, tuple[int, int, int]], ...],
    discRadius: int = 12,
) -> np.ndarray:
    frame: np.ndarray = np.zeros((shape[0], shape[1], 3), dtype=np.uint8)
    gridY, gridX = np.ogrid[0:shape[0], 0:shape[1]]
    for cx, cy, hsv in discs:
        frame[(gridX - cx) ** 2 + (gridY - cy) ** 2 <= discRadius ** 2] = hsv
    return frame


## @brief 造合成帧：radius 圆盘外环填 edgeHsv，内圈(coreRadius=radius*ACTUAL_CORE_RATIO)填 centerHsv
##   返回 (帧, cx, cy, 内圈像素数)，内圈像素数供断言 votes 精确值
def _coreEdgeFrame(
    centerHsv: tuple[int, int, int],
    edgeHsv: tuple[int, int, int],
    radius: int,
) -> tuple[np.ndarray, int, int, int]:
    pad: int = 2
    cx: int = radius + pad
    cy: int = radius + pad
    size: int = 2 * (radius + pad) + 1
    frame: np.ndarray = np.zeros((size, size, 3), dtype=np.uint8)
    gridY, gridX = np.ogrid[0:size, 0:size]
    distSq: np.ndarray = (gridX - cx) ** 2 + (gridY - cy) ** 2
    frame[distSq <= radius ** 2] = edgeHsv
    coreRadius: float = radius * appmod.ACTUAL_CORE_RATIO
    coreMask: np.ndarray = distSq <= coreRadius ** 2
    frame[coreMask] = centerHsv
    return frame, cx, cy, int(np.count_nonzero(coreMask))


## @brief 造稀疏内圈帧：coreCount 个内圈像素填 coreHsv，edgeCount 个外环像素填 edgeHsv
##   其余像素纯黑不计票
def _sparseVoteFrame(
    coreHsv: tuple[int, int, int],
    edgeHsv: tuple[int, int, int],
    coreCount: int,
    edgeCount: int,
) -> tuple[np.ndarray, int, int]:
    radius: int = 3
    pad: int = 2
    cx: int = radius + pad
    cy: int = radius + pad
    size: int = 2 * (radius + pad) + 1
    frame: np.ndarray = np.zeros((size, size, 3), dtype=np.uint8)
    gridY, gridX = np.ogrid[0:size, 0:size]
    distSq: np.ndarray = (gridX - cx) ** 2 + (gridY - cy) ** 2
    coreRadius: float = radius * appmod.ACTUAL_CORE_RATIO
    corePoints: np.ndarray = np.argwhere(distSq <= coreRadius ** 2)[:coreCount]
    edgePoints: np.ndarray = np.argwhere(
        (distSq > coreRadius ** 2) & (distSq <= radius ** 2)
    )[:edgeCount]
    for pointY, pointX in corePoints:
        frame[pointY, pointX] = coreHsv
    for pointY, pointX in edgePoints:
        frame[pointY, pointX] = edgeHsv
    return frame, cx, cy


## @brief 轻量画布桩：只记录叠加层绘制调用，供断言 fill / tags / 调用次数
class _CanvasStub:
    def __init__(self) -> None:
        self.rectangles: list[tuple[tuple[object, ...], dict[str, object]]] = []
        self.texts: list[tuple[tuple[object, ...], dict[str, object]]] = []
        self.ovals: list[tuple[tuple[object, ...], dict[str, object]]] = []
        self.lines: list[tuple[tuple[object, ...], dict[str, object]]] = []
        self.deleted: list[tuple[tuple[object, ...], dict[str, object]]] = []

    def delete(self, *args: object, **kwargs: object) -> None:
        self.deleted.append((args, kwargs))

    def create_rectangle(self, *args: object, **kwargs: object) -> int:
        self.rectangles.append((args, kwargs))
        return len(self.rectangles)

    def create_text(self, *args: object, **kwargs: object) -> int:
        self.texts.append((args, kwargs))
        return len(self.texts)

    def create_oval(self, *args: object, **kwargs: object) -> int:
        self.ovals.append((args, kwargs))
        return len(self.ovals)

    def create_line(self, *args: object, **kwargs: object) -> int:
        self.lines.append((args, kwargs))
        return len(self.lines)

    ## @brief 提供画布可见尺寸桩（固定值，避免依赖真实 tk）
    def winfo_width(self) -> int:
        return 400

    def winfo_height(self) -> int:
        return 300


## @brief 构造绕过 __init__ 的裸 app，只填 _drawOverlay / _actualColorCode 需要的状态
def _overlayApp(
    rings: list[RingPoint], hsvFrame: np.ndarray, entries: dict[int, ColorEntry]
) -> Any:
    app: Any = object.__new__(CalibrationApp)
    app._actualColorCodeCache = {}
    app._actualColorStable = {}
    app._canvas = _CanvasStub()
    app._roi = None
    app._dragStart = None
    app._dragCurrent = None
    app._rings = rings
    app._roiZoomActive = False
    app._roiZoomOrigin = (0, 0)
    app._displayScale = 1.0
    app._canvasViewportWidth = 400
    app._canvasViewportHeight = 300
    app._calibrationSettings = appmod.CalibrationSettings(
        ringRadius=6, sampleRadius=1, minRingDistance=6, markerMinRadius=2,
    )
    app._colorEntries = entries
    app._hsvFrame = hsvFrame
    return app


## @brief 把 fill 值归一成 (R,G,B) 元组，兼容 RGB 元组 / #RRGGBB / "R G B" 三种写法
def _rgbOf(value: object) -> tuple[int, int, int] | None:
    if isinstance(value, (tuple, list)) and len(value) == 3:
        return (int(value[0]), int(value[1]), int(value[2]))
    if isinstance(value, str):
        text = value.strip()
        if text.startswith("#") and len(text) == 7:
            return (int(text[1:3], 16), int(text[3:5], 16), int(text[5:7], 16))
        parts = text.split()
        if len(parts) == 3 and all(part.isdigit() for part in parts):
            return (int(parts[0]), int(parts[1]), int(parts[2]))
    return None


## @brief 构造三个环：期望色 0/3/5，圆心处实际色分别为橙(1,相邻错位)/青绿(4,相邻错位)/白(-1)
def _compareRings() -> list[RingPoint]:
    return [
        RingPoint(index=1, cx=50, cy=50, radius=6, colorCode=0),
        RingPoint(index=2, cx=150, cy=50, radius=6, colorCode=3),
        RingPoint(index=3, cx=250, cy=50, radius=6, colorCode=5),
    ]


## @brief 与 _compareRings 匹配的帧：圆心 1 橙(相邻错位)、圆心 2 青绿(相邻错位)、圆心 3 白
def _compareFrame() -> np.ndarray:
    return _discFrame(
        (100, 300),
        (
            (50, 50, CENTER_SAMPLES[1]),
            (150, 50, CENTER_SAMPLES[4]),
            (250, 50, WHITE_SAMPLE),
        ),
    )


## @brief 构造五个环的测试夹具：index 1~5、期望色 0~4、圆心在画布可见宽度内横排
def _legendRings() -> list[RingPoint]:
    return [
        RingPoint(index=ringIndex, cx=40 + ringIndex * 55, cy=50,
                  radius=6, colorCode=ringIndex - 1)
        for ringIndex in range(1, 6)
    ]


## @brief 与 _legendRings 匹配的帧：每个圆心填对应期望色的采样值，保证实际色可被识别
def _legendFrame() -> np.ndarray:
    return _discFrame(
        (100, 400),
        tuple((40 + ringIndex * 55, 50, CENTER_SAMPLES[ringIndex - 1])
              for ringIndex in range(1, 6)),
    )


# 对应验收项 1：_actualColorCode 在 self._hsvFrame 为 None 时返回 COLOR_UNRECOGNIZED(-1)
def testActualColorCodeReturnsMinusOneWithoutFrame() -> None:
    app: Any = object.__new__(CalibrationApp)
    app._actualColorCodeCache = {}
    app._actualColorStable = {}
    app._hsvFrame = None
    app._colorEntries = _productionEntries()
    assert app._actualColorCode(100, 100) == COLOR_UNRECOGNIZED
    assert app._actualColorCode(100, 100) == -1


# 对应验收项 2：_actualColorCode 有帧时按真实色表识别红→0、绿→3，白/黑→-1
def testActualColorCodeRecognizesRedGreenAndRejectsWhiteBlack() -> None:
    app: Any = object.__new__(CalibrationApp)
    app._actualColorCodeCache = {}
    app._actualColorStable = {}
    app._colorEntries = _productionEntries()
    app._hsvFrame = _discFrame(
        (200, 200),
        (
            (50, 50, CENTER_SAMPLES[0]),
            (150, 50, CENTER_SAMPLES[3]),
            (50, 150, WHITE_SAMPLE),
            (150, 150, BLACK_SAMPLE),
        ),
    )
    assert app._actualColorCode(50, 50) == 0
    assert app._actualColorCode(150, 50) == 3
    assert app._actualColorCode(50, 150) == COLOR_UNRECOGNIZED
    assert app._actualColorCode(150, 150) == COLOR_UNRECOGNIZED


# 对应验收项 2：_actualColorCode 的返回值与 recognizeColorAt 同口径，且恒落在 0~5 或 -1
def testActualColorCodeMatchesRecognizeColorAtContract() -> None:
    entries = _productionEntries()
    frame = _discFrame((200, 200), ((100, 100, CENTER_SAMPLES[0]),))
    app: Any = object.__new__(CalibrationApp)
    app._actualColorCodeCache = {}
    app._actualColorStable = {}
    app._colorEntries = entries
    app._hsvFrame = frame
    expected = recognizeColorAt(frame, 100, 100, entries)
    assert expected == 0
    assert app._actualColorCode(100, 100) == expected
    blank: Any = object.__new__(CalibrationApp)
    blank._actualColorCodeCache = {}
    blank._actualColorStable = {}
    blank._colorEntries = entries
    blank._hsvFrame = np.zeros((5, 5, 3), dtype=np.uint8)
    assert blank._actualColorCode(2, 2) == COLOR_UNRECOGNIZED


# 对应验收项 3：_drawOverlay 每环画恰好 2 个带 fill 的矩形，上=期望色/下=实际色，全部带 overlay tag
def testDrawOverlayDrawsTwoSwatchesPerRingWithOverlayTag() -> None:
    entries = _productionEntries()
    app = _overlayApp(_compareRings(), _compareFrame(), entries)
    CalibrationApp._drawOverlay(app)
    fillRects = [
        (args, kwargs)
        for args, kwargs in app._canvas.rectangles
        if kwargs.get("fill") not in (None, "")
    ]
    ## 圆心对比色块在圆心(cy=50)附近，按 y 筛出圆心色块
    swatchRects = [
        (args, kwargs) for args, kwargs in fillRects
        if float(args[1]) < app._canvasViewportHeight / 2
    ]
    assert len(swatchRects) == 2 * len(app._rings) == 6
    assert all(kwargs.get("tags") == CANVAS_OVERLAY_TAG for _args, kwargs in fillRects)
    unrecognizedFill = appmod.SWATCH_UNRECOGNIZED_FILL
    expectedPairs = [
        (COLOR_PRINT_RGB[0], COLOR_PRINT_RGB[1]),
        (COLOR_PRINT_RGB[3], COLOR_PRINT_RGB[4]),
        (COLOR_PRINT_RGB[5], None),  # None 表示该 fill 应直接等于 SWATCH_UNRECOGNIZED_FILL
    ]
    for (argsUpper, kwUpper), (argsLower, kwLower), ring, (expUp, expLow) in zip(
        swatchRects[0::2], swatchRects[1::2], app._rings, expectedPairs
    ):
        assert _rgbOf(kwUpper["fill"]) == expUp
        if expLow is None:
            assert kwLower["fill"] == unrecognizedFill
        else:
            assert _rgbOf(kwLower["fill"]) == expLow
        ## 色块应位于圆心下方，且实际色块在期望色块下方
        upperCenterY = (float(argsUpper[1]) + float(argsUpper[3])) / 2
        lowerCenterY = (float(argsLower[1]) + float(argsLower[3])) / 2
        assert upperCenterY > ring.cy
        assert lowerCenterY > upperCenterY


# 对应验收项 3：_drawOverlay 的所有叠加层绘制调用（含 oval/text）都带 CANVAS_OVERLAY_TAG
def testDrawOverlayAllPaintedItemsCarryOverlayTag() -> None:
    app = _overlayApp(_compareRings(), _compareFrame(), _productionEntries())
    CalibrationApp._drawOverlay(app)
    calls = app._canvas.rectangles + app._canvas.ovals + app._canvas.texts + app._canvas.lines
    assert len(calls) > 0
    assert all(kwargs.get("tags") == CANVAS_OVERLAY_TAG for _args, kwargs in calls)


# 对应验收项 4：_drawOverlay 只做显示对比，不把 _actualColorCode 的结果写回 ring.colorCode
def testDrawOverlayDoesNotWriteBackColorCode() -> None:
    rings = _compareRings()
    app = _overlayApp(rings, _compareFrame(), _productionEntries())
    before = [ring.colorCode for ring in rings]
    app._actualColorCode(50, 50)  # 实际色为绿(3)，与期望红(0)不同
    CalibrationApp._drawOverlay(app)
    after = [ring.colorCode for ring in app._rings]
    assert before == [0, 3, 5]
    assert after == before
    assert app._rings[0].colorCode != app._actualColorCode(50, 50)


# 对应验收项 5：新增色块常量存在且取值合理（尺寸正数、间距非负、标签非空、填充色合法）
def testSwatchConstantsExistAndAreReasonable() -> None:
    swatchSize = appmod.SWATCH_SIZE_PX
    swatchGap = appmod.SWATCH_GAP_PX
    assert isinstance(swatchSize, int) and swatchSize > 0
    assert isinstance(swatchGap, int) and swatchGap >= 0
    unrecognizedFill = appmod.SWATCH_UNRECOGNIZED_FILL
    assert isinstance(unrecognizedFill, str) and unrecognizedFill.startswith("#")
    assert len(unrecognizedFill) == 7
    assert all(ch in "0123456789abcdefABCDEF" for ch in unrecognizedFill[1:])
    for labelName in ("EXPECTED_SWATCH_LABEL", "ACTUAL_SWATCH_LABEL", "SWATCH_UNRECOGNIZED_TEXT"):
        label = getattr(appmod, labelName)
        assert isinstance(label, str) and len(label) > 0
    sampleRadius = appmod.ACTUAL_SAMPLE_RADIUS
    assert isinstance(sampleRadius, int) and sampleRadius > 0
    ## 实际色缓存帧数固定 9
    cacheFrames = getattr(appmod, "ACTUAL_COLOR_CACHE_FRAMES")
    assert isinstance(cacheFrames, int) and cacheFrames == 9


# 对应验收项 2：_actualColorCode 改为连续确认语义，交替色不翻转稳定值
def testActualColorCodeMajorityVoteStabilizesFlicker(monkeypatch: pytest.MonkeyPatch) -> None:
    entries = _productionEntries()
    frame = _discFrame((200, 200), ((100, 100, CENTER_SAMPLES[3]),))
    center: tuple[int, int] = (100, 100)
    confirmFrames = appmod.ACTUAL_CONFIRM_FRAMES
    cacheFrames = appmod.ACTUAL_COLOR_CACHE_FRAMES
    assert confirmFrames == 5
    assert cacheFrames == 9

    ## 先连续5帧青绿(4)建立稳定值；再喂交替 [3,4,...]；末尾连续5帧全3验证重新确认
    flickerSequence = (3, 4, 3, 4, 3, 4, 3, 4, 3)
    codes = iter((4,) * confirmFrames + flickerSequence + (3,) * confirmFrames)

    def _fakeRecognize(*_args: object, **_kwargs: object) -> int:
        return next(codes)

    monkeypatch.setattr(appmod, "recognizeColorAt", _fakeRecognize)
    app: Any = object.__new__(CalibrationApp)
    app._actualColorCodeCache = {}
    app._actualColorStable = {}
    app._colorEntries = entries
    app._hsvFrame = frame

    ## 连续5帧 4：满足确认条件，稳定值=4，9帧 deque 容量仍为 ACTUAL_COLOR_CACHE_FRAMES
    for _ in range(confirmFrames):
        result = app._actualColorCode(100, 100)
    assert app._actualColorStable.get(center) == 4
    assert result == 4
    assert app._actualColorCodeCache[center].maxlen == cacheFrames

    ## 交替9帧：3 在9帧窗口占5票（旧多数票语义会翻成3），但最近5帧不一致，稳定值维持4
    for _ in flickerSequence:
        result = app._actualColorCode(100, 100)
    assert app._actualColorStable.get(center) == 4
    assert result == 4

    ## 末尾连续5帧全3：满足确认条件，稳定值更新为3
    for _ in range(confirmFrames):
        result = app._actualColorCode(100, 100)
    assert app._actualColorStable.get(center) == 3
    assert result == 3


# 对应验收项 2：切货位 / 清当前 / 换相机入口调用 _clearActualColorCache 后缓存清空
def testActualColorCacheClearedOnPositionChange() -> None:
    app: Any = object.__new__(CalibrationApp)
    cacheFrames = getattr(appmod, "ACTUAL_COLOR_CACHE_FRAMES", 9)
    app._actualColorCodeCache = {
        (50, 50): deque([3, 4, 3], maxlen=cacheFrames),
        (150, 50): deque([0, 0, 0], maxlen=cacheFrames),
    }
    app._actualColorStable = {}
    assert len(app._actualColorCodeCache) == 2
    app._clearActualColorCache()
    assert app._actualColorCodeCache == {}


# 对应验收项 3：双色块文字按"期{码} {名称}/实{码} {名称}"显示，未识别显示"未识别"
def testActualSwatchTextShowsCodeAndName() -> None:
    app = _overlayApp(_compareRings(), _compareFrame(), _productionEntries())
    CalibrationApp._drawOverlay(app)
    texts = [str(kwargs.get("text", "")) for _args, kwargs in app._canvas.texts]
    colorNames: tuple[str, ...] = appmod.COLOR_NAMES
    ## 期望块：三个环期望色 0/3/5，文字应含"期{code} {名称}"
    assert any(
        f"期{code} {colorNames[code]}" in text
        for code in (0, 3, 5)
        for text in texts
    )
    ## 实际块：圆心 1 橙(1,相邻错位)、圆心 2 青绿(4,相邻错位)，文字应含"实{code} {名称}"
    assert any(
        f"实{code} {colorNames[code]}" in text for code in (1, 4) for text in texts
    )
    ## 圆心 3 实际色为白(-1)，实际块文字应含"未识别"
    assert any("未识别" in text for text in texts)


# 对应验收项 2：_actualColorCode 基准识别调用 recognizeColorAt 时传入 ACTUAL_SAMPLE_RADIUS(2)
def testActualSampleRadiusUsed(monkeypatch: pytest.MonkeyPatch) -> None:
    entries = _productionEntries()
    frame = _discFrame((200, 200), ((100, 100, CENTER_SAMPLES[3]),))
    app: Any = object.__new__(CalibrationApp)
    app._actualColorCodeCache = {}
    app._actualColorStable = {}
    app._colorEntries = entries
    app._hsvFrame = frame
    captured: list[int] = []

    def _fakeRecognize(
        _frame: np.ndarray, _cx: int, _cy: int, _colors: object, radius: int = 1,
    ) -> int:
        captured.append(radius)
        return 3

    monkeypatch.setattr(appmod, "recognizeColorAt", _fakeRecognize)
    assert app._actualColorCode(100, 100) == 3
    assert appmod.ACTUAL_SAMPLE_RADIUS == 2
    assert captured == [appmod.ACTUAL_SAMPLE_RADIUS]


# 对应验收项 3：圆心下方色块尺寸固定为 SWATCH_SIZE_PX，不随 displayScale 放大
def testSwatchSizeFixedNotScaled() -> None:
    app = _overlayApp(_compareRings(), _compareFrame(), _productionEntries())
    app._displayScale = 16.0
    CalibrationApp._drawOverlay(app)
    fillRects = [
        (args, kwargs) for args, kwargs in app._canvas.rectangles
        if kwargs.get("fill") not in (None, "")
    ]
    assert len(fillRects) >= 2 * len(app._rings)
    widths = {int(args[2]) - int(args[0]) for args, _kwargs in fillRects}
    ## 固定尺寸：宽度集合应含 18，不应出现 18*16=288（随缩放放大的旧行为）
    assert appmod.SWATCH_SIZE_PX in widths
    assert appmod.SWATCH_SIZE_PX * 16 not in widths


# 对应验收项 3：一次 _drawOverlay 中每环 _actualColorCode 仅调用 1 次，避免重复写入缓存
def testLegendReusesActualCodeNoDoubleAppend(monkeypatch: pytest.MonkeyPatch) -> None:
    rings = _legendRings()
    app = _overlayApp(rings, _legendFrame(), _productionEntries())
    realActualColorCode = CalibrationApp._actualColorCode
    calls: list[tuple[int, int]] = []

    def _countingActualColorCode(self: Any, cx: int, cy: int) -> int:
        calls.append((cx, cy))
        return realActualColorCode(self, cx, cy)

    monkeypatch.setattr(CalibrationApp, "_actualColorCode", _countingActualColorCode)
    CalibrationApp._drawOverlay(app)
    assert len(calls) == len(rings)
    assert calls == [(ring.cx, ring.cy) for ring in rings]


# 对应验收项 e3-识别口径统一：中心 H=73(青绿4)/边缘 H=72(绿3) 内圈采样判4，反向判3，agreement 达标
def testGreenCyanBoundaryStableWithCoreSampling() -> None:
    entries = _productionEntries()
    frame, cx, cy, corePixels = _coreEdgeFrame((73, 147, 127), (72, 147, 127), 3)
    code, agreement, votes = detectRingColorVote(frame, cx, cy, 3, entries)
    assert code == 4
    assert agreement == pytest.approx(1.0)
    assert agreement >= appmod.RING_VOTE_CONFIDENCE_MIN
    assert votes == corePixels
    assert votes == 9

    frame, cx, cy, corePixels = _coreEdgeFrame((72, 147, 127), (73, 147, 127), 3)
    code, agreement, votes = detectRingColorVote(frame, cx, cy, 3, entries)
    assert code == 3
    assert agreement == pytest.approx(1.0)
    assert agreement >= appmod.RING_VOTE_CONFIDENCE_MIN
    assert votes == corePixels
    assert votes == 9


# 对应验收项 e3-识别口径统一：内圈5像素青绿/边缘绿翻倍仍判4，等权投票不被边缘像素数驱动
def testEqualWeightVotingMatchesProduction() -> None:
    entries = _productionEntries()
    frameTen, cx, cy = _sparseVoteFrame((80, 147, 127), (70, 147, 127), 9, 10)
    codeTen, agreeTen, votesTen = detectRingColorVote(frameTen, cx, cy, 3, entries)
    assert codeTen == 4
    assert agreeTen == pytest.approx(1.0)
    assert votesTen == 9

    frameTwenty, cx, cy = _sparseVoteFrame((80, 147, 127), (70, 147, 127), 9, 20)
    codeTwenty, agreeTwenty, votesTwenty = detectRingColorVote(
        frameTwenty, cx, cy, 3, entries
    )
    assert codeTwenty == 4
    assert agreeTwenty == pytest.approx(1.0)
    assert agreeTwenty == agreeTen
    assert votesTwenty == votesTen
    assert votesTwenty == 9


# 对应验收项 e3-识别口径统一：ACTUAL_CORE_RATIO 常量为 float 且取值 0.6，与生产引擎内圈比例一致
def testActualCoreRatioConstant() -> None:
    ratio = appmod.ACTUAL_CORE_RATIO
    assert isinstance(ratio, float)
    assert ratio == pytest.approx(0.6)


# 对应验收项 2：基准半径未识别时用补充半径重识，命中即返回；基准命中时不回退
def testAdaptiveRadiusFallback(monkeypatch: pytest.MonkeyPatch) -> None:
    entries = _productionEntries()
    frame = _discFrame((200, 200), ((100, 100, CENTER_SAMPLES[3]),))
    baseRadius = appmod.ACTUAL_SAMPLE_RADIUS
    fallbackRadius = getattr(appmod, "ACTUAL_FALLBACK_RADIUS", -1)
    radii: list[int] = []

    def _fakeRecognize(
        _frame: np.ndarray, _cx: int, _cy: int, _colors: object, radius: int = 1,
    ) -> int:
        radii.append(radius)
        return COLOR_UNRECOGNIZED if radius == baseRadius else 3

    monkeypatch.setattr(appmod, "recognizeColorAt", _fakeRecognize)
    app: Any = object.__new__(CalibrationApp)
    app._actualColorCodeCache = {}
    app._actualColorStable = {}
    app._colorEntries = entries
    app._hsvFrame = frame
    assert app._actualColorCode(100, 100) == 3
    assert radii == [baseRadius, fallbackRadius]
    assert radii == [2, 3]

    ## 基准即命中时不触发回退
    radii.clear()
    def _fakeHit(
        _frame: np.ndarray, _cx: int, _cy: int, _colors: object, radius: int = 1,
    ) -> int:
        radii.append(radius)
        return 3

    monkeypatch.setattr(appmod, "recognizeColorAt", _fakeHit)
    appHit: Any = object.__new__(CalibrationApp)
    appHit._actualColorCodeCache = {}
    appHit._actualColorStable = {}
    appHit._colorEntries = entries
    appHit._hsvFrame = frame
    assert appHit._actualColorCode(100, 100) == 3
    assert radii == [appmod.ACTUAL_SAMPLE_RADIUS]
    assert radii == [2]


# 对应验收项 2：取色常量取值——确认5帧/基准半径2(5取3)/回退半径3(9取6)/缓存9帧
def testConfirmFramesConstant() -> None:
    assert getattr(appmod, "ACTUAL_CONFIRM_FRAMES", -1) == 5
    assert appmod.ACTUAL_SAMPLE_RADIUS == 2
    assert getattr(appmod, "ACTUAL_FALLBACK_RADIUS", -1) == 3
    assert appmod.ACTUAL_COLOR_CACHE_FRAMES == 9
    assert appmod.RING_VOTE_VALID_RATIO_MIN == pytest.approx(0.6)


# 对应验收项 2：_clearActualColorCache 同时清空 9 帧缓存 deque 与稳定值字典 _actualColorStable
def testStableCacheCleared() -> None:
    app: Any = object.__new__(CalibrationApp)
    cacheFrames = appmod.ACTUAL_COLOR_CACHE_FRAMES
    app._actualColorCodeCache = {
        (50, 50): deque([3, 4, 3], maxlen=cacheFrames),
        (150, 50): deque([0, 0, 0], maxlen=cacheFrames),
    }
    app._actualColorStable = {(50, 50): 4, (150, 50): 0}
    assert len(app._actualColorCodeCache) == 2
    assert len(app._actualColorStable) == 2
    app._clearActualColorCache()
    assert app._actualColorCodeCache == {}
    assert app._actualColorStable == {}


# 对应验收项：有效像素占比门限——零星反光(占比20%/40%)判未识别，真卡占比60%仍判色号
def testValidRatioRejectsSparseReflection() -> None:
    entries = _productionEntries()
    orange = CENTER_SAMPLES[1]
    blueReflect = (98, 176, 169)
    dark = (13, 21, 81)
    ## radius=3内圈9点：1蓝反光+8暗(占比11%)、3蓝+6暗(33%)必须判未识别
    frame1, cx1, cy1 = _sparseVoteFrame(blueReflect, dark, 1, 8)
    assert detectRingColorVote(frame1, cx1, cy1, 3, entries)[0] is None
    frame2, cx2, cy2 = _sparseVoteFrame(blueReflect, dark, 3, 6)
    assert detectRingColorVote(frame2, cx2, cy2, 3, entries)[0] is None
    ## 6个真色卡+3个暗(占比67%>0.6)：仍应判出橙1
    frame3, cx3, cy3 = _sparseVoteFrame(orange, dark, 6, 3)
    assert detectRingColorVote(frame3, cx3, cy3, 3, entries)[0] == 1
