"""色环识别改造 e1/e3 单元测试：三表装载、Fail-Fast 校验与标定纯函数。"""
## @file edge/tests/unit/test_stage_e_ring_config.py
## @brief e1 三表装载 / 缺文件 Fail-Fast / 位置格式 / 重复 / 色号数量 / NaN·inf（D-19）；
##  e3 标定纯函数
## @author 袁燕
from __future__ import annotations

from pathlib import Path

import pytest

from edge.exceptions import EdgeError, ErrorCode
from edge.infra.color_palette_loader import ColorPaletteLoader
from edge.infra.mapping_loader import MappingLoader
from edge.infra.ring_geometry_loader import RingGeometryLoader
from edge.tools.config_manage.calibration_app import (
    CalibrationRow,
    ColorEntry,
    RingPoint,
    buildGeometryXml,
    normalizePosition,
    validateRows,
)

## @brief 工作区根下的生产配置目录，作为三表正常加载的真实输入
CONFIG_DIR: Path = Path(__file__).resolve().parents[2] / "config"


## @brief 生成合法调色板 XML；参数用于注入各类非法配置
def _paletteXml(hMinFirst: str = "0", skipColorId: int | None = None,
                withReserved: bool = True, duplicateColorId: bool = False) -> str:
    lines: list[str] = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<colorPalette version="1.0" colorSpace="HSV" hRange="0-179">',
    ]
    for colorId in range(6):
        if colorId == skipColorId:
            continue
        hMin = hMinFirst if colorId == 0 else "0"
        lines.append(
            f'<color id="{colorId}" name="c{colorId}">'
            f'<hsv hMin="{hMin}" hMax="10" sMin="100" sMax="255" vMin="80" vMax="255"/>'
            f'<printRgb r="255" g="0" b="0"/></color>'
        )
    if duplicateColorId:
        lines.append('<color id="0" name="duplicate"/>')
    if withReserved:
        lines.append('<color id="10" name="empty" reserved="true"/>')
    lines.append('</colorPalette>')
    return "".join(lines)


## @brief 生成合法环几何 XML；参数用于注入非法货位号 / 圆心 / 环数量 / ROI
def _geometryXml(positionId: str = "01-01", firstCx: str = "80",
                 ringCount: int = 5, duplicateRingIndex: bool = False,
                 roiX1: int = 0, roiX2: int = 100) -> str:
    rings: list[str] = []
    for index in range(1, ringCount + 1):
        ringIndex = 1 if duplicateRingIndex and index == 2 else index
        cx = firstCx if index == 1 else str(80 + index * 10)
        rings.append(
            f'<ring index="{ringIndex}" cx="{cx}" cy="80" radius="6" '
            f'color_Index="{ringIndex - 1}"/>'
        )
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<ringLayout version="1.0" referenceWidth="640" referenceHeight="480">'
        '<camera workerId="1" cameraIndex="1">'
        f'<position id="{positionId}">'
        f'<roi x1="{roiX1}" y1="0" x2="{roiX2}" y2="100"/>'
        '<rings>' + "".join(rings) + '</rings>'
        '</position></camera></ringLayout>'
    )


## @brief 生成合法映射 XML；参数用于注入非法货位号 / 重复货位 / 色号串
def _mappingXml(position: str = "01-01", colorCodes: str = "0,1,2,3,4",
                duplicate: bool = False) -> str:
    item = f'<item position="{position}" toolId="T001" colorCodes="{colorCodes}"/>'
    items = item + item if duplicate else item
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<mappingTable version="1">' + items + '</mappingTable>'
    )


## @brief 把文本写入临时目录并返回路径字符串
def _write(tmpPath: Path, name: str, text: str) -> str:
    target = tmpPath / name
    target.write_text(text, encoding="utf-8")
    return str(target)


