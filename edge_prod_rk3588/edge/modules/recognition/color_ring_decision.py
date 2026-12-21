"""色环码判定纯函数：五码真值表判定与协议四键条目组帧。"""
from __future__ import annotations

import math
from typing import TYPE_CHECKING, NamedTuple, cast

from edge.infra.color_code_constants import WILDCARD_CODE
from edge.modules.recognition.recognition_utils import (
    ALERT_LOW_CONFIDENCE,
    ALERT_MISPLACED,
    ALERT_MISSING,
    ALERT_NONE,
    ALERT_UNKNOWN,
    CONFIDENCE_MAX,
    CONFIDENCE_MIN,
    AckItem,
    buildAckItem,
    wireAlertType,
)

## @file edge/modules/recognition/color_ring_decision.py
## @brief 色环码判定纯函数：五码真值表判定与协议四键条目组帧
## @author 袁燕

## @brief 单个货位的五个色号读数；None 仅表示环形区域完全越界 / 无像素
## @brief 无匹配色号由采样处归一为空位色 10，再进入本函数判定
## @note Python 3.9 下 PEP604 联合不能在运行时求值，仅在类型检查期声明同一语义
if TYPE_CHECKING:
    from typing_extensions import TypeAlias

    RingRead: TypeAlias = "tuple[int | None, ...]"
else:
    RingRead = tuple
## @brief 协议告警五值引用；值本体只来自 recognition_utils，本模块不重定义
SUPPORTED_ALERT_TYPES: tuple[str, ...] = (
    ALERT_NONE, ALERT_LOW_CONFIDENCE, ALERT_UNKNOWN, ALERT_MISPLACED, ALERT_MISSING,
)
## @brief 色环码固定长度
RING_CODE_LENGTH: int = 5
## @brief 有效色号下界
COLOR_ID_MIN: int = 0
## @brief 有效色号上界：只用0~5六色编码
COLOR_ID_MAX: int = 5
## @brief 缺省空色号；非彩色由调用方先归类为 10，再进入本函数（10是协议约定的空位色）
DEFAULT_EMPTY_COLOR_ID: int = 10
## @brief 缺省判定位信度下限；与上位机单一来源一致
DEFAULT_CONFIDENCE_MIN: float = CONFIDENCE_MIN


## @brief 色环判定结果：告警类型与判定位信度
class ClassifyResult(NamedTuple):
    ## @brief 告警类型
    alertType: str
    ## @brief 判定位信度
    confidence: float


## @brief 判断色号是否落在有效色号区间
#  @param colorId 色号
#  @return 有效色号返回 True
def _isColorId(colorId: int) -> bool:
    return COLOR_ID_MIN <= colorId <= COLOR_ID_MAX


## @brief 按五码真值表判定色环码
#  @param actual 实际读出的五个色号；None 表示读不出，非彩色应由调用方归类为 emptyColorId
#  @param expected 登记的五个期望色号；本函数按 RING_CODE_LENGTH 校验长度
#  @param emptyColorId 空色号，缺省 10
#  @param confidenceMin 判定位信度下限；仅校验有限值，不把有效错码降级为低置信
#  @return 判定结果
#  @note 真值表：
#        1) 期望位为255时不参与判断；有效位至少保留一个；
#        2) 有效位实际全为 emptyColorId → ALERT_MISSING；
#        3) 有效位逐位相等 → ALERT_NONE，置信度 1.0；
#        4) 有效位均有色号且有差异 → ALERT_MISPLACED，置信度=匹配有效位数/有效位数；
#        5) 有效位含 None、长度非法或越界色号 → ALERT_LOW_CONFIDENCE。
def classifyRingCode(actual: RingRead, expected: tuple[int, ...],
                     emptyColorId: int = DEFAULT_EMPTY_COLOR_ID,
                     confidenceMin: float = DEFAULT_CONFIDENCE_MIN) -> ClassifyResult:
    if not math.isfinite(confidenceMin):
        return ClassifyResult(ALERT_LOW_CONFIDENCE, CONFIDENCE_MIN)
    if len(actual) != RING_CODE_LENGTH or len(expected) != RING_CODE_LENGTH:
        return ClassifyResult(ALERT_LOW_CONFIDENCE, CONFIDENCE_MIN)
    actualCodes = cast(tuple[int, ...], actual)
    expectedCodes = tuple(expected)
    effectiveIndexes = [
        index for index, expectedCode in enumerate(expectedCodes)
        if expectedCode != WILDCARD_CODE
    ]
    if not effectiveIndexes:
        return ClassifyResult(ALERT_LOW_CONFIDENCE, CONFIDENCE_MIN)
    effectiveActual = [actualCodes[index] for index in effectiveIndexes]
    if all(colorId == emptyColorId for colorId in effectiveActual):
        return ClassifyResult(ALERT_MISSING, CONFIDENCE_MIN)
    if any(colorId is None for colorId in effectiveActual):
        return ClassifyResult(ALERT_LOW_CONFIDENCE, CONFIDENCE_MIN)
    if any(not _isColorId(int(colorId)) for colorId in effectiveActual):
        return ClassifyResult(ALERT_LOW_CONFIDENCE, CONFIDENCE_MIN)
    effectiveExpected = [expectedCodes[index] for index in effectiveIndexes]
    if any(not _isColorId(int(colorId)) for colorId in effectiveExpected):
        return ClassifyResult(ALERT_LOW_CONFIDENCE, CONFIDENCE_MIN)
    matchCount = sum(
        1 for actualCode, expectedCode in zip(effectiveActual, effectiveExpected)
        if actualCode == expectedCode
    )
    confidence = matchCount / len(effectiveIndexes)
    if not math.isfinite(confidence):
        return ClassifyResult(ALERT_LOW_CONFIDENCE, CONFIDENCE_MIN)
    if matchCount == len(effectiveIndexes):
        return ClassifyResult(ALERT_NONE, CONFIDENCE_MAX)
    return ClassifyResult(ALERT_MISPLACED, confidence)


## @brief 按判定结果产出协议四键条目
#  @param position 货位号
#  @param toolId 工具编号
#  @param result 色环判定结果
#  @return 恰好四个键的协议条目
def buildRingAckItem(position: str, toolId: str, result: ClassifyResult) -> AckItem:
    return buildAckItem(position, toolId, result.confidence, wireAlertType(result.alertType))
