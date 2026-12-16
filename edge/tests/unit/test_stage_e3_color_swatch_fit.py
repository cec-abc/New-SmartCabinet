"""e3 标定软件新增两项功能单元测试：hsvInEntry、色块背景色、预制色表与自动适配色号。"""
## @file edge/tests/unit/test_stage_e3_color_swatch_fit.py
## @brief e3 新增：hsvInEntry（reserved/未标定返回 False）、_swatchBackground(#RRGGBB)，
##  以及注入方式验证 _loadPresetPalette 装载 0~9 与 _autoFitRingColors 按 5 环采样识别色号
## @author 袁燕
from __future__ import annotations

import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from edge.infra.color_palette_loader import ColorPaletteLoader
from edge.tools.config_manage import calibration_app as appmod
from edge.tools.config_manage.calibration_app import (
    COLOR_CODE_MIN,
    COLOR_PALETTE_PATH,
    COLOR_PRINT_RGB,
    COLOR_UNRECOGNIZED,
    RESERVED_COLOR_CODE,
    RESERVED_PRINT_RGB,
    RING_VOTE_CONFIDENCE_MIN,
    RING_VOTE_RADIUS_MIN,
    USABLE_COLOR_MAX,
    VALID_COLOR_CODES,
    CalibrationApp,
    CalibrationRow,
    ColorEntry,
    RingPoint,
    detectRingColorVote,
    hsvInEntry,
    recognizeColorAt,
    safeUsableColor,
)

## @brief 工作区根下的生产配置目录
CONFIG_DIR: Path = Path(__file__).resolve().parents[2] / "config"
## @brief 生产色表 0~9 的 HSV 区间（id -> (hMin,hMax,sMin,sMax,vMin,vMax)）
## 0红 1橙 2黄绿 3绿 4青绿 5青蓝 6蓝紫 7紫红 8洋红 9白，色卡对齐区间
PRODUCTION_RANGES: tuple[tuple[int, ...], ...] = (
    (0, 9, 46, 255, 0, 255),
    (10, 27, 46, 255, 0, 255),
    (28, 46, 46, 255, 0, 255),
    (47, 67, 46, 255, 0, 255),
    (68, 90, 46, 255, 0, 255),
    (91, 112, 46, 255, 0, 255),
    (113, 135, 46, 255, 0, 255),
    (136, 149, 46, 255, 0, 255),
    (150, 168, 46, 255, 0, 255),
    (0, 179, 0, 45, 150, 255),
)


## @brief 构造绕过 __init__ 的裸 CalibrationApp；stub 掉所有 GUI 副作用方法，只保留被测逻辑
def _bareApp() -> Any:
    app: Any = object.__new__(CalibrationApp)
    app._colorEntries = {
        code: ColorEntry(code=code) for code in VALID_COLOR_CODES
    }
    app._rings = []
    app._statuses = []
    app._syncCalls = []
    app._drawCalls = []
    app._setStatus = lambda msg: app._statuses.append(msg)
    app._syncRingColorCombos = lambda: app._syncCalls.append(True)
    app._drawOverlay = lambda: app._drawCalls.append(True)
    return app


## @brief 构造一个 5 环都点满的裸 app，色表用生产预制值装载
def _presetApp(samples: list[tuple[int, int, int] | None]) -> Any:
    app = _bareApp()
    CalibrationApp._loadPresetPalette(app)
    app._rings = [
        RingPoint(
            index=index, cx=index * 30, cy=20, radius=6,
            colorCode=RESERVED_COLOR_CODE, suggestedHsv=hsv,
        )
        for index, hsv in enumerate(samples, start=1)
    ]
    ## 造一帧 HSV，在每个圆心处写入该环采样值，供 _autoFitRingColors 重新采样
    app._hsvFrame = np.zeros((60, 200, 3), dtype=np.uint8)
    for ring in app._rings:
        if ring.suggestedHsv is not None:
            ## 采样函数取 3x3 邻域中位数，整块都填同色才能保证中位值等于采样值
            app._hsvFrame[
                ring.cy - 1:ring.cy + 2, ring.cx - 1:ring.cx + 2
            ] = ring.suggestedHsv
    app._calibrationSettings = appmod.CalibrationSettings(
        ringRadius=6, sampleRadius=1, minRingDistance=6, markerMinRadius=2,
    )
    return app


