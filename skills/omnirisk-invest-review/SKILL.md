---
name: omnirisk-invest-review
description: >-
  串联宿主已有金融数据连接器（Wind / 大智慧 / 通联 / 聚源 / 华尔街见闻 / 东财妙想等）与本地
  OmniRisk MCP Server，按 4 种「游戏模式」（深价值 / 景气成长 / 趋势波段 / 尾部期权）执行跨
  A股/美股/加密的确定性风控体检、104 笔跨大师与 A 股景气周期正反案例照妖镜检索、
  真实行情防泄露回测、T0 盲态决策冻结以及未来真实走势自动复盘。
---

# OmniRisk 决策体检与未来复盘编排指南（v0.3 多模式版）

当用户让你「体检某只标的/持仓」「查历史大师正反案例」「跑真行情护栏回测」「锁定 T0 决策」或「用最新行情复盘旧决策」时，**严格按以下流程编排，严禁自己口算风险指标或输出买卖荐股建议**。

## 绝对纪律
1. **先定游戏模式，绝不用错尺子**：**严禁把巴菲特 10 倍 PE 深价值标尺一刀切套在 A 股/美股景气成长股上！** 每次体检必须先判定或向用户确认 `game_mode`，并调用 `get_game_mode_rubric(game_mode)` 按对应玩法的规则做红队审计。
2. **绝不口算风控与回测指标**：概率分布、止损触碰率、等风险仓位、因果三态、`PSI` 漂移、相关性与 Brier Score 必须全部交由 `omnirisk` MCP 工具计算。
3. **绝不输出投资建议**：禁止出现“建议买入/卖出/目标价/强烈推荐”等无证证券咨询措辞；永远定位为**风险度量、反共识证伪与决策审计**。
4. **强制信源分级与反面案例**：引用历史案例时必须保留 `primary / secondary / disputed / unverified` 标记，且必须同时呈现**同游戏模式下的正面样本与反面照妖镜**。

---

## 流程 A：单标的 / 跨市场组合买前红队体检（最常用）

0. **先定「游戏模式（`game_mode`）」并取专属标尺（必做第一步）**：
   - 根据用户意图或标的当前阶段，归类到 4 种模式之一（若用户未说明，先给出最合理的模式判断并在报告开头明示，支持用户一键切换）：
     - `deep_value`（**深价值 / 危机错杀**）：低估值折价、困境反转、高股息现金流、安全边际重仓；
     - `growth_momentum`（**景气成长 / S曲线主升**，**多数 A 股科技/制造/AI/机器人/新能源成长股默认适用**）：产业渗透率 5%→25% 奇点、海外/大客户 Capex 驱动、季度利润加速；**绝不因静态 PE > 15–20 倍就一票否决**，重点审计“真业绩加速 vs 纯题材画饼”、“全行业扩产产能过剩”、“拥挤度”与“轻仓+退出纪律”；
     - `trend_swing`（**宏观 / 趋势波段**）：央行流动性拐点、大宗/汇率/指数波段、动量轮动；
     - `tail_option`（**尾部对冲 / 极端非对称期权**）：小仓位（归零无伤）博弈早期颠覆性 S 曲线或黑天鹅保险。
   - 调用 `get_game_mode_rubric(game_mode)` 获取该模式的防误判警示、仓位退出铁律与必答红队问题。

1. **调宿主现成数据接口取真数**：
   - 使用宿主已挂载的金融数据 MCP（如 `wind-finance`、`dzh-mcp`、`datayes-data`、`gildata`、`wscnmcp`、`mx-ds-mcp` 等），拉取目标标的（以及用户现有核心持仓）**近 1–3 年日线前复权 OHLC**，标准化为：
     `[{"date": "YYYY-MM-DD", "open": float, "high": float, "low": float, "close": float}, ...]`
   - 同时提取 3–5 条客观现状事实：
     - 若是 `growth_momentum`：重点核查**近 2–4 个季度营收与归母净利同比是在加速还是减速**、毛利率趋势、新业务是否有**可核实的一手公告订单/已确认收入**（区分中际旭创真业绩 vs 鸿博股份未审计概念）、行业渗透率与全行业扩产/产能过剩迹象；
     - 缺失字段如实声明缺失，严禁编造。

2. **调 OmniRisk 左脑算确定性风控**：
   - 调 `evaluate_risk_ruler_from_ohlc(symbol, market, bars, horizon_days=20, stop_loss_pct=..., max_portfolio_tail_loss_pct=0.02)`；
   - 若用户提供了多市场持仓（如 A 股 + 美股 + 加密），调 `evaluate_regime_psi_from_ohlc(assets_bars)` 测三态、`PSI` 漂移灯与大跌压力日“假分散”相关性。

3. **调 OmniRisk 104 笔多模式正反图谱照妖镜**：
   - 必须带上 `game_mode` 调用 `query_case_graph(game_mode=..., tags=[...], keyword=...)`，强制拉出**同模式下的 `hop1_matches` + `hop2_counter_examples`**（例如 `growth_momentum` 下自动拉出德鲁肯米勒×英伟达/科网FOMO、欧奈尔×Syntex/7-8%止损、A股宁德时代/中际旭创 vs 隆基绿能产能过剩/鸿博股份业绩变脸）。

4. **用大白话输出红队体检报告（Pre-Mortem）**：
   - **报告开头先亮明「本次体检游戏模式」与对应尺子**：说明本次不拿错误标尺一票否决（例如 `growth_momentum` 下明确高 PE 不是死罪，核心看业绩加速与订单兑现）；
   - **报左脑硬数字**：当前市场状态与 `PSI` 绿/黄/红灯、20 日 `[P10, P50, P90]`、计划止损被正常波动洗出的概率（若 `stop_touch_prob` 偏高，提示不要用重仓配机械紧止损，改用等风险轻仓 + 结构/季报证伪退出）、等风险安全仓位上限、组合压力日相关性；
   - **呈同模式正反照妖镜**：眼前标的像哪笔同玩法封神案、又暗藏哪笔同玩法翻车案的隐患，明确回答 `get_game_mode_rubric` 给出的核心拷问；
   - **列出 3 条可程序化证伪条件**（如盈利加速证伪、一手订单/渗透率证伪、风控结构破位证伪）；
   - **明确决策审计待办**：询问用户选择 `BUY / SELL / HOLD / PASS`，确认后调 `commit_t0_decision(..., game_mode=...)` 锁进本地不可篡改 SQLite 账本（连 `PASS` 放弃买入也鼓励记账！）。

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
