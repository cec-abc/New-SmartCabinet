"""色环识别改造 e2 单元测试：五码判定真值表与协议四键条目组帧。"""
## @file edge/tests/unit/test_stage_e_ring_decision.py
## @brief e2 判定真值表纯函数：全 10→missing、码全等→none、有差异→misplaced；
##  含 None / 长度非 5→low_confidence
## @author 袁燕
from __future__ import annotations

import math

from edge.modules.recognition.color_ring_decision import (
    ClassifyResult,
    buildRingAckItem,
    classifyRingCode,
)
from edge.modules.recognition.recognition_utils import (
    ALERT_LOW_CONFIDENCE,
    ALERT_MISPLACED,
    ALERT_MISSING,
    ALERT_NONE,
    CONFIDENCE_MAX,
    CONFIDENCE_MIN,
)

## @brief 真值表通用期望编码
EXPECTED: tuple[int, ...] = (1, 2, 3, 4, 5)


# 对应验收项 e2-1：五环全为内部空位色 10 → missing 且置信度为下限 0.0
def testAllEmptyReturnsMissingWithZeroConfidence() -> None:
    result = classifyRingCode((10, 10, 10, 10, 10), EXPECTED)
    assert result.alertType == ALERT_MISSING
    assert result.confidence == CONFIDENCE_MIN
    assert result == ClassifyResult(ALERT_MISSING, 0.0)


# 对应验收项 e2-1：五码逐位等于期望 → none 且置信度为上限 1.0
def testExactMatchReturnsNoneWithFullConfidence() -> None:
    result = classifyRingCode(EXPECTED, EXPECTED)
    assert result.alertType == ALERT_NONE
    assert result.confidence == CONFIDENCE_MAX
    assert result == ClassifyResult(ALERT_NONE, 1.0)


# 对应验收项 e2-1：有效码逐位有差异 → misplaced 且置信度等于匹配位数 / 5（6色口径用0~5替换旧码6~9）
def testValidMismatchReturnsMisplacedWithMatchRatio() -> None:
    cases: tuple[tuple[tuple[int, ...], float], ...] = (
        ((0, 2, 3, 4, 5), 0.8),
        ((0, 1, 3, 4, 5), 0.6),
        ((0, 1, 2, 4, 5), 0.4),
        ((0, 1, 2, 3, 5), 0.2),
        ((0, 1, 2, 3, 4), 0.0),
    )
    for actual, expectedConfidence in cases:
        result = classifyRingCode(actual, EXPECTED)
        assert result.alertType == ALERT_MISPLACED
        assert result.confidence == expectedConfidence


# 对应验收项 e2-1：实际读数含 None → low_confidence 且置信度归零
def testNoneInActualReturnsLowConfidence() -> None:
    result = classifyRingCode((1, None, 3, 4, 5), EXPECTED)
    assert result.alertType == ALERT_LOW_CONFIDENCE
    assert result.confidence == CONFIDENCE_MIN


# 对应验收项 e2-1：实际或期望长度非 5 → low_confidence 且置信度归零
def testWrongLengthReturnsLowConfidence() -> None:
    cases: tuple[tuple[tuple[int, ...], tuple[int, ...]], ...] = (
        ((1, 2, 3, 4), EXPECTED),
        ((1, 2, 3, 4, 5, 6), EXPECTED),
        (EXPECTED, (1, 2, 3, 4)),
    )
    for actual, expected in cases:
        result = classifyRingCode(actual, expected)
        assert result.alertType == ALERT_LOW_CONFIDENCE
        assert result.confidence == CONFIDENCE_MIN


# 对应验收项 e2-1：越界色号（11 / -1）属边界色 → low_confidence，不伪判 missing
def testOutOfRangeCodeReturnsLowConfidence() -> None:
    for boundaryCode in (11, -1):
        result = classifyRingCode((1, 2, 3, 4, boundaryCode), EXPECTED)
        assert result.alertType == ALERT_LOW_CONFIDENCE
        assert result.confidence == CONFIDENCE_MIN


# 对应验收项 e2-1：有效错码即使匹配率低于门槛也归 misplaced，保留匹配率
def testBelowThresholdValidMismatchStillMisplaced() -> None:
    result = classifyRingCode(
        (0, 2, 3, 4, 5), EXPECTED, confidenceMin=0.9,
    )
    assert result.alertType == ALERT_MISPLACED
    assert result.confidence == 0.8


# 对应验收项 e2-1 / D-19：置信度门槛非有限（nan / inf）→ low_confidence 归零
def testNonFiniteThresholdReturnsLowConfidence() -> None:
    for badThreshold in (float("nan"), float("inf")):
        result = classifyRingCode(EXPECTED, EXPECTED, confidenceMin=badThreshold)
        assert result.alertType == ALERT_LOW_CONFIDENCE
        assert result.confidence == CONFIDENCE_MIN
        assert math.isfinite(result.confidence) is True


# 对应验收项 e2-1：自定义空色号 99 的五码同样落 missing
def testCustomEmptyColorIdReturnsMissing() -> None:
    result = classifyRingCode((99, 99, 99, 99, 99), EXPECTED, emptyColorId=99)
    assert result.alertType == ALERT_MISSING
    assert result.confidence == CONFIDENCE_MIN


# 对应验收项 e2-1：buildRingAckItem 恰好四键，键名为英文 snake_case 且取值具体
def testBuildRingAckItemHasExactlyFourSnakeCaseKeys() -> None:
    item = buildRingAckItem(
        "01-01", "C01-T0007", ClassifyResult(ALERT_MISPLACED, 0.8),
    )
    assert len(item) == 4
    assert set(item.keys()) == {"position", "tool_id", "confidence", "alert_type"}
    assert item == {
        "position": "01-01",
        "tool_id": "C01-T0007",
        "confidence": 0.8,
        "alert_type": "misplaced",
    }


# 对应验收项 e2-1：组帧对越界 / 非有限置信度钳制到 0~1 并统一为 float
def testBuildRingAckItemClampsConfidence() -> None:
    cases: tuple[tuple[float, float], ...] = (
        (2.0, 1.0), (-1.0, 0.0), (float("inf"), 0.0), (1, 1.0),
    )
    for rawConfidence, expectedConfidence in cases:
        item = buildRingAckItem(
            "01-05", "C01-T0011", ClassifyResult(ALERT_NONE, rawConfidence),
        )
        assert item["confidence"] == expectedConfidence
        assert isinstance(item["confidence"], float)
        assert item["position"] == "01-05"
        assert item["alert_type"] == "none"
