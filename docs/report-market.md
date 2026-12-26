# 一份财报与两段行情如何对齐

第四轮只把一份明确授权的日线文件做成可追溯的研究材料。假设一家公司在 2024 年 4 月 8 日披露年报，目录只提供日期。清明节后第一个交易日恰好是 4 月 8 日，程序无法断定收盘前交易者已经看过报告。于是披露前窗口停在 4 月 3 日，披露后窗口从 4 月 9 日收盘起算。4 月 8 日的 K 线保留在历史里，两个比较窗口都排除它。这会漏掉部分即时变动，换来明确的时间边界。

## 跟着一个窗口运行

在 DataX 仓库根目录使用 Python 3.12 与 uv。以下例子生成 68 个交易日的合成行情。合成股票代码只用于格式校验，所有价格都来自循环变量。例子仅在内存中保存结果，进程退出即释放，无需清理数据文件。

```bash
uv sync --locked
uv run --locked python - <<'PY'
from datetime import date
from datax.csv_source import CsvInput
from datax.report_calendar import SESSIONS
from datax.report_market import Market

symbol = "609900.SH"
rows = ["trade_date,ts_code,open,high,low,close,vol,amount,adjustflag,trade_status"]
for i, day in enumerate(SESSIONS[:68]):
    v = 100 + i
    rows.append(f"{day},{symbol},{v-1},{v+2},{v-2},{v},20,500,2,1")
raw = ("\n".join(rows) + "\n").encode()
market = Market(CsvInput(symbol, "archive", raw, simulated=True))
scope = dict(disclosed_on=date(2024, 4, 8), cutoff=date(2024, 4, 16))
packet = market.at(**scope)
for item in packet["metrics"]:
    if item["name"] in ("PRE_VOLUME", "PRE_RETURN60", "POST_RETURN5"):
        print(item["name"], item["start"], item["day"], item["value"], item["quality"])
print(market.expand(packet, "PRE_RETURN60", 60, **scope, allow_raw=True).decode().strip())
PY
```

预期输出如下。

```text
PRE_VOLUME 2024-04-03 2024-04-03 None ['unknown_units']
PRE_RETURN60 2024-01-02 2024-04-03 0.60000000 ['ok']
POST_RETURN5 2024-04-09 2024-04-16 0.03086420 ['ok']
2024-04-03,609900.SH,159,162,158,160,20,500,2,1
```

60 日价格变化用了 **61 个** 连续收盘价。起点 100，终点 160，计算 `160 / 100 - 1`。中间 59 个价虽然不进入最终除法，仍要逐日核查口径和完整性。原始行有成交量 20，但输入没说明股还是手，所以成交量、成交额和相对量都不能直接引用。把截止日改成 4 月 15 日时，窗口还差一个收盘价，`POST_RETURN5` 不会出现在结果里。

## 输入、计算与查询

```mermaid
flowchart TD
    A[显式选择一个日线文件] --> B{输入契约}
    B -->|CSV| C[逐行识别证券和前复权标记]
    B -->|JSON| D[校验未复权声明及采集时间]
    C --> E[按交易日保留候选行和质量问题]
    D --> E
    E --> F[预计算连续窗口]
    F --> G[history 截止日历史]
    F --> H[at 披露前后研究材料]
    H --> I[expand 同一视图授权展开原行]
```

