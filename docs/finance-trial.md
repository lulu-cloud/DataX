# 第五轮 · 用结构化财报核对已经定位的数字

这是一组[隔离实验脚本](../experiments/finance/)，用于评估后续建设的成本。输入是已获授权的本机快照和公开接口响应。只读重新核算，结果保存在新目录。脚本不属于已安装的 DataX 包，不接管现有 PDF 通道，不发布研究事实。尚未决定供应商、历史选版规则和跨项目接口。

## 从一个合成反例看比较条件

假设某公司半年报合并利润表的营业收入为 53,300 元，摘要只给“营业总收入 5.33 万元”。换算后的数字相同。数据模型仍缺“营业收入”这个字段，不能用总收入去算营业毛利。此时 `fields.measure` 保留总收入、路径、原始单位和原因 `metric_mismatch`。`compare.compare` 不计算两个科目之间的差额。

在仓库根目录使用 Python 3.12 和 uv。第一次安装需要依赖缓存或正常的下载渠道。以下命令只用合成数据，不安装第三方金融 SDK，不发出任何财务请求。

```bash
uv sync --locked
uv run --no-sync python - <<'PY'
from decimal import Decimal
from experiments.finance import archive, compare, fields

day = "2024-06-30"
items = [{"index": "营业总收入", "2024": Decimal("5.33")}]
income = archive.Series("cn", "income", "609999.SH", "ok")
income.insert(day, archive.Row({}, "/data", items))
obs = fields.measure({("cn", "income"): income}, "cn", "revenue", day, bank=False)
result = compare.compare({"unit": "元", "value": "53300"}, obs)
print(result["raw"], result["raw_unit"], result["value"], result["status"])
PY
uv run --no-sync pytest -q tests/test_finance_trial.py
```

应见 `5.33 万元 53300.00 metric_mismatch`。示例只用内存。测试还会在 pytest 的临时目录中建立合成快照。可以再读 [test_only_display_resolution_propagates](../tests/test_finance_trial.py)，理解为什么同样差 50 元，对巨潮摘要和对精确到元的报表科目会得出不同结论。

## 输入怎么变成数字

1. [capture.py](../experiments/finance/capture.py) 仅供独立进程在获授权时显式指定 `--online` 运行。只用单一进程顺序访问，限定 HTTPS 主机和至多七个证券参数。逻辑调用与 HTTP 请求分开记。下载后默认等 2 秒，出错退避，拒绝或限流后暂停该主机。不自动跟随跳转或重试，不覆盖已有响应。请求参数按键排序取摘要，先保存响应内容，再过滤日期目录。缓存中的响应体为 HTTP 客户端解压后的字节。保存的耗时不计限速等待。
2. [archive.py](../experiments/finance/archive.py) 的 `read_series` 按证券、数据集和会计期分组。核对请求参数、响应摘要与主体。单独记录日期目录和实际收到的数据。命中同一日期的多版结果不自动取最新。新浪检查合并期末、人民币、季度及报表类型。东方财富检查市场、模板、报告类型、币种及按报告期调用。巨潮校验模板、年度与季度组。后两家对合并范围的证明仍部分依赖原报表校验。
3. [fields.py](../experiments/finance/fields.py) 的 `measure` 根据行业选择科目。普通企业与银行有不同的归母字段。新浪先核对数据表、键和值标签，再检查重复键是否一致。负债表中期同比不可代替期末较上年末变动。缺失、失败、行业不适用各存一类。
4. [compare.py](../experiments/finance/compare.py) 的 `compare_cells` 与 `compare_derived` 核对原数、单位、公式及输入顺序。每个指标保留原报告标识、PDF 位置、响应摘要、JSON 路径、披露和观察时间。派生结果按同一报告内的 `slot` 回查输入。计算保留现金流净额的正负，购建长期资产的流出额沿用第四轮的正向定义，原报表括号负号仍可回查。购建支出与购买商品付现、自由现金流分开。
5. [replay.py](../experiments/finance/replay.py) 的 `replay` 使用局部 64 位十进制精度，核验 PDF 文件摘要，不重做版面解析。[statistics.py](../experiments/finance/statistics.py) 按来源、公司、科目及直接或复算路径分别统计。结果目录必须全新，文件以排他方式创建，先写清单再写 `COMMIT`。只认可清单摘要、各文件摘要均匹配的完成版本。原始资料、补录和实验结果均留在授权机器。