## @brief 构造一条合法标定记录：5 个不重复圆心均落在 ROI 内、色号 0~4
def _row(position: str = "01-01", cameraIndex: int = 1,
         deviceIndex: int = 1) -> CalibrationRow:
    rings = [
        RingPoint(index=index, cx=20 + index * 10, cy=20 + index * 10,
                  radius=6, colorCode=index - 1)
        for index in range(1, 6)
    ]
    return CalibrationRow(
        cameraIndex=cameraIndex, deviceIndex=deviceIndex, position=position,
        roi=(0, 0, 200, 200), rings=rings, referenceWidth=640, referenceHeight=480,
    )


## @brief 构造合法颜色表：0~4 已标定且互不冲突，10 号为未标定 reserved
def _colors() -> dict[int, ColorEntry]:
    colors: dict[int, ColorEntry] = {
        code: ColorEntry(code=code) for code in range(11)
    }
    for code in range(5):
        colors[code] = ColorEntry(
            code=code, hMin=code * 10, hMax=code * 10 + 5,
            sMin=0, sMax=255, vMin=0, vMax=255, isConfigured=True,
        )
    return colors


# 对应验收项 e1-1：ColorPaletteLoader 从生产 XML 读出 0~5 六色与 10 号空位色
def testPaletteLoaderLoadsTenColorsAndReserved() -> None:
    palette = ColorPaletteLoader().load(str(CONFIG_DIR / "color_palette.xml"))
    assert palette.version == "1.0"
    assert palette.colorSpace == "HSV"
    assert len(palette.colors) == 6
    assert tuple(spec.id for spec in palette.colors) == tuple(range(6))
    assert palette.reservedId == 10
    assert palette.colorOf(5, 255, 255) == 0   # 红色区间 H[0,9]
    assert palette.colorOf(90, 10, 220) is None  # 6色无白色：低饱和像素返回 None
    assert palette.is10(10) is True
    assert palette.is10(0) is False


# 对应验收项 e1-1：RingGeometryLoader 从生产 XML 读出相机、5 货位与每货位 5 环
def testGeometryLoaderLoadsCamerasAndFiveRings() -> None:
    geometry = RingGeometryLoader().load(str(CONFIG_DIR / "geometry.xml"))
    assert geometry.referenceWidth == 640
    assert geometry.referenceHeight == 480
    assert len(geometry.cameras) == 1
    camera = geometry.cameras[0]
    assert camera.workerId == 1
    assert camera.cameraIndex == 1
    assert len(camera.positions) == 5
    assert geometry.byWorker(1) is camera
    assert geometry.byWorker(99) is None
    first = camera.positions[0]
    assert first.position == "01-01"
    assert (first.roiX1, first.roiY1, first.roiX2, first.roiY2) == (40, 40, 200, 200)
    assert tuple(ring.index for ring in first.rings) == (1, 2, 3, 4, 5)
    assert first.rings[0].cx == 80.0


# 对应验收项 e1-1：MappingLoader 从生产 XML 读出 5 条映射并按货位号查询
def testMappingLoaderLoadsItemsAndFindsByPosition() -> None:
    mapping = MappingLoader().load(str(CONFIG_DIR / "mapping.xml"))
    assert len(mapping.items) == 5
    first = mapping.byPosition("01-01")
    assert first is not None
    assert first.toolId == "C01-T0007"
    assert first.colorCodes == (0, 1, 0, 0, 6)
    assert mapping.byPosition("99-99") is None


# 对应验收项 e1-1：三份临时 XML 同批装载，字段值逐表可核对
def testThreeLoadersAcceptTempXmlTables(tmp_path: Path) -> None:
    palettePath = _write(tmp_path, "color_palette.xml", _paletteXml())
    geometryPath = _write(tmp_path, "geometry.xml", _geometryXml())
    mappingPath = _write(tmp_path, "mapping.xml", _mappingXml())
    palette = ColorPaletteLoader().load(palettePath)
    geometry = RingGeometryLoader().load(geometryPath)
    mapping = MappingLoader().load(mappingPath)
    assert palette.colorOf(0, 255, 255) == 0
    assert geometry.referenceWidth == 640
    assert geometry.cameras[0].positions[0].position == "01-01"
    assert mapping.items[0].colorCodes == (0, 1, 2, 3, 4)


