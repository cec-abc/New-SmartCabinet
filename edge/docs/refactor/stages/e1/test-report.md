# e1 / e2 / e3 阶段共用测试报告

> 本文件按用户本轮指令落盘在 `stages/e1/test-report.md`，**同时覆盖 e1、e2、e3 三阶段全部验收项**，为三阶段共用报告，不替代 `e2` / `e3` 各自目录（当前为空）下的独立归档。
> 验收项措辞来源：用户 2026-12-07 批准新增 e1/e2/e3 三阶段并登记于 `CODEBUDDY.md` / `stage-catalog.md` / `STAGE-STATE.md` / `decisions.md` D-21；本表按 e1-1/e1-2/e1-3、e2-1/e2-2、e3-1 编号登记，事实口径与 `stages/e1/spec-digest.md`（三阶段共用签名契约）§2 三表 schema、真值表、待确认项对齐。
> 本轮经历两轮修复后全部转绿：① implementer 按独立审核重写 `color_ring_engine.py`（删除候选字段兼容层，强类型直接对接 e1 loader），engine 测试断言同步更新；② e3 几何 XML 断言由旧 schema 同步为 `ringLayout`/`camera`/`position`/`roi`/`rings`/`ring`。未改被测代码来迁就测试、未删用例、未加跳过标记。
> 结论：本阶段 44 个用例全部通过（44 passed / 0 failed）；全量回归 `edge/tests` 为 **362 passed / 23 skipped / 0 failed**。P0-3 口径（全 10→missing）已由 `testAllEmptyReturnsMissingWithZeroConfidence` 覆盖并全绿。

## ① 验收项 → 用例对照表

| 验收项编号 | 验收项 | 对应用例名 | 覆盖结论 |
| --- | --- | --- | --- |
| e1-1 | 三个 loader 正常加载 | `testPaletteLoaderLoadsTenColorsAndReserved`、`testGeometryLoaderLoadsCamerasAndFiveRings`、`testMappingLoaderLoadsItemsAndFindsByPosition`、`testThreeLoadersAcceptTempXmlTables` | 覆盖：生产配置与临时 XML 两条入口均通过 |
| e1-2 | 缺文件 Fail-Fast；位置格式 A-01-01 必须被拒；重复 position 被拒；colorCodes 非 5 个被拒；NaN/inf 被拒（D-19） | `testLoadersFailFastOnMissingFile`、`testGeometryRejectsAPrefixPosition`、`testMappingRejectsAPrefixPosition`、`testMappingRejectsDuplicatePosition`、`testMappingRejectsFourColorCodes`、`testPaletteRejectsNanHsvBound`、`testPaletteRejectsInfHsvBound`、`testMappingRejectsNanColorCode`、`testMappingRejectsInfColorCode`、`testGeometryRejectsInfRingCenter` | 覆盖：10 个用例全部断言 `ErrorCode.CONFIG` |
| e1-3 | 三表校验（十色+reserved、5 环序号唯一、ROI 合法、色号 0~9） | `testPaletteRequiresTenColorsAndReserved`、`testPaletteRejectsDuplicateColorId`、`testGeometryRejectsFourRings`、`testGeometryRejectsDuplicateRingIndex`、`testGeometryRejectsInvalidRoi`、`testMappingRejectsOutOfRangeColorCode` | 覆盖：6 类结构/取值错误全部 Fail-Fast |
| e2-1 | 判定真值表全覆盖；`buildRingAckItem` 恰好 4 键且键名为英文 snake_case | `testAllEmptyReturnsMissingWithZeroConfidence`、`testExactMatchReturnsNoneWithFullConfidence`、`testValidMismatchReturnsMisplacedWithMatchRatio`、`testNoneInActualReturnsLowConfidence`、`testWrongLengthReturnsLowConfidence`、`testOutOfRangeCodeReturnsLowConfidence`、`testBelowThresholdReturnsLowConfidenceWithRealRatio`、`testNonFiniteThresholdReturnsLowConfidence`、`testCustomEmptyColorIdReturnsMissing`、`testBuildRingAckItemHasExactlyFourSnakeCaseKeys`、`testBuildRingAckItemClampsConfidence` | 覆盖：11 个用例，五条真值表分支 + 边界 + 四键组帧均通过；全 10→missing 口径本轮维持不变 |
| e2-2 | 引擎用合成 JPEG 图跑通 | `testLoadModelAcceptsThreeTempXmlTables`、`testLoadModelFailsFastOnMissingTable`、`testRecognizeFrameByWorkerWithRealLoadedGeometry`、`testRecognizeFrameByWorkerEmitsFourKeyItemsForAllPositions`、`testInferReturnsDetectionItemsWithRingCodes`、`testRecognizeFrameByWorkerRejectsNonPositiveWorkerId` | 覆盖：6 个用例全部通过（真实 e1 loader 几何直接对接，已移除旧 `GeometryByWorkerStub` 替身） |
| e3-1 | `calibration_app` 纯函数（`normalizePosition` / `validateRows` / `buildGeometryXml`），不启动 GUI | `testNormalizePositionStripsPrefix`、`testNormalizePositionRejectsBadFormat`、`testValidateRowsPassesWithConsistentCalibration`、`testValidateRowsRejectsEmptyAndDuplicatePosition`、`testValidateRowsRejectsBadRings`、`testValidateRowsRejectsBadColors`、`testBuildGeometryXmlOutputsExpectedStructure` | 覆盖：7 个用例全部通过，几何 XML 断言已同步为 e1 loader 的新 schema（根 `ringLayout`、`camera`/`position`/`roi`/`rings`/`ring`） |

