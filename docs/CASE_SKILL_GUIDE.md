# OmniRisk 交易与周期案例研究 Skill 产出规范（CASE_SKILL_GUIDE）

> **用途**：在你用 Skill 调研新的投资大师（如塔勒布、德鲁肯米勒、索罗斯、段永平）或经典宏观周期事件（如 2020-03 股债金加密全线同跌、2024-08 日元套息平仓、历史加息/降息抢跑反转）时，把本规范附进 Skill 提示词，即可**直接产出能入库 `cases/` 并通过 `omnirisk validate` 校验的结构化 YAML**。

---

## 一、铁律（严禁违反）

1. **绝不编造数字，所有关键数字必须带信源分级（`tier`）**：
   - `primary`：一手官方披露（股东信、SEC 10-K/13F/8-K/Form 4、交易所/央行官方数据、当事人亲笔著作原话）；
   - `secondary`：权威财经媒体/研究机构二次整理或可复核推算；
   - `disputed`：不同信源口径冲突，**必须在 `alternatives` 里并列列出所有口径**；
   - `unverified`：流传轶事或未核对原件，**绝不允许当既定事实引用**。
2. **缺失的宏观/渗透率字段绝不脑补**：若当前调研尚未核实当时 10Y 美债利率、信用利差或行业渗透率一手数值，必须显式写 `status: todo_enrich` 并注明待核查方向。
3. **拒绝语录体，强制拆出“状态 × 预期差 × 工具结构 × 失效边界”**：
   - 必须回答“当时市场已经 Price-in 了什么共识（有没有抢跑）”；
   - 必须回答“工具和仓位怎么封死下行、构造凸性”（尤其是塔勒布/结构化救援类交易）；
   - 必须给出至少 1 条带 `trigger_tags` 与 `falsification_signal` 的可复用审计检查点，以及与库内其他案例的显式正反关系边（`COUNTER_EXAMPLE_OF` 等）。

---

## 二、可直接粘贴给 Skill 的 Prompt 约束块

```text
请严格按照 OmniRisk CaseState v1 规范输出 YAML（同时可附一份简明人类可读摘要）。
硬性约束：
1. 每笔交易/宏观事件输出为一个独立 YAML 对象，包含 6 大块：
   meta、state_at_entry、consensus_vs_variant、payoff_structure、outcome_and_failure、reusable_checks，外加显式关系边 relations。
2. 所有数值/关键陈述均须以 Claim 对象表达：{ value, unit?, tier, alternatives?, source?, note? }，
   tier 仅允许 primary / secondary / disputed / unverified。口径冲突必须并列进 alternatives，严禁拍脑袋取单一值。
3. state_at_entry 必须显式拆解：
   - macro_regime（利率/通胀/流动性/是否抢跑或流动性枯竭，未核实一手数据时写 status: todo_enrich）
   - industry_penetration（渗透率所处阶段：early_s_curve / expanding / mature / paradigm_shift / structural_decline / macro_event）
   - forced_sellers（是否存在被迫卖方/爆仓盘/合规抛售）
   - micro_facts（进场时一手或标注分级的财务/市场微结构数据）
4. consensus_vs_variant 必须明确区分：market_priced_in（市场已定价共识）、non_consensus_thesis（非共识论点）、ground_truth_check（一手现实验证手段）。
5. payoff_structure 必须写清：instrument（工具类型）、downside_protection（下行保护/遍历性防爆仓机制）、upside_convexity（上行凸性来源）、position_sizing（仓位约束）。
6. outcome_and_failure 的 exit_type 仅允许：
   thesis_broken / valuation_or_tax_rebalance / early_exit / permanent_hold / structured_conversion / ongoing / macro_episode_ended。
   若为失败或教训案例，必须在 failure_taxonomy 标注标准化失效标签。
7. relations 尽量显式标注与已有案例的关系边：
   COUNTER_EXAMPLE_OF（反面照妖镜）、REUSES_PAYOFF_PLAYBOOK（工具结构复用）、CONTRASTS_WITH（同场景对照）、SHARES_REGIME_MECHANISM（同宏观机制）。
8. 输出后我会运行 `uv run omnirisk validate` 做 Pydantic 强校验，请保证字段名和缩进完全合法。
```

---

## 三、标准 YAML 模板（通用：股权 / 塔勒布尾部 / 宏观周期事件）