# 对应验收项 e1-2：三个 loader 遇缺文件均在当场抛 CONFIG，不静默降级
def testLoadersFailFastOnMissingFile(tmp_path: Path) -> None:
    missing = str(tmp_path / "absent.xml")
    for loader in (ColorPaletteLoader(), RingGeometryLoader(), MappingLoader()):
        with pytest.raises(EdgeError) as raised:
            loader.load(missing)
        assert raised.value.code == ErrorCode.CONFIG


# 对应验收项 e1-2：环几何拒绝 A-01-01，只接受去 A- 的 01-01
def testGeometryRejectsAPrefixPosition(tmp_path: Path) -> None:
    with pytest.raises(EdgeError) as raised:
        RingGeometryLoader().load(_write(tmp_path, "g.xml", _geometryXml("A-01-01")))
    assert raised.value.code == ErrorCode.CONFIG


# 对应验收项 e1-2：映射表拒绝 A-01-01，只接受去 A- 的 01-01
def testMappingRejectsAPrefixPosition(tmp_path: Path) -> None:
    with pytest.raises(EdgeError) as raised:
        MappingLoader().load(_write(tmp_path, "m.xml", _mappingXml("A-01-01")))
    assert raised.value.code == ErrorCode.CONFIG


# 对应验收项 e1-2：映射表重复 position 必须 Fail-Fast
def testMappingRejectsDuplicatePosition(tmp_path: Path) -> None:
    with pytest.raises(EdgeError) as raised:
        MappingLoader().load(_write(tmp_path, "m.xml", _mappingXml(duplicate=True)))
    assert raised.value.code == ErrorCode.CONFIG


# 对应验收项 e1-2：colorCodes 非 5 个（4 个）必须被拒
def testMappingRejectsFourColorCodes(tmp_path: Path) -> None:
    with pytest.raises(EdgeError) as raised:
        MappingLoader().load(_write(tmp_path, "m.xml", _mappingXml(colorCodes="0,1,2,3")))
    assert raised.value.code == ErrorCode.CONFIG


# 对应验收项 e1-2 / D-19：调色板 hMin=nan 非有限，装载期即判 CONFIG
def testPaletteRejectsNanHsvBound(tmp_path: Path) -> None:
    with pytest.raises(EdgeError) as raised:
        ColorPaletteLoader().load(_write(tmp_path, "p.xml", _paletteXml(hMinFirst="nan")))
    assert raised.value.code == ErrorCode.CONFIG


# 对应验收项 e1-2 / D-19：调色板 hMin=inf 非有限，装载期即判 CONFIG
def testPaletteRejectsInfHsvBound(tmp_path: Path) -> None:
    with pytest.raises(EdgeError) as raised:
        ColorPaletteLoader().load(_write(tmp_path, "p.xml", _paletteXml(hMinFirst="inf")))
    assert raised.value.code == ErrorCode.CONFIG


# 对应验收项 e1-2 / D-19：映射表色号 nan 非有限，装载期即判 CONFIG
def testMappingRejectsNanColorCode(tmp_path: Path) -> None:
    with pytest.raises(EdgeError) as raised:
        MappingLoader().load(
            _write(tmp_path, "m.xml", _mappingXml(colorCodes="0,1,nan,3,4"))
        )
    assert raised.value.code == ErrorCode.CONFIG


# 对应验收项 e1-2 / D-19：映射表色号 inf 非有限，装载期即判 CONFIG
def testMappingRejectsInfColorCode(tmp_path: Path) -> None:
    with pytest.raises(EdgeError) as raised:
        MappingLoader().load(
            _write(tmp_path, "m.xml", _mappingXml(colorCodes="0,1,inf,3,4"))
        )
    assert raised.value.code == ErrorCode.CONFIG


