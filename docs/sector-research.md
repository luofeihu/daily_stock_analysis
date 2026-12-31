# 行业研究：项目空间、收入增量、量能与接力观察

这是独立、离线、可复算的研究入口，不是单股建议、自动交易、实时行情或预测。默认的 `main.py`、大盘复盘、调度、通知、API、历史记录和 AnalysisContextPack 均不变。只有显式输入文件才执行；无需 API Key、LLM、数据库或 provider。

## 运行

在仓库根目录：

```sh
python main.py sector-research docs/examples/sector_research.synthetic.json > sector-report.json
# Equivalent standalone entry point:
python -m src.sector_research docs/examples/sector_research.synthetic.json
python -m unittest tests.test_sector_research tests.test_market_phase_prompt
```

示例数据和公司均为虚构；其中 primary 是用于测试来源分级逻辑的标签，不代表真实文件。退出码 0 表示报告成功生成，不代表每个数据块可用；查阅各块 `status`、`reason`。2 表示输入格式/口径非法或文件读取失败。显式加 `--require-point-in-time-market`，当行情不是完整、原始证据支持的 point_in_time 样本时仍输出 JSON 诊断，但退出 3，便于生产任务门禁。该选项只校验行情块，不能代替产业/ETF 数据验收。不要将实际研究数据、带授权的源 URL、账户信息写到公开仓库。

## 从现有 DSA 数据转换

| 目标 | 可复用的现有输入 | 必须补齐/不能替代 |
| --- | --- | --- |
| 股票日线 | `data_provider/base.py` 的 `get_daily_data` 统一入口；标准化日线 `date / amount / pct_chg` | 统一复权/收益口径；百分数转小数；成交**额**换算同一币种绝对金额，不用成交量或换手率替代 |
| 最近完整交易日 | `src/core/trading_calendar.py` 的 `MarketPhaseContext.effective_daily_bar_date` 与 `is_partial_bar` | 取得该交易日所在市场的实际收盘时间和时区；盘中不输入当天未完成日线 |
| 市场宽度与成交额占比 | 固定行业成分；`get_market_stats().total_amount` 和 `get_main_indices().change_pct` 可用于同日快照 | 核实同口径全市场成交额与基准指数日收益；成分名单首次公开日，不用今天名单回填历史 |
| 行业和个股项目 | 公告/采购/财报/产品资料的实际文本和披露时间 | 人工核对项目 ID、金额范围、交付、认收率、是否重复；新闻/LLM 摘要不能升为原始证据 |
| ETF | 交易所或基金管理人同日份额及单位净值 | ETF 每日成交额、基金净值涨幅都不能代替基金份额 |
| 输出 | JSON 的 events / project_progress / scenarios / market | 下游可保存为专题研究档案或人工复盘；当前不并入 DSA 单股交易建议/推送 |

对已通过完整交易日/数据来源审核的标准日线记录，可直接调用转换函数：

```python
from src.sector_research import member_from_daily_bar
member = member_from_daily_bar(
    "DEMO", {"date": "2025-01-07", "amount": 5.5, "pct_chg": 2},
    session_close="2025-01-07T15:00:00+08:00", amount_multiplier=10000)
# 假设来源成交额单位是万元，结果为 turnover=55000, return=0.02。
# 实际必须核对各 provider 对 amount 的单位，不能从价格或成交量反推。
```

成交额分母同样按来源实际单位换算；指数涨幅原始百分数除以100。将转换结果写入对应快照 members，保存源与时间，执行 CLI。

### 批量导入标准日线表

已有 DSA DataFrame（或其 CSV 导出）可以直接进入 CLI，无须手工写每个 member。先填写 JSON 中固定成分、两个完整交易日、全市场分母、基准收益、每个快照的 evidence_id 和对应真实来源/公开时刻；再按下列格式导出 CSV（列名严格，代码保持字符串，日期 YYYY-MM-DD）：