```mermaid
flowchart LR
  PDF[已定位的合并报表] --> C[同主体同口径对照]
  R[缓存的原始响应] --> A[检查请求和返回身份]
  A --> F[字段映射和单位换算]
  F --> C
  F --> D[按原公式复算]
  D --> C
  C --> T[逐格明细和分组计数]
  T --> M[新目录清单与完成标记]
```

## 怎么读结果

- `requests.json` 分别保留 HTTP 请求与调用函数的名称、签名和参数。`history.json` 区分目录和实取期数，股东户数按实际报告期计数。股本变动的 `received.count` 统计不同日期，`events.received` 统计事件行，`events.on_or_before_observation` 与 `events.after_observation` 按观察时的上海本地日期区分。公司资料无报告期统计。`timing.jsonl` 比较报告披露日和当次响应给出的日期。
- `cells.jsonl` 每个报告每科目有本期和比较期两行。`derived.jsonl` 分开记录 `direct` 与 `recomputed`。`summary.json` 中 `R4` 只计原基准。`supplement` 单列人工核过的同期扣非及由此计算的同比。三季报可用上年年报前三个单季相加，逐格核对原文和累计同比显示值，不从公布的增速反推金额。`no_pdf` 只说明当前基准缺格。`NOT_APPLICABLE` 说明行业口径不适用。
- `extras.jsonl` 记录额外字段和原始位置。新浪的 `ROA`、`NPCONMSTOAVGTA` 和 `NPTOAVGTA` 分开看。银行八个报酬率位置为空，两种平均总资产净利率各八个均有值。实测前一种净利率与包含少数股东损益的合并利润相符，后一种与归母利润相符。只说明本批数字关系。`business.jsonl` 记录按行业、产品和地区的明细，收入为正且收入、成本、比率均非空时检验行内算术。类别可能重叠、缺少抵销或缺行。银行收入与营业支出形成的比例不能作为制造业毛利率。
- 金额统一到元。同口径的东方财富与新浪金额要求相等。巨潮摘要按 0.01 万元的半格取 ±50 元，复算时传播各输入上下界并检查分母。单元格差额是结构化值减 PDF 值，相对差是差额绝对值除以 PDF 值的绝对值。基准为零时相对差留空。
- 百分数与百分点分开，倍数不乘 100。派生值按第四轮保留六位小数，四舍五入。直接指标比较容差由两边末位显示精度决定。东方财富为 0.0000005001，新浪同比先把小数比乘 100，容差 0.0005005，新浪其余比率 0.000001。巨潮毛利率 0.0050005，其他获准比较的直接增速 0.0005005。另存每项实际允许的区间。无论数值多接近，口径未确认的记录都不入可比集。
- `comparable / denominator` 是同口径覆盖，`matched / comparable` 是其中相等或显示精度内一致的比例。精度差和未解释差分别看 `display_precision` 与 `unexplained`。先保留未解释差，再查原页表头、附注、范围和更正公告，单独记录是否为解析错误、上游疑点、追溯调整或仍无法判断。不同网站引用同一份公告不能增加独立证据数。

## 复现与边界

拥有本地授权输入时可运行 `uv run --no-sync python -m experiments.finance.replay --help`。`--parsed` 指第四轮本机解析目录，`--network` 指含 `calls`、`wire` 的归档目录，`--year` 是首份年报的年度，`--banks` 是已核对的银行证券列表。补录文件 `--adjustments` 与 `--quarters` 成对提供。`--trace` 可固定一个已经核验的 `requests.json` 摘要，`--output` 必须为不存在的输出目录。用相同的输入和参数复跑后可逐字节比较。退出中断留下的无完成标记目录不可读作交付。

在线实测使用独立环境的 [AKShare 1.20.97](https://pypi.org/project/akshare/1.20.97/) 和巨潮公开网页。按报告期取东方财富三张报表时，以 SDK 实际返回的目录为起点，只向 SDK 传入比较所需日期。新浪三张报表使用 SDK，另按实际市场代码读同一公开服务的 `gjzb`。巨潮四类财务表的网页参数参考 [cninfo-mcp 对应来源](https://github.com/youhaozhao/cninfo-mcp/blob/c31c61aa2fd0fa3f3f3cfc1103a29b0d0e4486ee/src/companyData.ts)。只使用其整理的公开访问方式，未部署 MCP，未调用账号型商业数据服务。

每项数据都属于事后对照。原披露日、供应商更新日、第一次取得响应的时刻具有不同含义。已发现历史行携带后续日期、主要指标名称和分母不一致的情形。一次实验无法证明任意日期的历史可用性、持续稳定性、商用留存许可或全市场适用性。