## ② 使用了哪些 Fake、各自模拟什么边界

| Fake 名称 | 对应接口 | 模拟的边界 / 异常 | 为何本阶段需要 |
| --- | --- | --- | --- |
| 临时三表 XML（`tmp_path` fixture，非 Fake 类） | `ColorPaletteLoader.load` / `RingGeometryLoader.load` / `MappingLoader.load` 的文件入参 | 缺文件、A- 前缀货位、重复 position、4 个 colorCodes、nan/inf、缺色/缺 reserved、4 环、重复环序号、非法 ROI、色号 10 | 三个 loader 的 Fail-Fast 边界必须靠真实文件解析触发，无法用内存桩替代 |
| 合成纯红 JPEG（`numpy` + `cv2.imencode`，非 Fake 类） | `FrameImage`（JPEG 字节） | BGR `(0,0,255)` → HSV `(0,255,255)`，映射调色板 0 号红卡 | 引擎需真实解码与 HSV 采样，避免 mock `cv2` 掩盖采样路径 |
| 既有 `FakeLogger` / `FakeConfig` 等 | — | 本阶段未使用 | 被测对象不涉及接口变更，既有 Fake 契约一致性由 `contract` 测试守卫，本阶段未改任何 Fake 文件 |
| 原 `GeometryByWorkerStub` / `_adaptedGeometry`（测试内私有） | 非 `edge/interfaces/` 契约接口 | 旧引擎候选字段口径的字典替身 | **本轮已移除**：implementer 重写后引擎强类型对接 e1 loader 的 `RingGeometry` dataclass，`_geometry` 字段与 `CameraGeometry` 均为真实类型；替身注入点 `_ringGeometry` 已不存在，故删除替身及相关用例，改由真实 loader 产物直接驱动 |

## ③ 用例表

> 前缀 `cfg` = `test_stage_e_ring_config.py`，`dec` = `test_stage_e_ring_decision.py`，`eng` = `test_stage_e_ring_engine.py`。「实际」列填断言命中的具体值或 pytest 原文片段。

