"""色环调色板装载：把 XML 调色板表读成强类型 HSV 色卡，配置问题一律当场判错、阻断启动。"""
from __future__ import annotations

import math
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path

from edge.exceptions import EdgeError, ErrorCode

## @file edge/infra/color_palette_loader.py
## @brief 色环调色板装载：XML 读成冻结色卡表，0~9 十色 + 10 号保留空位色，配置类问题一律当场判错
## @author 袁燕

## @brief 支持的调色板版本号
SUPPORTED_VERSION: str = "1.0"
## @brief 支持的色彩空间
COLOR_SPACE_HSV: str = "HSV"
## @brief 色相上限（OpenCV HSV）
MAX_HUE: int = 179
## @brief 色相范围文本（OpenCV HSV，0~179）
EXPECTED_H_RANGE: str = f"0-{MAX_HUE}"
## @brief 饱和度 / 明度 / RGB 通道上限
MAX_CHANNEL: int = 255
## @brief 数值下界
MIN_VALUE: int = 0
## @brief 可识别色号下界
MIN_COLOR_ID: int = 0
## @brief 可识别色号上界：只用0~5六色编码
MAX_COLOR_ID: int = 5
## @brief 保留空位色的色号（上位机协议约定，保持不变）
RESERVED_COLOR_ID: int = 10
## @brief 红色色号：打印红纸实拍色相偏粉(H≈176)，需支持色相环另一端的第二段
RED_COLOR_ID: int = 0
## @brief 红色环形第二段的色相下界（覆盖现场H≈165~179红色样本）
RED_RING_SECOND_MIN: int = 165


## @brief 单个可识别颜色：色号、名称、HSV 判定区间与打印用 RGB
@dataclass(frozen=True)
class ColorSpec:
    ## @brief 色号（0~9）
    id: int
    ## @brief 颜色名称
    name: str
    ## @brief HSV 色相下界
    hMin: int
    ## @brief HSV 色相上界
    hMax: int
    ## @brief HSV 饱和度下界
    sMin: int
    ## @brief HSV 饱和度上界
    sMax: int
    ## @brief HSV 明度下界
    vMin: int
    ## @brief HSV 明度上界
    vMax: int
    ## @brief 打印用 RGB 三通道 (r, g, b)
    printRgb: tuple[int, int, int]


## @brief 调色板：冻结色卡集合，支持按 HSV 查色号与判断空位色
@dataclass(frozen=True)
class ColorPalette:
    ## @brief 调色板版本号
    version: str
    ## @brief 色彩空间
    colorSpace: str
    ## @brief 可识别色卡（0~9 十色）
    colors: tuple[ColorSpec, ...]
    ## @brief 保留空位色的色号
    reservedId: int

    ## @brief 按 HSV 值查色号；落在某色卡闭区间内返回该色号，未命中返回 None
    #  @param h 色相（0~179）
    #  @param s 饱和度（0~255）
    #  @param v 明度（0~255）
    #  @return 命中的色号，未命中为 None
    #  @raises EdgeError 入参非有限或越界时抛出，code=CONFIG
    def colorOf(self, h: int, s: int, v: int) -> int | None:
        hue = requireInt(h, MIN_VALUE, MAX_HUE, "h")
        saturation = requireInt(s, MIN_VALUE, MAX_CHANNEL, "s")
        brightness = requireInt(v, MIN_VALUE, MAX_CHANNEL, "v")
        for spec in self.colors:
            ## 6色方案无白色；红色支持环形两段[H0,9]+[169,179]覆盖打印偏粉红纸
            hueMatches = (
                spec.hMin <= hue <= spec.hMax
                or (spec.id == RED_COLOR_ID and RED_RING_SECOND_MIN <= hue <= MAX_HUE)
            )
            if (hueMatches
                    and spec.sMin <= saturation <= spec.sMax
                    and spec.vMin <= brightness <= spec.vMax):
                return spec.id
        return None

    ## @brief 判断色号是否为 10 号保留空位色
    #  @param colorId 待判断色号
    #  @return 是空位色返回 True，否则 False
    def is10(self, colorId: int) -> bool:
        return colorId == self.reservedId


