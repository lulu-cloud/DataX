# DataX

DataX 是独立的数据与指标平台，首个目标领域是股票市场。研究者应能查清数值的来源、当时的可见性，并在数据更正后复查旧结果。

例如，今天缺少收盘价，数据源只返回几个月前的前收。DataX 应标明观测日期和回退原因，严格查询不能把这个价格当作今天的收盘。之后补齐数据，昨天的研究引用仍应指向原来的版本。

**[Phase 6A](docs/phase-06a.md) 已完成本地离线验证，独立评审状态见[当前进度](docs/STATUS.md)。** 本仓库只包含合成样例。第四轮按授权暂时调整顺序，不改变原[路线](docs/ROADMAP.md)的验收门槛。

第五轮[结构化财报对照实验](docs/finance-trial.md)提供离线合成例子，展示为什么两个相同金额仍可能属于不同科目。正式选型待定。

## 从合并利润表追到原始单元格

在 Python 3.12 环境从根目录运行。示例在临时目录生成合成中文 PDF，自动清理。合并收入增长 20%，同期毛利率从 30% 降至 25%。程序读出原始 120 万元及物理页、行、列，区分母公司和合并口径。

```bash
uv sync --locked
uv run --locked python -m datax.reports.demo
```

[解析、查询、按需核验和 JSON 包](docs/phase-06a.md) · [披露前后行情示例和交易日历](docs/report-market.md) · [试验边界](docs/adr/0006-report-exchange.md)

## 从磁盘 CSV 到原始行回放

在仓库根目录使用 Python 3.12 和 uv 0.11.32。命令均为合成数据，退出后自动清理。

```sh
uv run --locked python -m datax.csv_demo
uv run --locked python -m datax.csv_demo --symbol 009901.SZ --day 2025-09-26 --metric MA20 --layout parquet
uv run --locked python examples/benchmark.py --sizes 2
```

第一条命令将示例中的 12 手换算为 1,200 股，展示收盘从 20 元到 21 元怎样改变 MA5，再按首次发布的截止时间找回旧指标及原行。第二条用 Parquet 与 DuckDB 查看同一类更正。第三条在两个独立目录对比 SQLite 和 Parquet，核对两个版本的全部已保存结果。默认使用 SQLite，Parquet 试验需要开发依赖。

[真实样本与资源实测](docs/phase-03a.md)单列。30 只股票中没有可用于严格未复权指标的价格。前复权序列仅限导入后的价格探索，未知复权不会被自动补齐。

## 先看收盘价更正如何影响均线

用 Python 3.12 和 uv 0.11.32，在仓库根目录运行。首次安装需要可用的依赖缓存或下载依赖。程序创建独立临时目录，结束时清理。

```sh
uv run --locked python -m datax.demo
```

股票 S1 的未复权收盘价从 1 元涨到 60 元。把第 20 个交易日收盘从 20 更正到 21，MA5 从 18 变成 18.2，MA20 从 10.5 变成 10.55。第 25 日 MA5 已经不受影响，5 日收益的分母却刚好用到第 20 日，收益从 0.25 变成 0.19047619。旧版回放仍读到 20。程序还会尝试越过历史截止时间，再演示窗口里缺一天的返回值。

试试 `uv run --locked python -m datax.demo --day 40 --delta 5`，观察第 45 日的收益。再读[交易日历、质量和版本规则](docs/phase-02.md)，或用[四份 JSON](examples/v1/README.md)核对原始行及指标输入。

## 本地验证

在仓库根目录运行以下命令。

```sh
uv sync --locked
uv run --locked ruff check .
uv run --locked ruff format --check .
uv run --locked pytest -q
uv run --locked python examples/contracts.py --check
```

首次同步需要下载依赖。测试使用本机临时目录、SQLite、Parquet、DuckDB 和合成样本，无需密钥或外部服务。CI 以非编辑模式安装。`datax.config.load_settings()` 读取可选变量 `DATAX_LOG_LEVEL`，默认 `INFO`。不自动加载 .env 或修改宿主日志配置。

## 发布和重读一个合成快照

在 `uv run --locked python` 中运行。选择支持硬链接及目录同步的本地文件系统。写端使用新建的独立目录，读端只获准查看合成事实。当前 DTX2 试验格式仅支持 SQLite 回滚日志，拒绝 WAL 和早期 DTX1 目录，不自动迁移。

```python
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory

from datax.catalog import Dataset, Delivery
from datax.storage import SnapshotReader, Store

now = datetime(2025, 1, 1, 10, tzinfo=UTC)
definition = Dataset("demo", "item", 1, "units", "lab", archive_allowed=True)
delivery = Delivery("synthetic", "send-1", "item-1", "key-1", 1, "A", now, b"raw-A")

with TemporaryDirectory() as folder:
    root = Path(folder)
    writer = Store(root, clock=lambda: now)
    receipt = writer.publish(definition, "batch-1", [delivery], expected=None)
    assert receipt.quarantine is None
    reader = SnapshotReader(root, authorize=lambda d, raw: d.access_scope == "lab" and not raw)
    snapshot = reader.read("demo", reference=receipt.reference, as_of=now)
    assert snapshot.facts[0].value == "A"
```

`expected=None` 仅允许首次发布，新批次须带上预期前版引用。隔离批次不会产生可读新快照。`reader.latest(...)` 显式读取当前版，`reader.read(...)` 必须提供精确引用。缺数或损坏时不会触发补采或修复。详见[版本、恢复步骤及实测](docs/storage-trial.md)。

## 从哪里开始

- [当前进度与待确认事项](docs/STATUS.md) · [协作和独立评审要求](AGENTS.md)
- [总体架构与引用契约](docs/ARCHITECTURE.md) · [架构决策记录](docs/adr/README.md)
- [阶段路线与验收范围](docs/ROADMAP.md)

AgentX、量化工具、分析程序和独立评测程序各自决定怎样使用数据。DataX 无需安装任何消费方包，不参与研究决策、交易或绩效排名。
