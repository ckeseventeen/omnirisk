# OmniRisk

> **MIT License · 纯非平稳时间序列统计学、风控度量、跨大师正反案例图与决策审计开源工程，不构成任何投资建议。**

跨 **A 股 / 美股 / 加密（Crypto）** 的个人决策控制系统：将**确定性 FSD 生存护栏（左脑算法）**、**4 种游戏模式标尺**、**104 笔跨大师与 A 股景气周期显式正反案例图（专有数据）**、**严格防泄露回测内核** 与 **未来信息后验复盘账本** 解耦在 **数据无关 MCP 协议** 之下——外部数据源（WorkBuddy 金融连接器）与底座大模型越强，你的系统越强。

---

## 核心能力（v1.0 Personal Financial Harness 完整版）

0. **个人金融 Harness 运行时（代码级硬门禁 × 受控状态机 × 个人错题演化 × 模型 Eval 跑分场）**
   - `harness/context_compiler.py` 一键编译左脑风控、14 因子、持仓敞口、事件窗口、个人错题与 104 笔大师图谱；
   - `harness/policy_gate.py` + `config/policy.yaml` 强制执行 7 道代码级硬门禁（超仓、组合暴露、证伪严谨度、一手信源、PSI 红灯折半、事件窗口、合规措辞），支持显式带理由覆写留痕；
   - `harness/memory.py` 实盘复盘出逻辑失误/毒糖果/覆写亏损时自动蒸馏个人 YAML 错题至 `cases/personal/`，下次同模式优先召回；
   - `harness/eval_runner.py` 一键跑 104 笔 T0 盲测校准榜（支持 `rule_baseline` / 免 Key `manual_packet` / OpenAI 兼容 API）与 14 因子 `< 1e-12` 量化基准；
   - 6 页离线全中文控制台（`.omnirisk/workbench.html`）新增「多因子雷达与在线 IC」和「硬门禁日志与 Eval 榜」，MCP 工具扩展至 **17 个**。

1. **4 种游戏模式切换（拒绝拿 10 倍 PE 深价值标尺一刀切 A 股成长股）**
   - `deep_value`（深价值 / 危机错杀）· `growth_momentum`（景气成长 / S曲线主升）· `trend_swing`（宏观 / 趋势波段）· `tail_option`（尾部对冲 / 极端非对称期权）；
   - 通过 `get_game_mode_rubric` 与 `query_case_graph(game_mode=...)` 自动路由至同玩法正反样本、防错尺警示与轻仓/退出纪律。
2. **专有数据层（104 笔跨大师与 A 股周期案例 · 81 条显式正反边）**
   - 覆盖巴菲特、芒格、塔勒布、段永平、彼得·林奇、德鲁肯米勒、威廉·欧奈尔、索罗斯、达利欧、西蒙斯、迈克尔·伯里、保尔森、邓普顿、LTCM 以及 A 股景气周期正反标杆（宁德时代、中际旭创、隆基绿能、鸿博股份）；
   - 所有关键数据封装为带信源分级（`primary / secondary / disputed / unverified`）的 `Claim`，保留口径冲突与待补宏观缺口；
   - 显式强类型关系边（`COUNTER_EXAMPLE_OF` / `REUSES_PAYOFF_PLAYBOOK` / `CONTRASTS_WITH` / `SHARES_REGIME_MECHANISM`），2 跳检索自动拉出正面封神样本与反面照妖镜。
3. **一键打开的全中文离线交互工作台（`.omnirisk/workbench.html`）**
   - 4 个零黑话页面：📚 104 笔全景图谱库（支持按游戏模式一键筛选） / 🪞 买前正反照妖镜（含 A 股主升与纯题材证伪快捷场景） / 🕶️ T0 盲测飞行模拟舱（含本机 Brier 校准分） / 🛡️ FSD 生存护栏、交互式等风险仓位滑块与个人实盘账本；
   - 支持无缝切换到 WorkBuddy 喂入的真实行情回测快照。
4. **FSD 生存护栏 + 防自欺回测内核（`< 1e-12` 截断不变性门禁）**
   - 严格因果三态识别 + 金融风控 `PSI` 漂移三档灯 + 波动率缩放块自助风险刻度尺 + 大跌压力日相关性；
   - 强制 `T` 日出信号 → `T+1` 开盘成交、显式费率滑点、A 股跌停顺延、加密资金费率磨损，三线对照（护栏 vs 基线 vs 漏写 `.shift(1)` 作弊曲线）。
5. **17 个数据解耦 MCP 工具（无缝对接 WorkBuddy / Antigravity / Cursor）**
   - 详见 [docs/WORKBUDDY_SETUP.md](docs/WORKBUDDY_SETUP.md) 与编排 Skill [skills/omnirisk-invest-review/SKILL.md](skills/omnirisk-invest-review/SKILL.md)。
6. **跨三市场多因子量化监控底座（Route C · DuckDB Feature Store + 14 个严格因果因子 + 在线 IC 衰减监控）**
   - `factors/` 可插拔声明式因子注册表（微结构/订单流、波动率与半方差跳跃、衍生品/ETF 拥挤度、剥离 Beta 残差动量与跨市场传导），全部强制通过 `< 1e-12` 截断不变性门禁；
   - 状态条件化合成 + Walk-Forward L2-Logistic 元标签（Meta-Labeling）过滤 + 冷却防刷屏状态机 + 飞书/企业微信/Telegram 推送卡片 + `T+1/T+5/T+20` 在线 Rank IC / ICIR 衰减回填。

---

## 快速上手

```bash
# 1. 查看 14 个注册的严格因果正交因子
uv run omnirisk factors

# 2. 运行一次跨三市场双频多因子扫描（支持 --offline-demo 离线演示，或去掉直接拉公开真行情）
uv run omnirisk scan-once --offline-demo
uv run omnirisk scan-once --config config/watchlist.yaml

# 3. 查看已结算信号的在线因子 Rank IC、ICIR、Meta-Labeling Brier 与衰减灯
uv run omnirisk ic-report

# 4. 启动盘中双频守护监控（自动识别 A股 / 美股冬夏令时 / Crypto 7×24 时段）
uv run omnirisk watch --config config/watchlist.yaml --interval 300

# 5. 运行 Financial Eval 评测场（14 因子因果量化基准 / 104 笔 T0 盲测榜 / 门禁日志）
uv run omnirisk eval quant
uv run omnirisk eval blind --adapter rule_baseline --limit 24
uv run omnirisk harness-gates

# 6. 打开 6 页全中文交互式网页控制台 / 校验全部案例图谱
uv run omnirisk web
uv run omnirisk validate

# 7. 运行全套单元测试
uv run pytest -v

# 8. 启动本地 MCP 服务（17 个工具，供 WorkBuddy / Antigravity 挂载）
uv run omnirisk mcp
```
