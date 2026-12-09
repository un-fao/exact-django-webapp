"""Inventory rows say whether they are a carbon stock at the start or a start-year emission."""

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
