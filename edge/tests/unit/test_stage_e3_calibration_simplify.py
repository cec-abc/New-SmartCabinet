"""e3 标定软件简化配套单测：色号来自 mapping，不投票识别、不反写 mapping。"""
## @file edge/tests/unit/test_stage_e3_calibration_simplify.py
## @brief 以真实生产 mapping.xml 为唯一色号来源，验证 _colorCodesForPosition、
##   RingPoint.colorCode 构造不再投票识别、buildGeometryXml 写回色号、validateRows 去区间校验、
##   _buildColorPanel 去颜色区控件、写盘入口不再反写 mapping。
##   GUI 桩依赖大量未定型控件状态，难以稳定触发，改用源码 AST 断言确认契约。
## @author 袁燕
from __future__ import annotations

import ast
from pathlib import Path
from typing import Any

import pytest

from edge.exceptions import EdgeError, ErrorCode
from edge.infra.color_palette_loader import ColorPaletteLoader
from edge.infra.mapping_loader import MappingLoader
from edge.tools.config_manage.calibration_app import (
    RESERVED_COLOR_CODE,
    CalibrationApp,
    CalibrationRow,
    ColorEntry,
    RingPoint,
    buildGeometryXml,
    validateRows,
)

## @brief 工作区根下的生产配置目录（相对本文件定位，不依赖 pytest 工作目录）
CONFIG_DIR: Path = Path(__file__).resolve().parents[2] / "config"
## @brief 被测标定软件源码路径（AST 断言用）
APP_SOURCE: Path = (
    Path(__file__).resolve().parents[2] / "tools" / "config_manage" / "calibration_app.py"
)


## @brief 用真实 MappingLoader 装载生产 mapping.xml，按契约填 self._mappingColorCodes 字典
def _appWithProductionMapping() -> Any:
    app: Any = object.__new__(CalibrationApp)
    items = MappingLoader().load(str(CONFIG_DIR / "mapping.xml")).items
    app._mappingColorCodes = {item.position: item.colorCodes for item in items}
    return app


## @brief 解析被测源码，返回 CalibrationApp 的方法名到 AST 函数节点映射
def _appMethods() -> dict[str, ast.FunctionDef]:
    tree = ast.parse(APP_SOURCE.read_text(encoding="utf-8"))
    methods: dict[str, ast.FunctionDef] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef) and node.name == "CalibrationApp":
            for item in node.body:
                if isinstance(item, ast.FunctionDef):
                    methods[item.name] = item
    return methods


## @brief 判断函数体内是否有对指定名字的调用（同时覆盖裸函数名与 self.xxx 方法调用）
def _callsName(func: ast.FunctionDef, name: str) -> bool:
    for node in ast.walk(func):
        if not isinstance(node, ast.Call):
            continue
        target = node.func
        if isinstance(target, ast.Name) and target.id == name:
            return True
        if isinstance(target, ast.Attribute) and target.attr == name:
            return True
    return False


## @brief 由生产色表构造 0~5 已标定条目 + 10 号 reserved，供 validateRows 全局自检使用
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


## @brief 构造一条 5 环坐标互异、落在 ROI 内的合法标定行；色号与 suggestedHsv 可注入
def _rowWithCodes(
    position: str,
    codes: tuple[int, ...],
    suggestedHsv: tuple[int, int, int] | None = None,
) -> CalibrationRow:
    rings = [
        RingPoint(
            index=index,
            cx=20 * index,
            cy=20,
            radius=6,
            colorCode=codes[index - 1],
            suggestedHsv=suggestedHsv,
        )
        for index in range(1, 6)
    ]
    return CalibrationRow(
        cameraIndex=1,
        deviceIndex=1,
        position=position,
        roi=(0, 0, 200, 200),
        rings=rings,
        referenceWidth=640,
        referenceHeight=480,
        isCalibration=True,
    )


# 对应验收项 e3-简化-1：_colorCodesForPosition 从真实 mapping 返回 5 位色号（01-01 / 05-40）
def testColorCodesForPositionReadsProductionMapping() -> None:
    app = _appWithProductionMapping()
    assert app._colorCodesForPosition("01-01") == (0, 1, 0, 0, 0)
    assert app._colorCodesForPosition("05-40") == (0, 1, 5, 5, 5)


# 对应验收项 e3-简化-1：_colorCodesForPosition 对缺失货位抛 EdgeError(CONFIG)
def testColorCodesForPositionRaisesForMissingPosition() -> None:
    app = _appWithProductionMapping()
    with pytest.raises(EdgeError) as raised:
        app._colorCodesForPosition("99-99")
    assert raised.value.code == ErrorCode.CONFIG


