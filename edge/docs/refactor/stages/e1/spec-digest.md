# 实现契约（主文档）— 色环识别改造（e1/e2/e3 共用）

> 阶段族：`e1` / `e2` / `e3`（用户 2026-12-07 批准，独立推进，不依赖 `dplus` 签字）。
> 本文件是三阶段共用的**签名契约与事实基线**，各阶段 handoff / 开工清单以本文件为共同口径；本文件只登记事实、裁决、边界与语义，不写实现、不写测试。
> 权威事实来源：用户 2026-12-07 裁决（XML 三表、去 `A-`、走 TCP `mapping_sync`、方案 `A'`、1 秒指标）；`.codebuddy/skills/edge-refactor/references/decisions.md` 中 D-04 / D-05 限定修订与 D-21 新裁决；上位机真实协议源码；MySQL 只读实测；`edge/docs/spec/整体重构方案.txt`（L1）§3 接口方法表 / §5 阶段验收；`edge/docs/spec/编码规范规则.txt`。
> 旧图中的「阶段 0~7」是运行期业务时序，与实施阶段 `0~d` 及本阶段族 `e1/e2/e3` 无关；旧图与旧 `.txt` 只作语义参考，不转录图中文字，不提供命名权威。

## 1. 本阶段资料清单

### 1.1 spec 资料清单（路径统一为 `edge/docs/spec/...`）

| 路径 | 图类型 | 对应阶段 | 用途与边界 |
| --- | --- | --- | --- |
| `edge/docs/spec/整体重构方案.txt` | 定稿文本（L1） | `e1` / `e2` / `e3` | §3 接口方法表、§5 阶段验收、依赖方向与命名权威；只读，不改 |
| `edge/docs/spec/编码规范规则.txt` | 定稿文本（L1） | `e1` / `e2` / `e3` | Python 内部 `camelCase`、异常、日志、注释、线程与依赖方向；只读，不改 |
| `edge/docs/spec/INDEX.md` | L3 索引资产 | `e1` / `e2` / `e3` | 旧资料逐文件登记处；当前未登记 `e1/e2/e3`，本阶段不改索引 |
| `edge/docs/spec/识别/识别.txt` | 类图 + 流程图 + 时序图（源码） | `e2` 边界 | 旧 YOLO 识别链路语义参考；色环模式只读边界，不改写旧链路 |
| `edge/docs/spec/识别/deepseek_mermaid_20261105_1de57b.png` | PNG 快照 | `e2` 边界 | 旧识别语义快照，不转录图中文字 |
| `edge/docs/spec/识别/deepseek_mermaid_20261105_63d78e.png` | PNG 快照 | `e2` 边界 | 旧识别语义快照，不转录图中文字 |
| `edge/docs/spec/识别/deepseek_mermaid_20261106_ccd353.png` | PNG 快照 | `e2` 边界 | 旧识别语义快照，不转录图中文字 |
| `edge/docs/spec/整体流程/整体流程.txt` | 时序图（mermaid 源码，3 段） | `e1` / `e3` 边界 | 控制 / TCP 既有流程语义参考；不改既有控制与 TCP 出网协议 |
| `edge/docs/spec/整体流程/阶段4-5.png` | 阶段时序 | `e1` / `e3` 边界 | 运行期业务时序快照，不转录图中文字 |
| `edge/docs/spec/整体流程/阶段5-7.png` | 阶段时序 | `e1` / `e3` 边界 | 运行期业务时序快照，不转录图中文字 |
| `edge/docs/spec/TCP/帧解码/帧解码.txt` | 类图 + 流程图 + 时序图（源码） | `e1` 边界 | 既有 TCP 分帧 / 解码语义参考；不改 TCP 解码与分帧契约 |

### 1.2 裁决、代码与实测事实源

| 事实源 | 出处 | 固定事实 | 适用阶段 |
| --- | --- | --- | --- |
| 用户 2026-12-07 裁决 | 用户当次指令 | XML 三表；去 `A-`；走 TCP `mapping_sync`；方案 `A'`；1 秒指标；旧 YOLO 链路休眠但保留 | `e1` / `e2` / `e3` |
| D-04 / D-05 限定修订、D-21 新裁决 | `.codebuddy/skills/edge-refactor/references/decisions.md` D-04 / D-05 / D-21 | 色环模式改用 XML 三表与单路原图坐标；位置 `layer-position`；`mapping_sync` 按 `request_id` 幂等 | `e1` / `e2` / `e3` |
| 上位机真实协议 | `SmartCabinetLite/src/comm/CommTypes.h:74-91`、`SmartCabinetLite/src/comm/EdgeService.cpp:396-424`（回执解析补充见 `EdgeService.cpp:547-560`） | `mapping_sync_req` 请求字段 `type/request_id/timestamp/items[{position,air_force_no,color_codes[5]}]`；`mapping_sync_ack` 回执字段 `type/request_id/result/message/table_version`；`result=1` 成功、`0` 失败 | `e1` |
| 数据库真实位置格式 | MySQL 只读实测 | 原始列为 `cabinet_id=1` / `layer=01` / `position=01`；对上位机与 XML 统一呈现为 `layer-position`，如 `01-01` / `01-05`，无 `A-` 前缀 | `e1` / `e2` / `e3` |

