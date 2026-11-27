"""Game-mode rubrics and automatic mode inference so OmniRisk applies the right ruler to each trade."""

from __future__ import annotations

from typing import Any

from omnirisk.schema import CaseState, GameMode

GAME_MODE_LABELS: dict[str, str] = {
    GameMode.DEEP_VALUE.value: "深价值 / 危机错杀",
    GameMode.GROWTH_MOMENTUM.value: "景气成长 / S曲线主升",
    GameMode.TREND_SWING.value: "宏观 / 趋势波段",
    GameMode.TAIL_OPTION.value: "尾部对冲 / 极端非对称期权",
}

GAME_MODE_PROFILES: dict[str, dict[str, Any]] = {
    GameMode.DEEP_VALUE.value: {
        "game_mode": GameMode.DEEP_VALUE.value,
        "label_zh": "深价值 / 危机错杀",
        "representative_masters": ["巴菲特", "芒格", "段永平", "邓普顿", "彼得·林奇（困境反转）"],
        "edge_source": "在市场极度恐慌或流动性错杀时，以显著低于清算/自由现金流重置价值的折扣买入，赚估值修复与长期复利的钱。",
        "wrong_ruler_warning": (
            "不要因为短期均线走坏或市场情绪极差就否决深度折价机会；"
            "但也绝对不要把『技术范式替代导致的永久衰退』（如 IBM 2011）或『周期顶点伪低 PE』（如康菲 2006 / PCP 2016）错当成便宜货。"
        ),
        "fatal_risks": [
            "价值陷阱：护城河已被新范式吞噬，靠回购粉饰 EPS（IBM 2011）",
            "加杠杆硬扛回撤导致被迫出局（芒格 1973 合伙基金 / 2021 阿里）",
            "买在周期景气顶点，把高基数盈利当常态（康菲 2006 / PCP 2016）",
        ],
        "sizing_and_exit_discipline": (
            "严禁融资杠杆；可分批逆向建仓并适当放宽单标的上沿，但须服从组合集中度底线。"
            "退出锚应绑定『护城河/现金流证伪』或『估值严重透支』，而非被盘中短期波动洗出。"
        ),
        "default_query_tags": [
            "crisis_mispricing",
            "franchise_moat",
            "low_pe_tech",
            "turnaround",
            "cyclical_top",
        ],
        "mandatory_redteam_questions": [
            "当前低估值对应的是『暂时性危机错杀』，还是『新范式吞噬旧护城河』的结构衰退？",
            "如果未来 2 年业绩不复苏、股价再腰斩，资产负债表（净现金/负债结构）与我的资金久期能否扛住且无杠杆强平？",
            "是否存在可一手实地验证的地面真相（客户留存、终端动销、渠道库存），而非只看财报后视镜？",
            "当前的『便宜』是不是建立在行业景气顶峰的高基数盈利之上？",
        ],
    },
    GameMode.GROWTH_MOMENTUM.value: {
        "game_mode": GameMode.GROWTH_MOMENTUM.value,
        "label_zh": "景气成长 / S曲线主升",
        "representative_masters": ["德鲁肯米勒", "威廉·欧奈尔", "彼得·林奇（高成长）", "A股景气周期龙头案例"],
        "edge_source": (
            "在产业渗透率跨越加速奇点（如 5%→25%）或海外/行业 Capex 爆发期，捕捉『季报盈利连续超预期加速 + 估值维持或扩张』的主升浪。"
            "适用于 A 股、美股科技成长与高景气制造业龙头。"
        ),
        "wrong_ruler_warning": (
            "⚠️ 严禁套用巴菲特 10 倍 PE 深价值尺子一票否决！"
            "历史超级成长主升浪（宁德时代 2019–2021、中际旭创 2023–2024、英伟达 2022–2024、Syntex 1963）在起涨段静态 PE 往往高达 30–60 倍。"
            "高 PE 本身不是死罪；【高 PE + 没有业绩边际加速/没有一手订单】或【高 PE + 景气见顶扩产过剩】才是死罪！"
        ),
        "fatal_risks": [
            "伪成长 / 纯题材炒作：只有叙事与研报吹捧，没有一手订单与季报利润兑现（如 2023 鸿博股份业绩预告大变脸）",
            "景气顶点接盘 + 全行业产能过剩引发戴维斯双杀（如 2021 底光伏/隆基绿能从赚 148 亿到亏 86 亿）",
            "情绪 FOMO 在拥挤末端重仓追高（如德鲁肯米勒 2000 年 3 月科网顶点 6 周亏 30 亿美元）",
            "买的时候按成长动量买，套牢后改口『价值投资拿十年』拒绝止损",
        ],
        "sizing_and_exit_discipline": (
            "1) 仓位必须服从左脑『等风险仓位上限』（通常单标的 5%–10% 起手，业绩与趋势验证后再金字塔加仓，绝不重仓一把梭）；"
            "2) 止损须结合左脑 stop_touch_prob：若高波动标的 -15% 盘中触碰率超 40%，切勿设机械紧止损被洗盘，应改用『更轻仓位 + 收盘结构破位/季报增速证伪退出』，或严格只在精准突破买点用欧奈尔 7%–8% 铁律止损；"
            "3) 一旦出现业绩增速边际放缓、毛利率下滑或行业产能过剩苗头，立即按纪律兑现/撤退。"
        ),
        "default_query_tags": [
            "growth_momentum",
            "s_curve_penetration",
            "earnings_acceleration",
            "high_pe_leader",
            "crowded_fomo_peak",
            "theme_hype_no_earnings",
            "overcapacity_reversal",
        ],
        "mandatory_redteam_questions": [
            "行业渗透率或核心大客户 Capex 目前处在 S 曲线的哪一段（0→5% 概念期、5%→25% 加速主升期，还是 >30% 扩产过剩尾声）？",
            "近 2 个季度的营收/归母净利增速是在【加速兑现】（如中际旭创/宁德时代/Syntex），还是『增收不增利/纯题材讲故事』（如鸿博股份）？",
            "新业务期权（如机器人/AI/新产线）有没有可核实的一手公告订单或已确认收入，还是仅停留在券商研报转述？",
            "全行业资本开支与竞争对手扩产是否已接近供给过剩拐点？当前筹码与成交额占比是否极度拥挤？",
            "如果下季财报证伪或趋势结构跌破，你的单标的仓位上限与无条件离场触发器是什么（绝不把动量单套成被动长持）？",
        ],
    },
    GameMode.TREND_SWING.value: {
        "game_mode": GameMode.TREND_SWING.value,
        "label_zh": "宏观 / 趋势波段",
        "representative_masters": ["德鲁肯米勒", "索罗斯", "达利欧", "西蒙斯"],
        "edge_source": "捕捉央行流动性大拐点、利率/汇率制度错配、供需大周期与强趋势动能，看未来 18 个月的宏观状态变化而非当期静态财报。",
        "wrong_ruler_warning": (
            "不要用单家公司当季静态 PE 去否定宏观流动性大转向（如 2020 年 3–5 月美联储天量扩表）；"
            "也绝对不要低估主权政策对手盘干预（如 1998 港元狙击战）或忽视大跌日跨资产相关性飙升至 1。"
        ),
        "fatal_risks": [
            "过度自信押注宏观/泡沫见顶精确时点并逆势硬扛（索罗斯 2000 科网 / 达利欧 1982 墨西哥）",
            "高杠杆赌历史相关性或利差必然收敛，遇流动性枯竭瞬间归零（LTCM 1998）",
            "在趋势主升末段情绪 FOMO 违背自身规则重仓反手追高（德鲁肯米勒 2000）",
        ],
        "sizing_and_exit_discipline": (
            "仓位直接挂钩左脑『因果三态』与『PSI 漂移灯』（黄灯降仓、红灯收缩至底仓）；"
            "趋势单错位立刻认赔止损，严禁摊平亏损单，严控跨市场压力日同跌敞口。"
        ),
        "default_query_tags": [
            "macro_liquidity_pivot",
            "trend_momentum",
            "macro_short",
            "fx_peg_break",
            "liquidity_shock",
            "leverage_risk",
        ],
        "mandatory_redteam_questions": [
            "驱动这笔波段的核心变量是『央行流动性/政策拐点』还是『市场早已充分定价的旧新闻』？",
            "站在未来 12–18 个月看，当前仓位的对手盘是谁（是否存在央行/主权基金无限弹药反杀风险）？",
            "在极端流动性冲击日（类似 1998 俄债 / 2020-03），你的持仓组合是否会因为相关性飙升而全线同跌？",
            "单笔交易触发哪条价格或宏观证伪线会无条件止损认赔？",
        ],
    },
    GameMode.TAIL_OPTION.value: {
        "game_mode": GameMode.TAIL_OPTION.value,
        "label_zh": "尾部对冲 / 极端非对称期权",
        "representative_masters": ["塔勒布", "迈克尔·伯里", "保尔森", "巴菲特（2008 比亚迪小仓位期权式下注）"],
        "edge_source": "用极小、明确封顶的试错成本（或低磨损长久期工具），博取极端黑天鹅、肥尾崩盘或早期颠覆性 S 曲线的数十倍非对称凸性。",
        "wrong_ruler_warning": (
            "不要用『高胜率』或『今年能不能马上赚钱』衡量尾部对冲或早期期权仓位；"
            "但也绝不能忽视时间损耗（Theta）与行为税——买错久期/工具（如伯里 2023 指数看跌期权）会在慢牛中被磨损出局。"
        ),
        "fatal_risks": [
            "权利金/机会成本持续磨损，行为税导致倒在黑天鹅爆发前夜（塔勒布 2017 低波磨损）",
            "选错工具久期，用高时间损耗短期限期权对抗强动量行情（伯里 2023 指数看跌）",
            "把期权式赌注下成了主仓位（超出『归零也毫发无伤』的预算上限）",
        ],
        "sizing_and_exit_discipline": (
            "严格锁定在『归零也完全不影响总组合生存』的小预算内（通常 1%–5%）；"
            "必须提前算清年度磨损率/久期成本，并与主组合形成正凸性互补。"
        ),
        "default_query_tags": [
            "tail_risk",
            "asymmetric_payoff",
            "option_bleed",
            "credit_bubble_short",
            "early_s_curve",
        ],
        "mandatory_redteam_questions": [
            "这笔下注的仓位是否严格控制在『全部归零也毫发无伤』的期权预算内？",
            "你的工具是否存在高时间损耗（Theta）或强制平仓风险？如果等 12–24 个月才兑现，磨损成本能不能扛住？",
            "隐含波动率或市场共识是否已经把尾部事件定价得很贵了（你是不是在暴跌/暴涨之后才去买昂贵期权）？",
            "极端事件真正爆发时，你的收益兑现与落袋再平衡规则是否已提前写死？",
        ],
    },
}


