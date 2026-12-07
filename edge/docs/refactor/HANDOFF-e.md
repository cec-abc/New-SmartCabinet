# HANDOFF-e — 色环识别改造（e1 / e2 / e3 共用）

- **阶段**：e1 / e2 / e3（共 15 个阶段中的新增三阶段，独立推进）
- **日期**：2026-12-07
- **状态**：待用户 review 签字（三阶段均为 `in_progress`，未推进 `done`）
- **移交方**：助手 + 多 agent 协同（stage-opener / contract-guard / spec-reader / implementer / test-writer / 独立审核）
- **接收方**：用户本人 review；下一阶段开工（`stage-opener`）

## 1. 开工依据

- 用户确认记录：2026-12-07「批准，e1 独立推进」+「把今天方案里所有的事情都做完，包括标定软件，中间不用我决策」；阶段定义 diff 已批准并落地。
- 适用权威：CODEBUDDY.md §2/§4（15 阶段）；规则 01~04；decisions.md D-04/D-05 限定修订 + D-21 新裁决。
- 本阶段 spec 资料：`stages/e1/spec-digest.md`（三阶段共用签名契约，5 节）；无新增 `edge/docs/spec/**` 原文（L2 未改）。
- 上一阶段 handoff：`stages/dplus/handoff.md`（dplus 仍 in_progress，本批独立推进不依赖其签字）。
- 现有代码判定：色环改造为新增能力，YOLO 链路原样保留为休眠模式，两者双轨隔离。

## 2. 交付文件与必交物

| 文件 | 操作 | 对应验收项 | 说明 |
| --- | --- | --- | --- |
| `edge/infra/color_palette_loader.py` | 新增 | e1-1/e1-3 | 颜色码本 0~9 + 10 空位，Fail-Fast |
| `edge/infra/ring_geometry_loader.py` | 新增 | e1-2/e1-3 | 相机→位置→ROI→5 环，位置 `^\d{2}-\d{2}$` |
| `edge/infra/mapping_loader.py` | 新增 | e1-3 | 位置→toolId→colorCodes，重复/非法 Fail-Fast |
| `edge/config/{color_palette,geometry,mapping}.xml` | 新增 | e1-1~e1-3 | 位置 01-01~01-05，去 A-，对齐数据库/上位机 |
| `edge/modules/tcp/tcp_comm.py` | 修改 | e1-4 | 出网白名单加 `mapping_sync_ack` |
| `edge/app_init.py` | 修改 | e1-4/e2-2 | mapping_sync 幂等落盘+回执；algorithm 算法切换 |
| `edge/config/config.ini` | 修改 | e2-2 | 新键 `algorithm` / `color_ring_config_dir` |
| `edge/modules/recognition/color_ring_decision.py` | 新增 | e2-1 | 真值表纯函数 + 四键组帧 |
| `edge/modules/recognition/color_ring_engine.py` | 新增 | e2-2 | 强类型对接 e1 loader + HSV 采样 |
| `edge/tools/config_manage/{__init__,calibration_app}.py` | 新增 | e3-1 | 8 路标定软件，XML 导出自检 |
| `edge/tests/unit/test_stage_e_ring_*.py`（3 个） | 新增 | 全部 | 44 用例 |
| CODEBUDDY.md / stage-catalog.md / STAGE-STATE.md / decisions.md | 修改 | — | 阶段定义 + D-21 登记（用户已批准） |
| `edge/README.md` / `edge/config/README.md` | 修改 | — | 配置键文档同步 |

- 必交物：`stages/e1/spec-digest.md` 存在（5 节）；`stages/e1/test-report.md` 六节齐备。
- 范围外文件：L1 契约层零改动；`edge/docs/spec/**` 原文与 PNG 零改动；旧 `roi_binding.csv` / YOLO 引擎原样保留。
- 遗留 TODO 及归属：真机 HSV 标定值 → e3 现场；p95<1s 端到端埋点举证 → e3 现场；上位机联调取证 → 现场。

## 3. 验收项逐条证据

| 编号 | 验收项 | 证据 | 举证结果 |
| --- | --- | --- | --- |
| e1-1 | 三表装载 + 码本 0~9+10 | `test_stage_e_ring_config.py` 4 例；`44 passed` | 通过 |
| e1-2 | Fail-Fast（缺文件/A- 前缀/重复/4 码/nan/inf） | 同文件 10 例全断言 `ErrorCode.CONFIG` | 通过 |
| e1-3 | 结构校验（十色+reserved/5 环唯一/ROI/色号） | 同文件 6 例 | 通过 |
| e1-4 | mapping_sync 幂等落盘+回执 | `app_init.py handleMappingSync` + 独立审核 §5 复核 + 全量测试 | 通过（现场联调待取证） |
| e2-1 | 真值表 5 分支 + 四键组帧 | `test_stage_e_ring_decision.py` 11 例 | 通过 |
| e2-2 | 引擎合成图跑通 + 算法双向可切 | `test_stage_e_ring_engine.py` 6 例 + `buildRecognitionEngine` | 通过 |
| e3-1 | 标定软件纯函数 + 导出 schema | `test_stage_e_ring_config.py` e3-1 7 例 + `verifyWithProductionLoaders` | 通过（GUI 未实跑） |
| 全量 | 回归无破坏 | `python -m pytest edge/tests -q` → `362 passed, 23 skipped, 0 failed` | 通过 |

## 4. 工具链结果

- pytest：本阶段 44 passed / 0 failed（1.12s）；全量 362 passed / 23 skipped / 0 failed（22.74s）。
- ruff：新增 e 阶段文件 `All checks passed!`；全库存量告警仅在既有 lab / 既有测试文件，非本批引入。
- mypy：新增测试文件自身 0 错误；被测实现文件 18 条 strict 告警（cv2/ndarray 可选依赖类型）如实登记在 test-report ⑥，未阻断。

## 5. 契约与裁决落实

- L1 契约层：零自动变更（git 只读核验，相对基线 7a73268）。
- D-04/D-05：仅色环模式修订（XML 三表 + 单路原图坐标），旧 CSV/YOLO 休眠链路未改。
- D-06：线上帧 snake_case（mapping_sync_ack 字段与 checker 镜像同步）。
- D-19：所有新 loader/引擎数值先 `math.isfinite` 再范围。
- D-20：未恢复 EventCache / seq 去重；mapping 幂等按 request_id。
- D-21：已登记（XML 三表 + 去 A- + mapping_sync 幂等）。

## 6. 已知限制与待办

1. 真机 HSV 色卡未现场标定，`color_palette.xml` 为合理初值（文件内已注明）。
2. 标定软件 GUI 未实跑（headless），`verifyWithProductionLoaders` 已在导出前实测通过。
3. 上位机 `mapping_sync_req/ack` 现场联调未做（协议层幂等/落盘逻辑已单测与审核复核）。
4. 性能 p95<1s 端到端埋点未上线，待现场取证。
5. 工具摆放朝向、空位视觉口径（黑底读不出归 10）待现场确认（spec-digest §5）。
6. 独立审核发现并已修复：e2 引擎候选字段错位（重写）、e3 导出 XML schema 不兼容（修）、出网白名单（补）、README 配置守卫（补）、test-report 数字过时（更新）。

## 7. 人工闸门

- 用户本人 review 代码并签字：**待填（不代签）**。
- 阶段状态：e1/e2/e3 均为 `in_progress`，未推进 `done`。