### 1.3 三阶段范围

| 阶段 | 范围 | 交付边界 |
| --- | --- | --- |
| `e1` | 数据层与映射同步 | XML 三表装载与校验、位置格式统一、`mapping_sync_req/ack` 处理、`request_id` 幂等、`table_version` 维护；不实现色环视觉判定 |
| `e2` | 识别引擎 | 通过 `IRecognitionEngine` 注入缝接入色环识别；单路原图取样、HSV 分类、判定真值表落地；YOLO 引擎与旧识别链路原样保留 |
| `e3` | 标定软件与验收 | 标定 `color_palette.xml` / `geometry.xml` / `mapping.xml`；现场确认空位视觉口径与工具摆放朝向；按方案 `A'` 与 1 秒指标口径形成验收证据 |

## 2. 关键语义

### 2.1 运行期行为、状态与异常路径

色环模式下，上位机工具导入成功后先落库，再通过既有 TCP 连接下发 `mapping_sync_req`。请求帧顶层字段固定为 `type` / `request_id` / `timestamp` / `items`；每个 item 固定为 `position` / `air_force_no` / `color_codes`，其中 `color_codes` 必须 5 项，顺序与空军编号去横杠后的 5 位数字一致。边缘机按既有 TCP 路由分发新增 `mapping_sync_req`，校验通过后更新色环映射表并递增 `table_version`，回 `mapping_sync_ack`：`type` / `request_id` / `result` / `message` / `table_version`。上位机超时原帧重发时，边缘机必须按 `request_id` 复用同一 ack，不重复写映射、不重复处理；不使用 `seq`，不恢复 `EventCache`。

识别期按 `geometry.xml` 的单路相机原图坐标取 5 个色环圆心附近像素，用 `color_palette.xml` 的 HSV 上下限把每个环归到 `0~9`，无法归类且按现场口径属于空位时归到内部空位色 `10`。期望编码来自 `mapping.xml` 中该 `position` 的 `colorCodes[5]`，判定结果写入既有 `recognize_ack` 的 `alert_type` 语义：`none` / `misplaced` / `missing` / `low_confidence`；既有出网帧形状不改。

异常路径：链路非 `UP` 时按 D-02 不启动业务线程、不处理新业务帧；配置 / XML 结构 / 必填项错误归 `EdgeError(CONFIG)`；取图或图像解码错误归 `EdgeError(CAPTURE)`；不新增 `ErrorCode`。`mapping_sync_req` 坏帧回 `result=0` 且不推进 `table_version`；视觉边界或读不出但非黑底时不得伪装成 `missing`，按真值表落到 `low_confidence`。用户批准的 1 秒指标只作为验收事实口径登记，不得擅自转成新增协议字段或出网键名。

### 2.2 三表 schema（语义字段冻结）

**`color_palette.xml`：调色板**

| XML 字段（snake_case） | 类型 / 取值 | Python 内部字段（camelCase） | 语义 |
| --- | --- | --- | --- |
| `color_code` | int，`0~9` 有效色，`10` 内部空位色 | `colorCode` | 色环编码；`10` 只作边缘机视觉空位色，不作为上位机 `color_codes` |
| `hsv_lower.h` / `hsv_lower.s` / `hsv_lower.v` | number | `hsvLower.h` / `hsvLower.s` / `hsvLower.v` | HSV 下限 |
| `hsv_upper.h` / `hsv_upper.s` / `hsv_upper.v` | number | `hsvUpper.h` / `hsvUpper.s` / `hsvUpper.v` | HSV 上限 |
| `print_rgb.r` / `print_rgb.g` / `print_rgb.b` | int | `printRgb.r` / `printRgb.g` / `printRgb.b` | 标定与人工核对用的打印 RGB，不参与线上协议 |

**`geometry.xml`：几何标定**

