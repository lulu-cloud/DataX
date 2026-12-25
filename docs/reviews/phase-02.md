# Phase 2 独立 Review

## 首轮 · 需要修复

**评审提交**　[2b153f1a404436bda0fc897dc4ab90567636fca0](https://github.com/lulu-cloud/DataX/commit/2b153f1a404436bda0fc897dc4ab90567636fca0)，从[第一轮验收基线](phase-01.md)起检查[完整差异](https://github.com/lulu-cloud/DataX/compare/e700014207a4a16bc1bb36a0dd25525f63ccd3b2...2b153f1a404436bda0fc897dc4ab90567636fca0)，共 25 个文件。

**结论**　CHANGES_REQUESTED。P0 为 0，P1 一项阻断，P2 两项非阻断。下列位置均对应评审提交，结论保留至按修复提交单独复审。

|编号与位置|触发条件与后果|修复方向|
|---|---|---|
|P1-01 · [storage.py 第 565–578 行](https://github.com/lulu-cloud/DataX/blob/2b153f1a404436bda0fc897dc4ab90567636fca0/src/datax/storage.py#L565-L578)|D20 收盘由 20 更正到 21。将新批次登记时间移至两天后、修订数改为 0 或删除新回执，原查询先按回执筛选候选，严格时点可能悄悄退回 20 和 MA20 10.50，同一截止精确回放更正版却得到 21 和 10.55。前两种损坏仍可通过 SQLite 完整性及外键检查|先核验清单，再按其发布时间选版。逐一核对候选和更晚位置清单的原始回执，缺损时拒绝，不能由同值确认代替|
|P2-01 · [quality.py 第 114–140 行](https://github.com/lulu-cloud/DataX/blob/2b153f1a404436bda0fc897dc4ab90567636fca0/src/datax/quality.py#L114-L140)与 [storage.py 第 303–330 行](https://github.com/lulu-cloud/DataX/blob/2b153f1a404436bda0fc897dc4ab90567636fca0/src/datax/storage.py#L303-L330)|同一 D20 原件以更高源序号到达，仅把行号 20 改成 1。行号参与规范化值比较，导致无价格或摘要变化却误增修订|按合成文件固定顺序核对行号与请求交易日，错误定位在入库前拒绝。保留行内错误日期和证券的按行隔离|
|P2-02 · [source.py 第 41–50 行](https://github.com/lulu-cloud/DataX/blob/2b153f1a404436bda0fc897dc4ab90567636fca0/src/datax/source.py#L41-L50)|有效行的未使用字段含 NaN、Infinity 或 -Infinity。默认 JSON 解码仍接受该行，异常行进入严格窗口|在 JSON 解码时拒绝非有限字面量，保留原件和具体行号，其他正常行仍可用|

**独立验证范围**　Python 3.12.13、SQLite 3.53.1、uv 0.11.32。隔离离线锁定、非编辑安装，Ruff 两项和 129 项测试通过。[对应 CI 作业](https://github.com/lulu-cloud/DataX/actions/runs/51740513837/job/159950088315)已核对 SHA 和 129 项通过记录。

Reviewer 另用有理数核对四组共 4,320 个结果，含极值、缺日、停牌、采集失败、估算和拆股。禁止联网、写入和计算时的读取，写入中 8 次并发读、4 次同批重投、4 次旧前版拒绝，两版代码交替写入 6 批普通 DTX2 数据并互读，两组 Demo、四类样例复现及标准库独立读取与拒绝 8 类改动均通过。仅覆盖本机合成数据和 SQLite 回滚日志。真实来源、规模、掉电、完整撤权和 AgentX 联调未验。

## 修复与开发复验

本节记录 **开发自测和协调补充检查**。首轮三项已实施修复，新提交待独立复审。

- [清单与回执](../../src/datax/storage.py)按数据集倒序核对清单摘要，再凭清单中的原初批号核对版本、引用、时间、隔离状态、观察数和实际修订数。仅按已核实的清单发布时间与截止比较。精确回放单独核对指定清单及其原始回执，未损坏的旧引用仍能使用。
- 协调复现了回执错指前版及提交位置颠倒。开发检查另复现了新清单被删或误归其他数据集。自动选版已核对发布回执是否有对应清单，以及清单前版是否匹配实际上一提交位置。单删回执会留下孤立观察，若连同观察一并删除，外键检查可以通过，两种情况均会拒绝读取相关发布。
- [输入定位与解码](../../src/datax/source.py)增加行号与请求交易日一致性校验，明确拒绝 JSON 中的非有限字面量。按行保留 `decode_error`，同批其他行保持可见。
- [读取回归](../../tests/test_market_replay.py)与[行级回归](../../tests/test_market.py)增加 19 项，含正常同值确认、同刻多版、损坏候选及精确旧版复查。开发自测 Ruff 与 148 项测试通过，四类样例未变。
