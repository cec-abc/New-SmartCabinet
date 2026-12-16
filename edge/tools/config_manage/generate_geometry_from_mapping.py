"""依据 mapping.xml 生成 10 路几何骨架 geometry.xml，并在写盘前完成装载自检。"""
from __future__ import annotations

import argparse
import os
import re
import shutil
import sys
import tempfile
import xml.etree.ElementTree as ET
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

## @file edge/tools/config_manage/generate_geometry_from_mapping.py
## @brief 依据映射表生成结构化几何骨架，保留 10 路相机节点并调用生产装载器自检
## @author 袁燕

## @brief 本模块所在目录
MODULE_DIR: Path = Path(__file__).resolve().parent
## @brief edge 包目录相对本模块目录的父级下标
EDGE_PACKAGE_PARENT_INDEX: int = 1
## @brief edge 包目录
EDGE_PACKAGE_DIR: Path = MODULE_DIR.parents[EDGE_PACKAGE_PARENT_INDEX]
## @brief 仓库根目录
REPOSITORY_ROOT: Path = EDGE_PACKAGE_DIR.parent

## @brief 直接执行脚本时把仓库根加入模块搜索路径（导入 edge 包前置条件）
if str(REPOSITORY_ROOT) not in sys.path:
    sys.path.insert(0, str(REPOSITORY_ROOT))

from edge.exceptions import EdgeError, ErrorCode  # noqa: E402
from edge.infra.mapping_loader import MappingItem, MappingLoader  # noqa: E402
from edge.infra.ring_geometry_loader import RingGeometryLoader  # noqa: E402

## @brief 仓库根相对默认映射表的目录
DEFAULT_CONFIG_RELATIVE_DIR: Path = Path("edge") / "config"
## @brief 默认映射表路径（相对仓库根解析）
DEFAULT_MAPPING_PATH: Path = REPOSITORY_ROOT / DEFAULT_CONFIG_RELATIVE_DIR / "mapping.xml"
## @brief 默认几何产物路径（相对仓库根解析）
DEFAULT_OUTPUT_PATH: Path = REPOSITORY_ROOT / DEFAULT_CONFIG_RELATIVE_DIR / "geometry.xml"

## @brief XML 声明（LF 换行，避免 ET.tostring 重复生成声明）
XML_DECLARATION: str = "<?xml version='1.0' encoding='UTF-8'?>\n"
## @brief XML 文件编码
XML_ENCODING: str = "UTF-8"
## @brief XML 缩进空白
XML_INDENT: str = "  "
## @brief 临时文件后缀
TEMPORARY_FILE_SUFFIX: str = ".tmp"
## @brief 备份文件后缀
BACKUP_FILE_SUFFIX: str = ".bak"

## @brief 环布局版本（与生产装载器契约一致）
RING_LAYOUT_VERSION: str = "1.0"
## @brief 环布局根元素名
RING_LAYOUT_TAG: str = "ringLayout"
## @brief 相机元素名
CAMERA_ELEMENT_TAG: str = "camera"
## @brief 货位元素名
POSITION_ELEMENT_TAG: str = "position"
## @brief ROI 元素名
ROI_ELEMENT_TAG: str = "roi"
## @brief 色环集合元素名
RINGS_ELEMENT_TAG: str = "rings"
## @brief 色环元素名
RING_ELEMENT_TAG: str = "ring"

## @brief 默认基准宽度（与 config.ini 的 CAM1 采集档一致）
DEFAULT_REFERENCE_WIDTH: int = 1280
## @brief 默认基准高度（与 config.ini 的 CAM1 采集档一致）
DEFAULT_REFERENCE_HEIGHT: int = 720
## @brief 基准尺寸下限（与生产装载器一致）
REFERENCE_SIZE_MIN: int = 1
## @brief 基准尺寸上限（与生产装载器一致）
REFERENCE_SIZE_MAX: int = 8192

