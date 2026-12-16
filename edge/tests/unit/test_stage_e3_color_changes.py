"""色环三项改动 e3 单元测试：新10色调色板、环色号 color_Index 与采样区间校验。"""
## @file edge/tests/unit/test_stage_e3_color_changes.py
## @brief e3 三项改动：新色表装载与色名、HSV 区间互不重叠、RingSpec.colorIndex 读取与越界、
##  标定 validateRows 采样落区间内/外两分支
## @author 袁燕
from __future__ import annotations

from pathlib import Path

import pytest

from edge.exceptions import EdgeError, ErrorCode
from edge.infra.color_palette_loader import ColorPaletteLoader, ColorSpec
from edge.infra.ring_geometry_loader import RingGeometryLoader
from edge.tools.config_manage.calibration_app import (
    COLOR_NAMES,
    COLOR_PRINT_RGB,
    CalibrationRow,
    ColorEntry,
    RingPoint,
    buildGeometryXml,
    validateRows,
)

## @brief 工作区根下的生产配置目录，三项改动均落在其中的真实 XML
CONFIG_DIR: Path = Path(__file__).resolve().parents[2] / "config"
## @brief 6色契约色名称（色表 name 全称），顺序即 color id 0~5：红橙黄绿青绿青蓝；6~9 与白色已不存在
NEW_COLOR_NAMES: tuple[str, ...] = (
    "红色", "橙色", "黄绿色", "绿色", "青绿色", "青蓝色",
)
## @brief 标定程序 COLOR_NAMES 的界面简写，去"色"后缀后与色表 name 逐项对应
CALIBRATION_COLOR_NAMES: tuple[str, ...] = (
    "红色", "橙色", "黄绿", "绿色", "青绿", "青蓝",
)
## @brief 生产 geometry.xml 五个货位各自的五个环期望色号（按 index 1~5）
PRODUCTION_COLOR_INDEXES: tuple[tuple[int, ...], ...] = (
    (0, 1, 0, 0, 6),
    (3, 4, 5, 0, 1),
    (6, 0, 6, 0, 3),
    (9, 9, 0, 8, 1),
    (4, 5, 6, 6, 9),
)


## @brief 判断两条 ColorSpec 的 HSV 三通道闭区间是否全部相交
def _hsvOverlap(first: ColorSpec, second: ColorSpec) -> bool:
    return (
        first.hMin <= second.hMax and second.hMin <= first.hMax
        and first.sMin <= second.sMax and second.sMin <= first.sMax
        and first.vMin <= second.vMax and second.vMin <= first.vMax
    )


## @brief 构造一条合法标定记录：五个色环均是 0 号红（H=5 落在红区间[0,9]），圆心互异且落在 ROI 内
def _redRow(hsv: tuple[int, int, int] = (5, 200, 200)) -> CalibrationRow:
    rings = [
        RingPoint(
            index=index, cx=20 + index * 30, cy=20, radius=6,
            colorCode=0, suggestedHsv=hsv,
        )
        for index in range(1, 6)
    ]
    return CalibrationRow(
        cameraIndex=1, deviceIndex=1, position="01-01",
        roi=(0, 0, 200, 200), rings=rings,
        referenceWidth=640, referenceHeight=480,
    )


## @brief 构造颜色表：0 号红已标定，10 号 reserved 未标定，其余色号缺席
def _redColors() -> dict[int, ColorEntry]:
    return {
        0: ColorEntry(
            code=0, hMin=0, hMax=9, sMin=70, sMax=255,
            vMin=0, vMax=255, isConfigured=True,
        ),
        10: ColorEntry(code=10),
    }


## @brief 复制生产 geometry.xml 并只篡改第一个 color_Index 属性
def _tamperedGeometry(tmpPath: Path, badValue: str) -> str:
    text = (CONFIG_DIR / "geometry.xml").read_text(encoding="utf-8")
    text = text.replace('color_Index="0"', f'color_Index="{badValue}"', 1)
    target = tmpPath / "geometry.xml"
    target.write_text(text, encoding="utf-8")
    return str(target)


# 对应验收项 e3-颜色表：新 color_palette.xml 可被加载且六色名与色号一一对应
def testNewPaletteLoadsTenColorNames() -> None:
    palette = ColorPaletteLoader().load(str(CONFIG_DIR / "color_palette.xml"))
    assert tuple(spec.name for spec in palette.colors) == NEW_COLOR_NAMES
    assert tuple(spec.id for spec in palette.colors) == tuple(range(6))
    assert palette.reservedId == 10
    assert palette.is10(10) is True
    assert len(palette.colors) == 6


# 对应验收项 e3-颜色表：标定程序 COLOR_NAMES/COLOR_PRINT_RGB 与新色表逐项一致
def testCalibrationColorConstantsMatchPalette() -> None:
    palette = ColorPaletteLoader().load(str(CONFIG_DIR / "color_palette.xml"))
    # 界面色名用简称（黄绿/浅灰），色表 name 用全称（黄绿色/浅灰色），去"色"后缀后逐项对应
    assert COLOR_NAMES == CALIBRATION_COLOR_NAMES
    assert tuple(name.rstrip("色") for name in COLOR_NAMES) == tuple(
        spec.name.rstrip("色") for spec in palette.colors
    )
    assert COLOR_PRINT_RGB == tuple(spec.printRgb for spec in palette.colors)