| XML 字段（snake_case） | 类型 / 取值 | Python 内部字段（camelCase） | 语义 |
| --- | --- | --- | --- |
| `camera_id` | str | `cameraId` | 单路相机标识；色环模式以单路原图为坐标基准 |
| `reference_width` / `reference_height` | int | `referenceWidth` / `referenceHeight` | 标定时原图宽高；用于校验与现场复核，不改变单路原图坐标基准 |
| `position` | str，`01-01` / `01-05` | `position` | 与数据库 `layer-position`、上位机 `mapping_sync_req.items[].position` 对齐 |
| `roi.x1` / `roi.y1` / `roi.x2` / `roi.y2` | int | `roiX1` / `roiY1` / `roiX2` / `roiY2` | ROI 四角点，左上角 → 右下角，单路原图像素 |
| `ringCenters.ring[1..5].x` / `ringCenters.ring[1..5].y` | int | `ringCenters[1..5].x` / `ringCenters[1..5].y` | 5 个色环圆心，单路原图像素；环序与工具摆放朝向需现场确认 |

**`mapping.xml`：货位映射**

| XML 字段（snake_case） | 类型 / 取值 | Python 内部字段（camelCase） | 语义 |
| --- | --- | --- | --- |
| `position` | str，`layer-position` | `position` | 货位号，如 `01-05`；禁止 `A-01-05` |
| `tool_id` | str | `toolId` | 该货位期望工具编号 / 空军编号 |
| `color_codes` | list[int]，长度 5，元素 `0~9` | `colorCodes` | 期望 5 环编码；顺序与空军编号去横杠后的 5 位数字一致 |

### 2.3 判定真值表

| 视觉 / 编码条件 | 内部编码 | 期望编码 | `alert_type` | 语义 |
| --- | --- | --- | --- | --- |
| 5 环全为空位色；含黑底读不出且非彩色的空位表现 | `[10, 10, 10, 10, 10]` | 任意期望均让位给空位判定 | `missing` | 该货位无工具 / 工具缺失 |
| 5 环均为有效色码且逐位等于期望 | `code[i] == expected[i]`，`code[i] ∈ 0~9` | 一致 | `none` | 摆放正确 |
| 5 环有效但至少一位与期望不同 | `code[i] ∈ 0~9`，且存在 `code[i] != expected[i]` | 不一致 | `misplaced` | 错放；`tool_id` 按映射反查结果填，不臆造 |
| 边界色、读不出但非黑底、或 HSV 落入不确定区 | 部分环无法稳定归一 | 不作为 `missing` | `low_confidence` | 低置信；保留现场证据，不伪判正确或缺失 |

### 2.4 注入缝与不改边界

- `IRecognitionEngine` 是识别引擎唯一注入缝；沿用 L1 §3 `loadModel(path)` / `infer(image) -> list` 语义，不扩接口、不改接口文件。色环实现由装配层注入，Python 内部方法与变量一律 `camelCase`。
- 既有 control / TCP 出网协议不改：分帧、心跳、`recognize_ack` 字段形状与 `request_id` 原样回带口径保持不变；`mapping_sync` 仅走既有 TCP 路由，不另起通道，不把内部字段带上线上帧。
- YOLO 引擎原样保留：方案 `A'` 下旧 YOLO 链路休眠但保留，不改 `recognition_yolo_engine.py`、不改旧链路语义。
- 既有 `edge/config/roi_binding.csv`、`edge/docs/spec/**`、L1 契约文件不改；旧 CSV 的 `A-01-xx` 口径不得带进色环 XML。
- 不新增协议字段、不新增 `ErrorCode`、不恢复 `EventCache`、不使用 `seq` 做映射同步幂等。

## 3. 命名裁决表

