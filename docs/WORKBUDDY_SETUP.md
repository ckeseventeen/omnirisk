# OmniRisk 接入 WorkBuddy / Antigravity / Cursor 指南

`omnirisk` 采用**数据解耦 MCP 架构**：行情与财报直接用你 WorkBuddy 里现成的金融连接器（如 `wind-finance`、`dzh-mcp`、`datayes-data`、`gildata`、`wscnmcp`、`mx-ds-mcp`）去拉，算完的 K 线直接喂给本地 `omnirisk` MCP Server，按你选定的**游戏模式**（深价值 / 景气成长 / 趋势波段 / 尾部期权）做确定性风控、104 笔跨大师与 A 股景气周期正反照妖镜、防泄露回测和未来复盘。

---

## 一、挂载本地 OmniRisk MCP Server

在 WorkBuddy / Antigravity / Cursor / Claude Desktop 的 MCP 配置中加入以下条目（纯本地 stdio，零云端托管、零费用）：

### macOS / Linux 配置
```json
{
  "mcpServers": {
    "omnirisk": {
      "command": "/Users/<你的用户名>/.local/bin/uv",
      "args": [
        "--directory",
        "<你的项目路径>/omnirisk",
        "run",
        "omnirisk",
        "mcp"
      ]
    }
  }
}
```

### Windows 配置（注意加 `PYTHONUTF8=1` 防 GBK 编码报错）
先在 PowerShell 运行 `where.exe uv` 确认 `uv.exe` 路径，路径统一用正斜杠 `/`：
```json
{
  "mcpServers": {
    "omnirisk": {
      "command": "C:/Users/<你的用户名>/.local/bin/uv.exe",
      "args": [
        "--directory",
        "D:/omnirisk",
        "run",
        "omnirisk",
        "mcp"
      ],
      "env": {
        "PYTHONUTF8": "1"
      }
    }
  }
}
```

### 已注册的 17 个确定性 MCP 工具一览

| 分类 | 工具名 | 用途 |
| :--- | :--- | :--- |
| **Harness 状态机与硬门禁** | `harness_start_audit` | 一键编译全量 `DecisionContext`（左脑 + 14 因子 + 持仓敞口 + 事件窗口 + 个人错题 + 104 笔图谱）并开启会话 |
| | `harness_submit_proposal` | 对决策草案执行 7 道代码级硬门禁（超仓/暴露/证伪/一手信源/PSI红灯/事件/合规词），写入门禁审计日志 |
| | `harness_commit_session` | 门禁放行（或显式签字带理由覆写）后冻结 T0 决策契约进 `ledger.db` 并导出 Markdown |
| **游戏模式标尺** | `get_game_mode_rubric` | 获取 `deep_value` / `growth_momentum` / `trend_swing` / `tail_option` 专属审计规则、防错尺警示与红队必答清单 |
| **104 笔大师与 A 股图谱** | `query_case_graph` | 按 `game_mode` / 标签 / 失败模式 / 工具 / 关键词做 2 跳同模式正反照妖镜检索 |
| | `audit_case_graph_gaps` | 审计全库争议口径与待补宏观一手缺口 |
| **T0 盲测模拟舱** | `get_blind_case_dossier` | 获取隐藏真名与未来结局的 $T_0$ 匿名档案 |
| | `reveal_blind_case_outcome` | 揭晓真实未来演化、工具结构与检查清单 |
| **真行情左脑风控** | `evaluate_risk_ruler_from_ohlc` | 接收真实 OHLC → 算 20 日 `[P10,P50,P90]`、止损触碰率、等风险上限与 `PICP` |
| | `evaluate_regime_psi_from_ohlc` | 接收多标的 OHLC → 算因果三态、`PSI` 漂移灯与大跌压力日相关性 |
| **多因子监控与在线 IC** | `run_watchlist_monitor_scan` | **一键扫描 `config/watchlist.yaml` 全三市场（14 因子 + DuckDB + IC 回填 + 钉钉/飞书推送），供 WorkBuddy 定时任务调用** |
| | `evaluate_factor_panel_from_ohlc` | 对单个标的 OHLCV + 基准/衍生品实时算 14 个严格因果因子、共线性维数与 Walk-Forward 元标签胜率 |
| | `get_factor_ic_telemetry` | 结算 DuckDB 历史监控信号并返回各因子滚动 Spearman Rank IC、ICIR、衰减灯与元标签 Brier 分 |
| **真行情防泄露回测** | `run_backtest_from_ohlc` | 接收真实多标的 OHLC → 跑三线对照回测并自动刷新 `workbench.html` 第 4 页 |
| **T0 账本与未来复盘** | `commit_t0_decision` | 锁定不可篡改 $T_0$ 决策（含 `game_mode` 与 `BUY/SELL/HOLD/PASS`）并导出 Markdown 卡片 |
| | `replay_decision_with_future_ohlc` | 喂入未来真实 K 线 → 结算 MFE/MAE、盘中插针止损、2×2 归因与 Brier Score |
| | `get_ledger_calibration_summary` | 查看历史实盘决策、Brier 校准分、忽略红队代价与 PASS 避坑统计 |

---

## 二、安装配套编排 Skill（WorkBuddy 软链接自动同步）

配套编排 Skill 位于：`skills/omnirisk-invest-review/SKILL.md`。  
通过软链接挂到 `~/.workbuddy/skills/omnirisk-invest-review` 后，仓库更新即自动生效：宿主会自动学会「**先定游戏模式 → 调现成金融连接器拉真行情 → 调 OmniRisk 确定性引擎 + 同模式正反案例 → 输出大白话红队体检**」。

---

## 三、接好之后，直接用这 5 句大白话开用

1. **A 股高估值成长股用「景气成长模式」体检（不再被巴菲特 10 倍 PE 一棍子打死）**：
   > “按 `growth_momentum`（景气成长）模式，帮我给三花智控 `002050.SZ` 做一次红队体检：先拉近 1 年日线前复权 OHLC 和近 4 季营收/归母净利增速，再调 `omnirisk` 算 20 日风险刻度尺和等风险仓位上限，并按 `growth_momentum` 模式从 104 笔案例图谱里对照宁德时代/中际旭创/隆基绿能/鸿博股份与德鲁肯米勒、欧奈尔的正反检查点。”
2. **跨市场多标的体检（测大跌日假分散）**：
   > “拉一下 `510300`、`NVDA` 和 `BTC` 近 2 年日线，调 `omnirisk` 算当前因果三态、PSI 漂移、等风险仓位上限和大跌压力日相关性。”
3. **用真行情刷新网页第 4 页**：
   > “拉取 `510300`、`QQQ`、`518880`（黄金）近 3 年真实日线，调 `omnirisk` 的 `run_backtest_from_ohlc` 跑一次严谨护栏回测并刷新我的 `workbench.html`。”
4. **锁一笔 T0 决策（哪怕决定 PASS 不买）**：
   > “我决定先 PASS 不买，按 `growth_momentum` 模式调 `omnirisk` 的 `commit_t0_decision` 把今天的价格、逻辑、证伪条件和 70% 主观把握锁进账本。”
5. **30 天后未来信息自动复盘**：
   > “查一下我账本里的旧决策，拉取从那天到今天的真实日线，调 `replay_decision_with_future_ohlc` 算一下 MFE/MAE、有没有盘中打掉止损以及我最新的 Brier 校准分。”
