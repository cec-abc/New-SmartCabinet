"""映射表装载：把 XML 映射表读成强类型色号映射，配置问题一律当场判错、阻断启动。"""
from __future__ import annotations

import math
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path

from edge.exceptions import EdgeError, ErrorCode
from edge.infra.color_code_constants import WILDCARD_CODE

## @file edge/infra/mapping_loader.py
## @brief 映射表装载：XML 读成冻结色号映射，位置去 A- 对齐数据库，配置类问题一律当场判错
## @author 袁燕

## @brief 支持的映射表版本号
SUPPORTED_VERSION: str = "1"
## @brief 货位号 A- 前缀
POSITION_PREFIX: str = "A-"
## @brief 货位号格式：层号-位置号，去 A- 前缀
POSITION_PATTERN: re.Pattern[str] = re.compile(r"^\d{2}-\d{2}$")
## @brief 色号数量
CODE_COUNT: int = 5
## @brief 色号下界
MIN_CODE: int = 0
## @brief 色号上界：只用0~5六色编码
MAX_CODE: int = 5


## @brief 去除A-前缀并校验货位号格式
#  @param position 原始货位号
#  @return 两位层号-两位位置号形式的货位号
#  @raises EdgeError 格式非法时抛出，code=CONFIG
def normalizePosition(position: str) -> str:
    normalized = position.strip()
    if normalized.startswith(POSITION_PREFIX):
        normalized = normalized[len(POSITION_PREFIX):]
    if POSITION_PATTERN.fullmatch(normalized) is None:
        raise EdgeError(
            ErrorCode.CONFIG,
            f"货位号格式非法: {position}，应为 01-01（可带 A- 前缀）",
        )
    return normalized


## @brief 单条映射项：货位号、工具编号与 5 个色号
@dataclass(frozen=True)
class MappingItem:
    ## @brief 货位号（层号-位置号，如 01-01）
    position: str
    ## @brief 工具编号
    toolId: str
    ## @brief 5 个色号（0~5，10为保留空位色）
    colorCodes: tuple[int, ...]
    ## @brief 可互换工具组；空表示传统“一货位一工具”模式
    group: str = ""


## @brief 映射表：冻结映射项集合，支持按货位号查映射
@dataclass(frozen=True)
class MappingTable:
    ## @brief 映射项列表
    items: tuple[MappingItem, ...]
    ## @brief 货位号索引；冻结对象初始化后由 __post_init__ 建立
    _byPosition: dict[str, MappingItem] = field(
        init=False, repr=False, compare=False, default_factory=dict,
    )
    ## @brief 五位色号索引；冻结对象初始化后由 __post_init__ 建立
    _byColorCodes: dict[tuple[int, ...], MappingItem] = field(
        init=False, repr=False, compare=False, default_factory=dict,
    )
    ## @brief 可互换工具组索引；空组不进入该索引
    _byGroup: dict[str, tuple[MappingItem, ...]] = field(
        init=False, repr=False, compare=False, default_factory=dict,
    )
    ## @brief 工具号索引；用于判断识别出的工具属于哪个互换组
    _byToolId: dict[str, MappingItem] = field(
        init=False, repr=False, compare=False, default_factory=dict,
    )

    ## @brief 建立只读查找索引，避免120货位逐帧线性扫描
    #  @return 无
    def __post_init__(self) -> None:
        positionIndex: dict[str, MappingItem] = {}
        colorIndex: dict[tuple[int, ...], MappingItem] = {}
        groupIndex: dict[str, list[MappingItem]] = {}
        toolIndex: dict[str, MappingItem] = {}
        for item in self.items:
            positionIndex[item.position] = item
            ## 与旧线性查找一致：重复色码时保留首次命中项
            colorIndex.setdefault(item.colorCodes, item)
            toolIndex[item.toolId] = item
            if item.group:
                groupIndex.setdefault(item.group, []).append(item)
        object.__setattr__(self, "_byPosition", positionIndex)
        object.__setattr__(self, "_byColorCodes", colorIndex)
        object.__setattr__(
            self, "_byGroup",
            {group: tuple(items) for group, items in groupIndex.items()},
        )
        object.__setattr__(self, "_byToolId", toolIndex)

    ## @brief 按货位号查映射项
    #  @param position 货位号
    #  @return 命中的映射项，未命中为 None
    def byPosition(self, position: str) -> MappingItem | None:
        return self._byPosition.get(position)

    ## @brief 按五位色环码反查映射项，用于错放时填写实际工具号
    #  @param colorCodes 实际读出的五位色号，长度须为 5
    #  @return 唯一命中的映射项；无命中或长度非法返回 None
    def byColorCodes(self, colorCodes: tuple[int, ...]) -> MappingItem | None:
        if len(colorCodes) != 5:
            return None
        return self._byColorCodes.get(colorCodes)

    ## @brief 按互换组查该组所有映射项
    #  @param group 互换组名
    #  @return 组内映射项；无此组返回空元组
    def byGroup(self, group: str) -> tuple[MappingItem, ...]:
        if not group:
            return ()
        return self._byGroup.get(group, ())

    ## @brief 按工具号查映射项
    #  @param toolId 工具编号
    #  @return 命中的映射项，未命中为 None
    def byToolId(self, toolId: str) -> MappingItem | None:
        if not toolId:
            return None
        return self._byToolId.get(toolId)


