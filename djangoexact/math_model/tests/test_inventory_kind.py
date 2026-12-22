"""Inventory rows say whether they are a carbon stock at the start or a start-year emission."""

from collections import defaultdict

import pytest

from math_model.no_time_dependency_final.coastal_wetlands import CoastalWetland
from math_model.no_time_dependency_final.flooded_rice import FloodedRice
from math_model.no_time_dependency_final.ghg_emissions_classes import ActivityTypes, BreakdownTypes, GasTypes
from math_model.no_time_dependency_final.ghg_inventory_class import STOCK_ACTIVITIES, Inventory, InventoryPerGasPerActivity, inventory_breakdown, inventory_kind
from math_model.tests.test_forest_rotation import afforestation_with_rotation


def sample_inventory():
    inventory = Inventory()
    inventory.add_emission(GasTypes.CO2, 1000.0, ActivityTypes.BIOMASS)
    inventory.add_emission(GasTypes.CO2, 500.0, ActivityTypes.SOIL_CO2_CHANGE)
    inventory.add_emission(GasTypes.CO2, 20.0, ActivityTypes.FUEL)
    inventory.add_emission(GasTypes.CH4, 7.0, ActivityTypes.FUEL)
    inventory.add_emission(GasTypes.CH4, 30.0, ActivityTypes.METHANE_ENTERIC_FERMENTATION)
    return inventory


def test_stock_activities_are_the_start_stock_pools():
    assert {a.name for a in STOCK_ACTIVITIES} == {"SOIL_CO2_CHANGE", "BIOMASS", "AGB_GROWTH", "BGB_GROWTH", "LITTER", "DEADWOOD", "DOM"}


def test_kind_of_a_row_follows_its_activity_enum_or_cached_value():
    assert InventoryPerGasPerActivity(GasTypes.CO2, 1.0, ActivityTypes.DEADWOOD).kind == "stock"
    assert InventoryPerGasPerActivity(GasTypes.CO2, 1.0, ActivityTypes.ELECTRICITY).kind == "emission"
    assert inventory_kind("Biomass") == "stock"
    assert inventory_kind("Fuel") == "emission"
    assert inventory_kind(None) == "emission"


def test_activity_gas_rows_carry_kind():
    rows = sample_inventory().breakdown(BreakdownTypes.ACTIVITY_GAS)
    assert rows[0] == {"activity": "Biomass", "gas_type": {"name": "CO2"}, "kind": "stock", "value": 1000.0}
    assert [r["kind"] for r in rows] == ["stock", "stock", "emission", "emission", "emission"]


def test_by_gas_keeps_stocks_apart_from_emissions_of_the_same_gas():
    rows = sample_inventory().breakdown(BreakdownTypes.GAS)
    assert rows == [
        {"gas_type": {"name": "CO2"}, "kind": "stock", "value": 1500.0},
        {"gas_type": {"name": "CO2"}, "kind": "emission", "value": 20.0},
        {"gas_type": {"name": "CH4"}, "kind": "emission", "value": 37.0},
    ]


def test_by_activity_rows_carry_kind():
    rows = sample_inventory().breakdown(BreakdownTypes.ACTIVITY)
    assert {r["activity"]: (r["kind"], r["value"]) for r in rows} == {
        "Biomass": ("stock", 1000.0),
        "Soil CO2 Change": ("stock", 500.0),
        "Fuel": ("emission", 27.0),
        "Methane Enteric Fermentation": ("emission", 30.0),
    }


def test_total_stays_a_plain_number():
    assert sample_inventory().breakdown(BreakdownTypes.TOTAL) == 1557.0


def test_rows_cached_without_kind_regroup_like_a_fresh_inventory():
    inventory = sample_inventory()
    legacy = [{k: v for k, v in row.items() if k != "kind"} for row in inventory.to_dict()]
    for by in BreakdownTypes:
        if by != BreakdownTypes.INVENTORY:
            assert inventory_breakdown(legacy, by) == inventory.breakdown(by)