| 用例名 | 输入 | 预期 | 实际 | 结论 |
| --- | --- | --- | --- | --- |
| cfg::testPaletteLoaderLoadsTenColorsAndReserved | 生产 `color_palette.xml` | 1.0/HSV/10 色/reserved=10/红=0/黑=7 | `version='1.0'; len=10; colorOf(0,255,255)=0; colorOf(0,0,0)=7; is10(10)=True` | 通过 |
| cfg::testGeometryLoaderLoadsCamerasAndFiveRings | 生产 `geometry.xml` | 640x480/1 相机/5 货位/每货位 5 环 | `referenceWidth=640; len(positions)=5; indices=(1,2,3,4,5); cx=80.0` | 通过 |
| cfg::testMappingLoaderLoadsItemsAndFindsByPosition | 生产 `mapping.xml` | 5 条映射/01-01 命中 | `len=5; toolId='C01-T0007'; colorCodes=(0,1,0,0,5); byPosition('99-99')=None` | 通过 |
| cfg::testThreeLoadersAcceptTempXmlTables | 临时三表 XML | 同批装载成功 | `colorOf=0; referenceWidth=640; colorCodes=(0,1,2,3,4)` | 通过 |
| cfg::testLoadersFailFastOnMissingFile | 三个 loader + 不存在路径 | 3 次 CONFIG | `3 × ErrorCode.CONFIG` | 通过 |
| cfg::testGeometryRejectsAPrefixPosition | `id="A-01-01"` | CONFIG | `ErrorCode.CONFIG` | 通过 |
| cfg::testMappingRejectsAPrefixPosition | `position="A-01-01"` | CONFIG | `ErrorCode.CONFIG` | 通过 |
| cfg::testMappingRejectsDuplicatePosition | 两条相同 `01-01` | CONFIG | `ErrorCode.CONFIG` | 通过 |
| cfg::testMappingRejectsFourColorCodes | `colorCodes="0,1,2,3"` | CONFIG | `ErrorCode.CONFIG` | 通过 |
| cfg::testPaletteRejectsNanHsvBound | `hMin="nan"` | CONFIG（D-19） | `ErrorCode.CONFIG` | 通过 |
| cfg::testPaletteRejectsInfHsvBound | `hMin="inf"` | CONFIG（D-19） | `ErrorCode.CONFIG` | 通过 |
| cfg::testMappingRejectsNanColorCode | `0,1,nan,3,4` | CONFIG（D-19） | `ErrorCode.CONFIG` | 通过 |
| cfg::testMappingRejectsInfColorCode | `0,1,inf,3,4` | CONFIG（D-19） | `ErrorCode.CONFIG` | 通过 |
| cfg::testGeometryRejectsInfRingCenter | `cx="inf"` | CONFIG（D-19） | `ErrorCode.CONFIG` | 通过 |
| cfg::testPaletteRequiresTenColorsAndReserved | 缺 id=5；缺 reserved | 两次 CONFIG | `2 × ErrorCode.CONFIG` | 通过 |
| cfg::testPaletteRejectsDuplicateColorId | 重复 `id="0"` | CONFIG | `ErrorCode.CONFIG` | 通过 |
| cfg::testGeometryRejectsFourRings | 4 个 ring | CONFIG | `ErrorCode.CONFIG` | 通过 |
| cfg::testGeometryRejectsDuplicateRingIndex | 序号 `1,1,3,4,5` | CONFIG | `ErrorCode.CONFIG` | 通过 |
| cfg::testGeometryRejectsInvalidRoi | `x1=x2=100` | CONFIG | `ErrorCode.CONFIG` | 通过 |
| cfg::testMappingRejectsOutOfRangeColorCode | `0,1,10,3,4` | CONFIG | `ErrorCode.CONFIG` | 通过 |
| cfg::testNormalizePositionStripsPrefix | `A-01-01` / ` 01-05 ` / `A-02-08` | `01-01`/`01-05`/`02-08` | `'01-01'; '01-05'; '02-08'` | 通过 |
| cfg::testNormalizePositionRejectsBadFormat | `A-1-1`、`01-01-01`、`A-A-01-01` | 3 次 CONFIG | `3 × ErrorCode.CONFIG` | 通过 |
| cfg::testValidateRowsPassesWithConsistentCalibration | 合法 row + 0~4 已标定颜色表 | 自检不抛、数据不变 | `position='01-01'; len(rings)=5` | 通过 |
| cfg::testValidateRowsRejectsEmptyAndDuplicatePosition | 空清单；两条同货位 | 2 次 CONFIG | `2 × ErrorCode.CONFIG` | 通过 |
| cfg::testValidateRowsRejectsBadRings | 序号重复；圆心重复；圆心越 ROI | 3 次 CONFIG | `3 × ErrorCode.CONFIG` | 通过 |
| cfg::testValidateRowsRejectsBadColors | 色号 10；区间冲突；reserved 被标定 | 3 次 CONFIG | `3 × ErrorCode.CONFIG` | 通过 |
| cfg::testBuildGeometryXmlOutputsExpectedStructure | 2 条标定记录 | 新 schema：根 `ringLayout`、`camera`/`position`/`roi`/`rings`/`ring`、`workerId`/`cameraIndex`/`id`/`x1..y2`/`index,cx,cy,radius` | `root.tag='ringLayout'; version='1.0'; workerId='1'; position ids=['01-01','01-02']; ring indices=['1'..'5']; cx='30'; radius='6'` | 通过 |
| dec::testAllEmptyReturnsMissingWithZeroConfidence | `(10,10,10,10,10)` vs `(1,2,3,4,5)` | missing / 0.0 | `ClassifyResult('missing', 0.0)` | 通过 |
| dec::testExactMatchReturnsNoneWithFullConfidence | `(1,2,3,4,5)` vs 自身 | none / 1.0 | `ClassifyResult('none', 1.0)` | 通过 |
| dec::testValidMismatchReturnsMisplacedWithMatchRatio | 5 组匹配数 4/3/2/1/0 | misplaced / 0.8/0.6/0.4/0.2/0.0 | `5 × ('misplaced', 对应比值)` | 通过 |
| dec::testNoneInActualReturnsLowConfidence | `(1,None,3,4,5)` | low_confidence / 0.0 | `('low_confidence', 0.0)` | 通过 |
| dec::testWrongLengthReturnsLowConfidence | 实际长度 4/6；期望长度 4 | 3 次 low_confidence / 0.0 | `3 × ('low_confidence', 0.0)` | 通过 |
| dec::testOutOfRangeCodeReturnsLowConfidence | 末位 `11` / `-1` | 2 次 low_confidence / 0.0 | `2 × ('low_confidence', 0.0)` | 通过 |
| dec::testBelowThresholdReturnsLowConfidenceWithRealRatio | 4/5 匹配、门槛 0.9 | low_confidence / 0.8 | `('low_confidence', 0.8)` | 通过 |
| dec::testNonFiniteThresholdReturnsLowConfidence | `nan` / `inf` 门槛 | 2 次 low_confidence / 0.0 | `2 × ('low_confidence', 0.0); isfinite=True` | 通过 |
| dec::testCustomEmptyColorIdReturnsMissing | `emptyColorId=99`，五码全 99 | missing / 0.0 | `('missing', 0.0)` | 通过 |
| dec::testBuildRingAckItemHasExactlyFourSnakeCaseKeys | misplaced / 0.8 | 恰好 4 键 snake_case | `{'position','tool_id','confidence','alert_type'}`；整字典等于 `{'01-01','C01-T0007',0.8,'misplaced'}` | 通过 |
| dec::testBuildRingAckItemClampsConfidence | `2.0/-1.0/inf/1` | `1.0/0.0/0.0/1.0` 且为 float | `4 × 具体值; isinstance(confidence, float)=True` | 通过 |
| eng::testLoadModelAcceptsThreeTempXmlTables | 临时三表；未装载态调用 + 装载后取字段 | 未装载抛 CONFIG；装载后 `_loaded=True`、字段强类型可取 | `ErrorCode.CONFIG; _loaded=True; palette.colorOf(0,255,255)=0; toolId='C01-T0007'; referenceWidth=640` | 通过 |
| eng::testLoadModelFailsFastOnMissingTable | 删除 `mapping.xml` | CONFIG | `ErrorCode.CONFIG` | 通过 |
| eng::testRecognizeFrameByWorkerWithRealLoadedGeometry | 真实 e1 loader 几何 + 合成红图，`workerId=1`(int) | 5 条目、首条 `none`/1.0 | `len=5; items[0]={'position':'01-01','tool_id':'C01-T0007','confidence':1.0,'alert_type':'none'}` | 通过 |
| eng::testRecognizeFrameByWorkerEmitsFourKeyItemsForAllPositions | 真实 e1 loader 几何 + 合成红图，`workerId=1`(int) | 5 条目、键集精确、五货位齐全 | `len=5; keys={'position','tool_id','confidence','alert_type'}; positions=['01-01','01-02','01-03','01-04','01-05']` | 通过 |
| eng::testInferReturnsDetectionItemsWithRingCodes | 真实 e1 loader 几何 + 合成红图 | 5 检测项带内部字段；box 为缩放后 ROI 四角点 | `ringCodes=(0,0,0,0,0); expectedCodes=(0,0,0,0,0); alertType='none'; confidence=1.0; box=[40.0,40.0,200.0,200.0]` | 通过 |
| eng::testRecognizeFrameByWorkerRejectsNonPositiveWorkerId | `workerId=0`(int) | CONFIG | `ErrorCode.CONFIG` | 通过 |

