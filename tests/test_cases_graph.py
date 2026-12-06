"""Tests for the 104-case multi-master + A-share growth cycle graph, game modes, and HTML workbench."""

from pathlib import Path

from omnirisk.graph import CaseGraphIndex, load_cases
from omnirisk.schema import OutcomeClass
from omnirisk.web import generate_workbench_html

CASES_DIR = Path(__file__).resolve().parents[1] / "cases"


def test_full_104_master_and_ashare_cases_validate_and_index() -> None:
    cases = load_cases(CASES_DIR)
    assert len(cases) == 104

    case_map = {c.case_id: c for c in cases}
    # Verify previously mislabeled Lynch winning cases are cleanly fixed
    assert case_map["lynch_1985_applied_materials"].meta.outcome_class == OutcomeClass.BIG_WINNER
    assert case_map["lynch_1982_fannie_mae"].meta.outcome_class == OutcomeClass.BIG_WINNER
    assert case_map["lynch_dunkin_donuts"].meta.outcome_class == OutcomeClass.WINNER

    idx = CaseGraphIndex(":memory:")
    try:
        n = idx.rebuild_from_cases(cases)
        assert n == 104

        audit = idx.audit_gaps()
        assert audit["total_cases"] == 104
        assert audit["total_edges"] >= 75
        assert audit["disputed_claims_count"] >= 20
        assert audit["unverified_claims_count"] >= 4
    finally:
        idx.close()


def test_two_hop_query_pulls_ibm_counter_example_for_apple() -> None:
    cases = load_cases(CASES_DIR)
    idx = CaseGraphIndex(":memory:")
    try:
        idx.rebuild_from_cases(cases)
        res = idx.query_with_counterexamples(tags=["low_pe_tech", "share_buyback"])
        hop1_ids = {h["case_id"] for h in res["hop1_matches"]}
        assert "buffett_2016_apple" in hop1_ids
        assert "buffett_2011_ibm" in hop1_ids

        mirror_ids = {c["counter_case_id"] for c in res["hop2_counter_examples"]}
        assert "buffett_2011_ibm" in mirror_ids or "buffett_2016_apple" in mirror_ids
    finally:
        idx.close()


def test_growth_momentum_game_mode_pulls_paired_winners_and_counterexamples() -> None:
    cases = load_cases(CASES_DIR)
    idx = CaseGraphIndex(":memory:")
    try:
        idx.rebuild_from_cases(cases)
        res = idx.query_with_counterexamples(
            game_mode="growth_momentum",
            tags=["s_curve_penetration", "earnings_acceleration", "theme_hype_no_earnings"],
            limit=6,
        )
        assert res["game_mode_rubric"]["game_mode"] == "growth_momentum"
        assert "10 倍 PE" in res["game_mode_rubric"]["wrong_ruler_warning"]

        hop1_ids = {h["case_id"] for h in res["hop1_matches"]}
        outcomes = {h["outcome_class"] for h in res["hop1_matches"]}
        # Must include both winning growth plays AND painful counter-examples
        assert "big_winner" in outcomes
        assert "structural_mistake" in outcomes
        assert hop1_ids & {
            "ashare_2019_2021_catl_ev_scurve",
            "ashare_2023_2024_innolight_ai_optical",
            "druckenmiller_2022_nvidia_ai_wave",
            "oneil_1963_syntex_canslim",
        }
        assert hop1_ids & {
            "ashare_2023_hongbo_ai_theme_fade",
            "ashare_2021_2023_longi_pv_overcapacity",
            "druckenmiller_2000_dotcom_fomo_loss",
        }
    finally:
        idx.close()


def test_cross_master_regime_and_counterexample_edges() -> None:
    cases = load_cases(CASES_DIR)
    idx = CaseGraphIndex(":memory:")
    try:
        idx.rebuild_from_cases(cases)
        # Taleb 2020 links across masters to Buffett Airlines & Dalio 2020Q1
        taleb_neighbors = {n["neighbor_case_id"] for n in idx.get_neighbors("taleb_2020_covid_crash")}
        assert "buffett_2016_airlines" in taleb_neighbors
        assert "dalio_2020_q1_drawdown" in taleb_neighbors

        # LTCM 1998 links to Soros Russia, Taleb 2008, Simons Medallion
        ltcm_neighbors = {n["neighbor_case_id"] for n in idx.get_neighbors("ltcm_1998_collapse")}
        assert "soros_1998_russia_loss" in ltcm_neighbors
        assert "taleb_2008_subprime_tail" in ltcm_neighbors
        assert "simons_1990_2008_medallion" in ltcm_neighbors

        # New A-share & growth edges: Innolight <-> Hongbo & Druckenmiller Nvidia; LONGi <-> CATL & ConocoPhillips
        inno_neighbors = {
            n["neighbor_case_id"] for n in idx.get_neighbors("ashare_2023_2024_innolight_ai_optical")
        }
        assert "ashare_2023_hongbo_ai_theme_fade" in inno_neighbors
        assert "druckenmiller_2022_nvidia_ai_wave" in inno_neighbors

        longi_neighbors = {
            n["neighbor_case_id"] for n in idx.get_neighbors("ashare_2021_2023_longi_pv_overcapacity")
        }
        assert "ashare_2019_2021_catl_ev_scurve" in longi_neighbors
        assert "buffett_2006_conocophillips" in longi_neighbors
    finally:
        idx.close()


def test_generate_chinese_html_workbench(tmp_path: Path) -> None:
    out = generate_workbench_html(CASES_DIR, tmp_path / "workbench.html")
    assert out.exists()
    html = out.read_text(encoding="utf-8")
    assert "个人金融 Harness 控制台" in html
    assert "tab-radar" in html
    assert "tab-harness" in html
    assert "taleb_2020_covid_crash" in html
    assert "ashare_2023_2024_innolight_ai_optical" in html
    assert "druckenmiller_2000_dotcom_fomo_loss" in html
    assert "景气成长 / S曲线主升" in html
    assert len(html) > 120_000
