# e3 阶段测试报告

## ① 验收项 → 用例对照表

| 验收项编号 | 验收项 | 对应用例名 | 覆盖结论 |
| --- | --- | --- | --- |
| e3-颜色表 | 新 color_palette.xml 可被 ColorPaletteLoader 加载且10色名正确 | `testNewPaletteLoadsTenColorNames` | 通过 |
| e3-颜色表 | 色表任意两色 HSV 区间不重叠（用 color_palette_loader 的 ColorSpec） | `testNewPaletteColorRangesDoNotOverlap` | 通过 |
| e3-颜色表 | 新区间中点采样命中自身色号（区间可正确查询） | `testNewPaletteColorOfHitsEveryColorCenter` | 通过 |
| e3-颜色表 | COLOR_NAMES / COLOR_PRINT_RGB 改为新10色并与色表一致 | `testCalibrationColorConstantsMatchPalette` | 通过 |
| e3-ring色号 | RingGeometryLoader 读 geometry.xml 得到 colorIndex 正确 | `testGeometryColorIndexReadFromProductionXml` | 通过 |
| e3-ring色号 | 篡改 color_Index=10 或负数抛 EdgeError | `testGeometryRejectsReservedColorIndexTen`、`testGeometryRejectsNegativeColorIndex` | 通过 |
| e3-ring色号 | buildGeometryXml 把 colorCode 写成 color_Index | `testBuildGeometryXmlWritesColorIndex` | 通过 |
| e3-采样校验 | validateRows 对采样落区间内/外两种情况分别通过/抛错 | `testValidateRowsAcceptsSampleInsideRange`、`testValidateRowsRejectsSampleOutsideHueRange`、`testValidateRowsRejectsSampleOutsideSaturationRange`、`testValidateRowsRejectsSampleOutsideValueRange`、`testValidateRowsRejectsSampleForUncalibratedColor` | 通过 |

> 验收项编号与措辞沿用本次三项改动要求（e3-颜色表 / e3-ring色号 / e3-采样校验）；测试函数上方逐条标注对应编号。

## ② 使用了哪些 Fake、各自模拟什么边界

| Fake 名称 | 对应接口 | 模拟的边界 / 异常 | 为何本阶段需要 |
| --- | --- | --- | --- |
| 无 | 无 | 本阶段改动集中在配置装载（`ColorPaletteLoader` / `RingGeometryLoader`）与纯函数校验（`validateRows` / `buildGeometryXml`），输入用真实生产 XML、`tmp_path` 篡改 XML 与纯 `dataclass` 构造即可覆盖；未新增 `edge/interfaces/` 契约，故无需新增或复用 Fake。 | 无 |

## ③ 用例表

| 用例名 | 输入 | 预期 | 实际 | 结论 |
| --- | --- | --- | --- | --- |
| `testNewPaletteLoadsTenColorNames` | 生产 `edge/config/color_palette.xml` | 加载出 0~9 十色名与 `reservedId=10` | `PASSED`，十色名 tuple 与 `NEW_COLOR_NAMES` 逐项相等 | 通过 |
| `testCalibrationColorConstantsMatchPalette` | 生产色表 + `calibration_app` 常量 | `COLOR_NAMES` / `COLOR_PRINT_RGB` 与色表逐项一致 | `PASSED` | 通过 |
| `testNewPaletteColorOfHitsEveryColorCenter` | 每色 HSV 区间中点 | `colorOf` 命中自身 id | `PASSED`，10 色全部命中 | 通过 |
| `testNewPaletteColorRangesDoNotOverlap` | 色表 10 个 `ColorSpec`，两两组合 45 对 | 重叠对列表为空 | `PASSED`，`overlaps == []` | 通过 |
| `testGeometryColorIndexReadFromProductionXml` | 生产 `edge/config/geometry.xml` | 5 货位 × 5 环 `colorIndex` 等于预期 5 组、全在 0~9 | `PASSED` | 通过 |
| `testGeometryRejectsReservedColorIndexTen` | `tmp_path` 篡改首个 `color_Index="10"` | 抛 `EdgeError(CONFIG)` | `PASSED`，`code == ErrorCode.CONFIG` | 通过 |
| `testGeometryRejectsNegativeColorIndex` | `tmp_path` 篡改首个 `color_Index="-1"` | 抛 `EdgeError(CONFIG)` | `PASSED`，`code == ErrorCode.CONFIG` | 通过 |
| `testBuildGeometryXmlWritesColorIndex` | `_orangeRow()`（5 环 colorCode 全 0） | 导出 ring 带 `color_Index="0"` | `PASSED`，属性列表 `["0"]*5` | 通过 |
| `testValidateRowsAcceptsSampleInsideRange` | 橙区间内采样 `(10,200,200)` | 校验返回 None | `PASSED`，`result is None` | 通过 |
| `testValidateRowsRejectsSampleOutsideHueRange` | 色相改成 `100`（橙区间外） | 抛 `EdgeError(CONFIG)` | `PASSED`，`code == ErrorCode.CONFIG` | 通过 |
| `testValidateRowsRejectsSampleOutsideSaturationRange` | 饱和度改成 `50`（橙区间外） | 抛 `EdgeError(CONFIG)` | `PASSED` | 通过 |
| `testValidateRowsRejectsSampleOutsideValueRange` | 明度改成 `600`（橙区间外） | 抛 `EdgeError(CONFIG)` | `PASSED` | 通过 |
| `testValidateRowsRejectsSampleForUncalibratedColor` | 采样色号改成未标定的 `3` | 抛 `EdgeError(CONFIG)` | `PASSED` | 通过 |
| `testPaletteLoaderLoadsTenColorsAndReserved`（存量修复） | 生产色表 | 采样点改为新橙 `(10,255,255)=0`、新白 `(90,10,200)=9` | 基线 `FAIL(assert None==0)` → `PASSED` | 通过 |
| `testThreeLoadersAcceptTempXmlTables`（存量修复） | 临时三表 | 几何 fixture 补 `color_Index` 后正常装载 | 基线 `FAIL(CONFIG: 缺少 color_Index)` → `PASSED` | 通过 |
| `testLoadModelAcceptsThreeTempXmlTables`（存量修复） | 临时三表 | 采样点改新橙区间 | 基线 `FAIL(assert None==0)` → `PASSED` | 通过 |
| `testRecognizeFrameByWorkerWithRealLoadedGeometry`（存量修复） | 合成橙色 JPEG | 四键条目 `alert_type=none`、`confidence=1.0` | 基线 `FAIL(missing/0.0)` → `PASSED` | 通过 |
| `testRecognizeFrameByWorkerEmitsFourKeyItemsForAllPositions`（存量修复） | 合成橙色 JPEG | 五货位四键条目齐全 | 基线 `FAIL(missing/0.0)` → `PASSED` | 通过 |
| `testInferReturnsDetectionItemsWithRingCodes`（存量修复） | 合成橙色 JPEG | `ringCodes == (0,0,0,0,0)` | 基线 `FAIL((10,)*5)` → `PASSED` | 通过 |

> 存量 6 项失败的根因是旧测试数据写死旧色表采样点（`colorOf(0,255,255)==0`）、纯红合成帧、几何 fixture 缺 `color_Index`，均为本次需求明确变更的配置契约；仅修改测试输入/fixture 使其反映新契约，未改被测实现、未改验收项、未删用例、未加跳过标记。实现侧新行为（未知色归 10 号、color_Index 必填）经验证符合改动要求，未发现实现缺陷。

## ④ 可复现的完整运行命令与运行环境

- 命令：
  - 工作目录 `d:\CFDZ\BYJSJ\New-SmartCabinet`
  - 全量：`python -m pytest edge/tests -q --tb=no`
  - 本阶段逐例：`python -m pytest edge/tests/unit/test_stage_e3_color_changes.py -v --tb=no`
  - 静态检查：`python -m ruff check edge/tests/unit/test_stage_e3_color_changes.py edge/tests/unit/test_stage_e_ring_config.py edge/tests/unit/test_stage_e_ring_engine.py`