# 对应验收项 e1-2 / D-19：环几何圆心 inf 非有限，装载期即判 CONFIG
def testGeometryRejectsInfRingCenter(tmp_path: Path) -> None:
    with pytest.raises(EdgeError) as raised:
        RingGeometryLoader().load(_write(tmp_path, "g.xml", _geometryXml(firstCx="inf")))
    assert raised.value.code == ErrorCode.CONFIG


# 对应验收项 e1-3：调色板必须恰 0~9 十色且带 10 号 reserved
def testPaletteRequiresTenColorsAndReserved(tmp_path: Path) -> None:
    with pytest.raises(EdgeError) as missingColor:
        ColorPaletteLoader().load(
            _write(tmp_path, "p1.xml", _paletteXml(skipColorId=5))
        )
    assert missingColor.value.code == ErrorCode.CONFIG
    with pytest.raises(EdgeError) as missingReserved:
        ColorPaletteLoader().load(
            _write(tmp_path, "p2.xml", _paletteXml(withReserved=False))
        )
    assert missingReserved.value.code == ErrorCode.CONFIG


# 对应验收项 e1-3：调色板色号重复必须被拒
def testPaletteRejectsDuplicateColorId(tmp_path: Path) -> None:
    with pytest.raises(EdgeError) as raised:
        ColorPaletteLoader().load(
            _write(tmp_path, "p.xml", _paletteXml(duplicateColorId=True))
        )
    assert raised.value.code == ErrorCode.CONFIG


# 对应验收项 e1-3：每货位必须恰 5 个色环，少一个即判 CONFIG
def testGeometryRejectsFourRings(tmp_path: Path) -> None:
    with pytest.raises(EdgeError) as raised:
        RingGeometryLoader().load(
            _write(tmp_path, "g.xml", _geometryXml(ringCount=4))
        )
    assert raised.value.code == ErrorCode.CONFIG


# 对应验收项 e1-3：每货位 5 个色环序号必须 1~5 唯一
def testGeometryRejectsDuplicateRingIndex(tmp_path: Path) -> None:
    with pytest.raises(EdgeError) as raised:
        RingGeometryLoader().load(
            _write(tmp_path, "g.xml", _geometryXml(duplicateRingIndex=True))
        )
    assert raised.value.code == ErrorCode.CONFIG


# 对应验收项 e1-3：ROI 右下角不大于左上角时必须 Fail-Fast
def testGeometryRejectsInvalidRoi(tmp_path: Path) -> None:
    with pytest.raises(EdgeError) as raised:
        RingGeometryLoader().load(
            _write(tmp_path, "g.xml", _geometryXml(roiX1=100, roiX2=100))
        )
    assert raised.value.code == ErrorCode.CONFIG


# 对应验收项 e1-3：上位机映射色号只允许 0~9，保留色 10 不得写入
def testMappingRejectsOutOfRangeColorCode(tmp_path: Path) -> None:
    with pytest.raises(EdgeError) as raised:
        MappingLoader().load(
            _write(tmp_path, "m.xml", _mappingXml(colorCodes="0,1,10,3,4"))
        )
    assert raised.value.code == ErrorCode.CONFIG


# 对应验收项 e3-1：normalizePosition 去 A- 前缀与空白，产出 01-01 形式
def testNormalizePositionStripsPrefix() -> None:
    assert normalizePosition("A-01-01") == "01-01"
    assert normalizePosition(" 01-05 ") == "01-05"
    assert normalizePosition("A-02-08") == "02-08"


# 对应验收项 e3-1：normalizePosition 对非法货位号抛 CONFIG
def testNormalizePositionRejectsBadFormat() -> None:
    for raw in ("A-1-1", "01-01-01", "A-A-01-01"):
        with pytest.raises(EdgeError) as raised:
            normalizePosition(raw)
        assert raised.value.code == ErrorCode.CONFIG