def get_game_mode_profile(game_mode: str | None = None) -> dict[str, Any]:
    """Return a single game-mode rubric, or an overview of all 4 modes when omitted."""
    if not game_mode:
        return {
            "available_modes": [
                {
                    "game_mode": k,
                    "label_zh": v["label_zh"],
                    "representative_masters": v["representative_masters"],
                    "edge_source": v["edge_source"],
                    "wrong_ruler_warning": v["wrong_ruler_warning"],
                }
                for k, v in GAME_MODE_PROFILES.items()
            ],
            "usage_hint": (
                "体检任何标的之前，先确定或向用户确认它属于哪一种 game_mode："
                "deep_value（深价值抄底）/ growth_momentum（景气成长主升，适合大多数 A 股成长/科技股）/"
                "trend_swing（宏观与趋势波段）/ tail_option（尾部保险或小仓位期权）。"
            ),
        }

    norm = game_mode.strip().lower()
    if norm not in GAME_MODE_PROFILES:
        valid = ", ".join(GAME_MODE_PROFILES.keys())
        raise ValueError(f"Unknown game_mode '{game_mode}'. Must be one of: {valid}")
    return GAME_MODE_PROFILES[norm]


def infer_case_game_modes(case: CaseState) -> list[GameMode]:
    """Return explicit YAML game_modes if authored, otherwise deterministically infer from case metadata."""
    if case.game_modes:
        return list(dict.fromkeys(case.game_modes))

    modes: list[GameMode] = []
    inv = case.investor
    inst = case.asset.instrument.lower()
    stage = case.state_at_entry.industry_penetration.stage
    tags = {t.lower() for chk in case.reusable_checks for t in chk.trigger_tags}
    tags |= {t.lower() for t in case.raw_tags_zh}
    tags |= {f.lower() for f in case.outcome_and_failure.failure_taxonomy}
    blob = f"{case.title} {case.meta.era_stage} {' '.join(tags)}".lower()

    # 1. Tail option / asymmetric structured hedges
    if (
        inv == "nassim_taleb"
        or inst in ("otm_put_tail_hedge", "cds_credit_short")
        or any(k in tags for k in ("tail_risk", "option_bleed", "credit_bubble_short", "尾部对冲", "黑天鹅"))
        or case.case_id in ("buffett_2008_byd",)
    ):
        modes.append(GameMode.TAIL_OPTION)

    # 2. Macro / trend swing
    if (
        inv in ("george_soros", "ray_dalio", "ltcm", "jim_simons")
        or inst in ("macro_short_fx_or_equity", "quant_stat_arb")
        or stage == "macro_event"
        or any(k in tags for k in ("macro_liquidity_pivot", "trend_momentum", "fx_peg_break", "macro_short"))
    ):
        modes.append(GameMode.TREND_SWING)

    # 3. Growth / momentum / S-curve expansion
    if (
        inv in ("stanley_druckenmiller", "william_oneil", "ashare_cycle_case")
        or stage in ("early_s_curve", "expanding")
        or any(
            k in tags
            for k in (
                "growth_momentum",
                "high_growth_expansion",
                "s_curve_penetration",
                "earnings_acceleration",
                "high_pe_leader",
                "crowded_fomo_peak",
                "theme_hype_no_earnings",
                "overcapacity_reversal",
                "连锁经营成长",
                "零售扩张",
            )
        )
        or case.case_id in ("duan_2025_nvidia", "duan_2025_popmart", "munger_2008_missed_tesla", "soros_2000_dotcom_loss")
    ):
        modes.append(GameMode.GROWTH_MOMENTUM)

    # 4. Deep value / crisis mispricing / franchise compounding
    if (
        inv in ("warren_buffett", "charlie_munger", "duan_yongping", "john_templeton")
        or (inv == "peter_lynch" and GameMode.GROWTH_MOMENTUM not in modes)
        or any(
            k in blob
            for k in (
                "crisis_mispricing",
                "turnaround",
                "low_pe_tech",
                "franchise_moat",
                "困境反转",
                "危机",
                "价值",
                "低估值",
                "商社",
            )
        )
    ):
        modes.append(GameMode.DEEP_VALUE)

    if not modes:
        modes.append(GameMode.DEEP_VALUE)

    return list(dict.fromkeys(modes))