- 环境：OS `win32` / Microsoft Windows 10.0.26300.10075；Python 3.9.7；解释器 `D:\Anaconda3\python.exe`（Anaconda，非独立 venv）；pytest 6.2.4；numpy 2.0.2；opencv-python（cv2）4.13.0；py 1.10.0；pluggy 0.13.1；rootdir `d:\CFDZ\BYJSJ\New-SmartCabinet\edge`，配置文件 `edge/pyproject.toml`。
- 前置条件：`edge/config/{color_palette,geometry,mapping}.xml` 为本次落地的新10色与带 `color_Index` 的生产版本；篡改类用例使用 pytest `tmp_path` 临时目录，不改生产配置；标定校验用例仅构造 `CalibrationRow` / `RingPoint` / `ColorEntry` 纯对象，不实例化 tkinter 窗口；无端口、设备或网络占用。pytest 6.2.4 对 `pyproject.toml` 的 `pythonpath` 项产生 `PytestConfigWarning: Unknown config option: pythonpath`（该选项需 pytest 7+），不影响收集与结论。

## ⑤ 汇总

| 通过 | 失败 | 跳过 | 总耗时 | 覆盖率 |
| --- | --- | --- | --- | --- |
| 375 | 0 | 23 | 41.47s | 本阶段三项验收点（e3-颜色表 / e3-ring色号 / e3-采样校验）全部覆盖并逐条通过；新增 13 用例、修复 6 项存量失效用例；全量 23 skipped 为既有依赖 GUI/设备的用例，非本阶段新增 |

## ⑥ 本阶段未覆盖项及原因

| 未覆盖的验收项 / 分支 | 原因 | 归属阶段 | 补测计划 |
| --- | --- | --- | --- |
| calibration_app 的 4K 自适应 Canvas 布局 | 需实例化 tkinter 窗口与画布渲染，用户明确要求本阶段不实例化窗口；当前实现未暴露可独立调用的布局计算纯函数 | e3（GUI 部分） | 在有显示环境或 headless Tk 下做窗口级尺寸验证；若实现抽出尺寸计算纯函数则补单测 |
| 标定程序 GUI 交互（点选采样、导出按钮、实时预览） | 需窗口与鼠标事件驱动，非纯函数可测 | e3（GUI 部分） | 人工界面验收，或引入 GUI 自动化后补测 |
| `suggestedHsv` 恰等于区间端点（`hMin`/`hMax` 等）的等价类 | 本阶段已覆盖区间内中点、H/S/V 三通道越界与未标定色号，端点等值未逐一枚举 | e3-采样校验 | 后续若出现边界缺陷，补参数化端点用例 |

---

# 附：标定软件两项新功能增量补测报告（e3-色块显示 / e3-自动适配）

> 本次针对 `calibration_app.py` 新落地的 `hsvInEntry`、`_loadPresetPalette`、`_autoFitRingColors`、`_swatchBackground`
> 补测，新增文件 `edge/tests/unit/test_stage_e3_color_swatch_fit.py`（9 例）。上方原报告（375 passed）为历史结论，不改写。

## ① 验收项 → 用例对照表

| 验收项编号 | 验收项 | 对应用例名 | 覆盖结论 |
| --- | --- | --- | --- |
| e3-自动适配 | `hsvInEntry` 闭区间判定；reserved / 未标定返回 `False` | `testHsvInEntryAcceptsClosedRangeAndRejectsReserved`、`testHsvInEntryRejectsUnconfiguredAndOutOfRange` | 通过 |
| e3-色块显示 | `_swatchBackground` 返回 `#RRGGBB`，0=橙`#ffa500`、9=白`#ffffff` | `testSwatchBackgroundReturnsExpectedHexColors` | 通过 |
| e3-色块显示 | `_loadPresetPalette` 从 `color_palette.xml` 装载 0~9 且 `isConfigured=True` | `testLoadPresetPaletteConfiguresZeroToNine`、`testLoadPresetPaletteKeepsUnconfiguredWhenFileMissing` | 通过 |
| e3-自动适配 | `_autoFitRingColors` 按 5 环 `suggestedHsv` 查色表识别色号写入 `colorCode` | `testAutoFitRingColorsWritesMatchedCodes`、`testAutoFitRingColorsReportsMissedSamples`、`testAutoFitRingColorsRequiresFiveRings`、`testPresetPaletteEveryColorCenterIsFindable` | 通过 |

> 验收项编号按本次要求仅用 `e3-色块显示` / `e3-自动适配` 两档；每个测试函数上方逐条标注。

## ② 使用了哪些 Fake、各自模拟什么边界

| Fake 名称 | 对应接口 | 模拟的边界 / 异常 | 为何本阶段需要 |
| --- | --- | --- | --- |
| 无（测试内注入桩） | 无（未新增 `edge/interfaces/` 契约） | `object.__new__(CalibrationApp)` 绕过 `__init__` 真实建窗；注入 `_setStatus` / `_syncRingColorCombos` / `_drawOverlay` 记录调用次数，替代 Canvas/按钮副作用；`monkeypatch` 令 `COLOR_PALETTE_PATH` 指向不存在文件模拟 `OSError` | Tk 为 GUI 窗口，headless 下不 `mainloop`；这三个方法只作状态文本与重绘副作用，注入桩即可精确断言色号与调用次数，无需真实窗口 |

## ③ 用例表

| 用例名 | 输入 | 预期 | 实际 | 结论 |
| --- | --- | --- | --- | --- |
| `testHsvInEntryAcceptsClosedRangeAndRejectsReserved` | 橙色闭区间 3 点 + reserved(10) | 3 点 `True`，reserved `False` | `PASSED`，`isReserved is True` 且命中 `False` | 通过 |
| `testHsvInEntryRejectsUnconfiguredAndOutOfRange` | 未标定黄 + 绿 H49/H57/S49/V256 越界 | 全 `False` | `PASSED` | 通过 |
| `testSwatchBackgroundReturnsExpectedHexColors` | code 0/9/10 及 0~10 全量 | `0=#ffa500`、`9=#ffffff`、`10=#ffffff`，余按 `COLOR_PRINT_RGB` | `PASSED`，三者字面量精确相等 | 通过 |
| `testLoadPresetPaletteConfiguresZeroToNine` | 生产 `color_palette.xml` | 0~9 `isConfigured=True` 且区间逐项相等，10 号 `False` | `PASSED`，10 组 `(hMin,hMax,sMin,sMax,vMin,vMax)` 全等 | 通过 |
| `testLoadPresetPaletteKeepsUnconfiguredWhenFileMissing` | `monkeypatch` 指向不存在文件 | 吞掉 `OSError`，11 条仍 `isConfigured=False` | `PASSED` | 通过 |
| `testAutoFitRingColorsWritesMatchedCodes` | 5 环采样 橙/黄/绿/青/白 | `colorCode=[0,1,2,3,9]`，刷新各 1 次 | `PASSED`，状态含 `[0, 1, 2, 3, 9]` | 通过 |
| `testAutoFitRingColorsReportsMissedSamples` | 含 `None` 与 `(179,255,255)` | `colorCode=[0,10,2,3,10]`，状态含"环 [2, 5]" | `PASSED` | 通过 |
| `testAutoFitRingColorsRequiresFiveRings` | 仅 2 环 | 提示"请先点满 5 个圆心"，不写色号、不刷新 | `PASSED`，`_syncCalls == []` | 通过 |
| `testPresetPaletteEveryColorCenterIsFindable` | 生产十色区间中点 | 每色唯一命中自身 | `PASSED`，`detected == [(i,[i]) for i in 0..9]` | 通过 |

> 本次未发现实现缺陷；所有用例断言具体值 / 布尔 / 调用次数，无空洞断言。

## ④ 可复现的完整运行命令与运行环境

- 命令（工作目录 `d:\CFDZ\BYJSJ\New-SmartCabinet`）：
  - 新增文件：`python -m pytest edge/tests/unit/test_stage_e3_color_swatch_fit.py -v --tb=short`
  - 全量：`python -m pytest edge/tests -q --tb=no`
  - ruff：`python -m ruff check edge/tests/unit/test_stage_e3_color_swatch_fit.py`
