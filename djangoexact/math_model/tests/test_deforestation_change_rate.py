"""Deforestation books its one-off losses under every change rate, "immediate" included."""

import pytest

from math_model.no_time_dependency_final.defo import Defo
from math_model.no_time_dependency_final.ghg_emissions_classes import ActivityTypes

AREA = 10.0
AGB, BGB_RATIO, LITTER, DW = 100.0, 0.2, 2.0, 3.0


def defo(rate_type):
    module = Defo(
        implementation_time=5,
        capitalization_time=15,
        rate_type=rate_type,
        delay=0,
        ha_start=0,
        ha_end=AREA,
        biomass_final_1_year_t_per_ha_default=0,
        nitrous_constant=273.0,
        methane_constant=27.0,
        fire_bool=True,
        n2o_vegetation=0.2,
        ch4_vegetation=6.8,
        cf_vegetation=0.5,
        moisture_emission_factor=0.01,
        litter=LITTER,
        dw=DW,
        hwp_before_t_dm_per_ha=0.0,
        mangrove_factor=0.47,
        agb_t_c_per_ha_default=AGB,
        bgb_t_c_per_ha_default_input_parameter=BGB_RATIO,
        c_n_ratio=15,
        soc_after_defo_tier_2=None,
        soc_reference_default=50.0,
        soc_reference_tier_2=None,
        **{f"{factor}_{side}_tier_2": None for factor in ("fmg", "fi", "flu", "soc") for side in ("start", "end")},
        **{f"{factor}_{side}_default": 1.0 for factor in ("fmg", "fi", "flu", "soc") for side in ("start", "end")},
        calculate_soc_som=False,
        end_module_has_growth=False,
    )
    module.calculate_emissions()
    return module


def line(module, activity):
    return [e.value for s in module.result.yearly_emissions_by_sector_by_gas if s.activity == activity for e in s.emissions]


@pytest.mark.parametrize("rate_type", ["linear", "exponential", "immediate"])
def test_losses_do_not_depend_on_the_change_rate(rate_type):
    module = defo(rate_type)
    assert sum(line(module, ActivityTypes.BIOMASS)) == pytest.approx(AGB * (1 + BGB_RATIO) * AREA * 44 / 12)
    assert sum(line(module, ActivityTypes.DOM)) == pytest.approx((LITTER + DW) * AREA * 44 / 12)
    assert sum(line(module, ActivityTypes.RESIDUE_BURNING)) > 0


def test_immediate_books_everything_in_the_first_year():
    biomass = line(defo("immediate"), ActivityTypes.BIOMASS)
    assert biomass[0] > 0
    assert biomass[0] == pytest.approx(sum(biomass))
    assert biomass[1:] == [0] * (len(biomass) - 1)
