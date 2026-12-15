# issue/

上游 issue 提交材料（**均未提交**，由维护者手动提交）。

| 文件 | 内容 | 状态 |
| --- | --- | --- |
| `duckdb-sample-pushdown.md` | DuckDB 核心缺陷提交稿（英文正文，按 duckdb/duckdb Bug Report 模板字段组织）：`USING SAMPLE n ROWS` 被优化器下推到 Filter 之下，过滤 + 采样静默返回 ≈ n × 选择率 行 | 待提交 |
| `duckdb_sample_pushdown_repro.sql` | 自包含复现脚本（10 万行合成表，`duckdb -f` 一次跑完输出证据矩阵 + 两份 EXPLAIN 对照） | 已验证 v2.0.0 |

## 提交前必做三件事

1. **在最新版 DuckDB 复测复现脚本**——本稿仅在 v2.0.0 验证；若最新版已修复，则归档不提交（维护者通常会首先要求这一点）；
2. 正文末尾 `Full Name` / `Affiliation` 占位符填写实名与单位；
3. 提交渠道：github.com/duckdb/duckdb → 选 Bug Report 模板，正文按模板字段逐段粘贴（What happens / To Reproduce / OS / DuckDB Version / DuckDB Client）。

## 提交后

把 issue 链接回填到本 README 的表格中（新增一列），并在 fence 仓的审计脚本注释中同步编号（两仓文字互见，不互链）。