- 环境：OS `win32`；Python 3.9.7；解释器 `D:\Anaconda3\python.exe`（Anaconda，非独立 venv）；pytest 6.2.4、py 1.10.0、pluggy 0.13.1、anyio 4.12.1；numpy 2.0.2、opencv-python(cv2) 4.13.0；ruff 0.17.5；rootdir `d:\CFDZ\BYJSJ\New-SmartCabinet\edge`，配置 `edge/pyproject.toml`。
- 前置条件：`edge/config/color_palette.xml` 为本次十色生产版本；Tk 8.6 可实例化但本测试用 `object.__new__` 不建窗；缺文件分支用 pytest `tmp_path` 临时目录；无端口 / 设备 / 网络占用。pytest 6.2.4 对 `pyproject.toml` 的 `pythonpath` 项产生 `PytestConfigWarning: Unknown config option: pythonpath`（需 pytest 7+），不影响收集与结论。

## ⑤ 汇总

| 通过 | 失败 | 跳过 | 总耗时 | 覆盖率 |
| --- | --- | --- | --- | --- |
| 新增 9 / 全量 384 | 0 | 23 | 全量 35.75s | 两项验收点（e3-色块显示 / e3-自动适配）4 个新函数全部覆盖；新增 9 例，全量由 375 增至 384 passed，无回归；23 skipped 为既有依赖 GUI/设备用例，非本次新增 |

## ⑥ 本阶段未覆盖项及原因

| 未覆盖的验收项 / 分支 | 原因 | 归属阶段 | 补测计划 |
| --- | --- | --- | --- |
| 真实 Tk 窗口渲染：色块实际绘制、按钮点击回调、Canvas overlay 重绘 | headless 下用 `object.__new__` 绕过建窗并 stub 副作用方法，只验纯逻辑；未真实 `mainloop` | e3（GUI 部分） | 用户已用注入诊断脚本 `E:\tempFile\diag_autofit.py` 验证色表 0~9 加载、色块显示、橙黄绿青白→0/1/2/3/9；其余由人工界面验收 |
| `_loadPresetPalette` 捕获 `EdgeError(CONFIG)`（XML 非法）分支 | 生产 `color_palette.xml` 合法；本次仅以不存在文件覆盖 `OSError` 分支 | e3-色块显示 | 若出现非法色表场景，用 `tmp_path` 写坏 XML 补一例 |
| 1~8 号色块 `#RRGGBB` 的独立字面量断言 | 已用 `COLOR_PRINT_RGB` 常量逐项推导断言，端点 0/9/10 另有字面量精确断言 | e3-色块显示 | 如需防常量被改，可补 10 条字面量参数化 |

---

# 附二：自动布点 / mapping 同步 / 即时写盘增量补测报告（e3-自动布点 / e3-mapping同步）

> 本次针对 `calibration_app.py` 新落地的 `_autoPlaceRings()`、模块级 `syncMappingColorCodes(rows, path)`、
> `CalibrationApp._writeConfigNow()` 补测，在 `edge/tests/unit/test_stage_e3_color_swatch_fit.py` 既有 9 例后追加 15 例。
> 上方两份报告为历史结论，不改写。验收项编号沿用用户本次给出的 `e3-自动布点` / `e3-mapping同步` 两档，逐函数上方标注。

## ① 验收项 → 用例对照表

| 验收项编号 | 验收项 | 对应用例名 | 覆盖结论 |
| --- | --- | --- | --- |
| e3-自动布点 | 按 ROI 四角内缩 20%+中心生成 5 个圆心（中心计算必须用 `CENTER_DIVISOR=2`，曾误用 `INDEX_STEP=1` 导致中心点越界只生成 4 个） | `testAutoPlaceRingsGeneratesFiveCentersWithMidpoint`、`testAutoPlaceRingsSkipsOutOfBoundsSamples` | 通过 |
| e3-自动布点 | 对每个点采样识别色号 | `testAutoPlaceRingsSamplesAndDetectsColorCodePerCenter`、`testAutoPlaceRingsFallsBackWhenSampleNotMatched` | 通过 |
| e3-自动布点 | 无 ROI / 无 HSV 帧时不生成圆心 | `testAutoPlaceRingsRequiresRoi`、`testAutoPlaceRingsRequiresHsvFrame` | 通过 |
| e3-mapping同步 | 读 mapping.xml 只更新指定货位的 colorCodes、保留 toolId，返回更新条数 | `testSyncMappingColorCodesUpdatesOnlyMatchedPositions`、`testSyncMappingColorCodesSortsRingsByIndex`、`testSyncMappingColorCodesReturnsZeroWhenNoPositionMatches`、`testSyncMappingColorCodesRaisesWhenFileMissing`、`testSyncMappingColorCodesStripsPositionWhitespace` | 通过 |
| e3-mapping同步 | `_writeConfigNow()` 自检通过后写 geometry/palette 并同步 mapping，失败返回 `False` | `testWriteConfigNowWritesGeometryPaletteAndSyncsMapping`、`testWriteConfigNowReturnsFalseWithNoRows`、`testWriteConfigNowReturnsFalseWhenValidationFails`、`testWriteConfigNowReturnsFalseWhenMappingSyncFails` | 通过 |

## ② 使用了哪些 Fake、各自模拟什么边界

| Fake 名称 | 对应接口 | 模拟的边界 / 异常 | 为何本阶段需要 |
| --- | --- | --- | --- |
| 无新增 Fake（测试内注入桩） | 无（未新增 `edge/interfaces/` 契约） | `object.__new__(CalibrationApp)` 绕过 `__init__` 建窗；桩 `_setStatus` / `_syncRingColorCombos` / `_drawOverlay` 记录调用次数；自动布点另补 `_hsvFrame`（3×3 采样块）/ `_calibrationSettings`（sampleRadius=1）/ `_roi` / `_selectedRingColor`（回退色号）/ `_colorEntries`（0~9 已标定 + 10 号 reserved）；`monkeypatch` 把 `GEOMETRY_PATH` / `COLOR_PALETTE_PATH` / `MAPPING_PATH` 指向 `tmp_path` | 被测方法依赖当前画面与 GUI 副作用；注入桩可精确断言圆心坐标、色号与调用次数而不实例化 Tk；三条路径常量改指临时目录确保不碰生产配置 |
| `tmp_path` 临时 mapping.xml | 无（真实文件） | 最小 `<mappingTable><item .../></mappingTable>`；覆盖命中/未命中/toolId 保留/position 带空白/文件缺失 | 验证只改指定货位且不写生产 `edge/config/mapping.xml` |

## ③ 用例表

