# DataX 当前进度 · 2026-12-26（UTC+08:00）

**第四轮仅授权提前验证 Phase 6A 与必要的历史行情支持。[第四次独立复审](reviews/phase-06a.md)对 [e1913d8d31d70bd4be2c4e4cb8f5b6b64a25ce94](https://github.com/lulu-cloud/DataX/commit/e1913d8d31d70bd4be2c4e4cb8f5b6b64a25ce94) 给出 PASS，前 16 项逐例关闭。归档后复查另发现 P2-06，修复待独立复审。结论限于本轮七家企业、28 份主报告及已验版式。负责人尚未验收，未进入下一阶段。** 第三轮[独立复审四](reviews/phase-03a.md)已关闭原 11 项问题。第四轮起点为 [2bed06a869e7cb5ddb7d8812f882af9d69c79d23](https://github.com/lulu-cloud/DataX/commit/2bed06a869e7cb5ddb7d8812f882af9d69c79d23)。

## Phase 6A · 财报、行情和离线材料包

**归档后补查。** 独立复核发现表格右栏的后半句可能单独进入引用候选。此前的已选原文未命中该组反例。按 [P2-06](reviews/phase-06a.md) 修正，发布新的 `layout7`，旧版仅允许目录及授权定位回查。开发自测通过 Ruff、747 项测试及 4 份合成契约。下方保留 `layout6` 当时的复验记录。

[从原文查回金额](phase-06a.md) · [日历、指标和行情回放](report-market.md) · [试验方案](adr/0006-report-exchange.md)

- **已实现**　本地 PDF 摘要核对、主件身份筛选、原生版面及选择性 Vision OCR、合并报表事实和派生、章节关键词及相邻上下文、授权页段或单元格回查。复用 CSV 标准化与公共指标，增加 2024–2026 年交易日历和两种明确来源的历史行情窗口。事后重建按单报告导出 `research.report.v1`。
- **本地实测**　60 份授权材料中 28 份中文主报告通过身份核验，32 份辅助材料单列。`layout6` 生成 5694 个页面对象，335 页追加 OCR。一份辅助材料损坏，跳过并标明尾部 122 页。主报告 3372 页中，323 页存在稀疏、解析告警或辅助文字层差异，不用于独立引用。用 PDFium 对照 532 个金额单元格，统一空白与负号后逐格相符。按本期值和比较值生成 656 条含派生计算的事实。标题候选仅用于检索，不能直接当作原报告目录。7 家公司均取得本地历史行情，有些窗口缺失、复权不清或量额单位未知。没有用缺失值构造市场反应。
- **复核范围**　[该提交的 CI](https://github.com/lulu-cloud/DataX/actions/runs/51899183055/job/160458372735) 通过 Ruff、709 项测试及 4 份合成契约。独立复审验证了跨行科目、旧版回查和材料包一致性。此次文档归档在复审后补充，不在上述评审结论内。
- **仍未验证**　任意新表头、完整脚注意义、扫描件结构化入账、真实历史可用性、服务器容量、生产持续更新和在线权限服务。使用方的模型、证据与研究结果另行评审。没有部署服务或运行旧系统。后续任务仍需明确授权。

## Phase 3A · 只读历史 CSV 与分区验证

[Demo、实测与阅读顺序](phase-03a.md) · [分区试验](adr/0004-stock-partitions.md) · [文档工程设计](adr/0005-document-engineering.md) · [阶段边界](ROADMAP.md)

- [第二轮归档](https://github.com/lulu-cloud/DataX/commit/56dfaa61e1d21191129e311a91e4a9bd8c8c8dbf)独立复核 PASS，负责人验收后[补充评审](reviews/phase-02.md)为 PASS_WITH_COMMENTS。新增两来源冲突回归，保留原始合成契约和三个固定算法。
- [9d6de94bebb17e9a07e328027c955187a68d007f](https://github.com/lulu-cloud/DataX/commit/9d6de94bebb17e9a07e328027c955187a68d007f) 的 [CI 235 项通过](https://github.com/lulu-cloud/DataX/actions/runs/51813746755/job/160184493837)。独立首审提出 4 项 P1 和 2 项 P2。修复在发布和重试前核对回执与观察，按 UTC 比较，CSV v2 绑定结果摘要，处理带 BOM 的引号表头及非交易状态的报价时间。追加 60 项回归，结论与修复验证分开记录。
- [22dd9390f2b24b29520c83f75fd7f8b4d7448178](https://github.com/lulu-cloud/DataX/commit/22dd9390f2b24b29520c83f75fd7f8b4d7448178) 的 [CI 295 项通过](https://github.com/lulu-cloud/DataX/actions/runs/51815481683/job/160190044609)。首次复审增 P1-05、P1-06。CSV v3 把稳定业务身份和实际处理证据分开，修复隔离批次中无争议证券单独重投，以及旧 DTX2 首次投影同值确认的兼容性。增加 24 项回归。
- [3299b88f8544ce7d3e5bcf5ff9711c8e0bfb490a](https://github.com/lulu-cloud/DataX/commit/3299b88f8544ce7d3e5bcf5ff9711c8e0bfb490a) 的 [CI 319 项通过](https://github.com/lulu-cloud/DataX/actions/runs/51816241881/job/160192493500)。独立复审二关闭此前八项，留有低层重装混用同值历史处理时间的 P2-03。为保证时间语义，CSV v4 绑定处理记录与实际投递，并核验交易窗口时间下界。增加 6 项回归。
- [d8ea646576c663fb536994647d22e2bd9f265475](https://github.com/lulu-cloud/DataX/commit/d8ea646576c663fb536994647d22e2bd9f265475) 的 [CI 325 项通过](https://github.com/lulu-cloud/DataX/actions/runs/51817167399/job/160195453487)。独立复审三关闭前九项，新增 P1-07 和 P2-04。CSV v5 在导入前排除早于预期前版发布时间的时钟，逐条绑定来源实际投递，覆盖跨批混用和旧渠道复用。增加 24 项回归。
- [2d33f0ff777e86c921d98d20419af4262a434777](https://github.com/lulu-cloud/DataX/commit/2d33f0ff777e86c921d98d20419af4262a434777) 的 [CI 349 项测试、Ruff 和四份契约通过](https://github.com/lulu-cloud/DataX/actions/runs/51818016381/job/160198165410)。独立复审四确认时钟回退会在写入前被拒绝，旧版仍可读，正确时刻可继续发布。读取会拒绝跨批错配，同时允许沿用未更改的来源。新增 P0、P1、P2 均为 0。独立有理数计算核对 87,120 个指标位置，未见差异。
- 本次在获准的只读本地备份中，按固定规则抽取 30 只沪深股票、242 个交易日，7,136 条窗内行、124 个缺格、1 行无效日期。未知上游时间留空。严格未复权指标有效数为零。仅在前复权价格探索模式验证有效窗口，未认证复权回测基准。
- 初次导入、更正副本、精确回放、时点读取、定位展开和权限检查已在 SQLite 与 Parquet 路径测试。按 2、10、30 只分别测量。30 只首版逻辑体积约 7.525 / 2.192 MiB，修复后三轮中位发布耗时 449 / 542 ms。小批默认 SQLite，永久方案待确认。开发依赖新增 DuckDB 与 fsspec，常规 SQLite 运行路径不依赖两者。
- 开发自测在 Python 3.12.13、uv 0.11.32、SQLite 3.53.1 上完成锁定安装、Ruff 双检、349 项测试、四类既有样例再现和新 Demo。CI 仅运行合成输入和小规模对照，真实数据不入仓。
- 仍未验证长期连续版本容量、全市场、真实除权与修订历史、实际授权留存全流程、目标 2 核 2 GiB Ubuntu 主机、服务并发或 AgentX 联调。文档工程和按需阅读只更新架构与路线。未运行或修改 V2、访问生产、补采行情或部署服务。

## Phase 2 · 合成股票日线

[运行说明与设计](phase-02.md) · [四类合成样例](../examples/v1/README.md) · [验收反例](ROADMAP.md)

- `2b153f1a404436bda0fc897dc4ab90567636fca0` 首轮 CHANGES_REQUESTED，[CI 129 项通过](https://github.com/lulu-cloud/DataX/actions/runs/51740513837/job/159950088315)。P1-01 发现回执损坏会让时点选版退回旧值。P2-01 为错误行号导致误增版，P2-02 为 JSON 解码接受非有限常量。
- `90457c78c02cca5f601ad2d3a1d72b65ff7abbb9` 第一次复审 CHANGES_REQUESTED，[CI 148 项通过](https://github.com/lulu-cloud/DataX/actions/runs/51741288391/job/159952560450)。首轮三项原反例已关闭。新增 P1-02，局部前版关系正确仍会漏掉整段错位，导致读写沿用过期版本。
- [dc503e441f161462ba61bfc5203633e6fa0c3eb5](https://github.com/lulu-cloud/DataX/commit/dc503e441f161462ba61bfc5203633e6fa0c3eb5) 第二次复审 PASS，P0、P1、P2 均为 0，四项问题全部关闭，[CI 157 项通过](https://github.com/lulu-cloud/DataX/actions/runs/51741871106/job/159954429474)。新增 9 项回归。自动选版与新发布逐张核验完整清单历史，校验成本随历史增长。精确回放独立核验指定版本。PASS 仅覆盖本条实现提交，归档提交的独立复核由 XWorkspace 另行记录。
- 首个演示覆盖 5 只股票、1 个同名同码指数、60 个虚构交易日、日线质量与未复权 MA5、MA20、5 日收益。日线修订和指标在同一份清单发布，支持严格时点、精确回放、独立事后重算及授权展开。公告另演示从只见目录到解析后更正的四次发布。
- 开发自测使用 Python 3.12.13、uv 0.11.32、SQLite 3.53.1，离线锁定安装、Ruff、pytest、两组演示参数和四份样例再现检查均通过。R1–R8 见[质量](../tests/test_market.py)、[回放](../tests/test_market_replay.py)及[样例测试](../tests/test_market_examples.py)。独立复审另验证四组共 96 种排列，92 种乱序均拒绝自动读取与续写。
- 协调验证发现偏移分钟越界可能被时间库归一、极端年份换时区会溢出、超长十进制指数能中断整批、等值小数写法会误增版。已按行处理异常、规范数值和偏移，增加回归。另修复样例比对误把布尔值与整数视为相同的问题。以上属于开发及协调检查。
- 用第一轮归档提交和本轮代码在同一临时 DTX2 目录交替写入四版普通数据集，均可重放历史并复用回执。旧版代码未支持新增的行情投影。首个实现的默认演示一次本地实测约 0.51 秒，SQLite 文件 2,899,968 字节，366 份原件共 121,397 字节。读数限合成小样本，未测常驻内存、掉电或生产容量。
- [Phase 0 意见](reviews/phase-00.md)中 P1-01、P1-02、P2-03 已有本阶段对应样例。完整查询与撤权、扩展质量规则、增量处理、消费方实际兼容仍按路线图后续阶段验证。本轮无真实数据、V2、生产访问或部署。未新增依赖，未变更长期存储决策。

## Phase 1 · 已验收

[评审记录](reviews/phase-01.md)保留历次结论及范围。

|提交|独立评审|
|---|---|
|`926f718d96a00f3b099c95b8fceb41abebc335a2`|CHANGES_REQUESTED，首轮四项|
|`c0057a7d3c38227017b3454fb6d5a905ddbcc46d`|CHANGES_REQUESTED，首轮四项复测通过，新增 P1-03、P2-03|
|`3fef9d8f285c339f6408567fa50ce15ebbffce44`|PASS，六项关闭，无阻断。[CI 67 项通过](https://github.com/lulu-cloud/DataX/actions/runs/51632931524)|
|`e700014207a4a16bc1bb36a0dd25525f63ccd3b2`|归档复审 PASS，第一轮负责人验收通过。[CI 67 项通过](https://github.com/lulu-cloud/DataX/actions/runs/51633411619)|

PASS 仅覆盖表中对应实现提交。归档与后续提交单独核验。

### 当时已决定

- [Phase 0 外部 GPT 独立 Review](reviews/phase-00.md) 基线 `f836394692c6ff09115ea5c22e261ea23f3c9834`，结论 PASS_WITH_COMMENTS。五项意见已纳入[路线图](ROADMAP.md)。
- 负责人已确认 [ADR 0003](adr/0003-storage-trial.md) 的验证顺序、缺可信修订顺序时隔离、Phase 2 提前完成纵向 MVP、未复权收盘价及交易所日历完整窗口。永久存储选型待实测。
- [逻辑契约](ARCHITECTURE.md)由 DataX 维护。消费方经应用适配器接入。字段与传输格式未冻结，不共用业务数据库。

### 当时已实现和本地验证

[Phase 1 存储验证记录](storage-trial.md)说明版本、故障恢复、测试和资源读数。Catalog 固定数据集身份和定义，Storage 以不可变文件、SQLite 事务、前版条件和清单完成发布，SnapshotReader 提供当前版或指定版读取。

- 本地 Python 3.12.13、uv 0.11.32、SQLite 3.53.1。锁定安装及非编辑安装均已测试，Ruff 静态与格式检查通过，本次修复后 pytest 67 项通过。覆盖重复投递、真实回改、冲突隔离、进程中断、提交结果未知、并发读写、完整性与权限。
- 开发中发现本地非编辑安装曾复用 Phase 0 wheel。已用 `--reinstall-package datax` 排查，并将包源码、README 和项目配置加入 uv 构建缓存键。在独立临时副本分别修改已有源码、新增模块，普通 `uv sync --locked --no-editable` 均重建并能导入变更。依赖和锁文件未改。
- 已修复扩展字段导致快照不可重读、WAL 只读副作用、无修订批次的时间倒退和观察缺行风险。另修复相对路径漂移及目录文件跨根共享风险，覆盖多读者与跨进程写锁。DTX2 与首轮 DTX1 试验目录不兼容，明确拒绝旧目录，不自动迁移。
- 针对首次复审，增加 WAL/SHM 残留及原件目录软链接检查。补测 8 组日志残留和 2 组目录链接，另验证普通热日志由写端恢复。
- 本轮没有访问生产、采集真实数据、修改或运行 V2、调用外部数据服务或部署。

### Phase 1 结束时未验证事项

- 尚未验证真实授权和留存、完整撤权、生产规模和掉电耐久性。首次接入前需明确来源许可、撤回要求与资源上限。Parquet、DuckDB 未引入。
- 尚未验证严格历史自动选择、独立事后重算、指标、变更清单或真实消费方。Phase 2 计划提供独立合成契约样例，Phase 8 保留正式联调验收。
- 当前验证限受信宿主、本地合成数据与 SQLite 回滚日志。后续阶段须经负责人明确授权。
