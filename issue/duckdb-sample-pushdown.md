<!-- DuckDB Bug Report 提交稿（按 duckdb/duckdb Bug Report 模板字段组织，逐段粘贴） -->
<!-- 提交前：① 在最新版 DuckDB 复测随附 repro 脚本（本稿验证于 v2.0.0）；② 填写末尾 Full Name / Affiliation；③ 删除全部 HTML 注释段 -->

## What happens?

`USING SAMPLE n ROWS` (reservoir sampling, exact-n semantics) combined with a filter in the same query silently returns far fewer than n rows — the row count is ≈ n × (filter selectivity) instead of exactly n. `EXPLAIN` shows the optimizer pushing the `Reservoir Sample` operator **below** the `Filter`:

```
broken plan (EXPLAIN)               correct plan (no filter)
Projection                          Reservoir Sample (100 rows)
  └─ Filter (grp = 99)                └─ Seq Scan
      └─ Reservoir Sample (100 rows)
          └─ Seq Scan
```

Semantics change from "sample n rows of the filtered population" to "filter the sample of the full population". Reservoir sampling is not pushdown-safe, so the result set is silently wrong — no error, no warning.

## To Reproduce

Self-contained; runs in the CLI. A full evidence script is attached (`duckdb_sample_pushdown_repro.sql`).

```sql
-- 100,000 rows; grp = 99 population is exactly 1,000 rows (selectivity 1%)
CREATE OR REPLACE TABLE t AS SELECT i::BIGINT AS id, i % 100 AS grp FROM range(100000) s(i);

-- Baseline, no filter: exactly 100 rows (correct)
SELECT count(*) FROM (SELECT * FROM t USING SAMPLE 100 ROWS);
-- → 100

-- Bug: filter + sample in the same query. The filtered population is exactly 1,000
-- rows, so reservoir sampling must return exactly 100 rows — got 0.
SELECT count(*) FROM (SELECT * FROM t WHERE grp = 99 USING SAMPLE 100 ROWS);
-- → 0

-- Statistical fingerprint, 12 repeats of the query above:
-- mean 0.92, min 0, max 2  (≈ 100 × 1% selectivity — the fingerprint of
-- "sample of the full table, then filter"; a correct reservoir of the filtered
-- set would return exactly 100 every time)

-- EXPLAIN: Reservoir Sample sits BELOW the Filter
EXPLAIN SELECT * FROM t WHERE grp = 99 USING SAMPLE 100 ROWS;

-- Row count scales with selectivity: a 100%-selective filter returns all 100
SELECT count(*) FROM (SELECT * FROM t WHERE grp >= 0 USING SAMPLE 100 ROWS);
-- → 100

-- Correct result via workaround: materialize the filtered population first
CREATE OR REPLACE TABLE t99 AS SELECT * FROM t WHERE grp = 99;
SELECT count(*) FROM (SELECT * FROM t99 USING SAMPLE 100 ROWS);
-- → 100
```

## Scope (all verified on this version)

| Form | Result |
| --- | --- |
| `ROWS` sample + `WHERE`, same query | broken: ≈ n × selectivity rows |
| same, direct form (no subquery wrapper) | broken |
| `ROWS` sample, no filter | correct (exactly n) |
| filtered population materialized first, then sampled | correct |
| 100%-selective filter | n (row count scales with selectivity) |
| `threads = 4` / `preserve_insertion_order = false` | still broken; also reproduces under default settings |

Note: `USING SAMPLE x%` + filter behaves differently (block-granularity sampling) and is not part of this report.

## Expected behavior

`SELECT … WHERE <filter> USING SAMPLE n ROWS` returns exactly `min(n, |filtered population|)` rows drawn from the **filtered** population.

## OS

Windows x86_64 (CLI binary).

## DuckDB Version

v2.0.0 (output of `SELECT version()`). Only this version was available locally; not yet re-tested on newer releases.

## DuckDB Client

CLI (`duckdb` command line).

## Full Name

【填写】

## Affiliation

【填写】