| 用例名 | 输入 | 预期 | 实际 | 结论 |
| --- | --- | --- | --- | --- |
| `testAutoPlaceRingsGeneratesFiveCentersWithMidpoint` | ROI `(0,0,200,200)`、200×200 帧、五点填色 | 圆心 `[(40,40),(160,40),(40,160),(160,160),(100,100)]`，index 1~5、radius 全 6 | `PASSED`，状态含"5 个圆心（四角+中心）"，sync/draw 各 1 次 | 通过 |
| `testAutoPlaceRingsSamplesAndDetectsColorCodePerCenter` | 五点采样橙/黄/绿/青/白，回退色号设 10 | `colorCode=[0,1,2,3,9]`，`suggestedHsv` 逐点等于采样值 | `PASSED`，状态含 `[0, 1, 2, 3, 9]` | 通过 |
| `testAutoPlaceRingsFallsBackWhenSampleNotMatched` | 五点均填 `(179,255,255)`（不命中任何色） | 回退 `colorCode=[0,1,2,3,4]`，仍记录采样值 | `PASSED` | 通过 |
| `testAutoPlaceRingsSkipsOutOfBoundsSamples` | ROI `(0,0,250,200)`、帧 200×200（右边两点越界） | 只生成 3 个圆心并重编号 1~3 | `PASSED`，圆心 `[(50,40),(50,160),(125,100)]` | 通过 |
| `testAutoPlaceRingsRequiresRoi` | `_roi=None` | 状态`请先框选 ROI，再自动布点`，无圆心、无刷新 | `PASSED` | 通过 |
| `testAutoPlaceRingsRequiresHsvFrame` | `_hsvFrame=None` | 状态`请先打开相机，自动布点需要当前画面采样`，无圆心 | `PASSED` | 通过 |
| `testSyncMappingColorCodesUpdatesOnlyMatchedPositions` | 两条 item，仅同步 `01-01` 为 `3,3,3,3,3` | 返回 1；`01-01.colorCodes` 改写、`toolId=C01-T0007` 不变；`01-02` 原样 | `PASSED` | 通过 |
| `testSyncMappingColorCodesSortsRingsByIndex` | 两条记录，`01-01` 的 rings 故意打乱顺序 | 返回 2；输出按 index 升序 `0,1,2,3,4` / `5,6,7,8,9` | `PASSED` | 通过 |
| `testSyncMappingColorCodesReturnsZeroWhenNoPositionMatches` | 记录货位 `99-99` 未命中 | 返回 0 且文件字节不变 | `PASSED`，`read_bytes()` 前后相等 | 通过 |
| `testSyncMappingColorCodesRaisesWhenFileMissing` | 指向不存在文件 | 抛 `EdgeError(CONFIG)` | `PASSED`，`code == ErrorCode.CONFIG` | 通过 |
| `testSyncMappingColorCodesStripsPositionWhitespace` | item `position=" 01-01 "` | 返回 1 且 `colorCodes="2,2,2,2,2"` | `PASSED` | 通过 |
| `testWriteConfigNowWritesGeometryPaletteAndSyncsMapping` | 一条合法记录 + 三条临时路径 | 返回 `True`；geometry 5 环 `color_Index=[0,1,2,3,9]`、palette 11 色、mapping `colorCodes=0,1,2,3,9` 且 toolId 保留 | `PASSED` | 通过 |
| `testWriteConfigNowReturnsFalseWithNoRows` | `_calibrationRows=[]` | 返回 `False`，三产物均未写出、mapping 原样 | `PASSED` | 通过 |
| `testWriteConfigNowReturnsFalseWhenValidationFails` | 首环采样改成 `(100,200,200)` 越出橙区间 | 返回 `False`，geometry/palette 未写出 | `PASSED` | 通过 |
| `testWriteConfigNowReturnsFalseWhenMappingSyncFails` | 删除临时 mapping.xml | 同步抛 `EdgeError(CONFIG)` 被吞，返回 `False` | `PASSED` | 通过 |

> 关键回归敏感性验证（内存 monkeypatch，不改被测代码）：令 `CENTER_DIVISOR=1` 后，`testAutoPlaceRingsGeneratesFiveCentersWithMidpoint` 的输入实测只生成 `[(40,40),(160,40),(40,160),(160,160)]`、`count=4`，即老 bug 复现；恢复 `CENTER_DIVISOR=2` 后为该用例的 5 圆心并通过。本次 15 例全绿，未发现实现缺陷。

## ④ 可复现的完整运行命令与运行环境

- 命令（工作目录：`d:\CFDZ\BYJSJ\New-SmartCabinet`）：
  - 本文件：`python -m pytest edge/tests/unit/test_stage_e3_color_swatch_fit.py -v --tb=short`
  - 全量：`python -m pytest edge/tests -q --tb=short`
  - ruff：`python -m ruff check edge/tests/unit/test_stage_e3_color_swatch_fit.py`
- 环境：OS `Windows-10-10.0.26300-SP0`（win32）；Python 3.9.7；解释器 `D:\Anaconda3\python.exe`（Anaconda，非独立 venv）；pytest 6.2.4、py 1.10.0、pluggy 0.13.1、anyio 4.12.1；numpy 2.0.2、opencv-python(cv2) 4.13.0；ruff 0.17.5；rootdir `d:\CFDZ\BYJSJ\New-SmartCabinet\edge`，配置 `edge/pyproject.toml`。
- 前置条件：`edge/config/{color_palette,geometry,mapping}.xml` 仅被既有只读用例读取；本次 mapping 同步与即时写盘全部使用 pytest `tmp_path` + `monkeypatch` 三条路径常量，不写生产配置；不实例化 Tk，无端口 / 设备 / 网络占用。pytest 6.2.4 对 `pyproject.toml` 的 `pythonpath` 项产生 `PytestConfigWarning: Unknown config option: pythonpath`（需 pytest 7+），不影响收集与结论。

## ⑤ 汇总

| 通过 | 失败 | 跳过 | 总耗时 | 覆盖率 |
| --- | --- | --- | --- | --- |
| 本文件 24（新增 15）/ 全量 399 | 0 | 全量 23 | 本文件 1.44s / 全量 33.72s | 本阶段两档验收项（e3-自动布点 / e3-mapping同步）5 条对照项全部覆盖并逐条通过；全量由 384 增至 399 passed，无回归；23 skipped 为既有依赖 GUI/设备用例，非本次新增 |

## ⑥ 本阶段未覆盖项及原因

| 未覆盖的验收项 / 分支 | 原因 | 归属阶段 | 补测计划 |
| --- | --- | --- | --- |
| 真实 Tk 画布渲染：`_drawOverlay` 绘制、自动布点按钮点击回调 | 用 `object.__new__` 绕过建窗并 stub 副作用，只验纯逻辑；未真实 `mainloop` | e3（GUI 部分） | 在有显示环境或 headless Tk 下做窗口级验收，或人工界面验收 |
| `sampleMedianHsv` 内部 3×3 中值算法与邻域边界收敛 | 本次把它当黑盒采样来源，只断言 5 个圆心的调用结果与色号 | e3-自动布点 | 若后续把采样半径做成可变参数或发现边界缺陷，再补独立纯函数用例 |
| `_writeConfigNow()` 捕获 `OSError`（磁盘满 / 权限拒绝）分支 | 已覆盖 `EdgeError` 的 `validateRows` 失败与同步文件缺失；真实写盘 `OSError` 需构造权限故障，本次未引入 | e3-mapping同步 | 如需覆盖，用只读目录或 monkeypatch `writeXmlFile` 抛 `OSError` 补一例 |
| `CENTER_DIVISOR=1` 错误常数 | 仅做内存敏感性验证以证明用例可捕捉老 bug，未把错误常数固化为常驻用例（否则等于为错误实现写断言） | e3-自动布点 | 保留 `testAutoPlaceRingsGeneratesFiveCentersWithMidpoint` 的坐标与数量断言作为回归闸门 |

---

# 附三：圆盘投票颜色识别增量补测报告（e3-圆盘投票）

> 本次针对 `calibration_app.py` 新落地的模块级 `detectRingColorVote(hsvFrame, cx, cy, radius, colors, confidenceMin)` 补测，
> 在 `edge/tests/unit/test_stage_e3_color_swatch_fit.py` 既有 24 例后追加 5 例（现 29 例）。
> 上方三份报告为历史结论，不改写。验收项编号沿用用户本次给出的 `e3-圆盘投票` 一档，措辞逐条照录，每个测试函数上方一行标注。

## ① 验收项 → 用例对照表

| 验收项编号 | 验收项 | 对应用例名 | 覆盖结论 |
| --- | --- | --- | --- |
| e3-圆盘投票 | 抗假色场景（中心橙假象、周围绿，投票=2） | `testDetectRingColorVoteRejectsCenterFakeOrange` | 通过 |
| e3-圆盘投票 | 纯色圆盘命中自身色号 | `testDetectRingColorVoteReturnsOnlyColorWithFullAgreement` | 通过 |
| e3-圆盘投票 | 一致率不足返回 None | `testDetectRingColorVoteReturnsNoneWhenAgreementBelowThreshold` | 通过 |
| e3-圆盘投票 | 半径小于 RING_VOTE_RADIUS_MIN 时按下限 | `testDetectRingColorVoteClampsRadiusToMinimum` | 通过 |
| e3-圆盘投票 | 无有效像素返回 (None,0,0) | `testDetectRingColorVoteReturnsZeroForNoValidPixels` | 通过 |

