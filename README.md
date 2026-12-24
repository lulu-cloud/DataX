# DataX

DataX 是独立的数据与指标平台，首个目标领域是股票市场。研究者应能查清数值的来源、当时的可见性，并在数据更正后复查旧结果。

例如，今天缺少收盘价，数据源只返回几个月前的前收。DataX 应标明观测日期和回退原因，严格查询不能把这个价格当作今天的收盘。之后补齐数据，昨天的研究引用仍应指向原来的版本。

**[Phase 0 独立评审](docs/reviews/phase-00.md) 已通过，Phase 1 已实现本地最小发布流程。** 当前只用合成数据验证 Catalog 与 Storage。尚无证券模型、真实采集、指标计算、完整时点查询或远程服务。

## 本地验证

使用 Python 3.12、uv 0.11.32，在仓库根目录运行以下命令。

```sh
uv sync --locked
uv run --locked ruff check .
uv run --locked ruff format --check .
uv run --locked pytest -q
```

首次同步需要下载依赖。测试使用本机临时目录、SQLite 和合成样本，无需密钥或外部服务。CI 以非编辑模式安装。`datax.config.load_settings()` 读取可选变量 `DATAX_LOG_LEVEL`，默认 `INFO`。不自动加载 .env 或修改宿主日志配置。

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
- [阶段路线与合成样本验收](docs/ROADMAP.md)

AgentX、量化工具、分析程序和独立评测程序各自决定怎样使用数据。DataX 无需安装任何消费方包，不参与研究决策、交易或绩效排名。