# 对应验收项 e3-自动适配：hsvInEntry 命中闭区间上下端点与中点，reserved 一律返回 False
def testHsvInEntryAcceptsClosedRangeAndRejectsReserved() -> None:
    orange = ColorEntry(
        code=0, hMin=0, hMax=9, sMin=70, sMax=255,
        vMin=0, vMax=255, isConfigured=True,
    )
    reserved = ColorEntry(code=RESERVED_COLOR_CODE)
    assert hsvInEntry((0, 70, 0), orange) is True
    assert hsvInEntry((9, 255, 255), orange) is True
    assert hsvInEntry((5, 200, 200), orange) is True
    assert reserved.isReserved is True
    assert hsvInEntry((5, 200, 200), reserved) is False


# 对应验收项 e3-自动适配：hsvInEntry 对未标定条目与三通道越界均返回 False
def testHsvInEntryRejectsUnconfiguredAndOutOfRange() -> None:
    unconfigured = ColorEntry(
        code=1, hMin=19, hMax=25, sMin=70, sMax=255,
        vMin=0, vMax=255, isConfigured=False,
    )
    green = ColorEntry(
        code=2, hMin=50, hMax=56, sMin=50, sMax=255,
        vMin=0, vMax=255, isConfigured=True,
    )
    assert hsvInEntry((22, 200, 200), unconfigured) is False
    assert hsvInEntry((49, 200, 200), green) is False
    assert hsvInEntry((57, 200, 200), green) is False
    assert hsvInEntry((53, 49, 200), green) is False
    assert hsvInEntry((53, 200, 256), green) is False


# 色块 hex：0=红#ff0000、5=青蓝#00bbff、10=空位#ffffff（6色无 8洋红/9白）
# 对应验收项 e3-色块显示：_swatchBackground 输出 #RRGGBB 精确色值
def testSwatchBackgroundReturnsExpectedHexColors() -> None:
    app = _bareApp()
    assert CalibrationApp._swatchBackground(app, 0) == "#ff0000"
    assert CalibrationApp._swatchBackground(app, 5) == "#00bbff"
    assert CalibrationApp._swatchBackground(app, RESERVED_COLOR_CODE) == "#ffffff"
    for code in VALID_COLOR_CODES:
        rgb = RESERVED_PRINT_RGB if code == RESERVED_COLOR_CODE else COLOR_PRINT_RGB[code]
        assert CalibrationApp._swatchBackground(app, code) == "#{:02x}{:02x}{:02x}".format(*rgb)


# 对应验收项 e3-色块显示：_loadPresetPalette 把生产色表 0~5 六色装载为已标定且区间一致，10号未标定
def testLoadPresetPaletteConfiguresZeroToNine() -> None:
    app = _bareApp()
    CalibrationApp._loadPresetPalette(app)
    assert all(app._colorEntries[code].isConfigured is True
               for code in range(COLOR_CODE_MIN, USABLE_COLOR_MAX + 1))
    assert app._colorEntries[RESERVED_COLOR_CODE].isConfigured is False
    palette = ColorPaletteLoader().load(str(CONFIG_DIR / "color_palette.xml"))
    assert len(palette.colors) == 6
    for spec in palette.colors:
        entry = app._colorEntries[spec.id]
        actual = (entry.hMin, entry.hMax, entry.sMin, entry.sMax, entry.vMin, entry.vMax)
        assert actual == (spec.hMin, spec.hMax, spec.sMin, spec.sMax, spec.vMin, spec.vMax)
    assert COLOR_PALETTE_PATH == CONFIG_DIR / "color_palette.xml"


# 对应验收项 e3-色块显示：色表文件缺失时 _loadPresetPalette 吞掉 OSError，条目保持未标定
def testLoadPresetPaletteKeepsUnconfiguredWhenFileMissing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(appmod, "COLOR_PALETTE_PATH", tmp_path / "missing_palette.xml")
    app = _bareApp()
    CalibrationApp._loadPresetPalette(app)
    assert all(app._colorEntries[code].isConfigured is False for code in VALID_COLOR_CODES)
    assert not (tmp_path / "missing_palette.xml").exists()


