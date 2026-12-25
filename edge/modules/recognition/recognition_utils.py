"""识别模块纯函数：内部检测字段约定与协议四键条目组帧。"""
from __future__ import annotations

import math

from edge.interfaces.i_sinks import AckFrame

## @file edge/modules/recognition/recognition_utils.py
## @brief 识别模块纯函数：内部检测字段约定与协议四键条目组帧
## @author 袁燕

## @brief 识别结果里的区域编号字段名；色环引擎内部检测项仍保留该字段
DETECTION_ROI_FIELD: str = "roiId"
## @brief 识别结果里的类别名字段名
DETECTION_CLASS_FIELD: str = "className"
## @brief 识别结果里的置信度字段名
DETECTION_CONFIDENCE_FIELD: str = "confidence"
## @brief 识别结果里的检测框字段名；值为 [x1, y1, x2, y2] 像素坐标
DETECTION_BOX_FIELD: str = "box"
## @brief 应答帧类型标识
ACK_TYPE: str = "recognize_ack"
## @brief 协议帧的请求标识键名
REQUEST_ID_FIELD: str = "request_id"
## @brief 协议帧的清单键名
ITEMS_FIELD: str = "items"
## @brief 协议条目的货位号键名
POSITION_FIELD: str = "position"
## @brief 协议条目的工具编号键名，只放与当前货位mapping匹配的工具号；空串表示未匹配
TOOL_ID_FIELD: str = "tool_id"
## @brief 协议条目的识别工具编号键名；放错时若反查到mapping工具，
#        填该工具号供上位机识别错放成什么
DETECTED_TOOL_ID_FIELD: str = "detected_tool_id"
## @brief 协议条目的置信度键名
CONFIDENCE_FIELD: str = "confidence"
## @brief 协议条目的告警类型键名
ALERT_TYPE_FIELD: str = "alert_type"
## @brief 告警类型：一切正常
ALERT_NONE: str = "none"
## @brief 告警类型：命中但置信度不足
ALERT_LOW_CONFIDENCE: str = "low_confidence"
## @brief 告警类型：没有识别到目标
ALERT_UNKNOWN: str = "unknown"
## @brief 告警类型：放错货位
ALERT_MISPLACED: str = "misplaced"
## @brief 告警类型：登记工具缺失
ALERT_MISSING: str = "missing"
## @brief 内部诊断告警类型全集；仍保留五值供识别层与测试使用
ALERT_TYPE_VALUES: frozenset[str] = frozenset({
    ALERT_NONE, ALERT_LOW_CONFIDENCE, ALERT_UNKNOWN, ALERT_MISPLACED, ALERT_MISSING,
})
## @brief TCP对外告警类型三值全集；低置信与未知统一并入misplaced
WIRE_ALERT_TYPE_VALUES: frozenset[str] = frozenset({
    ALERT_NONE, ALERT_MISPLACED, ALERT_MISSING,
})
## @brief 置信度下限，与上位机判据一致
CONFIDENCE_MIN: float = 0.0
## @brief 置信度上限，与上位机判据一致
CONFIDENCE_MAX: float = 1.0
## @brief 协议条目
AckItem = dict[str, object]


## @brief 把内部告警类型归一为TCP对外三值
#  @param alertType 内部告警类型
#  @return none / misplaced / missing
def wireAlertType(alertType: str) -> str:
    if alertType in (ALERT_LOW_CONFIDENCE, ALERT_UNKNOWN):
        return ALERT_MISPLACED
    if alertType in WIRE_ALERT_TYPE_VALUES:
        return alertType
    return ALERT_MISPLACED


## @brief 按协议拼出识别条目（五个键）
#  @param position 货位号
#  @param toolId 与当前货位mapping匹配的工具编号，空串表示未匹配
#  @param confidence 置信度，取值0到1
#  @param alertType 告警类型
#  @param detectedToolId 放错时色码反查到的工具编号，空串表示未反查到或放对
#  @return 协议条目，五个键
def buildAckItem(position: str, toolId: str, confidence: float,
                 alertType: str, detectedToolId: str = "") -> AckItem:
    value = float(confidence) if math.isfinite(confidence) else 0.0
    bounded = min(max(value, CONFIDENCE_MIN), CONFIDENCE_MAX)
    return {
        POSITION_FIELD: position,
        TOOL_ID_FIELD: toolId,
        CONFIDENCE_FIELD: bounded,
        ALERT_TYPE_FIELD: alertType,
        DETECTED_TOOL_ID_FIELD: detectedToolId,
    }


## @brief 组装识别应答帧；顶层只有帧类型、请求标识与清单三个键
#  @param requestId 上位机请求标识
#  @param items 协议条目列表
#  @return 应答帧
def buildAck(requestId: str, items: list[AckItem]) -> AckFrame:
    return {"type": ACK_TYPE, REQUEST_ID_FIELD: requestId, ITEMS_FIELD: items}