# 对应验收项 e3-1：合法标定记录与颜色表通过导出前自检（返回 None）
def testValidateRowsPassesWithConsistentCalibration() -> None:
    rows = [_row()]
    validateRows(rows, _colors())
    assert rows[0].position == "01-01"
    assert len(rows[0].rings) == 5


# 对应验收项 e3-1：空清单与重复货位号均被自检拒绝
def testValidateRowsRejectsEmptyAndDuplicatePosition() -> None:
    with pytest.raises(EdgeError) as empty:
        validateRows([], _colors())
    assert empty.value.code == ErrorCode.CONFIG
    with pytest.raises(EdgeError) as duplicate:
        validateRows([_row(), _row()], _colors())
    assert duplicate.value.code == ErrorCode.CONFIG


# 对应验收项 e3-1：色环序号重复、圆心重复、圆心越 ROI 均被自检拒绝
def testValidateRowsRejectsBadRings() -> None:
    badIndices = _row()
    badIndices.rings[1].index = 1
    with pytest.raises(EdgeError) as indices:
        validateRows([badIndices], _colors())
    assert indices.value.code == ErrorCode.CONFIG
    badCenter = _row()
    badCenter.rings[1].cx = badCenter.rings[0].cx
    badCenter.rings[1].cy = badCenter.rings[0].cy
    with pytest.raises(EdgeError) as centers:
        validateRows([badCenter], _colors())
    assert centers.value.code == ErrorCode.CONFIG
    outside = _row()
    outside.rings[0].cx = 300
    with pytest.raises(EdgeError) as roi:
        validateRows([outside], _colors())
    assert roi.value.code == ErrorCode.CONFIG


# 对应验收项 e3-1：色环使用保留色 10、颜色区间冲突、reserved 被标定均被拒
def testValidateRowsRejectsBadColors() -> None:
    reservedRing = _row()
    reservedRing.rings[0].colorCode = 10
    with pytest.raises(EdgeError) as reserved:
        validateRows([reservedRing], _colors())
    assert reserved.value.code == ErrorCode.CONFIG
    conflicted = _colors()
    conflicted[1].hMin = 0
    conflicted[1].hMax = 10
    with pytest.raises(EdgeError) as overlap:
        validateRows([_row()], conflicted)
    assert overlap.value.code == ErrorCode.CONFIG
    wrongReserved = _colors()
    wrongReserved[10].isConfigured = True
    with pytest.raises(EdgeError) as wrong:
        validateRows([_row()], wrongReserved)
    assert wrong.value.code == ErrorCode.CONFIG


# 对应验收项 e3-1：buildGeometryXml 输出 ringLayout/camera/position/roi/rings/ring 六级结构
# 与 e1 loader 逐字兼容
def testBuildGeometryXmlOutputsExpectedStructure() -> None:
    root = buildGeometryXml([_row("01-01"), _row("01-02")])
    assert root.tag == "ringLayout"
    assert root.get("version") == "1.0"
    assert root.get("referenceWidth") == "640"
    assert root.get("referenceHeight") == "480"
    cameras = root.findall("camera")
    assert len(cameras) == 1
    assert cameras[0].get("workerId") == "1"
    assert cameras[0].get("cameraIndex") == "1"
    positions = cameras[0].findall("position")
    assert len(positions) == 2
    assert positions[0].get("id") == "01-01"
    assert positions[1].get("id") == "01-02"
    roi = positions[0].find("roi")
    assert roi is not None
    assert (roi.get("x1"), roi.get("y2")) == ("0", "200")
    ringsNode = positions[0].find("rings")
    assert ringsNode is not None
    rings = ringsNode.findall("ring")
    assert len(rings) == 5
    assert [ring.get("index") for ring in rings] == ["1", "2", "3", "4", "5"]
    assert rings[0].get("cx") == "30"
    assert rings[0].get("radius") == "6"