## @brief 货位号 A- 前缀
POSITION_PREFIX: str = "A-"
## @brief 去前缀后的货位号格式：层-位，均为两位数字
POSITION_PATTERN: re.Pattern[str] = re.compile(r"^(\d{2})-(\d{2})$")
## @brief 层数
LAYER_COUNT: int = 5
## @brief 层号列表
LAYER_NUMBERS: tuple[int, ...] = tuple(range(1, LAYER_COUNT + 1))
## @brief 每货位色环数量
RING_COUNT: int = 5
## @brief 色号下限
COLOR_CODE_MIN: int = 0
## @brief 色号上限
COLOR_CODE_MAX: int = 5

## @brief 骨架态标定状态：未标定
UNCALIBRATED_FLAG: str = "0"
## @brief 骨架态色环圆心与半径：全 0
SKELETON_RING_VALUE: int = 0
## @brief ROI 左上角横坐标
ROI_X1: int = 0
## @brief ROI 左上角纵坐标
ROI_Y1: int = 0

## @brief 相机前注释模板：层号、相机号与负责货位区间
CAMERA_COMMENT_TEMPLATE: str = (
    " 第 {layerNumber:02d} 层 · CAM{cameraIndex} · "
    "{layerNumber:02d}-{startSlot:02d}~{layerNumber:02d}-{endSlot:02d} "
)


## @brief 单路相机负责的层与货位区间
@dataclass(frozen=True)
class CameraRangeSpec:
    ## @brief 相机索引（同时作为 workerId）
    cameraIndex: int
    ## @brief 层号
    layerNumber: int
    ## @brief 起始货位序号（含）
    startSlot: int
    ## @brief 结束货位序号（含）
    endSlot: int


## @brief 10 路相机货位分配表（01~04 层各 22+22，05 层 20+20）
CAMERA_RANGE_SPECS: tuple[CameraRangeSpec, ...] = (
    CameraRangeSpec(cameraIndex=1, layerNumber=1, startSlot=1, endSlot=22),
    CameraRangeSpec(cameraIndex=2, layerNumber=1, startSlot=23, endSlot=44),
    CameraRangeSpec(cameraIndex=3, layerNumber=2, startSlot=1, endSlot=22),
    CameraRangeSpec(cameraIndex=4, layerNumber=2, startSlot=23, endSlot=44),
    CameraRangeSpec(cameraIndex=5, layerNumber=3, startSlot=1, endSlot=22),
    CameraRangeSpec(cameraIndex=6, layerNumber=3, startSlot=23, endSlot=44),
    CameraRangeSpec(cameraIndex=7, layerNumber=4, startSlot=1, endSlot=22),
    CameraRangeSpec(cameraIndex=8, layerNumber=4, startSlot=23, endSlot=44),
    CameraRangeSpec(cameraIndex=9, layerNumber=5, startSlot=1, endSlot=20),
    CameraRangeSpec(cameraIndex=10, layerNumber=5, startSlot=21, endSlot=40),
)
## @brief 相机数量
CAMERA_COUNT: int = len(CAMERA_RANGE_SPECS)
## @brief 相机索引下限
CAMERA_INDEX_MIN: int = 1
## @brief 相机索引上限
CAMERA_INDEX_MAX: int = CAMERA_COUNT


## @brief 解析命令行参数
#  @param argv 命令行参数序列；None 表示使用 sys.argv
#  @return argparse 解析结果
#  @raises SystemExit 参数错误或请求帮助时由 argparse 抛出
def parseArguments(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="依据 mapping.xml 生成 10 路 geometry.xml 骨架（支持 dry-run）",
    )
    parser.add_argument(
        "--mapping",
        type=Path,
        default=DEFAULT_MAPPING_PATH,
        help=f"输入映射表，默认 {DEFAULT_MAPPING_PATH.relative_to(REPOSITORY_ROOT)}",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=DEFAULT_OUTPUT_PATH,
        help=f"输出几何表，默认 {DEFAULT_OUTPUT_PATH.relative_to(REPOSITORY_ROOT)}",
    )
    parser.add_argument(
        "--reference-width",
        type=int,
        default=DEFAULT_REFERENCE_WIDTH,
        help=f"基准宽度，默认 {DEFAULT_REFERENCE_WIDTH}",
    )
    parser.add_argument(
        "--reference-height",
        type=int,
        default=DEFAULT_REFERENCE_HEIGHT,
        help=f"基准高度，默认 {DEFAULT_REFERENCE_HEIGHT}",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="只打印统计信息，不写盘、不备份",
    )
    return parser.parse_args(argv)


