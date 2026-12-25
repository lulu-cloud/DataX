# 四个合成输入如何互相核对

股票 S1 在第 20 日最初报收 20 元。研究者引用了这行数据。第二天来源更正为 21 元，MA5 更新为 18.2。以下四份 JSON 来自同一次[默认演示](../../src/datax/demo.py)，可直接复制到离线测试替身。读取它们无需安装 DataX、AgentX 或访问数据库。

**版本**　`sample_version=synthetic.v1` 标识这组样例，`contract_version=research.draft.1` 标识这版字段草案。数据集 `demo.daily` 的 `dataset_version=1` 与指标定义、实现、事实修订、快照和代码提交分别记录。字段和正式 API 尚未冻结。正式兼容验收、实时变更续读及撤权留存另行验证。

|输入|需要核对的字段与含义|
|---|---|
|[Snapshot](snapshot.json)|更正后的 `reference` 固定整份清单，`previous` 固定前版。此处只导出 S1 的身份、日历、粒度和覆盖范围。按 `market/exchange/kind/code` 和生效区间映射到 `entity_id`，同名同码指数 I1 仍是另一对象。授权范围标识不授予实际访问权|
|[Metric Result](metric_result.json)|`snapshot` 和 `source_reference` 都等于上面的 `reference`。按 `definition` 检查版本、参数、方法、单位、完整窗口和精度。每项 `inputs` 指向该快照内 S1 对应日期的修订及原始行摘要，`origin_batch` 识别首次产生该修订的批次。收盘价 16、17、18、19、21 之和为 91，除以 5 得 18.2 元|
|[Evidence Reference](evidence_reference.json)|原研究使用的快照等于 `previous`。`locator` 指向虚构文件 S1.jsonl 第 20 行的 close 字段。`raw_utf8` 是允许公开的合成行，对该字符串的 UTF-8 字节直接算 SHA-256，不附换行，结果应等于 `raw_digest`。解析该行仍得 20 元。真实内容能否保留或展开由当前许可决定|
|[Change Manifest](change_manifest.json)|`cursor_from` 与 `cursor_to` 借用两份快照引用，分别等于旧版和新版。按 `change_id` 去重，`before` 与旧引用相符，`after` 与新指标最后一笔输入相符。`affected_inputs` 是逐日比较新旧指标输入得到的首末交易日，含两端。5 日收益在 D20 到 D25 的输入都受影响，数值仅在 D20 和 D25 改变|

时间均带偏移。来源报价 `source_time` 按交易所当地时钟记录，日线只在收盘时形成。该样例统一在收齐 60 日后处理，首次看到、取回、解析和单行可用都是同一瞬间。必须满足输入可用 ≤ 指标计算完成 ≤ 指标可用 ≤ 快照发布 ≤ 请求截止。计量值采用十进制字符串，日期为 YYYY-MM-DD，整数版本与布尔值分开检查。快照引用来自完整清单，无法仅凭这四个投影重新生成其摘要。

## 失败演练

仅在副本上一次修改一处。下表是供未来消费方复现实验的预期行为。当前检查只验证提供方样例及其中的可复核关系。

|改动或情形|预期|
|---|---|
|把任一 `contract_version` 换成未知版本，或把整数版本 1 换成布尔值 true|拒绝按当前版本使用，记录不兼容原因|
|Snapshot 的 `as_of` 比 `published_at` 早一微秒，或指定引用不存在|拒绝严格回放，绝不偷偷改版|
|Metric Result 的最后一个输入改成修订 1、删掉一日、换成调整价或让输入可用晚于计算|报告血缘、完整性、口径或时间错误，禁止自行补算|
|Evidence Reference 的 `raw_utf8` 改成收盘 21，或增加未知关键质量标记|摘要或质量不符，拒绝采信。若当前授权不许查看原件，即使保留旧引用也拒绝展开|
|首次拿到的 Change Manifest 起点与本地游标不同|停止推进，重新对齐快照。重复收到已处理的 `change_id` 则跳过重复处理|
|把另行发布的事后重算冒充原始快照|拒绝作为严格历史输入，保留其真实模式和时间|

## 提供方复现

在 DataX 仓库根目录，使用 Python 3.12 和 uv 执行。临时目录退出即清理，不修改 JSON。

```sh
uv run --locked python examples/contracts.py --check
```

四行分别显示 `snapshot OK`、`metric_result OK`、`evidence_reference OK`、`change_manifest OK`。去掉 `--check` 可将当前结果打印到终端。[脚本](../contracts.py)运行默认样例并按 JSON 类型和值比对，忽略对象键顺序和缩进。[测试](../../tests/test_market_examples.py)另用四份 JSON 独立核对原件摘要、数值、输入和前后游标。