## ② 使用了哪些 Fake、各自模拟什么边界

| Fake 名称 | 对应接口 | 模拟的边界 / 异常 | 为何本阶段需要 |
| --- | --- | --- | --- |
| 无新增 Fake（测试内纯数据注入） | 无（未新增 `edge/interfaces/` 契约） | `_productionEntries()` 按文件内 `PRODUCTION_RANGES` 构造 0~9 已标定 + 10 号 reserved 的 `ColorEntry` 字典；`_voteFrame()` 用 numpy 合成 200×200 HSV 帧（圆盘填色 + 可选中心 3×3 假色）；`_voteMaskPoints()` 用 `argwhere` 精确取 50 个像素造混合色；全黑帧模拟无命中像素、圆心 `(-500,-500)` 模拟越界 | 被测对象是模块级纯函数，输入只有 ndarray 与色表字典；合成帧可精确控制票数与一致率，无需 Tk 窗口、端口或设备 |

## ③ 用例表

| 用例名 | 输入 | 预期 | 实际 | 结论 |
| --- | --- | --- | --- | --- |
| `testDetectRingColorVoteRejectsCenterFakeOrange` | 200×200 帧、半径 12 绿`(53,100,170)`、中心 3×3 塞橙`(10,100,170)`、`radius=6`、生产色表 | 旧 3×3 中值`(10,100,170)`→0；新投票 `code=2`、`agreement=104/113`、`px=113` | `PASSED`，实测 `(2, 0.9203539823008849, 113)`，中值命中色号 0 | 通过 |
| `testDetectRingColorVoteReturnsOnlyColorWithFullAgreement` | 圆盘全填黄`(22,200,200)` | `code=1`、`agreement=1.0`、`px=113` | `PASSED`，实测 `(1, 1.0, 113)` | 通过 |
| `testDetectRingColorVoteReturnsNoneWhenAgreementBelowThreshold` | 绿圆盘内取 50 像素改橙 → 绿 63 / 橙 50，默认门限 0.6 | `code=None`、`agreement=63/113`（<0.6）、`px=113` | `PASSED`，实测 `(None, 0.5575221238938053, 113)` | 通过 |
| `testDetectRingColorVoteClampsRadiusToMinimum` | 同一抗假色帧，`radius=1`（`RING_VOTE_RADIUS_MIN-5`） | 按下限 6 取样：`code=2`、`agreement=104/113`、`px=113` | `PASSED`，实测 `(2, 0.9203539823008849, 113)`；若错用 1 会是 `(0,1.0,5)` | 通过 |
| `testDetectRingColorVoteReturnsZeroForNoValidPixels` | 全黑帧圆心`(100,100)`；全黑帧圆心`(-500,-500)` | 两种情况均 `(None,0,0)` | `PASSED`，两次实测均 `(None, 0, 0)` | 通过 |

> 5 例断言具体色号、浮点一致率、像素数与 `(None,0,0)` 字面量，无空洞断言；未发现实现缺陷，未改被测代码、未改验收项、未删用例、未加跳过标记。

## ④ 可复现的完整运行命令与运行环境

- 命令（工作目录 `d:\CFDZ\BYJSJ\New-SmartCabinet`）：
  - 本文件：`python -m pytest edge/tests/unit/test_stage_e3_color_swatch_fit.py -v --tb=short`
  - 全量：`python -m pytest edge/tests -q --tb=no`
  - ruff：`python -m ruff check edge/tests/unit/test_stage_e3_color_swatch_fit.py`
- 环境：OS `Windows-10-10.0.26300-SP0`（win32）；Python 3.9.7；解释器 `D:\Anaconda3\python.exe`（Anaconda，非独立 venv）；pytest 6.2.4、py 1.10.0、pluggy 0.13.1、anyio 4.12.1；numpy 2.0.2、opencv-python(cv2) 4.13.0；ruff 0.17.5；rootdir `d:\CFDZ\BYJSJ\New-SmartCabinet\edge`，配置 `edge/pyproject.toml`。
- 前置条件：色表用测试文件内 `PRODUCTION_RANGES` 构造，仅只读参考 `edge/config/color_palette.xml` 的生产区间，不写生产配置；合成 HSV 帧全在内存中构造，不实例化 Tk，无端口 / 设备 / 网络占用。pytest 6.2.4 对 `pyproject.toml` 的 `pythonpath` 项产生 `PytestConfigWarning: Unknown config option: pythonpath`（需 pytest 7+），不影响收集与结论。

## ⑤ 汇总

| 通过 | 失败 | 跳过 | 总耗时 | 覆盖率 |
| --- | --- | --- | --- | --- |
| 本文件 29（新增 5）/ 全量 404 | 0 | 全量 23 | 本文件 0.70s / 全量 26.77s | 用户本次 5 项验收场景逐条覆盖并全部通过；全量由 399 增至 404 passed，无回归；23 skipped 为既有依赖 GUI/设备用例，非本次新增；ruff 0.17.5 检查通过 |

## ⑥ 本阶段未覆盖项及原因

| 未覆盖的验收项 / 分支 | 原因 | 归属阶段 | 补测计划 |
| --- | --- | --- | --- |
| 自定义 `confidenceMin` 门限的等价类（如 0.95 / 1.0） | 本次 5 场景用默认 0.6，低一致率分支通过构造 63/113 占比触发，未显式传自定义门限 | e3-圆盘投票 | 如需覆盖，参数化传入 0.95 与 1.0，断言同一帧在两种门限下的 `code` 翻转 |
| 票数并列时 `max(counts, key=lambda code: (counts[code], -code))` 的 tie-break（低色号优先） | 本次构造的票数均不相等，未触发并列分支 | e3-圆盘投票 | 构造绿/橙各 56 或 57 票的精确混合帧，断言返回较小色号 |
| 圆盘内部分像素命中、部分不命中时 `len(votes)` 作为一致率分母的行为 | 本次混合场景的圆盘像素全部命中色表（命中数=113），未覆盖"命中数 < 圆盘像素数" | e3-圆盘投票 | 在圆盘内掺入不命中像素（如 `(0,0,0)`），断言 `px` 等于命中数而非圆盘面积 |
| 圆盘部分越出画面被 `min(width-1, height-1)` 截断时仍取半圆的分支 | 本次越界用例圆心 `(-500,-500)` 直接走 `left > right` 返回 `(None,0,0)`，未覆盖"部分越界仍算出有效像素" | e3-圆盘投票 | 圆心贴近边界（如 `(5,5)`、`radius=6`）补一例，断言被截断后的 `px` 与色号 |
| 真实 Tk 窗口中的圆盘投票触发与重绘 | 被测函数为纯函数，未实例化窗口；GUI 交互沿用历史附录说明 | e3（GUI 部分） | 有显示环境或 headless Tk 下做窗口级验收，或人工界面验收 |

---

# 附四：Word 色卡色序变更——测试基准同步报告（纯基准更新，未改被测实现/配置）

> 背景：现场打印 Word 色卡色序已落地为 `0橙 1黄 2黄绿 3绿 4青 5蓝 6紫 7浅灰 8白 9红`，
> 彩色 `S[40,255]`、浅灰 `S[0,35]V[150,199]`、白 `S[0,35]V[200,255]`、10 号空位 reserved；
> `mapping.xml`/`geometry.xml` 按 `0->0 1->1 2->3 3->4 4->5 5->6 6->6 7->9 8->9 9->8` 重排。
> 更新前全量 12 failed，根因均为测试基准写死旧色序；本次仅改 `edge/tests/**` 四个用例文件，
> 未改被测实现、`edge/config/**`、L1 契约与验收项定义。上方四份报告为历史结论，不改写。

## ① 验收项 → 用例对照表