## @brief 将命令行路径按仓库根解析为绝对路径
#  @param path 命令行传入路径或默认路径
#  @return 解析后的绝对路径
#  @raises EdgeError 路径类型非法时抛出，code=CONFIG
def resolveRepoRelativePath(path: Path) -> Path:
    if not isinstance(path, Path):
        raise EdgeError(ErrorCode.CONFIG, f"路径参数类型非法: {path!r}")
    if path.is_absolute():
        return path.resolve()
    return (REPOSITORY_ROOT / path).resolve()


## @brief 使用生产 loader 读取映射表项
#  @param mappingPath 映射表路径
#  @return 映射表项列表
#  @raises EdgeError 文件缺失或映射表内容非法时抛出，code=CONFIG
def loadMappingItems(mappingPath: Path) -> list[MappingItem]:
    mappingTable = MappingLoader().load(str(mappingPath))
    return list(mappingTable.items)


## @brief 去 A- 前缀并校验货位号格式
#  @param position 原始货位号
#  @return 去前缀后的货位号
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


## @brief 从货位号提取层号与货位序号
#  @param position 原始货位号（可带 A- 前缀）
#  @return 层号与货位序号组成的二元组
#  @raises EdgeError 格式非法时抛出，code=CONFIG
def parsePositionNumbers(position: str) -> tuple[int, int]:
    matched = POSITION_PATTERN.fullmatch(normalizePosition(position))
    if matched is None:
        raise EdgeError(ErrorCode.CONFIG, f"货位号格式非法: {position}")
    return int(matched.group(1)), int(matched.group(2))


## @brief 按 10 路分配表计算货位所属相机索引
#  @param position 原始货位号（可带 A- 前缀）
#  @return 相机索引 1~10
#  @raises EdgeError 格式非法或超出分配表时抛出，code=CONFIG
def cameraIndexForPosition(position: str) -> int:
    layerNumber, slotNumber = parsePositionNumbers(position)
    for cameraRange in CAMERA_RANGE_SPECS:
        if (
            cameraRange.layerNumber == layerNumber
            and cameraRange.startSlot <= slotNumber <= cameraRange.endSlot
        ):
            return cameraRange.cameraIndex
    raise EdgeError(ErrorCode.CONFIG, f"货位号超出 10 路分配表: {position}")