## ④ 可复现的完整运行命令与运行环境

- 命令（工作目录 `d:\CFDZ\BYJSJ\New-SmartCabinet\edge`，`cmd.exe`）：
  - `python -m pytest tests/unit/test_stage_e_ring_config.py tests/unit/test_stage_e_ring_decision.py tests/unit/test_stage_e_ring_engine.py -q`
  - `python -m pytest tests/unit/test_stage_e_ring_config.py tests/unit/test_stage_e_ring_decision.py tests/unit/test_stage_e_ring_engine.py --collect-only -q -p no:cacheprovider`
  - 从工作区根 `d:\CFDZ\BYJSJ\New-SmartCabinet` 执行：`python -m ruff check --config edge/pyproject.toml edge/tests/unit/test_stage_e_ring_config.py edge/tests/unit/test_stage_e_ring_decision.py edge/tests/unit/test_stage_e_ring_engine.py`
  - 从工作区根执行：`python -m mypy --config-file edge/pyproject.toml --no-incremental edge/tests/unit/test_stage_e_ring_config.py edge/tests/unit/test_stage_e_ring_decision.py edge/tests/unit/test_stage_e_ring_engine.py`
- 环境：OS `Windows`（win32）；解释器 `D:\Anaconda3\python.exe`（全局，非 venv），Python 3.9.7；pytest 6.2.4 / ruff 0.17.5 / mypy 1.19.1；opencv-python `cv2` 4.13.0、numpy 2.0.2；配置 `edge/pyproject.toml`（mypy 目标 py39 strict）。
- 真实输出（两轮修复后末次复跑）：
  - 本阶段三文件：`python -m pytest edge/tests/unit/test_stage_e_ring_config.py edge/tests/unit/test_stage_e_ring_decision.py edge/tests/unit/test_stage_e_ring_engine.py -q` → `44 passed, 1 warning in 1.12s`（退出码 0）。
  - 全量回归：`python -m pytest edge/tests -q` → `362 passed, 23 skipped, 1 warning in 22.74s`（退出码 0）。
  - collect-only：`44 tests collected in 0.22s`（退出码 0）。
  - ruff：`All checks passed!`（退出码 0）。
  - mypy：`Found 18 errors in 2 files (checked 3 source files)`（退出码 1）——18 条**全部**在被测实现文件 `color_ring_engine.py`（2 条 `unused-ignore`）与 `calibration_app.py`（16 条 `ndarray` 泛型 / `curselection` 无类型），**新增三个测试文件自身 0 错误**；不在本轮白名单，未修。
