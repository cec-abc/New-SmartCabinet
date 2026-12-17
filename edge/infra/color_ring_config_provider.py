"""色环识别统一配置 Provider：标定软件与生产代码共用同一套参数来源。"""
from __future__ import annotations

from dataclasses import dataclass

from edge.exceptions import EdgeError, ErrorCode
from edge.interfaces.i_config import IConfig

## @file edge/infra/color_ring_config_provider.py
## @brief 色环识别配置契约与读取；所有阈值集中在此，避免标定与生产各写一套常量
## @author 袁燕

SECTION_RECOGNITION: str = "recognition"
KEY_CONFIG_DIR: str = "color_ring_config_dir"
KEY_CONFIDENCE: str = "color_ring_confidence"
KEY_CORE_RATIO: str = "color_ring_core_ratio"
KEY_MIN_SHARPNESS: str = "color_ring_min_sharpness"
KEY_SAMPLE_RADIUS: str = "color_ring_sample_radius"
KEY_FALLBACK_RADIUS: str = "color_ring_fallback_radius"
KEY_VALID_RATIO: str = "color_ring_valid_ratio"
KEY_MATCH_POLICY: str = "color_ring_match_policy"
KEY_CONFIRM_FRAMES: str = "color_ring_confirm_frames"
KEY_CACHE_FRAMES: str = "color_ring_cache_frames"

DEFAULT_CONFIG_DIR: str = "./config"
DEFAULT_CONFIDENCE: float = 0.6
DEFAULT_CORE_RATIO: float = 0.6
DEFAULT_MIN_SHARPNESS: float = 0.0
DEFAULT_SAMPLE_RADIUS: int = 3
DEFAULT_FALLBACK_RADIUS: int = 4
DEFAULT_VALID_RATIO: float = 0.6
DEFAULT_MATCH_POLICY: str = "display_stable"
## 生产默认不做跨帧确认：单帧请求场景跨帧缓存会引入延迟与串帧风险
DEFAULT_CONFIRM_FRAMES: int = 1
DEFAULT_CACHE_FRAMES: int = 0
VALID_MATCH_POLICIES: tuple[str, ...] = ("display_stable", "palette_strict")


## @brief 色环识别统一运行参数
@dataclass(frozen=True)
class ColorRingRuntimeConfig:
    configDir: str = DEFAULT_CONFIG_DIR
    confidenceMin: float = DEFAULT_CONFIDENCE
    coreRatio: float = DEFAULT_CORE_RATIO
    minSharpness: float = DEFAULT_MIN_SHARPNESS
    sampleRadius: int = DEFAULT_SAMPLE_RADIUS
    fallbackRadius: int = DEFAULT_FALLBACK_RADIUS
    validRatioMin: float = DEFAULT_VALID_RATIO
    matchPolicy: str = DEFAULT_MATCH_POLICY
    confirmFrames: int = DEFAULT_CONFIRM_FRAMES
    cacheFrames: int = DEFAULT_CACHE_FRAMES


def _readFloat(config: IConfig, key: str, default: float) -> float:
    raw = config.get(SECTION_RECOGNITION, key, default=default)
    try:
        value = float(raw)
    except (TypeError, ValueError) as error:
        raise EdgeError(ErrorCode.CONFIG, f"{key} 必须是数字") from error
    if value != value or value in (float("inf"), float("-inf")):
        raise EdgeError(ErrorCode.CONFIG, f"{key} 必须是有限数字")
    return value


def _readInt(config: IConfig, key: str, default: int, low: int, high: int) -> int:
    raw = config.get(SECTION_RECOGNITION, key, default=default)
    try:
        value = float(raw)
    except (TypeError, ValueError) as error:
        raise EdgeError(ErrorCode.CONFIG, f"{key} 必须是整数") from error
    if not value.is_integer() or value < low or value > high:
        raise EdgeError(ErrorCode.CONFIG, f"{key} 必须是 {low}~{high} 的整数")
    return int(value)


## @brief 从配置门面读取色环统一参数
#  @param config 配置读取门面（注入）
#  @return 冻结的运行参数
#  @raises EdgeError 参数非法时抛出
def loadColorRingRuntimeConfig(config: IConfig) -> ColorRingRuntimeConfig:
    confidence = _readFloat(config, KEY_CONFIDENCE, DEFAULT_CONFIDENCE)
    coreRatio = _readFloat(config, KEY_CORE_RATIO, DEFAULT_CORE_RATIO)
    minSharpness = _readFloat(config, KEY_MIN_SHARPNESS, DEFAULT_MIN_SHARPNESS)
    validRatio = _readFloat(config, KEY_VALID_RATIO, DEFAULT_VALID_RATIO)
    if not 0 < confidence <= 1:
        raise EdgeError(ErrorCode.CONFIG, "color_ring_confidence 必须在 (0,1]")
    if not 0 < coreRatio <= 1:
        raise EdgeError(ErrorCode.CONFIG, "color_ring_core_ratio 必须在 (0,1]")
    if minSharpness < 0:
        raise EdgeError(ErrorCode.CONFIG, "color_ring_min_sharpness 不能为负")
    if not 0 <= validRatio <= 1:
        raise EdgeError(ErrorCode.CONFIG, "color_ring_valid_ratio 必须在 [0,1]")
    sampleRadius = _readInt(config, KEY_SAMPLE_RADIUS, DEFAULT_SAMPLE_RADIUS, 1, 20)
    fallbackRadius = _readInt(config, KEY_FALLBACK_RADIUS, DEFAULT_FALLBACK_RADIUS, 1, 30)
    if fallbackRadius < sampleRadius:
        raise EdgeError(ErrorCode.CONFIG, "兜底半径不能小于基准半径")
    confirmFrames = _readInt(config, KEY_CONFIRM_FRAMES, DEFAULT_CONFIRM_FRAMES, 1, 9)
    cacheFrames = _readInt(config, KEY_CACHE_FRAMES, DEFAULT_CACHE_FRAMES, 0, 30)
    if cacheFrames and cacheFrames < confirmFrames:
        raise EdgeError(ErrorCode.CONFIG, "缓存帧数不能小于连续确认帧数")
    policy = str(config.get(SECTION_RECOGNITION, KEY_MATCH_POLICY, default=DEFAULT_MATCH_POLICY))
    if policy not in VALID_MATCH_POLICIES:
        raise EdgeError(ErrorCode.CONFIG, f"color_ring_match_policy 非法: {policy}")
    configDir = str(config.get(SECTION_RECOGNITION, KEY_CONFIG_DIR, default=DEFAULT_CONFIG_DIR))
    return ColorRingRuntimeConfig(
        configDir=configDir, confidenceMin=confidence, coreRatio=coreRatio,
        minSharpness=minSharpness, sampleRadius=sampleRadius,
        fallbackRadius=fallbackRadius, validRatioMin=validRatio,
        matchPolicy=policy, confirmFrames=confirmFrames, cacheFrames=cacheFrames,
    )
