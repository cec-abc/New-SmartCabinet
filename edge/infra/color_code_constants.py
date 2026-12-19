"""颜色码特殊值常量。"""
from __future__ import annotations

## @file edge/infra/color_code_constants.py
## @brief 颜色码特殊值；255表示期望色不判断，不属于实际颜色表
## @author 袁燕

## @brief 不判断位：只允许作为期望色出现，不写进色卡、不参与HSV匹配
WILDCARD_CODE: int = 255
## @brief 界面显示文案
WILDCARD_LABEL: str = "255任意"