# 对应验收项 e3-简化-2：object.__new__ 桩填字典后 _colorCodesForPosition 返回 5 位且色号在 0~5
def testColorCodesForPositionReturnsFiveInRangeCodes() -> None:
    app = _appWithProductionMapping()
    codes = app._colorCodesForPosition("05-40")
    assert isinstance(codes, tuple)
    assert len(codes) == 5
    assert all(isinstance(code, int) and 0 <= code <= 5 for code in codes)


# 对应验收项 e3-简化-2：四处 RingPoint 构造点不再调用 _detectColorCodeAt 投票识别，改从 mapping 注入
# （GUI 构造路径依赖大量未定型控件状态，难以稳定触发，按用户许可改用源码 AST 断言）
def testColorCodeConstructorsUseMappingNotVote() -> None:
    methods = _appMethods()
    for name in ("_onRingClick", "_loadGeometryRows", "_onPositionSelected"):
        func = methods[name]
        assert _callsName(func, "_colorCodesForPosition") is True, f"{name} 未从 mapping 注入色号"
        assert _callsName(func, "_detectColorCodeAt") is False, f"{name} 仍在投票识别色号"


# 对应验收项 e3-简化-3：buildGeometryXml 写出的 color_Index 逐位等于 mapping 的 01-01 色号
def testBuildGeometryXmlUsesMappingCodes0101() -> None:
    app = _appWithProductionMapping()
    codes = app._colorCodesForPosition("01-01")
    root = buildGeometryXml([_rowWithCodes("01-01", codes)])
    rings = root.findall("camera/position/rings/ring")
    assert [int(ring.get("color_Index")) for ring in rings] == list(codes)


# 对应验收项 e3-简化-3：buildGeometryXml 写出的 color_Index 逐位等于 mapping 的 05-40 色号
def testBuildGeometryXmlUsesMappingCodes0540() -> None:
    app = _appWithProductionMapping()
    codes = app._colorCodesForPosition("05-40")
    root = buildGeometryXml([_rowWithCodes("05-40", codes)])
    rings = root.findall("camera/position/rings/ring")
    assert [int(ring.get("color_Index")) for ring in rings] == list(codes)


# 对应验收项 e3-简化-4：suggestedHsv=None 的合法标定行不再因缺少采样而抛错
def testValidateRowsAllowsMissingSuggestedHsv() -> None:
    assert validateRows([_rowWithCodes("01-01", (0, 1, 2, 3, 5))], _productionEntries()) is None


# 对应验收项 e3-简化-4：suggestedHsv 落在色表区间外但色号合法的行不再抛错（区间校验已删）
def testValidateRowsIgnoresSuggestedHsvRange() -> None:
    row = _rowWithCodes("01-01", (0, 1, 2, 3, 5), suggestedHsv=(179, 0, 0))
    assert validateRows([row], _productionEntries()) is None


# 对应验收项 e3-简化-4：色号越界 9 仍抛 EdgeError(CONFIG)
def testValidateRowsStillRejectsOutOfRangeCode() -> None:
    row = _rowWithCodes("01-01", (9, 1, 2, 3, 5))
    with pytest.raises(EdgeError) as raised:
        validateRows([row], _productionEntries())
    assert raised.value.code == ErrorCode.CONFIG


# 对应验收项 e3-简化-5：_buildColorPanel 函数体内不再构造 Listbox/Combobox（AST 源码级断言）
def testBuildColorPanelHasNoListboxOrCombobox() -> None:
    methods = _appMethods()
    func = methods["_buildColorPanel"]
    for node in ast.walk(func):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            assert node.func.attr not in ("Listbox", "Combobox"), (
                f"_buildColorPanel 仍在构造 {node.func.attr}"
            )


# 对应验收项 e3-简化-5：_buildColorPanel 不再引用 AUTO_FIT_COLORS_TEXT / CHECK_CODES_TEXT 按钮文案
def testBuildColorPanelHasNoObsoleteButtonTexts() -> None:
    methods = _appMethods()
    func = methods["_buildColorPanel"]
    names = {node.id for node in ast.walk(func) if isinstance(node, ast.Name)}
    assert "AUTO_FIT_COLORS_TEXT" not in names
    assert "CHECK_CODES_TEXT" not in names


# 对应验收项 e3-简化-6：写盘入口 _writeConfigNow 不再调用 syncMappingColorCodes 反写 mapping
def testWritePathsNoLongerSyncMapping() -> None:
    methods = _appMethods()
    assert _callsName(methods["_writeConfigNow"], "syncMappingColorCodes") is False, (
        "_writeConfigNow 仍在反写 mapping"
    )