```yaml
case_id: taleb_2020_universa_tail        # 全局唯一：<主体>_<年份>_<简称>
title: "Universa 2020-03 流动性休克尾部对冲"
investor: nassim_taleb                   # 如 warren_buffett / nassim_taleb / stanley_druckenmiller / macro_history
asset:
  name: "SPX Deep OTM Puts (Tail Hedge)"
  ticker: "SPX"
  market: "US"                           # CN / US / CRYPTO / GLOBAL_MACRO / MULTI
  instrument: "otm_put_tail_hedge"       # common_equity / pref_plus_warrant / control_buyout / otm_put_tail_hedge / barbell / macro_rates_fx

meta:
  era_stage: "barbell_tail_protection"
  outcome_class: "big_winner"            # big_winner / winner / structural_mistake / early_exit_regret / mixed / ongoing / macro_shock
  capital_constraint: "90%+核心资金留在低风险资产或权益主仓，仅以极小保费比例(约1%-3.3%)滚动买入深度虚值看跌期权"
  scope_note: "数据范围与口径说明"

state_at_entry:
  entry_window: "2020-01 to 2020-03"
  macro_regime:
    status: "verified"                   # verified / partial / todo_enrich
    summary: "低波动自满期叠加疫情外生冲击，随后迅速切换为美元流动性枯竭（Dash for Cash），股债金加密一度全线同跌"
    rate_cycle: "emergency_cut_from_low"
    liquidity_state: "liquidity_shock_dash_for_cash"
    priced_in_frontrun: "市场在2月仍定价温和扰动与美联储托底，严重低估左尾相关性飙升"
  industry_penetration:
    stage: "macro_event"
    note: "不赌单一行业，交易的是高杠杆金融系统在极端相关性下的非线性脆弱性"
  forced_sellers: "风险平价基金、波动率目标策略、保证金账户被迫同步去杠杆抛售一切流动性资产"
  micro_facts:
    tail_allocation_pct:
      value: 3.3
      unit: "%"
      tier: "secondary"
      source: "Universa 2020 Q1 公开致客户信及媒体转述口径"

consensus_vs_variant:
  market_priced_in: "基于高斯分布和历史常态相关性定价，认为国债与多元化配置足以缓冲股市暴跌"
  non_consensus_thesis: "危机时资产相关性趋近于1，真正防破产靠的是直接持有肥尾凸性（深度虚值看跌期权），而非靠预测暴跌时点"
  ground_truth_check: "观察波动率曲面左尾定价是否足够便宜，以及常规年份小额保费损耗是否能通过允许主仓更高权益暴露来补偿"

payoff_structure:
  downside_protection: "期权买方最大亏损严格封顶在保费预算内，绝不裸卖波动率"
  upside_convexity: "标的暴跌叠加隐含波动率飙升，产生非线性指数级赔付（凸性爆发）"
  position_sizing:
    value: "极小保费预算（杠铃右侧）"
    tier: "secondary"

outcome_and_failure:
  holding_years:
    value: 0.25
    tier: "secondary"
    note: "持续滚动对冲，2020 Q1 集中兑现"
  exit_type: "structured_conversion"
  exit_reason: "暴跌与流动性休克兑现后，将期权获利再平衡回大幅折价的风险资产"
  return_summary:
    value: "+3612% (2020年3月单月对冲袖口，非全组合)"
    tier: "secondary"
    note: "必须区分对冲袖口回报与整体杠铃组合回报，避免误导"
  failure_taxonomy: []

reusable_checks:
  - id: "check_convexity_not_prediction"
    trigger_tags: ["tail_risk", "liquidity_shock", "fake_diversification", "all_assets_selloff"]
    audit_question: "如果下周发生股债金加密全线同跌 20%，我的组合是封死下行的凸性结构，还是会触发强平/心态崩盘的凹性结构？"
    falsification_signal: "压力测试下最大回撤击穿承受底线，或所有持仓本质押注同一美元流动性因子"

relations:
  - type: "SHARES_REGIME_MECHANISM"
    target_case_id: "buffett_2016_airlines"
    rationale: "2020-03 外生需求休克同时展示了凹性重资产（航空股清仓止损）与凸性尾部结构（Universa）的镜像反差"

blind_prompt_hint: "隐藏时间与主体名称后，供盲测穿越模式展示给用户的 T0 客观情境摘要"
```