| 验收项编号 | 验收项 | 对应用例名 | 覆盖结论 |
| --- | --- | --- | --- |
| e3-颜色表 | 新色表 10 色名与色号一一对应 | `testNewPaletteLoadsTenColorNames` | 通过 |
| e3-颜色表 | COLOR_NAMES/COLOR_PRINT_RGB 与新色表一致 | `testCalibrationColorConstantsMatchPalette` | 通过 |
| e3-ring色号 | geometry.xml 每环 colorIndex 正确 | `testGeometryColorIndexReadFromProductionXml` | 通过 |
| e3-色块显示 | `_swatchBackground` 输出 #RRGGBB 精确色值 | `testSwatchBackgroundReturnsExpectedHexColors` | 通过 |
| e3-色块显示 | `_loadPresetPalette` 装载 0~9 区间一致 | `testLoadPresetPaletteConfiguresZeroToNine` | 通过 |
| e3-自动适配 | 5 环采样识别色号写入 colorCode | `testAutoFitRingColorsWritesMatchedCodes`、`testAutoFitRingColorsReportsMissedSamples` | 通过 |
| e1-1 | ColorPaletteLoader / MappingLoader 读生产 XML | `testPaletteLoaderLoadsTenColorsAndReserved`、`testMappingLoaderLoadsItemsAndFindsByPosition` | 通过 |
| e2-2 | 引擎按合成橙帧识别，四键条目与 expectedCodes 可核对 | `testRecognizeFrameByWorkerWithRealLoadedGeometry`、`testRecognizeFrameByWorkerEmitsFourKeyItemsForAllPositions`、`testInferReturnsDetectionItemsWithRingCodes` | 通过 |

## ② 使用了哪些 Fake、各自模拟什么边界

| Fake 名称 | 对应接口 | 模拟的边界 / 异常 | 为何本阶段需要 |
| --- | --- | --- | --- |
| 无新增 Fake（沿用测试内注入桩） | 无（未新增 `edge/interfaces/` 契约） | `object.__new__(CalibrationApp)` 绕过 `__init__` 建窗，桩 `_setStatus`/`_syncRingColorCombos`/`_drawOverlay` 记调用次数；`_presetApp`/`_placeApp` 用 numpy 合成 3×3 邻域同色块与 radius≥6 圆盘 | 只同步基准值，不改变测试手段；合成帧精确控制投票与中值采样，色号期望随新色表更新 |

## ③ 用例表

| 用例名 | 输入 | 预期 | 实际 | 结论 |
| --- | --- | --- | --- | --- |
| `testNewPaletteLoadsTenColorNames` | 生产 color_palette.xml | `NEW_COLOR_NAMES` = 橙/黄/黄绿/绿/青/蓝/紫/浅灰/白/红 全称 | 修复前 `('橙','黄','绿',…)` 与色表 index2 不符 → 修复后 10 色名 tuple 全等、id 0~9、reserved=10 | 通过 |
| `testCalibrationColorConstantsMatchPalette` | 生产色表 + calibration_app 常量 | `COLOR_NAMES` 简称去"色"后缀后与色表全称逐项对应；`COLOR_PRINT_RGB` 全等 | 修复前 `assert COLOR_NAMES == (spec.name…)` 在 index2/`浅灰` 处失败 → 修复后简称/全称语义对齐、`rstrip("色")` 逐项相等 | 通过 |
| `testGeometryColorIndexReadFromProductionXml` | 生产 geometry.xml | 5 货位 5 环 = `((0,1,0,0,6),(3,4,5,0,1),(6,0,6,0,3),(9,9,0,8,1),(4,5,6,6,9))` | 修复前 `assert (0,1,0,0,6)==(0,1,0,0,5)`（实际新值 vs 旧基准）→ 修复后 25 环全在 0~9 且逐项相等 | 通过 |
| `testSwatchBackgroundReturnsExpectedHexColors` | code 0/8/9/10 | `0=#ff7a00`、`8=#ffffff`、`9=#e8112d`、`10=#ffffff` | 修复前 `assert '#ff7a00'=='#ffa500'` → 修复后 4 个字面量精确相等、全量按 `COLOR_PRINT_RGB` 推导 | 通过 |
| `testLoadPresetPaletteConfiguresZeroToNine` | 生产色表 | 0~9 区间 = `PRODUCTION_RANGES` 新值（0:`0,18,40,255`；7:`0,179,0,35,150,199`；8:`0,179,0,35,200,255`；9:`157,179,40,255`） | 修复前 `assert (0,18,40,255,0,255)==(0,16,70,255,0,255)` → 修复后 10 组六元组全等 | 通过 |
| `testAutoFitRingColorsWritesMatchedCodes` | 采样 H=10/22/53/88/90(S=10,V=200) | `colorCode=[0,1,2,4,8]`，状态含 `[0, 1, 2, 4, 8]` | 修复前 `assert [0,1,2,4,8]==[0,1,2,3,9]` → 修复后色号列表与状态串一致，sync/draw 各 1 次 | 通过 |
| `testAutoFitRingColorsReportsMissedSamples` | 采样 橙/None/黄绿/青/S=37 未命中 | `colorCode=[0,10,2,4,10]`，状态含 `环 [2, 5]` | 修复前 `assert [0,10,2,4,2]==[0,10,2,3,10]` → 修复后第5环 S=37 不命中置 10、第4环青=4 | 通过 |
| `testPaletteLoaderLoadsTenColorsAndReserved` | 生产色表 | `colorOf(10,255,255)=0`、`colorOf(90,10,200)=8`（白，非旧值9） | 修复前 `assert 8==9` → 修复后返回 8，reserved/is10 断言通过 | 通过 |
| `testMappingLoaderLoadsItemsAndFindsByPosition` | 生产 mapping.xml | `01-01.colorCodes=(0,1,0,0,6)` | 修复前 `assert (0,1,0,0,6)==(0,1,0,0,5)` → 修复后全等 | 通过 |
| `testRecognizeFrameByWorkerWithRealLoadedGeometry` | 合成橙帧 + `ALL_RED_CODES` 替换串 | 首条 `alert_type=none`、`confidence=1.0` | 修复前实际 `misplaced`/`0.6`（替换串旧 `…5` 未命中新 `…6`，期望码未改）→ 修复后替换 `0,1,0,0,6` 生效，`none`/`1.0` | 通过 |
| `testRecognizeFrameByWorkerEmitsFourKeyItemsForAllPositions` | 合成橙帧 | 五货位四键条目齐全，首条 `none`/`1.0` | 修复前首条 `misplaced`/`0.6` → 修复后键集精确、5 货位顺序一致、`none`/`1.0` | 通过 |
| `testInferReturnsDetectionItemsWithRingCodes` | 合成橙帧 | `ringCodes=(0,0,0,0,0)`、`expectedCodes=(0,0,0,0,0)` | 修复前 `assert (0,1,0,0,6)==(0,0,0,0,0)` → 修复后两码均为 `(0,)*5`，box/alertType 不变 | 通过 |

> 连带同步的基准（非独立失败项）：`CENTER_SAMPLES` 由旧区间中点改为新区间中点
> （0:`(9,147,127)`、1:`(26,147,127)`、2:`(46,147,127)`、3:`(71,147,127)`、9:`(168,147,127)`），
> `UNMATCHED_SAMPLE` 改为 `(47,37,200)`（S=37 落在 35~40 空档，V=200 未越界）；
> 二者供 `_autoPlaceRings`/`_writeConfigNow` 系列用例采样，若不随新色表同步会连带产生新失败。
> 全程未改被测实现、未改配置、未改验收项、未删用例、未加跳过标记。

## ④ 可复现的完整运行命令与运行环境

- 命令（工作目录 `d:\CFDZ\BYJSJ\New-SmartCabinet`）：
  - 复现更新前失败：`python -m pytest edge/tests -q --tb=short`（12 failed）
  - 更新后全量：`python -m pytest edge/tests -q --tb=short`（0 failed）
  - ruff：`python -m ruff check edge/tests/unit/test_stage_e3_color_changes.py edge/tests/unit/test_stage_e3_color_swatch_fit.py edge/tests/unit/test_stage_e_ring_config.py edge/tests/unit/test_stage_e_ring_engine.py`（All checks passed）
