# OmniRisk

> **MIT License · 纯非平稳时间序列统计学、风控度量、跨大师正反案例图与决策审计开源工程，不构成任何投资建议。**

跨 **A 股 / 美股 / 加密（Crypto）** 的个人决策控制系统：将**确定性 FSD 生存护栏（左脑算法）**、**4 种游戏模式标尺**、**104 笔跨大师与 A 股景气周期显式正反案例图（专有数据）**、**严格防泄露回测内核** 与 **未来信息后验复盘账本** 解耦在 **数据无关 MCP 协议** 之下——外部数据源（WorkBuddy 金融连接器）与底座大模型越强，你的系统越强。

---

## 核心能力（v0.3 多模式完整版）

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
5. **11 个数据解耦 MCP 工具（无缝对接 WorkBuddy / Antigravity / Cursor）**
   - 详见 [docs/WORKBUDDY_SETUP.md](docs/WORKBUDDY_SETUP.md) 与编排 Skill [skills/omnirisk-invest-review/SKILL.md](skills/omnirisk-invest-review/SKILL.md)。

---

## 快速上手

```bash
# 1. 打开全中文交互式网页工作台（强烈推荐先看这个）
uv run omnirisk web

# 2. 校验全部 104 笔 YAML 案例并重编 SQLite 正反图谱
uv run omnirisk validate

# 3. 按「景气成长模式」检索 A 股与成长大师正反照妖镜
uv run omnirisk query --mode growth_momentum --limit 6

# 4. 以后用 Skill 跑出新复盘文档，一键增量入库并刷新网页
uv run omnirisk ingest <你的复盘文档目录>
uv run omnirisk web

# 5. 运行全套单元测试（含 104 笔校验、游戏模式路由、<1e-12 防泄露门禁与 11 工具 MCP 链路）
uv run pytest -v

# 6. 启动本地 MCP 服务（供 WorkBuddy / Antigravity 挂载）
uv run omnirisk mcp
```
