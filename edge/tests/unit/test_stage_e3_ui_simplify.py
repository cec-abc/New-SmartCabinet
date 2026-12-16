"""e3 标定软件精简配套轻量契约测试：用 AST 解析源码守住功能"确实删了/加了"。"""
## @file edge/tests/unit/test_stage_e3_ui_simplify.py
## @brief 用 ast.parse 读取生产源码（不导入、不实例化 tkinter），断言：对焦/三模式/增删行/
##   孤儿行相关函数与常量引用已删除；货位表新增"预制颜色"列；新增 formatPresetColorCodes
##   函数与 _zoomToCurrentRoi 方法。GUI 无法自动化时以源码结构作为删/加的硬契约闸门。
## @author 袁燕
from __future__ import annotations

import ast
from pathlib import Path

## 被测源码（相对本文件定位，不依赖 pytest 工作目录）
_CALIBRATION_APP: Path = (
    Path(__file__).resolve().parents[2] / "tools" / "config_manage" / "calibration_app.py"
)

## 应删除的函数定义名（对焦 + 三模式 + 增删行 + 孤儿行清理）
_REMOVED_FUNCTIONS: tuple[str, ...] = (
    "_focusOnPoint",
    "_clearFocusPoint",
    "loadFocusMemory",
    "_pruneOrphanRows",
    "_addCurrentRow",
    "_deleteCurrentPosition",
)
## 应删除的常量标识符（对焦色 / 对焦模式）
_REMOVED_CONSTANTS: tuple[str, ...] = ("MODE_FOCUS", "FOCUS_POINT_COLOR")


def _module() -> ast.Module:
    """解析生产源码为 AST（不执行、不导入模块）。"""
    return ast.parse(_CALIBRATION_APP.read_text(encoding="UTF-8"), filename=str(_CALIBRATION_APP))


def _allFunctionNames(module: ast.Module) -> set[str]:
    """收集模块内所有函数/方法定义名。"""
    return {
        node.name
        for node in ast.walk(module)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    }


def _referencedIdentifiers(module: ast.Module) -> set[str]:
    """收集所有 Name.id 与 Attribute.attr，覆盖常量定义点与使用点。"""
    names: set[str] = set()
    for node in ast.walk(module):
        if isinstance(node, ast.Name):
            names.add(node.id)
        elif isinstance(node, ast.Attribute):
            names.add(node.attr)
    return names


def _moduleFunctionNodes(module: ast.Module) -> dict[str, ast.FunctionDef]:
    """收集模块顶层函数定义节点。"""
    return {node.name: node for node in module.body if isinstance(node, ast.FunctionDef)}


def _methodNames(module: ast.Module) -> set[str]:
    """收集所有 ClassDef 内的方法名。"""
    names: set[str] = set()
    for cls in (node for node in ast.walk(module) if isinstance(node, ast.ClassDef)):
        names.update(
            member.name
            for member in cls.body
            if isinstance(member, (ast.FunctionDef, ast.AsyncFunctionDef))
        )
    return names


def _positionColumns(module: ast.Module) -> tuple[str, ...]:
    """取模块级 POSITION_COLUMNS 赋值元组中的字符串元素。"""
    for node in module.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1:
            target, value = node.targets[0], node.value
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            target, value = node.target, node.value
        else:
            continue
        if (
            isinstance(target, ast.Name)
            and target.id == "POSITION_COLUMNS"
            and isinstance(value, ast.Tuple)
        ):
            return tuple(
                element.value
                for element in value.elts
                if isinstance(element, ast.Constant) and isinstance(element.value, str)
            )
    return ()


# 对应验收项 e3-精简-1：对焦/三模式/增删行/孤儿行相关函数定义已全部删除
def testRemovedFunctionsAbsent() -> None:
    defined = _allFunctionNames(_module())
    stillPresent = [name for name in _REMOVED_FUNCTIONS if name in defined]
    assert stillPresent == [], f"仍残留被删函数定义：{stillPresent}"


# 对应验收项 e3-精简-2：源码不再引用 MODE_FOCUS / FOCUS_POINT_COLOR 常量
def testFocusConstantsAbsent() -> None:
    identifiers = _referencedIdentifiers(_module())
    stillPresent = [name for name in _REMOVED_CONSTANTS if name in identifiers]
    assert stillPresent == [], f"仍残留被删常量引用：{stillPresent}"


# 对应验收项 e3-精简-3：货位清单 POSITION_COLUMNS 新增"预制颜色"列
def testPositionColumnsIncludePresetColor() -> None:
    columns = _positionColumns(_module())
    assert isinstance(columns, tuple)
    assert "预制颜色" in columns, f"POSITION_COLUMNS 实际为：{columns}"


# 对应验收项 e3-精简-4：新增 formatPresetColorCodes 模块级函数定义
def testFormatPresetColorCodesExists() -> None:
    moduleFunctions = _moduleFunctionNodes(_module())
    assert "formatPresetColorCodes" in moduleFunctions, (
        f"模块级函数实际为：{sorted(moduleFunctions)}"
    )
    assert isinstance(moduleFunctions["formatPresetColorCodes"], ast.FunctionDef)


# 对应验收项 e3-精简-5：新增 _zoomToCurrentRoi 方法定义（适应窗口改放大 ROI）
def testZoomToCurrentRoiMethodExists() -> None:
    methods = _methodNames(_module())
    assert "_zoomToCurrentRoi" in methods, f"已定义的类方法含：{sorted(methods)}"
