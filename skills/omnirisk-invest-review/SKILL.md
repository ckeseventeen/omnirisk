---
name: omnirisk-invest-review
description: >-
  串联宿主已有金融数据连接器（Wind / 大智慧 / 通联 / 聚源 / 华尔街见闻 / 东财妙想等）与本地
  OmniRisk MCP Server，按 4 种「游戏模式」（深价值 / 景气成长 / 趋势波段 / 尾部期权）执行跨
  A股/美股/加密的确定性风控体检、104 笔跨大师与 A 股景气周期正反案例照妖镜检索、
  真实行情防泄露回测、T0 盲态决策冻结以及未来真实走势自动复盘。
---

# OmniRisk v1.0 个人金融 Harness 编排指南

当用户让你「体检某只标的/持仓」「查历史大师正反案例」「跑真行情护栏回测」「锁定 T0 决策」「执行多因子定时巡检」或「用最新行情复盘旧决策」时，**严格按以下 Harness 状态机编排，严禁自己口算风险指标或绕过硬门禁**。

## 绝对纪律
1. **强制走 Harness 硬门禁状态机**：所有买前体检与决策落账优先走 `harness_start_audit` → `harness_submit_proposal` → `harness_commit_session`。若门禁返回 `BLOCKED`（超等风险上限、缺可量化证伪条件、`PSI 红灯` 超仓、无一手证据或含违规荐股词），**必须按拦截项整改，严禁擅自替用户签字覆写**！
2. **先定游戏模式，绝不用错尺子**：**严禁把巴菲特 10 倍 PE 深价值标尺一刀切套在 A 股/美股景气成长股上！** 每次体检先确认 `game_mode`（`deep_value` / `growth_momentum` / `trend_swing` / `tail_option`）。
3. **绝不口算风控与回测指标**：概率分布、止损触碰率、等风险仓位、因果三态、`PSI` 漂移、14 个正交因子与 Brier Score 全部由 `omnirisk` MCP 计算。
4. **绝不输出投资建议**：禁止出现“强烈推荐/建议买入/建议卖出/目标价/必涨/稳赚”等无证证券咨询措辞（代码级 `compliance_text_gate` 会直接拦截）。
5. **个人错题优先**：若 `DecisionContext` 召回了 `personal_failure_recalls`（用户自己过往复盘沉淀的错题），**必须在报告最醒目位置优先警示**！

---

## 流程 A：单标的 / 跨市场买前红队体检与硬门禁落账（最常用）

1. **拉取真行情与一手事实**：用宿主已挂载的金融连接器拉取目标标的近 1–3 年前复权日线 OHLCV 与关键一手财务/订单事实（缺失如实标注 `unverified`，严禁编造）；
2. **调 `harness_start_audit(symbol, market, game_mode, bars=...)`（一键编译全量上下文）**：
   - 自动计算左脑三态、`PSI`、20 日 `[P10,P50,P90]`、等风险上限、14 个正交因果因子（含 IC 衰减自动降权）、当前组合敞口、近期事件窗口、并优先召回**个人历史错题** + 同模式大师正反案例，返回 `session_id`；
3. **输出大白话红队体检报告（Pre-Mortem）**：亮明游戏模式 → 优先亮个人历史错题（如有）→ 报左脑硬数字与 14 因子综合态 → 呈同模式正反案例对照 → 列出 **3 条可量化/可核实证伪条件**；
4. **硬门禁裁决与冻结**：
   - 用户确认 `BUY / SELL / HOLD / PASS`、仓位与主观胜率后，调 `harness_submit_proposal(session_id, ...)` 接受 7 道代码级硬门禁检验；
   - 若返回 `BLOCKED`，向用户清晰列出被拒原因与建议调整方案（绝不擅自覆写；仅当用户本人明确坚持并给出理由时，才传 `override_ack=True, override_rationale=...`）；
   - 通过后调 `harness_commit_session(session_id)` 永久冻结进 `ledger.db` 并导出 Markdown 契约。

---

## 流程 B：用真实行情跑三线防泄露回测并刷新网页工作台

1. 用宿主金融数据 MCP 拉取用户指定的 2–4 个跨市场标的（例如 `510300` + `NVDA/QQQ` + `BTC` + `黄金/国债`）至少 2–3 年日线 OHLC；
2. 调用 `run_backtest_from_ohlc(assets_bars, refresh_workbench=True)`；
3. 向用户汇报三条线对照（FSD 生存护栏 vs 无脑等权基线 vs 漏写 `.shift(1)` 作弊曲线）的最大回撤、最长水下天数与 `N_eff`，并提示用户直接刷新浏览器查看最新 `workbench.html` 第 4 页的真实行情图。

---

## 流程 C：未来信息自动后验复盘（T0 + Δt）

1. 先调 `get_ledger_calibration_summary()` 查看历史冻结的 $T_0$ 决策（含当时的 `game_mode`）及冻结日期；
2. 调宿主金融数据 MCP 拉取该标的从 `created_at` 次日至今日的真实未来 OHLC 序列 `future_bars`；
3. 与用户确认当初逻辑本身是否合理（`logic_was_sound`），调用 `replay_decision_with_future_ohlc(decision_id, future_bars, logic_was_sound)`；
4. 展示真实区间收益、最高浮盈 `MFE`、最大盘中插针浮亏 `MAE`、是否盘中击穿止损、**2×2 逻辑×运气归因象限**（警惕“逻辑错但靠运气赚钱”的毒糖果！）以及更新后的个人 **Brier Score**。

---

## 流程 D：T0 历史大师盲测训练

1. 调 `get_blind_case_dossier(case_id)` 仅展示匿名 $T_0$ 情境，**严禁剧透大师、公司真名和结局**；
2. 等用户写下游戏模式判断、方向、主观胜率与证伪条件后，再调 `reveal_blind_case_outcome(case_id)` 揭晓未来与检查点。

---

## 流程 E：WorkBuddy 定时多因子量化监控与因子 IC 巡检

当用户通过 **WorkBuddy 定时任务** 或手动指令让你「执行一次三市场多因子巡检」「跑监控雷达」或「查因子 IC 有没有衰减」时：

1. **一次工具调用扫完全池**：直接调 `run_watchlist_monitor_scan(respect_market_hours=..., send_notifications=True)`（自动扫 `config/watchlist.yaml` 里的 A股/美股/Crypto 标的，算 14 个严格因果正交因子、Walk-Forward 元标签胜率、等风险仓位上限、更新 DuckDB、结算历史信号，并按 `~/.omnirisk/notify.env` 自动推钉钉/飞书）；
2. **智能分级汇报（省 Token 不废话）**：
   - 若 `radar` 中**无任何标的 `should_alert == true` 且无 `position_alerts`**：输出一张简洁的三市场多因子雷达总表（标的、价格、三态/PSI、综合得分、元标签胜率、等风险上限、前 2 驱动因子）即可结束；
   - 若有标的触发 `should_alert == true` 或 `position_alerts`（如跌破证伪红线 / 止损位 / 多因子共振）：对该标的立即补充调 `query_case_graph(game_mode=...)` 及宿主财经新闻/公告连接器，解释触发原因、给出同模式正反案例提醒与 3 条证伪检查点；
3. **定期体检因子衰减**：每周或盘后调 `get_factor_ic_telemetry(horizon_bars=5)` 汇报各因子的滚动 Spearman Rank IC、ICIR、衰减状态（`HEALTHY / WATCH / DECAYED`）及元标签 Brier 分。