1. [Market.read](../src/datax/report_market.py) 依据明确给定的文件名读取一个常规文件，拒绝末级符号链接。证券代码沿用限定的沪深股票格式，另核对 CSV 行内证券或 JSON 顶层证券。调用者负责把选定证券与财报主体绑定。没有全市场证券主数据、退市史或自动选源。
2. [CSV 解析](../src/datax/csv_source.py) 把第三轮的 `parse` 变为原窗口上的薄包装，新增 `_parse_window` 供报告单独传入新日历。第三轮不可变日历、查询结果和存储规则保持原状。文件名为 `{symbol}_daily.csv`，本轮在文件入口只接收前复权标记 `2` 或 `2.0` 的合格价格。保留未知单位原值，不能靠数值大小猜换算比例。空供应商字段保持空，`archive` 只说明来自存档。
3. [ChartInput.parse](../src/datax/report_chart.py) 处理单独的 `{symbol}.json`。要求 `source=tencent_unadjusted_daily`、`adjustment=unadjusted`、带时区的 `fetched_at` 和明确的 OHLC。此契约只覆盖 `volume=null`、没有成交额的已有缓存。缺少公司行为、停牌状态和历史价格发布版本，价格变化可能受除权除息影响，不代表总回报。不会与 CSV 拼接，也不会在读取失败时自动切换来源。
4. `Market.__init__` 按交易日对齐候选项，复用 [第三轮质量筛选](../src/datax/csv_store.py) 及 [calculate](../src/datax/metrics.py) 的 MA5、MA20、RETURN5。在内存中一次性算好每个交易日的各个指标。缺失、重复、停牌、估算、回退价、过期报价、身份或复权不符都会阻断窗口。供应商发生切换也会中断多日窗口。绝不往前多找一天填补缺口。
5. `Market.history(cutoff)` 只读返回日线、候选项、问题、指标和定义。合格窗口可以从 `start` 沿交易日走到对应行，每一天只有一个通过的候选项。未能确定日期的行只保留问题与定位，不进入指标或模型材料。`Market.at(disclosed_on, cutoff)` 选择这个披露事件的指标，为每个合格窗口显式列出全部输入。两种查询都复制结果，修改返回值不会污染下次查询。

## 指标与缺口

下表中 `t` 是窗口最后一个交易日，`C` 为同一口径的收盘价。价格、成交额和数量按标准化后的精度输出。派生值使用十进制 40 位有效数字运算，八位小数、四舍六入五成双。比值 0.05 代表 5%。

| 名称 | 单位 | 窗口与公式 |
|---|---|---|
| OPEN、HIGH、LOW、CLOSE | 元 | t 的开、高、低、收 |
| VOLUME、AMOUNT | 股、元 | t 的成交量、额。仅允许明确转换契约，单位缺失返回空 |
| MA5、MA20、MA60 | 元 | 含 t 的最近 N 个收盘价算术平均 |
| RETURN5、RETURN20、RETURN60 | 比值 | `C[t] / C[t-N] - 1`，校验 N+1 个价格 |
| VOLATILITY20 | 比值 | 21 个收盘价得到 20 个逐日简单变化率，取总体标准差，不年化 |
| DRAWDOWN60 | 比值 | 含 t 的 60 个收盘价，逐日算 `1 - 当日价 / 窗口迄今最高价`，取最大值，回撤为正 |
| REL_VOLUME20 | 比值 | t 的成交量除以前 20 个交易日平均成交量再减一，分母排除 t |

`PRE_` 取披露日严格之前最后一个交易日为 t。交易日停牌或缺数时保持该日并返回原因。`POST_RETURN5/20/60` 从披露日严格之后第一个交易日收盘开始，分别比较再经过 5、20、60 个交易日的收盘价。多个报告可能同日披露或窗口相互覆盖，相同价格证据不能重复计票。行情只描述价格的时间关系，不能据此断言某一份财报导致涨跌。

- 截止日按中国交易所所在时区的日期解释。拒绝超出日历、未来日期、尚未收盘交易日和晚于截止日的披露。达到终点但数据不全时，`quality` 保存原因、`value=null`、`inputs=[]`。只有 `quality=["ok"]` 的值才可引用。
- `disclosed_on` 必须由调用者依据披露目录等日期证据提供，不能从报告期末推算。CSV 不从文件修改时间推断采集时间。JSON 的 `fetched_at` 仅代表该份缓存的采集时间。缺少公开时间及首次观察时间时原样留空，`imported_at`、`parsed_at`、`computed_at` 分别记录实际处理时刻。
- 两种来源都限定 `retrospective_only=true`。截至披露日的视图不带后续价格，但原文件可能在此后取得，前复权因子还可能反映未来公司行为。因此不能证明当时可得、执行严格历史回测或保证无前视偏差。整个文件的版本、采集和处理信息用于本地审计，不等于提供给模型的观测数据。