## @brief 校验数值有限且落在闭区间：先判有限再比上下界（D-19）
#  @param value 待校验数值
#  @param low 下界（含）
#  @param high 上界（含）
#  @param label 数值名称，用于报错定位
#  @return 校验后的整数值
#  @raises EdgeError 非有限 / 非整数 / 越界时抛出，code=CONFIG
def requireInt(value: float, low: int, high: int, label: str) -> int:
    if not math.isfinite(value):
        raise EdgeError(ErrorCode.CONFIG, f"调色板数值非有限: {label}={value}")
    if float(int(value)) != value:
        raise EdgeError(ErrorCode.CONFIG, f"调色板数值非整数: {label}={value}")
    result = int(value)
    if result < low or result > high:
        raise EdgeError(ErrorCode.CONFIG, f"调色板数值越界: {label}={value}")
    return result


## @brief 从 XML 属性读取整数；先转 float 判有限（D-19），再确认整数与范围
#  @param element 所属 XML 元素
#  @param name 属性名
#  @param low 下界（含）
#  @param high 上界（含）
#  @param context 报错定位上下文
#  @return 读取到的整数
#  @raises EdgeError 属性缺失 / 非法 / 越界时抛出，code=CONFIG
def parseAttrInt(element: ET.Element, name: str, low: int, high: int,
                 context: str) -> int:
    text = element.get(name, "").strip()
    if not text:
        raise EdgeError(ErrorCode.CONFIG, f"调色板缺少属性 {name}: {context}")
    try:
        value = float(text)
    except ValueError as error:
        raise EdgeError(
            ErrorCode.CONFIG, f"调色板属性非法 {name}={text}: {context}",
        ) from error
    return requireInt(value, low, high, f"{context}.{name}")