- 环境：OS `Windows-10-10.0.26300-SP0`（win32）；Python 3.9.7；解释器 `D:\Anaconda3\python.exe`（Anaconda，非独立 venv）；pytest 6.2.4；numpy 2.0.2；opencv-python(cv2) 4.13.0；ruff 0.17.5；rootdir `d:\CFDZ\BYJSJ\New-SmartCabinet\edge`，配置 `edge/pyproject.toml`。
- 前置条件：`edge/config/{color_palette,geometry,mapping}.xml` 为已落地的新色序生产版本（磁盘读取确认）；装载类用例对其只读，篡改/写盘类用 `tmp_path` + `monkeypatch` 隔离；合成帧内存构造，不实例化 Tk，无端口/设备/网络占用。pytest 6.2.4 对 `pythonpath` 项产生 `PytestConfigWarning: Unknown config option: pythonpath`（需 pytest 7+），不影响收集与结论。

## ⑤ 汇总

| 通过 | 失败 | 跳过 | 总耗时 | 覆盖率 |
| --- | --- | --- | --- | --- |
| 404 | 0 | 23 | 37.77s | 更新前 392 passed / 12 failed → 更新后 404 passed / 0 failed；12 个失效基准全部按新色序修复并由 ① 与 ③ 交叉验证，无回归；ruff 0.17.5 对四个改动文件 All checks passed；23 skipped 为既有依赖 GUI/设备用例，非本次新增 |

## ⑥ 本阶段未覆盖项及原因

| 未覆盖的验收项 / 分支 | 原因 | 归属阶段 | 补测计划 |
| --- | --- | --- | --- |
| 浅灰7 / 白8 的圆盘投票与自动布点独立用例 | 本次同步仅修正既有基准值；新色表中 7/8 靠 S/V 区分，现有投票用例用彩色圆盘（黄绿/黄/橙）与 S=37 空档样本，未单独构造浅灰 `V[150,199]` 与白 `V[200,255]` 两档圆盘 | e3-自动适配 / e3-圆盘投票 | 如需专测灰白分界，补两例圆盘帧分别填 `(0,17,175)` 与 `(0,17,230)`，断言色号 7 / 8 |
| 界面色名"黄绿/浅灰"简称与色表"黄绿色/浅灰色"全称的展示差异 | 属 UI 文案口径，非色号/区间契约；本次只验证去"色"后缀后语义逐项对齐 | e3-色块显示 | 若产品要求界面显示全称，由实现侧统一常量后同步断言，不在本次基准同步范围 |
| 真实 Tk 窗口渲染 / 按钮回调 | 沿用上方四份报告结论：headless 下用 `object.__new__` 绕过建窗，只验纯逻辑 | e3（GUI 部分） | 有显示环境或 headless Tk 下做窗口级验收，或人工界面验收 |

---

# 附五：相机实拍原图重定色表——测试基准同步报告（纯基准更新，未改被测实现/配置）

> 背景：按袁总提供的相机实拍原图重新定色表，已落盘确认。新色序/区间：
> `0红 H[0,13]`、`1黄 H[14,30]`、`2黄绿 H[31,56]`、`3绿 H[57,86]`、`4青 H[87,105]`、
> `5蓝 H[106,120]`、`6紫 H[121,154]`、`7浅灰 S[0,35]V[150,199]`、`8白 S[0,35]V[200,255]`、
> `9粉红 H[155,179]`；彩色 `S[40,255]`；10 号 reserved。
> `calibration_app.py` 的 `COLOR_NAMES` 改为 `0红…9粉红`、`COLOR_PRINT_RGB` 的 0/9 号均为 `#e8112d`、
> `COLOR_TABLE_HINT` 同步更新。更新前全量 4 failed，根因均为测试基准写死旧色名/旧 hex/旧区间；
> 本次仅改 `edge/tests/**` 四个文件与本报告，未改被测实现、`edge/config/**`、L1 契约与验收项。
> 上方五份报告为历史结论，不改写。

## ① 验收项 → 用例对照表

| 验收项编号 | 验收项 | 对应用例名 | 覆盖结论 |
| --- | --- | --- | --- |
| e3-颜色表 | 新色表 10 色名与色号一一对应（0红…9粉红） | `testNewPaletteLoadsTenColorNames` | 通过 |
| e3-颜色表 | COLOR_NAMES / COLOR_PRINT_RGB 与新色表一致 | `testCalibrationColorConstantsMatchPalette` | 通过 |
| e3-色块显示 | `_swatchBackground` 输出 #RRGGBB 精确色值（0 号红 `#e8112d`） | `testSwatchBackgroundReturnsExpectedHexColors` | 通过 |
| e3-色块显示 | `_loadPresetPalette` 装载 0~9 区间与新色表一致 | `testLoadPresetPaletteConfiguresZeroToNine` | 通过 |
| e3-自动适配 | 各色区间中点造帧仍命中自身色号 | `testPresetPaletteEveryColorCenterIsFindable`、`testAutoPlaceRingsSamplesAndDetectsColorCodePerCenter` | 通过 |
| e3-自动适配 | 5 环采样识别色号写入 colorCode | `testAutoFitRingColorsWritesMatchedCodes`、`testAutoFitRingColorsReportsMissedSamples` | 通过 |
| e3-圆盘投票 | 抗假色/纯色/低一致率场景色号判定 | `testDetectRingColorVoteRejectsCenterFakeOrange`、`testDetectRingColorVoteReturnsOnlyColorWithFullAgreement`、`testDetectRingColorVoteReturnsNoneWhenAgreementBelowThreshold`、`testDetectRingColorVoteClampsRadiusToMinimum`、`testDetectRingColorVoteReturnsZeroForNoValidPixels` | 通过 |
| e1-1 | ColorPaletteLoader 读生产色表采样判定（红/白） | `testPaletteLoaderLoadsTenColorsAndReserved` | 通过 |
| e2-2 | 红色合成帧走引擎识别 | `testLoadModelAcceptsThreeTempXmlTables` 等 5 例 | 通过 |

> 验收项编号与措辞沿用历史报告（e3-颜色表 / e3-色块显示 / e3-自动适配 / e3-圆盘投票 / e1-1 / e2-2）；每个测试函数上方已逐条标注。

## ② 使用了哪些 Fake、各自模拟什么边界

| Fake 名称 | 对应接口 | 模拟的边界 / 异常 | 为何本阶段需要 |
| --- | --- | --- | --- |
| `_redRow` / `_redColors`（e3_color_changes） | 无（纯 dataclass 构造） | 5 环全 0 号红的 `CalibrationRow`；0 号已标定、10 号 reserved、其余缺席的 `ColorEntry` 字典 | 只同步基准值，测试手段不变；合成采样 `(10,200,200)` 仍落新红区间 |
| `_redJpeg`（e_ring_engine） | 无（numpy+cv2 合成帧） | H=10 红色 JPEG 帧 | 新红区间 H[0,13] 仍含 H=10，断言 `colorOf(10,255,255)==0` 不变 |
| 测试内注入桩（swatch_fit） | 无（未新增 `edge/interfaces/` 契约） | `object.__new__(CalibrationApp)` 绕过建窗，桩 `_setStatus`/`_syncRingColorCombos`/`_drawOverlay` 记调用次数；numpy 合成 3×3 邻域块与圆盘帧 | 合成帧精确控制采样中值与投票数，色号期望随新色表确认 |

## ③ 用例表