```csv
code,date,amount,pct_chg,amount_status,return_status,evidence_id
DEMO-A,2025-01-06,20,3,available,available,prior
DEMO-A,2025-01-07,40,5,available,available,current
```

这两行只是虚构格式示例，完整导入需为每个成分、每个交易日提供一行。两日需属于相同的市场和成交额单位。执行：

```sh
python main.py sector-research INPUT.json --daily-bars daily.csv --amount-multiplier 1
```

程序只用 CSV 替换对应两日成员数据，不改变 JSON 中的分母、基准、证据或场景；不能把错误日期、重复标的、不同批次、估算成交额或缺失值填成零。输出 `market.daily_bar_import` 明示覆盖数与排除原因，任一成员缺失即不输出量能阶段/接力。实际量纲按 provider 文档、实测和完整交易日确认；例如 Efinance 的日线 amount 与 `get_market_stats().total_amount` 使用的亿单位必须分别转换。当前分支 `YfinanceFetcher` 的 amount 用 volume×close **估算**，不可标 available；部分源在 amount 缺失时也会填 0，须标 missing，不能直接当实际成交额。若涨跌幅由历史收盘计算，必须有真实上一交易日收盘，不能把首行 fillna(0) 当实测。

### 回顾性工程样本与生产门禁

有日期明确的公开收盘报价、但没有事先冻结的成分名单时，仅能做描述性工程回放。在 `cohort.selection_mode` 显式填 `retrospective_sample`，对应证据必须是 `assumption`（样本选择在当前研究时刻发生）。此时程序照常复算成交额占比、广度、相对收益，但不会产生历史阶段或接力信号：`stage=retrospective_observation_only`，所有候选 `role=not_evaluated_retrospective_sample`，整体状态 estimated。缺失、时间不匹配、未来来源等检查继续生效。默认严格模式 point_in_time 不变，事后选股不能冒充事前候选。

可使用交易所公开收盘报表（优先）或带交易日/完整收盘/统一市场统计口径的媒体报价（标 secondary）做离线导入；成交额分母保持同一市场范围，明确币种及金额单位。二手报道只用于低级别证据复算，不代替交易所原始行情。实际抓取失败时保留 missing/fetch_failed，不用其他日期代替。若不知道原始发布时间，录入实际捕获时刻作为 published_at，不回填假想历史时刻。对于无人值守工作流：

```sh
python main.py sector-research INPUT.json --daily-bars daily.csv --amount-multiplier 1 --require-point-in-time-market
```

只有完整、原始行情证据支持、事先冻结成分的报告才退出 0；二手或事后样本退出 3（JSON 仍可查看），不是交易授权。即使通过此门禁，也不代表真实行情接口已接通或行业商用验证通过。

下载最新日线并不能获得历史发布日期。历史回放必须保留当时快照的已知时间（含修订/补报）；没有可靠的已知时间就标 missing，不做假回测。当前入口不会自动获取数据，也不会替用户猜测成员、市场分母或标记证据真伪。

## 输入契约（schema_version=1）

按完整例子 `docs/examples/sector_research.synthetic.json` 生成自己的 JSON。顶层：

