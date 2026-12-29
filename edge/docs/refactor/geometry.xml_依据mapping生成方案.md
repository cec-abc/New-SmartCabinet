# geometry.xml 依据 mapping.xml 生成方案（10 摄像头规划版）

> 本文档为配置期方案（L4 资产），只描述目标态与改造点，**本轮不写任何 `.py`、不改任何配置**。
> 代码落地需在配置期解除后，按阶段门禁另行确认。
> 依据袁总 2026-12-12 口述需求与三条拍板整理。

## 0. 需求与决策摘要

| 项 | 内容 |
| --- | --- |
| 需求 1 | `geometry.xml` 可依据 `mapping.xml` 生成一个版本（货位骨架由 mapping 驱动，不手敲） |
| 需求 2 | 按**一层两个摄像头、共 10 个摄像头**规划排布 |
| 需求 3 | 标定软件判定是否标定的口径：`ring` 的 `cx`/`cy`/`radius` **均非 0 = 已标定**，未标定的**都是 0** |
| 需求 4 | `color_Index` 的值**完全依据** `mapping.xml` 的 `colorCodes` **按顺序**（第 1 位→ring1 … 第 5 位→ring5） |
| 需求 5 | `geometry.xml` 要**结构化**（分层分组、缩进统一、无重复无空行） |
| 需求 6 | 两张表（geometry / mapping）要**对标检查** |
| 需求 7（建议） | `position` 节点加 `isCalibration` 属性表示是否标定，标定软件也取这个值判断 |

**袁总三条拍板**：① 本轮**只出方案文档**，代码等确认后再动；② 一层两镜头按**前 22 / 后 22**（05 层 20/20）分配；③ `config.ini` 采集路数**暂不动**，先只规划 `geometry.xml` 骨架。

## 1. 现状核实（动手前的事实基线）

1. **`geometry.xml` 当前是单份合法 XML，没有坏。** 原始文件 673 字节，`<?xml?>` 与 `<ringLayout>` 开合标签各 1 处，`ET.parse` 正常。基准 640×480，仅 1 路相机（`workerId=1`/`cameraIndex=1`）、仅 1 个货位 `01-01`，5 个 ring 坐标均为非 0 的实测值，`color_Index` 为 3/4/5/0/1。
   - 记录一条方法论教训：先前用 `read_file` 看到"两份重复 XML"是**显示层重复**，不是磁盘真相；判断是否损坏必须读原始字节/计数标签，不能凭一次文本渲染下结论。
2. **`mapping.xml` 是权威货位清单**：216 项（`toolId` 01-001~01-216），01~04 层各 44 个、05 层 40 个；`colorCodes` 恒 5 位，第 1 位恒 `0`、第 2 位恒 `1`、第 3~5 位取 `0~5`，`6³=216` 正好覆盖全部货位，无位数异常。
3. **标定软件当前判定"已标定"完全不看坐标**：`_refreshSummary`（`calibration_app.py:1811`）取 `len(self._calibrationRows)`，`_refreshPositionTree`（3521/3533）只看 `position` id 是否在内存行集合里；`_loadGeometryRows`（3437-3470）把 loader 读到的所有 position 无差别装入。所以按新骨架预生成 216 个全 0 position 后，界面会把它们**全部误报成"已标定"**——这正是需求 3/7 要修的核心。
4. **`isCalibration` 全仓 0 命中**；`buildGeometryXml`（1480-1482）对 `position` 只写 `id` 一个属性。
5. **标定软件界面路数上限是 8**：`CAMERA_MIN=1`/`CAMERA_MAX=8`（`calibration_app.py:96-101`），`DEFAULT_CAMERA_INDICES` 为 1~8，货位筛选（3518-3520）按该上限解析。**10 路规划下 CAM9/CAM10 的货位在界面会被过滤掉**，这是落地时必须一并改的点。

## 2. 数据契约

### 2.1 mapping.xml 规律（生成骨架的唯一数据源）

- 每行 `<item position="层-位" toolId="…" colorCodes="d1,d2,d3,d4,d5" />`。
- `colorCodes` 5 位与 5 个 ring **按下标一一对应**：`d1→ring1`、`d2→ring2` … `d5→ring5`。
- 取值域 `0~5`，与生产 loader 的 `MAX_COLOR_INDEX=5`（`ring_geometry_loader.py:47`）吻合，照抄即可，不需映射换算。

