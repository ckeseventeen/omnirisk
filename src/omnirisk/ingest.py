"""Deterministic, zero-hallucination ingestor for structured master trade review markdown files."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import yaml

from omnirisk.schema import (
    AssetInfo,
    CaseMeta,
    CaseRelation,
    CaseState,
    Claim,
    ConsensusVsVariant,
    EvidenceTier,
    ExitType,
    IndustryPenetration,
    MacroRegime,
    MarketType,
    OutcomeAndFailure,
    OutcomeClass,
    PayoffStructure,
    RelationType,
    ReusableCheck,
    StateAtEntry,
)

# Files in Desktop/大师交易复盘/巴菲特 that overlap with hand-crafted primary-source cases/buffett/
OVERLAP_BUFFETT_MAP: dict[str, str] = {
    "02-巴菲特-GEICO-1976.md": "buffett_1976_geico",
    "04-巴菲特-美国运通-1964.md": "buffett_1964_amex_salad_oil",
    "05-巴菲特-美国运通-1991.md": "buffett_1991_amex_second",
    "06-巴菲特-喜诗糖果-1972.md": "buffett_1972_sees_candies",
    "07-巴菲特-华盛顿邮报-1973.md": "buffett_1973_washington_post",
    "08-巴菲特-吉列-1989.md": "buffett_1989_gillette",
    "09-巴菲特-富国银行-1990.md": "buffett_1989_wells_fargo",
    "16-巴菲特-纺织厂-1965.md": "buffett_1962_berkshire_textile",
    "18-巴菲特-卡夫亨氏-2013.md": "buffett_2013_kraft_heinz",
    "20-巴菲特-IBM-2011.md": "buffett_2011_ibm",
    "21-巴菲特-航空股-2020.md": "buffett_2016_airlines",
}

# Stable ASCII case_ids for all 77 new files
FILENAME_TO_CASE_ID: dict[str, tuple[str, str, str]] = {
    # (case_id, investor_slug, subdir)
    # 巴菲特 (10 new)
    "01-巴菲特-GEICO-1951.md": ("buffett_1951_geico_first", "warren_buffett", "buffett_extra"),
    "03-巴菲特-GEICO-1995.md": ("buffett_1995_geico_buyout", "warren_buffett", "buffett_extra"),
    "10-巴菲特-中石油H-2002.md": ("buffett_2002_petrochina_h", "warren_buffett", "buffett_extra"),
    "11-巴菲特-伊藤忠-2020.md": ("buffett_2020_itochu", "warren_buffett", "buffett_extra"),
    "12-巴菲特-丸红-2020.md": ("buffett_2020_marubeni", "warren_buffett", "buffett_extra"),
    "13-巴菲特-三菱商事-2020.md": ("buffett_2020_mitsubishi_corp", "warren_buffett", "buffett_extra"),
    "14-巴菲特-三井物产-2020.md": ("buffett_2020_mitsui", "warren_buffett", "buffett_extra"),
    "15-巴菲特-住友商事-2020.md": ("buffett_2020_sumitomo", "warren_buffett", "buffett_extra"),
    "17-巴菲特-康菲石油-2006.md": ("buffett_2006_conocophillips", "warren_buffett", "buffett_extra"),
    "19-巴菲特-精密铸件PCP-2016.md": ("buffett_2016_pcp", "warren_buffett", "buffett_extra"),
    # 塔勒布 (8)
    "01-塔勒布-黑色星期一-1987.md": ("taleb_1987_black_monday", "nassim_taleb", "taleb"),
    "02-塔勒布-911-2001.md": ("taleb_2001_911_tail", "nassim_taleb", "taleb"),
    "03-塔勒布-次贷危机-2008.md": ("taleb_2008_subprime_tail", "nassim_taleb", "taleb"),
    "04-塔勒布-欧债危机-2011.md": ("taleb_2011_eurozone_tail", "nassim_taleb", "taleb"),
    "05-塔勒布-全球黑色星期一-2015.md": ("taleb_2015_global_black_monday", "nassim_taleb", "taleb"),
    "06-塔勒布-低波动率期-2017.md": ("taleb_2017_low_vol_bleed", "nassim_taleb", "taleb"),
    "07-塔勒布-新冠崩盘-2020.md": ("taleb_2020_covid_crash", "nassim_taleb", "taleb"),
    "08-塔勒布-权利金磨损.md": ("taleb_option_bleed_cost", "nassim_taleb", "taleb"),
    # 段永平 (9)
    "01-段永平-网易-2001.md": ("duan_2001_netease", "duan_yongping", "duan"),
    "02-段永平-UHAL-2003.md": ("duan_2003_uhal", "duan_yongping", "duan"),
    "03-段永平-苹果-2011.md": ("duan_2011_apple", "duan_yongping", "duan"),
    "04-段永平-茅台-2012.md": ("duan_2012_moutai", "duan_yongping", "duan"),
    "05-段永平-腾讯.md": ("duan_2018_tencent", "duan_yongping", "duan"),
    "06-段永平-GE.md": ("duan_2008_ge", "duan_yongping", "duan"),
    "07-段永平-拼多多.md": ("duan_2018_pdd", "duan_yongping", "duan"),
    "08-段永平-泡泡玛特-2025.md": ("duan_2025_popmart", "duan_yongping", "duan"),
    "09-段永平-英伟达-2025.md": ("duan_2025_nvidia", "duan_yongping", "duan"),
    # 芒格 (7)
    "01-芒格-喜诗糖果-1972.md": ("munger_1972_sees_candies", "charlie_munger", "munger"),
    "02-芒格-合伙基金-1973.md": ("munger_1973_partnership_drawdown", "charlie_munger", "munger"),
    "03-芒格-未投特斯拉-2008.md": ("munger_2008_missed_tesla", "charlie_munger", "munger"),
    "04-芒格-富国银行-2009.md": ("munger_2009_wells_fargo_djco", "charlie_munger", "munger"),
    "05-芒格-美国合众银行-2009.md": ("munger_2009_us_bancorp_djco", "charlie_munger", "munger"),
    "06-芒格-好市多.md": ("munger_1997_costco", "charlie_munger", "munger"),
    "07-芒格-阿里巴巴-2021.md": ("munger_2021_alibaba", "charlie_munger", "munger"),
    # 林奇 (24)
    "01-林奇-Hanes-Leggs-1970s.md": ("lynch_1970s_hanes_leggs", "peter_lynch", "lynch"),
    "02-林奇-克莱斯勒-1982.md": ("lynch_1982_chrysler", "peter_lynch", "lynch"),
    "03-林奇-房利美-1982.md": ("lynch_1982_fannie_mae", "peter_lynch", "lynch"),
    "04-林奇-福特-1982.md": ("lynch_1982_ford", "peter_lynch", "lynch"),
    "05-林奇-沃尔沃-1982.md": ("lynch_1982_volvo", "peter_lynch", "lynch"),
    "06-林奇-斯巴鲁-1982.md": ("lynch_1982_subaru", "peter_lynch", "lynch"),
    "07-林奇-通用汽车-1982.md": ("lynch_1982_gm", "peter_lynch", "lynch"),
    "08-林奇-标致-1982.md": ("lynch_1982_peugeot", "peter_lynch", "lynch"),
    "09-林奇-TacoBell.md": ("lynch_taco_bell", "peter_lynch", "lynch"),
    "10-林奇-DunkinDonuts.md": ("lynch_dunkin_donuts", "peter_lynch", "lynch"),
    "11-林奇-CrackerBarrel.md": ("lynch_cracker_barrel", "peter_lynch", "lynch"),
    "12-林奇-LaQuinta.md": ("lynch_la_quinta", "peter_lynch", "lynch"),
    "13-林奇-玩具反斗城.md": ("lynch_toys_r_us", "peter_lynch", "lynch"),
    "14-林奇-电路城.md": ("lynch_circuit_city", "peter_lynch", "lynch"),
    "15-林奇-PepBoys.md": ("lynch_pep_boys", "peter_lynch", "lynch"),
    "16-林奇-StopShop.md": ("lynch_stop_and_shop", "peter_lynch", "lynch"),
    "17-林奇-七棵橡树.md": ("lynch_seven_oaks", "peter_lynch", "lynch"),
    "18-林奇-国际服务公司.md": ("lynch_sci", "peter_lynch", "lynch"),
    "19-林奇-通用公共电力-三里岛.md": ("lynch_gpu_three_mile_island", "peter_lynch", "lynch"),
    "20-林奇-佩恩中央铁路.md": ("lynch_penn_central", "peter_lynch", "lynch"),
    "21-林奇-GCA-1985.md": ("lynch_1985_gca", "peter_lynch", "lynch"),
    "22-林奇-应用材料-1985.md": ("lynch_1985_applied_materials", "peter_lynch", "lynch"),
    "23-林奇-错过洛克希德.md": ("lynch_missed_lockheed", "peter_lynch", "lynch"),
    "24-林奇-麦哲伦悖论.md": ("lynch_magellan_paradox", "peter_lynch", "lynch"),
    # 其他大师 (19)
    "01-索罗斯-做空英镑-1992.md": ("soros_1992_short_gbp", "george_soros", "other_masters"),
    "02-索罗斯-做空泰铢-1997.md": ("soros_1997_short_thb", "george_soros", "other_masters"),
    "03-索罗斯-狙击港元-1998.md": ("soros_1998_hkd_defeat", "george_soros", "other_masters"),
    "04-索罗斯-俄债-1998.md": ("soros_1998_russia_loss", "george_soros", "other_masters"),
    "05-索罗斯-网股-2000.md": ("soros_2000_dotcom_loss", "george_soros", "other_masters"),
    "06-达利欧-黑色星期一-1987.md": ("dalio_1987_black_monday", "ray_dalio", "other_masters"),
    "07-达利欧-墨西哥债务-1982.md": ("dalio_1982_mexico_mistake", "ray_dalio", "other_masters"),
    "08-达利欧-2008危机.md": ("dalio_2008_gfc", "ray_dalio", "other_masters"),
    "09-达利欧-做空欧股-2018.md": ("dalio_2018_short_europe", "ray_dalio", "other_masters"),
    "10-达利欧-做空欧股-2022.md": ("dalio_2022_short_europe", "ray_dalio", "other_masters"),
    "11-达利欧-2020Q1.md": ("dalio_2020_q1_drawdown", "ray_dalio", "other_masters"),
    "12-西蒙斯-大奖章-1989.md": ("simons_1989_medallion_pivot", "jim_simons", "other_masters"),
    "13-西蒙斯-大奖章-1990至2008.md": ("simons_1990_2008_medallion", "jim_simons", "other_masters"),
    "14-伯里-做空次贷-2005.md": ("burry_2005_short_subprime_cds", "michael_burry", "other_masters"),
    "15-伯里-指数看跌期权-2023.md": ("burry_2023_index_puts_loss", "michael_burry", "other_masters"),
    "16-保尔森-做空次贷-2006.md": ("paulson_2006_short_subprime", "john_paulson", "other_masters"),
    "17-邓普顿-1939拾遗.md": ("templeton_1939_wartime_basket", "john_templeton", "other_masters"),
    "18-邓普顿-阿根廷-1985.md": ("templeton_1985_argentina", "john_templeton", "other_masters"),
    "19-LTCM-套利崩塌-1998.md": ("ltcm_1998_collapse", "ltcm", "other_masters"),
}

# Curated cross-master graph edges connecting all lineages into a genuine mirror network
CROSS_MASTER_RELATIONS: list[tuple[str, RelationType, str, str]] = [
    ("taleb_2020_covid_crash", RelationType.SHARES_REGIME_MECHANISM, "buffett_2016_airlines",
     "同一场 2020-03 全球外生流动性休克：尾部深度虚值期权凸性爆发 vs 高固定成本航空股凹性止损"),
    ("taleb_2020_covid_crash", RelationType.CONTRASTS_WITH, "dalio_2020_q1_drawdown",
     "2020-03 流动性枯竭日股债金全线承压时，桥水全天候遭遇相关性失效回撤，Universa 靠显式尾部凸性逆势大赚"),
    ("taleb_2017_low_vol_bleed", RelationType.CONTRASTS_WITH, "taleb_2020_covid_crash",
     "尾部对冲的一体两面：低波动常态年份忍受持续权利金磨损，才换来黑天鹅单月非线性爆发"),
    ("taleb_option_bleed_cost", RelationType.SHARES_REGIME_MECHANISM, "lynch_magellan_paradox",
     "行为税共鸣：即便策略/基金长期正确，普通投资者也常因中途磨损或震荡扛不住而倒在黎明前"),
    ("ltcm_1998_collapse", RelationType.SHARES_REGIME_MECHANISM, "soros_1998_russia_loss",
     "1998-08 俄罗斯债务违约触发全球追逐流动性（Flight to Liquidity），同时重创索罗斯与 25 倍杠杆的 LTCM"),
    ("ltcm_1998_collapse", RelationType.COUNTER_EXAMPLE_OF, "taleb_2008_subprime_tail",
     "LTCM 用 25 倍杠杆赌高斯分布与历史相关性收敛归零，塔勒布把相关性趋近 1 的肥尾当成核心盈利来源"),
    ("ltcm_1998_collapse", RelationType.CONTRASTS_WITH, "simons_1990_2008_medallion",
     "同样是顶尖数理量化团队，LTCM 靠低频高杠杆押宏观利差收敛崩盘，大奖章靠短周期高频统计与严苛风控穿越 2008"),
    ("soros_1998_hkd_defeat", RelationType.COUNTER_EXAMPLE_OF, "soros_1992_short_gbp",
     "反身性狙击固定汇率的正反照妖镜：1992 英国央行弹药与政治意愿耗尽认输，1998 香港政府动用巨额外储直接入市托股反杀空头"),
    ("soros_1998_hkd_defeat", RelationType.COUNTER_EXAMPLE_OF, "soros_1997_short_thb",
     "1997 泰国耗光外汇储备被迫弃守，1998 香港联系汇率叠加政府强力干预改写对手盘博弈规则"),
    ("soros_2000_dotcom_loss", RelationType.COUNTER_EXAMPLE_OF, "dalio_1982_mexico_mistake",
     "两位顶级宏观大师的傲慢教训：过度自信押注宏观/泡沫拐点时点，触发巨额回撤并迫使体系重构"),
    ("burry_2023_index_puts_loss", RelationType.COUNTER_EXAMPLE_OF, "burry_2005_short_subprime_cds",
     "同一个人的工具结构正反教材：2005 用低磨损长久期 CDS 熬到次贷崩盘，2023 用高时间损耗看跌期权做空强动量指数迅速认赔"),
    ("paulson_2006_short_subprime", RelationType.REUSES_PAYOFF_PLAYBOOK, "burry_2005_short_subprime_cds",
     "同样利用次贷 CDS 极高非对称赔率（下行封顶保费、上行数倍爆发），保尔森以专设基金结构避开了伯里面临的赎回挤兑"),
    ("duan_2011_apple", RelationType.CONTRASTS_WITH, "buffett_2016_apple",
     "段永平比巴菲特早 5 年看懂苹果消费生态与商业文化，两者共享极简‘买公司即买未来现金流’内核"),
    ("duan_2011_apple", RelationType.CONTRASTS_WITH, "buffett_2011_ibm",
     "同在 2011 年买科技巨头：段永平看清 iPhone 生态范式崛起重仓苹果，巴菲特同年重仓 IBM 却错判云范式颠覆"),
    ("duan_2012_moutai", RelationType.REUSES_PAYOFF_PLAYBOOK, "buffett_1964_amex_salad_oil",
     "危机错杀一手验证同款打法：段永平送检茅台核查政务占比<10%，与巴菲特 1964 餐厅实地看运通支票受理异曲同工"),
    ("duan_2001_netease", RelationType.REUSES_PAYOFF_PLAYBOOK, "buffett_1973_washington_post",
     "在极端熊市/退市恐慌中按现金净额与游戏变现能力深度折价下注，以极厚安全边际换取百倍修复"),
    ("munger_2021_alibaba", RelationType.COUNTER_EXAMPLE_OF, "duan_2018_tencent",
     "同样逆向低估值抄底中国互联网巨头：芒格在 Daily Journal 上加杠杆买阿里遭遇竞争格局剧变止损，段永平用纯自有资金拿稳腾讯/拼多多"),
    ("munger_2021_alibaba", RelationType.COUNTER_EXAMPLE_OF, "munger_2009_wells_fargo_djco",
     "芒格在 Daily Journal 的两次危机重仓对照：2009 危机谷底买银行大获全胜，2021 忽视电商护城河侵蚀与融资杠杆放大回撤"),
    ("munger_1973_partnership_drawdown", RelationType.SHARES_REGIME_MECHANISM, "buffett_1973_washington_post",
     "1973–1974 滞胀超级熊市双重视角：即便看对企业价值，高集中度合伙基金仍承受逾 50% 净值回撤考验"),
    ("munger_2008_missed_tesla", RelationType.CONTRASTS_WITH, "buffett_2008_byd",
     "2008 同年面对新能源车赛道：芒格极力推动伯克希尔小仓位重赚比亚迪，却错过了能力圈之外同样颠覆行业的特斯拉"),
    ("buffett_2006_conocophillips", RelationType.COUNTER_EXAMPLE_OF, "buffett_2019_occidental",
     "巴菲特能源投资的惨痛进化：2006 油价高点裸买康菲普通股巨亏，2019 西方石油改用 8% 优先股+权证保底、出清后再买普通股"),
    ("buffett_2016_pcp", RelationType.COUNTER_EXAMPLE_OF, "buffett_2007_bnsf",
     "两笔百亿级重资产全资并购对照：BNSF 拥有不可复制路网越拿越值钱，PCP 买在航空景气高点叠加疫情触发百亿商誉减值"),
    ("buffett_2020_itochu", RelationType.REUSES_PAYOFF_PLAYBOOK, "buffett_2020_mitsubishi_corp",
     "日本五大商社一揽子结构化打法：借超低息日元债对冲汇率风险，买入高股息、低估值且持续回购的综合商社"),
    ("buffett_2020_marubeni", RelationType.REUSES_PAYOFF_PLAYBOOK, "buffett_2020_itochu",
     "同属日本五大商社超低息日元负债匹配高股息现金流套利组合"),
    ("buffett_2020_mitsui", RelationType.REUSES_PAYOFF_PLAYBOOK, "buffett_2020_itochu",
     "同属日本五大商社超低息日元负债匹配高股息现金流套利组合"),
    ("buffett_2020_sumitomo", RelationType.REUSES_PAYOFF_PLAYBOOK, "buffett_2020_itochu",
     "同属日本五大商社超低息日元负债匹配高股息现金流套利组合"),
    ("buffett_2002_petrochina_h", RelationType.CONTRASTS_WITH, "buffett_2006_conocophillips",
     "油气周期的买点决定生死：2002 在低油价+极低估值买中石油 H 大赚 8 倍，2006 在油价顶部买康菲巨亏"),
    ("lynch_1985_gca", RelationType.COUNTER_EXAMPLE_OF, "lynch_1985_applied_materials",
     "同一场 1985 半导体设备下行周期：高负债+大客户集中让 GCA 濒临溃败，稳健财务与研发迭代让应用材料穿越周期成巨头"),
    ("lynch_1982_chrysler", RelationType.CONTRASTS_WITH, "buffett_1976_geico",
     "困境反转经典对照：克莱斯勒靠新帅艾柯卡+政府贷款担保+爆款厢式车绝地翻身，GEICO 靠低成本直销护城河+换帅止血"),
    ("templeton_1939_wartime_basket", RelationType.REUSES_PAYOFF_PLAYBOOK, "buffett_1973_washington_post",
     "极度悲观时点买入：邓普顿用一揽子分散低价股应对战争极端不确定性，巴菲特用集中重仓押注高确定性特许经营"),
    ("dalio_2008_gfc", RelationType.CONTRASTS_WITH, "dalio_2020_q1_drawdown",
     "同一套宏观债务周期与分散化框架：2008 通过提前识别去杠杆逆势获利，2020Q1 在突发性外生休克中遭遇相关性飙升回撤"),
]


def _split_sections(md_text: str) -> tuple[str, dict[str, str]]:
    """Split markdown into H1 title and map of H2 heading -> section body."""
    title = ""
    sections: dict[str, list[str]] = {}
    current_h2: str | None = None

    for line in md_text.splitlines():
        if line.startswith("# ") and not title:
            title = line[2:].strip()
            continue
        if line.startswith("## "):
            current_h2 = line[3:].strip()
            sections[current_h2] = []
            continue
        if current_h2 is not None:
            sections[current_h2].append(line)

    return title, {k: "\n".join(v).strip() for k, v in sections.items()}


def _find_section(sections: dict[str, str], prefix: str) -> str:
    for k, v in sections.items():
        if k.startswith(prefix):
            return v
    return ""


def _parse_markdown_table(text: str) -> list[list[str]]:
    rows: list[list[str]] = []
    for line in text.splitlines():
        s = line.strip()
        if not s.startswith("|"):
            continue
        cells = [c.strip() for c in s.strip("|").split("|")]
        if all(re.fullmatch(r":?-+:?", c) or c == "" for c in cells):
            continue
        rows.append(cells)
    return rows


def _parse_overview_table(sec1: str) -> dict[str, str]:
    rows = _parse_markdown_table(sec1)
    kv: dict[str, str] = {}
    for row in rows[1:] if len(rows) > 1 else rows:
        if len(row) >= 2:
            k = row[0].replace("**", "").strip()
            v = row[1].replace("**", "").strip()
            kv[k] = v
    return kv


def _parse_pricing_anchor_table(sec5: str) -> list[dict[str, str]]:
    rows = _parse_markdown_table(sec5)
    if len(rows) < 2:
        return []
    headers = [h.replace("**", "").strip() for h in rows[0]]
    out: list[dict[str, str]] = []
    for row in rows[1:]:
        if len(row) >= 3:
            out.append(
                {
                    "dimension": row[0].replace("**", "").strip(),
                    "market_anchor": row[1].replace("**", "").strip(),
                    "master_anchor": row[2].replace("**", "").strip(),
                    "headers": " | ".join(headers[:3]),
                }
            )
    return out


def _clean_text_snippet(text: str, max_len: int = 380) -> str:
    # Remove mermaid blocks and markdown tables for clean prose summary
    cleaned = re.sub(r"```mermaid.*?```", "", text, flags=re.S)
    lines = [
        l.strip()
        for l in cleaned.splitlines()
        if l.strip() and not l.strip().startswith("|") and not l.strip().startswith("---")
    ]
    joined = " ".join(lines)
    joined = re.sub(r"\s+", " ", joined).strip()
    if len(joined) > max_len:
        return joined[: max_len - 1].rstrip() + "…"
    return joined


def _extract_checklists(sec7: str, case_id: str, tags: list[str]) -> list[ReusableCheck]:
    items: list[str] = []
    for line in sec7.splitlines():
        m = re.match(r"^\s*\d+\.\s+(.*)$", line.strip())
        if m:
            items.append(m.group(1).replace("**", "").strip())

    checks: list[ReusableCheck] = []
    for i, item in enumerate(items[:3], start=1):
        # Split into audit question and falsification hint if colon/dash present
        parts = re.split(r"[：:]", item, maxsplit=1)
        if len(parts) == 2:
            label, body = parts[0].strip(), parts[1].strip()
            question = f"{label}：{body}"
        else:
            question = item
        checks.append(
            ReusableCheck(
                id=f"{case_id}_chk_{i}",
                trigger_tags=tags or ["general_case"],
                audit_question=question,
                falsification_signal=f"对照检验不满足：{question[:90]}",
            )
        )
    if not checks:
        checks.append(
            ReusableCheck(
                id=f"{case_id}_chk_1",
                trigger_tags=tags or ["general_case"],
                audit_question=_clean_text_snippet(sec7, 180) or "检查原始逻辑、赔率结构与证伪条件是否成立？",
                falsification_signal="核心前置假设被一手数据证伪或风险敞口失控",
            )
        )
    return checks


def _infer_market(asset_name: str, industry: str, tags_text: str) -> MarketType:
    blob = f"{asset_name} {industry} {tags_text}"
    if any(k in blob for k in ("600519", "茅台", "A股", "SH", "SZ")):
        return MarketType.CN
    if any(k in blob for k in ("港股", "港元", "0700", "腾讯", "中石油H", "泡泡玛特", "9992", "HK")):
        return MarketType.HK
    if any(k in blob for k in ("伊藤忠", "丸红", "三菱", "三井", "住友", "日本", "商社")):
        return MarketType.JP
    if any(k in blob for k in ("英镑", "欧债", "欧股", "沃尔沃", "标致", "欧洲")):
        return MarketType.EU
    if any(k in blob for k in ("泰铢", "俄债", "俄罗斯", "墨西哥", "阿根廷")):
        return MarketType.EM
    if any(k in blob for k in ("尾部", "黑天鹅", "危机", "套利", "全局", "大奖章", "宏观")):
        return MarketType.GLOBAL_MACRO
    return MarketType.US


def _infer_instrument(asset_name: str, industry: str, tags_text: str, investor: str) -> str:
    blob = f"{asset_name} {industry} {tags_text}"
    if investor == "nassim_taleb" or "看跌期权" in blob or "尾部对冲" in blob or "权利金" in blob:
        return "otm_put_tail_hedge"
    if "CDS" in blob or "次贷" in blob:
        return "cds_credit_short"
    if "做空" in blob or "狙击" in blob:
        return "macro_short_fx_or_equity"
    if "套利" in blob or "大奖章" in blob:
        return "quant_stat_arb"
    if "全资" in blob or "买断" in blob or "PCP" in blob:
        return "control_buyout"
    if "商社" in blob:
        return "yen_debt_funded_equity"
    return "common_equity"


def _infer_outcome_and_exit(
    title: str, ret_text: str, exit_time: str, tags_text: str, case_id: str
) -> tuple[OutcomeClass, ExitType, list[str]]:
    blob = f"{title} {ret_text} {tags_text} {case_id}"
    failures: list[str] = []

    if case_id in ("lynch_missed_lockheed", "munger_2008_missed_tesla") or "missed" in case_id:
        return OutcomeClass.EARLY_EXIT_REGRET, ExitType.EARLY_EXIT, ["missed_outlier_opportunity"]

    # Explicit winning overrides where title/tags mention a rival's collapse or entry-time losses
    if case_id in ("lynch_1982_fannie_mae", "lynch_1985_applied_materials"):
        return OutcomeClass.BIG_WINNER, ExitType.VALUATION_OR_TAX_REBALANCE, []
    if case_id == "lynch_dunkin_donuts":
        return OutcomeClass.WINNER, ExitType.VALUATION_OR_TAX_REBALANCE, []

    if any(
        k in blob
        for k in (
            "崩塌",
            "反面教材",
            "失败",
            "失利",
            "教训",
            "mistake",
            "loss",
            "collapse",
            "defeat",
            "drawdown",
            "bleed",
            "paradox",
            "阿里巴巴",
            "康菲",
            "PCP",
        )
    ) or case_id == "lynch_1985_gca" or any(k in ret_text for k in ("亏", "破产", "归零", "减记")):
        if "杠杆" in blob or "ltcm" in case_id or "阿里巴巴" in blob:
            failures.append("leverage_and_ruin_risk")
        if "相关性" in blob or "流动性" in blob or "2020q1" in case_id:
            failures.append("correlation_breakdown_under_stress")
        if "期权" in blob or "磨损" in blob or "权利金" in blob or "puts" in case_id:
            failures.append("option_theta_bleed_or_timing_mismatch")
        if "周期" in blob or "康菲" in blob or "PCP" in blob or case_id == "lynch_1985_gca":
            failures.append("cycle_top_entry_or_overpay")
        if "干预" in blob or "港元" in blob:
            failures.append("sovereign_policy_counterparty_risk")
        if "悖论" in blob or "paradox" in case_id:
            failures.append("investor_behavior_gap")
        if not failures:
            failures.append("thesis_or_timing_error")

        if "未退出" in exit_time or "持续" in exit_time or "滚动" in exit_time:
            return OutcomeClass.MIXED, ExitType.ONGOING, failures
        return OutcomeClass.STRUCTURAL_MISTAKE, ExitType.THESIS_BROKEN, failures

    if "未退出" in exit_time or "至今" in exit_time or "持续" in exit_time or "长期滚动" in exit_time:
        return OutcomeClass.BIG_WINNER if any(k in ret_text for k in ("倍", "100%", "3612%", "年化")) else OutcomeClass.ONGOING, ExitType.PERMANENT_HOLD, []

    if any(k in ret_text for k in ("倍", "3612%", "10亿", "百亿", "66%", "40%", "29%")):
        return OutcomeClass.BIG_WINNER, ExitType.VALUATION_OR_TAX_REBALANCE, []
    return OutcomeClass.WINNER, ExitType.VALUATION_OR_TAX_REBALANCE, []


def _map_zh_tags_to_canonical(raw_tags: list[str], investor: str, failures: list[str]) -> list[str]:
    """Map Chinese overview tags to canonical English/Chinese searchable trigger tags."""
    tag_map = {
        "尾部对冲": "tail_risk",
        "黑天鹅": "tail_risk",
        "正凸性": "asymmetric_payoff",
        "危机": "crisis_mispricing",
        "逆向": "crisis_mispricing",
        "困境反转": "turnaround",
        "品牌": "consumer_brand",
        "护城河": "franchise_moat",
        "消费": "consumer_brand",
        "科技": "low_pe_tech",
        "生态": "consumer_ecosystem",
        "杠杆": "leverage_risk",
        "套利": "stat_arb",
        "相关性": "fake_diversification",
        "流动性": "liquidity_shock",
        "做空": "macro_short",
        "汇率": "fx_peg_break",
        "次贷": "credit_bubble_short",
        "周期": "commodity_cycle",
        "油": "commodity_cycle",
        "零售": "retail_expansion",
        "成长": "high_growth_expansion",
        "量化": "quant_discipline",
        "磨损": "option_bleed",
        "低波动": "low_vol_complacency",
        "错失": "missed_opportunity",
        "未投": "missed_opportunity",
        "行为": "investor_behavior_gap",
        "银行": "banking_crisis",
        "商社": "structured_deal",
        "低息": "structured_deal",
    }
    out: list[str] = []
    for raw in raw_tags:
        clean = raw.strip()
        if not clean:
            continue
        out.append(clean)
        for zh_k, en_v in tag_map.items():
            if zh_k in clean and en_v not in out:
                out.append(en_v)
    out.append(investor)
    for f in failures:
        if f not in out:
            out.append(f)
    return list(dict.fromkeys(out))


def _make_blind_prompt(sec3: str, sec4: str, sec5: str, overview: dict[str, str]) -> str:
    """Construct a T0 blind scenario prompt stripping master name, target name, and future outcomes."""
    target = overview.get("投资标的", "")
    master = overview.get("投资大师 / 机构", "")
    industry = overview.get("公司所属行业", "未知行业")

    # Extract T0 consensus & macro context only (never Section 6 exit or Section 7 outcome)
    macro_snip = _clean_text_snippet(sec3, 180)
    cons_snip = _clean_text_snippet(sec5.split("|")[0], 140)
    raw = f"【所属行业：{industry}】背景：{macro_snip} 市场当时共识：{cons_snip} 站在建仓当下的盲态信息，你会怎么定性这笔机会、选什么工具与仓位、又用什么条件证伪？"

    # Anonymize obvious entity tokens
    tokens_to_mask: list[str] = []
    for text in (target, master):
        for piece in re.split(r"[\s/（()）·,，、]+", text):
            piece = piece.strip()
            if len(piece) >= 2 and piece not in ("公司", "集团", "银行", "基金", "策略", "单元", "投资", "国际", "美国", "中国", "全球"):
                tokens_to_mask.append(piece)
    for extra in ("巴菲特", "芒格", "段永平", "林奇", "塔勒布", "索罗斯", "达利欧", "西蒙斯", "伯里", "保尔森", "邓普顿", "LTCM", "Universa", "伯克希尔"):
        tokens_to_mask.append(extra)

    masked = raw
    for tok in sorted(set(tokens_to_mask), key=len, reverse=True):
        masked = masked.replace(tok, "【某主体】")
    return masked


def parse_review_markdown(
    md_path: Path, case_id: str, investor_slug: str
) -> CaseState:
    """Deterministically parse a unified-template trade review markdown into CaseState."""
    text = md_path.read_text(encoding="utf-8")
    title, sections = _split_sections(text)

    sec1 = _find_section(sections, "一、")
    sec3 = _find_section(sections, "三、")
    sec4 = _find_section(sections, "四、")
    sec5 = _find_section(sections, "五、")
    sec6 = _find_section(sections, "六、")
    sec7 = _find_section(sections, "七、")

    ov = _parse_overview_table(sec1)
    asset_name = ov.get("投资标的", md_path.stem)
    industry = ov.get("公司所属行业", "综合")
    entry_time = ov.get("首次建仓时间", "见原文")
    exit_time = ov.get("完全清仓时间", "未退出/见原文")
    hold_period = ov.get("持有周期", "见原文")
    max_pos = ov.get("最高仓位占比", "未披露")
    core_ret = ov.get("核心收益情况", "见原文")
    raw_tags_str = ov.get("交易类型标签", "")
    raw_tags = [t.strip() for t in re.split(r"[/、,，|]+", raw_tags_str) if t.strip()]

    has_dispute = any(k in core_ret or k in text for k in ("另有", "另口径", "口径冲突", "口径不一"))
    ret_tier = EvidenceTier.DISPUTED if has_dispute else EvidenceTier.SECONDARY

    market = _infer_market(asset_name, industry, raw_tags_str)
    instrument = _infer_instrument(asset_name, industry, raw_tags_str, investor_slug)
    outcome_cls, exit_type, failures = _infer_outcome_and_exit(
        title, core_ret, exit_time, raw_tags_str, case_id
    )
    canonical_tags = _map_zh_tags_to_canonical(raw_tags, investor_slug, failures)

    pricing_table = _parse_pricing_anchor_table(sec5)
    consensus_text = _clean_text_snippet(sec5.split("|")[0], 260) or _clean_text_snippet(sec5, 260)
    variant_text = _clean_text_snippet(sec5.split("**核心预期差")[-1] if "核心预期差" in sec5 else sec5, 300)
    mindset_text = _clean_text_snippet(sec7.split("Checklist")[0] if "Checklist" in sec7 else sec7, 320)

    # Extract ticker if present in asset_name
    ticker_m = re.search(r"\b([A-Z]{2,5}(?:\.[A-Z]{1,2})?|\d{5,6}\.(?:SH|SZ|HK))\b", asset_name)
    ticker = ticker_m.group(1) if ticker_m else None

    unverified_notes: list[str] = []
    if "估算" in text or "约" in core_ret:
        unverified_notes.append("文档含公开资料量级估算或‘约’口径，引用前需核对一手年报/披露原件")
    if has_dispute:
        unverified_notes.append(f"存在多口径并列（详见原文收益/数据口径说明）：{core_ret[:120]}")

    # Determine industry stage heuristically from text
    ind_stage = "mature"
    if investor_slug in ("nassim_taleb", "george_soros", "ray_dalio", "ltcm", "jim_simons"):
        ind_stage = "macro_event"
    elif any(k in sec3 + sec4 for k in ("范式", "颠覆", "转型", "替代")):
        ind_stage = "paradigm_shift"
    elif any(k in sec3 + sec4 for k in ("衰退", "萎缩", "过剩")):
        ind_stage = "structural_decline"
    elif any(k in sec3 + sec4 for k in ("早期", "初期", "蓝海", "低渗透")):
        ind_stage = "early_s_curve"
    elif any(k in sec3 + sec4 for k in ("扩张", "快速成长", "高增长")):
        ind_stage = "expanding"

    checks = _extract_checklists(sec7, case_id, canonical_tags)

    return CaseState(
        case_id=case_id,
        title=title or md_path.stem,
        investor=investor_slug,
        asset=AssetInfo(
            name=asset_name,
            ticker=ticker,
            market=market,
            instrument=instrument,
        ),
        meta=CaseMeta(
            era_stage=raw_tags[0] if raw_tags else "master_trade",
            outcome_class=outcome_cls,
            capital_constraint=f"仓位与资金约束：{max_pos}",
            scope_note=f"入库自 {md_path.parent.name}/{md_path.name}（统一复盘模板）",
        ),
        state_at_entry=StateAtEntry(
            entry_window=entry_time,
            macro_regime=MacroRegime(
                status="partial",
                summary=_clean_text_snippet(sec3, 360),
            ),
            industry_penetration=IndustryPenetration(
                stage=ind_stage,
                note=f"{industry} — {_clean_text_snippet(sec4, 220)}",
            ),
            forced_sellers=_clean_text_snippet(sec3, 180),
            micro_facts={
                "entry_window_overview": Claim(
                    value=entry_time, tier=EvidenceTier.SECONDARY, source=md_path.name
                ),
                "industry_and_position_t0": Claim(
                    value=industry,
                    tier=EvidenceTier.SECONDARY,
                    note=_clean_text_snippet(sec4, 180),
                ),
            },
        ),
        consensus_vs_variant=ConsensusVsVariant(
            market_priced_in=consensus_text,
            non_consensus_thesis=variant_text,
            ground_truth_check=checks[0].audit_question,
        ),
        payoff_structure=PayoffStructure(
            downside_protection=_clean_text_snippet(sec6, 260),
            upside_convexity=_clean_text_snippet(sec5, 220),
            position_sizing=Claim(
                value=max_pos,
                tier=EvidenceTier.SECONDARY,
                source=md_path.name,
            ),
        ),
        outcome_and_failure=OutcomeAndFailure(
            holding_years=Claim(
                value=hold_period,
                tier=EvidenceTier.SECONDARY,
                note=f"建仓: {entry_time} | 退出: {exit_time}",
            ),
            exit_type=exit_type,
            exit_reason=_clean_text_snippet(sec6.split("卖出")[-1] if "卖出" in sec6 else sec6, 300),
            return_summary=Claim(
                value=core_ret,
                tier=ret_tier,
                source=md_path.name,
            ),
            failure_taxonomy=failures,
        ),
        reusable_checks=checks,
        relations=[],
        unverified_notes=unverified_notes,
        blind_prompt_hint=_make_blind_prompt(sec3, sec4, sec5, ov),
        industry=industry,
        raw_tags_zh=raw_tags,
        mindset_summary=mindset_text,
        pricing_anchor_table=pricing_table,
        source_doc_path=f"{md_path.parent.name}/{md_path.name}",
    )


def ingest_master_corpus(source_dir: Path, cases_root: Path) -> dict[str, Any]:
    """Ingest all markdown files from source_dir into cases_root/masters and enrich overlapping Buffett YAMLs."""
    md_files = sorted(p for p in source_dir.rglob("*.md") if not p.name.startswith("_"))

    # Load existing cases/buffett YAML files by case_id for enrichment
    buffett_dir = cases_root / "buffett"
    existing_buffett_paths: dict[str, Path] = {}
    if buffett_dir.exists():
        for yp in sorted(buffett_dir.glob("*.yaml")):
            raw = yaml.safe_load(yp.read_text(encoding="utf-8"))
            if isinstance(raw, dict) and "case_id" in raw:
                existing_buffett_paths[raw["case_id"]] = yp

    created_cases: dict[str, tuple[Path, CaseState]] = {}
    enriched_count = 0
    skipped: list[str] = []

    for md_path in md_files:
        fname = md_path.name
        if fname in OVERLAP_BUFFETT_MAP:
            target_id = OVERLAP_BUFFETT_MAP[fname]
            if target_id in existing_buffett_paths:
                yp = existing_buffett_paths[target_id]
                existing = CaseState.model_validate(yaml.safe_load(yp.read_text(encoding="utf-8")))
                parsed = parse_review_markdown(md_path, target_id, "warren_buffett")
                # Enrich missing macro context, pricing anchor table, Chinese tags & mindset without touching primary claims
                if existing.state_at_entry.macro_regime.status == "todo_enrich":
                    existing.state_at_entry.macro_regime.status = "partial"
                    existing.state_at_entry.macro_regime.summary = parsed.state_at_entry.macro_regime.summary
                existing.industry = parsed.industry
                existing.raw_tags_zh = parsed.raw_tags_zh
                existing.mindset_summary = parsed.mindset_summary
                existing.pricing_anchor_table = parsed.pricing_anchor_table
                existing.source_doc_path = f"{md_path.parent.name}/{md_path.name}"
                yp.write_text(
                    yaml.safe_dump(
                        existing.model_dump(mode="json"),
                        allow_unicode=True,
                        sort_keys=False,
                        width=110,
                    ),
                    encoding="utf-8",
                )
                enriched_count += 1
            continue

        if fname not in FILENAME_TO_CASE_ID:
            skipped.append(str(md_path))
            continue

        case_id, investor_slug, subdir = FILENAME_TO_CASE_ID[fname]
        case = parse_review_markdown(md_path, case_id, investor_slug)
        out_path = cases_root / "masters" / subdir / f"{case_id}.yaml"
        created_cases[case_id] = (out_path, case)

    # Wire curated cross-master relations onto newly created cases (and existing Buffett cases if src is existing)
    all_valid_ids = set(existing_buffett_paths.keys()) | set(created_cases.keys())
    wired_edges = 0

    for src_id, rel_type, dst_id, rationale in CROSS_MASTER_RELATIONS:
        if src_id not in all_valid_ids or dst_id not in all_valid_ids:
            continue
        new_rel = CaseRelation(type=rel_type, target_case_id=dst_id, rationale=rationale)
        if src_id in created_cases:
            _, case_obj = created_cases[src_id]
            if not any(r.target_case_id == dst_id and r.type == rel_type for r in case_obj.relations):
                case_obj.relations.append(new_rel)
                wired_edges += 1
        elif src_id in existing_buffett_paths:
            yp = existing_buffett_paths[src_id]
            case_obj = CaseState.model_validate(yaml.safe_load(yp.read_text(encoding="utf-8")))
            if not any(r.target_case_id == dst_id and r.type == rel_type for r in case_obj.relations):
                case_obj.relations.append(new_rel)
                yp.write_text(
                    yaml.safe_dump(
                        case_obj.model_dump(mode="json"),
                        allow_unicode=True,
                        sort_keys=False,
                        width=110,
                    ),
                    encoding="utf-8",
                )
                wired_edges += 1

    # Write all new cases to disk
    for out_path, case_obj in created_cases.values():
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(
            yaml.safe_dump(
                case_obj.model_dump(mode="json"),
                allow_unicode=True,
                sort_keys=False,
                width=110,
            ),
            encoding="utf-8",
        )

    return {
        "scanned_markdown_files": len(md_files),
        "new_cases_created": len(created_cases),
        "existing_buffett_enriched": enriched_count,
        "cross_master_edges_wired": wired_edges,
        "skipped_files": skipped,
        "total_cases_expected": len(all_valid_ids),
    }