- `as_of`：信息截止时刻，ISO 8601 且必须带时区；`sector`、`currency`（统一币种代码）。
- `evidence`：证据列表，`id` 唯一、不含敏感信息；`source_type` = primary / secondary / assumption；`source` 为来源标识（原文链接或文档 ID）；`observed_at` = 数据测量时间（事件对应发生/确认时间），`published_at` = 首次可使用的公开或采集时间。不允许 published 早于 observed，截止时间之后的内容不得用于计算。状态沿用现有 pack 质量词：available、estimated、missing、stale、partial、not_supported、fallback、fetch_failed；只有前两者进入计算，且次级来源/估计不标 primary available。市场和 ETF 必须为实际观测，不能用 assumption 补齐。
- `events`：`id` 唯一，`project_id`、`description`、`commercial_stage`、`evidence_id`。C0 概念，C1 验证，C2 合同，C3 交付/验收/回款（必须在描述写明**哪个**），C4 重复商业化/经济性兑现。阶段由录入者依据原始证据标注，非 NLP 自动提取。按披露时间排序，项目以最近原始证据确认阶段（可降级），同一时刻互相冲突则未知。不同来源计数不是独立信号数、也不代表传播热度。
- `scenarios`：每个场景 ID 唯一，明确等长可比 baseline_period / scenario_period；projects 按终端预算项目去重，单位、价格、交付比率及其两期证据 ID。companies 按 company_id + project_id 去重，填写两期价值份额、供应份额、认收比率及证据。互斥供应链分配合计不能超过项目终端价值；重复预算或供应链上下游流水不能相加。分场景、不同价值链层级请分别测算。
- `market`：明确 `universe`、`currency`；固定 `cohort` 要在 prior 快照收盘时已经知道名单。prior/current 两日 `session_close` 及 `expected_current_close`（真实最近完整交易日收盘）带时区；两快照 full_session=true、相同 currency/universe、正数 market_turnover、同口径 benchmark_return；所有成分都要有 code、return（小数，如 2%=0.02）、turnover（金额）；每次快照一个可追溯的数据批次 evidence_id，测量时刻需等于当次 session_close。零成交额可录入；缺少一只就不产生阶段及接力。ETF 每只基金份额/单位净值各自配证据，同日同口径；ETF 缺失不影响独立市场量能指标。

## 公式与判据

行业某场景：项目当期支出=单位数量×单价×交付比例。行业净增支出=同口径项目场景当期支出之和−基期支出之和；不是计划总投资、合同金额或已确认收入。公司项目收入=支出×产品价值份额×供应份额×确认比例。公司增量=场景公司收入−基期公司收入，缺少任一公司项目不汇总为 0；公司总计仅是输入项目合计，不是全部公司收入。举例场景总支出 1215 万元、基期 800 万元，增量 415 万元；虚构公司映射增量约49.63万元。

行情：

- 量能占比=固定成分当日成交额/同范围全市场成交额；比较两日占比比率。上涨广度=上涨成分数/固定成分数（平盘计入分母）；等权收益−同期基准收益为相对收益，不等同官方行业指数。
- 占比比率≥1.25、广度≥60%、等权跑赢基准为 expansion_candidate；占比比率≥1.25 且广度<50%或相对收益≤0为 high_turnover_divergence；占比比率≤0.80 且相对收益≤0为 contraction_candidate；其他 mixed_or_unconfirmed。
- 两日相对收益均正且当前成交额不少于成分平均，标 persistent_strength_candidate；前日未跑赢而今日相对收益≥2百分点、成交额≥前日1.5倍，标 relay_strength_candidate。零前日成交额不计算倍数。未满足不是做空信号。阶段/候选阈值均为公开、未拟合的研究假设，需使用更多固定成分历史快照前向验证，不是行情空间上限或收益承诺。
- ETF 份额变化与量能独立：AUM变化 = 基期份额×(当期NAV−基期NAV) + (当期份额−基期份额)×当期NAV。第二项是估算份额影响，不是实际现金流。示例份额1000→900而NAV1→1.2，AUM仍增80；份额影响−120，价格影响+200。成交额、份额、融资、龙虎榜不可相加为所谓主力净流入。
- 所有场景只供研究、模拟与反证。不可据此直接判断买卖、推荐仓位或自动执行；没有真实数据源接入和滚动回测，不声称识别正确率。

English quickstart: run `python main.py sector-research docs/examples/sector_research.synthetic.json`. The input and result use English JSON field names. All sample values are synthetic; scenarios are conditional, turnover is not net capital inflow, and missing or future data never becomes zero. Use fixed point-in-time cohorts, complete trading sessions and comparable spend/revenue periods. This is an opt-in offline research module, not a live provider, strategy, advice, or signal/notification integration.

回滚：停止使用独立 `sector-research` 子命令，或 revert 本次改动；没有环境变量、数据库迁移及持久化格式变更。