## 固定版本、落盘与展开

`file_sha256` 标识完整原件。稳定的 `snapshot` 由来源清单、标准化后记录与质量、日历、口径及版本化指标规则共同决定。重新读取同一文件，处理时钟可以不同，质量与定义相同时版本保持一致。原件更正后重读，写入新的输出路径。一个文件快照可关联多个披露日，具体材料还须核对证券、披露日、截止日和指标名称。

合格输入逐行包含交易日、物理行范围、原始记录字节摘要、通道、供应商、口径、收盘价和实际计算值。CSV 的行号从 1 开始，摘要含原有换行符。JSON 增加从 0 开始的 `/bars/{i}` 定位，摘要覆盖原始对象字节，保留空白与小数写法。一整行有几百个 JSON 对象时，只凭行号无法定位。

`expand` 要求同一实例生成的完整视图、调用者独立给出的披露日和截止日、非负输入序号及显式原文权限。它将传入材料与只读查询逐项匹配，然后核对内存中固定的行摘要，返回该条字节。调用方仍须负责真正的访问控制。跨进程复查应先验证上层材料包、原文件摘要与稳定版本，再按完整日期范围和逐条输入核对新视图，用新实例及其新视图展开。旧处理时钟不得移植到新程序实例。

历史导出命令二选一。先在本地私有目录准备获得授权的单个输入，设置 `SYMBOL`、`SOURCE_DIR`、`OUT_DIR`，输出目录须已存在。下面的截止日期用于示范，按研究范围调整。合成文件还应加 `--simulated`。

```bash
uv run --locked python -m datax.report_market --symbol "$SYMBOL" \
  --csv "$SOURCE_DIR/${SYMBOL}_daily.csv" --cutoff 2024-07-08 \
  --output "$OUT_DIR/${SYMBOL}-forward.json"

uv run --locked python -m datax.report_market --symbol "$SYMBOL" \
  --chart-json "$SOURCE_DIR/${SYMBOL}.json" --cutoff 2024-07-08 \
  --output "$OUT_DIR/${SYMBOL}-unadjusted.json"
```

CLI 先写同目录私有临时文件，刷盘后以硬链接原子创建新结果，目标已存在时失败。依赖本地文件系统支持硬链接和目录同步。没有数据库写入、自动调度或远程访问。只清理本次生成且经授权可删除的实验输出，保留原件。

## 交易日依据

[report_calendar.py](../src/datax/report_calendar.py) 的 `XSHG+XSHE.2024-2026.v1` 用两所境内股票年度休市通知交叉核对，周末调休也不开市。2024 年 1 月 1 日至 2026 年 12 月 31 日共 727 个常规交易日。个股停牌不能用市场日历推断，需看各日质量信息。范围以外不外推。

| 年度 | 常规交易日数 | 上海证券交易所 | 深圳证券交易所 |
|---|---:|---|---|
| 2024 | 242 | [年度休市通知](https://www.sse.com.cn/disclosure/announcement/general/c/c_20231226_5733939.shtml) | [年度休市通知](https://big5.szse.cn/site/cht/www.szse.cn/disclosure/notice/t20231226_605108.html) |
| 2025 | 243 | [年度休市通知](https://www.sse.com.cn/disclosure/announcement/general/c/c_20241223_10767108.shtml) | [年度休市通知](https://investor.szse.cn/disclosure/notice/general/t20241223_611283.html) |
| 2026 | 242 | [年度休市通知](https://www.sse.com.cn/disclosure/announcement/general/c/c_20251222_10802507.shtml) | [年度休市通知](https://www.szse.cn/disclosure/notice/t20251222_618087.html) |

[合成回归用例](../tests/test_report_market.py) 校验年度天数、跨休市日窗口、与第三轮日历重叠区间的一致性、缺口传播、无权展开、错日期、原件受损和导出不覆盖等情况。维护者可运行 `uv run --locked pytest -q tests/test_report_market.py`。
