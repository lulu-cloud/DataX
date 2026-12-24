# DataX

DataX 是独立的数据与指标平台，首个领域是股票市场。研究者应能查清数值的来源、当时的可见性，并在数据更正后复查原结果。

例如，今天缺少收盘价，数据源只返回几个月前的前收。DataX 应标明观测日期和回退原因，严格查询不能把这个价格当作今天的收盘。之后补齐数据，昨天的研究引用仍应指向原来的版本。

**当前只完成 Phase 0，等待独立 Review。** 工程提供可安装的 Python 包、配置校验、测试和 CI。采集、存储、指标及查询都还没有实现。没有服务进程、数据库或外部项目依赖。

## 本地验证

使用 Python 3.12、uv 0.11.32，在仓库根目录执行以下命令。

```sh
uv sync --locked
uv run --locked ruff check .
uv run --locked ruff format --check .
uv run --locked pytest -q
```

首次同步需要下载依赖。测试无需数据源、密钥或数据库。CI 使用非编辑安装验证打包结果。
`datax.config.load_settings()` 读取可选环境变量 `DATAX_LOG_LEVEL`，默认 `INFO`。不自动读取 .env，也不修改宿主日志配置。

## 从哪里开始

- [当前进度与待确认事项](docs/STATUS.md) · [协作和独立评审要求](AGENTS.md)
- [总体架构与引用契约](docs/ARCHITECTURE.md) · [架构决策记录](docs/adr/README.md)
- [阶段路线与合成样本验收](docs/ROADMAP.md)

DataX 未来提供可嵌入的只读查询库。AgentX、量化工具、分析程序和独立评测程序各自决定怎样使用数据。DataX 不参与研究决策、交易或绩效排名。