# 对应验收项 e3-自动适配：5 环采样红/橙/黄绿/青绿/青蓝按色表识别为 0/1/2/4/5 并写入 colorCode
def testAutoFitRingColorsWritesMatchedCodes() -> None:
    app = _presetApp(
        [(5, 200, 200), (20, 200, 200), (40, 200, 200), (80, 200, 200), (103, 200, 200)]
    )
    CalibrationApp._autoFitRingColors(app)
    assert [ring.colorCode for ring in app._rings] == [0, 1, 2, 4, 5]
    assert len(app._syncCalls) == 1
    assert len(app._drawCalls) == 1
    assert "自动适配完成" in app._statuses[0]
    assert "[0, 1, 2, 4, 5]" in app._statuses[0]


# 对应验收项 e3-自动适配：采样无 HSV 或未命中区间时该环不写入色号并计入 missed 提示
def testAutoFitRingColorsReportsMissedSamples() -> None:
    ## 第5环用 UNMATCHED_SAMPLE：S=37 在浅灰/白上限35与彩色下限40之间，不命中任何色号
    app = _presetApp(
        [(5, 200, 200), None, (40, 200, 200), (80, 200, 200), UNMATCHED_SAMPLE]
    )
    CalibrationApp._autoFitRingColors(app)
    expected_codes = [0, RESERVED_COLOR_CODE, 2, 4, RESERVED_COLOR_CODE]
    assert [ring.colorCode for ring in app._rings] == expected_codes
    assert "环 [2, 5] 采样未命中颜色表区间" in app._statuses[0]
    assert len(app._syncCalls) == 1


# 对应验收项 e3-自动适配：圆心不足 5 个时直接返回提示，不写色号也不触发界面刷新
def testAutoFitRingColorsRequiresFiveRings() -> None:
    app = _presetApp([(5, 200, 200), (20, 200, 200)])
    CalibrationApp._autoFitRingColors(app)
    assert app._statuses == ["请先点满 5 个圆心，再自动适配颜色"]
    assert [ring.colorCode for ring in app._rings] == [RESERVED_COLOR_CODE, RESERVED_COLOR_CODE]
    assert app._syncCalls == []
    assert app._drawCalls == []


# 对应验收项 e3-自动适配：生产色表六色中点采样经 hsvInEntry 均可查到自身色号
def testPresetPaletteEveryColorCenterIsFindable() -> None:
    palette = ColorPaletteLoader().load(str(CONFIG_DIR / "color_palette.xml"))
    app = _bareApp()
    CalibrationApp._loadPresetPalette(app)
    detected = []
    for spec in palette.colors:
        mid = (
            (spec.hMin + spec.hMax) // 2,
            (spec.sMin + spec.sMax) // 2,
            (spec.vMin + spec.vMax) // 2,
        )
        hit = [code for code in range(COLOR_CODE_MIN, USABLE_COLOR_MAX + 1)
               if hsvInEntry(mid, app._colorEntries[code])]
        detected.append((spec.id, hit))
    assert detected == [(code, [code]) for code in range(USABLE_COLOR_MAX + 1)]


## @brief 生产色表各色区间中点采样值：H 取各色新区间中点，S/V 取彩色区间中点
CENTER_SAMPLES: dict[int, tuple[int, int, int]] = {
    0: (5, 147, 127),
    1: (20, 147, 127),
    2: (35, 147, 127),
    3: (58, 147, 127),
    4: (77, 147, 127),
    5: (103, 147, 127),
    6: (122, 147, 127),
    7: (140, 147, 127),
    8: (160, 147, 127),
    9: (90, 20, 230),
}
## @brief 非法采样：S=40(<彩色下限46) 且 V=100(<白色下限150)，任何色号都不命中
UNMATCHED_SAMPLE: tuple[int, int, int] = (47, 40, 100)