## @brief 依据映射项生成 10 路未标定几何骨架（纯函数，不读写文件）
#  @param mappingItems 生产 loader 读取的映射项序列
#  @param referenceWidth 基准宽度
#  @param referenceHeight 基准高度
#  @return 环布局根元素
#  @raises EdgeError 基准尺寸、货位归属、色号非法或货位重复时抛出，code=CONFIG
def buildSkeletonGeometry(
    mappingItems: Sequence[MappingItem],
    referenceWidth: int = DEFAULT_REFERENCE_WIDTH,
    referenceHeight: int = DEFAULT_REFERENCE_HEIGHT,
) -> ET.Element:
    if (
        referenceWidth < REFERENCE_SIZE_MIN
        or referenceWidth > REFERENCE_SIZE_MAX
        or referenceHeight < REFERENCE_SIZE_MIN
        or referenceHeight > REFERENCE_SIZE_MAX
    ):
        raise EdgeError(
            ErrorCode.CONFIG,
            f"基准尺寸越界: {referenceWidth}x{referenceHeight}",
        )

    groupedItems: dict[int, list[MappingItem]] = {
        cameraRange.cameraIndex: [] for cameraRange in CAMERA_RANGE_SPECS
    }
    seenPositions: set[str] = set()
    for mappingItem in mappingItems:
        normalizedPosition = normalizePosition(mappingItem.position)
        if normalizedPosition in seenPositions:
            raise EdgeError(ErrorCode.CONFIG, f"映射项货位重复: {normalizedPosition}")
        seenPositions.add(normalizedPosition)
        cameraIndex = cameraIndexForPosition(mappingItem.position)
        if len(mappingItem.colorCodes) != RING_COUNT:
            raise EdgeError(
                ErrorCode.CONFIG,
                f"映射项色号数量非法（应为 {RING_COUNT} 个）: {normalizedPosition}",
            )
        for colorCode in mappingItem.colorCodes:
            if colorCode < COLOR_CODE_MIN or colorCode > COLOR_CODE_MAX:
                raise EdgeError(
                    ErrorCode.CONFIG,
                    f"映射项色号越界: {normalizedPosition} -> {colorCode}",
                )
        groupedItems[cameraIndex].append(mappingItem)

    root = ET.Element(
        RING_LAYOUT_TAG,
        {
            "version": RING_LAYOUT_VERSION,
            "referenceWidth": str(referenceWidth),
            "referenceHeight": str(referenceHeight),
        },
    )
    for cameraRange in CAMERA_RANGE_SPECS:
        root.append(
            ET.Comment(
                CAMERA_COMMENT_TEMPLATE.format(
                    layerNumber=cameraRange.layerNumber,
                    cameraIndex=cameraRange.cameraIndex,
                    startSlot=cameraRange.startSlot,
                    endSlot=cameraRange.endSlot,
                ),
            ),
        )
        cameraElement = ET.Element(
            CAMERA_ELEMENT_TAG,
            {
                "workerId": str(cameraRange.cameraIndex),
                "cameraIndex": str(cameraRange.cameraIndex),
            },
        )
        for mappingItem in sorted(
            groupedItems[cameraRange.cameraIndex],
            key=lambda item: parsePositionNumbers(item.position),
        ):
            positionElement = ET.SubElement(
                cameraElement,
                POSITION_ELEMENT_TAG,
                {
                    "id": mappingItem.position,
                    "isCalibration": UNCALIBRATED_FLAG,
                },
            )
            ET.SubElement(
                positionElement,
                ROI_ELEMENT_TAG,
                {
                    "x1": str(ROI_X1),
                    "y1": str(ROI_Y1),
                    "x2": str(referenceWidth),
                    "y2": str(referenceHeight),
                },
            )
            ringsElement = ET.SubElement(positionElement, RINGS_ELEMENT_TAG)
            for ringIndex, colorCode in enumerate(mappingItem.colorCodes, start=1):
                ET.SubElement(
                    ringsElement,
                    RING_ELEMENT_TAG,
                    {
                        "index": str(ringIndex),
                        "cx": str(SKELETON_RING_VALUE),
                        "cy": str(SKELETON_RING_VALUE),
                        "radius": str(SKELETON_RING_VALUE),
                        "color_Index": str(colorCode),
                    },
                )
        root.append(cameraElement)
    return root


## @brief 将元素树格式化为带声明、2 空格缩进与 LF 换行的文本
#  @param root 环布局根元素
#  @return 可直接写盘的 XML 文本
#  @raises EdgeError 序列化失败时抛出，code=CONFIG
def formatGeometryXml(root: ET.Element) -> str:
    try:
        ET.indent(root, space=XML_INDENT)
        return XML_DECLARATION + ET.tostring(
            root,
            encoding="unicode",
            short_empty_elements=True,
        )
    except (TypeError, ValueError) as error:
        raise EdgeError(ErrorCode.CONFIG, f"XML 序列化失败: {error}") from error


## @brief 回读生成文本，确认 XML 可被解析
#  @param xmlText 已格式化的 XML 文本
#  @return 回读得到的根元素
#  @raises EdgeError XML 解析失败时抛出，code=CONFIG
def validateSerializedXml(xmlText: str) -> ET.Element:
    try:
        return ET.fromstring(xmlText)
    except ET.ParseError as error:
        raise EdgeError(ErrorCode.CONFIG, f"生成 XML 解析失败: {error}") from error