### 2.2 10 摄像头货位分配表（袁总拍板：前 22 / 后 22）

| cameraIndex = workerId | 层 | 货位范围 | 数量 |
| --- | --- | --- | --- |
| 1 | 01 | 01-01 ~ 01-22 | 22 |
| 2 | 01 | 01-23 ~ 01-44 | 22 |
| 3 | 02 | 02-01 ~ 02-22 | 22 |
| 4 | 02 | 02-23 ~ 02-44 | 22 |
| 5 | 03 | 03-01 ~ 03-22 | 22 |
| 6 | 03 | 03-23 ~ 03-44 | 22 |
| 7 | 04 | 04-01 ~ 04-22 | 22 |
| 8 | 04 | 04-23 ~ 04-44 | 22 |
| 9 | 05 | 05-01 ~ 05-20 | 20 |
| 10 | 05 | 05-21 ~ 05-40 | 20 |

合计 216，与 mapping 完全一致；44=22+22、40=20+20 均能整除，无余数。`workerId=cameraIndex` 沿用现有单摄模式推导（`calibration_app.py:1473-1477`），且 1~10 均在 loader 的 1~64 范围内（`ring_geometry_loader.py:29-35`）。

### 2.3 一个必须讲清的解耦点

`colorCodes` 是**跨层连续的 6 进制计数**（如 01-44=`0,1,1,1,1`、05-40=`0,1,5,5,5`），**不按层对齐**。因此：
- 摄像头归属**只能按 `position` 字符串的层号+序号切**（上表），**不能**从 `colorCodes` 反推层号或摄像头；
- `color_Index` 照抄 `colorCodes` 与"摄像头分配按 position"是两条独立规则，实现时不要混用。

## 3. geometry.xml 目标结构

### 3.1 元素层级（与 `buildGeometryXml` 输出结构一致）

```
ringLayout(version="1.0" referenceWidth="640" referenceHeight="480")
└── camera(workerId="N" cameraIndex="N")          # N=1~10
    └── position(id="层-位" isCalibration="0|1")   # 新增属性
        ├── roi(x1="" y1="" x2="" y2="")
        └── rings
            └── ring(index="1..5" cx="" cy="" radius="" color_Index="0..5")
```

### 3.2 `isCalibration` 与"坐标非 0"口径如何统一（需袁总确认，见 §7-1）

两个判据要一起用、保持一致：
- **生成骨架时**：`isCalibration="0"`，且该 position 下 5 个 ring 的 `cx=cy=radius=0`；但 `color_Index` 仍照抄 mapping 的 5 位色号（色号与是否标定无关，这样两表色号对标在骨架阶段就能做）。
- **标定完成时**：`isCalibration="1"`，且 5 个 ring 的 `cx`/`cy`/`radius` 全部填非 0 实测值。
- **标定软件判定**：取 `isCalibration` 为准，同时用"5 环坐标是否均非 0"做一致性校验；两者不一致时以属性为准并给出告警（具体优先级待袁总确认）。

### 3.3 结构化要求

- 根下按 `cameraIndex` 升序分组，camera 内 `position` 按层-位升序排列。
- 每个 camera 前加 XML 注释标明层号与负责区间；属性顺序统一（camera: `workerId`,`cameraIndex`；ring: `index`,`cx`,`cy`,`radius`,`color_Index`）。
- 2 空格缩进，UTF-8，LF 换行；**全文只一份 XML 声明与一个根元素**，不留重复块与尾随空行。
- 生成后必须能被 `RingGeometryLoader.load()` 直接装载通过（自检见 §8）。

### 3.4 单个未标定 position 示例（骨架态）