def test_forest_management_soil_stock_is_co2():
    forest = afforestation_with_rotation()
    soil = [row for row in forest.inventory.emissions_by_sector_by_gas if row.activity == ActivityTypes.SOIL_CO2_CHANGE]
    assert [row.gas_type for row in soil] == [GasTypes.CO2]


def flooded_rice(is_minor_season):
    """100 ha of rice on soil holding 60 tC/ha."""
    ones = dict.fromkeys(
        [
            "EFc_ref", "SFw_ref", "SFp_ref", "cfoa", "yield_ref", "rice_slope", "rice_intercept", "methane_ef", "rice_cf", "nitrous_ef", "nitrous_constant", "methane_constant",
            "cultivation_period_ref", "fmg_start_default", "fmg_end_default", "flu_start_default", "flu_end_default", "fi_start_default", "fi_end_default", "ef_nitrous_som",
        ],
        1.0,
    )
    rice = FloodedRice(
        **ones, implementation_time=1, capitalization_time=9, rate_type="linear", delay=0, hectares_start=100, hectares_end=100, soc_start_default=60.0, soc_end_default=60.0,
        biomass_start_default=0.0, biomass_end_default=0.0, calculate_soc_som=True, calculate_biomass=False, straw_burnt=False, is_minor_season=is_minor_season,
    )
    rice.calculate_emissions()
    return {(row.activity, row.gas_type): row.value for row in rice.inventory.emissions_by_sector_by_gas}


def test_flooded_rice_soil_stock_is_co2_and_som_is_zero():
    rows = flooded_rice(is_minor_season=False)
    assert rows[ActivityTypes.SOIL_CO2_CHANGE, GasTypes.CO2] == pytest.approx(22000.0)
    assert rows[ActivityTypes.SOM, GasTypes.N2O] == 0


def test_flooded_rice_minor_season_does_not_count_the_soil_again():
    rows = flooded_rice(is_minor_season=True)
    assert rows[ActivityTypes.SOIL_CO2_CHANGE, GasTypes.CO2] == 0
    assert rows[ActivityTypes.SOM, GasTypes.N2O] == 0


def test_flooded_rice_ch4_is_the_emission_of_one_year_at_the_start():
    """Daily EF 3**0.59 kg/ha/day (straw 2 t/ha, all factors 1) x 1 day x 100 ha x GWP 1 / 1000, not x 10 years x 100 ha again."""
    rows = flooded_rice(is_minor_season=False)
    assert rows[ActivityTypes.CH4_EMITTED_RICE, GasTypes.CH4] == pytest.approx(3**0.59 * 100 / 1000)


def test_coastal_wetland_start_stocks_are_the_full_stocks_of_the_whole_area():
    """50 ha holding 14 tC/ha of biomass and 100 tC/ha of soil; excavation losing half the soil carbon does not change the start stocks."""
    wetland = CoastalWetland(
        implementation_time=1, capitalization_time=9, rate_type="linear", delay=0, maximum_area_for_water_management=50.0,
        area_drained_start=10.0, area_drained_end=20.0, area_excavated_start=0.0, area_excavated_end=5.0, area_revegated_start=0.0, area_revegated_end=0.0,
        agb_default=0.0, bgb_default=0.0, litter_default=0.0, deadwood_default=0.0, agb_tier_2=10.0, bgb_tier_2=2.0, litter_tier_2=1.0, deadwood_tier_2=1.0,
        soil_1m_default=100.0, EF_drainage_default=1.0, percentage_c_lost_excavation_default=0.5,
        ef_rewetting_carbon_default=0.0, ef_rewetting_methane_default=0.0, methane_constant=1.0, mangrove_factor=1.0,
    )
    wetland.calculate_emissions()
    stocks = defaultdict(float)
    for row in wetland.inventory.emissions_by_sector_by_gas:
        stocks[row.activity, row.gas_type] += row.value
    assert stocks[ActivityTypes.BIOMASS, GasTypes.CO2] == pytest.approx(14 * 50 * 44 / 12)
    assert stocks[ActivityTypes.SOIL_CO2_CHANGE, GasTypes.CO2] == pytest.approx(100 * 50 * 44 / 12)