## @brief 从 XML 属性读取单个色号；先判有限（D-19）再确认整数与 0~5 范围
#  @param text 色号文本
#  @param context 报错定位上下文
#  @return 读取到的色号
#  @raises EdgeError 文本非法 / 非有限 / 越界时抛出，code=CONFIG
def parseCode(text: str, context: str) -> int:
    if not text:
        raise EdgeError(ErrorCode.CONFIG, f"映射表色号为空: {context}")
    try:
        value = float(text)
    except ValueError as error:
        raise EdgeError(
            ErrorCode.CONFIG, f"映射表色号非法: {text} ({context})",
        ) from error
    if not math.isfinite(value):
        raise EdgeError(ErrorCode.CONFIG, f"映射表色号非有限: {text} ({context})")
    if float(int(value)) != value:
        raise EdgeError(ErrorCode.CONFIG, f"映射表色号非整数: {text} ({context})")
    code = int(value)
    if code == WILDCARD_CODE:
        return code
    if code < MIN_CODE or code > MAX_CODE:
        raise EdgeError(ErrorCode.CONFIG, f"映射表色号越界: {code} ({context})")
    return code


## @brief 映射表装载器：只读 XML，任何配置问题当场抛业务异常
class MappingLoader:
    ## @brief 装载映射表；文件缺失、版本不符、货位重复 / 格式非法、色号非法均判配置错误
    #  @param xmlPath 映射表 XML 文件路径
    #  @return 冻结映射表
    #  @raises EdgeError 配置不可用时抛出，code=CONFIG
    def load(self, xmlPath: str) -> MappingTable:
        root = self.readRoot(xmlPath)
        version = self.requireAttr(root, "version", xmlPath)
        if version != SUPPORTED_VERSION:
            raise EdgeError(ErrorCode.CONFIG, f"映射表版本不支持: {version}")
        items: list[MappingItem] = []
        positions: set[str] = set()
        for itemElement in root.findall("item"):
            item = self.buildItem(itemElement)
            if item.position in positions:
                raise EdgeError(
                    ErrorCode.CONFIG, f"映射表货位重复: {item.position}",
                )
            positions.add(item.position)
            items.append(item)
        if not items:
            raise EdgeError(ErrorCode.CONFIG, "映射表没有数据项")
        groupPrefixes: dict[str, tuple[int, ...]] = {}
        for item in items:
            if not item.group:
                continue
            prefix = tuple(item.colorCodes[:2])
            if item.group in groupPrefixes and groupPrefixes[item.group] != prefix:
                raise EdgeError(
                    ErrorCode.CONFIG,
                    f"互换组 {item.group} 前两位色码不一致，不能代表同一机组",
                )
            groupPrefixes[item.group] = prefix
        return MappingTable(tuple(items))

    ## @brief 读取并解析 XML 根节点
    #  @param xmlPath 映射表 XML 文件路径
    #  @return 根节点
    #  @raises EdgeError 文件缺失 / 解析失败时抛出，code=CONFIG
    def readRoot(self, xmlPath: str) -> ET.Element:
        path = Path(xmlPath)
        if not path.is_file():
            raise EdgeError(ErrorCode.CONFIG, f"映射表文件不存在: {xmlPath}")
        try:
            tree = ET.parse(str(path))
        except (ET.ParseError, OSError, UnicodeError) as error:
            raise EdgeError(ErrorCode.CONFIG, f"映射表解析失败: {error}") from error
        return tree.getroot()

    ## @brief 读取必填属性文本
    #  @param element XML 元素
    #  @param name 属性名
    #  @param context 报错定位上下文
    #  @return 非空属性文本
    #  @raises EdgeError 属性缺失时抛出，code=CONFIG
    def requireAttr(self, element: ET.Element, name: str, context: str) -> str:
        text = element.get(name, "").strip()
        if not text:
            raise EdgeError(ErrorCode.CONFIG, f"映射表缺少属性 {name}: {context}")
        return text

    ## @brief 把 item 元素读成映射项；货位号 / 工具编号 / 色号非法均判配置错误
    #  @param element item 元素
    #  @return 冻结映射项
    #  @raises EdgeError 映射项内容非法时抛出，code=CONFIG
    def buildItem(self, element: ET.Element) -> MappingItem:
        position = self.requireAttr(element, "position", "item")
        if not POSITION_PATTERN.fullmatch(position):
            raise EdgeError(ErrorCode.CONFIG, f"映射表货位号格式非法: {position}")
        toolId = self.requireAttr(element, "toolId", position)
        colorText = self.requireAttr(element, "colorCodes", position)
        parts = [part.strip() for part in colorText.split(",")]
        if len(parts) != CODE_COUNT:
            raise EdgeError(
                ErrorCode.CONFIG,
                f"映射表色号数量非法（应为 {CODE_COUNT} 个）: {position}",
            )
        codes = tuple(parseCode(part, position) for part in parts)
        group = element.get("group", "").strip()
        return MappingItem(
            position=position, toolId=toolId, colorCodes=codes, group=group,
        )