```xml
<!-- 第 01 层 · CAM1 · 01-01~01-22 -->
<camera workerId="1" cameraIndex="1">
  <position id="01-01" isCalibration="0">
    <roi x1="0" y1="0" x2="640" y2="480" />
    <rings>
      <ring index="1" cx="0" cy="0" radius="0" color_Index="0" />
      <ring index="2" cx="0" cy="0" radius="0" color_Index="1" />
      <ring index="3" cx="0" cy="0" radius="0" color_Index="0" />
      <ring index="4" cx="0" cy="0" radius="0" color_Index="0" />
      <ring index="5" cx="0" cy="0" radius="0" color_Index="0" />
    </rings>
  </position>
</camera>
```

## 4. 生成规则（骨架生成脚本的行为契约，本轮不实现）

1. 读 `mapping.xml`，按 §2.2 分配表把每个 `position` 归入 `cameraIndex 1~10`；出现表外 position 时报错而非丢弃。
2. 每个 position 生成 1 个 `position` 节点：`id=mapping.position`、`isCalibration="0"`。
3. `roi` 给**合法占位值**（示例用全图 `0,0,640,480`）：loader 硬性要求 `x1<x2`、`y1<y2`（`ring_geometry_loader.py:271-275`），**ROI 不能全 0**，否则 loader 抛 `EdgeError(CONFIG)`、标定软件 `_loadGeometryRows` 会直接返回空列表。
4. 5 个 ring：`index=1..5`；`cx=cy=radius=0`（未标定）；`color_Index` 取该 position `colorCodes` 的第 `index` 位。
5. 输出按 §3.3 结构化，生成后自检（§8）通过才落盘；写前备份原 `geometry.xml` 为 `.bak`。

## 5. 标定软件改造清单（本轮只登记，不动代码）

| # | 改造点 | 位置 | 说明 |
| --- | --- | --- | --- |
| 1 | 判定口径 | `_refreshSummary`:1811、`_refreshPositionTree`:3521/3533、`_loadPositionList`:3479-3481 | 改为按 `isCalibration` 判定；-全 0 坐标不再等于"已标定"。不改生产 loader，标定软件用 `ET.parse` 单独读属性（wrapper 函数） |
| 2 | 写回属性 | `buildGeometryXml`:1480-1482、`CalibrationRow`(633-647) | `position` 写 `isCalibration`；`CalibrationRow` 加 `isCalibration: bool = field(default=True)`（默认值兼容旧构造） |
| 3 | 路数上限 | `CAMERA_MAX`:99 → 10；`DEFAULT_CAMERA_INDICES`:101 随之变 1~10 | 否则 CAM9/10 货位在界面筛选、相机选择、profile 读取（849-877、3854）全部漏掉 |
| 4 | 自检跳过未标定 | `validateRows`:1382 循环开头 | `if not row.isCalibration: continue`，避免全 0 环触发"圆心重复"(1400)与"ROI 非法"(1387)；全局色表/reserved 校验(1436-1451)保留 |
| 5 | 两表对标升级 | `_checkCodeConsistency`:3099-3131 | 现只比色号，需扩展 position 全覆盖、camera 归属、`isCalibration` 状态（详见 §6） |
| 6 | 摘要一致性 | `_refreshSummary`:1816-1822 | 现只按交集比色号，不报缺集；需报出"geometry 缺 N 个 / mapping 缺 N 个" |

## 6. 两表对标检查清单（需求 6）

| 检查项 | 通过条件 |
| --- | --- |
| ① position 集合双向一致 | geometry 的 position 集合 == mapping 的 216 个，无缺无多 |
| ② `color_Index` 逐位相等 | 每个 position 的 ring1~5 `color_Index` == 该行 `colorCodes` 的 5 位 |
| ③ 摄像头归属 | 每个 position 所在 camera 符合 §2.2 分配表；workerId==cameraIndex |
| ④ 标定状态 | 上线态 position 的 `isCalibration=1` 且 5 环坐标非 0；骨架态=0 且全 0 |
| ⑤ 环几何合法性 | 已标定的 5 环圆心互异、在 ROI 内；`color_Index` 在 0~5 |
| ⑥ 全局一致性 | 版本 1.0、基准尺寸、reserved 色、色表区间无冲突 |

## 7. 冲突、风险与待袁总确认