- 前置条件：无端口、设备或数据库占用；合成 JPEG 由 numpy+cv2 本地生成；e3 纯函数不启动 GUI；`pytest.importorskip("cv2"/"numpy")` 已就位，本机两者可用故未触发跳过；唯一 warning 为 pytest 6.2.4 不识别 `pyproject.toml` 的 `pythonpath` 项，不影响收集与执行。

## ⑤ 汇总

| 通过 | 失败 | 跳过 | 总耗时 | 覆盖率 |
| --- | --- | --- | --- | --- |
| 44（本阶段）/ 362（全量） | 0 | 0（本阶段）/ 23（全量） | 1.12s / 22.74s | 按既有裁决不引入覆盖率采集 |

- e3 几何 XML 断言 `cfg::testBuildGeometryXmlOutputsExpectedStructure` 已由旧 schema 同步为 `ringLayout`/`camera`/`position`/`roi`/`rings`/`ring`，与 `buildGeometryXml` 现实现一致，本轮转绿。
- e2-2 引擎测试 6 个用例本轮全部转绿：旧字段断言 `_isLoaded`/`_colorPalette`/`_ringMapping`/`_ringGeometry` 改为 `_loaded`/`_palette`/`_mapping`/`_geometry`；box 由旧环包围盒改为缩放后 ROI 四角点 `[40.0,40.0,200.0,200.0]`；`recognizeFrameByWorker` 的 `workerId` 改为 int；删除失效的 `GeometryByWorkerStub` 字典替身。
- P0-3 口径：`_sampleOneRing` 无匹配色号归 10、`classifyRingCode` 全 10→missing，decision 测试 `testAllEmptyReturnsMissingWithZeroConfidence` 断言维持 missing 且通过，无需改断言。
- 工具链：ruff 全绿；mypy 对新增测试文件零告警；被测实现文件 18 条 strict 告警与 config schema 断言过时一并上报主 agent。
- 测试侧自查：`assert True` / `assert x` / `assert result is not None` 零命中；每个测试函数上方均有对应验收项编号注释；断言均为具体值、类型或 `ErrorCode` 枚举码。