# 对应验收项 e3-颜色表：每色区间中点采样命中自身色号，证明新区间可正确查询
def testNewPaletteColorOfHitsEveryColorCenter() -> None:
    palette = ColorPaletteLoader().load(str(CONFIG_DIR / "color_palette.xml"))
    for spec in palette.colors:
        h = (spec.hMin + spec.hMax) // 2
        s = (spec.sMin + spec.sMax) // 2
        v = (spec.vMin + spec.vMax) // 2
        assert palette.colorOf(h, s, v) == spec.id


# 对应验收项 e3-颜色表：0~9 任意两色 HSV 闭区间不得重叠
def testNewPaletteColorRangesDoNotOverlap() -> None:
    palette = ColorPaletteLoader().load(str(CONFIG_DIR / "color_palette.xml"))
    colors = list(palette.colors)
    overlaps = [
        (first.id, second.id)
        for index, first in enumerate(colors)
        for second in colors[index + 1:]
        if _hsvOverlap(first, second)
    ]
    assert overlaps == []


# 对应验收项 e3-ring色号：生产 geometry.xml 每环 colorIndex 正确且均在 0~9
def testGeometryColorIndexReadFromProductionXml() -> None:
    geometry = RingGeometryLoader().load(str(CONFIG_DIR / "geometry.xml"))
    positions = geometry.cameras[0].positions
    assert tuple(
        tuple(ring.colorIndex for ring in position.rings) for position in positions
    ) == PRODUCTION_COLOR_INDEXES
    assert all(
        0 <= ring.colorIndex <= 9
        for position in positions for ring in position.rings
    )


# 对应验收项 e3-ring色号：color_Index=10 越界时装载当场抛 CONFIG
def testGeometryRejectsReservedColorIndexTen(tmp_path: Path) -> None:
    with pytest.raises(EdgeError) as raised:
        RingGeometryLoader().load(_tamperedGeometry(tmp_path, "10"))
    assert raised.value.code == ErrorCode.CONFIG
    assert "color_Index" in str(raised.value)


# 对应验收项 e3-ring色号：color_Index 为负数时装载当场抛 CONFIG
def testGeometryRejectsNegativeColorIndex(tmp_path: Path) -> None:
    with pytest.raises(EdgeError) as raised:
        RingGeometryLoader().load(_tamperedGeometry(tmp_path, "-1"))
    assert raised.value.code == ErrorCode.CONFIG


# 对应验收项 e3-ring色号：buildGeometryXml 把 colorCode 写成 color_Index 属性
def testBuildGeometryXmlWritesColorIndex() -> None:
    row = _redRow()
    root = buildGeometryXml([row])
    rings = root.findall("camera/position/rings/ring")
    assert [ring.get("color_Index") for ring in rings] == ["0", "0", "0", "0", "0"]


# 对应验收项 e3-采样校验：采样落在期望色号区间内时 validateRows 通过
def testValidateRowsAcceptsSampleInsideRange() -> None:
    row = _redRow((5, 200, 200))
    result = validateRows([row], _redColors())
    assert result is None
    assert row.rings[0].suggestedHsv == (5, 200, 200)


# 对应验收项 e3-采样校验：采样色相落在期望色号区间外时 validateRows 抛 CONFIG
def testValidateRowsRejectsSampleOutsideHueRange() -> None:
    row = _redRow()
    row.rings[2].suggestedHsv = (100, 200, 200)
    with pytest.raises(EdgeError) as raised:
        validateRows([row], _redColors())
    assert raised.value.code == ErrorCode.CONFIG
    assert "不符合期望色号" in str(raised.value)


# 对应验收项 e3-采样校验：采样饱和度落在期望色号区间外时 validateRows 抛 CONFIG
def testValidateRowsRejectsSampleOutsideSaturationRange() -> None:
    row = _redRow()
    row.rings[0].suggestedHsv = (10, 50, 200)
    with pytest.raises(EdgeError) as raised:
        validateRows([row], _redColors())
    assert raised.value.code == ErrorCode.CONFIG


# 对应验收项 e3-采样校验：采样明度落在期望色号区间外时 validateRows 抛 CONFIG
def testValidateRowsRejectsSampleOutsideValueRange() -> None:
    row = _redRow()
    row.rings[0].suggestedHsv = (10, 200, 600)
    with pytest.raises(EdgeError) as raised:
        validateRows([row], _redColors())
    assert raised.value.code == ErrorCode.CONFIG


# 对应验收项 e3-采样校验：采样色号未标定时 validateRows 抛 CONFIG
def testValidateRowsRejectsSampleForUncalibratedColor() -> None:
    row = _redRow()
    row.rings[0].colorCode = 3
    with pytest.raises(EdgeError) as raised:
        validateRows([row], _redColors())
    assert raised.value.code == ErrorCode.CONFIG