1. **【需确认】`isCalibration` 与坐标口径优先级**：方案默认"属性为准 + 坐标一致性校验"，两者冲突时告警。请袁总确认冲突时以谁为准、是否允许人工强制改属性。
2. **【硬约束，非选择题】ROI 不能全 0**：袁总说"未标定的都是 0"，只能用于 ring 的 `cx/cy/radius`；`roi` 必须给合法占位矩形（loader 与标定软件双重强制），否则文件连装载都过不了。已按全图占位写入 §4-3。
3. **【风险】生产引擎会误报**：`color_ring_engine.py:168` 用 loader 消费全部 position，`infer`(189-193) 不跳过任何货位；全 0 环半径→核心像素为空→返回空位色→216 货位全判 `missing`。**本轮只规划骨架，骨架严禁进入生产识别目录**；上线前必须全部标定替换。识别侧按 `isCalibration` 跳过列为后续阶段待办，不在本轮范围。
4. **【现状依赖】`config.ini` 暂不动**：当前采集只有 `camera_indices=1,2`（2 路单摄），10 路 geometry 是**规划态**，与现有采集不对应；采集层扩到 10 路另行推进。
5. **【待核】色号语义**：`colorCodes` 前两位恒 0/1 是 6 进制高位，与现场贴纸的 5 位编号是否一致、环序方向是否镜像，属既有未决项（见项目记忆色号权威裁决），本方案只做"照抄"，不擅自改语义。

## 8. 落地步骤与验收清单（解除配置期禁令后执行）

1. 新增生成脚本（建议 `edge/tools/config_manage/generate_geometry_from_mapping.py`），按 §4 生成并自检。
2. 按 §5 改造标定软件 6 处；按 §6 扩展对标检查。
3. 生成 216 position / 10 camera 的骨架，跑 `RingGeometryLoader.load()` 必须一次通过。
4. 验收项逐条举证：
   - [ ] `geometry.xml` 单份合法 XML，`ET.parse` 通过；camera 10 个、position 216 个
   - [ ] 每个 position 的 `color_Index` 与 mapping `colorCodes` 逐位相等（216/216）
   - [ ] 未标定 position：`isCalibration=0` 且 5 环 `cx=cy=radius=0`
   - [ ] §6 六项对标检查全绿
   - [ ] 标定软件界面能列出 CAM1~CAM10 全部货位，`isCalibration=0` 的显示"未标定"
   - [ ] 标定软件自检跳过未标定 position 不报错；标定一个后属性写回 1、坐标非 0
   - [ ] `ruff`/`mypy`/`pytest` 通过，生产 loader 单测不加豁免
5. 全程不改 `config.ini`、不改生产识别引擎；骨架文件与生产文件分离存放。

## 9. 影响面与明确不改动项

- **改**：`edge/config/geometry.xml`（重生成）、`edge/tools/config_manage/calibration_app.py`（6 处）、新增生成脚本、相应单测。
- **不改**：`edge/config/mapping.xml`（只读数据源）、`edge/config/config.ini`（袁总拍板）、`edge/infra/ring_geometry_loader.py`（生产契约，骨架字段兼容）、生产识别引擎（本轮只规划）。
- 落地后按项目铁律主动提醒袁总是否需要同步 SRS / SDD / SPS / 测试规程 / 新人维护手册；未经确认不擅改在审文档。

## 10. 本轮落地结果（2026-12-12，代码实施已完成）

> 本节记录已落地的事实与验证结果，不改写上文的目标态定义。

**已落地的文件**：

| 文件 | 状态 | 说明 |
| --- | --- | --- |
| `edge/tools/config_manage/generate_geometry_from_mapping.py` | 新增 | 生成脚本，复用 MappingLoader/RingGeometryLoader，支持 `--output`/`--dry-run`，写前 `.bak` 备份 + 自检失败回滚 |
| `edge/tools/config_manage/calibration_app.py` | 改 6 处 | CAMERA_MAX→10、CalibrationRow 加 isCalibration、写回属性、readCalibrationFlags 判定、validateRows 跳过未标定、两表对标升级 |
| `edge/tests/unit/test_stage_e3_geometry_skeleton.py` | 新增 | 10 个用例，覆盖方案 7 项覆盖要求 |
| `edge/docs/refactor/geometry_skeleton/geometry.xml` | 新增（骨架产物） | 216 position / 10 camera / 全 isCalibration=0 / 全环坐标 0；按 §7-3 与生产文件**分离存放** |