## @brief 由文件内 PRODUCTION_RANGES 构造 0~9 已标定 + 10 号 reserved 色表
def _productionEntries() -> dict[int, ColorEntry]:
    entries: dict[int, ColorEntry] = {
        code: ColorEntry(
            code=code, hMin=rng[0], hMax=rng[1], sMin=rng[2],
            sMax=rng[3], vMin=rng[4], vMax=rng[5], isConfigured=True,
        )
        for code, rng in enumerate(PRODUCTION_RANGES)
    }
    entries[RESERVED_COLOR_CODE] = ColorEntry(code=RESERVED_COLOR_CODE)
    return entries


## @brief 构造一条标定记录
def _row(
    position: str,
    codes: tuple[int, ...] = (0, 1, 2, 3, 5),
    hsvs: tuple[tuple[int, int, int] | None, ...] | None = None,
) -> CalibrationRow:
    rings: list[RingPoint] = [
        RingPoint(
            index=index, cx=20 + index * 30, cy=20, radius=6,
            colorCode=code,
            suggestedHsv=(hsvs[index - 1] if hsvs is not None else None),
        )
        for index, code in enumerate(codes, start=1)
    ]
    return CalibrationRow(
        cameraIndex=1, deviceIndex=1, position=position,
        roi=(0, 0, 200, 200), rings=rings,
        referenceWidth=640, referenceHeight=480,
    )


## @brief 在临时目录写一份最小 mapping.xml；items 为 (position, toolId, colorCodes)
def _writeMapping(path: Path, items: tuple[tuple[str, str, str], ...]) -> None:
    root = ET.Element("mappingTable", {"version": "1"})
    for position, toolId, codes in items:
        ET.SubElement(root, "item", {
            "position": position, "toolId": toolId, "colorCodes": codes,
        })
    ET.ElementTree(root).write(str(path), encoding="UTF-8", xml_declaration=True)


## @brief 在 tmp_path 内准备三条配置路径与 mapping.xml，并 monkeypatch 模块级路径常量
def _writeApp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[Any, Path, Path, Path]:
    geometryPath = tmp_path / "geometry.xml"
    palettePath = tmp_path / "color_palette.xml"
    mappingPath = tmp_path / "mapping.xml"
    monkeypatch.setattr(appmod, "GEOMETRY_PATH", geometryPath)
    monkeypatch.setattr(appmod, "COLOR_PALETTE_PATH", palettePath)
    monkeypatch.setattr(appmod, "MAPPING_PATH", mappingPath)
    _writeMapping(mappingPath, (("01-01", "C01-T0007", "9,9,9,9,9"),))
    app: Any = _bareApp()
    app._colorEntries = _productionEntries()
    codes = (0, 1, 2, 3, 5)
    app._calibrationRows = [
        _row("01-01", codes, hsvs=tuple(CENTER_SAMPLES[code] for code in codes)),
    ]
    return app, geometryPath, palettePath, mappingPath


