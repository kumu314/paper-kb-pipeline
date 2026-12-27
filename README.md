# Paper KB Pipeline

![Paper KB Pipeline：从论文流到研究线索。采集去重、引用关联、月报草稿。](docs/assets/paper-kb-pipeline-poster.svg)

**把每天刷过的 arXiv 论文，变成能检索、能回查的研究线索。**

面向需要长期跟踪技术主题的研究者和开发者：按类别采集论文元数据，在本地搜索标题和摘要、梳理作者与主题关系，最后从同一份语料生成月报草稿。不需要常驻服务；核心流程不需要 API Key。

[先看月报样例](reports/monthly-report-2026-12.md) · [快速上手](#quick-start) · [查看架构](#architecture) · [运行与数据边界](#operations)

| 你想做什么 | 项目能交付什么 |
| --- | --- |
| 找回那篇看过的论文 | 用 SQLite FTS5 检索标题与摘要，查作者、主题和细粒度标签 |
| 持续跟踪一个领域 | 按 arXiv 类别增量采集、按论文 ID 去重，按月聚合类别与主题 |
| 写一份可复核的研究简报 | 输出 Markdown 草稿，包含样本规模、主题分布、热门作者和近期论文 |

**已跑过的语料快照（2026-12-27）：** 149,193 条论文记录（2026 全年）、288,572 个作者名称节点、4,014,105 条合作边、17 类规则标签。这是维护者采集语料的历史快照，不是实时数据或随仓库下载的数据量。[构建报告](reports/knowledge-base-report.md) · [2026 年 11 月月报](reports/monthly-report-2026-11.md)

<a id="quick-start"></a>

## 快速上手

需要 Python 3.10+、Python 自带的 SQLite 支持 FTS5，以及可访问 arXiv 的网络。从仓库根目录运行。仓库不附数据库，第一步会生成本地数据。

```bash
git clone https://github.com/kumu314/paper-kb-pipeline.git
cd paper-kb-pipeline
python -m pip install arxiv duckdb

# 1. 先试一个类别；显式指定路径，后续构建复用同一份库
python -I tools/daily_collect.py --days 14 --per-topic 30 --topics cs.AI --db data/intelligence.db

# 2. 构建本地知识库（DuckDB → SQLite）
python -I tools/kg_build.py data/intelligence.db kg.db

# 3. 检查语料并搜索
python -I tools/kg_query.py stats
python -I tools/kg_query.py search "agent" 5
```

看到 `stats` 的非零论文数，就可以生成月报。把下面的 `2026-12` 换成 `trend` 中实际有数据的月份：

```bash
python -I tools/kg_query.py trend
python -I tools/kg_query.py report 2026-12 draft.md
```

如果搜索结果为空，先查 `stats`，再换关键词或扩大采样范围。首次采集没有数据时，先检查网络和采集输出，不要继续构建。

<a id="architecture"></a>

## 架构与核心模块

```text
arXiv API
    │ 按类别采集 / 规范化 ID / 去重
    ▼
DuckDB 源库（论文元数据）
    │ kg_build.py
    ▼
SQLite 知识库 kg.db ──► CLI 查询、月度趋势、Markdown 月报
    ├─ 全文索引
    ├─ 作者 / 类别 / 主题图谱
    ├─ 月度快照与细粒度标签
    └─ OpenAlex 被引次数（可选，单独补录）
```

| 入口 | 职责 |
| --- | --- |
| [`tools/daily_collect.py`](tools/daily_collect.py) | 逐类采集并写入 DuckDB；去除 arXiv ID 的版本后缀，已存在的记录不覆盖 |
| [`tools/kg_build.py`](tools/kg_build.py) | 从源库重建 SQLite 图谱、索引、月度快照和标签；保留已有被引记录 |
| [`tools/kg_query.py`](tools/kg_query.py) | 事实检索、作者合作、主题与标签查询、趋势及月报 |
| [`tools/backfill_citations.py`](tools/backfill_citations.py) | 为当前目录的 `kg.db` 补录 OpenAlex 被引次数；不是论文引用关系图 |

### SQLite 数据层

| 层 | 表 | 说明 |
| --- | --- | --- |
| 元数据与检索 | `papers`、`papers_fts` | 论文元数据副本；索引覆盖标题和摘要 |
| 知识图谱 | `nodes`、`edges` | 论文、作者、类别、主题；边类型为 `authored_by`、`co_author`、`in_category`、`in_theme` |
| 月度统计 | `monthly_stats`、`monthly_theme_stats`、`kg_stats` | 按月份统计类别、主题和有论文记录的日期数 |
| 规则分类 | `paper_labels`、`label_stats` | 内置 17 类，按标题和摘要匹配，一篇可有多个标签 |
| 外部数据 | `citations` | OpenAlex 的 `cited_by_count`、发表年份及拉取时间；重建时保留已有记录 |

DuckDB 是元数据源；SQLite 的前四层每次重建，`citations` 不从论文表推导。可给构建命令附加第三个参数 `my_labels.json`，格式为「标签名 → 正则表达式」。

<a id="cli"></a>

## 常用查询

所有命令在仓库根目录执行，默认读取当前目录下的 `kg.db`。

```bash
python -I tools/kg_query.py search "watermark" 10
python -I tools/kg_query.py author "Yang Liu" 5
python -I tools/kg_query.py coauthors "Yang Liu" 10
python -I tools/kg_query.py labels
python -I tools/kg_query.py label "Agent/智能体" 8
python -I tools/kg_query.py theme "安全/对抗" 8
python -I tools/kg_query.py trend-months
```

需要被引排名时，可在构建后运行补录，再查已成功匹配的记录；覆盖不全，服务拒绝请求或限流时以运行日志为准：

```bash
python -I tools/backfill_citations.py
python -I tools/kg_query.py top-cited 10
```

<a id="operations"></a>

## 运行与数据边界

**月报反映的是采集样本，不是整个研究领域。** `report` 会列出类别、主题、热门作者与最新论文。比较月份前，核对类别范围、每类采样上限、采集覆盖、已记录日期数，以及是否做过深度补采。有记录的日期数不是采集成功日历；除以天数也不会修复有偏的覆盖。维护者曾观察到约 −76% 的环比表象来自采样深度变化，不该直接当作领域趋势。

- **采集成功不等于每类都完整。** 有分类请求报错时，只要其他分类返回了记录，采集仍可能以成功退出。自动化时保留标准输出、检查逐类警告，不能只看退出码。
- **arXiv 请求与更新。** 逐类查询；`+` 不表示类别并集。维护者曾遇到搜索索引滞后 3–4 天和突发请求导致连接重置，实操以至少 3 秒间隔、失败后延迟 60–90 秒再试。去重用基础 arXiv ID 和 `INSERT OR IGNORE`，不覆盖旧记录或采集时间。
- **本地资源与 Windows 调度。** DuckDB 连接使用 2 GB 内存限制；大量回填前检查磁盘空间，磁盘写满可能使本轮写入回滚。Windows 任务计划程序按需启用 `StartWhenAvailable`、调整电池限制；无人值守的批处理重试可用 PowerShell 的 `Start-Sleep`，不要依赖可能等不到输入的 `timeout /t`。
- **OpenAlex 补录。** 按 DOI 批量核对，过滤器形式是 `doi:A|B|C`。已补录记录不会在下一次补录中重复请求，也不会在知识库重建时丢弃；这不是对历史被引次数的实时刷新。
- **解释边界。** 作者按名称聚合，未做同名消歧；规则标签能识别词语提及，不能代替人工判断论文主题；引用层只有被引次数，没有参考文献级引用边。
- **发布边界。** 数据库、日志和凭据不随仓库发布；代码只采集元数据（含摘要），不存论文正文。公开仓库提供代码和报告样例。

## 仓库结构

```text
tools/       采集、构建、查询、被引次数补录
reports/     构建报告与月报样例
docs/assets/ README 海报
```

代码采用 [MIT 许可证](LICENSE)；第三方来源的数据不因项目代码的许可而改变使用条款。