| 用例名 | 输入 | 预期 | 实际 | 结论 |
| --- | --- | --- | --- | --- |
| `testNewPaletteLoadsTenColorNames` | 生产 `color_palette.xml` | `NEW_COLOR_NAMES`＝红/黄/黄绿/绿/青/蓝/紫/浅灰/白/粉红 | 修复前 index0 `橙≠红`、index9 `红≠粉红` → 全量 `PASSED`，10 色名全等、id 0~9、reserved=10 | 通过 |
| `testCalibrationColorConstantsMatchPalette` | 生产色表 + calibration_app 常量 | `COLOR_NAMES`/`COLOR_PRINT_RGB` 与新色表逐项一致 | 修复前 index0/9 不符 → `PASSED`，简称全称去"色"对齐、`COLOR_PRINT_RGB` 全等 | 通过 |
| `testSwatchBackgroundReturnsExpectedHexColors` | code 0/8/9/10 及 0~10 全量 | `0=#e8112d`、`8=#ffffff`、`9=#e8112d`、`10=#ffffff` | 修复前 `assert '#e8112d'=='#ff7a00'` → `PASSED`，四字面量精确相等 | 通过 |
| `testLoadPresetPaletteConfiguresZeroToNine` | 生产色表 | 0~9 区间＝新 `PRODUCTION_RANGES`（0:`0,13`…6:`121,154`、9:`155,179`） | 修复前 `assert (0,13,…)==(0,18,…)` → `PASSED`，10 组六元组全等 | 通过 |
| `testPresetPaletteEveryColorCenterIsFindable` | 生产十色区间中点 | 各色中点唯一命中自身 | `PASSED`，`detected == [(i,[i]) for i in 0..9]` | 通过 |
| `testAutoPlaceRingsSamplesAndDetectsColorCodePerCenter` | 新中点造帧 `(6/22/43/71/167,147,127)` | `colorCode=[0,1,2,3,9]`、`suggestedHsv` 逐点等采样值 | `PASSED`，状态含 `[0, 1, 2, 3, 9]`；中点更新后命中不变 | 通过 |
| `testAutoFitRingColorsWritesMatchedCodes` | 采样 H=10/22/53/88、白(90,10,200) | `colorCode=[0,1,2,4,8]` | `PASSED`，硬编码采样在新区间仍命中 0/1/2/4/8 | 通过 |
| `testAutoFitRingColorsReportsMissedSamples` | 含 `None` 与 S=37 空档样本 | `colorCode=[0,10,2,4,10]` | `PASSED`，S=37 仍在浅灰/白上限 35 与彩色下限 40 之间 | 通过 |
| `testDetectRingColorVoteRejectsCenterFakeOrange` | 圆盘黄绿 `(53,100,170)`、中心塞红 `(10,100,170)` | 中值命中 0、投票 `code=2`、`agreement=104/113`、`px=113` | `PASSED`，实测 `(2, 0.9203539823008849, 113)`，与新区间判定一致 | 通过 |
| `testDetectRingColorVoteReturnsOnlyColorWithFullAgreement` | 圆盘黄 `(22,200,200)` | `code=1`、`agreement=1.0`、`px=113` | `PASSED`，实测 `(1, 1.0, 113)` | 通过 |
| `testDetectRingColorVoteReturnsNoneWhenAgreementBelowThreshold` | 黄绿 63 / 红 50 混合 | `code=None`、`agreement=63/113`、`px=113` | `PASSED`，实测 `(None, 0.5575221238938053, 113)` | 通过 |
| `testDetectRingColorVoteClampsRadiusToMinimum` | 同抗假色帧 `radius=1` | `code=2`、`agreement=104/113`、`px=113` | `PASSED`，实测 `(2, 0.9203539823008849, 113)` | 通过 |
| `testDetectRingColorVoteReturnsZeroForNoValidPixels` | 全黑帧 / 圆心越界 | `(None,0,0)` | `PASSED`，两次实测均 `(None, 0, 0)` | 通过 |
| `testPaletteLoaderLoadsTenColorsAndReserved`（ring_config） | 生产色表 | `colorOf(10,255,255)=0`、`colorOf(90,10,200)=8` | `PASSED`，新红/新白区间下断言值不变 | 通过 |
| `testLoadModelAcceptsThreeTempXmlTables` 等 5 例（ring_engine） | 红色合成帧 | `colorOf(10,255,255)=0`、四键条目 `none`/`1.0` | `PASSED`，helper 更名 `_redJpeg` 后 5 例全绿 | 通过 |

> 用户第 3 点确认结论：`CENTER_SAMPLES` 按新区间中点更新为 0:`(6,147,127)`、1:`(22,147,127)`、2:`(43,147,127)`、3:`(71,147,127)`、9:`(167,147,127)`（S=(40+255)//2=147，V=(0+255)//2=127），逐点命中新色号；`UNMATCHED_SAMPLE=(47,37,200)` 的 S=37 仍落在 35~40 空档不命中。全程未改断言预期色号语义、未删用例、未加跳过标记。

## ④ 可复现的完整运行命令与运行环境

- 命令（工作目录 `d:\CFDZ\BYJSJ\New-SmartCabinet`）：
  - 复现更新前失败：`python -m pytest edge/tests -q`（4 failed：color_changes 2 例、swatch_fit 2 例）
  - 更新后全量：`python -m pytest edge/tests -q` → `404 passed, 23 skipped in 35.22s`
  - 改动文件复跑：`python -m pytest edge/tests/unit/test_stage_e3_color_changes.py edge/tests/unit/test_stage_e3_color_swatch_fit.py edge/tests/unit/test_stage_e_ring_config.py edge/tests/unit/test_stage_e_ring_engine.py -q --tb=short` → `75 passed in 2.90s`
  - ruff：`python -m ruff check <上述四个文件>` → `All checks passed!`
- 环境：OS `win32` / Microsoft Windows 10.0.26300.10075；Python 3.9.7；解释器 `D:\Anaconda3\python.exe`（Anaconda，非独立 venv）；pytest 6.2.4；numpy 2.0.2；opencv-python(cv2) 4.13.0；ruff 0.17.5；py 1.10.0；pluggy 0.13.1；rootdir `d:\CFDZ\BYJSJ\New-SmartCabinet\edge`，配置 `edge/pyproject.toml`。
- 前置条件：`edge/config/color_palette.xml` 为已落地的新色序生产版本（磁盘读取确认）；装载/采样类用例对其只读，篡改/写盘类用 `tmp_path` + `monkeypatch` 隔离；合成帧内存构造，不实例化 Tk，无端口/设备/网络占用。pytest 6.2.4 对 `pyproject.toml` 的 `pythonpath` 项产生 `PytestConfigWarning: Unknown config option: pythonpath`（需 pytest 7+），不影响收集与结论。

## ⑤ 汇总

| 通过 | 失败 | 跳过 | 总耗时 | 覆盖率 |
| --- | --- | --- | --- | --- |
| 404（全量）/ 75（改动四文件） | 0 | 23 | 全量 35.22s / 四文件 2.90s | 更新前 400 passed / 4 failed → 更新后 404 passed / 0 failed；4 个失效基准按新色表修复并由 ① 与 ③ 交叉验证，连带同步 `PRODUCTION_RANGES`、`CENTER_SAMPLES` 未产生新失败；ruff 0.17.5 对四个改动文件 All checks passed；23 skipped 为既有依赖 GUI/设备用例，非本次新增 |

## ⑥ 本阶段未覆盖项及原因

| 未覆盖的验收项 / 分支 | 原因 | 归属阶段 | 补测计划 |
| --- | --- | --- | --- |
| 浅灰 7 / 白 8 的圆盘投票与自动布点独立用例 | 本轮仅同步既有基准；投票用例用彩色圆盘（黄绿/黄/红）与 S=37 空档样本，未单独构造浅灰 `V[150,199]` 与白 `V[200,255]` 两档圆盘 | e3-圆盘投票 / e3-自动适配 | 如需专测灰白分界，补两例圆盘帧分别填 `(0,17,175)` 与 `(0,17,230)`，断言色号 7 / 8 |
| `COLOR_TABLE_HINT` 文案的独立字面量断言 | 实现侧已更新提示文案，但现有测试未对其做字符串断言；属 UI 文案口径非色号/区间契约 | e3-色块显示 | 若产品要求锁定提示文案，由实现侧固定常量后补一例精确字符串断言 |
| `_swatchBackground` 对越界 code（如 11、-1）的行为 | 入口仅接收 0~10，越界索引走 `COLOR_PRINT_RGB[code]` 会抛 `IndexError`，现有用例未覆盖 | e3-色块显示 | 若需定义越界语义，先由实现侧明确契约再补测 |
| 真实 Tk 窗口渲染 / 按钮回调 | 沿用上方报告结论：headless 下用 `object.__new__` 绕过建窗，只验纯逻辑 | e3（GUI 部分） | 有显示环境或 headless Tk 下做窗口级验收，或人工界面验收 |

