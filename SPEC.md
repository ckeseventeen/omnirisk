# OmniRisk v0.1 — Technical & Product Specification

> **定位**：跨 **A 股 / 美股 / 加密（Crypto）** 的「FSD 式生存风控护栏（确定性左脑）× 一手大师/周期正反案例图（专有数据）× 未来信息后验复盘与严谨回测引擎 × 可插拔 MCP 接口（可升级右脑）」。  
> **性质**：100% Clean-room 个人开源风控度量、统计学验证与决策审计工具（MIT License）。绝不构成任何投资建议，绝不输出买卖荐股或目标价，严禁包含任何雇主代码与专有数据。

---

## 一、底层第一性原理

1. **执行与风控纪律 > 专有数据 > 预测模型**：金融市场极低信噪比、独立样本稀缺、状态高速切换，AI 不应接管方向预测，而应像自动驾驶（FSD）安全护栏一样执行反人性风控与证伪。
2. **禁止鹦鹉学舌式 NLP**：不靠“假装巴菲特/塔勒布”的语录 Prompt，而是将真实历史交易沉淀为带信源分级（`primary / secondary / disputed / unverified`）的 **状态快照 + 共识/非共识 + 工具凸性 + 正反对照图**。
3. **时间闭环防自欺**：决策前严格盲态（$T_0$ 不可篡改冻结）→ 未来信息到达后强制结算（MFE/MAE、2×2 逻辑×运气归因、Brier Score）→ 历史批量回测用 `pytest` 时间截断不变性单测消灭未来函数。
4. **AI 越强，系统越强**：模型层完全解耦（FastMCP 协议），底层沉淀的是不可绕过的确定性算子、防泄露裁判机和持续增厚的私有正反案例图与个人校准账本。

---

## 二、目录结构（5 大核心模块）

```text
omnirisk/
├── SPEC.md                                  # 本规格书
├── docs/CASE_SKILL_GUIDE.md                 # 给研究 Skill 用的结构化案例产出规范与模板
├── cases/                                   # 1. 专有数据真源（一案一 YAML，Git 版本控制）
│   └── buffett/                             # 首批 18 笔巴菲特交易图谱（含正反对照边）
├── src/omnirisk/
│   ├── schema.py                            # Pydantic v2 强类型校验（Claim + 6段状态机 + Typed Edges）
│   ├── graph.py                             # SQLite 轻量显式关系图索引（2跳正反案例检索 + 缺口审计）
│   ├── control/                             # 2. FSD 生存护栏（因果三态 + PSI 漂移 + 尾部刻度尺 + 压力相关性）
│   │   ├── market_rules.py                  # A股/美股/加密三市场微结构规则（T+1/跌停/插针/费率）
│   │   ├── risk_ruler.py                    # 波动率缩放块自助 + 滚动 ACI 共形校准(PICP) + 等风险仓位
│   │   └── regime_psi.py                    # 严格因果滚动三态 + PSI 分布漂移 + 下行压力日相关性
│   ├── backtest/                            # 3. 严谨回测引擎（批量历史验证）
│   │   └── engine.py                        # T日信号→T+1开盘撮合 + 费率滑点 + 护栏vs基线vs作弊泄露对照
│   ├── ledger.py                            # 4. T0 盲态决策账本（Append-Only SQLite + 未来检查点）
│   ├── replay.py                            # 未来信息后验复盘（MFE/MAE、2×2 归因、Brier Score、大师盲测穿越）
│   ├── adapters/                            # 公开行情适配器（可插拔，支持本地合成/离线验证与公开拉数）
│   ├── mcp_server.py                        # 5. FastMCP 标准协议服务（零幻觉接入 Claude/Cursor/Antigravity）
│   └── cli.py                               # 统一 CLI 入口（omnirisk validate / query / blind / backtest / review / mcp）
└── tests/
    ├── test_cases_graph.py                  # 18 笔案例校验、信源分级保留与 2 跳正反检索单测
    ├── test_truncation_invariance.py        # 【核心门禁】时间截断不变性单测（误差 < 1e-12）
    └── test_replay_ledger.py                # 决策冻结、未来 MFE/MAE 结算与 Brier Score 单测
```

---

## 三、v0.1 Non-Goals（坚决不做清单）

1. ❌ 不写 A 股 PDF 财报表格解析器，不建本地重型向量库或自动抽图 GraphRAG；
2. ❌ 不做 React/Tauri 桌面打包、不做云端数据库和多端账号；
3. ❌ 不写任何公司业务代码，不碰农业/棉花遥感模块；
4. ❌ 不输出任何“建议买入/卖出/目标价”等无证证券投资咨询措辞。

---

## 四、验收标准

1. `cases/buffett/` 全部 18 笔交易 100% 通过 Pydantic 强校验，零事实捏造，所有争议口径与待补宏观字段显式标注；
2. 2 跳图查询命中“成熟科技 + 高回购”时，能同时返回正面样本（`buffett_2016_apple`）与反面照妖镜（`buffett_2011_ibm`）；
3. `tests/test_truncation_invariance.py` 100% 绿灯通过（截断前后状态、PSI、回测信号误差 `< 1e-12`）；
4. CLI 跑通案例校验、2 跳正反检索、大师历史盲测穿越、以及跨资产护栏回测对照。