## ⑥ 本阶段未覆盖项及原因

| 未覆盖的验收项 / 分支 | 原因 | 归属阶段 | 补测计划 |
| --- | --- | --- | --- |
| e2-2 真机 HSV 标定后的多色 / 黑底 / 灰白边界识别 | 引擎用例只喂合成纯红 JPEG（H=0/S=255/V=255），未覆盖现场多色、无环黑底、边界色与 JPEG 压缩噪声 | e3 现场标定 | 现场按标定产物补合成多色与边界色 JPEG 用例，并附真机截图证据 |
| e3 `CalibrationApp` GUI 交互与真实取帧 | 本轮只测 `normalizePosition` / `validateRows` / `buildGeometryXml` 纯函数，未实例化窗口、未点击框选/点选、未调用 `openCamera` / `readFrame`；headless 环境无法验证 tkinter 主循环与摄像头占用 | e3 现场验收 | 现场人工操作核对相机选择、ROI 框选、5 圆心点选、导出确认与生产程序停止提示 |
| e3 上位机联调与 e1 `mapping_sync_req/ack` 协议 | 本轮测试范围按用户指令限定为三个 loader + 三表校验 + 判定 + 引擎 + 标定纯函数；TCP `mapping_sync` 下发、`request_id` 幂等、`table_version` 维护未纳入 | e1 原范围 / 现场联调 | 与上位机现场联调取证，另补协议层用例 |
| 工具摆放朝向与空位视觉口径 | `spec-digest.md` §5 待确认：环序与空军编号 5 位数字的对应方向、黑底读不出是否统一归 `10`，未确认前不得做镜像/旋转推断 | e3 现场 | 现场确认后补方向映射与空位口径用例 |
| 被测实现文件 mypy strict 告警 18 条 | `color_ring_engine.py` 2 条 `unused-ignore`、`calibration_app.py` 16 条 `ndarray` 泛型 / `curselection` 无类型，均在被测实现文件而非测试白名单内，测试官不得改被测代码 | `implementer` | 由实现方在白名单内补齐类型标注后复跑 mypy，目标 `Success: no issues found` |