## @brief 调色板装载器：只读 XML，任何配置问题当场抛业务异常
class ColorPaletteLoader:
    ## @brief 装载调色板；文件缺失、版本不符、色卡缺失 / 重复 / 越界均判配置错误
    #  @param xmlPath 调色板 XML 文件路径
    #  @return 冻结调色板
    #  @raises EdgeError 配置不可用时抛出，code=CONFIG
    def load(self, xmlPath: str) -> ColorPalette:
        return self.loadRoot(self.readRoot(xmlPath), xmlPath)

    ## @brief 从内存根节点装载调色板；版本不符、色卡缺失 / 重复 / 越界均判配置错误
    #  @param root 调色板 XML 根节点
    #  @param context 报错定位上下文，加载文件时为文件路径
    #  @return 冻结调色板
    #  @raises EdgeError 配置不可用时抛出，code=CONFIG
    def loadRoot(self, root: ET.Element, context: str = "调色板根节点") -> ColorPalette:
        version = self.requireAttr(root, "version", context)
        if version != SUPPORTED_VERSION:
            raise EdgeError(ErrorCode.CONFIG, f"调色板版本不支持: {version}")
        colorSpace = self.requireAttr(root, "colorSpace", context)
        if colorSpace != COLOR_SPACE_HSV:
            raise EdgeError(ErrorCode.CONFIG, f"调色板色彩空间不支持: {colorSpace}")
        hRange = self.requireAttr(root, "hRange", context)
        if hRange != EXPECTED_H_RANGE:
            raise EdgeError(ErrorCode.CONFIG, f"调色板色相范围不支持: {hRange}")
        colors: list[ColorSpec] = []
        seenIds: set[int] = set()
        hasReserved = False
        for colorElement in root.findall("color"):
            colorId = parseAttrInt(
                colorElement, "id", MIN_COLOR_ID, RESERVED_COLOR_ID, "color",
            )
            if colorId in seenIds:
                raise EdgeError(ErrorCode.CONFIG, f"调色板色号重复: {colorId}")
            seenIds.add(colorId)
            if colorId == RESERVED_COLOR_ID:
                if colorElement.get("reserved", "").strip() != "true":
                    raise EdgeError(
                        ErrorCode.CONFIG, "10 号保留空位色必须标记 reserved=true",
                    )
                hasReserved = True
                continue
            colors.append(self.buildColorSpec(colorElement, colorId))
        if not hasReserved:
            raise EdgeError(ErrorCode.CONFIG, "调色板缺少 10 号保留空位色")
        expectedIds = set(range(MIN_COLOR_ID, MAX_COLOR_ID + 1))
        if {spec.id for spec in colors} != expectedIds:
            raise EdgeError(ErrorCode.CONFIG, "调色板可识别色卡必须是 0~5 六色")
        return ColorPalette(version, colorSpace, tuple(colors), RESERVED_COLOR_ID)

    ## @brief 读取并解析 XML 根节点
    #  @param xmlPath 调色板 XML 文件路径
    #  @return 根节点
    #  @raises EdgeError 文件缺失 / 解析失败时抛出，code=CONFIG
    def readRoot(self, xmlPath: str) -> ET.Element:
        path = Path(xmlPath)
        if not path.is_file():
            raise EdgeError(ErrorCode.CONFIG, f"调色板文件不存在: {xmlPath}")
        try:
            tree = ET.parse(str(path))
        except (ET.ParseError, OSError, UnicodeError) as error:
            raise EdgeError(ErrorCode.CONFIG, f"调色板解析失败: {error}") from error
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
            raise EdgeError(ErrorCode.CONFIG, f"调色板缺少属性 {name}: {context}")
        return text

    ## @brief 把单个 color 元素读成色卡；缺 hsv / printRgb 或区间倒置均判配置错误
    #  @param element color 元素
    #  @param colorId 色号
    #  @return 冻结色卡
    #  @raises EdgeError 色卡内容非法时抛出，code=CONFIG
    def buildColorSpec(self, element: ET.Element, colorId: int) -> ColorSpec:
        name = element.get("name", "").strip()
        if not name:
            raise EdgeError(ErrorCode.CONFIG, f"调色板色卡 {colorId} 缺少名称")
        context = f"色卡{colorId}"
        hsv = element.find("hsv")
        if hsv is None:
            raise EdgeError(ErrorCode.CONFIG, f"调色板色卡 {colorId} 缺少 hsv")
        rgb = element.find("printRgb")
        if rgb is None:
            raise EdgeError(ErrorCode.CONFIG, f"调色板色卡 {colorId} 缺少 printRgb")
        hMin = parseAttrInt(hsv, "hMin", MIN_VALUE, MAX_HUE, f"{context}.hsv")
        hMax = parseAttrInt(hsv, "hMax", MIN_VALUE, MAX_HUE, f"{context}.hsv")
        sMin = parseAttrInt(hsv, "sMin", MIN_VALUE, MAX_CHANNEL, f"{context}.hsv")
        sMax = parseAttrInt(hsv, "sMax", MIN_VALUE, MAX_CHANNEL, f"{context}.hsv")
        vMin = parseAttrInt(hsv, "vMin", MIN_VALUE, MAX_CHANNEL, f"{context}.hsv")
        vMax = parseAttrInt(hsv, "vMax", MIN_VALUE, MAX_CHANNEL, f"{context}.hsv")
        if hMin > hMax or sMin > sMax or vMin > vMax:
            raise EdgeError(
                ErrorCode.CONFIG, f"调色板色卡 {colorId} HSV 区间下界大于上界",
            )
        red = parseAttrInt(rgb, "r", MIN_VALUE, MAX_CHANNEL, f"{context}.printRgb")
        green = parseAttrInt(rgb, "g", MIN_VALUE, MAX_CHANNEL, f"{context}.printRgb")
        blue = parseAttrInt(rgb, "b", MIN_VALUE, MAX_CHANNEL, f"{context}.printRgb")
        return ColorSpec(
            id=colorId, name=name,
            hMin=hMin, hMax=hMax, sMin=sMin, sMax=sMax, vMin=vMin, vMax=vMax,
            printRgb=(red, green, blue),
        )
