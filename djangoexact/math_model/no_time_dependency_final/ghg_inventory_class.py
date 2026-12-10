import copy
from .ghg_emissions_classes import Emission, ActivityTypes, GasTypes, BreakdownTypes
from collections import defaultdict


def _check_value(gas_type, value, activity):
    """An inventory row is a single baseline (start-year) number.

    Producers have twice put something else in this slot -- a per-year series, and a
    GasTypes enum from swapped positional args -- and neither failed until
    Inventory.to_total() summed it three frames later, or never at all, since
    to_by_activity_gas passes the value straight into the response and cache JSON.
    Fail at the producer instead. Every value entering an Inventory passes here.
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"Inventory value for {gas_type} / {activity} must be a number, got {type(value).__name__}: {value!r}")


# Rows of these activities hold a carbon stock at the start (stock x hectares x 44/12), not a
# start-year emission: charts show them apart and never add them to the yearly emissions.
STOCK_ACTIVITIES = frozenset({
    ActivityTypes.SOIL_CO2_CHANGE,
    ActivityTypes.BIOMASS,
    ActivityTypes.AGB_GROWTH,
    ActivityTypes.BGB_GROWTH,
    ActivityTypes.LITTER,
    ActivityTypes.DEADWOOD,
    ActivityTypes.DOM,
})
_STOCK_VALUES = frozenset(a.value for a in STOCK_ACTIVITIES)


def inventory_kind(activity) -> str:
    """"stock" or "emission" for an ActivityTypes member or its value (cached rows store the value)."""
    return "stock" if getattr(activity, "value", activity) in _STOCK_VALUES else "emission"


def has_non_co2_stock(rows) -> bool:
    """True for to_dict() rows written by the forest-management bug that filed the soil stock under N2O."""
    return any(inventory_kind(r.get("activity")) == "stock" and (r.get("gas_type") or {}).get("name") != "CO2" for r in rows)


def has_stock_as_som(rows) -> bool:
    """True for to_dict() rows written by the flooded-rice bug that filed the soil stock as SOM: every module's SOM row is 0."""
    return any(r.get("activity") == ActivityTypes.SOM.value and r.get("value") for r in rows)


def _group(rows, field):
    totals = defaultdict(float)
    for row in rows:
        key = row["gas_type"]["name"] if field == "gas_type" else row["activity"]
        totals[key, row["kind"]] += row["value"]
    return [{field: {"name": key} if field == "gas_type" else key, "kind": kind, "value": value} for (key, kind), value in totals.items()]


def inventory_breakdown(rows, by=BreakdownTypes.TOTAL):
    """Inventory.breakdown(by) from to_dict() rows; fills "kind" on rows cached before it existed."""
    rows = [{**row, "kind": row.get("kind") or inventory_kind(row.get("activity"))} for row in rows]
    match by:
        case BreakdownTypes.ACTIVITY:
            return _group(rows, "activity")
        case BreakdownTypes.GAS:
            return _group(rows, "gas_type")
        case BreakdownTypes.ACTIVITY_GAS:
            return rows
        case _:
            return sum(row["value"] for row in rows)


class InventoryPerGasPerActivity(Emission):
    def __init__(self, gas_type: GasTypes, value: float, activity: ActivityTypes):
        _check_value(gas_type, value, activity)
        super().__init__(value, gas_type)
        self.activity: ActivityTypes = activity

    @property
    def kind(self) -> str:
        return inventory_kind(self.activity)

    def to_dict(self):
        return {
            "activity": self.activity.value if self.activity else None,
            "gas_type": {"name": self.gas_type.name if self.gas_type else None},
            "kind": self.kind,
            "value": self.value,
        }

    def __add__(self, other):
        return InventoryPerGasPerActivity(self.gas_type, self.value + other.value, self.activity)

    def __sub__(self, other):
        return InventoryPerGasPerActivity(self.gas_type, self.value - other.value, self.activity)


class _InventoryList(list):
    """List subclass that can also be called as a function for backward compatibility."""

    def __call__(self, item):
        self.append(item)


class Inventory:
    def __init__(self):
        self.emissions_by_sector_by_gas = _InventoryList()

    def __deepcopy__(self, memo):
        new_obj = Inventory.__new__(Inventory)
        new_obj.emissions_by_sector_by_gas = _InventoryList(copy.deepcopy(item, memo) for item in self.emissions_by_sector_by_gas)
        return new_obj

    def to_dict(self):
        return [item.to_dict() for item in self.emissions_by_sector_by_gas]

    def to_total(self):
        return sum(item.value for item in self.emissions_by_sector_by_gas)

    def to_by_activity(self):
        return inventory_breakdown(self.to_dict(), BreakdownTypes.ACTIVITY)

    def to_by_gas(self):
        return inventory_breakdown(self.to_dict(), BreakdownTypes.GAS)

    def to_by_activity_gas(self):
        return self.to_dict()

    def breakdown(self, by=BreakdownTypes.TOTAL):
        return inventory_breakdown(self.to_dict(), by)

    def add_emission(self, gas_type: GasTypes, value: float, activity: ActivityTypes):
        _check_value(gas_type, value, activity)  # the merge branch below never reaches the constructor
        for item in self.emissions_by_sector_by_gas:
            if item.gas_type == gas_type and item.activity == activity:
                item.value += value
                return
        self.emissions_by_sector_by_gas.append(InventoryPerGasPerActivity(gas_type, value, activity))

    def __add__(self, other):
        result = copy.deepcopy(self)
        for item in other.emissions_by_sector_by_gas:
            result.add_emission(item.gas_type, item.value, item.activity)
        return result

    def __sub__(self, other):
        result = copy.deepcopy(self)
        for item in other.emissions_by_sector_by_gas:
            result.add_emission(item.gas_type, -item.value, item.activity)
        return result
