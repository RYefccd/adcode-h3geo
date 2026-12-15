-- ============================================================================
-- filter+sample 组合缺陷：最小复现矩阵（DuckDB 版本见首行输出）
-- 现象假设：ROWS 模式 reservoir 采样被优化器下推到 FILTER 之下
--   → 语义变为「对全表抽 n 行再过滤」，行数 ≈ n × 过滤选择率（而非恰好 n）
--   → 选择率 ~0.15% 时实测 0-1 行（生产审计首跑实证）
-- 载荷：10 万行，grp = id % 100 → grp=99 的人口恰 1,000 行（选择率 1%）
-- ============================================================================
-- ★ 结果（2026-12-15 实测，DuckDB v2.0.0）：
--   A 无过滤 = 恰 100 ✓（reservoir 基线正确）
--   B 过滤+ROWS采样同子查询 = 0 行（期望 100）；重复 12 次 mean 0.92 / min 0 / max 2
--     ——统计指纹 = 100 × 选择率 1% ≈ 1，是「下推语义」的指纹而非 reservoir 指纹
--   EXPLAIN 实锤：Reservoir Sample(100 rows) 位于 Filter(grp=99) 之下；
--     对照（无过滤）计划中 Reservoir 直接骑在 Seq Scan 上——下推证据
--   C 物化后抽样 = 恰 100 ✓（正确语义 workaround）
--   E 全选过滤（选择率 100%）= 100 ✓（行数 ∝ 选择率的范围刻画成立）
--   D 百分比模式 1%+过滤 = 0~42 行（两次运行实测，块级采样随机性）——另有机理
--     （非下推）：块级采样粒度（D4 无过滤 1% = 2,048 行 = 恰好一个 2,048 行 chunk；
--     D2 10%/D3 50% + 过滤表现正常 103/448）——小百分比 × 小过滤集期望 ~10 行
--     但实测高方差（0 与 42），是采样粒度固有属性，非 reservoir 语义破坏
--   J 直接形态（无子查询包装）= 2 行 ✓ 同病；REPEATABLE 语法本版不支持
--   K threads=4 + preserve_insertion_order=false 下复现（5 次均值 0.8）
--     → 与会话线程/保序设置无关，默认设置即触发
-- 范围：DuckDB v2.0.0 默认设置可复现；影响 ROWS 模式 reservoir 采样 × 任意过滤
--   （WHERE / JOIN 条件）；无过滤、物化后抽样不受影响；百分比模式非本 bug
--   但块粒度对小集小百分比同样危险
-- 危害：静默少行（无报错、无警告）——依赖「恰好 n 行」语义的代码静默失真
-- workaround：过滤结果先物化（CREATE TEMP TABLE / 物化 CTE）再抽样；或百分比采样
--   （注意块粒度）；本数据集两套构建管线的现有 USING SAMPLE 用法均无过滤（未中招）
-- 上游核对：未验证更新版本是否已修（本机单版本安装）；提交上游前先在最新版复测
-- ============================================================================

.timer on
SELECT version() AS duckdb_version;

CREATE OR REPLACE TABLE t AS SELECT i::BIGINT AS id, i % 100 AS grp FROM range(100000) s(i);

-- A 基线：无过滤（期望恰好 100）
SELECT 'A_no_filter' AS tag, count(*) AS n FROM (SELECT * FROM t USING SAMPLE 100 ROWS);

-- B 复现主案：过滤+抽样同子查询（期望 100；假设下 ≈ 100 × 1% = 1）
SELECT 'B_where_plus_sample' AS tag, count(*) AS n
FROM (SELECT * FROM t WHERE grp = 99 USING SAMPLE 100 ROWS);

-- C 对照：先物化过滤结果再抽（正确语义，期望 100）
CREATE OR REPLACE TABLE t99 AS SELECT * FROM t WHERE grp = 99;
SELECT 'C_materialize_first' AS tag, count(*) AS n FROM (SELECT * FROM t99 USING SAMPLE 100 ROWS);

-- D 对照：百分比采样 + 过滤（块粒度机理，期望 ≈ 10，实测 0）
SELECT 'D_percent_plus_filter' AS tag, count(*) AS n
FROM (SELECT * FROM t WHERE grp = 99 USING SAMPLE 1%);

-- E 宽过滤对照（选择率 100%，期望 ≈ 100——检验「行数 ∝ 选择率」的范围刻画）
SELECT 'E_selective_100pct' AS tag, count(*) AS n
FROM (SELECT * FROM t WHERE grp >= 0 USING SAMPLE 100 ROWS);

-- F 统计指纹：B 重复 12 次——假设成立则均值 ≈ 1，正确实现应恒 100
SELECT 'F_repeat12_mean' AS tag, round(avg(n), 2) AS mean_n, min(n) AS min_n, max(n) AS max_n
FROM (
    SELECT count(*) AS n FROM (SELECT * FROM t WHERE grp = 99 USING SAMPLE 100 ROWS)
    UNION ALL SELECT count(*) FROM (SELECT * FROM t WHERE grp = 99 USING SAMPLE 100 ROWS)
    UNION ALL SELECT count(*) FROM (SELECT * FROM t WHERE grp = 99 USING SAMPLE 100 ROWS)
    UNION ALL SELECT count(*) FROM (SELECT * FROM t WHERE grp = 99 USING SAMPLE 100 ROWS)
    UNION ALL SELECT count(*) FROM (SELECT * FROM t WHERE grp = 99 USING SAMPLE 100 ROWS)
    UNION ALL SELECT count(*) FROM (SELECT * FROM t WHERE grp = 99 USING SAMPLE 100 ROWS)
    UNION ALL SELECT count(*) FROM (SELECT * FROM t WHERE grp = 99 USING SAMPLE 100 ROWS)
    UNION ALL SELECT count(*) FROM (SELECT * FROM t WHERE grp = 99 USING SAMPLE 100 ROWS)
    UNION ALL SELECT count(*) FROM (SELECT * FROM t WHERE grp = 99 USING SAMPLE 100 ROWS)
    UNION ALL SELECT count(*) FROM (SELECT * FROM t WHERE grp = 99 USING SAMPLE 100 ROWS)
    UNION ALL SELECT count(*) FROM (SELECT * FROM t WHERE grp = 99 USING SAMPLE 100 ROWS)
    UNION ALL SELECT count(*) FROM (SELECT * FROM t WHERE grp = 99 USING SAMPLE 100 ROWS)
);

-- G 算子顺序实锤：FILTER 之下出现 SAMPLE（下推）
EXPLAIN SELECT * FROM t WHERE grp = 99 USING SAMPLE 100 ROWS;

-- H 计划对照：无过滤时 SAMPLE 的位置（直接骑在 Seq Scan 上）
EXPLAIN SELECT * FROM t USING SAMPLE 100 ROWS;
