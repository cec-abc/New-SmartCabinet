"""兼容导入：ROI色带识别核心已迁到生产识别目录。"""
from edge.modules.recognition.color_band_roi import (  # noqa: F401
    COLOR_NAMES,
    DEFAULT_GRAY_SAT_RATIO,
    DEFAULT_MIN_RUN_LEN,
    DEFAULT_SCAN_STEP,
    DEFAULT_SCAN_WINDOW,
    ColorBandCandidate,
    ColorBandRoiConfig,
    ColorBandRoiResult,
    ColorBandRun,
    ColorBandWindow,
    _filterNoisySamples,
    analyzeColorBandRoi,
    classifyHue,
    formatRoiBandResult,
)

__all__ = [
    'COLOR_NAMES',
    'DEFAULT_GRAY_SAT_RATIO',
    'DEFAULT_MIN_RUN_LEN',
    'DEFAULT_SCAN_STEP',
    'DEFAULT_SCAN_WINDOW',
    'ColorBandCandidate',
    'ColorBandRoiConfig',
    'ColorBandRoiResult',
    'ColorBandRun',
    'ColorBandWindow',
    'analyzeColorBandRoi',
    'classifyHue',
    'formatRoiBandResult',
]