| 图上 / 线上 / XML 标识符 | L1 / Python 落地标识符 | 依据 |
| --- | --- | --- |
| `type` | `type`（线上协议键保留） | 上位机协议键；线上帧用协议 `snake_case`，不做内部驼峰化 |
| `request_id` | `requestId`（内部变量 / 参数） | D-06；线上帧保持 `request_id`，Python 内部 `camelCase` |
| `timestamp` | `timestamp` | 上位机协议键；毫秒时间戳，原样收发 |
| `items` | `items` | 上位机协议键；内部容器变量仍按 `camelCase` 使用 |
| `position` | `position` | 上位机 / XML 与 Python 同名字段；值必须是 `layer-position`，如 `01-05` |
| `air_force_no` | `airForceNo` | 上位机协议 `snake_case`；D-06 + L1 内部 `camelCase` |
| `color_codes` / `color_codes[5]` | `colorCodes` / `list[int]` | 上位机协议 `snake_case`；Python 内部 `camelCase` 且长度固定 5 |
| `result` | `result` | `mapping_sync_ack` 协议键；`1` 成功、`0` 失败 |
| `message` | `message` | `mapping_sync_ack` 协议键；人读失败原因 |
| `table_version` | `tableVersion` | 上位机协议 `snake_case`；Python 内部 `camelCase` |
| `color_palette.xml::color_code` | `colorCode` | XML 字段 `snake_case`；Python 内部 `camelCase` |
| `color_palette.xml::hsv_lower` / `hsv_upper` | `hsvLower` / `hsvUpper` | XML 字段 `snake_case`；Python 内部 `camelCase` |
| `color_palette.xml::print_rgb` | `printRgb` | XML 字段 `snake_case`；Python 内部 `camelCase` |
| `geometry.xml::camera_id` | `cameraId` | XML 字段 `snake_case`；Python 内部 `camelCase` |
| `geometry.xml::reference_width` / `reference_height` | `referenceWidth` / `referenceHeight` | XML 字段 `snake_case`；Python 内部 `camelCase` |
| `geometry.xml::roi.x1/y1/x2/y2` | `roiX1` / `roiY1` / `roiX2` / `roiY2` | 单路原图坐标；旧图四角点语义不等于色环坐标基准 |
| `geometry.xml::ringCenters.ring[1..5].x/y` | `ringCenters[1..5].x/y` | 5 环圆心的 Python 内部表达；不把图上代号当 API |
| `mapping.xml::tool_id` | `toolId` | XML 字段 `snake_case`；Python 内部 `camelCase` |
| `A-01-05` | `01-05` | D-21；色环模式去 `A-`，与数据库 `layer=01` / `position=05` 对齐 |
| `A-01-05`（旧 CSV / YOLO） | 保持原值，仅在旧链路使用 | D-04 / D-21；旧 YOLO 链路不改，禁止混入色环 XML |
| 旧图通用 `snake_case` 方法名 | 按 L1 §3 的既有 `camelCase` 接口方法落位；不新增 API | NAMING_AUTHORITY；旧图只表达语义，不提供接口名 |

## 4. 适用裁决与冲突点

| 裁决 / 冲突 | 命中结论 | 处理口径 |
| --- | --- | --- |
| D-01 自检留空接口 | 命中边界 | 色环三阶段不新增自检线程、不新增自检方法、不用自检结果控制模块启停 |
| D-02 非 UP 不启其他线程 | 命中 | `mapping_sync` 与识别业务沿用既有链路状态；非 `UP` 不启业务线程、不发业务帧，重连仍走既有路径 |
| D-03 `seq` 只填不用 | 命中其“不用 `seq` 做幂等”的结论 | D-21 已把映射同步幂等改为按 `request_id`；D-20 删除 `EventCache` 后，不恢复缓存与补发 |
| D-04 对照关系表落 CSV | 仅色环模式限定修订 | 色环模式用 XML 三表；旧 YOLO 模式继续用 `roi_binding.csv` 12 列；双轨登记，互不覆盖 |
| D-05 ROI 坐标用拼接全景 | 仅色环模式限定修订 | 色环模式用单路相机原图像素 + `referenceWidth/Height`；旧 YOLO 仍按拼接全景四角点 |
| D-06 线上字段 `snake_case` | 命中 | `mapping_sync_req/ack` 线上键逐字按上位机协议；Python 内部变量才用 `camelCase` |
| D-20 删除断链补报 | 命中 | 映射同步不做断链暂存、不恢复补发；上位机超时重发由边缘机按 `request_id` 幂等吸收 |
| D-21 色环识别改造 | 直接命中 | XML 三表、去 `A-`、TCP `mapping_sync`、方案 `A'`、1 秒指标、`request_id` 幂等，均为本文件最高业务事实 |
| 旧图 / 旧 SRS 的 `A-01-xx` 与数据库 `layer-position` 冲突 | 双轨处理 | 色环模式一律 `01-01` / `01-05`；旧 CSV / spec 中的 `A-01-xx` 保留但只属于旧链路 |
| 上位机 `color_codes` 为 `0~9`，调色板另有 `10` 空位色 | 分层处理 | `10` 只是边缘机内部视觉空位色；不得把 `10` 写入上位机 `mapping_sync` 的期望 `color_codes` |
| 旧图 snake_case 方法名与 L1 camelCase 冲突 | 以 L1 为准 | 旧图方法名只表达语义，不转录、不当 API；内部命名按 L1 编码规范 |

**已知限制**：当前真值表按用户裁决采用「全 `10` → `missing`」，但“黑底无环是否一律算空”仍依赖现场视觉口径；工具摆放朝向尚未现场确认，未确认前不得做镜像 / 旋转推断。

## 5. 待确认项

1. **空位视觉口径**：黑底无环、黑底读不出且非彩色是否统一映射为内部 `color_code=10` 并判 `missing`；若现场存在“有环但读不出且非黑底”的情形，是否一律归 `low_confidence`，需用户 / 现场标定拍板。
2. **工具摆放朝向**：5 个色环与空军编号去横杠后 5 位数字的对应方向（以工具正面、标签方向还是相机视角为准）需现场确认；确认前不得把 `ring[1..5]` 的物理顺序固化为业务真值。