## @brief 备份原文件、原子写盘并用生产 loader 自检，失败时回滚
#  @param root 环布局根元素
#  @param outputPath 输出 geometry.xml 路径
#  @return 无
#  @raises EdgeError 备份、写盘、自检或回滚失败时抛出，code=CONFIG
def writeSkeleton(root: ET.Element, outputPath: Path) -> None:
    xmlText = formatGeometryXml(root)
    validateSerializedXml(xmlText)
    outputPath.parent.mkdir(parents=True, exist_ok=True)
    backupPath = outputPath.with_suffix(outputPath.suffix + BACKUP_FILE_SUFFIX)
    hasBackup = outputPath.exists()
    if hasBackup:
        try:
            shutil.copy2(outputPath, backupPath)
        except OSError as error:
            raise EdgeError(
                ErrorCode.CONFIG, f"geometry.xml 备份失败: {error}",
            ) from error

    temporaryPath: Path | None = None
    rollbackError: OSError | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding=XML_ENCODING,
            newline="\n",
            dir=outputPath.parent,
            prefix=outputPath.name + ".",
            suffix=TEMPORARY_FILE_SUFFIX,
            delete=False,
        ) as temporaryFile:
            temporaryPath = Path(temporaryFile.name)
            temporaryFile.write(xmlText)
            temporaryFile.flush()
            os.fsync(temporaryFile.fileno())
        os.replace(temporaryPath, outputPath)
        temporaryPath = None
        RingGeometryLoader().load(str(outputPath))
    except Exception as error:
        if temporaryPath is not None:
            temporaryPath.unlink(missing_ok=True)
        if hasBackup:
            try:
                shutil.copy2(backupPath, outputPath)
            except OSError as restoreError:
                rollbackError = restoreError
        else:
            try:
                outputPath.unlink(missing_ok=True)
            except OSError as restoreError:
                rollbackError = restoreError
        if rollbackError is not None:
            raise EdgeError(
                ErrorCode.CONFIG, f"geometry.xml 回滚失败: {rollbackError}",
            ) from rollbackError
        if isinstance(error, EdgeError):
            raise
        raise EdgeError(
            ErrorCode.CONFIG, f"geometry.xml 写盘或自检失败: {error}",
        ) from error


## @brief 统计根元素中的相机、货位与每层货位数量
#  @param root 环布局根元素
#  @return 相机数、货位数与层号到货位数的映射
#  @raises EdgeError 货位号非法时抛出，code=CONFIG
def collectStatistics(
    root: ET.Element,
) -> tuple[int, int, dict[int, int]]:
    layerCounts: dict[int, int] = {layerNumber: 0 for layerNumber in LAYER_NUMBERS}
    cameraCount = 0
    positionCount = 0
    for childElement in root:
        if childElement.tag != CAMERA_ELEMENT_TAG:
            continue
        cameraCount += 1
        for positionElement in childElement.findall(POSITION_ELEMENT_TAG):
            layerNumber, _slotNumber = parsePositionNumbers(
                positionElement.get("id", ""),
            )
            layerCounts[layerNumber] += 1
            positionCount += 1
    return cameraCount, positionCount, layerCounts


## @brief 打印货位总数、相机总数与每层数量
#  @param root 环布局根元素
#  @return 无
#  @raises EdgeError 货位号非法时抛出，code=CONFIG
def printStatistics(root: ET.Element) -> None:
    cameraCount, positionCount, layerCounts = collectStatistics(root)
    print(f"position 总数: {positionCount}")
    print(f"camera 总数: {cameraCount}")
    for layerNumber in LAYER_NUMBERS:
        print(f"第 {layerNumber:02d} 层: {layerCounts[layerNumber]}")


## @brief 命令行入口：读取映射表、生成骨架，dry-run 时只打印统计
#  @param argv 命令行参数序列；None 表示使用 sys.argv
#  @return 进程退出码，0 表示成功
#  @raises EdgeError 配置、写盘或自检失败时抛出，code=CONFIG；由本函数捕获
def main(argv: Sequence[str] | None = None) -> int:
    arguments = parseArguments(argv)
    mappingPath = resolveRepoRelativePath(arguments.mapping)
    outputPath = resolveRepoRelativePath(arguments.output)
    try:
        mappingItems = loadMappingItems(mappingPath)
        skeletonRoot = buildSkeletonGeometry(
            mappingItems,
            arguments.reference_width,
            arguments.reference_height,
        )
        printStatistics(skeletonRoot)
        if arguments.dry_run:
            print("模式: dry-run（未写盘）")
            return 0
        writeSkeleton(skeletonRoot, outputPath)
        print(f"已生成: {outputPath}")
        return 0
    except EdgeError as error:
        print(f"错误: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