**关键决策落地**：曾一度把骨架直接写到生产路径 `edge/config/geometry.xml`，随即发现问题并**恢复生产文件为原始 673 字节单货位态**（原始内容备份在 `edge/config/geometry.xml.bak`），骨架改存规划目录。这样遵守了 §7-3"骨架严禁进入生产识别目录"——否则生产引擎会把 216 个全 0 货位全判 missing。

**验证结果**：
- 生成脚本 dry-run 与实生成均输出：216 position、10 camera、各层 44/44/44/44/40。
- 新增 `test_stage_e3_geometry_skeleton.py`：**10 passed / 0 failed**。
- 三个改动文件 `ruff check`：**All checks passed**。
- 骨架文件字节级核对：`<?xml?>`×1、`<ringLayout>`×1、10 camera（workerId 1~10）、216 position、全 `isCalibration=0`、全环 cx/cy/radius=0、每镜头 22/22/22/22/22/22/22/22/20/20。
- 生产 `geometry.xml` 保持 673 字节原始态，不含 isCalibration。

**全量单测中的 9 个失败属既存问题，与本轮改动无关**：`test_stage_e_ring_config.py`/`test_stage_e_ring_engine.py`/`test_stage_e3_color_*` 等用例断言生产 `geometry.xml` 应有 5 个货位（开工前实测断言 `1 == 5`），而该文件开工前就只有 1 个货位（`01-01`）。对照实验：恢复生产文件到原始态后这 9 个失败仍在，证明非本轮引入。归属：e3 历史遗留（生产 geometry 货位数与测试基准不一致）。骨架落生产后这些断言变为 `10 == 1` / `0 == 5`（新目标态与旧基准冲突），属同一批测试基准问题，需另行拍板测试基准如何更新。

## 11. 骨架正式落生产 + 引擎门禁（2026-12-12 袁总追加裁决）

**袁总裁决**：① `isCalibration` 与坐标冲突时**以属性为准**（§7-1 定案）；② `geometry.xml` 正式生成到生产路径。

**落地动作**：
- `edge/config/geometry.xml` 已由 673 字节单货位**正式替换为** 216 货位 / 10 镜头骨架（103695 字节）；原始 1 货位版本备份在 `edge/config/geometry.xml.bak`，可回滚。
- 配套改造（解锁"骨架进生产不误判"）：
  - `edge/infra/ring_geometry_loader.py`：`PositionGeometry` 加可选字段 `isCalibration: bool = True`；新增 `parseAttrBool`；`buildPosition` 读属性。**老 XML 无属性默认 True，完全兼容。**
  - `edge/modules/recognition/color_ring_engine.py`：`infer` 与 `recognizeFrameByWorker` 两个入口遍历 position 时跳过 `isCalibration=False`。骨架态 216 货位全跳过，识别结果为空、不误报 missing。
  - 新增 `edge/tests/unit/test_stage_e3_skeleton_gate.py`：8 个用例覆盖属性解析、老文件兼容、双入口跳过、骨架端到端门禁（识别结果为空）。

**验证（2026-12-12 实测留档）**：
- 新增 18 个测试（骨架 10 + 门禁 8）：`18 passed / 0 failed`，耗时 0.99s。
- 改动 6 文件 `ruff check`：`All checks passed!`。
- 全量单测：`9 failed / 364 passed / 8 skipped / 1 warning`（9 个失败即为上节所述既存测试基准问题，骨架落生产后断言从 `1 == 5` 变为 `10 == 1` / `0 == 5`）。
- 生产文件字节级核对：103695 字节、`<?xml?>`×1、10 camera、216 position、全 `isCalibration=0`；`.bak` 为原始 673 字节。

**必须知悉的运行态后果**：生产 `geometry.xml` 现为骨架，全部货位未标定，识别引擎按门禁**不会输出任何识别结果**——这是"属性为准 + 未标定跳过"的正确行为，但真机可用前必须由标定软件逐货位完成标定（属性写 1、坐标非 0）。标定前的空识别结果**不是故障**。
