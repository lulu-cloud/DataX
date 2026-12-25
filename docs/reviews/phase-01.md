# Phase 1 独立 Review

## 首轮 · 需要修复

**基线**　[926f718d96a00f3b099c95b8fceb41abebc335a2](https://github.com/lulu-cloud/DataX/commit/926f718d96a00f3b099c95b8fceb41abebc335a2)，从 [Phase 0 基线](phase-00.md) 起检查完整变更。

**结论**　CHANGES_REQUESTED。未参与实现的独立 Reviewer 检查提交、设计、测试与 [GitHub Actions](https://github.com/lulu-cloud/DataX/actions/runs/51630748277)，独立运行 44 项测试通过，另用反例发现下列四项。P0 为 0，P1 两项阻断，P2 两项非阻断。编号仅用于本阶段。

行号均对应首轮 [src/datax/storage.py](https://github.com/lulu-cloud/DataX/blob/926f718d96a00f3b099c95b8fceb41abebc335a2/src/datax/storage.py)。

|编号与证据行|触发条件与影响|修复及复验方向|
|---|---|---|
|P1-01 · 114–118、311–318、349–362、418、435|带扩展字段的 Dataset 或 Delivery 子类经 asdict 写入清单，提交成功后固定类型无法反序列化|写入前核对精确类型。确认拒绝后文件、回执、当前版和历史引用均未改变|
|P1-02 · 79–96、414–415|只读连接打开 WAL 目录仍可能生成 -wal 和 -shm，拒绝授权也会留下副作用|连接前检查文件头，仅支持回滚日志。对 DataX 和无关库分别核对读写拒绝、文件内容和修改时间不变，并复验跨进程锁|
|P2-01 · 339–347、[验证记录第 11 行](https://github.com/lulu-cloud/DataX/blob/926f718d96a00f3b099c95b8fceb41abebc335a2/docs/storage-trial.md#L11)|同值确认的序号已推进，但时间未留存。时钟回退至上次发布与确认之间仍能发布后续修订|登记每批处理时刻，按数据集拒绝倒退，覆盖不产生新清单的确认|
|P2-02 · 205–213、272–286|删除一条观察后外键检查仍通过，在用原件可能误报为孤立对象，旧顺序可能倒灌|登记每批观察数，重开、发布与审计前复核。覆盖真实修订及同值确认两类缺行，拒绝自动恢复|

## 协调检查与开发复测

以下另列，不计入上述独立评审问题。

- 首轮 `storage.py` 第 265–271、390–392、414–432 行使用相对路径，切换工作目录后可误读、误写另一个同名目录。读写端创建时均固定根路径。
- 同一 SQLite 文件被链接到另一原件目录会造成清单与原件分离。拒绝数据库文件本身的软、硬链接。允许根目录别名。预检仅在该物理目录没有活跃 DataX 连接时打开文件头，避免额外关闭文件描述符导致已有 POSIX 锁失效。
- 将原生时间及前版引用的类型检查纳入回归，防止非标准序列化或比较行为破坏精确回放和前版条件。

修复版本的[测试和限制](../storage-trial.md)单独记录。目录从 DTX1 更新为 DTX2，旧试验目录明确拒绝，不做隐式迁移。首轮结论只适用于本页所列 SHA，复审需另行检查新提交。


## 第一次复审 · 需要修复

**基线**　[c0057a7d3c38227017b3454fb6d5a905ddbcc46d](https://github.com/lulu-cloud/DataX/commit/c0057a7d3c38227017b3454fb6d5a905ddbcc46d)，[GitHub Actions](https://github.com/lulu-cloud/DataX/actions/runs/51632174427) 通过。

**结论**　CHANGES_REQUESTED。独立 Reviewer 在隔离环境运行 57 项测试，直接复测 P1-01、P1-02、P2-01、P2-02 均通过。另核对旧格式拒绝、热日志回滚、目录别名与进程锁、八路同批重投。发现新增 P0 为 0，P1 一项阻断，P2 一项非阻断。

|编号与证据|触发条件与影响|修复及复验方向|
|---|---|---|
|P1-03 · [storage.py 第 67–88 行](https://github.com/lulu-cloud/DataX/blob/c0057a7d3c38227017b3454fb6d5a905ddbcc46d/src/datax/storage.py#L67-L88)|主库头仍为回滚日志格式，却有残留 WAL。只读访问也可能生成 SHM 或接触不属于该清单的日志|每次连接前核对 -wal、-shm 目录项，有残留即拒绝。覆盖空文件、损坏内容、悬挂链接和 SQLite 实际生成的日志，逐次核对文件集、内容及修改时间，不清理残留|
|P2-03 · [storage.py 第 319–358 行](https://github.com/lulu-cloud/DataX/blob/c0057a7d3c38227017b3454fb6d5a905ddbcc46d/src/datax/storage.py#L319-L358)|两个独立数据库经软链接共用 objects，可能跨目录读写或把对方在用原件误报为孤立对象|拒绝链接的原件子目录，覆盖新建及实例创建后发生替换时的读、写、审计。保持根目录别名与普通热日志恢复可用|

这两项的修复用例见[恢复测试](../../tests/test_recovery.py)。复审结论只对应上述提交，后续版本需另行验收。

## 第二次复审 · 通过

**基线**　[3fef9d8f285c339f6408567fa50ce15ebbffce44](https://github.com/lulu-cloud/DataX/commit/3fef9d8f285c339f6408567fa50ce15ebbffce44)。独立 Reviewer 检查了从 Phase 0 起的完整差异和本次修复增量。

**结论**　PASS。P0、P1、P2 均为 0，无阻断项。P1-01 至 P1-03、P2-01 至 P2-03 全部关闭。

- 隔离离线安装、Ruff 静态及格式检查、67 项测试均通过。已核对 [GitHub Actions 作业](https://github.com/lulu-cloud/DataX/actions/runs/51632931524/job/159596454538) 的完整 SHA 与 67 项通过记录。
- 首轮四项复测通过。WAL/SHM 残留和原件目录链接反例均拒绝，文件集、内容及修改时间不变。
- 八路同批重投保持幂等。三种目录路径下共 48 次并发读取，跨进程写锁保持有效。六进程基于同一前版竞争，一次成功、五次冲突，无孤立原件。
- 实测 47656 字节热日志，只读端拒绝回滚，写端重开后恢复并成功重试。

本结论只适用于上述实现提交和受信宿主、本地合成数据、SQLite 回滚日志的验证范围。归档及后续提交须按各自 SHA 单独核验。等待负责人验收，未启动 Phase 2。

## 归档复审及第一轮负责人验收

**归档基线**　[e700014207a4a16bc1bb36a0dd25525f63ccd3b2](https://github.com/lulu-cloud/DataX/commit/e700014207a4a16bc1bb36a0dd25525f63ccd3b2)

第一轮交接记录确认，独立 Reviewer 复核归档增量、累计差异、历次修复与[对应 CI 作业](https://github.com/lulu-cloud/DataX/actions/runs/51633411619/job/159598058905)，并在隔离副本重新验证六项问题、跨进程竞争及热日志恢复。结论 PASS，P0、P1、P2 均为 0。

负责人于第二轮任务中明确验收第一轮交付，并授权 DataX Phase 2。上述结论只覆盖 Phase 1，后续提交另行评审。