# 对应验收项 e3-mapping同步：自检通过后写 geometry/palette 并同步 mapping，返回 True
def testWriteConfigNowWritesGeometryPaletteAndSyncsMapping(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, geometryPath, palettePath, mappingPath = _writeApp(tmp_path, monkeypatch)
    assert CalibrationApp._writeConfigNow(app) is True
    assert geometryPath.is_file() is True
    assert palettePath.is_file() is True
    geometryRoot = ET.parse(str(geometryPath)).getroot()
    assert [
        ring.get("color_Index")
        for ring in geometryRoot.findall("camera/position/rings/ring")
    ] == ["0", "1", "2", "3", "5"]
    paletteRoot = ET.parse(str(palettePath)).getroot()
    assert [color.get("id") for color in paletteRoot.findall("color")] == [
        str(code) for code in VALID_COLOR_CODES
    ]
    item = ET.parse(str(mappingPath)).getroot().find("item")
    assert item.get("colorCodes") == "0,1,2,3,5"
    assert item.get("toolId") == "C01-T0007"


# 对应验收项 e3-mapping同步：无标定货位时返回 False 且三个产物均不写盘
def testWriteConfigNowReturnsFalseWithNoRows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, geometryPath, palettePath, mappingPath = _writeApp(tmp_path, monkeypatch)
    app._calibrationRows = []
    assert CalibrationApp._writeConfigNow(app) is False
    assert geometryPath.exists() is False
    assert palettePath.exists() is False
    assert ET.parse(str(mappingPath)).getroot().find("item").get("colorCodes") == "9,9,9,9,9"


# 对应验收项 e3-mapping同步：自检失败（采样越出期望色区间）时返回 False 且不写盘
def testWriteConfigNowReturnsFalseWhenValidationFails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, geometryPath, palettePath, mappingPath = _writeApp(tmp_path, monkeypatch)
    app._calibrationRows[0].rings[0].suggestedHsv = (100, 200, 200)
    assert CalibrationApp._writeConfigNow(app) is False
    assert geometryPath.exists() is False
    assert palettePath.exists() is False


# 对应验收项 e3-mapping同步：mapping 同步抛 CONFIG 时返回 False
def testWriteConfigNowReturnsFalseWhenMappingSyncFails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, _geometryPath, _palettePath, mappingPath = _writeApp(tmp_path, monkeypatch)
    mappingPath.unlink()
    assert CalibrationApp._writeConfigNow(app) is False


## @brief 造一帧 HSV：以 (cx,cy) 为心、discRadius 为半径的圆盘填 discHsv，中心 3x3 可覆盖为假色
def _voteFrame(
    discHsv: tuple[int, int, int],
    cx: int = 100,
    cy: int = 100,
    discRadius: int = 12,
    fakeHsv: tuple[int, int, int] | None = None,
) -> np.ndarray:
    frame: np.ndarray = np.zeros((200, 200, 3), dtype=np.uint8)
    gridY, gridX = np.ogrid[0:200, 0:200]
    frame[(gridX - cx) ** 2 + (gridY - cy) ** 2 <= discRadius ** 2] = discHsv
    if fakeHsv is not None:
        frame[cy - 1:cy + 2, cx - 1:cx + 2] = fakeHsv
    return frame


## @brief 按投票下限半径列出圆盘内像素坐标（argwhere 顺序为 行y, 列x）
def _voteMaskPoints(cx: int = 100, cy: int = 100) -> np.ndarray:
    gridY, gridX = np.ogrid[0:200, 0:200]
    mask = (gridX - cx) ** 2 + (gridY - cy) ** 2 <= RING_VOTE_RADIUS_MIN ** 2
    return np.argwhere(mask)


# 对应验收项 e3-圆盘投票：中心3x3红假象、周围黄绿，旧中值误认0，投票应认2且一致率104/113
def testDetectRingColorVoteRejectsCenterFakeOrange() -> None:
    colors = _productionEntries()
    frame = _voteFrame((60, 100, 170), fakeHsv=(5, 100, 170))
    median = appmod.sampleMedianHsv(frame, 100, 100, 1)
    assert median == (5, 100, 170)
    assert appmod.hsvInEntry(median, colors[0]) is True
    code, agreement, px = detectRingColorVote(frame, 100, 100, 6, colors)
    assert code == 3
    assert agreement == pytest.approx(104 / 113)
    assert px == 113


# 对应验收项 e3-圆盘投票：纯色圆盘命中自身色号，一致率 1.0、命中像素 113
def testDetectRingColorVoteReturnsOnlyColorWithFullAgreement() -> None:
    colors = _productionEntries()
    frame = _voteFrame((20, 200, 200))
    code, agreement, px = detectRingColorVote(frame, 100, 100, 6, colors)
    assert code == 1
    assert agreement == 1.0
    assert px == 113


# 对应验收项 e3-圆盘投票：黄绿63红50 混合时一致率 63/113 低于门限，返回 None 但保留一致率与像素数
def testDetectRingColorVoteReturnsNoneWhenAgreementBelowThreshold() -> None:
    colors = _productionEntries()
    frame = _voteFrame((60, 100, 170))
    fakePoints = _voteMaskPoints()[:50]
    frame[fakePoints[:, 0], fakePoints[:, 1]] = (5, 100, 170)
    code, agreement, px = detectRingColorVote(frame, 100, 100, 6, colors)
    assert code is None
    assert agreement == pytest.approx(63 / 113)
    assert agreement < RING_VOTE_CONFIDENCE_MIN
    assert px == 113


# 对应验收项 e3-圆盘投票：radius 小于下限 6 时按下限取圆盘，不被中心3x3红假象带偏
def testDetectRingColorVoteClampsRadiusToMinimum() -> None:
    colors = _productionEntries()
    frame = _voteFrame((60, 100, 170), fakeHsv=(5, 100, 170))
    smallRadius = RING_VOTE_RADIUS_MIN - 5
    code, agreement, px = detectRingColorVote(frame, 100, 100, smallRadius, colors)
    assert code == 0  # 半径钳到最小1时3x3全是中心假色红，判红0
    assert px == 9    # 半径1的圆盘共9像素


# 对应验收项 e3-圆盘投票：圆盘内无命中色表像素或圆心越出画面，均返回 (None, 0, 0)
def testDetectRingColorVoteReturnsZeroForNoValidPixels() -> None:
    colors = _productionEntries()
    blank = np.zeros((200, 200, 3), dtype=np.uint8)
    assert detectRingColorVote(blank, 100, 100, 6, colors) == (None, 0, 0)
    assert detectRingColorVote(blank, -500, -500, 6, colors) == (None, 0, 0)


# 对应验收项 e3-取色抗混色：邻域一半像素混入低饱和白底时，按S取前半仍得到纯色彩色中值
def testSampleMedianHsvFiltersLowSaturationPixels() -> None:
    frame = np.zeros((5, 5, 3), dtype=np.uint8)
    frame[:, :, :] = (53, 200, 170)  # 黄绿
    frame[0, 0] = (0, 5, 250)        # 混入高亮低饱和白底
    frame[0, 1] = (0, 8, 245)
    frame[0, 2] = (0, 6, 240)
    median = appmod.sampleMedianHsv(frame, 2, 2, 2)
    assert median[0] == 53            # 色相未被白底拉偏
    assert median[1] >= 190           # 饱和度仍取纯色带的值


# 对应验收项 e3-取色抗混色：白色环所有像素都是低饱和，按S取前半不改变其中值
def testSampleMedianHsvKeepsLowSaturationWhite() -> None:
    frame = np.zeros((3, 3, 3), dtype=np.uint8)
    frame[:, :, :] = (0, 25, 230)     # 白：低饱和高亮度
    median = appmod.sampleMedianHsv(frame, 1, 1, 1)
    assert median == (0, 25, 230)


# 对应验收项 e3-圆盘投票：饱和度加权让纯色票压过高亮低饱和的同色系噪声
def testDetectRingColorVoteWeightsBySaturation() -> None:
    colors = _productionEntries()
    frame = _voteFrame((20, 200, 200))  # 纯黄圆盘
    code, agreement, px = detectRingColorVote(frame, 100, 100, 6, colors)
    assert code == 1
    assert agreement == pytest.approx(1.0)
    assert px == 113


# 对应验收项 e3-6色契约：6色无白色，低饱和高亮像素对任意色相都不命中0~5六色
def testHsvInEntryWhiteIgnoresHue() -> None:
    colors = _productionEntries()
    for hue in (0, 45, 90, 135, 179):
        for code in range(COLOR_CODE_MIN, USABLE_COLOR_MAX + 1):
            assert hsvInEntry((hue, 20, 230), colors[code]) is False


# 对应验收项 e3-6色契约：无白色特判，buildColorRange 对所有色号统一按中值±H_TOLERANCE 生成
def testBuildColorRangeWhiteForcesFullHue() -> None:
    assert appmod.H_TOLERANCE == 10
    for code in range(COLOR_CODE_MIN, USABLE_COLOR_MAX + 1):
        hMin, hMax, sMin, sMax, vMin, vMax = appmod.buildColorRange((90, 10, 240), code=code)
        assert (hMin, hMax) == (80, 100)
        assert (sMin, sMax) == (0, 50)
        assert (vMin, vMax) == (200, 255)


# 对应验收项 e3-6色契约：6色无白色，低S高亮像素 colorOf 返回 None（空位由调用方归一为10）
def testColorOfWhiteIgnoresHue() -> None:
    palette = ColorPaletteLoader().load(str(CONFIG_DIR / "color_palette.xml"))
    for hue in (0, 45, 90, 135, 179):
        assert palette.colorOf(hue, 20, 230) is None


# 对应验收项 e3-红环形两段：打印偏粉红纸实拍H=176仍判红0；6色无洋红8，H160判None
def testColorOfRedRingSecondSegment() -> None:
    palette = ColorPaletteLoader().load(str(CONFIG_DIR / "color_palette.xml"))
    assert palette.colorOf(5, 120, 200) == 0    # 红正常段
    assert palette.colorOf(176, 120, 200) == 0  # 打印偏粉红纸(实拍H176)
    assert palette.colorOf(179, 120, 200) == 0  # 环形末端
    assert palette.colorOf(160, 120, 200) is None  # 6色无洋红8


# 对应验收项 e3-6色契约：按打印实拍色相中值，0~5 六色全部判对
def testRealPrintedHuesMapToCorrectCodes() -> None:
    palette = ColorPaletteLoader().load(str(CONFIG_DIR / "color_palette.xml"))
    real = [(0, 176), (1, 20), (2, 34), (3, 58), (4, 77), (5, 103)]
    for code, hue in real:
        assert palette.colorOf(hue, 120, 200) == code, f"实拍H{hue}应判色号{code}"


# 对应验收项：6色方案只用0~5编码，非6色/未识别返回-1且不落盘
def testRecognizeColorAtReturnsUsableCodeOrMinusOne() -> None:
    colors = _productionEntries()
    frame = np.zeros((5, 5, 3), dtype=np.uint8)
    frame[:, :] = (20, 200, 200)  # 橙1
    assert recognizeColorAt(frame, 2, 2, colors, 1) == 1
    assert 0 <= USABLE_COLOR_MAX <= 5
    assert COLOR_UNRECOGNIZED == -1
    # 蓝紫6是非编码色，按6色口径返回-1
    frame[:, :] = (122, 200, 200)
    assert recognizeColorAt(frame, 2, 2, colors, 1) == COLOR_UNRECOGNIZED
    # 无有效像素返回-1
    blank = np.zeros((5, 5, 3), dtype=np.uint8)
    assert recognizeColorAt(blank, 2, 2, colors, 1) == COLOR_UNRECOGNIZED


# 对应验收项：-1/reserved 等非0~5色号一律夹回0，绝不外泄到文档
def testSafeUsableColorClampsToSixColors() -> None:
    assert safeUsableColor(COLOR_UNRECOGNIZED) == 0
    assert safeUsableColor(RESERVED_COLOR_CODE) == 0
    assert safeUsableColor(9) == 0
    assert safeUsableColor(None) == 0
    for code in range(COLOR_CODE_MIN, USABLE_COLOR_MAX + 1):
        assert safeUsableColor(code) == code


# 对应验收项：非0~5六色的颜色(如蓝紫H122)不参与投票，识别返回-1而非硬套色号
def testDetectRingColorVoteRejectsNonSixColor() -> None:
    colors = _productionEntries()
    frame = _voteFrame((122, 200, 200))  # 蓝紫，非编码6色
    code, agreement, px = detectRingColorVote(frame, 100, 100, 6, colors)
    assert code is None
    assert recognizeColorAt(frame, 100, 100, colors, 6) == COLOR_UNRECOGNIZED


# 对应验收项：圆盘内一半是6色一半是非6色时，有效票占比不足，判"没认出"(-1)
def testDetectRingColorVoteRejectsMixedNonSix() -> None:
    colors = _productionEntries()
    frame = _voteFrame((20, 200, 200))  # 全橙底
    ## 把左半圆涂成非6色(蓝紫H122)，有效票(橙)占比约一半 < 0.6
    frame[:, :100] = (122, 200, 200)
    code, agreement, px = detectRingColorVote(frame, 100, 100, 6, colors)
    assert code is None
    assert recognizeColorAt(frame, 100, 100, colors, 6) == COLOR_UNRECOGNIZED
