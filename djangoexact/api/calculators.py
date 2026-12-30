"""
Calculators module for the EX-ACT Django application.

This module contains calculator classes that interface between Django models and the mathematical
emission calculation models. Each calculator:
1. Fetches the necessary input data from Django models
2. Retrieves default values from IPCC tables when needed
3. Prepares inputs for the mathematical models
4. Executes the calculations through the appropriate mathematical model
5. Returns calculation results in a standardized format

The module implements the calculator pattern with a base calculator class and specialized
calculator classes for different types of emission sources and land use categories, including:
- Land modules (forests, croplands, grasslands, etc.)
- Livestock management
- Aquaculture and fisheries
- Energy usage (fuel and electricity)
- Value chain modules (storage, processing, packaging, transport)
- Infrastructure and buildings

Each calculator handles three possible scenarios:
- Start (baseline)
- With (with project)
- Without (without project)

Results are represented as pairs of MathResult objects (with, without) containing
the calculated emissions over time.
"""

import re
import copy
import json
from django.core import exceptions
import logging as log
import math
import statistics
import sys
import traceback
from abc import ABC, abstractmethod
from dataclasses import dataclass
from types import SimpleNamespace
from django.apps import apps

logger = log.getLogger(__name__)

from django.db.models import Q
import django.db.models as models
from ipcc import models as ipcc
from math_model.no_time_dependency_final.annuals import AnnualCropland as MathAnnualCropland
from math_model.no_time_dependency_final.coastal_wetlands import (
    CoastalWetland as MathCoastalWetland,
)
from math_model.no_time_dependency_final.defo import Defo as MathDeforestation
from math_model.no_time_dependency_final.fisheries_and_aquaculture import (
    CoastalAquaculture as MathAquaculture,
)
from math_model.no_time_dependency_final.fisheries_and_aquaculture import (
    Fishery as MathFishery,
)
from math_model.no_time_dependency_final.flooded_rice import (
    FloodedRice as MathFloodedRice,
)
from math_model.no_time_dependency_final.forest_management import (
    ForestManagement as MathForestManagement,
)
from api.services.forest_stock_difference import calculate_stock_difference
from math_model.no_time_dependency_final.ghg_emissions_classes import BreakdownTypes
from math_model.no_time_dependency_final.ghg_emissions_classes import (
    Result as MathResult,
)
from math_model.no_time_dependency_final.ghg_inventory_class import Inventory
from math_model.no_time_dependency_final.grassland_management import (
    GrasslandManagement as MathGrassland,
)
from math_model.no_time_dependency_final.inlands import AnnexedModule as MathOrganicSoil
from math_model.no_time_dependency_final.inlands import (
    PeatExtraction as MathPeatExtraction,
)
from math_model.no_time_dependency_final.inputs import (
    ElectricityConsumption,
    SolidAndLiquidFuelsConsumption,
    NewIrrigation,
    OperationPhaseIrrigation,
)
from math_model.no_time_dependency_final.inputs import Inputs as MathInputs
from math_model.no_time_dependency_final.inputs import Roads as MathRoads
from math_model.no_time_dependency_final.livestock import Livestock as MathLivestock
from math_model.no_time_dependency_final.oluc import (
    OtherLandUseChanges as MathOtherLandUseChanges,
)
from math_model.no_time_dependency_final.perennial_cropping import (
    PerennialCropland as MathPerennialCropland,
)
from math_model.no_time_dependency_final.waterbodies import (
    CoastalWaterbodies as MathWaterbodies,
)

from math_model.no_time_dependency_final.not_cultivated_land import (
    NotCultivatedLand as MathNotCultivatedLand,
)

from api.utilities import getattr_or_default
from api.services import reservoirs
from api.services.organic_soil_peat import apply_water_table_class
from api import reference_cache

from . import utilities as utils
from .models import (
    Activity,
    Submodule,
    AnnualCropland,
    Aquaculture,
    BiomassModule,
    Building,
    Climate,
    CoastalWetland,
    Country,
    OtherLand,
    Electricity,
    Energy,
    FloodedRice,
    ForestDisturbance,
    ForestManagement,
    Fuel,
    Grassland,
    Input,
    InputEntry,
    InputType,
    SalinityType,
    Irrigation,
    IrrigationPhase,
    IrrigationSystem,
    LandModule,
    LandModuleNoScenarios,
    LandUseChange,
    LandUseType,
    LargeFishery,
    Livestock,
    Module,
    Moisture,
    OrganicInputType,
    OrganicSoil,
    PerennialCropland,
    Project,
    Region,
    Road,
    Settlement,
    SetAside,
    SmallFishery,
    SoilType,
    Waterbody,
    ModuleType,
    MinorSeasonFloodedRice,
    SingleBiomassModule,
    ChangeRate,
    AboveBelowGroundBiomassModule,
    Transport,
    Packaging,
    Storage,
    Processing,
    TransportEntry,
    PackagingEntry,
    StorageEntry,
    ProcessingEntry,
    ApplicationParameter,
    FuelType,
    OtherInfrastructure,
    ElectricityMixin,
    FuelMixin,
    ValueChainSubmodule,
    EnergyEntry,
    RefrigerantType,
    get_ready_status,
)
from api.utilities import DefaultValue
from math_model.no_time_dependency_final.value_chains import ValueChain as MathValueChain
from math_model.no_time_dependency_final.ghg_emissions_classes import ActivityTypes as MathActivityTypes


CALCULATE_SOC_SOM_START_W = False
CALCULATE_SOC_SOM_START_WO = False
CALCULATE_SOC_SOM_W = True
CALCULATE_SOC_SOM_WO = True

PLOT_GRAPHS = False


def is_luc_remaining_same(module: LandModule) -> bool:
    """
    Checks if the land use change for a given module remains the same.

    Args:
        module (LandModule): The land module to check.

    Returns:
        bool: True if the land use change remains the same, False otherwise.
    """
    log.debug("Is LUC remaining the same")
    luc: LandUseChange = getattr(module, "land_use_change", None)
    return not luc or (luc and luc.module_type_start.class_name == module.__class__.__name__ and luc.module_type_w.class_name == module.__class__.__name__)


def is_business_as_usual(module: LandModule) -> bool:
    """
    Checks if the given module represents a business-as-usual scenario.

    Args:
        module (LandModule): The land module to check.

    Returns:
        bool: True if the module represents a business-as-usual scenario, False otherwise.
    """
    log.debug("Is business as usual")
    luc: LandUseChange = getattr(module, "land_use_change", None)
    return not luc or (luc and luc.module_type_start.class_name == module.__class__.__name__ and luc.module_type_wo.class_name == module.__class__.__name__)


def is_without(module: LandModule) -> bool:
    """
    Checks if the given module is without a land use change or if the module type without land use change matches the module's class name.

    Args:
        module (LandModule): The module to check.

    Returns:
        bool: True if the module is associated with the land use change or if the provided module types the LandUseChange "WITHOUT" scenario. False otherwise.
    """
    log.debug("Is without")
    luc: LandUseChange = getattr(module, "land_use_change", None)
    return not luc or (luc.module_type_wo.class_name == module.__class__.__name__)


def is_with(module: LandModule) -> bool:
    """
    Checks if the given module is associated with a specific land use change.

    Args:
        module (LandModule): The module to check.

    Returns:
        bool: True if the module is associated with the land use change or if the provided module types the LandUseChange "WITH" scenario. False otherwise.
    """
    log.debug("Is with")
    luc: LandUseChange = getattr(module, "land_use_change", None)
    return not luc or (luc.module_type_w.class_name == module.__class__.__name__)


def get_fi_data(module: LandModule, climate: Climate, moisture: Moisture, scenario: utils.ScenarioTypes):
    """
    Retrieve the FI data based on the given parameters.

    Args:
        module (LandModule): The land module.
        climate (Climate): The climate.
        moisture (Moisture): The moisture.
        scenario (utils.ScenarioTypes): The scenario type.

    Returns:
        FIData or SimpleNamespace: The FI data object if found,
        or a SimpleNamespace object with a value of 1 if no match is found.
    """
    filters = {
        "climate": climate,
        "moisture": moisture,
        "organic_input_type": getattr(module, f"organic_input_type_{scenario.value}", None),
        "grassland_management_type": getattr(module, f"grassland_management_type_{scenario.value}", None),
    }

    try:
        return ipcc.FIData.objects.get(**filters)
    except ipcc.FIData.DoesNotExist:
        log.debug(f"FIData for {[f'{v} {utils.snake_case_to_readable(k)}' for k, v in filters.items()]} does not exist")
        pass

    return SimpleNamespace(value=1)


def get_fmg_data(module: LandModule, climate: Climate, moisture: Moisture, scenario: utils.ScenarioTypes):
    """
    Retrieve FMG data based on the provided parameters.

    Args:
        module (LandModule): The land module.
        climate (Climate): The climate.
        moisture (Moisture): The moisture.
        scenario (utils.ScenarioTypes): The scenario type.

    Returns:
        FMGData: The FMG data object matching the provided parameters,
        or a SimpleNamespace object with a value of 1 if no match is found.
    """

    filters = {
        "climate": climate,
        "moisture": moisture,
        "grassland_management_type": getattr(module, f"grassland_management_type_{scenario.value}", None),
        "tillage_management_type": getattr(module, f"tillage_management_type_{scenario.value}", None),
    }

    try:
        return ipcc.FMGData.objects.get(**filters)
    except ipcc.FMGData.DoesNotExist:
        log.debug(f"FMGData for {[f'{v} {utils.snake_case_to_readable(k)}' for k, v in filters.items()]} does not exist")
        pass

    return SimpleNamespace(value=1)


def get_flu_data(module: LandModule, climate: Climate, moisture: Moisture, scenario: utils.ScenarioTypes):
    """
    Retrieve the FluData object based on the given parameters.

    Args:
        module (LandModule): The LandModule object.
        climate (Climate): The Climate object.
        moisture (Moisture): The Moisture object.
        scenario (utils.ScenarioTypes): The scenario type.

    Returns:
        FluData: The FluData object matching the given parameters,
        or a SimpleNamespace object with a value of 1 if no match is found.
    """

    filters = {
        "climate": climate,
        "moisture": moisture,
        "grassland_management_type": getattr(module, f"grassland_management_type_{scenario.value}", None),
        "land_use_type": getattr(module, f"land_use_type_{scenario.value}", None),
    }

    try:
        return ipcc.FLUData.objects.get(**filters)
    except ipcc.FLUData.DoesNotExist:
        class_lut = LandUseType.objects.filter(name_en=module.module_type.name_en).first()
        if not class_lut:
            log.debug(f"LandUseType for {module.module_type.name_en} does not exist")
            return SimpleNamespace(value=1)
        filters["land_use_type"] = class_lut
        try:
            return ipcc.FLUData.objects.get(**filters)
        except ipcc.FLUData.DoesNotExist:
            log.debug(f"FLUData for {[f'{v} {utils.snake_case_to_readable(k)}' for k, v in filters.items()]} does not exist")
            return SimpleNamespace(value=1)


def get_luc_modules(luc: LandUseChange) -> tuple[LandModule]:
    """
    Retrieves the land use change modules associated with each scenario of a given LandUseChange object.

    Args:
        luc (LandUseChange): The LandUseChange object.

    Returns:
        tuple[LandModule]: A tuple containing the land use change modules for each scenario.

    Raises:
        Exception: If at least one module is missing.
    """
    modules = (
        getattr(luc.activity, luc.module_type_start.class_name.lower(), None).first(),
        getattr(luc.activity, luc.module_type_w.class_name.lower(), None).first(),
        getattr(luc.activity, luc.module_type_wo.class_name.lower(), None).first(),
    )

    if not all(modules):
        raise Exception("At least one module is missing")

    return modules


def get_grassland_soc(luc: LandUseChange) -> ipcc.GrasslandStockExchangeFactor | None:
    """
    Get the soil organic carbon (SOC) for grassland
    if there's a land use change and the start module is a grassland module.

    Args:
        luc (LandUseChange): The land use change object.

    Returns:
        grassland_soc (GrasslandStockExchangeFactor): The grassland SOC object.
    """
    # NOTE: This approach is wrong at the moment. Instead of having tabulated set values
    # for SOC we should have tabulated values for multipliers to the SOC. What
    # was done now is with multipliers, only just with one SOC reference value.
    grassland_soc = None

    if not luc or not luc.activity:
        return grassland_soc

    module_start: Grassland = getattr(luc.activity, luc.module_type_start.class_name.lower(), None).first()
    if luc.module_type_start.name_en == "Grassland" and module_start:
        if module_start.status.name_en != "READY":
            raise Exception("Cannot retrieve Grassland SOC as the starting Grassland module is not ready to perform the calculation")

        try:
            grassland_soc = ipcc.GrasslandSOC.objects.get(
                grassland_management_type=module_start.grassland_management_type_start,
            )
        except ipcc.GrasslandSOC.DoesNotExist:
            raise Exception(f"GrasslandStockExchangeFactor for {module_start.grassland_management_type_start.name} in {luc.activity.project.climate.name} climate does not exist")

    return grassland_soc


class Result:
    """
    Base class for all results.
    """

    def __init__(self, w: MathResult, wo: MathResult, balance: MathResult = None) -> None:
        self.total_w = w
        self.total_wo = wo
        self.balance = w - wo if balance is None else copy.deepcopy(balance)

    def __str__(self):
        return f"total_w: {self.total_w}, total_wo: {self.total_wo}, balance: {self.balance}"

    def add(self, result):
        if not isinstance(result, self.__class__):
            raise TypeError(f"Cannot add {type(result)} to {type(self)}. Must use a {type(self)} instance.")

        self.total_w += result.total_w
        self.total_wo += result.total_wo
        self.balance = self.total_w - self.total_wo

        return self

    def __add__(self, other):
        return self.add(other)

    def breakdown(self, by=BreakdownTypes.TOTAL):
        log.debug("START Result.breakdown")
        log.debug(f"Breakdown by: {by}")

        breakdown = (
            self.total_w.breakdown(by=by),
            self.total_wo.breakdown(by=by),
            self.balance.breakdown(by=by),
        )

        log.debug("END Result.breakdown")
        log.debug("")
        return breakdown


@dataclass
class DefaultData:
    """ """

    start: dict
    w: dict
    wo: dict


class CalculatorFactory:
    def get_calculator(self, input):
        """
        Finds the calculator class for a given module.

        Args:
            input: The input module for which the calculator class needs to be found.

        Returns:
            CalculatorClass: The calculator class corresponding to the input module.

        Raises:
            Exception: If no calculator class is found for the input module.
        """
        CalculatorClass = getattr(sys.modules[__name__], f"{input.__class__.__name__}Calculator", None)
        if CalculatorClass is None:
            raise Exception(f"No calculator found for {input.__class__.__name__}")
        return CalculatorClass

    def calculate_result(self, input, aggregate_by=BreakdownTypes.TOTAL):
        """
        Calculates the results for a given module.

        Args:
            input: The input data for the calculation.
            aggregate_by (optional): The breakdown type to aggregate the results by. Defaults to BreakdownTypes.TOTAL.

        Returns:
            Tuple of (total, by_activity, by_gas, by_activity_gas, inventory).

        Raises:
            Exception: If an error occurs during the calculation.
        """
        try:
            calculator: BaseCalculator = self.get_calculator(input)(input)
            self.calculator = calculator
            result: tuple[MathResult] = calculator.calculate()
            result_obj = Result(*result)

            return (
                result_obj.breakdown(by=BreakdownTypes.TOTAL),
                result_obj.breakdown(by=BreakdownTypes.ACTIVITY),
                result_obj.breakdown(by=BreakdownTypes.GAS),
                result_obj.breakdown(by=BreakdownTypes.ACTIVITY_GAS),
                calculator.inventory,
            )

        except Exception as e:
            raise Exception(f"Error in {input.__class__.__name__}: {e}")

    def get_defaults(self, input):
        """
        Gets the default values for a given module.

        Args:
            input: The input module for which to retrieve the default values.

        Returns:
            A dictionary containing the default values for the given module.

        Raises:
            Exception: If an error occurs while retrieving the default values.
        """
        try:
            calculator: BaseCalculator = self.get_calculator(input)(input)
            return calculator.defaults()

        except Exception as e:
            raise Exception(f"Error in {input.__class__.__name__}: {e}")


# Attribute names under which calculators keep their math modules, grouped by
# COMPONENT. Within a component the start / with / without variants are all built
# from the same start-year figures and therefore carry identical inventory rows,
# so BaseCalculator.inventory takes exactly one representative per component.
# Separate components contribute genuinely different rows (a value chain's own
# emissions versus the energy it consumes) and are summed.
#
# The list is explicit rather than a scan of __dict__ so that adding a new
# component to a calculator is a deliberate act: a silently missed component is
# exactly the defect this grouping was introduced to fix.
MATH_COMPONENT_GROUPS = (
    ("math_start", "math_start_w", "math_start_wo", "math_w", "math_wo"),
    ("energy_math_start_w", "energy_math_start_wo", "energy_math_w", "energy_math_wo"),
    ("electricity_math_w", "electricity_math_wo"),
    ("organic_soil_math_w", "organic_soil_math_wo"),
    ("peat_extraction_math_w", "peat_extraction_math_wo"),
)


class BaseCalculator(ABC):
    """
    Abstract base class for all calculators.
    """

    class Meta:
        model = None

    def __init__(self, input) -> None:
        super().__init__()

        self.Meta.model = input.__class__
        self.data: Module = input  # TODO: Remove

        self.inputs_start_w = None
        self.inputs_start_wo = None
        self.inputs_start = None
        self.inputs_w = None
        self.inputs_wo = None

        self.math_start_w = None
        self.math_start_wo = None
        self.math_start = None
        self.math_w = None
        self.math_wo = None

        self.results_start_w = None
        self.results_start_wo = None
        self.results_start = None
        self.results_w = None
        self.results_wo = None

        # Entry calculators tracked by container calculators for inventory
        # roll-up. See BaseCalculator.inventory.
        self._entry_calculators: list["BaseCalculator"] = []

        self.project: Project = getattr(self.data, "parent", self.data).activity.project
        self.activity: Activity = getattr(self.data, "parent", self.data).activity
        self.module: Module | Submodule = self.data
        self.area = getattr(self.module, "parent", getattr(self.module, "area", None))

        self.climate: Climate = self._get_validated_climate()
        self.moisture: Moisture = self._get_validated_moisture()
        self.soil_type: SoilType = self._get_validated_soil_type()

        self.country: Country = getattr(self.module, "country_t2", None) if hasattr(self.module, "country_t2") and self.module.country_t2 is not None else self.project.country
        self.region: Region = self.project.country.region
        self.change_rate: ChangeRate = self.activity.change_rate

    def _get_validated_climate(self) -> Climate:
        """Get climate from activity or project, raising error if missing."""
        climate = self.activity.climate_t2 or self.project.climate
        if climate is None:
            raise exceptions.ValidationError(f"Climate is required for calculations. Please set climate_t2 on activity '{self.activity.name}' or climate on project '{self.project.name}'.")
        return climate

    def _get_validated_moisture(self) -> Moisture:
        """Get moisture from activity or project, raising error if missing."""
        moisture = self.activity.moisture_t2 or self.project.moisture
        if moisture is None:
            raise exceptions.ValidationError(f"Moisture is required for calculations. Please set moisture_t2 on activity '{self.activity.name}' or moisture on project '{self.project.name}'.")
        return moisture

    def _get_validated_soil_type(self) -> SoilType:
        """Get soil_type from activity or project, raising error if missing."""
        soil_type = self.activity.soil_type_t2 or self.project.soil_type
        if soil_type is None:
            raise exceptions.ValidationError(f"Soil type is required for calculations. Please set soil_type_t2 on activity '{self.activity.name}' or soil_type on project '{self.project.name}'.")
        return soil_type

    @property
    def inventory(self) -> Inventory:
        """Baseline (start-year) GHG inventory contributed by this module.

        Two sources are combined:

        1. This calculator's own math modules, looked up through
           ``MATH_COMPONENT_GROUPS``. Within one component the start / with /
           without variants are all built from the same start-year figures and
           therefore carry identical inventory rows, so exactly one
           representative is taken. Across components (a value chain's own
           emissions versus the energy it consumes) the rows are distinct and
           are summed.
        2. The inventories of any entry calculators this calculator delegated
           to. Container calculators (Input, Energy, Irrigation, Storage,
           Processing, Packaging, Transport) own no math module at all, so
           without this roll-up their inventory is silently empty and the Excel
           Inventory sheet omits them entirely.

        Returns a freshly aggregated ``Inventory`` rather than a reference to a
        math module's own inventory, so callers cannot mutate calculator state.
        """
        inventory = Inventory()

        for group in MATH_COMPONENT_GROUPS:
            for attribute in group:
                math_module = getattr(self, attribute, None)
                if math_module is None:
                    continue
                component_inventory = getattr(math_module, "inventory", None)
                if component_inventory is None:
                    continue
                inventory = inventory + component_inventory
                break

        for entry_calculator in self.entry_calculators:
            inventory = inventory + entry_calculator.inventory

        return inventory

    @property
    def entry_calculators(self) -> list["BaseCalculator"]:
        """Sub-calculators whose inventories roll up into this one.

        Populated by container calculators through ``_track_entry_calculator``
        while they iterate their entries in ``calculate()``.
        """
        return self._entry_calculators

    def _track_entry_calculator(self, calculator_class, entry) -> "BaseCalculator":
        """Build an entry calculator and register it for inventory roll-up.

        Container calculators must call ``_reset_entry_calculators()`` at the
        top of ``calculate()``; ``calculate()`` can be invoked more than once on
        the same instance (for example via ``get_defaults(calculate=True)``) and
        without the reset the entries would accumulate and double count.
        """
        calculator = calculator_class(entry)
        self._entry_calculators.append(calculator)
        return calculator

    def _reset_entry_calculators(self) -> None:
        """Drop entry calculators tracked by a previous ``calculate()`` run."""
        self._entry_calculators = []

    @abstractmethod
    def calculate(self, input: Module, aggregate_by=BreakdownTypes.TOTAL) -> Result:
        """
        Calculate emissions for a single module.
        """

        if input.__class__ == LandUseChange:
            luc: LandUseChange = input
            modules = luc.get_modules()

            if not all(modules):
                raise Exception("At least one module is missing")

            ready_status = get_ready_status()
            if any(module.status != ready_status for module in modules):
                raise Exception("At least one module is not ready to perform the calculation")

    @abstractmethod
    def get_defaults(self, calculate=False) -> dict:
        """
        Get the default values for a given module.
        """
        self.data: Module

        if self.data.is_ready() and calculate:
            self.calculate()


class LandModuleCalculator(BaseCalculator):
    def __init__(self, module: LandModule) -> None:
        super().__init__(module)

        self.soc: ipcc.SoilOrganicCarbon = ipcc.SoilOrganicCarbon()
        self.som: ipcc.NitrousEmissionFactor = ipcc.NitrousEmissionFactor(value=0)

        self.fi_start: ipcc.FIData = ipcc.FIData(value=0)
        self.fmg_start: ipcc.FMGData = ipcc.FMGData(value=0)
        self.flu_start: ipcc.FLUData = ipcc.FLUData(value=0)
        self.fi_w: ipcc.FIData = ipcc.FIData(value=0)
        self.fmg_w: ipcc.FMGData = ipcc.FMGData(value=0)
        self.flu_w: ipcc.FLUData = ipcc.FLUData(value=0)
        self.fi_wo: ipcc.FIData = ipcc.FIData(value=0)
        self.fmg_wo: ipcc.FMGData = ipcc.FMGData(value=0)
        self.flu_wo: ipcc.FLUData = ipcc.FLUData(value=0)

        self.module: LandModule | SingleBiomassModule = module
        self.luc: LandUseChange = self.module.land_use_change
        self.activity: Activity = getattr(module, "parent", module).activity
        self.project: Project = self.activity.project
        self.area = self.luc.area if self.luc else getattr(module, "parent", module).area

        self.module_start: LandModule | SingleBiomassModule = self.module
        self.module_w: LandModule | SingleBiomassModule = self.module
        self.module_wo: LandModule | SingleBiomassModule = self.module

        self.calculate_soc_som_start_w = CALCULATE_SOC_SOM_START_W
        self.calculate_soc_som_start_wo = CALCULATE_SOC_SOM_START_WO
        self.calculate_soc_som_w = CALCULATE_SOC_SOM_W
        self.calculate_soc_som_wo = CALCULATE_SOC_SOM_WO
        self._apply_soc_som_rules()

        self.biomass_ef_start: ipcc.ForestTotalBiomass = ipcc.ForestTotalBiomass(value=0)

        self.biomass_ef_start_w: ipcc.TotalBiomassAfterDefo = ipcc.TotalBiomassAfterDefo(value=0)
        self.biomass_ef_start_wo: ipcc.TotalBiomassAfterDefo = ipcc.TotalBiomassAfterDefo(value=0)
        self.biomass_ef_w: ipcc.TotalBiomassAfterDefo = ipcc.TotalBiomassAfterDefo(value=0)
        self.biomass_ef_wo: ipcc.TotalBiomassAfterDefo = ipcc.TotalBiomassAfterDefo(value=0)

        self.calculate_biomass_start_w = False
        self.calculate_biomass_start_wo = False
        self.calculate_biomass_w = not (self.module.is_start() and self.module.is_with())
        self.calculate_biomass_wo = not (self.module.is_start() and self.module.is_without())

        self.soc_start: ipcc.SoilOrganicCarbon | ipcc.GrasslandSOC = ipcc.SoilOrganicCarbon(value=None)
        self.soc_w: ipcc.SoilOrganicCarbon | ipcc.GrasslandSOC = ipcc.SoilOrganicCarbon(value=None)
        self.soc_wo: ipcc.SoilOrganicCarbon | ipcc.GrasslandSOC = ipcc.SoilOrganicCarbon(value=None)

        if self.luc:
            self.module_start, self.module_w, self.module_wo = self.luc.get_modules()

    def _has_organic_soil_module(self) -> bool:
        try:
            return self.activity.module_types.filter(class_name__iexact="OrganicSoil").exists()
        except Exception:
            return False

    def _apply_soc_som_rules(self) -> None:
        self.calculate_soc_som_start_w = CALCULATE_SOC_SOM_START_W
        self.calculate_soc_som_start_wo = CALCULATE_SOC_SOM_START_WO
        self.calculate_soc_som_w = CALCULATE_SOC_SOM_W
        self.calculate_soc_som_wo = CALCULATE_SOC_SOM_WO

        if self._has_organic_soil_module():
            self.calculate_soc_som_start_w = False
            self.calculate_soc_som_start_wo = False
            self.calculate_soc_som_w = False
            self.calculate_soc_som_wo = False

    def calculate(self, module: Module, aggregate_by=BreakdownTypes.TOTAL) -> Result:
        return super().calculate(module, aggregate_by)

    def get_defaults(self, calculate=False) -> dict:
        self._apply_soc_som_rules()
        moisture_flt = {"moisture": self.moisture}

        self.soc = ipcc.SoilOrganicCarbon.objects.filter(climate=self.climate, moisture=self.moisture, soil_type=self.soil_type).first()
        if self.soc:
            self.soc_start = self.soc_w = self.soc_wo = self.soc

        self.soc_t2_start = getattr(self.module_start, "soc_t2_start") if getattr(self.module_start, "soc_t2_start") is not None else getattr(self.activity, "soc_t2") if getattr(self.activity, "soc_t2") is not None else getattr(self.project, "soc_ref_t2")
        self.soc_t2_w = getattr(self.module_w, "soc_t2_w") if getattr(self.module_w, "soc_t2_w") is not None else getattr(self.activity, "soc_t2") if getattr(self.activity, "soc_t2") is not None else getattr(self.project, "soc_ref_t2")
        self.soc_t2_wo = getattr(self.module_wo, "soc_t2_wo") if getattr(self.module_wo, "soc_t2_wo") is not None else getattr(self.activity, "soc_t2") if getattr(self.activity, "soc_t2") is not None else getattr(self.project, "soc_ref_t2")

        missing_scenarios = []
        if self.soc_start.value is None and self.soc_t2_start is None:
            missing_scenarios.append("Start")
        if self.soc_w.value is None and self.soc_t2_w is None:
            missing_scenarios.append("With")
        if self.soc_wo.value is None and self.soc_t2_wo is None:
            missing_scenarios.append("Without")

        if missing_scenarios:
            raise Exception(f"SOC for {self.climate.name} climate, {self.moisture.name} moisture, and {self.soil_type.name} soil type is missing. Please insert T2 values for the following scenarios: {', '.join(missing_scenarios)}")

        self.som = utils.get_or_raise(ipcc.NitrousEmissionFactor, moisture_flt, f"DefaultEmissionFactor for {self.climate.name} moisture does not exist")

        self.fi_start = get_fi_data(self.module_start, self.climate, self.moisture, utils.ScenarioTypes.START)
        self.fmg_start = get_fmg_data(self.module_start, self.climate, self.moisture, utils.ScenarioTypes.START)
        self.flu_start = get_flu_data(self.module_start, self.climate, self.moisture, utils.ScenarioTypes.START)
        self.fi_w = get_fi_data(self.module_w, self.climate, self.moisture, utils.ScenarioTypes.WITH)
        self.fmg_w = get_fmg_data(self.module_w, self.climate, self.moisture, utils.ScenarioTypes.WITH)
        self.flu_w = get_flu_data(self.module_w, self.climate, self.moisture, utils.ScenarioTypes.WITH)
        self.fi_wo = get_fi_data(self.module_wo, self.climate, self.moisture, utils.ScenarioTypes.WITHOUT)
        self.fmg_wo = get_fmg_data(self.module_wo, self.climate, self.moisture, utils.ScenarioTypes.WITHOUT)
        self.flu_wo = get_flu_data(self.module_wo, self.climate, self.moisture, utils.ScenarioTypes.WITHOUT)

        if isinstance(self.module, BiomassModule) and not isinstance(self.module, Settlement) and not isinstance(self.module, ForestManagement):  # TODO: Incorporate SettlementEF with relevant IPCC tables
            if self.module.is_start() and self.module.is_with():
                self.biomass_ef_start_w = self.module_start.get_biomass_ef(utils.ScenarioTypes.START)
            if self.module.is_start() and self.module.is_without():
                self.biomass_ef_start_wo = self.module_start.get_biomass_ef(utils.ScenarioTypes.START)
            if self.module.is_with():
                self.biomass_ef_w = self.module_w.get_biomass_ef(utils.ScenarioTypes.WITH)
            if self.module.is_without():
                self.biomass_ef_wo = self.module_wo.get_biomass_ef(utils.ScenarioTypes.WITHOUT)


class LandUseChangeCalculator(BaseCalculator):
    """
    Calculator for land use change modules.
    """

    def get_defaults(self, calculate=False) -> dict:
        return super().get_defaults(calculate)

    def luc_based_calculation(self, module_start: LandModule | SingleBiomassModule, module_end: LandModule | SingleBiomassModule, aggregate_by=BreakdownTypes.TOTAL) -> Result:
        if isinstance(module_start, ForestManagement):
            self.luc_calculator = DeforestationCalculator(module_start)
        else:
            self.luc_calculator = OtherLandUseCalculator(module_end)
        return self.luc_calculator.calculate()

    def calculate(self, aggregate_by=BreakdownTypes.TOTAL) -> Result:
        """
        Calculate emissions for a single LandUseChange module.
        """

        luc: LandUseChange = self.data

        module_start, module_w, module_wo = luc.get_modules()

        if not module_start or not module_w or not module_wo:
            missing_modules = ["Start" if not module_start else "With" if not module_w else "Without" for module in [module_start, module_w, module_wo] if not module].join(", ")
            raise Exception(f"LandUseChange module must have a start with and without module. Missing {missing_modules} module(s).")

        # BUG: Some modules don't have land_use_change set. Likely an issue in ActivityBuilderSerializer
        # WORKAROUND: Sanitizes any bugged missing land_use_change, making sure all modules are properly set
        if not module_start.land_use_change:
            module_start.land_use_change = luc
            module_start.save()
        if not module_w.land_use_change:
            module_w.land_use_change = luc
            module_w.save()
        if not module_wo.land_use_change:
            module_wo.land_use_change = luc
            module_wo.save()

        self.results_w, self.results_wo = self.luc_based_calculation(module_start, module_w, aggregate_by=aggregate_by)

        return (self.results_w, self.results_wo)

    def defaults(self) -> DefaultData:
        pass


class DeforestationCalculator(BaseCalculator):
    """
    TODO: Refactor with new logic
    Calculator for deforestation modules.
    """

    def get_defaults(self, calculate=False) -> dict:
        return super().get_defaults(calculate)

    def calculate(self) -> Result:
        """
        Calculate emissions for a single Deforestation module.
        """

        module: LandModule = self.data
        luc: LandUseChange = module.land_use_change
        project: Project = self.project
        change_rate = self.change_rate
        climate = self.climate
        moisture = self.moisture
        region = self.region
        soil_type = self.soil_type

        forest: ForestManagement = module.activity.forestmanagement.first()

        module_start, module_w, module_wo = luc.get_modules()
        module_start: LandModule
        module_w: LandModule
        module_wo: LandModule

        soc_t2_start: float | None = getattr(module_start, "soc_t2_start") if getattr(module_start, "soc_t2_start") is not None else getattr(self.activity, "soc_t2") if getattr(self.activity, "soc_t2") is not None else getattr(self.project, "soc_ref_t2")
        soc_t2_w: float | None = getattr(module_w, "soc_t2_w") if getattr(module_w, "soc_t2_w") is not None else getattr(self.activity, "soc_t2") if getattr(self.activity, "soc_t2") is not None else getattr(self.project, "soc_ref_t2")
        soc_t2_wo: float | None = getattr(module_wo, "soc_t2_wo") if getattr(module_wo, "soc_t2_wo") is not None else getattr(self.activity, "soc_t2") if getattr(self.activity, "soc_t2") is not None else getattr(self.project, "soc_ref_t2")

        # TODO: Maybe generalise this on a higher level
        if not forest:
            raise Exception("Forest module is missing")
        if module.status != get_ready_status():
            raise Exception("Forest module is not complete")

        dry_matter_w = luc.dry_matter_w if luc else None
        dry_matter_wo = luc.dry_matter_wo if luc else None

        # BUG: Aren't these handled in the parent class?
        try:
            soc_ref = reference_cache.get_soil_organic_carbon(climate.pk, moisture.pk, soil_type.pk)
        except ipcc.SoilOrganicCarbon.DoesNotExist:
            if project.soc_ref_t2 is None:
                raise Exception(f"SoilOrganicCarbon for {climate} climate, {moisture} moisture, and {soil_type} soil type does not exist. Please insert T2 values for the start module")
            else:
                soc_ref = ipcc.SoilOrganicCarbon(value=project.soc_ref_t2)
        som = reference_cache.get_nitrous_emission_factor(moisture.pk)

        total_biomass_w = SimpleNamespace(value=0)  # 15/11/2024: Set to zero to align with OLUC logic
        total_biomass_wo = SimpleNamespace(value=0)

        # TODO: Review with new forest management data
        agb_start = forest.get_agb_growth_ref(land_use_type=forest.land_use_type_start, from_year=21)
        if agb_start is None:
            agb_start = ipcc.ForestManagementAGB()

        if agb_start.agb_min is None or agb_start.agb_max is None:
            if forest.agb_t2_start is None:
                raise Exception(f"AGB for {forest.land_use_type_start} in {climate} climate, {region} region, and {forest.forest_type} does not exist. Please insert T2 values for the start module")

            agb_start.agb_min = forest.agb_t2_start
            agb_start.agb_max = forest.agb_t2_start

        mean = statistics.mean([agb_start.agb_min, agb_start.agb_max])

        bgb_start = reference_cache.get_root_to_shoot_above(climate.pk, forest.forest_type_id, region.pk, module.land_use_type_start_id, mean)
        if not bgb_start:
            raise Exception(f"ForestManagementRootToShoot for {module.land_use_type_start.name} in {climate.name} climate, {region.name} region, and {forest.forest_type.name} forest type does not exist")

        if module_w.module_type.class_name == "ForestManagement":
            litter_dw_w = SimpleNamespace(litter=0, dw=0)
            agb_w = SimpleNamespace(value=0)
            bgb_w = SimpleNamespace(value=0)
        else:
            try:
                litter_dw_w = reference_cache.get_litter_deadwood_carbon_stock(module.land_use_type_w_id, climate.pk, forest.forest_type_id)
            except ipcc.LitterDeadwoodCarbonStock.DoesNotExist:
                raise Exception(f"LitterDeadwoodCarbonStock for {module.land_use_type_w} in {climate} climate, {forest.forest_type} forest type does not exist")

            agb_w = forest.get_agb_growth_ref(land_use_type=forest.land_use_type_w, from_year=21)
            if agb_w is None:
                agb_w = ipcc.ForestManagementAGB()

            if agb_w.agb_min is None or agb_w.agb_max is None:
                if forest.agb_t2_w is None:
                    raise Exception(f"AGB for {forest.land_use_type_w} in {climate} climate, {region} region, and {forest.forest_type} does not exist")

                agb_w.agb_min = forest.agb_t2_w
                agb_w.agb_max = forest.agb_t2_w

            mean = statistics.mean([agb_w.agb_min, agb_w.agb_max])

            bgb_w = reference_cache.get_root_to_shoot_above(climate.pk, forest.forest_type_id, region.pk, module.land_use_type_start_id, mean)
            if not bgb_w:
                raise Exception(f"ForestManagementRootToShoot for {module.land_use_type_w} in {climate} climate, {region} region, and {forest.forest_type} forest type does not exist")

        if module_wo.module_type.class_name == "ForestManagement":
            litter_dw_wo = SimpleNamespace(litter=0, dw=0)
            agb_wo = SimpleNamespace(value=0)
            bgb_wo = SimpleNamespace(value=0)
        else:
            try:
                litter_dw_wo = reference_cache.get_litter_deadwood_carbon_stock(module.land_use_type_wo_id, climate.pk, forest.forest_type_id)
            except ipcc.LitterDeadwoodCarbonStock.DoesNotExist:
                raise Exception(f"LitterDeadwoodCarbonStock for {module.land_use_type_wo.name} in {climate.name} climate, {forest.forest_type.name} forest type does not exist")

            agb_wo = forest.get_agb_growth_ref(land_use_type=forest.land_use_type_wo, from_year=21)
            if agb_wo is None:
                agb_wo = ipcc.ForestManagementAGB()

            if agb_wo.agb_min is None or agb_wo.agb_max is None:
                if forest.agb_t2_wo is None:
                    raise Exception(f"AGB for {forest.land_use_type_wo} in {climate} climate, {region} region, and {forest.forest_type} does not exist")

                agb_wo.agb_min = forest.agb_t2_wo
                agb_wo.agb_max = forest.agb_t2_wo

            mean = statistics.mean([agb_wo.agb_min, agb_wo.agb_max])

            bgb_wo = reference_cache.get_root_to_shoot_above(climate.pk, forest.forest_type_id, region.pk, module.land_use_type_w_id, mean)
            if not bgb_wo:
                raise Exception(f"ForestManagementRootToShoot for {module.land_use_type_wo} in {climate} climate, {region} region, and {forest.forest_type} forest type does not exist")

        combustion_factor_w = reference_cache.get_forest_combustion_factor(module.land_use_type_w_id, climate.pk, forest.forest_type_id)
        combustion_factor_wo = reference_cache.get_forest_combustion_factor(module.land_use_type_wo_id, climate.pk, forest.forest_type_id)

        module_start = module_w = module_wo = module
        if luc:
            module_start, module_w, module_wo = luc.get_modules()

        flu_start = get_flu_data(module_start, climate, moisture, utils.ScenarioTypes.START)
        flu_w = get_flu_data(module_w, climate, moisture, utils.ScenarioTypes.WITH)
        flu_wo = get_flu_data(module_wo, climate, moisture, utils.ScenarioTypes.WITHOUT)

        fi_start = get_fi_data(module_start, climate, moisture, utils.ScenarioTypes.START)
        fi_w = get_fi_data(module_w, climate, moisture, utils.ScenarioTypes.WITH)
        fi_wo = get_fi_data(module_wo, climate, moisture, utils.ScenarioTypes.WITHOUT)

        fmg_start = get_fmg_data(module_start, climate, moisture, utils.ScenarioTypes.START)
        fmg_w = get_fmg_data(module_w, climate, moisture, utils.ScenarioTypes.WITH)
        fmg_wo = get_fmg_data(module_wo, climate, moisture, utils.ScenarioTypes.WITHOUT)

        soc_w = soc_ref
        soc_wo = soc_ref

        if luc.module_type_w.name_en == "Grassland":
            soc_w = ipcc.GrasslandStockExchangeFactor.objects.get(grassland_management_type=module_w.grassland_management_type_w, climate=project.climate)
            flu_w = SimpleNamespace(value=soc_w.flu)
            fi_w = SimpleNamespace(value=soc_w.fi)
            fmg_w = SimpleNamespace(value=soc_w.fmg)
            soc_w = SimpleNamespace(value=soc_w.flu * soc_w.fi * soc_w.fmg)

        if luc.module_type_wo.name_en == "Grassland":
            soc_wo = ipcc.GrasslandStockExchangeFactor.objects.get(
                grassland_management_type=module_wo.grassland_management_type_wo,
                climate=project.climate,
            )
            flu_wo = SimpleNamespace(value=soc_wo.flu)
            fi_wo = SimpleNamespace(value=soc_wo.fi)
            fmg_wo = SimpleNamespace(value=soc_wo.fmg)
            soc_wo = SimpleNamespace(value=soc_wo.flu * soc_wo.fi * soc_wo.fmg)

        math_w = None
        math_wo = None

        if not module.is_luc_remaining_same():
            self.inputs_w = {
                "ha_start": 0,
                "ha_end": luc.area,
                "implementation_time": self.activity.implementation_years,
                "capitalization_time": self.activity.capitalization_years,
                "rate_type": change_rate.name,
                "biomass_final_1_year_t_per_ha_default": total_biomass_w.value,
                "biomass_final_1_year_t_per_ha_tier_2": None,  # 15/11/2024: said by Lorenzo to always be None because final biomass in defo/OLUC (=0) cannot be overridden
                "nitrous_constant": project.gwp.n2o,
                "methane_constant": project.gwp.ch4,
                "fire_bool": luc.is_fire_used_w,
                "n2o_vegetation": combustion_factor_w.n2o,
                "ch4_vegetation": combustion_factor_w.ch4,
                "cf_vegetation": combustion_factor_w.value,
                "moisture_emission_factor": som.value,
                "litter": litter_dw_w.litter,
                "litter_tier_2": forest.litter_t2_w,
                "dw": litter_dw_w.dw,
                "dw_tier_2": forest.deadwood_t2_w,
                "hwp_before_t_dm_per_ha": dry_matter_w,
                "mangrove_factor": utils.NON_MANGROVE_FACTOR,
                "bgb_t_c_per_ha_tier_2": forest.bgb_t2_start,  # 15/11/2024: said by Lorenzo to be taken from the start module
                "agb_t_c_per_ha_tier_2": forest.agb_t2_start,  # 15/11/2024: said by Lorenzo to be taken from the start module
                "agb_t_c_per_ha_default": statistics.mean([agb_w.agb_min, agb_w.agb_max]),
                "bgb_t_c_per_ha_default_input_parameter": bgb_w.value,
                "c_n_ratio": utils.CN_RATIO_GRASSLAND,
                "soc_after_defo_tier_2": module_w.soc_t2_w,
                "soc_reference_default": soc_ref.value,
                "soc_reference_tier_2": project.soc_ref_t2,
                "fmg_start_tier_2": module.fmg_t2_start,
                "fmg_end_tier_2": module.fmg_t2_w,
                "fi_start_tier_2": module.fi_t2_start,
                "fi_end_tier_2": module.fi_t2_w,
                "flu_start_tier_2": module.flu_t2_start,
                "flu_end_tier_2": module.flu_t2_w,
                "soc_start_tier_2": soc_t2_start,
                "soc_end_tier_2": soc_t2_w,
                "fmg_start_default": fmg_start.value,
                "fmg_end_default": fmg_w.value,
                "fi_start_default": fi_start.value,
                "fi_end_default": fi_w.value,
                "flu_start_default": flu_start.value,
                "flu_end_default": flu_w.value,
                "soc_start_default": soc_ref.value,
                "soc_end_default": soc_w.value,
                "calculate_soc_som": CALCULATE_SOC_SOM_W,
                "delay": self.activity.delay,
                "end_module_has_growth": module_w.is_perennial() or module_w.is_forest(),
            }

            math_w = MathDeforestation(**self.inputs_w)
            math_w.calculate_emissions()

        if not module.is_business_as_usual():
            self.inputs_wo = {
                "ha_start": 0,
                "ha_end": luc.area,
                "implementation_time": self.activity.implementation_years,
                "capitalization_time": self.activity.capitalization_years,
                "rate_type": change_rate.name,
                "biomass_final_1_year_t_per_ha_default": total_biomass_wo.value,
                "biomass_final_1_year_t_per_ha_tier_2": None,  # 15/11/2024: said by Lorenzo to always be None because final biomass in defo/OLUC (=0) cannot be overridden
                "nitrous_constant": project.gwp.n2o,
                "methane_constant": project.gwp.ch4,
                "fire_bool": luc.is_fire_used_wo,
                "n2o_vegetation": combustion_factor_wo.n2o,
                "ch4_vegetation": combustion_factor_wo.ch4,
                "cf_vegetation": combustion_factor_wo.value,
                "moisture_emission_factor": som.value,
                "litter": litter_dw_wo.litter,
                "litter_tier_2": forest.litter_t2_wo,
                "dw": litter_dw_wo.dw,
                "dw_tier_2": forest.deadwood_t2_wo,
                "hwp_before_t_dm_per_ha": dry_matter_wo,
                "mangrove_factor": utils.NON_MANGROVE_FACTOR,
                "bgb_t_c_per_ha_tier_2": forest.bgb_t2_start,  # 15/11/2024: said by Lorenzo to be taken from the start module
                "agb_t_c_per_ha_tier_2": forest.agb_t2_start,  # 15/11/2024: said by Lorenzo to be taken from the start module
                "agb_t_c_per_ha_default": statistics.mean([agb_wo.agb_min, agb_wo.agb_max]),
                "bgb_t_c_per_ha_default_input_parameter": bgb_wo.value,
                "c_n_ratio": utils.CN_RATIO_GRASSLAND,
                "soc_after_defo_tier_2": module_wo.soc_t2_wo,
                "soc_reference_default": soc_ref.value,
                "soc_reference_tier_2": project.soc_ref_t2,
                "fmg_start_tier_2": module.fmg_t2_start,
                "fmg_end_tier_2": module.fmg_t2_wo,
                "fi_start_tier_2": module.fi_t2_start,
                "fi_end_tier_2": module.fi_t2_wo,
                "flu_start_tier_2": module.flu_t2_start,
                "flu_end_tier_2": module.flu_t2_wo,
                "soc_start_tier_2": soc_t2_start,
                "soc_end_tier_2": soc_t2_wo,
                "fmg_start_default": fmg_start.value,
                "fmg_end_default": fmg_wo.value,
                "fi_start_default": fi_start.value,
                "fi_end_default": fi_wo.value,
                "flu_start_default": flu_start.value,
                "flu_end_default": flu_wo.value,
                "soc_start_default": soc_ref.value,
                "soc_end_default": soc_wo.value,
                "calculate_soc_som": CALCULATE_SOC_SOM_WO,
                "delay": self.activity.delay,
                "end_module_has_growth": module_wo.is_perennial() or module_wo.is_forest(),
            }

            math_wo = MathDeforestation(**self.inputs_wo)
            math_wo.calculate_emissions()

        # Read by the harvested wood products module; not math_w / math_wo, which would add to this calculator's inventory.
        self.hwp_math = {"w": math_w, "wo": math_wo}

        res_w = math_w.result if math_w else MathResult(self.activity.implementation_years, self.activity.capitalization_years, self.activity.delay)
        res_wo = math_wo.result if math_wo else MathResult(self.activity.implementation_years, self.activity.capitalization_years, self.activity.delay)

        return (res_w, res_wo)


class OtherLandUseCalculator(BaseCalculator):
    """
    Calculator for other land use modules.
    """

    def calculate(self) -> list[Result]:
        """
        Calculate emissions for a single OtherLandUse module.
        """

        module: BiomassModule | LandModule = self.data
        luc: LandUseChange = module.land_use_change
        project: Project = self.data.activity.project
        climate = self.climate
        moisture = self.moisture
        continent = self.region
        soil_type = self.soil_type

        # BUG: Isn't this handled in the parent class?
        try:
            soc = reference_cache.get_soil_organic_carbon(climate.pk, moisture.pk, soil_type.pk)
        except ipcc.SoilOrganicCarbon.DoesNotExist:
            if project.soc_ref_t2 is None:
                raise Exception(f"SoilOrganicCarbon for {climate} climate, {moisture} moisture, and {soil_type} soil type does not exist. Please insert T2 values for the start module")
            else:
                soc = ipcc.SoilOrganicCarbon(value=project.soc_ref_t2)

        cm = {
            "climate": climate,
            "moisture": moisture,
        }

        cmc = {
            "climate": climate,
            "moisture": moisture,
            "continent": continent,
        }

        module_start, module_w, module_wo = luc.get_modules()
        module_start: SingleBiomassModule | AboveBelowGroundBiomassModule
        module_w: SingleBiomassModule | AboveBelowGroundBiomassModule
        module_wo: SingleBiomassModule | AboveBelowGroundBiomassModule

        soc_t2_start: float | None = getattr(module_start, "soc_t2_start") if getattr(module_start, "soc_t2_start") is not None else getattr(self.activity, "soc_t2") if getattr(self.activity, "soc_t2") is not None else getattr(self.project, "soc_ref_t2")
        soc_t2_w: float | None = getattr(module_w, "soc_t2_w") if getattr(module_w, "soc_t2_w") is not None else getattr(self.activity, "soc_t2") if getattr(self.activity, "soc_t2") is not None else getattr(self.project, "soc_ref_t2")
        soc_t2_wo: float | None = getattr(module_wo, "soc_t2_wo") if getattr(module_wo, "soc_t2_wo") is not None else getattr(self.activity, "soc_t2") if getattr(self.activity, "soc_t2") is not None else getattr(self.project, "soc_ref_t2")

        ready_status = get_ready_status()
        ready = all(module.status == ready_status for module in [module_start, module_w, module_wo])
        if not ready:
            raise Exception("All modules associated with the land use change must be ready to perform the calculation")

        soc_start = None
        if luc.module_type_start.name_en == "Grassland":
            # Grassland SOCs
            soc_start = ipcc.GrasslandStockExchangeFactor.objects.get(
                grassland_management_type=module_start.grassland_management_type_start,
                climate=project.climate,
            )

        try:
            luc_start = module_start.land_use_type_start if module_start.land_use_type_start else LandUseType.objects.get(name_en=luc.module_type_start.name_en)
        except LandUseType.DoesNotExist:
            raise Exception(f"LandUseType for {luc.module_type_start.name} does not exist")

        try:
            luc_w = module_w.land_use_type_w if module_w.land_use_type_w else LandUseType.objects.get(name_en=luc.module_type_w.name_en)
        except LandUseType.DoesNotExist:
            raise Exception(f"LandUseType for {luc.module_type_w.name} does not exist")

        try:
            luc_wo = module_wo.land_use_type_wo if module_wo.land_use_type_wo else LandUseType.objects.get(name_en=luc.module_type_wo.name_en)
        except LandUseType.DoesNotExist:
            raise Exception(f"LandUseType for {luc.module_type_wo.name} does not exist")

        try:
            if luc.module_type_start.name_en == "Perennial Cropland":
                if module_start.is_system_in_maturity:
                    biomass_initial = ipcc.PerennialMaxAGB.objects.get_or_default(climate=self.climate, land_use_type=luc_start)
                else:
                    biomass_initial = ipcc.ForestTotalBiomass.objects.get_or_default(**cmc, land_use_type=luc_start)
            else:
                biomass_initial = ipcc.ForestTotalBiomass.objects.get_or_default(**cmc, land_use_type=luc_start)

        except ipcc.ForestTotalBiomass.DoesNotExist:
            raise Exception(f"ForestTotalBiomass for {luc_start.name} in {climate.name} climate, {moisture.name} moisture, and {continent.name} continent does not exist")

        try:
            # 15/11/2024: Always zero
            biomass_final_w = SimpleNamespace(value=0)
        except ipcc.TotalBiomassAfterDefo.DoesNotExist:
            raise Exception(f"TotalBiomassAfterDefo for {luc_w.name} in {climate.name} climate, {moisture.name} moisture, and {continent.name} continent does not exist")

        try:
            # 15/11/2024: Always zero
            biomass_final_wo = SimpleNamespace(value=0)
        except ipcc.TotalBiomassAfterDefo.DoesNotExist:
            raise Exception(f"TotalBiomassAfterDefo for {luc_wo.name} in {climate.name} climate, {moisture.name} moisture, and {continent.name} continent does not exist")

        try:
            fmg_start = get_fmg_data(module_start, climate, moisture, utils.ScenarioTypes.START)
        except ipcc.FMGData.DoesNotExist:
            raise Exception(f"FMGData for {module_start.tillage_management_type_start.name} in {climate.name} climate, {moisture.name} moisture does not exist")

        try:
            fmg_final_w = get_fmg_data(module_w, climate, moisture, utils.ScenarioTypes.WITH)
        except ipcc.FMGData.DoesNotExist:
            raise Exception(f"FMGData for {module_w.tillage_management_type_w.name} in {climate.name} climate, {moisture.name} moisture does not exist")

        try:
            fmg_final_wo = get_fmg_data(module_wo, climate, moisture, utils.ScenarioTypes.WITHOUT)
        except ipcc.FMGData.DoesNotExist:
            raise Exception(f"FMGData for {module_wo.tillage_management_type_wo.name} in {climate.name} climate, {moisture.name} moisture does not exist")

        try:
            flu_start = get_flu_data(module_start, climate, moisture, utils.ScenarioTypes.START)
        except ipcc.FLUData.DoesNotExist:
            raise Exception(f"FLUData for {module_start.land_use_type_start.name} in {climate.name} climate, {moisture.name} moisture does not exist")

        try:
            flu_final_w = get_flu_data(module_w, climate, moisture, utils.ScenarioTypes.WITH)
        except ipcc.FLUData.DoesNotExist:
            raise Exception(f"FLUData for {module_w.land_use_type_w.name} in {climate.name} climate, {moisture.name} moisture does not exist")

        try:
            flu_final_wo = get_flu_data(module_wo, climate, moisture, utils.ScenarioTypes.WITHOUT)
        except ipcc.FLUData.DoesNotExist:
            raise Exception(f"FLUData for {module_wo.land_use_type_wo.name} in {climate.name} climate, {moisture.name} moisture does not exist")

        try:
            fi_start = get_fi_data(module_start, climate, moisture, utils.ScenarioTypes.START)
        except ipcc.FIData.DoesNotExist:
            raise Exception(f"FIData for {module_start.organic_input_type_start.name} in {climate.name} climate, {moisture.name} moisture does not exist")

        try:
            fi_final_w = get_fi_data(module_w, climate, moisture, utils.ScenarioTypes.WITH)
        except ipcc.FIData.DoesNotExist:
            raise Exception(f"FIData for {module_w.organic_input_type_w.name} in {climate.name} climate, {moisture.name} moisture does not exist")

        try:
            fi_final_wo = get_fi_data(module_wo, climate, moisture, utils.ScenarioTypes.WITHOUT)
        except ipcc.FIData.DoesNotExist:
            raise Exception(f"FIData for {module_wo.organic_input_type_wo.name} in {climate.name} climate, {moisture.name} moisture does not exist")

        c_n_ratio = utils.CN_RATIO_GRASSLAND if luc.module_type_start.class_name in ["Grassland", "ForestManagement"] else utils.CN_RATIO_CROP

        try:
            som = reference_cache.get_nitrous_emission_factor(moisture.pk)
        except ipcc.NitrousEmissionFactor.DoesNotExist:
            raise Exception(f"LandUseNitrousEmissionFactor for {moisture.name} moisture does not exist")

        try:
            combustion_factor_w = ipcc.AfforestationCombustionFactor.objects.get_or_default(land_use_type=luc_w)
        except ipcc.AfforestationCombustionFactor.DoesNotExist:
            raise Exception(f"AfforestationCombustionFactor for {luc_w.name} does not exist")

        try:
            combustion_factor_wo = ipcc.AfforestationCombustionFactor.objects.get_or_default(land_use_type=luc_wo)
        except ipcc.AfforestationCombustionFactor.DoesNotExist:
            raise Exception(f"AfforestationCombustionFactor for {luc_wo.name} does not exist")

        if not module_w.is_luc_remaining_same():
            inputs_w = {
                "end_module_has_growth": module_w.is_perennial() or module_w.is_forest(),
                "initial_lu_biomass": biomass_initial.value,
                "initial_lu_biomass_tier_2": module_start.biomass_t2_start if not module_start.is_perennial() else module_start.agb_max_t2_start,
                "final_lu_biomass": biomass_final_w.value,
                "final_lu_biomass_tier_2": None,  # 15/11/2024: said by Lorenzo to always be None because final biomass in defo/OLUC (=0) cannot be overridden
                "c_n_ratio": c_n_ratio,
                "moisture_emission_factor": som.value,
                "combustion_factor": combustion_factor_w.value,
                "emission_factor_nitrous": combustion_factor_w.n2o,
                "emission_factor_methane": combustion_factor_w.ch4,
                "nitrous_constant": module.activity.project.gwp.n2o,
                "methane_constant": module.activity.project.gwp.ch4,
                "fire_bool": luc.is_fire_used_w,
                "soc_start_default": soc.value,
                "soc_end_default": soc.value,
                "soc_start_tier_2": soc_t2_start,
                "soc_end_tier_2": soc_t2_w,
                "fmg_start_default": soc_start.fmg if soc_start else fmg_start.value,
                "fmg_end_default": fmg_final_w.value,
                "fmg_start_tier_2": module_start.fmg_t2_start,  # TODO: Start module has 3 fmg (also fi and flu) values. What to choose?
                "fmg_end_tier_2": module_w.fmg_t2_w,
                "flu_start_default": soc_start.flu if soc_start else flu_start.value,
                "flu_end_default": flu_final_w.value,
                "flu_start_tier_2": module_start.flu_t2_start,
                "flu_end_tier_2": module_w.flu_t2_w,
                "fi_start_default": soc_start.fi if soc_start else fi_start.value,
                "fi_end_default": fi_final_w.value,
                "fi_start_tier_2": module_start.fi_t2_start,
                "fi_end_tier_2": module_w.fi_t2_w,
                "calculate_soc_som": CALCULATE_SOC_SOM_W,
                "area": luc.area,
                "implementation_time": self.activity.implementation_years,
                "capitalization_time": self.activity.capitalization_years,
                "rate_type": self.change_rate.name,
                "dry_matter_end": luc.dry_matter_w if luc.harvests_wood_before_conversion() else 0,
                "delay": self.activity.delay,
            }

            self.results_w = MathOtherLandUseChanges(**inputs_w)
            self.results_w.calculate_emissions()

        if not module_wo.is_business_as_usual():
            inputs_wo = {
                "end_module_has_growth": module_wo.is_perennial() or module_wo.is_forest(),
                "initial_lu_biomass": biomass_initial.value,
                "initial_lu_biomass_tier_2": module_start.biomass_t2_start if not module_start.is_perennial() else module_start.agb_max_t2_start,
                "final_lu_biomass": biomass_final_wo.value,
                "final_lu_biomass_tier_2": None,  # 15/11/2024: said by Lorenzo to always be None because final biomass in defo/OLUC (=0) cannot be overridden
                "c_n_ratio": c_n_ratio,
                "moisture_emission_factor": som.value,
                "combustion_factor": combustion_factor_wo.value,
                "emission_factor_nitrous": combustion_factor_wo.n2o,
                "emission_factor_methane": combustion_factor_wo.ch4,
                "nitrous_constant": module.activity.project.gwp.n2o,
                "methane_constant": module.activity.project.gwp.ch4,
                "fire_bool": luc.is_fire_used_wo,
                "soc_start_default": soc.value,
                "soc_end_default": soc.value,
                "soc_start_tier_2": soc_t2_start,
                "soc_end_tier_2": soc_t2_wo,
                "fmg_start_default": fmg_start.value,
                "fmg_end_default": fmg_final_wo.value,
                "fmg_start_tier_2": module_start.fmg_t2_start,
                "fmg_end_tier_2": module_wo.fmg_t2_wo,
                "flu_start_default": flu_start.value,
                "flu_end_default": flu_final_wo.value,
                "flu_start_tier_2": module_start.flu_t2_start,
                "flu_end_tier_2": module_wo.flu_t2_wo,
                "fi_start_default": fi_start.value,
                "fi_end_default": fi_final_wo.value,
                "fi_start_tier_2": module_start.fi_t2_start,
                "fi_end_tier_2": module_wo.fi_t2_wo,
                "calculate_soc_som": CALCULATE_SOC_SOM_WO,
                "area": luc.area,
                "implementation_time": self.activity.implementation_years,
                "capitalization_time": self.activity.capitalization_years,
                "rate_type": self.change_rate.name,
                "dry_matter_end": luc.dry_matter_wo if luc.harvests_wood_before_conversion() else 0,
                "delay": self.activity.delay,
            }

            self.results_wo = MathOtherLandUseChanges(**inputs_wo)
            self.results_wo.calculate_emissions()

        self.hwp_math = {"w": self.results_w, "wo": self.results_wo}

        res_w = self.results_w.result if self.results_w else MathResult(self.activity.implementation_years, self.activity.capitalization_years, self.activity.delay)
        res_wo = self.results_wo.result if self.results_wo else MathResult(self.activity.implementation_years, self.activity.capitalization_years, self.activity.delay)

        if PLOT_GRAPHS:
            res_w.plot_emissions_and_aggregate_by_activity("oluc_w")
            res_wo.plot_emissions_and_aggregate_by_activity("oluc_wo")

        return (res_w, res_wo)

    def get_defaults(self, calculate=False) -> dict:
        return super().get_defaults(calculate)


def _fetch_faostat_yield(
    country_name: str,
    item_name: str,
    start_year: int,
    region,
    land_use_type,
) -> SimpleNamespace:
    """
    Fetch yield from FAOSTAT for the given country/item, trying start_year first,
    then stepping back year by year until data is found or we exhaust 20 years.
    Falls back to Django's CropYieldStat model on any FAOSTAT failure.
    Returns a SimpleNamespace with an `average` attribute (float) to stay compatible
    with downstream .average usage.
    Raises FAOSTATNoDataError if neither FAOSTAT nor the local DB has data.
    """
    from api.faostat_service import get_yield
    from api.faostat_exceptions import FAOSTATError, FAOSTATNoDataError

    try:
        for year in range(start_year, start_year - 20, -1):
            try:
                record = get_yield(area=country_name, item=item_name, year=year)
                # FAOSTAT Yield is in kg/ha; the math model expects t/ha (multiplies by 1000 internally).
                return SimpleNamespace(average=record.value / 1_000)
            except FAOSTATNoDataError:
                continue
        raise FAOSTATNoDataError(
            f"No FAOSTAT yield data found for '{item_name}' in '{country_name}' "
            f"for year {start_year} or any of the preceding 19 years."
        )
    except FAOSTATError:
        log.warning(
            "FAOSTAT yield unavailable for '%s' in '%s'; falling back to CropYieldStat.",
            item_name,
            country_name,
        )
        try:
            result = ipcc.CropYieldStat.objects.get_or_region_average(
                continent=region, land_use_type=land_use_type
            )
            return SimpleNamespace(average=result.average)
        except Exception:
            raise FAOSTATNoDataError(
                f"No yield data found for '{item_name}' in '{country_name}' "
                "in either FAOSTAT or the local CropYieldStat database."
            )


class AnnualCropCalculator(LandModuleCalculator):
    """
    Calculator for annual cropping modules.
    """

    def __init__(self, input) -> None:
        super().__init__(input)

        self.biomass_start: ipcc.ForestTotalBiomass = ipcc.ForestTotalBiomass()
        self.biomass_w: ipcc.TotalBiomassAfterDefo = ipcc.TotalBiomassAfterDefo()
        self.biomass_wo: ipcc.TotalBiomassAfterDefo = ipcc.TotalBiomassAfterDefo()
        self.crop_yield_start: SimpleNamespace = SimpleNamespace(average=0)
        self.crop_yield_w: SimpleNamespace = SimpleNamespace(average=0)
        self.crop_yield_wo: SimpleNamespace = SimpleNamespace(average=0)
        self.burning_emission_factor: ipcc.BurningEmissionFactor = ipcc.BurningEmissionFactor()
        self.minor_burning_emission_factor: ipcc.BurningEmissionFactor = ipcc.BurningEmissionFactor()
        self.fires_start: ipcc.FiresCombustionFactor = ipcc.FiresCombustionFactor()
        self.fires_w: ipcc.FiresCombustionFactor = ipcc.FiresCombustionFactor()
        self.fires_wo: ipcc.FiresCombustionFactor = ipcc.FiresCombustionFactor()
        self.n_estimation_factor_start: ipcc.CropNitrousEstimationDefaultFactor = ipcc.CropNitrousEstimationDefaultFactor()
        self.n_estimation_factor_w: ipcc.CropNitrousEstimationDefaultFactor = ipcc.CropNitrousEstimationDefaultFactor()
        self.n_estimation_factor_wo: ipcc.CropNitrousEstimationDefaultFactor = ipcc.CropNitrousEstimationDefaultFactor()
        self.minor_fires_start: ipcc.FiresCombustionFactor = ipcc.FiresCombustionFactor()
        self.minor_fires_w: ipcc.FiresCombustionFactor = ipcc.FiresCombustionFactor()
        self.minor_fires_wo: ipcc.FiresCombustionFactor = ipcc.FiresCombustionFactor()
        self.minor_n_estimation_factor_start: ipcc.CropNitrousEstimationDefaultFactor = ipcc.CropNitrousEstimationDefaultFactor()
        self.minor_n_estimation_factor_w: ipcc.CropNitrousEstimationDefaultFactor = ipcc.CropNitrousEstimationDefaultFactor()
        self.minor_n_estimation_factor_wo: ipcc.CropNitrousEstimationDefaultFactor = ipcc.CropNitrousEstimationDefaultFactor()
        self.minor_biomass_start: ipcc.ForestTotalBiomass = ipcc.ForestTotalBiomass()
        self.minor_biomass_w: ipcc.TotalBiomassAfterDefo = ipcc.TotalBiomassAfterDefo()
        self.minor_biomass_wo: ipcc.TotalBiomassAfterDefo = ipcc.TotalBiomassAfterDefo()
        self.minor_yield_default_start: SimpleNamespace = SimpleNamespace(average=None)
        self.minor_yield_default_w: SimpleNamespace = SimpleNamespace(average=None)
        self.minor_yield_default_wo: SimpleNamespace = SimpleNamespace(average=None)

        self.residue_availability_t2_start: SimpleNamespace = SimpleNamespace(value=0)
        self.residue_availability_t2_w: SimpleNamespace = SimpleNamespace(value=0)
        self.residue_availability_t2_wo: SimpleNamespace = SimpleNamespace(value=0)

        self.minor_residue_availability_t2_start: SimpleNamespace = SimpleNamespace(value=0)
        self.minor_residue_availability_t2_w: SimpleNamespace = SimpleNamespace(value=0)
        self.minor_residue_availability_t2_wo: SimpleNamespace = SimpleNamespace(value=0)

    def get_defaults(self, calculate=False) -> SimpleNamespace:
        from api.faostat_exceptions import FAOSTATNoDataError

        super().get_defaults(calculate)

        module: AnnualCropland = self.data

        lut_start = self.module_start.land_use_type_start
        lut_w = self.module_w.land_use_type_w
        lut_wo = self.module_wo.land_use_type_wo

        if module.is_ready() and calculate:
            self.calculate()

            self.residue_availability_t2_start = SimpleNamespace(value=getattr_or_default(self.math_start_w, "ag_residue_main_tier_2_default") or getattr_or_default(self.math_start_wo, "ag_residue_main_tier_2_default"))
            self.residue_availability_t2_w = SimpleNamespace(value=getattr_or_default(self.math_w, "ag_residue_main_tier_2_default") or getattr_or_default(self.math_wo, "ag_residue_main_tier_2_default"))
            self.residue_availability_t2_wo = SimpleNamespace(value=getattr_or_default(self.math_wo, "ag_residue_main_tier_2_default") or getattr_or_default(self.math_wo, "ag_residue_main_tier_2_default"))
            self.minor_residue_availability_t2_start = SimpleNamespace(value=getattr_or_default(self.math_start_w, "ag_residue_minor_tier_2_default") or getattr_or_default(self.math_start_wo, "ag_residue_minor_tier_2_default"))
            self.minor_residue_availability_t2_w = SimpleNamespace(value=getattr_or_default(self.math_w, "ag_residue_minor_tier_2_default") or getattr_or_default(self.math_wo, "ag_residue_minor_tier_2_default"))
            self.minor_residue_availability_t2_wo = SimpleNamespace(value=getattr_or_default(self.math_wo, "ag_residue_minor_tier_2_default") or getattr_or_default(self.math_wo, "ag_residue_minor_tier_2_default"))

        faostat_year = module.faostat_year_t2 if module.faostat_year_t2 is not None else self.project.start_year_of_activities

        climate = self.climate
        moisture = self.moisture

        cm = {"climate": climate, "moisture": moisture}
        lut_start_flt = {"land_use_type": self.module_start.land_use_type_start}
        lut_w_flt = {"land_use_type": self.module_w.land_use_type_w}
        lut_wo_flt = {"land_use_type": self.module_wo.land_use_type_wo}

        agricultural_residues_flt = {"category__name": "Agricultural residues"}
        long_term_cultivated_flt = {"land_use_type__name__icontains": "Long-Term Cultivated"}

        self.burning_emission_factor = utils.get_or_raise(ipcc.BurningEmissionFactor, agricultural_residues_flt, "BurningEmissionFactor for Agricultural residues does not exist")

        if module.minor_land_use_type_start or module.minor_land_use_type_w or module.minor_land_use_type_wo:
            self.minor_burning_emission_factor = utils.get_or_raise(ipcc.BurningEmissionFactor, agricultural_residues_flt, "BurningEmissionFactor for Agricultural residues for minor crop does not exist")

        if module.is_start():
            lut_start = module.land_use_type_start
            minor_lut_start = module.minor_land_use_type_start

            self.fires_start = utils.get_or_raise(ipcc.FiresCombustionFactor, lut_start_flt, f"FiresCombustionFactor for {lut_start} does not exist")
            self.n_estimation_factor_start = utils.get_or_raise(ipcc.CropNitrousEstimationDefaultFactor, lut_start_flt, f"CropNitrousEstimationDefaultFactor for {lut_start} does not exist", method="get_or_grains")

            try:
                self.crop_yield_start = _fetch_faostat_yield(
                    country_name=self.country.name,
                    item_name=lut_start.name,
                    start_year=faostat_year,
                    region=self.region,
                    land_use_type=lut_start,
                )
            except FAOSTATNoDataError:
                if module.crop_yield_t2_start is None:
                    raise Exception(f"No FAOSTAT yield data found for {lut_start} in {self.country.name}. Provide a manual yield (T2) for the start scenario.")

            if minor_lut_start is not None:
                try:
                    self.minor_fires_start = ipcc.FiresCombustionFactor.objects.get(land_use_type=minor_lut_start)
                except ipcc.FiresCombustionFactor.DoesNotExist:
                    raise Exception(f"FiresCombustionFactor for {minor_lut_start} does not exist")

                try:
                    self.minor_n_estimation_factor_start = ipcc.CropNitrousEstimationDefaultFactor.objects.get_or_grains(land_use_type=minor_lut_start)
                except ipcc.CropNitrousEstimationDefaultFactor.DoesNotExist:
                    raise Exception(f"CropNitrousEstimationDefaultFactor for {minor_lut_start} does not exist")

                try:
                    self.minor_yield_default_start = _fetch_faostat_yield(
                        country_name=self.country.name,
                        item_name=minor_lut_start.name,
                        start_year=faostat_year,
                        region=self.region,
                        land_use_type=minor_lut_start,
                    )
                except FAOSTATNoDataError:
                    if module.minor_yield_start is None:
                        raise Exception(f"No FAOSTAT yield data found for {minor_lut_start} in {self.country.name}. Provide a manual yield (T2) for the start scenario.")

            elif self.module.minor_yield_start is not None:
                raise Exception(f"Yield for minor season of {self.module.module_type} is specified but the minor crop is missing for the start scenario")

        if module.is_with():
            lut_w = module.land_use_type_w
            minor_lut_w = module.minor_land_use_type_w

            self.fires_w = utils.get_or_raise(ipcc.FiresCombustionFactor, lut_w_flt, f"FiresCombustionFactor for {lut_w.name} does not exist")
            self.n_estimation_factor_w = utils.get_or_raise(ipcc.CropNitrousEstimationDefaultFactor, lut_w_flt, f"CropNitrousEstimationDefaultFactor for {lut_w} does not exist", method="get_or_grains")

            try:
                self.crop_yield_w = _fetch_faostat_yield(
                    country_name=self.country.name,
                    item_name=lut_w.name,
                    start_year=faostat_year,
                    region=self.region,
                    land_use_type=lut_w,
                )
            except FAOSTATNoDataError:
                if module.crop_yield_t2_w is None:
                    raise Exception(f"No FAOSTAT yield data found for {lut_w} in {self.country.name}. Provide a manual yield (T2) for the w scenario.")

            if minor_lut_w is not None:
                try:
                    self.minor_fires_w = ipcc.FiresCombustionFactor.objects.get(land_use_type=minor_lut_w)
                except ipcc.FiresCombustionFactor.DoesNotExist:
                    raise Exception(f"FiresCombustionFactor for {minor_lut_w} does not exist")

                try:
                    self.minor_n_estimation_factor_w = ipcc.CropNitrousEstimationDefaultFactor.objects.get_or_grains(land_use_type=minor_lut_w)
                except ipcc.CropNitrousEstimationDefaultFactor.DoesNotExist:
                    raise Exception(f"CropNitrousEstimationDefaultFactor for {minor_lut_w} does not exist")

                try:
                    self.minor_yield_default_w = _fetch_faostat_yield(
                        country_name=self.country.name,
                        item_name=minor_lut_w.name,
                        start_year=faostat_year,
                        region=self.region,
                        land_use_type=minor_lut_w,
                    )
                except FAOSTATNoDataError:
                    if module.minor_yield_w is None:
                        raise Exception(f"No FAOSTAT yield data found for {minor_lut_w} in {self.country.name}. Provide a manual yield (T2) for the w scenario.")

            elif self.module.minor_yield_w is not None:
                raise Exception(f"Yield for minor season of {self.module.module_type.name} is specified but the minor crop is missing for the with scenario")

        if module.is_without():
            lut_wo = module.land_use_type_wo
            minor_lut_wo = module.minor_land_use_type_wo

            self.fires_wo = utils.get_or_raise(ipcc.FiresCombustionFactor, lut_wo_flt, f"FiresCombustionFactor for {lut_wo} does not exist")
            self.n_estimation_factor_wo = utils.get_or_raise(ipcc.CropNitrousEstimationDefaultFactor, lut_wo_flt, f"CropNitrousEstimationDefaultFactor for {lut_wo} does not exist", method="get_or_grains")

            try:
                self.crop_yield_wo = _fetch_faostat_yield(
                    country_name=self.country.name,
                    item_name=lut_wo.name,
                    start_year=faostat_year,
                    region=self.region,
                    land_use_type=lut_wo,
                )
            except FAOSTATNoDataError:
                if module.crop_yield_t2_wo is None:
                    raise Exception(f"No FAOSTAT yield data found for {lut_wo} in {self.country.name}. Provide a manual yield (T2) for the wo scenario.")

            if minor_lut_wo is not None:
                try:
                    self.minor_fires_wo = ipcc.FiresCombustionFactor.objects.get(land_use_type=minor_lut_wo)
                except ipcc.FiresCombustionFactor.DoesNotExist:
                    raise Exception(f"FiresCombustionFactor for {minor_lut_wo} does not exist")

                try:
                    self.minor_n_estimation_factor_wo = ipcc.CropNitrousEstimationDefaultFactor.objects.get_or_grains(land_use_type=minor_lut_wo)
                except ipcc.CropNitrousEstimationDefaultFactor.DoesNotExist:
                    raise Exception(f"CropNitrousEstimationDefaultFactor for {minor_lut_wo} does not exist")

                try:
                    self.minor_yield_default_wo = _fetch_faostat_yield(
                        country_name=self.country.name,
                        item_name=minor_lut_wo.name,
                        start_year=faostat_year,
                        region=self.region,
                        land_use_type=minor_lut_wo,
                    )
                except FAOSTATNoDataError:
                    if module.minor_yield_wo is None:
                        raise Exception(f"No FAOSTAT yield data found for {minor_lut_wo} in {self.country.name}. Provide a manual yield (T2) for the wo scenario.")

            elif self.module.minor_yield_wo is not None:
                raise Exception(f"Yield for minor season of {self.module.module_type} is specified but the minor crop is missing for the without scenario")

    def _is_minor_residue_burned(self, scenario: str) -> bool:
        residue_management = getattr(self.module, f"minor_residue_management_type_{scenario}")
        return residue_management is not None and residue_management.name_en == "Burned"

    def calculate(self, aggregate_by=BreakdownTypes.TOTAL) -> tuple[MathResult]:
        """
        Calculate emissions for a single AnnualCropland module.
        """
        log.debug("START AnnualCropCalculator.calculate")

        self.module: AnnualCropland
        project: Project = self.module.activity.project

        change_rate = self.change_rate

        self.get_defaults()

        if self.module.is_start():
            log.debug("Start")

            self.inputs_start_w = {
                "hectares_start": self.area,
                "hectares_end": 0,
                "implementation_time": self.activity.implementation_years,
                "capitalization_time": self.activity.capitalization_years,
                "rate_type": change_rate.name,
                "soc_start_default": self.soc_start.value,
                "soc_end_default": self.soc_w.value,
                "soc_start_tier_2": self.soc_t2_start,
                "soc_end_tier_2": self.soc_t2_w,
                "fmg_start_default": self.fmg_start.value,
                "fmg_end_default": self.fmg_w.value,
                "fmg_start_tier_2": self.module_start.fmg_t2_start,
                "fmg_end_tier_2": self.module_w.fmg_t2_w,
                "flu_start_default": self.flu_start.value,
                "flu_end_default": self.flu_w.value,
                "flu_start_tier_2": self.module_start.flu_t2_start,
                "flu_end_tier_2": self.module_w.flu_t2_w,
                "fi_start_default": self.fi_start.value,
                "fi_end_default": self.fi_w.value,
                "fi_start_tier_2": self.module_start.fi_t2_start,
                "fi_end_tier_2": self.module_w.fi_t2_w,
                "calculate_soc_som": self.calculate_soc_som_start_w,
                "ef_nitrous_som": self.som.value,
                "nitrous_constant": project.gwp.n2o,
                "methane_constant": project.gwp.ch4,
                "ef_methane_agr_residues_main": self.burning_emission_factor.ch4 if self.module.residue_management_type_start.name_en == "Burned" else None,
                "combustion_factor_main": self.fires_start.value,
                "residue_main_tier_2": self.module.residue_availability_t2_start,
                "n_estimation_slope_main": self.n_estimation_factor_start.slope,
                "n_estimation_intercept_main": self.n_estimation_factor_start.intercept,
                "yield_value_main": self.crop_yield_start.average,
                "yield_main_tier_2": self.module.crop_yield_t2_start,
                "ef_methane_agr_residues_minor": self.minor_burning_emission_factor.ch4 if self._is_minor_residue_burned("start") else None,
                "combustion_factor_minor": self.minor_fires_start.value,
                "residue_minor_tier_2": self.module.minor_biomass_factor_t2_start,
                "n_estimation_slope_minor": self.minor_n_estimation_factor_start.slope,
                "n_estimation_intercept_minor": self.minor_n_estimation_factor_start.intercept,
                "yield_value_minor": self.minor_yield_default_start.average,
                "yield_minor_tier_2": self.module.minor_yield_start,
                "ef_nitrous_agr_residues_main": self.burning_emission_factor.n2o if self.module.residue_management_type_start.name_en == "Burned" else None,
                "retained_main": self.module.residue_management_type_start.name_en == "Retained",
                "ef_nitrous_agr_residues_minor": self.minor_burning_emission_factor.n2o if self._is_minor_residue_burned("start") else None,
                "retained_minor": self.module.minor_residue_management_type_start.name_en == "Retained" if self.module.minor_residue_management_type_start else None,
                "n_content_ag_main": self.n_estimation_factor_start.n_ag_residues,
                "ratio_bg_ag_main": self.n_estimation_factor_start.rs_t,
                "n_content_bg_main": self.n_estimation_factor_start.n_bg_t,
                "n_content_ag_minor": self.minor_n_estimation_factor_start.n_ag_residues,
                "ratio_bg_ag_minor": self.minor_n_estimation_factor_start.rs_t,
                "n_content_bg_minor": self.minor_n_estimation_factor_start.n_bg_t,
                "delay": self.activity.delay,
                "biomass_start_default": self.biomass_ef_start_w.value,
                "biomass_end_default": self.biomass_ef_w.value,
                "calculate_biomass": self.calculate_biomass_start_w,
                "biomass_start_tier_2": self.module_w.biomass_t2_start,
                "biomass_end_tier_2": self.module_w.biomass_t2_w,
                "dm_content_main": self.n_estimation_factor_start.dry_matter if self.n_estimation_factor_start.dry_matter is not None else 1,
                "dm_content_minor": self.minor_n_estimation_factor_start.dry_matter if self.minor_n_estimation_factor_start.dry_matter is not None else 1,
            }
            log.debug("Inputs start w: %s", self.inputs_start_w)

            self.math_start_w = MathAnnualCropland(**self.inputs_start_w)
            self.math_start_w.calculate_emissions()

            self.inputs_start_wo = {
                "hectares_start": self.area,
                "hectares_end": 0,
                "implementation_time": self.activity.implementation_years,
                "capitalization_time": self.activity.capitalization_years,
                "rate_type": change_rate.name,
                "soc_start_default": self.soc_start.value,
                "soc_end_default": self.soc_wo.value,
                "soc_start_tier_2": self.soc_t2_start,
                "soc_end_tier_2": self.soc_t2_wo,
                "fmg_start_default": self.fmg_start.value,
                "fmg_end_default": self.fmg_wo.value,
                "fmg_start_tier_2": self.module_start.fmg_t2_start,
                "fmg_end_tier_2": self.module_wo.fmg_t2_wo,
                "flu_start_default": self.flu_start.value,
                "flu_end_default": self.flu_wo.value,
                "flu_start_tier_2": self.module_start.flu_t2_start,
                "flu_end_tier_2": self.module_wo.flu_t2_wo,
                "fi_start_default": self.fi_start.value,
                "fi_end_default": self.fi_wo.value,
                "fi_start_tier_2": self.module_start.fi_t2_start,
                "fi_end_tier_2": self.module_wo.fi_t2_wo,
                "calculate_soc_som": self.calculate_soc_som_start_wo,
                "ef_nitrous_som": self.som.value,
                "nitrous_constant": project.gwp.n2o,
                "methane_constant": project.gwp.ch4,
                "ef_methane_agr_residues_main": self.burning_emission_factor.ch4 if self.module.residue_management_type_start.name_en == "Burned" else None,
                "combustion_factor_main": self.fires_start.value,
                "residue_main_tier_2": self.module.residue_availability_t2_start,
                "n_estimation_slope_main": self.n_estimation_factor_start.slope,
                "n_estimation_intercept_main": self.n_estimation_factor_start.intercept,
                "yield_value_main": self.crop_yield_start.average,
                "yield_main_tier_2": self.module.crop_yield_t2_start,
                "ef_methane_agr_residues_minor": self.minor_burning_emission_factor.ch4 if self._is_minor_residue_burned("start") else None,
                "combustion_factor_minor": self.minor_fires_start.value,
                "residue_minor_tier_2": self.module.minor_biomass_factor_t2_start,
                "n_estimation_slope_minor": self.minor_n_estimation_factor_start.slope,
                "n_estimation_intercept_minor": self.minor_n_estimation_factor_start.intercept,
                "yield_value_minor": self.minor_yield_default_start.average,
                "yield_minor_tier_2": self.module.minor_yield_start,
                "ef_nitrous_agr_residues_main": self.burning_emission_factor.n2o if self.module.residue_management_type_start.name_en == "Burned" else None,
                "retained_main": self.module.residue_management_type_start.name_en == "Retained",
                "ef_nitrous_agr_residues_minor": self.minor_burning_emission_factor.n2o if self._is_minor_residue_burned("start") else None,
                "retained_minor": self.module.minor_residue_management_type_start.name_en == "Retained" if self.module.minor_residue_management_type_start else None,
                "n_content_ag_main": self.n_estimation_factor_start.n_ag_residues,
                "ratio_bg_ag_main": self.n_estimation_factor_start.rs_t,
                "n_content_bg_main": self.n_estimation_factor_start.n_bg_t,
                "n_content_ag_minor": self.minor_n_estimation_factor_start.n_ag_residues,
                "ratio_bg_ag_minor": self.minor_n_estimation_factor_start.rs_t,
                "n_content_bg_minor": self.minor_n_estimation_factor_start.n_bg_t,
                "delay": self.activity.delay,
                "biomass_start_default": self.biomass_ef_start_wo.value,
                "biomass_end_default": self.biomass_ef_wo.value,
                "calculate_biomass": self.calculate_biomass_start_wo,
                "biomass_start_tier_2": self.module_start.biomass_t2_start,
                "biomass_end_tier_2": self.module_wo.biomass_t2_wo,
                "dm_content_main": self.n_estimation_factor_start.dry_matter if self.n_estimation_factor_start.dry_matter is not None else 1,
                "dm_content_minor": self.minor_n_estimation_factor_start.dry_matter if self.minor_n_estimation_factor_start.dry_matter is not None else 1,
            }
            log.debug("Inputs start wo: %s", self.inputs_start_wo)

            self.math_start_wo = MathAnnualCropland(**self.inputs_start_wo)
            self.math_start_wo.calculate_emissions()

        if self.module.is_with():
            log.debug("Is with")

            self.inputs_w = {
                "hectares_start": 0,
                "hectares_end": self.area,
                "implementation_time": self.activity.implementation_years,
                "capitalization_time": self.activity.capitalization_years,
                "rate_type": change_rate.name,
                "soc_start_default": self.soc_start.value,
                "soc_end_default": self.soc_w.value,
                "soc_start_tier_2": self.soc_t2_start,
                "soc_end_tier_2": self.soc_t2_w,
                "fmg_start_default": self.fmg_start.value,
                "fmg_end_default": self.fmg_w.value,
                "fmg_start_tier_2": self.module_start.fmg_t2_start,
                "fmg_end_tier_2": self.module_w.fmg_t2_w,
                "flu_start_default": self.flu_start.value,
                "flu_end_default": self.flu_w.value,
                "flu_start_tier_2": self.module_start.flu_t2_start,
                "flu_end_tier_2": self.module_w.flu_t2_w,
                "fi_start_default": self.fi_start.value,
                "fi_end_default": self.fi_w.value,
                "fi_start_tier_2": self.module_start.fi_t2_start,
                "fi_end_tier_2": self.module_w.fi_t2_w,
                "calculate_soc_som": self.calculate_soc_som_w,
                "ef_nitrous_som": self.som.value,
                "nitrous_constant": project.gwp.n2o,
                "methane_constant": project.gwp.ch4,
                "ef_methane_agr_residues_main": self.burning_emission_factor.ch4 if self.module.residue_management_type_w.name_en == "Burned" else None,
                "combustion_factor_main": self.fires_w.value,
                "residue_main_tier_2": self.module.residue_availability_t2_w,
                "n_estimation_slope_main": self.n_estimation_factor_w.slope,
                "n_estimation_intercept_main": self.n_estimation_factor_w.intercept,
                "yield_value_main": self.crop_yield_w.average,
                "yield_main_tier_2": self.module.crop_yield_t2_w,
                "ef_methane_agr_residues_minor": self.minor_burning_emission_factor.ch4 if self._is_minor_residue_burned("w") else None,
                "combustion_factor_minor": self.minor_fires_w.value,
                "residue_minor_tier_2": self.module.minor_biomass_factor_t2_w,
                "n_estimation_slope_minor": self.minor_n_estimation_factor_w.slope,
                "n_estimation_intercept_minor": self.minor_n_estimation_factor_w.intercept,
                "yield_value_minor": self.minor_yield_default_w.average,
                "yield_minor_tier_2": self.module.minor_yield_w,
                "ef_nitrous_agr_residues_main": self.burning_emission_factor.n2o if self.module.residue_management_type_w.name_en == "Burned" else None,
                "retained_main": self.module.residue_management_type_w.name_en == "Retained",
                "ef_nitrous_agr_residues_minor": self.minor_burning_emission_factor.n2o if self._is_minor_residue_burned("w") else None,
                "retained_minor": self.module.minor_residue_management_type_w.name_en == "Retained" if self.module.minor_residue_management_type_w else None,
                "n_content_ag_main": self.n_estimation_factor_w.n_ag_residues,
                "ratio_bg_ag_main": self.n_estimation_factor_w.rs_t,
                "n_content_bg_main": self.n_estimation_factor_w.n_bg_t,
                "n_content_ag_minor": self.minor_n_estimation_factor_w.n_ag_residues,
                "ratio_bg_ag_minor": self.minor_n_estimation_factor_w.rs_t,
                "n_content_bg_minor": self.minor_n_estimation_factor_w.n_bg_t,
                "delay": self.activity.delay,
                "calculate_biomass": self.calculate_biomass_w,
                "biomass_start_default": self.biomass_ef_start_w.value,
                "biomass_end_default": self.biomass_ef_w.value,
                "biomass_start_tier_2": self.module_start.biomass_t2_start,
                "biomass_end_tier_2": self.module_w.biomass_t2_w,
                "dm_content_main": self.n_estimation_factor_w.dry_matter if self.n_estimation_factor_w.dry_matter is not None else 1,
                "dm_content_minor": self.minor_n_estimation_factor_w.dry_matter if self.minor_n_estimation_factor_w.dry_matter is not None else 1,
            }
            log.debug("Inputs w: %s", self.inputs_w)

            self.math_w = MathAnnualCropland(**self.inputs_w)
            self.math_w.calculate_emissions()

        if self.module.is_without():
            log.debug("Is without")

            self.inputs_wo = {
                "hectares_start": 0,
                "hectares_end": self.area,
                "implementation_time": self.activity.implementation_years,
                "capitalization_time": self.activity.capitalization_years,
                "rate_type": change_rate.name,
                "soc_start_default": self.soc_start.value,
                "soc_end_default": self.soc_wo.value,
                "soc_start_tier_2": self.soc_t2_start,
                "soc_end_tier_2": self.soc_t2_wo,
                "fmg_start_default": self.fmg_start.value,
                "fmg_end_default": self.fmg_wo.value,
                "fmg_start_tier_2": self.module_start.fmg_t2_start,
                "fmg_end_tier_2": self.module_wo.fmg_t2_wo,
                "flu_start_default": self.flu_start.value,
                "flu_end_default": self.flu_wo.value,
                "flu_start_tier_2": self.module_start.flu_t2_start,
                "flu_end_tier_2": self.module_wo.flu_t2_wo,
                "fi_start_default": self.fi_start.value,
                "fi_end_default": self.fi_wo.value,
                "fi_start_tier_2": self.module_start.fi_t2_start,
                "fi_end_tier_2": self.module_wo.fi_t2_wo,
                "calculate_soc_som": self.calculate_soc_som_wo,
                "ef_nitrous_som": self.som.value,
                "nitrous_constant": project.gwp.n2o,
                "methane_constant": project.gwp.ch4,
                "ef_methane_agr_residues_main": self.burning_emission_factor.ch4 if self.module.residue_management_type_wo.name_en == "Burned" else None,
                "combustion_factor_main": self.fires_wo.value,
                "residue_main_tier_2": self.module.residue_availability_t2_wo,
                "n_estimation_slope_main": self.n_estimation_factor_wo.slope,
                "n_estimation_intercept_main": self.n_estimation_factor_wo.intercept,
                "yield_value_main": self.crop_yield_wo.average,
                "yield_main_tier_2": self.module.crop_yield_t2_wo,
                "ef_methane_agr_residues_minor": self.minor_burning_emission_factor.ch4 if self._is_minor_residue_burned("wo") else None,
                "combustion_factor_minor": self.minor_fires_wo.value,
                "residue_minor_tier_2": self.module.minor_biomass_factor_t2_wo,
                "n_estimation_slope_minor": self.minor_n_estimation_factor_wo.slope,
                "n_estimation_intercept_minor": self.minor_n_estimation_factor_wo.intercept,
                "yield_value_minor": self.minor_yield_default_wo.average,
                "yield_minor_tier_2": self.module.minor_yield_wo,
                "ef_nitrous_agr_residues_main": self.burning_emission_factor.n2o if self.module.residue_management_type_wo.name_en == "Burned" else None,
                "retained_main": self.module.residue_management_type_wo.name_en == "Retained",
                "ef_nitrous_agr_residues_minor": self.minor_burning_emission_factor.n2o if self._is_minor_residue_burned("wo") else None,
                "retained_minor": self.module.minor_residue_management_type_wo.name_en == "Retained" if self.module.minor_residue_management_type_wo else None,
                "n_content_ag_main": self.n_estimation_factor_wo.n_ag_residues,
                "ratio_bg_ag_main": self.n_estimation_factor_wo.rs_t,
                "n_content_bg_main": self.n_estimation_factor_wo.n_bg_t,
                "n_content_ag_minor": self.minor_n_estimation_factor_wo.n_ag_residues,
                "ratio_bg_ag_minor": self.minor_n_estimation_factor_wo.rs_t,
                "n_content_bg_minor": self.minor_n_estimation_factor_wo.n_bg_t,
                "delay": self.activity.delay,
                "calculate_biomass": self.calculate_biomass_wo,
                "biomass_start_default": self.biomass_ef_start_wo.value,
                "biomass_end_default": self.biomass_ef_wo.value,
                "biomass_start_tier_2": self.module_start.biomass_t2_start,
                "biomass_end_tier_2": self.module_wo.biomass_t2_wo,
                "dm_content_main": self.n_estimation_factor_wo.dry_matter if self.n_estimation_factor_wo.dry_matter is not None else 1,
                "dm_content_minor": self.minor_n_estimation_factor_wo.dry_matter if self.minor_n_estimation_factor_wo.dry_matter is not None else 1,
            }
            log.debug("Inputs wo: %s", self.inputs_wo)

            self.math_wo = MathAnnualCropland(**self.inputs_wo)
            self.math_wo.calculate_emissions()

        self.results_start_w = self.math_start_w.result if self.math_start_w else MathResult(self.activity.implementation_years, self.activity.capitalization_years, self.activity.delay)
        self.results_start_wo = self.math_start_wo.result if self.math_start_wo else MathResult(self.activity.implementation_years, self.activity.capitalization_years, self.activity.delay)
        self.results_w = self.math_w.result if self.math_w else MathResult(self.activity.implementation_years, self.activity.capitalization_years, self.activity.delay)
        self.results_wo = self.math_wo.result if self.math_wo else MathResult(self.activity.implementation_years, self.activity.capitalization_years, self.activity.delay)

        if PLOT_GRAPHS:
            self.results_start_w.plot_emissions_and_aggregate_by_activity("annual_start_w")
            self.results_start_wo.plot_emissions_and_aggregate_by_activity("annual_start_wo")
            self.results_w.plot_emissions_and_aggregate_by_activity("annual_w")
            self.results_wo.plot_emissions_and_aggregate_by_activity("annual_wo")

        log.debug("END AnnualCropCalculator.calculate")

        return (self.results_w + self.results_start_w, self.results_wo + self.results_start_wo)


class AnnualCroplandCalculator(AnnualCropCalculator):
    pass


class PerennialCropCalculator(LandModuleCalculator):
    def __init__(self, input) -> None:
        super().__init__(input)

        self.module: PerennialCropland

        self.burning_emission_factor: ipcc.BurningEmissionFactor = ipcc.BurningEmissionFactor()
        self.fires_combustion_factor_start: ipcc.FiresCombustionFactor = ipcc.FiresCombustionFactor()
        self.fires_combustion_factor_w: ipcc.FiresCombustionFactor = ipcc.FiresCombustionFactor()
        self.fires_combustion_factor_wo: ipcc.FiresCombustionFactor = ipcc.FiresCombustionFactor()
        self.agb_start_default: ipcc.ForestTotalBiomass | ipcc.TotalBiomassAfterDefo | ipcc.PerennialMaxAGB = None
        self.agb_rate_start_default: ipcc.PerennialAGB = ipcc.PerennialAGB()
        self.agb_rate_w_default: ipcc.PerennialAGB = ipcc.PerennialAGB()
        self.agb_rate_wo_default: ipcc.PerennialAGB = ipcc.PerennialAGB()
        self.agb_max_start_default: ipcc.PerennialMaxAGB = ipcc.PerennialMaxAGB()
        self.agb_max_w_default: ipcc.PerennialMaxAGB = ipcc.PerennialMaxAGB()
        self.agb_max_wo_default: ipcc.PerennialMaxAGB = ipcc.PerennialMaxAGB()
        self.bgb_start_default: ipcc.PerennialBGB = ipcc.PerennialBGB()
        self.bgb_w_default: ipcc.PerennialBGB = ipcc.PerennialBGB()
        self.bgb_wo_default: ipcc.PerennialBGB = ipcc.PerennialBGB()

        # Calculated by math model
        self.residue_availability_t2_start: SimpleNamespace = SimpleNamespace(value=0)
        self.residue_availability_t2_w: SimpleNamespace = SimpleNamespace(value=0)
        self.residue_availability_t2_wo: SimpleNamespace = SimpleNamespace(value=0)

        self.end_module_has_growth_start_w = False
        self.end_module_has_growth_start_wo = False
        self.end_module_has_growth_w = False
        self.end_module_has_growth_wo = False

        self.parent: PerennialCropland = getattr(self.module, "parent", self.module)

        self.soc_t2_start = getattr(self.module, "soc_t2_start", None) or self.parent.soc_t2_start
        self.soc_t2_w = getattr(self.module, "soc_t2_w", None) or self.parent.soc_t2_w
        self.soc_t2_wo = getattr(self.module, "soc_t2_wo", None) or self.parent.soc_t2_wo

        self.agb_rate_t2_start = getattr(self.module, "agb_rate_t2_start", None) or self.parent.agb_rate_t2_start
        self.agb_rate_t2_w = getattr(self.module, "agb_rate_t2_w", None) or self.parent.agb_rate_t2_w
        self.agb_rate_t2_wo = getattr(self.module, "agb_rate_t2_wo", None) or self.parent.agb_rate_t2_wo

        self.agb_t2_start = getattr(self.module, "agb_t2_start", None) or self.parent.agb_t2_start

        self.agb_max_t2_start = getattr(self.module, "agb_max_t2_start", None) or self.parent.agb_max_t2_start
        self.agb_max_t2_w = getattr(self.module, "agb_max_t2_w", None) or self.parent.agb_max_t2_w
        self.agb_max_t2_wo = getattr(self.module, "agb_max_t2_wo", None) or self.parent.agb_max_t2_wo

        self.bgb_t2_start = getattr(self.module, "bgb_t2_start", None) or self.parent.bgb_t2_start
        self.bgb_t2_w = getattr(self.module, "bgb_t2_w", None) or self.parent.bgb_t2_w
        self.bgb_t2_wo = getattr(self.module, "bgb_t2_wo", None) or self.parent.bgb_t2_wo

        self.fire_periodicity_t2_start = getattr(self.module, "fire_periodicity_t2_start", None) or self.parent.fire_periodicity_t2_start
        self.fire_periodicity_t2_w = getattr(self.module, "fire_periodicity_t2_w", None) or self.parent.fire_periodicity_t2_w
        self.fire_periodicity_t2_wo = getattr(self.module, "fire_periodicity_t2_wo", None) or self.parent.fire_periodicity_t2_wo

        self.residue_availability_t2_start = getattr(self.module, "residue_availability_t2_start", None) or self.parent.residue_availability_t2_start
        self.residue_availability_t2_w = getattr(self.module, "residue_availability_t2_w", None) or self.parent.residue_availability_t2_w
        self.residue_availability_t2_wo = getattr(self.module, "residue_availability_t2_wo", None) or self.parent.residue_availability_t2_wo

    def get_defaults(self, calculate=False) -> dict:
        super().get_defaults(calculate)

        # TODO: This can also be called by Minor Seasons. Minor seasons lack some tier2s, that need to be fetched from the parent.

        savanna_flt = {"category__name": "Savanna and grassland"}

        lut_start_flt = {"land_use_type": self.module.land_use_type_start}
        lut_w_flt = {"land_use_type": self.module.land_use_type_w}
        lut_wo_flt = {"land_use_type": self.module.land_use_type_wo}

        if self.module.is_ready() and calculate:
            self.calculate()

            self.residue_availability_t2_start = SimpleNamespace(value=getattr(self.math_start_w, "residue_availability_tier_2_default", 0) or getattr(self.math_start_wo, "residue_availability_tier_2_default", 0))
            self.residue_availability_t2_w = SimpleNamespace(value=getattr(self.math_w, "residue_availability_tier_2_default", 0))
            self.residue_availability_t2_wo = SimpleNamespace(value=getattr(self.math_wo, "residue_availability_tier_2_default", 0))

        self.burning_emission_factor = utils.get_or_raise(ipcc.BurningEmissionFactor, savanna_flt, "BurningEmissionFactor for Savanna and grassland does not exist")
        self.default_fire_periodicity = ApplicationParameter.objects.get(name="default_fire_periodicity")

        if self.module.is_start():
            self.fires_combustion_factor_start = utils.get_or_raise(ipcc.FiresCombustionFactor, lut_start_flt, f"FiresCombustionFactor for {self.module.land_use_type_start.name} does not exist", method="get_or_default")

            try:
                self.agb_rate_start_default = ipcc.PerennialAGB.objects.get(climate=self.climate, moisture=self.moisture, continent=self.region, land_use_type=self.module.land_use_type_start)
            except ipcc.PerennialAGB.DoesNotExist:
                if self.agb_rate_t2_start is None:
                    raise Exception(f"PerennialAGB for {self.module.land_use_type_start} in {self.climate} climate does not exist for start scenario. Please provide Tier 2 values.")

            try:
                self.agb_max_start_default = ipcc.PerennialMaxAGB.objects.get(climate=self.climate, land_use_type=self.module.land_use_type_start)
            except ipcc.PerennialMaxAGB.DoesNotExist:
                if self.agb_max_t2_start is None:
                    raise Exception(f"PerennialMaxAGB for {self.module.land_use_type_start} in {self.climate} climate does not exist for start scenario. Please provide Tier 2 values.")

            try:
                self.bgb_start_default = ipcc.PerennialBGB.objects.get(climate=self.climate, moisture=self.moisture, continent=self.region, land_use_type=self.module.land_use_type_start)
            except ipcc.PerennialBGB.DoesNotExist:
                if self.bgb_t2_start is None:
                    raise Exception(f"PerennialBGB for {self.module.land_use_type_start} in {self.climate} climate does not exist for start scenario. Please provide Tier 2 values.")

        if self.module.is_with():
            self.fires_combustion_factor_w = utils.get_or_raise(ipcc.FiresCombustionFactor, lut_w_flt, f"FiresCombustionFactor for {self.module.land_use_type_w.name} does not exist", method="get_or_default")

            try:
                self.agb_rate_w_default = ipcc.PerennialAGB.objects.get(climate=self.climate, moisture=self.moisture, continent=self.region, land_use_type=self.module.land_use_type_w)
            except ipcc.PerennialAGB.DoesNotExist:
                if self.agb_rate_t2_w is None:
                    raise Exception(f"PerennialAGB for {self.module.land_use_type_w} in {self.climate} climate does not exist for with scenario. Please provide Tier 2 values.")

            try:
                self.agb_max_w_default = ipcc.PerennialMaxAGB.objects.get(climate=self.climate, land_use_type=self.module.land_use_type_w)
            except ipcc.PerennialMaxAGB.DoesNotExist:
                if self.agb_max_t2_w is None:
                    raise Exception(f"PerennialMaxAGB for {self.module.land_use_type_w} in {self.climate} climate does not exist for with scenario. Please provide Tier 2 values.")

            try:
                self.bgb_w_default = ipcc.PerennialBGB.objects.get(climate=self.climate, moisture=self.moisture, continent=self.region, land_use_type=self.module.land_use_type_w)
            except ipcc.PerennialBGB.DoesNotExist:
                if self.bgb_t2_w is None:
                    raise Exception(f"PerennialBGB for {self.module.land_use_type_w} in {self.climate} climate does not exist for with scenario. Please provide Tier 2 values.")

        if self.module.is_without():
            self.fires_combustion_factor_wo = utils.get_or_raise(ipcc.FiresCombustionFactor, lut_wo_flt, f"FiresCombustionFactor for {self.module.land_use_type_wo.name} does not exist")

            try:
                self.agb_rate_wo_default = ipcc.PerennialAGB.objects.get(climate=self.climate, moisture=self.moisture, continent=self.region, land_use_type=self.module.land_use_type_wo)
            except ipcc.PerennialAGB.DoesNotExist:
                if self.agb_rate_t2_wo is None:
                    raise Exception(f"PerennialAGB for {self.module.land_use_type_wo} in {self.climate} climate does not exist for without scenario. Please provide Tier 2 values.")

            try:
                self.agb_max_wo_default = ipcc.PerennialMaxAGB.objects.get(climate=self.climate, land_use_type=self.module.land_use_type_wo)
            except ipcc.PerennialMaxAGB.DoesNotExist:
                if self.agb_max_t2_wo is None:
                    raise Exception(f"PerennialMaxAGB for {self.module.land_use_type_wo} in {self.climate} climate does not exist for without scenario. Please provide Tier 2 values.")

            try:
                self.bgb_wo_default = ipcc.PerennialBGB.objects.get(climate=self.climate, moisture=self.moisture, continent=self.region, land_use_type=self.module.land_use_type_wo)
            except ipcc.PerennialBGB.DoesNotExist:
                if self.bgb_t2_wo is None:
                    raise Exception(f"PerennialBGB for {self.module.land_use_type_wo} in {self.climate} climate does not exist for without scenario. Please provide Tier 2 values.")

        # Perennial from LUC
        if self.module_start.module_type.is_luc and self.module.is_with() and not self.module.is_start():
            self.biomass_ef_start.value = 0
            self.biomass_ef_w.value = 0
            self.end_module_has_growth_w = True

        if self.module_start.module_type.is_luc and self.module.is_without() and not self.module.is_start():
            self.biomass_ef_start.value = 0
            self.biomass_ef_wo.value = 0
            self.end_module_has_growth_wo = True

        # Perennial to LUC
        if self.module.is_start() and not self.module.is_with():
            self.biomass_ef_w.value = 0

        if self.module.is_start() and not self.module.is_without():
            self.biomass_ef_wo.value = 0

    def _compute_biomass_for_maturity(
        self,
        agb_start,
        agb_end,
        bgb_start,
        bgb_end,
        has_change_in_system,
        scenario_type_start: utils.ScenarioTypes,
        scenario_type_end: utils.ScenarioTypes,
        agb_t2_start: float = None,
        agb_t2_end: float = None,
        bgb_t2_start: float = None,
        bgb_t2_end: float = None,
    ) -> tuple[ipcc.ForestTotalBiomass | ipcc.TotalBiomassAfterDefo | ipcc.PerennialMaxAGB, ipcc.ForestTotalBiomass | ipcc.TotalBiomassAfterDefo | ipcc.PerennialMaxAGB, ipcc.PerennialBGB, ipcc.PerennialBGB]:
        """
        Computes and adjusts biomass values for start and end scenarios based on system maturity and scenario types.

        This method handles different cases including perennial to land use change transitions and
        perennial to perennial transitions. It adjusts biomass values according to whether the system
        is in maturity, whether there is a change in the system, or if there is complete renewal.

        Args:
            biomass_start: Initial biomass value for the start scenario
            biomass_end: Initial biomass value for the end scenario
            has_change_in_system: Boolean indicating if there's a change in the system between scenarios
            scenario_type_start: Enumeration indicating the type of the start scenario (START, WITH, WITHOUT)
            scenario_type_end: Enumeration indicating the type of the end scenario

        Returns:
            tuple: Adjusted (biomass_start, biomass_end) values based on the scenario conditions
        """

        module_start_is_perennial = self._is_scenario_perennial(scenario_type_start)
        module_end_is_perennial = self._is_scenario_perennial(scenario_type_end)

        is_complete_renewal = self._is_complete_renewal(scenario_type_start, scenario_type_end)
        # Read by the inputs built right after this call. Complete renewal and change of system clear the start trees
        # (perennial_to_luc below). A conversion to other land is left out on purpose: this module computes no biomass
        # for that scenario (calculate_biomass is False), the land use change module does and feeds its trees.
        self.hwp_woody_loss = module_start_is_perennial and module_end_is_perennial and (has_change_in_system or is_complete_renewal)

        self.agb_start = copy.deepcopy(agb_start)
        self.agb_end = copy.deepcopy(agb_end)
        self.bgb_start = copy.deepcopy(bgb_start)
        self.bgb_end = copy.deepcopy(bgb_end)

        def perennial_to_luc():
            if self.module.is_system_in_maturity:
                self.agb_start = copy.deepcopy(getattr(self, f"agb_max_{scenario_type_start.value}_default"))
                self.bgb_start.value = None
            else:
                self.agb_start = copy.deepcopy(getattr(self, f"biomass_ef_start_{scenario_type_end.value}"))
                self.bgb_start.value = None

            if agb_t2_start is not None:
                self.agb_start.value = agb_t2_start

            if bgb_t2_start is not None:
                self.bgb_start.value = bgb_t2_start

            self.agb_end.value = 0
            self.bgb_end.value = 0

        def perennial_from_luc():
            self.agb_start.value = 0
            self.bgb_start.value = 0
            self.agb_end.value = None
            self.bgb_end.value = None
            setattr(self, f"end_module_has_growth_{scenario_type_end.value}", True)

        def perennial_to_perennial():
            if self.module.is_system_in_maturity:
                self.agb_start = copy.deepcopy(getattr(self, f"agb_max_{scenario_type_start.value}_default"))
                self.bgb_start.value = None
            else:
                self.agb_start = copy.deepcopy(getattr(self, f"biomass_ef_start_{scenario_type_end.value}"))
                self.bgb_start.value = None

            if agb_t2_start is not None:
                self.agb_start.value = agb_t2_start

            if bgb_t2_start is not None:
                self.bgb_start.value = bgb_t2_start

            if has_change_in_system or is_complete_renewal:
                if scenario_type_start == utils.ScenarioTypes.START:
                    perennial_to_luc()
                else:
                    perennial_from_luc()
            elif not self.module.is_system_in_maturity:
                self.agb_end.value = None
                self.bgb_end.value = None
                setattr(self, f"end_module_has_growth_{scenario_type_end.value}", True)
            else:
                self.agb_end = copy.deepcopy(self.agb_start)
                self.bgb_end = copy.deepcopy(self.bgb_start)
                if self.agb_end.value is None or self.bgb_end.value is None:
                    setattr(self, f"end_module_has_growth_{scenario_type_end.value}", True)

        if module_start_is_perennial and not module_end_is_perennial:
            perennial_to_luc()
        elif module_start_is_perennial and module_end_is_perennial:
            perennial_to_perennial()
        elif not module_start_is_perennial and module_end_is_perennial:
            perennial_from_luc()

        # NOTE: Lorenzo 2025/07/30: "Sarà quello comunque, dai."
        return self.agb_start, self.agb_end, self.bgb_start, self.bgb_end

    def _is_scenario_perennial(self, scenario_type: utils.ScenarioTypes) -> bool:
        """Helper method to determine if a scenario represents a perennial module type."""
        if hasattr(self.module, "land_use_change") and self.module.land_use_change:
            luc = self.module.land_use_change
            if scenario_type == utils.ScenarioTypes.START:
                return luc.module_type_start.class_name == "PerennialCropland"
            elif scenario_type == utils.ScenarioTypes.WITH:
                return luc.module_type_w.class_name == "PerennialCropland"
            elif scenario_type == utils.ScenarioTypes.WITHOUT:
                return luc.module_type_wo.class_name == "PerennialCropland"
        else:
            # If no land use change, check if current module is perennial
            return self.module.__class__.__name__ == "PerennialCropland"
        return False

    def _is_complete_renewal(self, scenario_type_start: utils.ScenarioTypes, scenario_type_end: utils.ScenarioTypes) -> bool:
        """Helper method to determine if there's complete renewal for the given scenarios."""
        if scenario_type_start == utils.ScenarioTypes.START:
            if scenario_type_end == utils.ScenarioTypes.WITH:
                return self.module.is_complete_renewal_w
            elif scenario_type_end == utils.ScenarioTypes.WITHOUT:
                return self.module.is_complete_renewal_wo
        elif scenario_type_start == utils.ScenarioTypes.WITH:
            return self.module.is_complete_renewal_w
        elif scenario_type_start == utils.ScenarioTypes.WITHOUT:
            return self.module.is_complete_renewal_wo
        return False

    def calculate(self, aggregate_by=BreakdownTypes.TOTAL) -> list[Result]:
        """
        Calculate emissions for a single PerennialCropland module.
        """
        log.debug("START PerennialCropCalculator.calculate")

        self.get_defaults()

        if self.module.is_start():
            self.agb_start_default, agb_end, bgb_start, bgb_end = self._compute_biomass_for_maturity(
                self.agb_rate_start_default,
                self.agb_rate_w_default,
                self.bgb_start_default,
                self.bgb_w_default,
                self.module.land_use_type_start != self.module.land_use_type_w if self.module.land_use_type_w is not None else False,
                utils.ScenarioTypes.START,
                utils.ScenarioTypes.WITH,
                agb_t2_start=self.agb_t2_start,
                bgb_t2_start=self.bgb_t2_start,
            )

            self.inputs_start_w = {
                "hectares_start": self.area,
                "hectares_end": 0,
                "implementation_time": self.activity.implementation_years,
                "capitalization_time": self.activity.capitalization_years,
                "rate_type": self.change_rate.name,
                "nitrous_constant": self.project.gwp.n2o,
                "methane_constant": self.project.gwp.ch4,
                "residue_burnt": self.module.is_biomass_burned_start,
                "emission_factor_burning_nitrous_residue": self.burning_emission_factor.n2o,
                "ef_nitrous_som": self.som.value,
                "emission_factor_burning_methane": self.burning_emission_factor.ch4,
                "combustion_factor": self.fires_combustion_factor_start.value,
                "fire_periodicity_default": self.default_fire_periodicity.value,
                "fire_periodicity_tier_2": self.fire_periodicity_t2_start,
                "t_biomass_tier_2": self.residue_availability_t2_start,
                "agb_rate_default": self.agb_rate_start_default.value,
                "agb_rate_tier_2": self.agb_rate_t2_start,
                "agb_maximum_c": self.agb_max_start_default.value,
                "bgb_rate_default": self.bgb_start_default.value,
                "bgb_rate_tier_2": self.bgb_t2_start,
                "soc_start_default": self.soc_start.value,
                "soc_end_default": self.soc_w.value,
                "soc_start_tier_2": self.soc_t2_start,
                "soc_end_tier_2": self.soc_t2_w,
                "fmg_start_default": self.fmg_start.value,
                "fmg_end_default": self.fmg_w.value,
                "fmg_start_tier_2": self.module_start.fmg_t2_start,
                "fmg_end_tier_2": self.module_w.fmg_t2_w,
                "flu_start_default": self.flu_start.value,
                "flu_end_default": self.flu_w.value,
                "flu_start_tier_2": self.module_start.flu_t2_start,
                "flu_end_tier_2": self.module_w.flu_t2_w,
                "fi_start_default": self.fi_start.value,
                "fi_end_default": self.fi_w.value,
                "fi_start_tier_2": self.module_start.fi_t2_start,
                "fi_end_tier_2": self.module_w.fi_t2_w,
                "calculate_soc_som": self.calculate_soc_som_start_w,
                "delay": self.activity.delay,
                "agb_start_default": self.agb_start_default.value,
                "bgb_start_default": bgb_start.value,
                "agb_start_tier_2": None,  # NOTE: (17/12/2025) agb_t2_start is returned as agb_start in _compute_biomass_for_maturity, if necessary
                "bgb_start_tier_2": None,
                "calculate_biomass": self.module.is_start() and self.module.is_with(),
                "agb_end_default": agb_end.value,
                "bgb_end_default": bgb_end.value,
                "agb_end_tier_2": self.module.agb_t2_w,
                "bgb_end_tier_2": self.module.bgb_t2_w,
                "end_module_has_growth": self.end_module_has_growth_w,
                "hwp_woody_loss": self.hwp_woody_loss,
                "agb_maximum_c_tier_2": self.agb_max_t2_start,
            }
            log.debug("Inputs start w: %s", self.inputs_start_w)

            self.math_start_w = MathPerennialCropland(**self.inputs_start_w)
            self.math_start_w.calculate_emissions()

            agb_start, agb_end, bgb_start, bgb_end = self._compute_biomass_for_maturity(
                self.agb_rate_start_default,
                self.agb_rate_wo_default,
                self.bgb_start_default,
                self.bgb_wo_default,
                self.module.land_use_type_start != self.module.land_use_type_wo if self.module.land_use_type_wo is not None else False,
                utils.ScenarioTypes.START,
                utils.ScenarioTypes.WITHOUT,
                agb_t2_start=self.agb_t2_start,
                bgb_t2_start=self.bgb_t2_start,
            )

            self.inputs_start_wo = {
                "hectares_start": self.area,
                "hectares_end": 0,
                "implementation_time": self.activity.implementation_years,
                "capitalization_time": self.activity.capitalization_years,
                "rate_type": self.change_rate.name,
                "nitrous_constant": self.project.gwp.n2o,
                "methane_constant": self.project.gwp.ch4,
                "residue_burnt": self.module.is_biomass_burned_start,
                "emission_factor_burning_nitrous_residue": self.burning_emission_factor.n2o,
                "ef_nitrous_som": self.som.value,
                "emission_factor_burning_methane": self.burning_emission_factor.ch4,
                "combustion_factor": self.fires_combustion_factor_start.value,
                "fire_periodicity_default": self.default_fire_periodicity.value,
                "fire_periodicity_tier_2": self.fire_periodicity_t2_start,
                "t_biomass_tier_2": self.residue_availability_t2_start,
                "agb_rate_default": self.agb_rate_start_default.value,
                "agb_rate_tier_2": self.agb_rate_t2_start,
                "agb_maximum_c": self.agb_max_start_default.value,
                "bgb_rate_default": self.bgb_start_default.value,
                "bgb_rate_tier_2": self.bgb_t2_start,
                "soc_start_default": self.soc_start.value,
                "soc_end_default": self.soc_wo.value,
                "soc_start_tier_2": self.soc_t2_start,
                "soc_end_tier_2": self.soc_t2_wo,
                "fmg_start_default": self.fmg_start.value,
                "fmg_end_default": self.fmg_wo.value,
                "fmg_start_tier_2": self.module_start.fmg_t2_start,
                "fmg_end_tier_2": self.module_wo.fmg_t2_wo,
                "flu_start_default": self.flu_start.value,
                "flu_end_default": self.flu_wo.value,
                "flu_start_tier_2": self.module_start.flu_t2_start,
                "flu_end_tier_2": self.module_wo.flu_t2_wo,
                "fi_start_default": self.fi_start.value,
                "fi_end_default": self.fi_wo.value,
                "fi_start_tier_2": self.module_start.fi_t2_start,
                "fi_end_tier_2": self.module_wo.fi_t2_wo,
                "calculate_soc_som": self.calculate_soc_som_start_wo,
                "delay": self.activity.delay,
                "agb_start_default": agb_start.value,
                "bgb_start_default": bgb_start.value,
                "agb_start_tier_2": None,  # NOTE: (17/12/2025) agb_t2_start is returned as agb_start in _compute_biomass_for_maturity, if necessary
                "bgb_start_tier_2": None,
                "calculate_biomass": self.module.is_start() and self.module.is_without(),
                "agb_end_default": agb_end.value,
                "bgb_end_default": bgb_end.value,
                "agb_end_tier_2": self.module.agb_t2_wo,
                "bgb_end_tier_2": self.module.bgb_t2_wo,
                "end_module_has_growth": self.end_module_has_growth_wo,
                "hwp_woody_loss": self.hwp_woody_loss,
                "agb_maximum_c_tier_2": self.agb_max_t2_start,
            }
            log.debug("Input start wo: %s", self.inputs_start_wo)

            self.math_start_wo = MathPerennialCropland(**self.inputs_start_wo)
            self.math_start_wo.calculate_emissions()

        if self.module.is_with():
            agb_start, agb_end, bgb_start, bgb_end = self._compute_biomass_for_maturity(
                self.biomass_ef_start_w,
                self.biomass_ef_w,
                self.bgb_start_default,
                self.bgb_w_default,
                self.module.land_use_type_start != self.module.land_use_type_w,
                utils.ScenarioTypes.WITH,
                utils.ScenarioTypes.WITH,
                agb_t2_start=self.agb_t2_start,
                bgb_t2_start=self.bgb_t2_w,
            )

            if self.module.is_complete_renewal_w:
                self.end_module_has_growth_w = True

            self.inputs_w = {
                "hectares_start": 0,
                "hectares_end": self.area,
                "implementation_time": self.activity.implementation_years,
                "capitalization_time": self.activity.capitalization_years,
                "rate_type": self.change_rate.name,
                "nitrous_constant": self.project.gwp.n2o,
                "methane_constant": self.project.gwp.ch4,
                "residue_burnt": self.module.is_biomass_burned_w,
                "emission_factor_burning_nitrous_residue": self.burning_emission_factor.n2o,
                "ef_nitrous_som": self.som.value,
                "emission_factor_burning_methane": self.burning_emission_factor.ch4,
                "combustion_factor": self.fires_combustion_factor_w.value,
                "fire_periodicity_default": self.default_fire_periodicity.value,
                "fire_periodicity_tier_2": self.fire_periodicity_t2_w,
                "t_biomass_tier_2": self.residue_availability_t2_w,
                "agb_rate_default": self.agb_rate_w_default.value,
                "agb_rate_tier_2": self.agb_rate_t2_w,
                "agb_maximum_c": self.agb_max_w_default.value,
                "bgb_rate_default": self.bgb_w_default.value,
                "bgb_rate_tier_2": self.bgb_t2_w,
                "soc_start_default": self.soc_start.value,
                "soc_end_default": self.soc_w.value,
                "soc_start_tier_2": self.soc_t2_start,
                "soc_end_tier_2": self.soc_t2_w,
                "fmg_start_default": self.fmg_start.value,
                "fmg_end_default": self.fmg_w.value,
                "fmg_start_tier_2": self.module_start.fmg_t2_start,
                "fmg_end_tier_2": self.module_w.fmg_t2_w,
                "flu_start_default": self.flu_start.value,
                "flu_end_default": self.flu_w.value,
                "flu_start_tier_2": self.module_start.flu_t2_start,
                "flu_end_tier_2": self.module_w.flu_t2_w,
                "fi_start_default": self.fi_start.value,
                "fi_end_default": self.fi_w.value,
                "fi_start_tier_2": self.module_start.fi_t2_start,
                "fi_end_tier_2": self.module_w.fi_t2_w,
                "calculate_soc_som": self.calculate_soc_som_w,
                "delay": self.activity.delay,
                "calculate_biomass": True,
                "agb_start_default": agb_start.value,
                "bgb_start_default": bgb_start.value,
                "agb_start_tier_2": None,  # NOTE: (17/12/2025) agb_t2_start is returned as agb_start in _compute_biomass_for_maturity, if necessary
                "bgb_start_tier_2": None,
                "agb_end_default": agb_end.value,
                "bgb_end_default": bgb_end.value,
                "agb_end_tier_2": self.module.agb_t2_w,
                "bgb_end_tier_2": self.module.bgb_t2_w,
                "end_module_has_growth": self.end_module_has_growth_w,
                "hwp_woody_loss": self.hwp_woody_loss,
                "agb_maximum_c_tier_2": self.agb_max_t2_w,
            }
            log.debug("Inputs w: %s", self.inputs_w)

            self.math_w = MathPerennialCropland(**self.inputs_w)
            self.math_w.calculate_emissions()

        if self.module.is_without():
            agb_start, agb_end, bgb_start, bgb_end = self._compute_biomass_for_maturity(
                self.biomass_ef_start_wo,
                self.biomass_ef_wo,
                self.bgb_start_default,
                self.bgb_wo_default,
                self.module.land_use_type_start != self.module.land_use_type_wo,
                utils.ScenarioTypes.WITHOUT,
                utils.ScenarioTypes.WITHOUT,
                agb_t2_start=self.agb_t2_start,
                bgb_t2_start=self.bgb_t2_wo,
            )
            if self.module.is_complete_renewal_wo:
                self.end_module_has_growth_wo = True

            self.inputs_wo = {
                "hectares_start": 0,
                "hectares_end": self.area,
                "implementation_time": self.activity.implementation_years,
                "capitalization_time": self.activity.capitalization_years,
                "rate_type": self.change_rate.name,
                "nitrous_constant": self.project.gwp.n2o,
                "methane_constant": self.project.gwp.ch4,
                "residue_burnt": self.module.is_biomass_burned_wo,
                "emission_factor_burning_nitrous_residue": self.burning_emission_factor.n2o,
                "ef_nitrous_som": self.som.value,
                "emission_factor_burning_methane": self.burning_emission_factor.ch4,
                "combustion_factor": self.fires_combustion_factor_wo.value,
                "fire_periodicity_default": self.default_fire_periodicity.value,
                "fire_periodicity_tier_2": self.fire_periodicity_t2_wo,
                "t_biomass_tier_2": self.residue_availability_t2_wo,
                "agb_rate_default": self.agb_rate_wo_default.value,
                "agb_rate_tier_2": self.agb_rate_t2_wo,
                "agb_maximum_c": self.agb_max_wo_default.value,
                "bgb_rate_default": self.bgb_wo_default.value,
                "bgb_rate_tier_2": self.bgb_t2_wo,
                "soc_start_default": self.soc_start.value,
                "soc_end_default": self.soc_wo.value,
                "soc_start_tier_2": self.soc_t2_start,
                "soc_end_tier_2": self.soc_t2_wo,
                "fmg_start_default": self.fmg_start.value,
                "fmg_end_default": self.fmg_wo.value,
                "fmg_start_tier_2": self.module_start.fmg_t2_start,
                "fmg_end_tier_2": self.module_wo.fmg_t2_wo,
                "flu_start_default": self.flu_start.value,
                "flu_end_default": self.flu_wo.value,
                "flu_start_tier_2": self.module_start.flu_t2_start,
                "flu_end_tier_2": self.module_wo.flu_t2_wo,
                "fi_start_default": self.fi_start.value,
                "fi_end_default": self.fi_wo.value,
                "fi_start_tier_2": self.module_start.fi_t2_start,
                "fi_end_tier_2": self.module_wo.fi_t2_wo,
                "calculate_soc_som": self.calculate_soc_som_wo,
                "delay": self.activity.delay,
                "calculate_biomass": True,
                "agb_start_default": agb_start.value,
                "bgb_start_default": bgb_start.value,
                "agb_start_tier_2": None,  # NOTE: (17/12/2025) agb_t2_start is returned as agb_start in _compute_biomass_for_maturity, if necessary
                "bgb_start_tier_2": None,
                "agb_end_default": agb_end.value,
                "bgb_end_default": bgb_end.value,
                "agb_end_tier_2": self.module.agb_t2_wo,
                "bgb_end_tier_2": self.module.bgb_t2_wo,
                "end_module_has_growth": self.end_module_has_growth_wo,
                "hwp_woody_loss": self.hwp_woody_loss,
                "agb_maximum_c_tier_2": self.agb_max_t2_wo,
            }
            log.debug("Inputs wo: %s", self.inputs_wo)

            self.math_wo = MathPerennialCropland(**self.inputs_wo)
            self.math_wo.calculate_emissions()

        self.results_start_w = self.math_start_w.result if self.math_start_w else MathResult(self.activity.implementation_years, self.activity.capitalization_years, self.activity.delay)
        self.results_start_wo = self.math_start_wo.result if self.math_start_wo else MathResult(self.activity.implementation_years, self.activity.capitalization_years, self.activity.delay)
        self.results_w = self.math_w.result if self.math_w else MathResult(self.activity.implementation_years, self.activity.capitalization_years, self.activity.delay)
        self.results_wo = self.math_wo.result if self.math_wo else MathResult(self.activity.implementation_years, self.activity.capitalization_years, self.activity.delay)
        if PLOT_GRAPHS:
            self.results_start_w.plot_emissions_and_aggregate_by_activity("perennial_start_w")
            self.results_start_wo.plot_emissions_and_aggregate_by_activity("perennial_start_wo")
            self.results_w.plot_emissions_and_aggregate_by_activity("perennial_w")
            self.results_wo.plot_emissions_and_aggregate_by_activity("perennial_wo")

        results_tuple = (self.results_w + self.results_start_w, self.results_wo + self.results_start_wo)

        return results_tuple


class PerennialCroplandCalculator(PerennialCropCalculator):
    """
    Calculator for perennial cropping.
    """

    pass


class FloodedRiceSeasonCalculator(LandModuleCalculator):
    def __init__(self, input) -> None:
        super().__init__(input)

        self.module: FloodedRice | MinorSeasonFloodedRice

        self.efc_default: ipcc.RiceDefaultEmissionFactor = ipcc.RiceDefaultEmissionFactor()
        self.yield_default: ipcc.RiceYield = ipcc.RiceYield()
        self.sfw_start_default: ipcc.RiceSFW = ipcc.RiceSFW()
        self.sfw_w_default: ipcc.RiceSFW = ipcc.RiceSFW()
        self.sfw_wo_default: ipcc.RiceSFW = ipcc.RiceSFW()
        self.sfp_start_default: ipcc.RiceSFP = ipcc.RiceSFP()
        self.sfp_w_default: ipcc.RiceSFP = ipcc.RiceSFP()
        self.sfp_wo_default: ipcc.RiceSFP = ipcc.RiceSFP()
        self.sfo_start_default: ipcc.RiceSFO = ipcc.RiceSFO()
        self.sfo_w_default: ipcc.RiceSFO = ipcc.RiceSFO()
        self.sfo_wo_default: ipcc.RiceSFO = ipcc.RiceSFO()

        self.n_estimation_factor_default: ipcc.CropNitrousEstimationDefaultFactor = ipcc.CropNitrousEstimationDefaultFactor()
        self.burning_emission_factor_default: ipcc.BurningEmissionFactor = ipcc.BurningEmissionFactor()
        self.rice_cf_default: ipcc.FiresCombustionFactor = ipcc.FiresCombustionFactor()

        self.efi_start_default: DefaultValue = DefaultValue()
        self.efi_w_default: DefaultValue = DefaultValue()
        self.efi_wo_default: DefaultValue = DefaultValue()
        self.straw_burned_start_default: DefaultValue = DefaultValue()
        self.straw_burned_w_default: DefaultValue = DefaultValue()
        self.straw_burned_wo_default: DefaultValue = DefaultValue()

    def get_defaults(self, calculate=False) -> dict:
        super().get_defaults(calculate)

        module_for_checks = getattr(self.module, "parent", self.module)

        if module_for_checks.is_start():
            try:
                self.sfw_start_default = ipcc.RiceSFW.objects.get(water_management_type_after_cultivation=self.module.water_management_type_after_cultivation_start)
            except ipcc.RiceSFW.DoesNotExist:
                if self.module.sfw_t2_start is None:
                    raise Exception(f"RiceSFW for {self.module.water_management_type_after_cultivation_start} does not exist for start scenario. Please provide Tier 2 values.")

            try:
                self.sfp_start_default = ipcc.RiceSFP.objects.get(water_management_type_before_cultivation=self.module.water_management_type_before_cultivation_start)
            except ipcc.RiceSFP.DoesNotExist:
                if self.module.sfp_t2_start is None:
                    raise Exception(f"RiceSFP for {self.module.water_management_type_before_cultivation_start} does not exist for start scenario. Please provide Tier 2 values.")

            try:
                self.sfo_start_default = ipcc.RiceSFO.objects.get(organic_amendment_type=self.module.organic_amendment_type_start)
            except ipcc.RiceSFO.DoesNotExist:
                if self.module.sfo_t2_start is None:
                    raise Exception(f"RiceSFO for {self.module.organic_amendment_type_start} does not exist for start scenario. Please provide Tier 2 values.")

        if module_for_checks.is_with():
            try:
                self.sfw_w_default = ipcc.RiceSFW.objects.get(water_management_type_after_cultivation=self.module.water_management_type_after_cultivation_w)
            except ipcc.RiceSFW.DoesNotExist:
                if self.module.sfw_t2_w is None:
                    raise Exception(f"RiceSFW for {self.module.water_management_type_after_cultivation_w} does not exist for with scenario. Please provide Tier 2 values.")

            try:
                self.sfp_w_default = ipcc.RiceSFP.objects.get(water_management_type_before_cultivation=self.module.water_management_type_before_cultivation_w)
            except ipcc.RiceSFP.DoesNotExist:
                if self.module.sfp_t2_w is None:
                    raise Exception(f"RiceSFP for {self.module.water_management_type_before_cultivation_w} does not exist for with scenario. Please provide Tier 2 values.")

            try:
                self.sfo_w_default = ipcc.RiceSFO.objects.get(organic_amendment_type=self.module.organic_amendment_type_w)
            except ipcc.RiceSFO.DoesNotExist:
                if self.module.sfo_t2_w is None:
                    raise Exception(f"RiceSFO for {self.module.organic_amendment_type_w} does not exist for with scenario. Please provide Tier 2 values.")

        if module_for_checks.is_without():
            try:
                self.sfw_wo_default = ipcc.RiceSFW.objects.get(water_management_type_after_cultivation=self.module.water_management_type_after_cultivation_wo)
            except ipcc.RiceSFW.DoesNotExist:
                if self.module.sfw_t2_wo is None:
                    raise Exception(f"RiceSFW for {self.module.water_management_type_after_cultivation_wo} does not exist for without scenario. Please provide Tier 2 values.")

            try:
                self.sfp_wo_default = ipcc.RiceSFP.objects.get(water_management_type_before_cultivation=self.module.water_management_type_before_cultivation_wo)
            except ipcc.RiceSFP.DoesNotExist:
                if self.module.sfp_t2_wo is None:
                    raise Exception(f"RiceSFP for {self.module.water_management_type_before_cultivation_wo} does not exist for without scenario. Please provide Tier 2 values.")

            try:
                self.sfo_wo_default = ipcc.RiceSFO.objects.get(organic_amendment_type=self.module.organic_amendment_type_wo)
            except ipcc.RiceSFO.DoesNotExist:
                if self.module.sfo_t2_wo is None:
                    raise Exception(f"RiceSFO for {self.module.organic_amendment_type_wo} does not exist for without scenario. Please provide Tier 2 values.")

        if self.module.is_ready() and calculate:
            self.calculate()
            self.efi_start_default.value = getattr(self.math_start_w, "adjusted_daily_ef_methane_tier_2_default", 0) or getattr(self.math_start_wo, "adjusted_daily_ef_methane_tier_2_default", 0)
            self.efi_w_default.value = getattr(self.math_w, "adjusted_daily_ef_methane_tier_2_default", 0)
            self.efi_wo_default.value = getattr(self.math_wo, "adjusted_daily_ef_methane_tier_2_default", 0)
            self.straw_burned_start_default.value = getattr(self.math_start_w, "straw_tonnes_tier_2_default", 0) or getattr(self.math_start_wo, "straw_tonnes_tier_2_default", 0)
            self.straw_burned_w_default.value = getattr(self.math_w, "straw_tonnes_tier_2_default", 0)
            self.straw_burned_wo_default.value = getattr(self.math_wo, "straw_tonnes_tier_2_default", 0)
            self.sfo_start_default.value = getattr(self.math_start_w, "SFo_tier_2_default", 0) or getattr(self.math_start_wo, "SFo_tier_2_default", 0)
            self.sfo_w_default.value = getattr(self.math_w, "SFo_tier_2_default", 0)
            self.sfo_wo_default.value = getattr(self.math_wo, "SFo_tier_2_default", 0)

        try:
            self.efc_default = ipcc.RiceDefaultEmissionFactor.objects.get(continent=self.region)
        except ipcc.RiceDefaultEmissionFactor.DoesNotExist:
            missing_scenarios = utils.find_empty_scenarios(self.module, "efc_t2")
            if missing_scenarios:
                raise Exception(f"RiceDefaultEmissionFactor for {self.country.name} does not exist. Please provide Tier 2 values for scenarios: {', '.join(missing_scenarios)}")

        try:
            self.yield_default = ipcc.RiceYield.objects.get(continent=self.region)
        except ipcc.RiceYield.DoesNotExist:
            missing_scenarios = utils.find_empty_scenarios(self.module, "crop_yield_t2")
            if missing_scenarios:
                raise Exception(f"RiceYield for {self.country.name} does not exist. Please provide Tier 2 values for scenarios: {', '.join(missing_scenarios)}")

        lut_name_rice_flt = {"land_use_type__name": "Rice"}

        try:
            self.n_estimation_factor_default = ipcc.CropNitrousEstimationDefaultFactor.objects.get(**lut_name_rice_flt)
        except ipcc.CropNitrousEstimationDefaultFactor.DoesNotExist:
            missing_scenarios = utils.find_empty_scenarios(self.module, "rice_straw_t2")
            if missing_scenarios:
                raise Exception(f"Default nitrous estimation factor is not defined for rice. Please provide Tier 2 values for scenarios: {', '.join(missing_scenarios)}")

        self.burning_emission_factor_default = utils.get_or_raise(ipcc.BurningEmissionFactor, {"category__name": "Agricultural residues"}, "Burning emission factor is not defined for agricultural residues")
        self.rice_cf_default = utils.get_or_raise(ipcc.FiresCombustionFactor, lut_name_rice_flt, "Fires combustion factor is not defined for rice")

    def calculate(self, aggregate_by=BreakdownTypes.TOTAL) -> list[Result]:
        # If it's a minor season, use the parent module
        module_for_checks = getattr(self.module, "parent", self.module)
        is_minor_season = self.module.is_minor_season()

        if is_minor_season:
            self.module_start = self.module_w = self.module_wo = self.module.parent
            self.luc = self.module.parent.land_use_change
            if self.luc:
                self.module_start, self.module_w, self.module_wo = self.luc.get_modules()

        self.get_defaults()

        if module_for_checks.is_start():
            log.debug("Start")
            self.inputs_start_w = {
                "hectares_start": self.area,
                "hectares_end": 0,
                "EFc_ref": self.efc_default.value,
                "EFc_tier_2": self.module.efc_t2_start,
                "SFw_ref": self.sfw_start_default.value,
                "SFw_tier_2": self.module.sfw_t2_start,
                "SFp_ref": self.sfp_start_default.value,
                "SFp_tier_2": self.module.sfp_t2_start,
                "cfoa": self.sfo_start_default.value,
                "SFo_tier_2": self.module.sfo_t2_start,
                "adjusted_daily_ef_methane_tier_2": self.module.efi_t2_start,
                "yield_ref": self.yield_default.value,
                "yield_tier_2": self.module.crop_yield_t2_start,
                "rice_slope": self.n_estimation_factor_default.slope,
                "rice_intercept": self.n_estimation_factor_default.intercept,
                "straw_tonnes_tier_2": self.module.rice_straw_t2_start,
                "methane_ef": self.burning_emission_factor_default.ch4,
                "rice_cf": self.rice_cf_default.value,
                "nitrous_ef": self.burning_emission_factor_default.n2o,
                "nitrous_constant": self.project.gwp.n2o,
                "implementation_time": self.activity.implementation_years,
                "capitalization_time": self.activity.capitalization_years,
                "rate_type": self.change_rate.name,
                "methane_constant": self.project.gwp.ch4,
                "cultivation_period_ref": self.efc_default.cultivation_period,
                "cultivation_period_tier_2": self.module.cultivation_period_t2_start,
                "soc_start_default": self.soc_start.value,
                "soc_end_default": self.soc_w.value,
                "soc_start_tier_2": self.soc_t2_start,
                "soc_end_tier_2": self.soc_t2_w,
                "fmg_start_default": self.fmg_start.value,
                "fmg_end_default": self.fmg_w.value,
                "fmg_start_tier_2": self.module.fmg_t2_start,
                "fmg_end_tier_2": self.module.fmg_t2_w,
                "flu_start_default": self.flu_start.value,
                "flu_end_default": self.flu_w.value,
                "flu_start_tier_2": self.module.flu_t2_start,
                "flu_end_tier_2": self.module.flu_t2_w,
                "fi_start_default": self.fi_start.value,
                "fi_end_default": self.fi_w.value,
                "fi_start_tier_2": self.module.fi_t2_start,
                "fi_end_tier_2": self.module.fi_t2_w,
                "calculate_soc_som": self.calculate_soc_som_start_w,
                "straw_burnt": self.module.organic_amendment_type_start.name_en == "Straw Burnt",
                "delay": self.activity.delay,
                "ef_nitrous_som": self.som.value,
                "biomass_start_default": self.biomass_ef_start.value,
                "biomass_end_default": self.biomass_ef_w.value,
                "calculate_biomass": self.calculate_biomass_start_w,
                "biomass_start_tier_2": self.module_start.biomass_t2_start,
                "biomass_end_tier_2": self.module_w.biomass_t2_w,
                "is_minor_season": is_minor_season,
            }

            self.math_start_w = MathFloodedRice(**self.inputs_start_w)
            self.math_start_w.calculate_emissions()

            self.inputs_start_wo = {
                "hectares_start": self.area,
                "hectares_end": 0,
                "EFc_ref": self.efc_default.value,
                "EFc_tier_2": self.module.efc_t2_start,
                "SFw_ref": self.sfw_start_default.value,
                "SFw_tier_2": self.module.sfw_t2_start,
                "SFp_ref": self.sfp_start_default.value,
                "SFp_tier_2": self.module.sfp_t2_start,
                "cfoa": self.sfo_start_default.value,
                "SFo_tier_2": self.module.sfo_t2_start,
                "adjusted_daily_ef_methane_tier_2": self.module.efi_t2_start,
                "yield_ref": self.yield_default.value,
                "yield_tier_2": self.module.crop_yield_t2_start,
                "rice_slope": self.n_estimation_factor_default.slope,
                "rice_intercept": self.n_estimation_factor_default.intercept,
                "straw_tonnes_tier_2": self.module.rice_straw_t2_start,
                "methane_ef": self.burning_emission_factor_default.ch4,
                "rice_cf": self.rice_cf_default.value,
                "nitrous_ef": self.burning_emission_factor_default.n2o,
                "nitrous_constant": self.project.gwp.n2o,
                "implementation_time": self.activity.implementation_years,
                "capitalization_time": self.activity.capitalization_years,
                "rate_type": self.change_rate.name,
                "methane_constant": self.project.gwp.ch4,
                "cultivation_period_ref": self.efc_default.cultivation_period,
                "cultivation_period_tier_2": self.module.cultivation_period_t2_start,
                "soc_start_default": self.soc_start.value,
                "soc_end_default": self.soc_wo.value,
                "soc_start_tier_2": self.soc_t2_start,
                "soc_end_tier_2": self.soc_t2_wo,
                "fmg_start_default": self.fmg_start.value,
                "fmg_end_default": self.fmg_wo.value,
                "fmg_start_tier_2": self.module.fmg_t2_start,
                "fmg_end_tier_2": self.module.fmg_t2_wo,
                "flu_start_default": self.flu_start.value,
                "flu_end_default": self.flu_wo.value,
                "flu_start_tier_2": self.module.flu_t2_start,
                "flu_end_tier_2": self.module.flu_t2_wo,
                "fi_start_default": self.fi_start.value,
                "fi_end_default": self.fi_wo.value,
                "fi_start_tier_2": self.module.fi_t2_start,
                "fi_end_tier_2": self.module.fi_t2_wo,
                "calculate_soc_som": self.calculate_soc_som_start_wo,
                "straw_burnt": self.module.organic_amendment_type_start.name_en == "Straw Burnt",
                "delay": self.activity.delay,
                "ef_nitrous_som": self.som.value,
                "biomass_start_default": self.biomass_ef_start.value,
                "biomass_end_default": self.biomass_ef_wo.value,
                "calculate_biomass": self.calculate_biomass_start_wo,
                "biomass_start_tier_2": self.module_start.biomass_t2_start,
                "biomass_end_tier_2": self.module_wo.biomass_t2_wo,
                "is_minor_season": is_minor_season,
            }

            self.math_start_wo = MathFloodedRice(**self.inputs_start_wo)
            self.math_start_wo.calculate_emissions()

        if module_for_checks.is_with():
            self.inputs_w = {
                "hectares_start": 0,
                "hectares_end": self.area,
                "EFc_ref": self.efc_default.value,
                "EFc_tier_2": self.module.efc_t2_w,
                "SFw_ref": self.sfw_w_default.value,
                "SFw_tier_2": self.module.sfw_t2_w,
                "SFp_ref": self.sfp_w_default.value,
                "SFp_tier_2": self.module.sfp_t2_w,
                "cfoa": self.sfo_w_default.value,
                "SFo_tier_2": self.module.sfo_t2_w,
                "adjusted_daily_ef_methane_tier_2": self.module.efi_t2_w,
                "yield_ref": self.yield_default.value,
                "yield_tier_2": self.module.crop_yield_t2_w,
                "rice_slope": self.n_estimation_factor_default.slope,
                "rice_intercept": self.n_estimation_factor_default.intercept,
                "straw_tonnes_tier_2": self.module.rice_straw_t2_w,
                "methane_ef": self.burning_emission_factor_default.ch4,
                "rice_cf": self.rice_cf_default.value,
                "nitrous_ef": self.burning_emission_factor_default.n2o,
                "nitrous_constant": self.project.gwp.n2o,
                "implementation_time": self.activity.implementation_years,
                "capitalization_time": self.activity.capitalization_years,
                "rate_type": self.change_rate.name,
                "methane_constant": self.project.gwp.ch4,
                "cultivation_period_ref": self.efc_default.cultivation_period,
                "cultivation_period_tier_2": self.module.cultivation_period_t2_w,
                "soc_start_default": self.soc_start.value,
                "soc_end_default": self.soc_w.value,
                "soc_start_tier_2": self.soc_t2_start,
                "soc_end_tier_2": self.soc_t2_w,
                "fmg_start_default": self.fmg_start.value,
                "fmg_end_default": self.fmg_w.value,
                "fmg_start_tier_2": self.module.fmg_t2_start,
                "fmg_end_tier_2": self.module.fmg_t2_w,
                "flu_start_default": self.flu_start.value,
                "flu_end_default": self.flu_w.value,
                "flu_start_tier_2": self.module.flu_t2_start,
                "flu_end_tier_2": self.module.flu_t2_w,
                "fi_start_default": self.fi_start.value,
                "fi_end_default": self.fi_w.value,
                "fi_start_tier_2": self.module.fi_t2_start,
                "fi_end_tier_2": self.module.fi_t2_w,
                "calculate_soc_som": self.calculate_soc_som_w,
                "straw_burnt": self.module.organic_amendment_type_w.name_en == "Straw Burnt",
                "delay": self.activity.delay,
                "ef_nitrous_som": self.som.value,
                "calculate_biomass": self.calculate_biomass_w,
                "biomass_start_default": self.biomass_ef_start.value,
                "biomass_end_default": self.biomass_ef_w.value,
                "biomass_start_tier_2": self.module_start.biomass_t2_start,
                "biomass_end_tier_2": self.module_w.biomass_t2_w,
                "is_minor_season": is_minor_season,
            }

            self.math_w = MathFloodedRice(**self.inputs_w)
            self.math_w.calculate_emissions()

        if module_for_checks.is_without():
            self.inputs_wo = {
                "hectares_start": 0,
                "hectares_end": self.area,
                "EFc_ref": self.efc_default.value,
                "EFc_tier_2": self.module.efc_t2_wo,
                "SFw_ref": self.sfw_wo_default.value,
                "SFw_tier_2": self.module.sfw_t2_wo,
                "SFp_ref": self.sfp_wo_default.value,
                "SFp_tier_2": self.module.sfp_t2_wo,
                "cfoa": self.sfo_wo_default.value,
                "SFo_tier_2": self.module.sfo_t2_wo,
                "adjusted_daily_ef_methane_tier_2": self.module.efi_t2_wo,
                "yield_ref": self.yield_default.value,
                "yield_tier_2": self.module.crop_yield_t2_wo,
                "rice_slope": self.n_estimation_factor_default.slope,
                "rice_intercept": self.n_estimation_factor_default.intercept,
                "straw_tonnes_tier_2": self.module.rice_straw_t2_wo,
                "methane_ef": self.burning_emission_factor_default.ch4,
                "rice_cf": self.rice_cf_default.value,
                "nitrous_ef": self.burning_emission_factor_default.n2o,
                "nitrous_constant": self.project.gwp.n2o,
                "implementation_time": self.activity.implementation_years,
                "capitalization_time": self.activity.capitalization_years,
                "rate_type": self.change_rate.name,
                "methane_constant": self.project.gwp.ch4,
                "cultivation_period_ref": self.efc_default.cultivation_period,
                "cultivation_period_tier_2": self.module.cultivation_period_t2_wo,
                "soc_start_default": self.soc_start.value,
                "soc_end_default": self.soc_wo.value,
                "soc_start_tier_2": self.soc_t2_start,
                "soc_end_tier_2": self.soc_t2_wo,
                "fmg_start_default": self.fmg_start.value,
                "fmg_end_default": self.fmg_wo.value,
                "fmg_start_tier_2": self.module.fmg_t2_start,
                "fmg_end_tier_2": self.module.fmg_t2_wo,
                "flu_start_default": self.flu_start.value,
                "flu_end_default": self.flu_wo.value,
                "flu_start_tier_2": self.module.flu_t2_start,
                "flu_end_tier_2": self.module.flu_t2_wo,
                "fi_start_default": self.fi_start.value,
                "fi_end_default": self.fi_wo.value,
                "fi_start_tier_2": self.module.fi_t2_start,
                "fi_end_tier_2": self.module.fi_t2_wo,
                "calculate_soc_som": self.calculate_soc_som_wo,
                "straw_burnt": self.module.organic_amendment_type_wo.name_en == "Straw Burnt",
                "delay": self.activity.delay,
                "ef_nitrous_som": self.som.value,
                "calculate_biomass": self.calculate_biomass_wo,
                "biomass_start_default": self.biomass_ef_start.value,
                "biomass_end_default": self.biomass_ef_wo.value,
                "biomass_start_tier_2": self.module_start.get_biomass_t2(utils.ScenarioTypes.START),
                "biomass_end_tier_2": self.module_wo.get_biomass_t2(utils.ScenarioTypes.WITHOUT),
                "is_minor_season": is_minor_season,
            }

            self.math_wo = MathFloodedRice(**self.inputs_wo)
            self.math_wo.calculate_emissions()

        self.results_start_w = self.math_start_w.result if self.math_start_w else MathResult(self.activity.implementation_years, self.activity.capitalization_years, self.activity.delay)
        self.results_start_wo = self.math_start_wo.result if self.math_start_wo else MathResult(self.activity.implementation_years, self.activity.capitalization_years, self.activity.delay)
        self.results_w = self.math_w.result if self.math_w else MathResult(self.activity.implementation_years, self.activity.capitalization_years, self.activity.delay)
        self.results_wo = self.math_wo.result if self.math_wo else MathResult(self.activity.implementation_years, self.activity.capitalization_years, self.activity.delay)

        if PLOT_GRAPHS:
            self.results_start_w.plot_emissions_and_aggregate_by_activity("flooded_rice_start_w")
            self.results_start_wo.plot_emissions_and_aggregate_by_activity("flooded_rice_start_wo")
            self.results_w.plot_emissions_and_aggregate_by_activity("flooded_rice_w")
            self.results_wo.plot_emissions_and_aggregate_by_activity("flooded_rice_wo")

        results_tuple = (self.results_w + self.results_start_w, self.results_wo + self.results_start_wo)

        return results_tuple


class FloodedRiceCalculator(BaseCalculator):
    """
    Calculator for flooded rice.
    """

    def calculate(self) -> Result:
        module: FloodedRice = self.data
        self._reset_entry_calculators()
        self.results_w = MathResult(self.activity.implementation_years, self.activity.capitalization_years, self.activity.delay)
        self.results_wo = MathResult(self.activity.implementation_years, self.activity.capitalization_years, self.activity.delay)

        # Seasons are tracked so that their inventories roll up into this calculator's (see BaseCalculator.inventory).
        r_w, r_wo = self._track_entry_calculator(FloodedRiceSeasonCalculator, module).calculate()

        self.results_w += r_w
        self.results_wo += r_wo

        # Reverse-relation managers raise on unsaved FloodedRice instances
        # ("FloodedRice instance needs to have a primary key value before
        # this relationship can be used"). The permutation runner builds
        # FloodedRice unsaved to skip DB writes — with no pk there are no
        # related MinorSeasonFloodedRice rows to sum either.
        minor_seasons: list[MinorSeasonFloodedRice] = (
            list(module.minor_seasons.all()) if module.pk else []
        )

        if any([not season.is_ready() for season in minor_seasons]):
            raise Exception("At least one minor season is not ready")

        for season in minor_seasons:
            season: MinorSeasonFloodedRice
            r_w, r_wo = self._track_entry_calculator(FloodedRiceSeasonCalculator, season).calculate()
            self.results_w += r_w
            self.results_wo += r_wo

        return (self.results_w, self.results_wo)

    def get_defaults(self, calculate=False) -> dict:
        FloodedRiceSeasonCalculator(self.module).get_defaults(calculate=calculate)


class MinorSeasonFloodedRiceCalculator(FloodedRiceSeasonCalculator):
    pass


class GrasslandCalculator(LandModuleCalculator):
    """
    Calculator for grassland.
    """

    def __init__(self, input) -> None:
        super().__init__(input)

        self.ef: SimpleNamespace | ipcc.BurningEmissionFactor = SimpleNamespace(value=0)
        self.biomass: SimpleNamespace | ipcc.GrasslandBiomass = SimpleNamespace(value=0)
        self.cf: SimpleNamespace | ApplicationParameter = SimpleNamespace(value=0)

    def get_defaults(self, calculate=False):
        super().get_defaults(calculate)

        module: Grassland = self.data
        self.module = module

        self.ef = utils.get_or_raise(ipcc.BurningEmissionFactor, {"category__name": "Savanna and grassland"}, "Burning emission factor for savanna and grassland does not exist")

        self.biomass = ipcc.GrasslandBiomass.objects.filter(climate=self.climate, moisture=self.moisture).first()
        if self.biomass is None or self.biomass.agb_t_c_ha is None:
            # NOTE: Right now this is the only check that's needed, as BGB is not used in the calculations
            missing_scenarios = utils.find_empty_scenarios(module, "agb_t2")
            if missing_scenarios:
                raise Exception(f"AGB for {self.climate} climate and {self.moisture} moisture does not exist. Please provide Tier 2 values for scenarios: {', '.join(missing_scenarios)}")

        try:
            self.cf = ApplicationParameter.objects.get(name="default_combustion_factor")
        except ApplicationParameter.DoesNotExist:
            missing_scenarios = utils.find_empty_scenarios(module, "combustion_factor_t2")
            if missing_scenarios:
                raise Exception(f"Default combustion factor does not exist. Please provide Tier 2 values for scenarios: {', '.join(missing_scenarios)}")

    def calculate(self) -> list[Result]:
        """
        Calculate emissions for a single Grassland module.
        """
        log.debug("START GrasslandCalculator.calculate")

        module: Grassland = self.module
        activity: Activity = module.activity
        project: Project = activity.project

        self.get_defaults()

        if module.is_start():
            log.debug("Start")
            self.inputs_start_w = {
                "hectares_start": self.area,
                "hectares_end": 0,
                "implementation_time": self.activity.implementation_years,
                "capitalization_time": self.activity.capitalization_years,
                "rate_type": self.change_rate.name,
                "nitrous_constant": project.gwp.n2o,
                "methane_constant": project.gwp.ch4,
                "fire_interval": module.fire_periodicity_start,
                "fire_used": module.is_fire_used_start,
                "methane_ef": self.ef.ch4,
                "nitrous_ef": self.ef.n2o,
                "agb_ref": self.biomass.agb_t_c_ha,
                "agb_tier_2": module.agb_t2_start,
                "cf_ref": self.cf.value,
                "cf_tier_2": module.combustion_factor_t2_start,
                "soc_start_default": self.soc_start.value,
                "soc_end_default": self.soc_w.value,
                "soc_start_tier_2": self.soc_t2_start,
                "soc_end_tier_2": self.soc_t2_w,
                "calculate_soc_som": self.calculate_soc_som_start_w,
                "fmg_start_default": self.fmg_start.value,
                "fmg_end_default": self.fmg_w.value,
                "fmg_start_tier_2": module.fmg_t2_start,
                "fmg_end_tier_2": module.fmg_t2_w,
                "flu_start_default": self.flu_start.value,
                "flu_end_default": self.flu_w.value,
                "flu_start_tier_2": module.flu_t2_start,
                "flu_end_tier_2": module.flu_t2_w,
                "fi_start_default": self.fi_start.value,
                "fi_end_default": self.fi_w.value,
                "fi_start_tier_2": module.fi_t2_start,
                "fi_end_tier_2": module.fi_t2_w,
                "delay": self.activity.delay,
                "ef_nitrous_som": self.som.value,
                "biomass_start_default": self.biomass_ef_start.value,
                "biomass_end_default": self.biomass_ef_w.value,
                "calculate_biomass": self.calculate_biomass_start_w,
                "biomass_start_tier_2": self.module_start.biomass_t2_start,
                "biomass_end_tier_2": self.module_w.biomass_t2_w,
                "fire_impact": module.fire_impact_start,
            }

            log.debug("Inputs start w: %s", self.inputs_start_w)

            self.math_start_w = MathGrassland(**self.inputs_start_w)
            self.math_start_w.calculate_emissions()

            self.inputs_start_wo = {
                "hectares_start": self.area,
                "hectares_end": 0,
                "implementation_time": self.activity.implementation_years,
                "capitalization_time": self.activity.capitalization_years,
                "rate_type": self.change_rate.name,
                "nitrous_constant": project.gwp.n2o,
                "methane_constant": project.gwp.ch4,
                "fire_interval": module.fire_periodicity_start,
                "fire_used": module.is_fire_used_start,
                "methane_ef": self.ef.ch4,
                "nitrous_ef": self.ef.n2o,
                "agb_ref": self.biomass.agb_t_c_ha,
                "agb_tier_2": module.agb_t2_start,
                "cf_ref": self.cf.value,
                "cf_tier_2": module.combustion_factor_t2_start,
                "soc_start_default": self.soc_start.value,
                "soc_end_default": self.soc_wo.value,
                "soc_start_tier_2": self.soc_t2_start,
                "soc_end_tier_2": self.soc_t2_wo,
                "calculate_soc_som": self.calculate_soc_som_start_wo,
                "fmg_start_default": self.fmg_start.value,
                "fmg_end_default": self.fmg_wo.value,
                "fmg_start_tier_2": module.fmg_t2_start,
                "fmg_end_tier_2": module.fmg_t2_wo,
                "flu_start_default": self.flu_start.value,
                "flu_end_default": self.flu_wo.value,
                "flu_start_tier_2": module.flu_t2_start,
                "flu_end_tier_2": module.flu_t2_wo,
                "fi_start_default": self.fi_start.value,
                "fi_end_default": self.fi_wo.value,
                "fi_start_tier_2": module.fi_t2_start,
                "fi_end_tier_2": module.fi_t2_wo,
                "delay": self.activity.delay,
                "ef_nitrous_som": self.som.value,
                "biomass_start_default": self.biomass_ef_start.value,
                "biomass_end_default": self.biomass_ef_wo.value,
                "calculate_biomass": self.calculate_biomass_start_wo,
                "biomass_start_tier_2": self.module_start.biomass_t2_start,
                "biomass_end_tier_2": self.module_wo.biomass_t2_wo,
                "fire_impact": module.fire_impact_start,
            }

            log.debug("Inputs start wo: %s", self.inputs_start_wo)

            self.math_start_wo = MathGrassland(**self.inputs_start_wo)
            self.math_start_wo.calculate_emissions()

        if module.is_with():
            log.debug("With")

            self.inputs_w = {
                "hectares_start": 0,
                "hectares_end": self.area,
                "implementation_time": self.activity.implementation_years,
                "capitalization_time": self.activity.capitalization_years,
                "rate_type": self.change_rate.name,
                "nitrous_constant": project.gwp.n2o,
                "methane_constant": project.gwp.ch4,
                "fire_interval": module.fire_periodicity_w,
                "fire_used": module.is_fire_used_w,
                "methane_ef": self.ef.ch4,
                "nitrous_ef": self.ef.n2o,
                "agb_ref": self.biomass.agb_t_c_ha,
                "agb_tier_2": module.agb_t2_w,
                "cf_ref": self.cf.value,
                "cf_tier_2": module.combustion_factor_t2_w,
                "soc_start_default": self.soc_start.value,
                "soc_end_default": self.soc_w.value,
                "soc_start_tier_2": self.soc_t2_start,
                "soc_end_tier_2": self.soc_t2_w,
                "calculate_soc_som": self.calculate_soc_som_w,
                "fmg_start_default": self.fmg_start.value,
                "fmg_end_default": self.fmg_w.value,
                "fmg_start_tier_2": module.fmg_t2_start,
                "fmg_end_tier_2": module.fmg_t2_w,
                "flu_start_default": self.flu_start.value,
                "flu_end_default": self.flu_w.value,
                "flu_start_tier_2": module.flu_t2_start,
                "flu_end_tier_2": module.flu_t2_w,
                "fi_start_default": self.fi_start.value,
                "fi_end_default": self.fi_w.value,
                "fi_start_tier_2": module.fi_t2_start,
                "fi_end_tier_2": module.fi_t2_w,
                "delay": self.activity.delay,
                "ef_nitrous_som": self.som.value,
                "calculate_biomass": self.calculate_biomass_w,
                "biomass_start_default": self.biomass_ef_start.value,
                "biomass_end_default": self.biomass_ef_w.value,
                "biomass_start_tier_2": self.module_start.biomass_t2_start,
                "biomass_end_tier_2": self.module_w.biomass_t2_w,
                "fire_impact": module.fire_impact_w,
            }

            log.debug("Inputs w: %s", self.inputs_w)

            self.math_w = MathGrassland(**self.inputs_w)
            self.math_w.calculate_emissions()

        if module.is_without():
            log.debug("Without")

            self.inputs_wo = {
                "hectares_start": 0,
                "hectares_end": self.area,
                "implementation_time": self.activity.implementation_years,
                "capitalization_time": self.activity.capitalization_years,
                "rate_type": self.change_rate.name,
                "nitrous_constant": project.gwp.n2o,
                "methane_constant": project.gwp.ch4,
                "fire_interval": module.fire_periodicity_wo,
                "fire_used": module.is_fire_used_wo,
                "methane_ef": self.ef.ch4,
                "nitrous_ef": self.ef.n2o,
                "agb_ref": self.biomass.agb_t_c_ha,
                "agb_tier_2": module.agb_t2_wo,
                "cf_ref": self.cf.value,
                "cf_tier_2": module.combustion_factor_t2_wo,
                "soc_start_default": self.soc_start.value,
                "soc_end_default": self.soc_wo.value,
                "soc_start_tier_2": self.soc_t2_start,
                "soc_end_tier_2": self.soc_t2_wo,
                "calculate_soc_som": self.calculate_soc_som_wo,
                "fmg_start_default": self.fmg_start.value,
                "fmg_end_default": self.fmg_wo.value,
                "fmg_start_tier_2": module.fmg_t2_start,
                "fmg_end_tier_2": module.fmg_t2_wo,
                "flu_start_default": self.flu_start.value,
                "flu_end_default": self.flu_wo.value,
                "flu_start_tier_2": module.flu_t2_start,
                "flu_end_tier_2": module.flu_t2_wo,
                "fi_start_default": self.fi_start.value,
                "fi_end_default": self.fi_wo.value,
                "fi_start_tier_2": module.fi_t2_start,
                "fi_end_tier_2": module.fi_t2_wo,
                "delay": self.activity.delay,
                "ef_nitrous_som": self.som.value,
                "calculate_biomass": self.calculate_biomass_wo,
                "biomass_start_default": self.biomass_ef_start.value,
                "biomass_end_default": self.biomass_ef_wo.value,
                "biomass_start_tier_2": self.module_start.biomass_t2_start,
                "biomass_end_tier_2": self.module_wo.biomass_t2_wo,
                "fire_impact": module.fire_impact_wo,
            }

            log.debug("Inputs wo: %s", self.inputs_wo)

            self.math_wo = MathGrassland(**self.inputs_wo)
            self.math_wo.calculate_emissions()

        self.results_start_w = self.math_start_w.result if self.math_start_w else MathResult(self.activity.implementation_years, self.activity.capitalization_years, self.activity.delay)
        self.results_start_wo = self.math_start_wo.result if self.math_start_wo else MathResult(self.activity.implementation_years, self.activity.capitalization_years, self.activity.delay)
        self.results_w = self.math_w.result if self.math_w else MathResult(self.activity.implementation_years, self.activity.capitalization_years, self.activity.delay)
        self.results_wo = self.math_wo.result if self.math_wo else MathResult(self.activity.implementation_years, self.activity.capitalization_years, self.activity.delay)

        if PLOT_GRAPHS:
            self.results_start_w.plot_emissions_and_aggregate_by_activity("grassland_start_w")
            self.results_start_wo.plot_emissions_and_aggregate_by_activity("grassland_start_wo")
            self.results_w.plot_emissions_and_aggregate_by_activity("grassland_w")
            self.results_wo.plot_emissions_and_aggregate_by_activity("grassland_wo")

        log.debug("END GrasslandCalculator.calculate")
        return (self.results_w + self.results_start_w, self.results_wo + self.results_start_wo)


def _resolve_electricity_emission_ef(electricity_emission: "ipcc.ElectricityEmission", ef_source) -> float:
    if ef_source is None or ef_source.name == ef_source.__class__.OPERATING_MARGIN:
        return electricity_emission.operating_margin
    return electricity_emission.combined_margin


class SmallFisheryCalculator(BaseCalculator):
    """
    Calculator for small fishery.
    """

    def __init__(self, input) -> None:
        super().__init__(input)

        self.module: SmallFishery

        self.energy_ef_default: ipcc.EnergyDefaultEmissionFactor = None
        self.energy_ef_default_co2: float = 0
        self.energy_ef_default_ch4: float = 0
        self.energy_ef_default_n2o: float = 0
        self.electricity_ef: ipcc.ElectricityEmission = None
        self.electricity_ef_value: float = 0
        self.lost_refrigerant_default: float = 0
        self.tonnes_ice_default: float = 0
        self.kw_tonnes: float = 0

        self.fui_start: ipcc.SmallFisheryFUI = None
        self.fui_w: ipcc.SmallFisheryFUI = None
        self.fui_wo: ipcc.SmallFisheryFUI = None

        self.refrigerant_type_default: RefrigerantType = RefrigerantType.objects.get(name="HCFC-22 (R22)")
        self.refrigerant_gwp_ef: ipcc.ValueChainRefrigerantEmissionFactor = None

        self.relevant_scenarios = self.module.get_relevant_scenarios()

    def get_defaults(self, calculate=False) -> dict:
        super().get_defaults(calculate)

        try:
            self.energy_ef_default = ipcc.EnergyDefaultEmissionFactor.objects.filter(fuel_type__fuel_use_type__name__icontains="Off-Road").all()
            if not self.energy_ef_default:
                raise ipcc.EnergyDefaultEmissionFactor.DoesNotExist

            # Average of all default emission factors for gasoil/diesel
            self.energy_ef_default_co2 = sum([ef.co2 for ef in self.energy_ef_default]) / len(self.energy_ef_default)
            self.energy_ef_default_ch4 = sum([ef.ch4 for ef in self.energy_ef_default]) / len(self.energy_ef_default)
            self.energy_ef_default_n2o = sum([ef.n2o for ef in self.energy_ef_default]) / len(self.energy_ef_default)
        except ipcc.EnergyDefaultEmissionFactor.DoesNotExist:
            raise ValueError("Default emission factors for off-road diesel do not exist")

        try:
            self.lost_refrigerant_default = ApplicationParameter.objects.get(name="small_fishery_lost_refrigerant_default").value
        except ApplicationParameter.DoesNotExist:
            missing_scenarios = utils.find_empty_scenarios(self.module, "refrigerant_lost_per_tonne_t2")
            if missing_scenarios:
                raise ValueError(f"Default lost refrigerant does not exist. Please provide a tier 2 value for lost refrigerant for scenarios: {', '.join(missing_scenarios)}")

        try:
            self.tonnes_ice_default = ApplicationParameter.objects.get(name="small_fishery_tonnes_ice_default").value
        except ApplicationParameter.DoesNotExist:
            missing_scenarios = utils.find_empty_scenarios(self.module, "tonnes_of_ice_t2")
            if missing_scenarios:
                raise ValueError(f"Default tonnes of ice does not exist. Please provide a tier 2 value for tonnes of ice for scenarios: {', '.join(missing_scenarios)}")

        try:
            self.kw_tonnes = ApplicationParameter.objects.get(name="small_fishery_kw_tonnes").value
        except ApplicationParameter.DoesNotExist:
            missing_scenarios = utils.find_empty_scenarios(self.module, "inshore_ice_production_kwh_per_tonne_t2")
            if missing_scenarios:
                raise ValueError(f"Default kw per tonne does not exist. Please provide a tier 2 value for kw per tonne for scenarios: {', '.join(missing_scenarios)}")

        try:
            self.fui_start = ipcc.SmallFisheryFUI.objects.get_value_or_average(fishery_type=self.module.fishery_type, gear_type=self.module.gear_type_start)
        except ipcc.SmallFisheryFUI.DoesNotExist:
            if self.module.fui_t2_start is None:
                raise ValueError("Default FUI does not exist. Please provide a tier 2 value for FUI for the relevant scenarios.")

        try:
            self.fui_w = ipcc.SmallFisheryFUI.objects.get_value_or_average(fishery_type=self.module.fishery_type, gear_type=self.module.gear_type_w)
        except ipcc.SmallFisheryFUI.DoesNotExist:
            if self.module.fui_t2_w is None:
                raise ValueError("Default FUI does not exist. Please provide a tier 2 value for FUI for the relevant scenarios.")

        try:
            self.fui_wo = ipcc.SmallFisheryFUI.objects.get_value_or_average(fishery_type=self.module.fishery_type, gear_type=self.module.gear_type_wo)
        except ipcc.SmallFisheryFUI.DoesNotExist:
            if self.module.fui_t2_wo is None:
                raise ValueError("Default FUI does not exist. Please provide a tier 2 value for FUI for the relevant scenarios.")

        try:
            self.electricity_ef = ipcc.ElectricityEmission.objects.get(country=self.country)
            self.electricity_ef_value = _resolve_electricity_emission_ef(self.electricity_ef, self.module.ef_source)
        except ipcc.ElectricityEmission.DoesNotExist:
            raise ValueError(f"Electricity emission for {self.country.name} does not exist")

        try:
            self.refrigerant_gwp_ef = ipcc.ValueChainRefrigerantEmissionFactor.objects.get(refrigerant_type=self.refrigerant_type_default, gwp=self.project.gw_potential)
        except ipcc.ValueChainRefrigerantEmissionFactor.DoesNotExist:
            raise ValueError(f"Refrigerant emission factor for {self.refrigerant_type_default.name} and {self.project.gw_potential.name} does not exist")

    def calculate(self) -> list[Result]:
        """
        Calculate emissions for a single SmallFishery module.
        """
        log.debug("START SmallFisheryCalculator.calculate")

        self.get_defaults()

        if self.module.is_with():
            log.debug("IS WITH")
            self.inputs_w = {
                "implementation_time": self.activity.implementation_years,
                "capitalization_time": self.activity.capitalization_years,
                "rate_type": self.change_rate.name,
                "catch_start": self.module.total_catch_yr_start,
                "catch_end": self.module.total_catch_yr_w,
                "ef_diesel_default_co2": self.energy_ef_default_co2,
                "ef_diesel_co2_start_tier_2": self.module.energy_ef_co2_t2_start,
                "ef_diesel_co2_end_tier_2": self.module.energy_ef_co2_t2_w,
                "ef_diesel_default_n2o": self.energy_ef_default_n2o,
                "ef_diesel_n2o_start_tier_2": self.module.energy_ef_n2o_t2_start,
                "ef_diesel_n2o_end_tier_2": self.module.energy_ef_n2o_t2_w,
                "ef_diesel_default_ch4": self.energy_ef_default_ch4,
                "ef_diesel_ch4_start_tier_2": self.module.energy_ef_ch4_t2_start,
                "ef_diesel_ch4_end_tier_2": self.module.energy_ef_ch4_t2_w,
                "fui_default_start": self.fui_start,
                "fui_default_end": self.fui_w,
                "fui_start_tier_2": self.module.fui_t2_start,
                "fui_end_tier_2": self.module.fui_t2_w,
                "gwp_refrigerant_default": self.refrigerant_gwp_ef.value,
                "gwp_refrigerant_start_tier_2": self.module.refrigerant_gwp_t2_start,
                "gwp_refrigerant_end_tier_2": self.module.refrigerant_gwp_t2_w,
                "quantity_lost_refrigerant_default": self.lost_refrigerant_default,
                "quantity_lost_refrigerant_start_tier_2": self.module.refrigerant_lost_per_tonne_t2_start,
                "quantity_lost_refrigerant_end_tier_2": self.module.refrigerant_lost_per_tonne_t2_w,
                "percentage_refrigerant_start": self.module.refrigerant_pc_start,
                "percentage_refrigerant_end": self.module.refrigerant_pc_w,
                "tonnes_ice_default": self.tonnes_ice_default,
                "tonnes_ice_start_tier_2": self.module.tonnes_of_ice_t2_start,
                "tonnes_ice_end_tier_2": self.module.tonnes_of_ice_t2_w,
                "kwh_ice_per_tonne_default": self.kw_tonnes,
                "kwh_ice_per_tonne_start_tier_2": self.module.inshore_ice_production_kwh_per_tonne_t2_start,
                "kwh_ice_per_tonne_end_tier_2": self.module.inshore_ice_production_kwh_per_tonne_t2_w,
                "operating_margin": self.electricity_ef_value,
                "percentage_ice_start": self.module.ice_preserved_catch_pc_start,
                "percentage_ice_end": self.module.ice_preserved_catch_pc_w,
                "delay": self.activity.delay,
            }
            log.debug("Inputs with: %s", self.inputs_w)

            self.math_w = MathFishery(**self.inputs_w)
            self.math_w.calculate_emissions()

        if self.module.is_without():
            log.debug("IS WITHOUT")
            self.inputs_wo = {
                "implementation_time": self.activity.implementation_years,
                "capitalization_time": self.activity.capitalization_years,
                "rate_type": self.change_rate.name,
                "catch_start": self.module.total_catch_yr_start,
                "catch_end": self.module.total_catch_yr_wo,
                "ef_diesel_default_co2": self.energy_ef_default_co2,
                "ef_diesel_co2_start_tier_2": self.module.energy_ef_co2_t2_start,
                "ef_diesel_co2_end_tier_2": self.module.energy_ef_co2_t2_wo,
                "ef_diesel_default_n2o": self.energy_ef_default_n2o,
                "ef_diesel_n2o_start_tier_2": self.module.energy_ef_n2o_t2_start,
                "ef_diesel_n2o_end_tier_2": self.module.energy_ef_n2o_t2_wo,
                "ef_diesel_default_ch4": self.energy_ef_default_ch4,
                "ef_diesel_ch4_start_tier_2": self.module.energy_ef_ch4_t2_start,
                "ef_diesel_ch4_end_tier_2": self.module.energy_ef_ch4_t2_wo,
                "fui_default_start": self.fui_start,
                "fui_default_end": self.fui_wo,
                "fui_start_tier_2": self.module.fui_t2_start,
                "fui_end_tier_2": self.module.fui_t2_wo,
                "gwp_refrigerant_default": self.refrigerant_gwp_ef.value,
                "gwp_refrigerant_start_tier_2": self.module.refrigerant_gwp_t2_start,
                "gwp_refrigerant_end_tier_2": self.module.refrigerant_gwp_t2_wo,
                "quantity_lost_refrigerant_default": self.lost_refrigerant_default,
                "quantity_lost_refrigerant_start_tier_2": self.module.refrigerant_lost_per_tonne_t2_start,
                "quantity_lost_refrigerant_end_tier_2": self.module.refrigerant_lost_per_tonne_t2_wo,
                "percentage_refrigerant_start": self.module.refrigerant_pc_start,
                "percentage_refrigerant_end": self.module.refrigerant_pc_wo,
                "tonnes_ice_default": self.tonnes_ice_default,
                "tonnes_ice_start_tier_2": self.module.tonnes_of_ice_t2_start,
                "tonnes_ice_end_tier_2": self.module.tonnes_of_ice_t2_wo,
                "kwh_ice_per_tonne_default": self.kw_tonnes,
                "kwh_ice_per_tonne_start_tier_2": self.module.inshore_ice_production_kwh_per_tonne_t2_start,
                "kwh_ice_per_tonne_end_tier_2": self.module.inshore_ice_production_kwh_per_tonne_t2_wo,
                "operating_margin": self.electricity_ef_value,
                "percentage_ice_start": self.module.ice_preserved_catch_pc_start,
                "percentage_ice_end": self.module.ice_preserved_catch_pc_wo,
                "delay": self.activity.delay,
            }
            log.debug("Inputs without: %s", self.inputs_wo)

            self.math_wo = MathFishery(**self.inputs_wo)
            self.math_wo.calculate_emissions()

        self.results_w = self.math_w.result if self.math_w else MathResult(self.activity.implementation_years, self.activity.capitalization_years, self.activity.delay)
        self.results_wo = self.math_wo.result if self.math_wo else MathResult(self.activity.implementation_years, self.activity.capitalization_years, self.activity.delay)

        if PLOT_GRAPHS:
            self.results_w.plot_emissions_and_aggregate_by_activity("small_fishery_w")
            self.results_wo.plot_emissions_and_aggregate_by_activity("small_fishery_wo")

        log.debug("END SmallFisheryCalculator.calculate")
        return (self.results_w, self.results_wo)


class LargeFisheryCalculator(BaseCalculator):
    """
    Calculator for large fishery.
    """

    def __init__(self, input) -> None:
        super().__init__(input)

        self.module: LargeFishery

        self.energy_ef_default: ipcc.EnergyDefaultEmissionFactor = None
        self.energy_ef_default_co2: float = 0
        self.energy_ef_default_ch4: float = 0
        self.energy_ef_default_n2o: float = 0
        self.fui_default_start: ipcc.LargeFisheryFUI = None
        self.fui_default_w: ipcc.LargeFisheryFUI = None
        self.fui_default_wo: ipcc.LargeFisheryFUI = None
        self.lost_refrigerant_default: float = 0
        self.tonnes_ice_default: float = 0
        self.kw_tonnes: float = 0
        self.electricity_ef: ipcc.ElectricityEmission = None
        self.electricity_ef_value: float = 0
        self.refrigerant_type_default: RefrigerantType = RefrigerantType.objects.get(name="HCFC-22 (R22)")
        self.refrigerant_gwp_ef: ipcc.ValueChainRefrigerantEmissionFactor = None

        self.relevant_scenarios = self.module.get_relevant_scenarios()

    def get_defaults(self, calculate=False) -> dict:
        super().get_defaults(calculate)

        try:
            self.energy_ef_default = ipcc.EnergyDefaultEmissionFactor.objects.filter(fuel_type__fuel_use_type__name__contains="Off-Road").all()
            if not self.energy_ef_default:
                raise ipcc.EnergyDefaultEmissionFactor.DoesNotExist

            # Average of all default emission factors for gasoil/diesel
            self.energy_ef_default_co2 = sum([ef.co2 for ef in self.energy_ef_default]) / len(self.energy_ef_default)
            self.energy_ef_default_ch4 = sum([ef.ch4 for ef in self.energy_ef_default]) / len(self.energy_ef_default)
            self.energy_ef_default_n2o = sum([ef.n2o for ef in self.energy_ef_default]) / len(self.energy_ef_default)
        except ipcc.EnergyDefaultEmissionFactor.DoesNotExist:
            missing_scenarios_co2 = utils.find_empty_scenarios(self.module, "energy_ef_co2_t2")
            missing_scenarios_ch4 = utils.find_empty_scenarios(self.module, "energy_ef_ch4_t2")
            missing_scenarios_n2o = utils.find_empty_scenarios(self.module, "energy_ef_n2o_t2")

            if missing_scenarios_co2:
                raise ValueError(f"Default emission factors for off-road diesel do not exist. Please provide a tier 2 value for CO2 emission factor for scenarios: {', '.join(missing_scenarios_co2)}")
            if missing_scenarios_ch4:
                raise ValueError(f"Default emission factors for off-road diesel do not exist. Please provide a tier 2 value for CH4 emission factor for scenarios: {', '.join(missing_scenarios_ch4)}")
            if missing_scenarios_n2o:
                raise ValueError(f"Default emission factors for off-road diesel do not exist. Please provide a tier 2 value for N2O emission factor for scenarios: {', '.join(missing_scenarios_n2o)}")

        try:
            self.fui_default_start = ipcc.LargeFisheryFUI.objects.get_value_or_average(fish_type=self.module.fish_type, gear_type=self.module.gear_type_start)
        except ipcc.LargeFisheryFUI.DoesNotExist:
            if self.module.fui_t2_start is None:
                raise ValueError(f"Default FUI for {self.module.fish_type.name} and {self.module.gear_type_start.name} does not exist. Please provide a tier 2 value for FUI for the relevant scenarios.")

        try:
            self.fui_default_w = ipcc.LargeFisheryFUI.objects.get_value_or_average(fish_type=self.module.fish_type, gear_type=self.module.gear_type_w)
        except ipcc.LargeFisheryFUI.DoesNotExist:
            if self.module.fui_t2_w is None:
                raise ValueError(f"Default FUI for {self.module.fish_type.name} and {self.module.gear_type_w.name} does not exist. Please provide a tier 2 value for FUI for the relevant scenarios.")

        try:
            self.fui_default_wo = ipcc.LargeFisheryFUI.objects.get_value_or_average(fish_type=self.module.fish_type, gear_type=self.module.gear_type_wo)
        except ipcc.LargeFisheryFUI.DoesNotExist:
            if self.module.fui_t2_wo is None:
                raise ValueError(f"Default FUI for {self.module.fish_type.name} and {self.module.gear_type_wo.name} does not exist. Please provide a tier 2 value for FUI for the relevant scenarios.")

        try:
            self.lost_refrigerant_default = ApplicationParameter.objects.get(name="large_fishery_lost_refrigerant_default").value
        except ApplicationParameter.DoesNotExist:
            missing_scenarios = utils.find_empty_scenarios(self.module, "refrigerant_lost_per_tonne_t2")
            if missing_scenarios:
                raise ValueError(f"Default lost refrigerant does not exist. Please provide a tier 2 value for lost refrigerant for scenarios: {', '.join(missing_scenarios)}")

        try:
            self.tonnes_ice_default = ApplicationParameter.objects.get(name="large_fishery_tonnes_ice_default").value
        except ApplicationParameter.DoesNotExist:
            missing_scenarios = utils.find_empty_scenarios(self.module, "tonnes_of_ice_t2")
            if missing_scenarios:
                raise ValueError(f"Default tonnes of ice does not exist. Please provide a tier 2 value for tonnes of ice for scenarios: {', '.join(missing_scenarios)}")

        try:
            self.kw_tonnes = ApplicationParameter.objects.get(name="large_fishery_kw_tonnes").value
        except ApplicationParameter.DoesNotExist:
            missing_scenarios = utils.find_empty_scenarios(self.module, "inshore_ice_production_kwh_per_tonne_t2")
            if missing_scenarios:
                raise ValueError(f"Default kw per tonne does not exist. Please provide a tier 2 value for kw per tonne for scenarios: {', '.join(missing_scenarios)}")

        try:
            self.electricity_ef = ipcc.ElectricityEmission.objects.get(country=self.country)
            self.electricity_ef_value = _resolve_electricity_emission_ef(self.electricity_ef, self.module.ef_source)
        except ipcc.ElectricityEmission.DoesNotExist:
            raise ValueError(f"Electricity emission for {self.country.name} does not exist")

        try:
            self.refrigerant_gwp_ef = ipcc.ValueChainRefrigerantEmissionFactor.objects.get(refrigerant_type=self.refrigerant_type_default, gwp=self.project.gw_potential)
        except ipcc.ValueChainRefrigerantEmissionFactor.DoesNotExist:
            raise ValueError(f"Refrigerant emission factor for {self.refrigerant_type_default.name} and {self.project.gw_potential.name} does not exist")

    def calculate(self) -> list[Result]:
        """
        Calculate emissions for a single LargeFishery module.
        """
        log.debug("START LargeFisheryCalculator.calculate")

        self.get_defaults()

        if self.module.is_with():
            log.debug("IS WITH")
            self.inputs_w = {
                "implementation_time": self.activity.implementation_years,
                "capitalization_time": self.activity.capitalization_years,
                "rate_type": self.change_rate.name,
                "catch_start": self.module.total_catch_yr_start,
                "catch_end": self.module.total_catch_yr_w,
                "ef_diesel_default_co2": self.energy_ef_default_co2,
                "ef_diesel_co2_start_tier_2": self.module.energy_ef_co2_t2_start,
                "ef_diesel_co2_end_tier_2": self.module.energy_ef_co2_t2_w,
                "ef_diesel_default_n2o": self.energy_ef_default_n2o,
                "ef_diesel_n2o_start_tier_2": self.module.energy_ef_n2o_t2_start,
                "ef_diesel_n2o_end_tier_2": self.module.energy_ef_n2o_t2_w,
                "ef_diesel_default_ch4": self.energy_ef_default_ch4,
                "ef_diesel_ch4_start_tier_2": self.module.energy_ef_ch4_t2_start,
                "ef_diesel_ch4_end_tier_2": self.module.energy_ef_ch4_t2_w,
                "fui_default_start": self.fui_default_start,
                "fui_default_end": self.fui_default_w,
                "fui_start_tier_2": self.module.fui_t2_start,
                "fui_end_tier_2": self.module.fui_t2_w,
                "gwp_refrigerant_default": self.refrigerant_gwp_ef.value,
                "gwp_refrigerant_start_tier_2": self.module.refrigerant_gwp_t2_start,
                "gwp_refrigerant_end_tier_2": self.module.refrigerant_gwp_t2_w,
                "quantity_lost_refrigerant_default": self.lost_refrigerant_default,
                "quantity_lost_refrigerant_start_tier_2": self.module.refrigerant_lost_per_tonne_t2_start,
                "quantity_lost_refrigerant_end_tier_2": self.module.refrigerant_lost_per_tonne_t2_w,
                "percentage_refrigerant_start": self.module.refrigerant_pc_start,
                "percentage_refrigerant_end": self.module.refrigerant_pc_w,
                "tonnes_ice_default": self.tonnes_ice_default,
                "tonnes_ice_start_tier_2": self.module.tonnes_of_ice_t2_start,
                "tonnes_ice_end_tier_2": self.module.tonnes_of_ice_t2_w,
                "kwh_ice_per_tonne_default": self.kw_tonnes,
                "kwh_ice_per_tonne_start_tier_2": self.module.inshore_ice_production_kwh_per_tonne_t2_start,
                "kwh_ice_per_tonne_end_tier_2": self.module.inshore_ice_production_kwh_per_tonne_t2_w,
                "operating_margin": self.electricity_ef_value,
                "percentage_ice_start": self.module.ice_preserved_catch_pc_start,
                "percentage_ice_end": self.module.ice_preserved_catch_pc_w,
                "delay": self.activity.delay,
            }
            log.debug("Inputs with: %s", self.inputs_w)

            self.math_w = MathFishery(**self.inputs_w)
            self.math_w.calculate_emissions()

        if self.module.is_without():
            log.debug("IS WITHOUT")
            self.inputs_wo = {
                "implementation_time": self.activity.implementation_years,
                "capitalization_time": self.activity.capitalization_years,
                "rate_type": self.change_rate.name,
                "catch_start": self.module.total_catch_yr_start,
                "catch_end": self.module.total_catch_yr_wo,
                "ef_diesel_default_co2": self.energy_ef_default_co2,
                "ef_diesel_co2_start_tier_2": self.module.energy_ef_co2_t2_start,
                "ef_diesel_co2_end_tier_2": self.module.energy_ef_co2_t2_wo,
                "ef_diesel_default_n2o": self.energy_ef_default_n2o,
                "ef_diesel_n2o_start_tier_2": self.module.energy_ef_n2o_t2_start,
                "ef_diesel_n2o_end_tier_2": self.module.energy_ef_n2o_t2_wo,
                "ef_diesel_default_ch4": self.energy_ef_default_ch4,
                "ef_diesel_ch4_start_tier_2": self.module.energy_ef_ch4_t2_start,
                "ef_diesel_ch4_end_tier_2": self.module.energy_ef_ch4_t2_wo,
                "fui_default_start": self.fui_default_start,
                "fui_default_end": self.fui_default_wo,
                "fui_start_tier_2": self.module.fui_t2_start,
                "fui_end_tier_2": self.module.fui_t2_wo,
                "gwp_refrigerant_default": self.refrigerant_gwp_ef.value,
                "gwp_refrigerant_start_tier_2": self.module.refrigerant_gwp_t2_start,
                "gwp_refrigerant_end_tier_2": self.module.refrigerant_gwp_t2_wo,
                "quantity_lost_refrigerant_default": self.lost_refrigerant_default,
                "quantity_lost_refrigerant_start_tier_2": self.module.refrigerant_lost_per_tonne_t2_start,
                "quantity_lost_refrigerant_end_tier_2": self.module.refrigerant_lost_per_tonne_t2_wo,
                "percentage_refrigerant_start": self.module.refrigerant_pc_start,
                "percentage_refrigerant_end": self.module.refrigerant_pc_wo,
                "tonnes_ice_default": self.tonnes_ice_default,
                "tonnes_ice_start_tier_2": self.module.tonnes_of_ice_t2_start,
                "tonnes_ice_end_tier_2": self.module.tonnes_of_ice_t2_wo,
                "kwh_ice_per_tonne_default": self.kw_tonnes,
                "kwh_ice_per_tonne_start_tier_2": self.module.inshore_ice_production_kwh_per_tonne_t2_start,
                "kwh_ice_per_tonne_end_tier_2": self.module.inshore_ice_production_kwh_per_tonne_t2_wo,
                "operating_margin": self.electricity_ef_value,
                "percentage_ice_start": self.module.ice_preserved_catch_pc_start,
                "percentage_ice_end": self.module.ice_preserved_catch_pc_wo,
                "delay": self.activity.delay,
            }
            log.debug("Inputs without: %s", self.inputs_wo)

            self.math_wo = MathFishery(**self.inputs_wo)
            self.math_wo.calculate_emissions()

        self.results_w = self.math_w.result if self.math_w else MathResult(self.activity.implementation_years, self.activity.capitalization_years, self.activity.delay)
        self.results_wo = self.math_wo.result if self.math_wo else MathResult(self.activity.implementation_years, self.activity.capitalization_years, self.activity.delay)

        if PLOT_GRAPHS:
            self.results_w.plot_emissions_and_aggregate_by_activity("large_fishery_w")
            self.results_wo.plot_emissions_and_aggregate_by_activity("large_fishery_wo")

        results_tuple = (self.results_w, self.results_wo)

        log.debug("END LargeFisheryCalculator.calculate")
        return results_tuple


class AquacultureCalculator(BaseCalculator):
    """
    Calculator for aquaculture.
    """

    def __init__(self, input) -> None:
        super().__init__(input)

        self.ELECTRICITY_USED_DEFAULT = 0  # TODO: Add as database parameter
        self.NITROUS_EF_DEFAULT = 0
        self.FEED_EF_DEFAULT = 0

    def get_defaults(self, calculate=False) -> dict:
        super().get_defaults(calculate)

        module: Aquaculture = self.data

        # TODO: What EF should we use in Aquaculture electricity?
        # try:
        #     self.ELECTRICITY_USED_DEFAULT = ApplicationParameter.objects.get(name="electricity_used_default").value
        # except ApplicationParameter.DoesNotExist:
        #     missing_scenarios = utils.find_empty_scenarios(module, "electricity_used_t2")
        #     if missing_scenarios:
        #         raise ValueError(f"Default electricity used does not exist. Please provide a tier 2 value for electricity used for scenarios: {', '.join(missing_scenarios)}")

        try:
            self.NITROUS_EF_DEFAULT = ApplicationParameter.objects.get(name="nitrous_ef_default").value
        except ApplicationParameter.DoesNotExist:
            missing_scenarios = utils.find_empty_scenarios(module, "n2o_from_production_t2")
            if missing_scenarios:
                raise ValueError(f"Default nitrous emission factor does not exist. Please provide a tier 2 value for nitrous emission factor for scenarios: {', '.join(missing_scenarios)}")

        try:
            # TODO: This will now be used in the inputs module for feed
            self.FEED_EF_DEFAULT = ApplicationParameter.objects.get(name="feed_ef_default").value
        except ApplicationParameter.DoesNotExist:
            raise ValueError("Default feed emission factor does not exist")

        try:
            self.elec = ipcc.ElectricityEmission.objects.get(country=self.country)
        except ipcc.ElectricityEmission.DoesNotExist:
            missing_scenarios = utils.find_empty_scenarios(module, "electricity_ef_t2")
            if missing_scenarios:
                raise ValueError(f"Electricity emission for {self.country.name} does not exist. Please provide a tier 2 value for electricity emission for scenarios: {', '.join(missing_scenarios)}")

    def calculate(self) -> list[Result]:
        """
        Calculate emissions for a single Aquaculture module.
        """

        module: Aquaculture = self.data
        change_rate = self.change_rate
        project: Project = module.activity.project

        self.get_defaults()

        if module.is_with():
            log.debug("IS WITH")
            self.inputs_w = {
                "production_start": module.annual_production_start,
                "production_end": module.annual_production_w,
                "nitrous_ef_default": self.NITROUS_EF_DEFAULT,
                "nitrous_ef_start_tier_2": module.n2o_from_production_t2_start,
                "nitrous_ef_end_tier_2": module.n2o_from_production_t2_w,
                "nitrous_constant": project.gwp.n2o,
                "electricity_used_default": self.ELECTRICITY_USED_DEFAULT,
                "electricity_used_start_tier_2": module.electricity_used_t2_start,
                "electricity_used_end_tier_2": module.electricity_used_t2_w,
                "ef_electricity_default": self.elec.operating_margin,
                "ef_electricity_start_tier_2": module.electricity_ef_t2_start,
                "ef_electricity_end_tier_2": module.electricity_ef_t2_w,
                "implementation_time": self.activity.implementation_years,
                "capitalization_time": self.activity.capitalization_years,
                "rate_type": change_rate.name,
                "delay": self.activity.delay,
            }
            log.debug("Inputs with: %s", self.inputs_w)

            self.math_w = MathAquaculture(**self.inputs_w)
            self.math_w.calculate_emissions()

        if module.is_without():
            log.debug("IS WITHOUT")
            self.inputs_wo = {
                "production_start": module.annual_production_start,
                "production_end": module.annual_production_wo,
                "nitrous_ef_default": self.NITROUS_EF_DEFAULT,
                "nitrous_ef_start_tier_2": module.n2o_from_production_t2_start,
                "nitrous_ef_end_tier_2": module.n2o_from_production_t2_wo,
                "nitrous_constant": project.gwp.n2o,
                "electricity_used_default": self.ELECTRICITY_USED_DEFAULT,
                "electricity_used_start_tier_2": module.electricity_used_t2_start,
                "electricity_used_end_tier_2": module.electricity_used_t2_wo,
                "ef_electricity_default": self.elec.operating_margin,
                "ef_electricity_start_tier_2": module.electricity_ef_t2_start,
                "ef_electricity_end_tier_2": module.electricity_ef_t2_wo,
                "implementation_time": self.activity.implementation_years,
                "capitalization_time": self.activity.capitalization_years,
                "rate_type": change_rate.name,
                "delay": self.activity.delay,
            }
            log.debug("Inputs without: %s", self.inputs_wo)

            self.math_wo = MathAquaculture(**self.inputs_wo)
            self.math_wo.calculate_emissions()

        self.results_w = self.math_w.result if self.math_w else MathResult(self.activity.implementation_years, self.activity.capitalization_years, self.activity.delay)
        self.results_wo = self.math_wo.result if self.math_wo else MathResult(self.activity.implementation_years, self.activity.capitalization_years, self.activity.delay)

        results_tuple = (self.results_w, self.results_wo)

        return results_tuple


class InputCalculator(BaseCalculator):
    """
    Calculator for Inputs macromodule
    """

    def get_defaults(self, calculate=False) -> dict:
        return super().get_defaults(calculate)

    def calculate(self) -> list[MathResult]:
        module: Input = self.data

        self.results_w = MathResult(self.activity.implementation_years, self.activity.capitalization_years, self.activity.delay)
        self.results_wo = MathResult(self.activity.implementation_years, self.activity.capitalization_years, self.activity.delay)
        self._reset_entry_calculators()

        entries = module.input_entries.all()
        for entry in entries:
            r_w, r_wo = self._track_entry_calculator(InputEntryCalculator, entry).calculate()

            self.results_w += r_w
            self.results_wo += r_wo

        return (self.results_w, self.results_wo)


class InputEntryCalculator(BaseCalculator):
    """
    Calculator for single input entries.
    """

    def __init__(self, input) -> None:
        super().__init__(input)

        self.module: InputEntry

        self.ref = SimpleNamespace(co2_multiplier=0, co2_emissions_multiplier=0, n2o_quantity_multiplier=0, n2o_emissions_multiplier=0, production_quantity_multiplier=0, production_emissions_multiplier=0)
        self.ef = SimpleNamespace(co2_value=0, n2o_value=0, co2_eq_value=0)

        self.needs_co2_ref = None
        self.needs_n2o_ref = None
        self.needs_co2_e_ref = None

    def get_defaults(self, calculate=False) -> dict:
        input_type: InputType = self.module.input_type

        self.needs_co2_ref = input_type.has_co2_emissions and not self.module.co2_emissions_t2
        self.needs_n2o_ref = input_type.has_n2o_emissions and not self.module.n2o_emissions_t2
        self.needs_co2_e_ref = input_type.has_co2_e_emissions and not self.module.co2_e_emissions_t2

        if self.module.status.name_en == "READY" and calculate:
            self.calculate()

        try:
            self.ref = ipcc.InputReference.objects.get(input_type=self.module.input_type)
        except ipcc.InputReference.DoesNotExist:
            if "User Defined" not in self.module.input_type.name:
                raise ValueError(f"Reference for {self.module.input_type.name} does not exist.")

            if self.needs_co2_ref and self.module.co2_emissions_t2 is None:
                raise ValueError(f"CO2 emission factor for {self.module.input_type} does not exist for {self.climate} and {self.moisture}. Please define tier 2 values.")
            if self.needs_n2o_ref and self.module.n2o_emissions_t2 is None:
                raise ValueError(f"N2O emission factor for {self.module.input_type} does not exist for {self.climate} and {self.moisture}. Please define tier 2 values.")
            if self.needs_co2_e_ref and self.module.co2_e_emissions_t2 is None:
                raise ValueError(f"CO2-eq emission factor for {self.module.input_type} does not exist for {self.climate} and {self.moisture}. Please define tier 2 values.")

        self.ef = ipcc.InputEmissionFactor.objects.filter(input_type=self.module.input_type, climate=self.climate, moisture=self.moisture).first()

        if self.ef:
            if self.ef.co2_value is None and self.needs_co2_ref:
                raise ValueError(f"CO2 emission factor for {self.module.input_type} does not exist for {self.climate} and {self.moisture}. Please define tier 2 values.")
            if self.ef.n2o_value is None and self.needs_n2o_ref:
                raise ValueError(f"N2O emission factor for {self.module.input_type} does not exist for {self.climate} and {self.moisture}. Please define tier 2 values.")
            if self.ef.co2_eq_value is None and self.needs_co2_e_ref:
                raise ValueError(f"CO2-eq emission factor for {self.module.input_type} does not exist for {self.climate} and {self.moisture}. Please define tier 2 values.")
        else:
            if self.needs_co2_ref:
                raise ValueError(f"CO2 emission factor for {self.module.input_type} does not exist for {self.climate} and {self.moisture}. Please define tier 2 values.")
            if self.needs_n2o_ref:
                raise ValueError(f"N2O emission factor for {self.module.input_type} does not exist for {self.climate} and {self.moisture}. Please define tier 2 values.")
            if self.needs_co2_e_ref:
                raise ValueError(f"CO2-eq emission factor for {self.module.input_type} does not exist for {self.climate} and {self.moisture}. Please define tier 2 values.")

        self.math_w = None
        self.math_wo = None

    def calculate(self) -> list[Result]:
        self.get_defaults()

        # InputReference.n2o_emissions_multiplier is 44/28 x 265 with AR5 baked in; apply the project's own
        # N2O GWP instead. A falsy multiplier (no N2O for this input) stays as is.
        n2o_emissions_factor = self.ref.n2o_emissions_multiplier and 44 / 28 * self.project.gwp.n2o

        self.inputs_w = {
            "unit_start": self.module.value_start,
            "unit_end": self.module.value_w,
            "rate_type": self.change_rate.name,
            "ipcc_factor_co2": self.ef.co2_value if self.needs_co2_ref else 0,
            "tier_2_factor_co2": self.module.co2_emissions_t2,
            "unit_factor_co2": self.ref.co2_multiplier,
            "emissions_factor_co2": self.ref.co2_emissions_multiplier,
            "implementation_time": self.activity.implementation_years,
            "capitalization_time": self.activity.capitalization_years,
            "ipcc_factor_n2o": self.ef.n2o_value if self.needs_n2o_ref else 0,
            "tier_2_factor_n2o": self.module.n2o_emissions_t2,
            "unit_factor_n2o": self.ref.n2o_quantity_multiplier,
            "emissions_factor_n2o": n2o_emissions_factor,
            "ipcc_factor_eq": self.ef.co2_eq_value if self.needs_co2_e_ref else 0,
            "tier_2_factor_eq": self.module.co2_e_emissions_t2,
            "unit_factor_eq": self.ref.production_quantity_multiplier,
            "emissions_factor_eq": self.ref.production_emissions_multiplier,
            "delay": self.activity.delay,
        }
        log.debug("Inputs with: %s", self.inputs_w)

        self.math_w = MathInputs(**self.inputs_w)
        self.math_w.calculate_emissions()

        self.inputs_wo = {
            "unit_start": self.module.value_start,
            "unit_end": self.module.value_wo,
            "rate_type": self.change_rate.name,
            "ipcc_factor_co2": self.ef.co2_value if self.needs_co2_ref else 0,
            "tier_2_factor_co2": self.module.co2_emissions_t2,
            "unit_factor_co2": self.ref.co2_multiplier,
            "emissions_factor_co2": self.ref.co2_emissions_multiplier,
            "implementation_time": self.activity.implementation_years,
            "capitalization_time": self.activity.capitalization_years,
            "ipcc_factor_n2o": self.ef.n2o_value if self.needs_n2o_ref else 0,
            "tier_2_factor_n2o": self.module.n2o_emissions_t2,
            "unit_factor_n2o": self.ref.n2o_quantity_multiplier,
            "emissions_factor_n2o": n2o_emissions_factor,
            "ipcc_factor_eq": self.ef.co2_eq_value if self.needs_co2_e_ref else 0,
            "tier_2_factor_eq": self.module.co2_e_emissions_t2,
            "unit_factor_eq": self.ref.production_quantity_multiplier,
            "emissions_factor_eq": self.ref.production_emissions_multiplier,
            "delay": self.activity.delay,
        }
        log.debug("Inputs without: %s", self.inputs_wo)

        self.math_wo = MathInputs(**self.inputs_wo)
        self.math_wo.calculate_emissions()

        self.results_w = self.math_w.result if self.math_w else MathResult(self.activity.implementation_years, self.activity.capitalization_years, self.activity.delay)
        self.results_wo = self.math_wo.result if self.math_wo else MathResult(self.activity.implementation_years, self.activity.capitalization_years, self.activity.delay)

        results_tuple = (self.results_w, self.results_wo)

        return results_tuple

    def defaults(self) -> DefaultData:
        self.calculate()

        defaults_start = {}
        defaults_w = {}
        defaults_wo = {}

        math_w = MathInputs(**self.inputs_w)
        math_w_defaults = math_w.evaluate_tier_2_defaults()
        defaults_w.update(math_w_defaults.start)
        defaults_w.update(math_w_defaults.other)

        math_wo = MathInputs(**self.inputs_wo)
        math_wo_defaults = math_wo.evaluate_tier_2_defaults()
        defaults_wo.update(math_wo_defaults.start)
        defaults_wo.update(math_wo_defaults.other)

        return DefaultData(defaults_start, defaults_w, defaults_wo)


class EnergyCalculator(BaseCalculator):
    """
    Calculator for Energy module
    """

    def get_defaults(self, calculate=False) -> dict:
        return super().get_defaults(calculate)

    def calculate(self) -> list[Result]:
        """
        Calculate emissions for a single Energy module.
        """

        module: Energy = self.data
        self.results_w = MathResult(self.activity.implementation_years, self.activity.capitalization_years, self.activity.delay)
        self.results_wo = MathResult(self.activity.implementation_years, self.activity.capitalization_years, self.activity.delay)
        self._reset_entry_calculators()

        for entry in module.entries.all():
            r_w, r_wo = self._track_entry_calculator(EnergyEntryCalculator, entry).calculate()
            self.results_w += r_w
            self.results_wo += r_wo

        return (self.results_w, self.results_wo)


class EnergyEntryCalculator(BaseCalculator):
    def __init__(self, input) -> None:
        super().__init__(input)

        self.module: EnergyEntry

        # Electricity Component

        self.TRANSMISSION_LOSS = ApplicationParameter.objects.get(name="transmission_loss").value
        self.electricity_ef_default: ipcc.ElectricityEmission = ipcc.ElectricityEmission()

        self.electricity_ef_selected_start: DefaultValue = DefaultValue()
        self.electricity_ef_selected_w: DefaultValue = DefaultValue()
        self.electricity_ef_selected_wo: DefaultValue = DefaultValue()

        # Fuel Component

        self.energy_ef_default_start = ipcc.EnergyDefaultEmissionFactor()
        self.energy_ef_default_w = ipcc.EnergyDefaultEmissionFactor()
        self.energy_ef_default_wo = ipcc.EnergyDefaultEmissionFactor()

        self.is_fuel_start = self.module.fuel_type_start is not None and self.module.fuel_type_start.name_en.casefold() not in utils.ELECTRIC_FUEL_TYPES
        self.is_fuel_w = self.module.fuel_type_w is not None and self.module.fuel_type_w.name_en.casefold() not in utils.ELECTRIC_FUEL_TYPES
        self.is_fuel_wo = self.module.fuel_type_wo is not None and self.module.fuel_type_wo.name_en.casefold() not in utils.ELECTRIC_FUEL_TYPES

    def get_energy_ef_default(self, scenario: utils.ScenarioTypes):
        try:
            fuel_type: FuelType = getattr(self.module, f"fuel_type_{scenario.value}")
            setattr(
                self,
                f"energy_ef_default_{scenario.value}",
                ipcc.EnergyDefaultEmissionFactor.objects.get(
                    fuel_type=fuel_type,
                    fuel_use_type=fuel_type.fuel_use_type,
                ),
            )

            energy_ef: ipcc.EnergyDefaultEmissionFactor = getattr(self, f"energy_ef_default_{scenario.value}")

            if energy_ef:
                if energy_ef.co2 is None and getattr(self.module, f"energy_ef_co2_t2_{scenario.value}") is None:
                    raise ValueError(f"Default CO2 emission factor for {fuel_type.name} {fuel_type.fuel_use_type.name} does not exist. Please provide a tier 2 value for scenario: {scenario.name.lower()}")
                if energy_ef.ch4 is None and getattr(self.module, f"energy_ef_ch4_t2_{scenario.value}") is None:
                    raise ValueError(f"Default CH4 emission factor for {fuel_type.name} {fuel_type.fuel_use_type.name} does not exist. Please provide a tier 2 value for scenario: {scenario.name.lower()}")
                if energy_ef.n2o is None and getattr(self.module, f"energy_ef_n2o_t2_{scenario.value}") is None:
                    raise ValueError(f"Default N2O emission factor for {fuel_type.name} {fuel_type.fuel_use_type.name} does not exist. Please provide a tier 2 value for scenario: {scenario.name.lower()}")

        except ipcc.EnergyDefaultEmissionFactor.DoesNotExist:
            if getattr(self.module, f"energy_ef_co2_t2_{scenario.value}") is None:
                raise ValueError(f"CO2 emission factor for {fuel_type.name} {fuel_type.fuel_use_type.name} does not exist. Please provide a tier 2 value for scenario: {scenario.name.lower()}")
            if getattr(self.module, f"energy_ef_ch4_t2_{scenario.value}") is None:
                raise ValueError(f"CH4 emission factor for {fuel_type.name} {fuel_type.fuel_use_type.name} does not exist. Please provide a tier 2 value for scenario: {scenario.name.lower()}")
            if getattr(self.module, f"energy_ef_n2o_t2_{scenario.value}") is None:
                raise ValueError(f"N2O emission factor for {fuel_type.name} {fuel_type.fuel_use_type.name} does not exist. Please provide a tier 2 value for scenario: {scenario.name.lower()}")

    def get_fuel_defaults(self, calculate=False) -> dict:
        if self.module.is_start() and self.is_fuel_start:
            self.get_energy_ef_default(utils.ScenarioTypes.START)

        if self.module.is_with() and self.is_fuel_w:
            self.get_energy_ef_default(utils.ScenarioTypes.WITH)

        if self.module.is_without() and self.is_fuel_wo:
            self.get_energy_ef_default(utils.ScenarioTypes.WITHOUT)

    def get_electricity_efaults(self, calculate=False) -> dict:
        try:
            self.electricity_ef_default = ipcc.ElectricityEmission.objects.get(country=self.country)

            if self.module.ef_source.name == self.module.ef_source.__class__.OPERATING_MARGIN:
                self.electricity_ef_selected_start.value = self.electricity_ef_default.operating_margin
                self.electricity_ef_selected_w.value = self.electricity_ef_default.operating_margin
                self.electricity_ef_selected_wo.value = self.electricity_ef_default.operating_margin
            else:
                self.electricity_ef_selected_start.value = self.electricity_ef_default.combined_margin
                self.electricity_ef_selected_w.value = self.electricity_ef_default.combined_margin
                self.electricity_ef_selected_wo.value = self.electricity_ef_default.combined_margin

            # PackagingEntry / ProcessingEntry / TransportEntry / StorageEntry
            # inherit FuelMixin via ValueChainSubmodule but don't always
            # require fuel_type to be set (e.g. is_electric=False packaging).
            # Guard the .name_en access so the calculator doesn't blow up
            # with "'NoneType' object has no attribute 'name_en'" when the
            # parent calculator instantiates EnergyEntryCalculator
            # speculatively.
            if self.module.fuel_type_start and self.module.fuel_type_start.name_en in ["Renewable"]:
                self.electricity_ef_selected_start.value = 0
            if self.module.fuel_type_w and self.module.fuel_type_w.name_en in ["Renewable"]:
                self.electricity_ef_selected_w.value = 0
            if self.module.fuel_type_wo and self.module.fuel_type_wo.name_en in ["Renewable"]:
                self.electricity_ef_selected_wo.value = 0

        except ipcc.ElectricityEmission.DoesNotExist:
            missing_scenarios = utils.find_empty_scenarios(self.module, "electricity_ef_t2")
            if missing_scenarios:
                raise ValueError(f"Electricity Emission Factor for {self.country} does not exist. Please provide a tier 2 value for scenarios: {', '.join(missing_scenarios)}")

    def get_defaults(self, calculate=False):
        super().get_defaults(calculate)
        self.get_fuel_defaults()
        self.get_electricity_efaults()

    def calculate(self):
        """
        Calculate emissions for a single Energy module.
        """
        log.debug("START EnergyEntryCalculator.calculate")

        self.get_defaults()

        if self.module.is_start() and self.is_fuel_start:
            log.debug("IS START")
            self.inputs_start = {
                "emissions_factor_co2": self.energy_ef_default_start.co2,
                "specific_factor_co2": self.module.energy_ef_co2_t2_start,
                "emissions_factor_ch4": self.energy_ef_default_start.ch4,
                "specific_factor_ch4": self.module.energy_ef_ch4_t2_start,
                "emissions_factor_n2o": self.energy_ef_default_start.n2o,
                "specific_factor_n2o": self.module.energy_ef_n2o_t2_start,
                "mwh_start": self.module.quantity_consumed_per_year_start,
                "mwh_end": self.module.quantity_consumed_per_year_start,
                "rate_type": self.change_rate.name,
                "implementation_time": self.activity.implementation_years,
                "capitalization_time": self.activity.capitalization_years,
                "methane_constant": utils.methane_gwp(self.project.gwp, self.module.fuel_type_start),
                "nitrous_constant": self.project.gwp.n2o,
                "delay": self.activity.delay,
            }
            log.debug("Inputs start: %s", self.inputs_start)

            self.math_start = SolidAndLiquidFuelsConsumption(**self.inputs_start)
            self.math_start.calculate_emissions()
        elif self.module.is_start() and not self.is_fuel_start:
            log.debug("IS START - NO FUEL")
            self.inputs_start = {
                "emissions_factor": self.electricity_ef_selected_start.value,
                "specific_factor_start": self.module.electricity_ef_t2_start,
                "specific_factor_end": self.module.electricity_ef_t2_start,
                "mwh_start": self.module.quantity_consumed_per_year_start,
                "mwh_end": self.module.quantity_consumed_per_year_start,
                "percent_loss_transportation_start": self.module.transmission_loss_t2_start,
                "percent_loss_transportation_end": self.module.transmission_loss_t2_start,
                "rate_type": self.change_rate.name,
                "implementation_time": self.activity.implementation_years,
                "capitalization_time": self.activity.capitalization_years,
                "delay": self.activity.delay,
            }
            log.debug("Inputs start: %s", self.inputs_start)
            self.math_start = ElectricityConsumption(**self.inputs_start)
            self.math_start.calculate_emissions()

        if self.module.is_with() and self.is_fuel_w:
            log.debug("IS WITH")
            self.inputs_w = {
                "emissions_factor_co2": self.energy_ef_default_w.co2,
                "specific_factor_co2": self.module.energy_ef_co2_t2_w,
                "emissions_factor_ch4": self.energy_ef_default_w.ch4,
                "specific_factor_ch4": self.module.energy_ef_ch4_t2_w,
                "emissions_factor_n2o": self.energy_ef_default_w.n2o,
                "specific_factor_n2o": self.module.energy_ef_n2o_t2_w,
                "mwh_start": self.module.quantity_consumed_per_year_start,
                "mwh_end": self.module.quantity_consumed_per_year_w,
                "rate_type": self.change_rate.name,
                "implementation_time": self.activity.implementation_years,
                "capitalization_time": self.activity.capitalization_years,
                "methane_constant": utils.methane_gwp(self.project.gwp, self.module.fuel_type_w),
                "nitrous_constant": self.project.gwp.n2o,
                "delay": self.activity.delay,
            }
            log.debug("Inputs with: %s", self.inputs_w)
            self.math_w = SolidAndLiquidFuelsConsumption(**self.inputs_w)
            self.math_w.calculate_emissions()
        elif self.module.is_with() and not self.is_fuel_w:
            log.debug("IS WITH - NO FUEL")
            self.inputs_w = {
                "emissions_factor": self.electricity_ef_selected_w.value,
                "specific_factor_start": self.module.electricity_ef_t2_start,
                "specific_factor_end": self.module.electricity_ef_t2_w,
                "mwh_start": self.module.quantity_consumed_per_year_start,
                "mwh_end": self.module.quantity_consumed_per_year_w,
                "percent_loss_transportation_start": self.module.transmission_loss_t2_start,
                "percent_loss_transportation_end": self.module.transmission_loss_t2_w,
                "rate_type": self.change_rate.name,
                "implementation_time": self.activity.implementation_years,
                "capitalization_time": self.activity.capitalization_years,
                "delay": self.activity.delay,
            }
            log.debug("Inputs with: %s", self.inputs_w)
            self.math_w = ElectricityConsumption(**self.inputs_w)
            self.math_w.calculate_emissions()

        if self.module.is_without() and self.is_fuel_wo:
            log.debug("IS WITHOUT")
            self.inputs_wo = {
                "emissions_factor_co2": self.energy_ef_default_wo.co2,
                "specific_factor_co2": self.module.energy_ef_co2_t2_wo,
                "emissions_factor_ch4": self.energy_ef_default_wo.ch4,
                "specific_factor_ch4": self.module.energy_ef_ch4_t2_wo,
                "emissions_factor_n2o": self.energy_ef_default_wo.n2o,
                "specific_factor_n2o": self.module.energy_ef_n2o_t2_wo,
                "mwh_start": self.module.quantity_consumed_per_year_start,
                "mwh_end": self.module.quantity_consumed_per_year_wo,
                "rate_type": self.change_rate.name,
                "implementation_time": self.activity.implementation_years,
                "capitalization_time": self.activity.capitalization_years,
                "methane_constant": utils.methane_gwp(self.project.gwp, self.module.fuel_type_wo),
                "nitrous_constant": self.project.gwp.n2o,
                "delay": self.activity.delay,
            }
            log.debug("Inputs without: %s", self.inputs_wo)
            self.math_wo = SolidAndLiquidFuelsConsumption(**self.inputs_wo)
            self.math_wo.calculate_emissions()
        elif self.module.is_without() and not self.is_fuel_wo:
            log.debug("IS WITHOUT - NO FUEL")
            self.inputs_wo = {
                "emissions_factor": self.electricity_ef_selected_wo.value,
                "specific_factor_start": self.module.electricity_ef_t2_start,
                "specific_factor_end": self.module.electricity_ef_t2_wo,
                "mwh_start": self.module.quantity_consumed_per_year_start,
                "mwh_end": self.module.quantity_consumed_per_year_wo,
                "percent_loss_transportation_start": self.module.transmission_loss_t2_start,
                "percent_loss_transportation_end": self.module.transmission_loss_t2_wo,
                "rate_type": self.change_rate.name,
                "implementation_time": self.activity.implementation_years,
                "capitalization_time": self.activity.capitalization_years,
                "delay": self.activity.delay,
            }
            log.debug("Inputs without: %s", self.inputs_wo)
            self.math_wo = ElectricityConsumption(**self.inputs_wo)
            self.math_wo.calculate_emissions()

        self.results_start = self.math_start.result if self.math_start else MathResult(self.activity.implementation_years, self.activity.capitalization_years, self.activity.delay)
        self.results_w = self.math_w.result if self.math_w else MathResult(self.activity.implementation_years, self.activity.capitalization_years, self.activity.delay)
        self.results_wo = self.math_wo.result if self.math_wo else MathResult(self.activity.implementation_years, self.activity.capitalization_years, self.activity.delay)

        if PLOT_GRAPHS:
            self.results_start.plot_emissions_and_aggregate_by_activity("energy_start")
            self.results_w.plot_emissions_and_aggregate_by_activity("energy_w")
            self.results_wo.plot_emissions_and_aggregate_by_activity("energy_wo")

        # math_w and math_wo already run from the start quantity over the full period, so adding the
        # flat start series would count the baseline a second time. It cancels in the balance but
        # inflates both totals. Forest and waterbody differ: their start run ramps down to zero.
        results_tuple = (self.results_w, self.results_wo)
        log.debug("END EnergyEntryCalculator.calculate")
        return results_tuple


class ElectricityCalculator(BaseCalculator):
    """
    Calculator for energy.
    """

    def __init__(self, input) -> None:
        super().__init__(input)

        self.module: Electricity

        self.TRANSMISSION_LOSS = 0.1  # TODO: Already available as ApplicationParameter
        self.electricity_ef_default: ipcc.ElectricityEmission = ipcc.ElectricityEmission()
        self.electricity_ef_selected: DefaultValue = DefaultValue()

    def get_defaults(self, calculate=False) -> dict:
        super().get_defaults(calculate)

        try:
            self.electricity_ef_default = ipcc.ElectricityEmission.objects.get(country=self.country)

            if self.module.ef_source.name == self.module.ef_source.__class__.OPERATING_MARGIN:
                self.electricity_ef_selected.value = self.electricity_ef_default.operating_margin
            else:
                self.electricity_ef_selected.value = self.electricity_ef_default.combined_margin

        except ipcc.ElectricityEmission.DoesNotExist:
            missing_scenarios = utils.find_empty_scenarios(self.module, "electricity_ef_t2")
            if missing_scenarios:
                raise ValueError(f"Electricity Emission Factor for {self.country} does not exist. Please provide a tier 2 value for scenarios: {', '.join(missing_scenarios)}")

    def calculate(self) -> list[Result]:
        """
        Calculate emissions for a single Energy module.
        """
        log.debug("START ElectricityCalculator.calculate")

        self.get_defaults()

        self.inputs_w = {
            "emissions_factor": self.electricity_ef_selected.value,
            "specific_factor_start": self.module.electricity_ef_t2_start,
            "specific_factor_end": self.module.electricity_ef_t2_w,
            "mwh_start": self.module.quantity_consumed_per_year_start,
            "mwh_end": self.module.quantity_consumed_per_year_w,
            "percent_loss_transportation_start": self.module.transmission_loss_t2_start,
            "percent_loss_transportation_end": self.module.transmission_loss_t2_w,
            "rate_type": self.change_rate.name,
            "implementation_time": self.activity.implementation_years,
            "capitalization_time": self.activity.capitalization_years,
            "delay": self.activity.delay,
        }
        log.debug("Inputs with: %s", self.inputs_w)

        self.math_w = ElectricityConsumption(**self.inputs_w)
        self.math_w.calculate_emissions()

        self.inputs_wo = {
            "emissions_factor": self.electricity_ef_selected.value,
            "specific_factor_start": self.module.electricity_ef_t2_start,
            "specific_factor_end": self.module.electricity_ef_t2_wo,
            "mwh_start": self.module.quantity_consumed_per_year_start,
            "mwh_end": self.module.quantity_consumed_per_year_wo,
            "percent_loss_transportation_start": self.module.transmission_loss_t2_start,
            "percent_loss_transportation_end": self.module.transmission_loss_t2_wo,
            "rate_type": self.change_rate.name,
            "implementation_time": self.activity.implementation_years,
            "capitalization_time": self.activity.capitalization_years,
            "delay": self.activity.delay,
        }
        log.debug("Inputs without: %s", self.inputs_wo)

        self.math_wo = ElectricityConsumption(**self.inputs_wo)
        self.math_wo.calculate_emissions()

        self.results_w = self.math_w.result if self.math_w else MathResult(self.activity.implementation_years, self.activity.capitalization_years, self.activity.delay)
        self.results_wo = self.math_wo.result if self.math_wo else MathResult(self.activity.implementation_years, self.activity.capitalization_years, self.activity.delay)

        results_tuple = (self.results_w, self.results_wo)

        log.debug("END ElectricityCalculator.calculate")
        log.debug("")
        return results_tuple

    def defaults(self) -> DefaultData:
        pass


class FuelCalculator(BaseCalculator):
    """
    Calculator for fuel
    """

    def __init__(self, input) -> None:
        super().__init__(input)

        self.module: Fuel

        self.energy_ef_default_start = ipcc.EnergyDefaultEmissionFactor()
        self.energy_ef_default_w = ipcc.EnergyDefaultEmissionFactor()
        self.energy_ef_default_wo = ipcc.EnergyDefaultEmissionFactor()

        self.is_fuel_start = self.module.fuel_type_start is not None and self.module.fuel_type_start.name_en.casefold() not in utils.ELECTRIC_FUEL_TYPES
        self.is_fuel_w = self.module.fuel_type_w is not None and self.module.fuel_type_w.name_en.casefold() not in utils.ELECTRIC_FUEL_TYPES
        self.is_fuel_wo = self.module.fuel_type_wo is not None and self.module.fuel_type_wo.name_en.casefold() not in utils.ELECTRIC_FUEL_TYPES

    def get_energy_ef_default(self, scenario: utils.ScenarioTypes):
        try:
            fuel_type: FuelType = getattr(self.module, f"fuel_type_{scenario.value}")
            setattr(
                self,
                f"energy_ef_default_{scenario.value}",
                ipcc.EnergyDefaultEmissionFactor.objects.get(
                    fuel_type=fuel_type,
                    fuel_use_type=fuel_type.fuel_use_type,
                ),
            )

            energy_ef: ipcc.EnergyDefaultEmissionFactor = getattr(self, f"energy_ef_default_{scenario.value}")

            if energy_ef:
                if energy_ef.co2 is None and getattr(self.module, f"energy_ef_co2_t2_{scenario.value}") is None:
                    raise ValueError(f"Default CO2 emission factor for {fuel_type.name} {fuel_type.fuel_use_type.name} does not exist. Please provide a tier 2 value for scenario: {scenario.name.lower()}")
                if energy_ef.ch4 is None and getattr(self.module, f"energy_ef_ch4_t2_{scenario.value}") is None:
                    raise ValueError(f"Default CH4 emission factor for {fuel_type.name} {fuel_type.fuel_use_type.name} does not exist. Please provide a tier 2 value for scenario: {scenario.name.lower()}")
                if energy_ef.n2o is None and getattr(self.module, f"energy_ef_n2o_t2_{scenario.value}") is None:
                    raise ValueError(f"Default N2O emission factor for {fuel_type.name} {fuel_type.fuel_use_type.name} does not exist. Please provide a tier 2 value for scenario: {scenario.name.lower()}")

        except ipcc.EnergyDefaultEmissionFactor.DoesNotExist:
            if getattr(self.module, f"energy_ef_co2_t2_{scenario.value}") is None:
                raise ValueError(f"CO2 emission factor for {fuel_type.name} {fuel_type.fuel_use_type.name} does not exist. Please provide a tier 2 value for scenario: {scenario.name.lower()}")
            if getattr(self.module, f"energy_ef_ch4_t2_{scenario.value}") is None:
                raise ValueError(f"CH4 emission factor for {fuel_type.name} {fuel_type.fuel_use_type.name} does not exist. Please provide a tier 2 value for scenario: {scenario.name.lower()}")
            if getattr(self.module, f"energy_ef_n2o_t2_{scenario.value}") is None:
                raise ValueError(f"N2O emission factor for {fuel_type.name} {fuel_type.fuel_use_type.name} does not exist. Please provide a tier 2 value for scenario: {scenario.name.lower()}")

    def get_defaults(self, calculate=False) -> dict:
        super().get_defaults(calculate)

        if self.module.is_start() and self.is_fuel_start:
            self.get_energy_ef_default(utils.ScenarioTypes.START)

        if self.module.is_with() and self.is_fuel_w:
            self.get_energy_ef_default(utils.ScenarioTypes.WITH)

        if self.module.is_without() and self.is_fuel_wo:
            self.get_energy_ef_default(utils.ScenarioTypes.WITHOUT)

    def calculate(self) -> list[Result]:
        """
        Calculate emissions for a single Fuel module.
        """
        log.debug("START FuelCalculator.calculate")

        self.get_defaults()

        if self.module.is_with() and self.is_fuel_w:
            inputs_w = {
                "emissions_factor_co2": self.energy_ef_default_w.co2,
                "specific_factor_co2": self.module.energy_ef_co2_t2_w,
                "emissions_factor_ch4": self.energy_ef_default_w.ch4,
                "specific_factor_ch4": self.module.energy_ef_ch4_t2_w,
                "emissions_factor_n2o": self.energy_ef_default_w.n2o,
                "specific_factor_n2o": self.module.energy_ef_n2o_t2_w,
                "mwh_start": self.module.quantity_consumed_per_year_start,
                "mwh_end": self.module.quantity_consumed_per_year_w,
                "rate_type": self.change_rate.name,
                "implementation_time": self.activity.implementation_years,
                "capitalization_time": self.activity.capitalization_years,
                "methane_constant": utils.methane_gwp(self.project.gwp, self.module.fuel_type_w),
                "nitrous_constant": self.project.gwp.n2o,
                "delay": self.activity.delay,
            }
            log.debug("Inputs with: %s", inputs_w)

            self.math_w = SolidAndLiquidFuelsConsumption(**inputs_w)
            self.math_w.calculate_emissions()

        if self.module.is_without() and self.is_fuel_wo:
            inputs_wo = {
                "emissions_factor_co2": self.energy_ef_default_wo.co2,
                "specific_factor_co2": self.module.energy_ef_co2_t2_wo,
                "emissions_factor_ch4": self.energy_ef_default_wo.ch4,
                "specific_factor_ch4": self.module.energy_ef_ch4_t2_wo,
                "emissions_factor_n2o": self.energy_ef_default_wo.n2o,
                "specific_factor_n2o": self.module.energy_ef_n2o_t2_wo,
                "mwh_start": self.module.quantity_consumed_per_year_start,
                "mwh_end": self.module.quantity_consumed_per_year_wo,
                "rate_type": self.change_rate.name,
                "implementation_time": self.activity.implementation_years,
                "capitalization_time": self.activity.capitalization_years,
                "methane_constant": utils.methane_gwp(self.project.gwp, self.module.fuel_type_wo),
                "nitrous_constant": self.project.gwp.n2o,
                "delay": self.activity.delay,
            }
            log.debug("Inputs without: %s", inputs_wo)

            self.math_wo = SolidAndLiquidFuelsConsumption(**inputs_wo)
            self.math_wo.calculate_emissions()

        self.results_w = self.math_w.result if self.math_w else MathResult(self.activity.implementation_years, self.activity.capitalization_years, self.activity.delay)
        self.results_wo = self.math_wo.result if self.math_wo else MathResult(self.activity.implementation_years, self.activity.capitalization_years, self.activity.delay)

        results_tuple = (self.results_w, self.results_wo)

        log.debug("END FuelCalculator.calculate")
        return results_tuple


class SettlementCalculator(LandModuleCalculator):
    """
    Calculator for settlements
    """

    def __init__(self, module) -> None:
        super().__init__(module)
        self.module: Settlement

        self.ef_start: ipcc.SettlementEF = ipcc.SettlementEF()
        self.ef_w: ipcc.SettlementEF = ipcc.SettlementEF()
        self.ef_wo: ipcc.SettlementEF = ipcc.SettlementEF()

    def get_defaults(self, calculate=False) -> dict:
        log.debug("START SettlementCalculator.get_defaults")
        super().get_defaults(calculate)

        """
        # NOTE: Since biomass for Settlement is in another IPCC table, detached from the other biomass references for the other modules (e.g. ForestTotalBiomass),
        I wonder if in a LUC scenario the reference values would be wrong, since the Settlement would only be able to access its own biomass reference values.
        08/10/2024: Lorenzo Maestripieri said that this logic is fine, since the biomass reference values are specific to the module.
        """

        # NOTE: 24/01/2025: I think this can be removed as the biomass is now unified in ForestTotalBiomass and TotalBiomassAfterDefo
        if self.module.is_start():
            self.ef_start: ipcc.SettlementEF = utils.get_or_raise(
                ipcc.SettlementEF,
                {"settlement_type": self.module.settlement_type_start, "climate": self.climate, "moisture": self.moisture},
                f"Settlement EF not found for {self.module.settlement_type_start.name}",
            )
            self.flu_start = DefaultValue(self.ef_start.flu)
            self.fi_start = DefaultValue(self.ef_start.fi)
            self.fmg_start = DefaultValue(self.ef_start.fmg)
            self.biomass_ef_start.value = self.ef_start.biomass

        if self.module.is_with():
            self.ef_w: ipcc.SettlementEF = utils.get_or_raise(
                ipcc.SettlementEF,
                {"settlement_type": self.module.settlement_type_w, "climate": self.climate, "moisture": self.moisture},
                f"Settlement EF not found for {self.module.settlement_type_w.name}",
            )
            self.flu_w = DefaultValue(self.ef_w.flu)
            self.fi_w = DefaultValue(self.ef_w.fi)
            self.fmg_w = DefaultValue(self.ef_w.fmg)
            self.biomass_ef_w.value = self.ef_w.biomass

        if self.module.is_without():
            self.ef_wo: ipcc.SettlementEF = utils.get_or_raise(
                ipcc.SettlementEF,
                {"settlement_type": self.module.settlement_type_wo, "climate": self.climate, "moisture": self.moisture},
                f"Settlement EF not found for {self.module.settlement_type_wo.name}",
            )
            self.flu_wo = DefaultValue(self.ef_wo.flu)
            self.fi_wo = DefaultValue(self.ef_wo.fi)
            self.fmg_wo = DefaultValue(self.ef_wo.fmg)
            self.biomass_ef_wo.value = self.ef_wo.biomass

        # NOTE: SOCinitial in case of non-settlement (start) to paved settlement or infrastructure on existing land (end)
        if self.luc and not self.module.is_start():
            is_paved_w = self.module.is_with() and self.module.settlement_type_w.name_en.casefold() == "paved settlement"
            is_paved_wo = self.module.is_without() and self.module.settlement_type_wo.name_en.casefold() == "paved settlement"
            is_existing_infra_w = self.module.is_with() and self.module.settlement_type_w.name_en.casefold() == "infrastructure on existing land (no paving)"
            is_existing_infra_wo = self.module.is_without() and self.module.settlement_type_wo.name_en.casefold() == "infrastructure on existing land (no paving)"

            if is_paved_w or is_paved_wo or is_existing_infra_w or is_existing_infra_wo:
                self.flu_start = get_flu_data(self.module_start, self.climate, self.moisture, utils.ScenarioTypes.WITHOUT)
                self.fi_start = get_fi_data(self.module_start, self.climate, self.moisture, utils.ScenarioTypes.WITHOUT)
                self.fmg_start = get_fmg_data(self.module_start, self.climate, self.moisture, utils.ScenarioTypes.WITHOUT)

                self.soc_start.value = self.soc_start.value * self.flu_start.value * self.fi_start.value * self.fmg_start.value  # SOCinitial

        log.debug("END SettlementCalculator.get_defaults")

    def calculate(self) -> Result:
        log.debug("START SettlementCalculator.calculate")

        self.get_defaults()

        if self.module.is_start():
            log.debug("Start")

            self.inputs_start_w = {
                "hectares_start": self.area,
                "hectares_end": 0,
                "implementation_time": self.activity.implementation_years,
                "capitalization_time": self.activity.capitalization_years,
                "rate_type": self.change_rate.name,
                "nitrous_constant": self.project.gwp.n2o,
                "ef_nitrous_som": self.som.value,
                "soc_start_default": self.soc_start.value,
                "soc_end_default": self.soc_w.value,
                "soc_start_tier_2": self.soc_t2_start,
                "soc_end_tier_2": self.soc_t2_w,
                "calculate_soc_som": self.calculate_soc_som_start_w,
                "fmg_start_default": self.fmg_start.value,
                "fmg_end_default": self.fmg_w.value,
                "fmg_start_tier_2": self.module_start.fmg_t2_start,
                "fmg_end_tier_2": self.module_w.fmg_t2_w,
                "flu_start_default": self.flu_start.value,
                "flu_end_default": self.flu_w.value,
                "flu_start_tier_2": self.module_start.flu_t2_start,
                "flu_end_tier_2": self.module_w.flu_t2_w,
                "fi_start_default": self.fi_start.value,
                "fi_end_default": self.fi_w.value,
                "fi_start_tier_2": self.module_start.fi_t2_start,
                "fi_end_tier_2": self.module_w.fi_t2_w,
                "delay": self.activity.delay,
                "biomass_start_default": self.ef_start.biomass,
                "biomass_end_default": self.ef_w.biomass,
                "calculate_biomass": self.calculate_biomass_start_w,
                "biomass_start_tier_2": self.module_start.biomass_t2_start,
                "biomass_end_tier_2": self.module_w.biomass_t2_w,
            }

            self.math_start_w = MathNotCultivatedLand(**self.inputs_start_w)
            self.math_start_w.calculate_emissions()

            self.inputs_start_wo = {
                "hectares_start": self.area,
                "hectares_end": 0,
                "implementation_time": self.activity.implementation_years,
                "capitalization_time": self.activity.capitalization_years,
                "rate_type": self.change_rate.name,
                "nitrous_constant": self.project.gwp.n2o,
                "ef_nitrous_som": self.som.value,
                "soc_start_default": self.soc_start.value,
                "soc_end_default": self.soc_wo.value,
                "soc_start_tier_2": self.soc_t2_start,
                "soc_end_tier_2": self.soc_t2_wo,
                "calculate_soc_som": self.calculate_soc_som_start_wo,
                "fmg_start_default": self.fmg_start.value,
                "fmg_end_default": self.fmg_wo.value,
                "fmg_start_tier_2": self.module_start.fmg_t2_start,
                "fmg_end_tier_2": self.module_wo.fmg_t2_wo,
                "flu_start_default": self.flu_start.value,
                "flu_end_default": self.flu_wo.value,
                "flu_start_tier_2": self.module_start.flu_t2_start,
                "flu_end_tier_2": self.module_wo.flu_t2_wo,
                "fi_start_default": self.fi_start.value,
                "fi_end_default": self.fi_wo.value,
                "fi_start_tier_2": self.module_start.fi_t2_start,
                "fi_end_tier_2": self.module_wo.fi_t2_wo,
                "delay": self.activity.delay,
                "biomass_start_default": self.ef_start.biomass,
                "biomass_end_default": self.ef_wo.biomass,
                "calculate_biomass": self.calculate_biomass_start_wo,
                "biomass_start_tier_2": self.module_start.biomass_t2_start,
                "biomass_end_tier_2": self.module_wo.biomass_t2_wo,
            }

            self.math_start_wo = MathNotCultivatedLand(**self.inputs_start_wo)
            self.math_start_wo.calculate_emissions()

        if self.module.is_with():
            self.inputs_w = {
                "hectares_start": 0,
                "hectares_end": self.area,
                "implementation_time": self.activity.implementation_years,
                "capitalization_time": self.activity.capitalization_years,
                "rate_type": self.change_rate.name,
                "nitrous_constant": self.project.gwp.n2o,
                "ef_nitrous_som": self.som.value,
                "soc_start_default": self.soc_start.value,
                "soc_end_default": self.soc_w.value,
                "soc_start_tier_2": self.soc_t2_start,
                "soc_end_tier_2": self.soc_t2_w,
                "calculate_soc_som": self.calculate_soc_som_w,
                "fmg_start_default": self.fmg_start.value,
                "fmg_end_default": self.fmg_w.value,
                "fmg_start_tier_2": self.module_start.fmg_t2_start,
                "fmg_end_tier_2": self.module_w.fmg_t2_w,
                "flu_start_default": self.flu_start.value,
                "flu_end_default": self.flu_w.value,
                "flu_start_tier_2": self.module_start.flu_t2_start,
                "flu_end_tier_2": self.module_w.flu_t2_w,
                "fi_start_default": self.fi_start.value,
                "fi_end_default": self.fi_w.value,
                "fi_start_tier_2": self.module_start.fi_t2_start,
                "fi_end_tier_2": self.module_w.fi_t2_w,
                "delay": self.activity.delay,
                "calculate_biomass": self.calculate_biomass_w,
                "biomass_start_default": self.ef_start.biomass,
                "biomass_end_default": self.ef_w.biomass,
                "biomass_start_tier_2": self.module_start.biomass_t2_start,
                "biomass_end_tier_2": self.module_w.biomass_t2_w,
            }

            self.math_w = MathNotCultivatedLand(**self.inputs_w)
            self.math_w.calculate_emissions()

        if self.module.is_without():
            self.inputs_wo = {
                "hectares_start": 0,
                "hectares_end": self.area,
                "implementation_time": self.activity.implementation_years,
                "capitalization_time": self.activity.capitalization_years,
                "rate_type": self.change_rate.name,
                "nitrous_constant": self.project.gwp.n2o,
                "ef_nitrous_som": self.som.value,
                "soc_start_default": self.soc_start.value,
                "soc_end_default": self.soc_wo.value,
                "soc_start_tier_2": self.soc_t2_start,
                "soc_end_tier_2": self.soc_t2_wo,
                "calculate_soc_som": self.calculate_soc_som_wo,
                "fmg_start_default": self.fmg_start.value,
                "fmg_end_default": self.fmg_wo.value,
                "fmg_start_tier_2": self.module_start.fmg_t2_start,
                "fmg_end_tier_2": self.module_wo.fmg_t2_wo,
                "flu_start_default": self.flu_start.value,
                "flu_end_default": self.flu_wo.value,
                "flu_start_tier_2": self.module_start.flu_t2_start,
                "flu_end_tier_2": self.module_wo.flu_t2_wo,
                "fi_start_default": self.fi_start.value,
                "fi_end_default": self.fi_wo.value,
                "fi_start_tier_2": self.module_start.fi_t2_start,
                "fi_end_tier_2": self.module_wo.fi_t2_wo,
                "delay": self.activity.delay,
                "calculate_biomass": self.calculate_biomass_wo,
                "biomass_start_default": self.ef_start.biomass,
                "biomass_end_default": self.ef_wo.biomass,
                "biomass_start_tier_2": self.module_start.biomass_t2_start,
                "biomass_end_tier_2": self.module_wo.biomass_t2_wo,
            }

            self.math_wo = MathNotCultivatedLand(**self.inputs_wo)
            self.math_wo.calculate_emissions()

        self.results_start_w = self.math_start_w.result if self.math_start_w else MathResult(self.activity.implementation_years, self.activity.capitalization_years, self.activity.delay)
        self.results_start_wo = self.math_start_wo.result if self.math_start_wo else MathResult(self.activity.implementation_years, self.activity.capitalization_years, self.activity.delay)
        self.results_w = self.math_w.result if self.math_w else MathResult(self.activity.implementation_years, self.activity.capitalization_years, self.activity.delay)
        self.results_wo = self.math_wo.result if self.math_wo else MathResult(self.activity.implementation_years, self.activity.capitalization_years, self.activity.delay)

        if PLOT_GRAPHS:
            self.results_start_w.plot_emissions_and_aggregate_by_activity("settlement_start_w")
            self.results_start_wo.plot_emissions_and_aggregate_by_activity("settlement_start_wo")
            self.results_w.plot_emissions_and_aggregate_by_activity("settlement_w")
            self.results_wo.plot_emissions_and_aggregate_by_activity("settlement_wo")

        self.results_w += self.results_start_w
        self.results_wo += self.results_start_wo

        # Reverse-relation managers raise on unsaved Settlement instances
        # ("Settlement instance needs to have a primary key value before
        # this relationship can be used"). The permutation runner builds
        # Settlement unsaved to skip DB writes: when there's no pk, there
        # can be no related submodules to sum either.
        if self.module.pk:
            for building in self.module.buildings.all():
                r_w, r_wo = BuildingCalculator(building).calculate()

                self.results_w += r_w
                self.results_wo += r_wo

            for road in self.module.roads.all():
                r_w, r_wo = RoadCalculator(road).calculate()

                self.results_w += r_w
                self.results_wo += r_wo

            for infrastructure in self.module.other_infrastructures.all():
                r_w, r_wo = OtherInfrastructureCalculator(infrastructure).calculate()

                self.results_w += r_w
                self.results_wo += r_wo

        log.debug("END SettlementCalculator.calculate")
        return (self.results_w, self.results_wo)


class BuildingCalculator(BaseCalculator):
    """
    Calculator for buildings.
    """

    def __init__(self, input) -> None:
        super().__init__(input)
        self.module: Building

        self.ef: ipcc.BuildingEmissionFactor = ipcc.BuildingEmissionFactor()

    def get_defaults(self, calculate=False) -> dict:
        super().get_defaults(calculate)

        # TODO: What do we need the start scenario for?
        # TODO: Define if all the fields of an input are required after creation
        try:
            self.ef = ipcc.BuildingEmissionFactor.objects.get(building_type=self.module.building_type)
        except ipcc.BuildingEmissionFactor.DoesNotExist:
            missing_scenarios = utils.find_empty_scenarios(self.module, "ef_t2")
            if missing_scenarios:
                raise ValueError(f"Building Emission Factor for {self.module.building_type.name} does not exist. Please provide a tier 2 value for scenarios: {', '.join(missing_scenarios)}")

    def calculate(self) -> list[Result]:
        """
        Calculate emissions for a single Building module.
        """

        self.get_defaults()

        if self.module.is_with():
            self.inputs_w = {
                "ef_ipcc": self.ef.value,
                "ef_tier_2": self.module.ef_t2_w,
                "units_end": self.module.area_m2_w,
                "implementation_time": self.activity.implementation_years,
                "capitalization_time": self.activity.capitalization_years,
                "rate_type": self.change_rate.name,
                "delay": self.activity.delay,
            }

            self.math_w = MathRoads(**self.inputs_w)
            self.math_w.calculate_emissions()

        if self.module.is_without():
            self.inputs_wo = {
                "ef_ipcc": self.ef.value,
                "ef_tier_2": self.module.ef_t2_wo,
                "units_end": self.module.area_m2_wo,
                "implementation_time": self.activity.implementation_years,
                "capitalization_time": self.activity.capitalization_years,
                "rate_type": self.change_rate.name,
                "delay": self.activity.delay,
            }

            self.math_wo = MathRoads(**self.inputs_wo)
            self.math_wo.calculate_emissions()

        self.results_w = self.math_w.result if self.math_w else MathResult(self.activity.implementation_years, self.activity.capitalization_years, self.activity.delay)
        self.results_wo = self.math_wo.result if self.math_wo else MathResult(self.activity.implementation_years, self.activity.capitalization_years, self.activity.delay)

        results_tuple = (self.results_w, self.results_wo)

        return results_tuple


class RoadCalculator(BaseCalculator):
    """
    Calculator for roads.
    """

    def __init__(self, input) -> None:
        super().__init__(input)

        self.module: Road
        self.parent: Settlement = self.module.parent

        self.ef: ipcc.RoadEmissionFactor = ipcc.RoadEmissionFactor()

    def get_defaults(self, calculate=False) -> dict:
        super().get_defaults(calculate)

        try:
            self.ef = ipcc.RoadEmissionFactor.objects.get(road_type=self.module.road_type)
        except ipcc.RoadEmissionFactor.DoesNotExist:
            missing_scenarios = utils.find_empty_scenarios(self.module, "ef_t2")
            if missing_scenarios:
                raise ValueError(f"Road Emission Factor for {self.module.road_type} does not exist. Please provide a tier 2 value for scenarios: {', '.join(missing_scenarios)}")

    def calculate(self) -> list[Result]:
        """
        Calculate emissions for a single Road module.
        """

        self.get_defaults()

        self.results_w = MathResult(self.activity.implementation_years, self.activity.capitalization_years, self.activity.delay)
        self.results_wo = MathResult(self.activity.implementation_years, self.activity.capitalization_years, self.activity.delay)

        if self.parent.is_with():
            self.inputs_w = {
                "ef_ipcc": self.ef.value,
                "ef_tier_2": self.module.ef_t2_w,
                "units_end": (self.module.length_km_w * 1000) * self.module.width_m_w,
                "implementation_time": self.activity.implementation_years,
                "capitalization_time": self.activity.capitalization_years,
                "rate_type": self.change_rate.name,
                "delay": self.activity.delay,
            }

            self.math_w = MathRoads(**self.inputs_w)
            self.math_w.calculate_emissions()

        if self.parent.is_without():
            self.inputs_wo = {
                "ef_ipcc": self.ef.value,
                "ef_tier_2": self.module.ef_t2_wo,
                "units_end": (self.module.length_km_wo * 1000) * self.module.width_m_wo,
                "implementation_time": self.activity.implementation_years,
                "capitalization_time": self.activity.capitalization_years,
                "rate_type": self.change_rate.name,
                "delay": self.activity.delay,
            }

            self.math_wo = MathRoads(**self.inputs_wo)
            self.math_wo.calculate_emissions()

        self.results_w = self.math_w.result if self.math_w else MathResult(self.activity.implementation_years, self.activity.capitalization_years, self.activity.delay)
        self.results_wo = self.math_wo.result if self.math_wo else MathResult(self.activity.implementation_years, self.activity.capitalization_years, self.activity.delay)

        results_tuple = (self.results_w, self.results_wo)

        return results_tuple


class OtherInfrastructureCalculator(BaseCalculator):
    """
    Calculator for other infrastructure.
    """

    # IPCC has no default for other infrastructure, so the tier 2 value is mandatory. The math model falls
    # back to ef_ipcc when ef_tier_2 is falsy, so a None here would crash a tier 2 value of 0.
    NO_IPCC_EMISSION_FACTOR = 0.0

    def __init__(self, input) -> None:
        super().__init__(input)
        self.module: OtherInfrastructure

        self.ef: ipcc.BuildingEmissionFactor = ipcc.BuildingEmissionFactor()

    def get_defaults(self, calculate=False) -> dict:
        super().get_defaults(calculate)

        missing_scenarios = utils.find_empty_scenarios(self.module, "ef_t2")
        if missing_scenarios:
            raise ValueError(f"Infrastructure Emission Factor is missing. Please provide a tier 2 value for scenarios: {', '.join(missing_scenarios)}")

    def calculate(self) -> list[Result]:
        """
        Calculate emissions for a single Building module.
        """

        self.get_defaults()

        if self.module.is_with():
            self.inputs_w = {
                "ef_ipcc": self.NO_IPCC_EMISSION_FACTOR,
                "ef_tier_2": self.module.ef_t2_w,
                "units_end": self.module.area_m2_w,
                "implementation_time": self.activity.implementation_years,
                "capitalization_time": self.activity.capitalization_years,
                "rate_type": self.change_rate.name,
                "delay": self.activity.delay,
            }

            self.math_w = MathRoads(**self.inputs_w)
            self.math_w.calculate_emissions()

        if self.module.is_without():
            self.inputs_wo = {
                "ef_ipcc": self.NO_IPCC_EMISSION_FACTOR,
                "ef_tier_2": self.module.ef_t2_wo,
                "units_end": self.module.area_m2_wo,
                "implementation_time": self.activity.implementation_years,
                "capitalization_time": self.activity.capitalization_years,
                "rate_type": self.change_rate.name,
                "delay": self.activity.delay,
            }

            self.math_wo = MathRoads(**self.inputs_wo)
            self.math_wo.calculate_emissions()

        self.results_w = self.math_w.result if self.math_w else MathResult(self.activity.implementation_years, self.activity.capitalization_years, self.activity.delay)
        self.results_wo = self.math_wo.result if self.math_wo else MathResult(self.activity.implementation_years, self.activity.capitalization_years, self.activity.delay)

        results_tuple = (self.results_w, self.results_wo)

        return results_tuple


class LivestockCalculator(BaseCalculator):
    """
    Calculator for livestock

    # NOTE: The order_by=manure_management_type__name is to ensure that we are getting the correct order of the entities.
    This is because for each scenario the mathematical model is expecting a precise order,
    where each entry of [LivestockManureEF] matches an entry of [LivestockAnimalWasteManagementSystem]
    """

    def get_defaults(self, calculate=False) -> dict:
        super().get_defaults(calculate)

        module: Livestock = self.data

        country: Country = self.country
        climate: Climate = self.climate
        moisture: Moisture = self.moisture

        self.LEACHING_MULTI = ApplicationParameter.objects.get(name="leaching_multiplier").value
        self.volatilization_multi = ipcc.ManureManagementVolatilizationMultiplier.objects.get(moisture=moisture)

        # gas_head_calculation rescales the other systems by (1 - t2 PRP) / (1 - default PRP), which divides by
        # zero when the default PRP is 100%, whatever the tier 2 PRP or complementary type. Only a system tier 2 EF
        # skips that rescaling, and CH4 and N2O each need their own.
        PRP_T2_ERROR_MESSAGE = (
            "The default Pasture/Range/Paddock share for this livestock is 100%, so there is no other manure management system to assign the rest to. "
            "Leave the tier 2 PRP percentage empty, or enter both tier 2 CH4 and N2O emission factors."
        )

        if module.is_start():
            production_category_region_flt = {
                "livestock_production_type": module.livestock_production_type_start,
                "livestock_category_type": module.livestock_category_type,
                "ipcc_region": country.ipcc_region,
            }

            manure_ef_flt = {
                "livestock_category_type": module.livestock_category_type,
                "livestock_production_type": module.livestock_production_type_start,
                "climate": climate,
                "moisture": moisture,
            }

            ch4 = {
                "emission_type__name": utils.EmissionTypes.CH4.value,
            }

            n2o = {
                "emission_type__name": utils.EmissionTypes.N2O.value,
            }

            volatilization = {
                "emission_type__name": utils.EmissionTypes.N2O_VOLATILIZATION.value,
            }

            leaching = {
                "emission_type__name": utils.EmissionTypes.N2O_LEACHING.value,
            }

            prp = {
                "manure_management_type__name": utils.ManureManagementTypes.PRP.value,
            }

            # TAM
            self.tam_ch4_start = utils.get_or_raise(
                ipcc.LivestockTAM,
                production_category_region_flt,
                f"Could not find TAM (START) for {module.livestock_production_type_start.name}, {module.livestock_category_type.name}, {country.ipcc_region}",
            )

            # VSER
            self.vser_ch4_start = utils.get_or_raise(
                ipcc.LivestockVSER,
                production_category_region_flt,
                f"Could not find VSER (START) for {module.livestock_production_type_start.name}, {module.livestock_category_type.name}, {country.ipcc_region}",
            )

            # EF CH4 PRP
            self.ef_ch4_prp_start = utils.get_or_raise(
                ipcc.LivestockManureEF,
                manure_ef_flt | ch4 | prp,
                f"Could not find EF CH4 PRP (START) for {module.livestock_production_type_start.name}, {module.livestock_category_type.name}, {climate.name}, {moisture.name}",
            )

            # EF CH4 PRP of other systems
            self.ef_ch4_systems_start = (
                utils.get_or_raise(
                    ipcc.LivestockManureEF,
                    manure_ef_flt | ch4,
                    f"Could not find EF CH4 Systems (START) for {module.livestock_production_type_start.name}, {module.livestock_category_type.name}, {climate.name}, {moisture.name}",
                    method="filter",
                )
                .exclude(**prp)
                .order_by("manure_management_type__name")
            )
            self.ef_ch4_system_values_start = [system.value for system in self.ef_ch4_systems_start]
            # Set all None values to 0
            self.ef_ch4_system_values_start = [0 if v is None else v for v in self.ef_ch4_system_values_start]

            # Animal Waste PRP
            self.animal_waste_prp_start = utils.get_or_raise(
                ipcc.LivestockAWMS,
                production_category_region_flt | prp | {"manure_management_type__name": utils.ManureManagementTypes.PRP.value},
                f"Could not find Animal Waste PRP (START) for {module.livestock_production_type_start.name}, {module.livestock_category_type.name}, {country.ipcc_region}",
            )
            
            if (
                module.prp_percentage_t2_start is not None
                and self.animal_waste_prp_start.value == 100
                and (module.emission_factor_ch4_t2_start is None or module.emission_factor_n2o_t2_start is None)
            ):
                raise ValueError(PRP_T2_ERROR_MESSAGE)

            # Animal Waste PRP of other systems
            self.animal_waste_management_systems_start = (
                utils.get_or_raise(
                    ipcc.LivestockAWMS,
                    production_category_region_flt,
                    f"Could not find Animal Waste Management Systems (START) for {module.livestock_production_type_start.name}, {module.livestock_category_type.name}, {country.ipcc_region}",
                    method="filter",
                )
                .exclude(**prp)
                .order_by("manure_management_type__name")
            )
            self.animal_waste_management_systems_values_start = [system.value for system in self.animal_waste_management_systems_start]
            # Set all None values to 0
            self.animal_waste_management_systems_values_start = [0 if v is None else v for v in self.animal_waste_management_systems_values_start]

            # Enteric CH4
            self.enteric_ch4_start = utils.get_or_raise(
                ipcc.MethaneEntericFermentationFactor,
                production_category_region_flt,
                f"Could not find Enteric CH4 (START) for {module.livestock_production_type_start.name}, {module.livestock_category_type.name}, {country.ipcc_region}",
            )

            # PRP N2O Direct EF
            self.prp_n2o_direct_ef_start = utils.get_or_raise(
                ipcc.LivestockManureEF,
                manure_ef_flt | n2o | prp,
                f"Could not find PRP N2O Direct EF (START) for {module.livestock_production_type_start.name}, {module.livestock_category_type.name}, {climate.name}, {moisture.name}",
            )

            # PRP N2O Volatilization EF
            self.prp_n2o_volatilization_ef_start = utils.get_or_raise(
                ipcc.LivestockManureEF,
                manure_ef_flt | prp | volatilization,
                f"Could not find PRP N2O Volatilization EF (START) for {module.livestock_production_type_start.name}, {module.livestock_category_type.name}, {climate.name}, {moisture.name}",
            )

            # PRP N2O Leaching EF
            self.prp_n2o_leaching_ef_start = utils.get_or_raise(
                ipcc.LivestockManureEF,
                manure_ef_flt | prp | leaching,
                f"Could not find PRP N2O Leaching EF (START) for {module.livestock_production_type_start.name}, {module.livestock_category_type.name}, {climate.name}, {moisture.name}",
            )

            # PRP N2O Direct EF of other systems
            self.ef_n2o_direct_systems_start = (
                utils.get_or_raise(
                    ipcc.LivestockManureEF,
                    manure_ef_flt | n2o,
                    f"Could not find N2O Direct EF (START) for {module.livestock_production_type_start.name}, {module.livestock_category_type.name}, {climate.name}, {moisture.name}",
                    method="filter",
                )
                .exclude(**prp)
                .order_by("manure_management_type__name")
            )
            self.ef_n2o_direct_systems_start = [s.value for s in self.ef_n2o_direct_systems_start]
            # Set all None values to 0
            self.ef_n2o_direct_systems_start = [0 if v is None else v for v in self.ef_n2o_direct_systems_start]

            # PRP N2O Volatilization EF of other systems
            self.ef_n2o_volatilization_systems_start = (
                utils.get_or_raise(
                    ipcc.LivestockManureEF,
                    manure_ef_flt | volatilization,
                    f"Could not find N2O Volatilization EF (START) for {module.livestock_production_type_start.name}, {module.livestock_category_type.name}, {climate.name}, {moisture.name}",
                    method="filter",
                )
                .exclude(**prp)
                .order_by("manure_management_type__name")
            )
            self.ef_n2o_volatilization_systems_start = [s.value for s in self.ef_n2o_volatilization_systems_start]
            # Set all None values to 0
            self.ef_n2o_volatilization_systems_start = [0 if v is None else v for v in self.ef_n2o_volatilization_systems_start]

            # PRP N2O Leaching EF of other systems
            self.ef_n2o_leaching_systems_start = (
                utils.get_or_raise(
                    ipcc.LivestockManureEF,
                    manure_ef_flt | leaching,
                    f"Could not find N2O Leaching EF (START) for {module.livestock_production_type_start.name}, {module.livestock_category_type.name}, {climate.name}, {moisture.name}",
                    method="filter",
                )
                .exclude(**prp)
                .order_by("manure_management_type__name")
            )
            self.ef_n2o_leaching_systems_start = [s.value for s in self.ef_n2o_leaching_systems_start]
            # Set all None values to 0
            self.ef_n2o_leaching_systems_start = [0 if v is None else v for v in self.ef_n2o_leaching_systems_start]

            # NER
            self.ner_start = utils.get_or_raise(
                ipcc.LivestockNER,
                production_category_region_flt,
                f"Could not find NER (START) for {module.livestock_production_type_start.name}, {module.livestock_category_type.name}, {country.ipcc_region}",
            )

            # Complementary Manure Management

            self.n2o_ef_t2_start = None
            self.n2o_volatilization_ef_t2_start = None
            self.n2o_leaching_ef_t2_start = None
            self.ch4_ef_t2_start = None

            complementary_mm = {"manure_management_type": module.complementary_manure_management_type_start}

            if module.complementary_manure_management_type_start is not None:
                self.n2o_ef_t2_start = utils.get_or_raise(
                    ipcc.LivestockManureEF,
                    manure_ef_flt | n2o | complementary_mm,
                    f"Could not find N2O EF (START) for {module.livestock_production_type_start.name}, {module.livestock_category_type.name}, {climate.name}, {moisture.name}",
                )
                if self.n2o_ef_t2_start:
                    self.n2o_ef_t2_start = self.n2o_ef_t2_start.value

                self.n2o_volatilization_ef_t2_start = utils.get_or_raise(
                    ipcc.LivestockManureEF,
                    manure_ef_flt | volatilization | complementary_mm,
                    f"Could not find N2O Volatilization EF (START) for {module.livestock_production_type_start.name}, {module.livestock_category_type.name}, {climate.name}, {moisture.name}",
                )
                if self.n2o_volatilization_ef_t2_start:
                    self.n2o_volatilization_ef_t2_start = self.n2o_volatilization_ef_t2_start.value

                self.n2o_leaching_ef_t2_start = utils.get_or_raise(
                    ipcc.LivestockManureEF,
                    manure_ef_flt | leaching | complementary_mm,
                    f"Could not find N2O Leaching EF (START) for {module.livestock_production_type_start.name}, {module.livestock_category_type.name}, {climate.name}, {moisture.name}",
                )
                if self.n2o_leaching_ef_t2_start:
                    self.n2o_leaching_ef_t2_start = self.n2o_leaching_ef_t2_start.value

                self.ch4_ef_t2_start = utils.get_or_raise(
                    ipcc.LivestockManureEF,
                    manure_ef_flt | ch4 | complementary_mm,
                    f"Could not find CH4 EF (START) for {module.livestock_production_type_start.name}, {module.livestock_category_type.name}, {climate.name}, {moisture.name}",
                )
                if self.ch4_ef_t2_start:
                    self.ch4_ef_t2_start = self.ch4_ef_t2_start.value

                # System for complementary manure management
                self.ef_ch4_systems_start = utils.get_or_raise(
                    ipcc.LivestockManureEF,
                    manure_ef_flt | ch4 | complementary_mm,
                    f"Could not find EF CH4 Systems (START) for {module.livestock_production_type_start.name}, {module.livestock_category_type.name}, {climate.name}, {moisture.name}",
                    method="get",
                )
                self.ef_ch4_system_values_start = [self.ef_ch4_systems_start.value if self.ef_ch4_systems_start.value else 0]

                # Percentage for complementary manure management
                self.animal_waste_management_systems_start = utils.get_or_raise(
                    ipcc.LivestockAWMS,
                    production_category_region_flt | complementary_mm,
                    f"Could not find Animal Waste Management Systems (START) for {module.livestock_production_type_start.name}, {module.livestock_category_type.name}, {country.ipcc_region}",
                    method="get",
                )
                self.animal_waste_management_systems_values_start = [self.animal_waste_management_systems_start.value if self.animal_waste_management_systems_start.value else 0]

                # PRP N2O Direct EF of other systems
                self.ef_n2o_direct_systems_start = utils.get_or_raise(
                    ipcc.LivestockManureEF,
                    manure_ef_flt | n2o | complementary_mm,
                    f"Could not find N2O Direct EF (START) for {module.livestock_production_type_start.name}, {module.livestock_category_type.name}, {climate.name}, {moisture.name}",
                    method="get",
                )
                self.ef_n2o_direct_systems_start = [self.ef_n2o_direct_systems_start.value if self.ef_n2o_direct_systems_start.value else 0]

                # PRP N2O Volatilization EF of other systems
                self.ef_n2o_volatilization_systems_start = utils.get_or_raise(
                    ipcc.LivestockManureEF,
                    manure_ef_flt | volatilization | complementary_mm,
                    f"Could not find N2O Volatilization EF (START) for {module.livestock_production_type_start.name}, {module.livestock_category_type.name}, {climate.name}, {moisture.name}",
                    method="get",
                )
                self.ef_n2o_volatilization_systems_start = [self.ef_n2o_volatilization_systems_start.value if self.ef_n2o_volatilization_systems_start.value else 0]

                # PRP N2O Leaching EF of other systems
                self.ef_n2o_leaching_systems_start = utils.get_or_raise(
                    ipcc.LivestockManureEF,
                    manure_ef_flt | leaching | complementary_mm,
                    f"Could not find N2O Leaching EF (START) for {module.livestock_production_type_start.name}, {module.livestock_category_type.name}, {climate.name}, {moisture.name}",
                    method="get",
                )
                self.ef_n2o_leaching_systems_start = [self.ef_n2o_leaching_systems_start.value if self.ef_n2o_leaching_systems_start.value else 0]

        if module.is_with():
            production_category_region_flt = {
                "livestock_production_type": module.livestock_production_type_w,
                "livestock_category_type": module.livestock_category_type,
                "ipcc_region": country.ipcc_region,
            }

            manure_ef_flt = {
                "livestock_category_type": module.livestock_category_type,
                "livestock_production_type": module.livestock_production_type_w,
                "climate": climate,
                "moisture": moisture,
            }

            ch4 = {
                "emission_type__name": utils.EmissionTypes.CH4.value,
            }

            n2o = {
                "emission_type__name": utils.EmissionTypes.N2O.value,
            }

            volatilization = {
                "emission_type__name": utils.EmissionTypes.N2O_VOLATILIZATION.value,
            }

            leaching = {
                "emission_type__name": utils.EmissionTypes.N2O_LEACHING.value,
            }

            prp = {
                "manure_management_type__name": utils.ManureManagementTypes.PRP.value,
            }

            # TAM
            self.tam_ch4_w = utils.get_or_raise(
                ipcc.LivestockTAM,
                production_category_region_flt,
                f"Could not find TAM (START) for {module.livestock_production_type_w.name}, {module.livestock_category_type.name}, {country.ipcc_region}",
            )

            # VSER
            self.vser_ch4_w = utils.get_or_raise(
                ipcc.LivestockVSER,
                production_category_region_flt,
                f"Could not find VSER (START) for {module.livestock_production_type_w.name}, {module.livestock_category_type.name}, {country.ipcc_region}",
            )

            # EF CH4 PRP
            self.ef_ch4_prp_w = utils.get_or_raise(
                ipcc.LivestockManureEF,
                manure_ef_flt | ch4 | prp,
                f"Could not find EF CH4 PRP (START) for {module.livestock_production_type_w.name}, {module.livestock_category_type.name}, {climate.name}, {moisture.name}",
            )

            # EF CH4 PRP of other systems
            self.ef_ch4_systems_w = (
                utils.get_or_raise(
                    ipcc.LivestockManureEF,
                    manure_ef_flt | ch4,
                    f"Could not find EF CH4 Systems (START) for {module.livestock_production_type_w.name}, {module.livestock_category_type.name}, {climate.name}, {moisture.name}",
                    method="filter",
                )
                .exclude(**prp)
                .order_by("manure_management_type__name")
            )
            self.ef_ch4_system_values_w = [system.value for system in self.ef_ch4_systems_w]
            # Set all None values to 0
            self.ef_ch4_system_values_w = [0 if v is None else v for v in self.ef_ch4_system_values_w]

            # Animal Waste PRP
            self.animal_waste_prp_w = utils.get_or_raise(
                ipcc.LivestockAWMS,
                production_category_region_flt | prp | {"manure_management_type__name": utils.ManureManagementTypes.PRP.value},
                f"Could not find Animal Waste PRP (START) for {module.livestock_production_type_w.name}, {module.livestock_category_type.name}, {country.ipcc_region}",
            )
            
            if (
                module.prp_percentage_t2_w is not None
                and self.animal_waste_prp_w.value == 100
                and (module.emission_factor_ch4_t2_w is None or module.emission_factor_n2o_t2_w is None)
            ):
                raise ValueError(PRP_T2_ERROR_MESSAGE)

            # Animal Waste PRP of other systems
            self.animal_waste_management_systems_w = (
                utils.get_or_raise(
                    ipcc.LivestockAWMS,
                    production_category_region_flt,
                    f"Could not find Animal Waste Management Systems (START) for {module.livestock_production_type_w.name}, {module.livestock_category_type.name}, {country.ipcc_region}",
                    method="filter",
                )
                .exclude(**prp)
                .order_by("manure_management_type__name")
            )
            self.animal_waste_management_systems_values_w = [system.value for system in self.animal_waste_management_systems_w]
            # Set all None values to 0
            self.animal_waste_management_systems_values_w = [0 if v is None else v for v in self.animal_waste_management_systems_values_w]

            # Enteric CH4
            self.enteric_ch4_w = utils.get_or_raise(
                ipcc.MethaneEntericFermentationFactor,
                production_category_region_flt,
                f"Could not find Enteric CH4 (START) for {module.livestock_production_type_w.name}, {module.livestock_category_type.name}, {country.ipcc_region}",
            )

            # PRP N2O Direct EF
            self.prp_n2o_direct_ef_w = utils.get_or_raise(
                ipcc.LivestockManureEF,
                manure_ef_flt | n2o | prp,
                f"Could not find PRP N2O Direct EF (START) for {module.livestock_production_type_w.name}, {module.livestock_category_type.name}, {climate.name}, {moisture.name}",
            )

            # PRP N2O Volatilization EF
            self.prp_n2o_volatilization_ef_w = utils.get_or_raise(
                ipcc.LivestockManureEF,
                manure_ef_flt | prp | volatilization,
                f"Could not find PRP N2O Volatilization EF (START) for {module.livestock_production_type_w.name}, {module.livestock_category_type.name}, {climate.name}, {moisture.name}",
            )

            # PRP N2O Leaching EF
            self.prp_n2o_leaching_ef_w = utils.get_or_raise(
                ipcc.LivestockManureEF,
                manure_ef_flt | prp | leaching,
                f"Could not find PRP N2O Leaching EF (START) for {module.livestock_production_type_w.name}, {module.livestock_category_type.name}, {climate.name}, {moisture.name}",
            )

            # PRP N2O Direct EF of other systems
            self.ef_n2o_direct_systems_w = (
                utils.get_or_raise(
                    ipcc.LivestockManureEF,
                    manure_ef_flt | n2o,
                    f"Could not find N2O Direct EF (START) for {module.livestock_production_type_w.name}, {module.livestock_category_type.name}, {climate.name}, {moisture.name}",
                    method="filter",
                )
                .exclude(**prp)
                .order_by("manure_management_type__name")
            )
            self.ef_n2o_direct_systems_w = [s.value for s in self.ef_n2o_direct_systems_w]
            # Set all None values to 0
            self.ef_n2o_direct_systems_w = [0 if v is None else v for v in self.ef_n2o_direct_systems_w]

            # PRP N2O Volatilization EF of other systems
            self.ef_n2o_volatilization_systems_w = (
                utils.get_or_raise(
                    ipcc.LivestockManureEF,
                    manure_ef_flt | volatilization,
                    f"Could not find N2O Volatilization EF (START) for {module.livestock_production_type_w.name}, {module.livestock_category_type.name}, {climate.name}, {moisture.name}",
                    method="filter",
                )
                .exclude(**prp)
                .order_by("manure_management_type__name")
            )
            self.ef_n2o_volatilization_systems_w = [s.value for s in self.ef_n2o_volatilization_systems_w]
            # Set all None values to 0
            self.ef_n2o_volatilization_systems_w = [0 if v is None else v for v in self.ef_n2o_volatilization_systems_w]

            # PRP N2O Leaching EF of other systems
            self.ef_n2o_leaching_systems_w = (
                utils.get_or_raise(
                    ipcc.LivestockManureEF,
                    manure_ef_flt | leaching,
                    f"Could not find N2O Leaching EF (START) for {module.livestock_production_type_w.name}, {module.livestock_category_type.name}, {climate.name}, {moisture.name}",
                    method="filter",
                )
                .exclude(**prp)
                .order_by("manure_management_type__name")
            )
            self.ef_n2o_leaching_systems_w = [s.value for s in self.ef_n2o_leaching_systems_w]
            # Set all None values to 0
            self.ef_n2o_leaching_systems_w = [0 if v is None else v for v in self.ef_n2o_leaching_systems_w]

            # NER
            self.ner_w = utils.get_or_raise(
                ipcc.LivestockNER,
                production_category_region_flt,
                f"Could not find NER (START) for {module.livestock_production_type_w.name}, {module.livestock_category_type.name}, {country.ipcc_region}",
            )

            # Complementary Manure Management

            self.n2o_ef_t2_w = None
            self.n2o_volatilization_ef_t2_w = None
            self.n2o_leaching_ef_t2_w = None
            self.ch4_ef_t2_w = None

            complementary_mm = {"manure_management_type": module.complementary_manure_management_type_w}

            if module.complementary_manure_management_type_w is not None:
                self.n2o_ef_t2_w = utils.get_or_raise(
                    ipcc.LivestockManureEF,
                    manure_ef_flt | n2o | complementary_mm,
                    f"Could not find N2O EF (START) for {module.livestock_production_type_w.name}, {module.livestock_category_type.name}, {climate.name}, {moisture.name}",
                )
                if self.n2o_ef_t2_w:
                    self.n2o_ef_t2_w = self.n2o_ef_t2_w.value

                self.n2o_volatilization_ef_t2_w = utils.get_or_raise(
                    ipcc.LivestockManureEF,
                    manure_ef_flt | volatilization | complementary_mm,
                    f"Could not find N2O Volatilization EF (START) for {module.livestock_production_type_w.name}, {module.livestock_category_type.name}, {climate.name}, {moisture.name}",
                )
                if self.n2o_volatilization_ef_t2_w:
                    self.n2o_volatilization_ef_t2_w = self.n2o_volatilization_ef_t2_w.value

                self.n2o_leaching_ef_t2_w = utils.get_or_raise(
                    ipcc.LivestockManureEF,
                    manure_ef_flt | leaching | complementary_mm,
                    f"Could not find N2O Leaching EF (START) for {module.livestock_production_type_w.name}, {module.livestock_category_type.name}, {climate.name}, {moisture.name}",
                )
                if self.n2o_leaching_ef_t2_w:
                    self.n2o_leaching_ef_t2_w = self.n2o_leaching_ef_t2_w.value

                self.ch4_ef_t2_w = utils.get_or_raise(
                    ipcc.LivestockManureEF,
                    manure_ef_flt | ch4 | complementary_mm,
                    f"Could not find CH4 EF (START) for {module.livestock_production_type_w.name}, {module.livestock_category_type.name}, {climate.name}, {moisture.name}",
                )
                if self.ch4_ef_t2_w:
                    self.ch4_ef_t2_w = self.ch4_ef_t2_w.value

                # System for complementary manure management
                self.ef_ch4_systems_w = utils.get_or_raise(
                    ipcc.LivestockManureEF,
                    manure_ef_flt | ch4 | complementary_mm,
                    f"Could not find EF CH4 Systems (START) for {module.livestock_production_type_w.name}, {module.livestock_category_type.name}, {climate.name}, {moisture.name}",
                    method="get",
                )
                self.ef_ch4_system_values_w = [self.ef_ch4_systems_w.value if self.ef_ch4_systems_w.value else 0]

                # Percentage for complementary manure management
                self.animal_waste_management_systems_w = utils.get_or_raise(
                    ipcc.LivestockAWMS,
                    production_category_region_flt | complementary_mm,
                    f"Could not find Animal Waste Management Systems (START) for {module.livestock_production_type_w.name}, {module.livestock_category_type.name}, {country.ipcc_region}",
                    method="get",
                )
                self.animal_waste_management_systems_values_w = [self.animal_waste_management_systems_w.value if self.animal_waste_management_systems_w.value else 0]

                # PRP N2O Direct EF of other systems
                self.ef_n2o_direct_systems_w = utils.get_or_raise(
                    ipcc.LivestockManureEF,
                    manure_ef_flt | n2o | complementary_mm,
                    f"Could not find N2O Direct EF (START) for {module.livestock_production_type_w.name}, {module.livestock_category_type.name}, {climate.name}, {moisture.name}",
                    method="get",
                )
                self.ef_n2o_direct_systems_w = [self.ef_n2o_direct_systems_w.value if self.ef_n2o_direct_systems_w.value else 0]

                # PRP N2O Volatilization EF of other systems
                self.ef_n2o_volatilization_systems_w = utils.get_or_raise(
                    ipcc.LivestockManureEF,
                    manure_ef_flt | volatilization | complementary_mm,
                    f"Could not find N2O Volatilization EF (START) for {module.livestock_production_type_w.name}, {module.livestock_category_type.name}, {climate.name}, {moisture.name}",
                    method="get",
                )
                self.ef_n2o_volatilization_systems_w = [self.ef_n2o_volatilization_systems_w.value if self.ef_n2o_volatilization_systems_w.value else 0]

                # PRP N2O Leaching EF of other systems
                self.ef_n2o_leaching_systems_w = utils.get_or_raise(
                    ipcc.LivestockManureEF,
                    manure_ef_flt | leaching | complementary_mm,
                    f"Could not find N2O Leaching EF (START) for {module.livestock_production_type_w.name}, {module.livestock_category_type.name}, {climate.name}, {moisture.name}",
                    method="get",
                )
                self.ef_n2o_leaching_systems_w = [self.ef_n2o_leaching_systems_w.value if self.ef_n2o_leaching_systems_w.value else 0]

        if module.is_without():
            production_category_region_flt = {
                "livestock_production_type": module.livestock_production_type_wo,
                "livestock_category_type": module.livestock_category_type,
                "ipcc_region": country.ipcc_region,
            }

            manure_ef_flt = {
                "livestock_category_type": module.livestock_category_type,
                "livestock_production_type": module.livestock_production_type_wo,
                "climate": climate,
                "moisture": moisture,
            }

            ch4 = {
                "emission_type__name": utils.EmissionTypes.CH4.value,
            }

            n2o = {
                "emission_type__name": utils.EmissionTypes.N2O.value,
            }

            volatilization = {
                "emission_type__name": utils.EmissionTypes.N2O_VOLATILIZATION.value,
            }

            leaching = {
                "emission_type__name": utils.EmissionTypes.N2O_LEACHING.value,
            }

            prp = {
                "manure_management_type__name": utils.ManureManagementTypes.PRP.value,
            }

            # TAM
            self.tam_ch4_wo = utils.get_or_raise(
                ipcc.LivestockTAM,
                production_category_region_flt,
                f"Could not find TAM (START) for {module.livestock_production_type_wo.name}, {module.livestock_category_type.name}, {country.ipcc_region}",
            )

            # VSER
            self.vser_ch4_wo = utils.get_or_raise(
                ipcc.LivestockVSER,
                production_category_region_flt,
                f"Could not find VSER (START) for {module.livestock_production_type_wo.name}, {module.livestock_category_type.name}, {country.ipcc_region}",
            )

            # EF CH4 PRP
            self.ef_ch4_prp_wo = utils.get_or_raise(
                ipcc.LivestockManureEF,
                manure_ef_flt | ch4 | prp,
                f"Could not find EF CH4 PRP (START) for {module.livestock_production_type_wo.name}, {module.livestock_category_type.name}, {climate.name}, {moisture.name}",
            )

            # EF CH4 PRP of other systems
            self.ef_ch4_systems_wo = (
                utils.get_or_raise(
                    ipcc.LivestockManureEF,
                    manure_ef_flt | ch4,
                    f"Could not find EF CH4 Systems (START) for {module.livestock_production_type_wo.name}, {module.livestock_category_type.name}, {climate.name}, {moisture.name}",
                    method="filter",
                )
                .exclude(**prp)
                .order_by("manure_management_type__name")
            )
            self.ef_ch4_system_values_wo = [system.value for system in self.ef_ch4_systems_wo]
            # Set all None values to 0
            self.ef_ch4_system_values_wo = [0 if v is None else v for v in self.ef_ch4_system_values_wo]

            # Animal Waste PRP
            self.animal_waste_prp_wo = utils.get_or_raise(
                ipcc.LivestockAWMS,
                production_category_region_flt | prp | {"manure_management_type__name": utils.ManureManagementTypes.PRP.value},
                f"Could not find Animal Waste PRP (START) for {module.livestock_production_type_wo.name}, {module.livestock_category_type.name}, {country.ipcc_region}",
            )
                
            if (
                module.prp_percentage_t2_wo is not None
                and self.animal_waste_prp_wo.value == 100
                and (module.emission_factor_ch4_t2_wo is None or module.emission_factor_n2o_t2_wo is None)
            ):
                raise ValueError(PRP_T2_ERROR_MESSAGE)

            # Animal Waste PRP of other systems
            self.animal_waste_management_systems_wo = (
                utils.get_or_raise(
                    ipcc.LivestockAWMS,
                    production_category_region_flt,
                    f"Could not find Animal Waste Management Systems (START) for {module.livestock_production_type_wo.name}, {module.livestock_category_type.name}, {country.ipcc_region}",
                    method="filter",
                )
                .exclude(**prp)
                .order_by("manure_management_type__name")
            )
            self.animal_waste_management_systems_values_wo = [system.value for system in self.animal_waste_management_systems_wo]
            # Set all None values to 0
            self.animal_waste_management_systems_values_wo = [0 if v is None else v for v in self.animal_waste_management_systems_values_wo]

            # Enteric CH4
            self.enteric_ch4_wo = utils.get_or_raise(
                ipcc.MethaneEntericFermentationFactor,
                production_category_region_flt,
                f"Could not find Enteric CH4 (START) for {module.livestock_production_type_wo.name}, {module.livestock_category_type.name}, {country.ipcc_region}",
            )

            # PRP N2O Direct EF
            self.prp_n2o_direct_ef_wo = utils.get_or_raise(
                ipcc.LivestockManureEF,
                manure_ef_flt | n2o | prp,
                f"Could not find PRP N2O Direct EF (START) for {module.livestock_production_type_wo.name}, {module.livestock_category_type.name}, {climate.name}, {moisture.name}",
            )

            # PRP N2O Volatilization EF
            self.prp_n2o_volatilization_ef_wo = utils.get_or_raise(
                ipcc.LivestockManureEF,
                manure_ef_flt | prp | volatilization,
                f"Could not find PRP N2O Volatilization EF (START) for {module.livestock_production_type_wo.name}, {module.livestock_category_type.name}, {climate.name}, {moisture.name}",
            )

            # PRP N2O Leaching EF
            self.prp_n2o_leaching_ef_wo = utils.get_or_raise(
                ipcc.LivestockManureEF,
                manure_ef_flt | prp | leaching,
                f"Could not find PRP N2O Leaching EF (START) for {module.livestock_production_type_wo.name}, {module.livestock_category_type.name}, {climate.name}, {moisture.name}",
            )

            # PRP N2O Direct EF of other systems
            self.ef_n2o_direct_systems_wo = (
                utils.get_or_raise(
                    ipcc.LivestockManureEF,
                    manure_ef_flt | n2o,
                    f"Could not find N2O Direct EF (START) for {module.livestock_production_type_wo.name}, {module.livestock_category_type.name}, {climate.name}, {moisture.name}",
                    method="filter",
                )
                .exclude(**prp)
                .order_by("manure_management_type__name")
            )
            self.ef_n2o_direct_systems_wo = [s.value for s in self.ef_n2o_direct_systems_wo]
            # Set all None values to 0
            self.ef_n2o_direct_systems_wo = [0 if v is None else v for v in self.ef_n2o_direct_systems_wo]

            # PRP N2O Volatilization EF of other systems
            self.ef_n2o_volatilization_systems_wo = (
                utils.get_or_raise(
                    ipcc.LivestockManureEF,
                    manure_ef_flt | volatilization,
                    f"Could not find N2O Volatilization EF (START) for {module.livestock_production_type_wo.name}, {module.livestock_category_type.name}, {climate.name}, {moisture.name}",
                    method="filter",
                )
                .exclude(**prp)
                .order_by("manure_management_type__name")
            )
            self.ef_n2o_volatilization_systems_wo = [s.value for s in self.ef_n2o_volatilization_systems_wo]
            # Set all None values to 0
            self.ef_n2o_volatilization_systems_wo = [0 if v is None else v for v in self.ef_n2o_volatilization_systems_wo]

            # PRP N2O Leaching EF of other systems
            self.ef_n2o_leaching_systems_wo = (
                utils.get_or_raise(
                    ipcc.LivestockManureEF,
                    manure_ef_flt | leaching,
                    f"Could not find N2O Leaching EF (START) for {module.livestock_production_type_wo.name}, {module.livestock_category_type.name}, {climate.name}, {moisture.name}",
                    method="filter",
                )
                .exclude(**prp)
                .order_by("manure_management_type__name")
            )
            self.ef_n2o_leaching_systems_wo = [s.value for s in self.ef_n2o_leaching_systems_wo]
            # Set all None values to 0
            self.ef_n2o_leaching_systems_wo = [0 if v is None else v for v in self.ef_n2o_leaching_systems_wo]

            # NER
            self.ner_wo = utils.get_or_raise(
                ipcc.LivestockNER,
                production_category_region_flt,
                f"Could not find NER (START) for {module.livestock_production_type_wo.name}, {module.livestock_category_type.name}, {country.ipcc_region}",
            )

            # Complementary Manure Management

            self.n2o_ef_t2_wo = None
            self.n2o_volatilization_ef_t2_wo = None
            self.n2o_leaching_ef_t2_wo = None
            self.ch4_ef_t2_wo = None

            complementary_mm = {"manure_management_type": module.complementary_manure_management_type_wo}

            if module.complementary_manure_management_type_wo is not None:
                self.n2o_ef_t2_wo = utils.get_or_raise(
                    ipcc.LivestockManureEF,
                    manure_ef_flt | n2o | complementary_mm,
                    f"Could not find N2O EF (START) for {module.livestock_production_type_wo.name}, {module.livestock_category_type.name}, {climate.name}, {moisture.name}",
                )
                if self.n2o_ef_t2_wo:
                    self.n2o_ef_t2_wo = self.n2o_ef_t2_wo.value

                self.n2o_volatilization_ef_t2_wo = utils.get_or_raise(
                    ipcc.LivestockManureEF,
                    manure_ef_flt | volatilization | complementary_mm,
                    f"Could not find N2O Volatilization EF (START) for {module.livestock_production_type_wo.name}, {module.livestock_category_type.name}, {climate.name}, {moisture.name}",
                )
                if self.n2o_volatilization_ef_t2_wo:
                    self.n2o_volatilization_ef_t2_wo = self.n2o_volatilization_ef_t2_wo.value

                self.n2o_leaching_ef_t2_wo = utils.get_or_raise(
                    ipcc.LivestockManureEF,
                    manure_ef_flt | leaching | complementary_mm,
                    f"Could not find N2O Leaching EF (START) for {module.livestock_production_type_wo.name}, {module.livestock_category_type.name}, {climate.name}, {moisture.name}",
                )
                if self.n2o_leaching_ef_t2_wo:
                    self.n2o_leaching_ef_t2_wo = self.n2o_leaching_ef_t2_wo.value

                self.ch4_ef_t2_wo = utils.get_or_raise(
                    ipcc.LivestockManureEF,
                    manure_ef_flt | ch4 | complementary_mm,
                    f"Could not find CH4 EF (START) for {module.livestock_production_type_wo.name}, {module.livestock_category_type.name}, {climate.name}, {moisture.name}",
                )
                if self.ch4_ef_t2_wo:
                    self.ch4_ef_t2_wo = self.ch4_ef_t2_wo.value

                # System for complementary manure management
                self.ef_ch4_systems_wo = utils.get_or_raise(
                    ipcc.LivestockManureEF,
                    manure_ef_flt | ch4 | complementary_mm,
                    f"Could not find EF CH4 Systems (START) for {module.livestock_production_type_wo.name}, {module.livestock_category_type.name}, {climate.name}, {moisture.name}",
                    method="get",
                )
                self.ef_ch4_system_values_wo = [self.ef_ch4_systems_wo.value if self.ef_ch4_systems_wo.value else 0]

                # Percentage for complementary manure management
                self.animal_waste_management_systems_wo = utils.get_or_raise(
                    ipcc.LivestockAWMS,
                    production_category_region_flt | complementary_mm,
                    f"Could not find Animal Waste Management Systems (START) for {module.livestock_production_type_wo.name}, {module.livestock_category_type.name}, {country.ipcc_region}",
                    method="get",
                )
                self.animal_waste_management_systems_values_wo = [self.animal_waste_management_systems_wo.value if self.animal_waste_management_systems_wo.value else 0]

                # PRP N2O Direct EF of other systems
                self.ef_n2o_direct_systems_wo = utils.get_or_raise(
                    ipcc.LivestockManureEF,
                    manure_ef_flt | n2o | complementary_mm,
                    f"Could not find N2O Direct EF (START) for {module.livestock_production_type_wo.name}, {module.livestock_category_type.name}, {climate.name}, {moisture.name}",
                    method="get",
                )
                self.ef_n2o_direct_systems_wo = [self.ef_n2o_direct_systems_wo.value if self.ef_n2o_direct_systems_wo.value else 0]

                # PRP N2O Volatilization EF of other systems
                self.ef_n2o_volatilization_systems_wo = utils.get_or_raise(
                    ipcc.LivestockManureEF,
                    manure_ef_flt | volatilization | complementary_mm,
                    f"Could not find N2O Volatilization EF (START) for {module.livestock_production_type_wo.name}, {module.livestock_category_type.name}, {climate.name}, {moisture.name}",
                    method="get",
                )
                self.ef_n2o_volatilization_systems_wo = [self.ef_n2o_volatilization_systems_wo.value if self.ef_n2o_volatilization_systems_wo.value else 0]

                # PRP N2O Leaching EF of other systems
                self.ef_n2o_leaching_systems_wo = utils.get_or_raise(
                    ipcc.LivestockManureEF,
                    manure_ef_flt | leaching | complementary_mm,
                    f"Could not find N2O Leaching EF (START) for {module.livestock_production_type_wo.name}, {module.livestock_category_type.name}, {climate.name}, {moisture.name}",
                    method="get",
                )
                self.ef_n2o_leaching_systems_wo = [self.ef_n2o_leaching_systems_wo.value if self.ef_n2o_leaching_systems_wo.value else 0]

        return

    def calculate(self) -> list[Result]:
        """
        Calculate emissions for a single Livestock module.
        """
        log.debug("START LivestockCalculator.calculate")

        module: Livestock = self.data
        activity: Activity = module.activity
        project: Project = activity.project

        self.math_w = None
        self.math_wo = None

        self.get_defaults()

        if module.is_with():
            logger.debug("Calculating emissions for WITH")

            inputs_w = {
                "implementation_time": self.activity.implementation_years,
                "capitalization_time": self.activity.capitalization_years,
                "rate_type": self.change_rate.name,
                "methane_constant": project.gwp.ch4,
                "head_number_start": module.heads_number_start,
                "head_number_end": module.heads_number_w,
                "specific_factor_default_start": self.enteric_ch4_start.value,
                "specific_factor_default_end": self.enteric_ch4_w.value,
                "specific_factor_start_tier_2": module.enteric_fermentation_t2_start,
                "specific_factor_end_tier_2": module.enteric_fermentation_t2_w,
                "ef_prp_methane_start": self.ef_ch4_prp_start.value,
                "ef_prp_methane_end": self.ef_ch4_prp_w.value,
                "percentage_prp_default_start": self.animal_waste_prp_start.value,
                "percentage_prp_default_end": self.animal_waste_prp_w.value,
                "percentage_prp_tier_2_start": module.prp_percentage_t2_start * 100 if module.prp_percentage_t2_start is not None else None,
                "percentage_prp_tier_2_end": module.prp_percentage_t2_w * 100 if module.prp_percentage_t2_w is not None else None,
                "ef_system_methane_start": self.ef_ch4_system_values_start,
                "ef_system_methane_end": self.ef_ch4_system_values_w,
                "ch4_prp_tier_2_start": module.prp_ch4_t2_start,
                "ch4_prp_tier_2_end": module.prp_ch4_t2_w,
                "ch4_system_default_start": self.ch4_ef_t2_start,
                "ch4_system_default_end": self.ch4_ef_t2_w,
                "ch4_system_tier_2_start": module.emission_factor_ch4_t2_start,
                "ch4_system_tier_2_end": module.emission_factor_ch4_t2_w,
                "percentage_system_default_start": self.animal_waste_management_systems_values_start,
                "percentage_system_default_end": self.animal_waste_management_systems_values_w,
                "tam_start": self.tam_ch4_start.value,
                "tam_end": self.tam_ch4_w.value,
                "vser_start": self.vser_ch4_start.value,
                "vser_end": self.vser_ch4_w.value,
                "ef_prp_nitrous_direct_start": self.prp_n2o_direct_ef_start.value,
                "ef_prp_nitrous_direct_end": self.prp_n2o_direct_ef_w.value,
                "ef_system_nitrous_direct_start": self.ef_n2o_direct_systems_start,
                "ef_system_nitrous_direct_end": self.ef_n2o_direct_systems_w,
                "n2o_prp_tier_2_start_direct": module.prp_n2o_t2_start,
                "n2o_prp_tier_2_end_direct": module.prp_n2o_t2_w,
                "n2o_system_direct_default_start": self.n2o_ef_t2_start,
                "n2o_system_direct_default_end": self.n2o_ef_t2_w,
                "n2o_system_direct_tier_2_start": module.emission_factor_n2o_t2_start,
                "n2o_system_direct_tier_2_end": module.emission_factor_n2o_t2_w,
                "ner_start": self.ner_start.value,
                "ner_end": self.ner_w.value,
                "ef_prp_nitrous_indirect_volatization_start": self.prp_n2o_volatilization_ef_start.value,
                "ef_prp_nitrous_indirect_volatization_end": self.prp_n2o_volatilization_ef_w.value,
                "ef_system_nitrous_indirect_volatization_start": self.ef_n2o_volatilization_systems_start,
                "ef_system_nitrous_indirect_volatization_end": self.ef_n2o_volatilization_systems_w,
                "n2o_prp_tier_2_start_indirect_volatization": module.prp_n2o_t2_start,
                "n2o_prp_tier_2_end_indirect_volatization": module.prp_n2o_t2_w,
                "n20_system_indirect_volatization_default_start": self.n2o_volatilization_ef_t2_start,
                "n20_system_indirect_volatization_default_end": self.n2o_volatilization_ef_t2_w,
                "n20_system_indirect_volatization_tier_2_start": module.emission_factor_n2o_t2_start,
                "n20_system_indirect_volatization_tier_2_end": module.emission_factor_n2o_t2_w,
                "ef_prp_nitrous_indirect_leaching_start": self.prp_n2o_leaching_ef_start.value,
                "ef_prp_nitrous_indirect_leaching_end": self.prp_n2o_leaching_ef_w.value,
                "ef_system_nitrous_indirect_leaching_start": self.ef_n2o_leaching_systems_start,
                "ef_system_nitrous_indirect_leaching_end": self.ef_n2o_leaching_systems_w,
                "n2o_prp_tier_2_start_indirect_leaching": module.prp_n2o_t2_start,
                "n2o_prp_tier_2_end_indirect_leaching": module.prp_n2o_t2_w,
                "n20_system_indirect_leaching_default_start": self.n2o_leaching_ef_t2_start,
                "n20_system_indirect_leaching_default_end": self.n2o_leaching_ef_t2_w,
                "n20_system_indirect_leaching_tier_2_start": module.emission_factor_n2o_t2_start,
                "n20_system_indirect_leaching_tier_2_end": module.emission_factor_n2o_t2_w,
                "nitrous_constant": project.gwp.n2o,
                "volatilization_multiplier": self.volatilization_multi.value,
                "leaching_multiplier": self.LEACHING_MULTI,
                "delay": self.activity.delay,
            }

            log.debug(f"Inputs for WITH: {inputs_w}")

            self.math_w = MathLivestock(**inputs_w)
            self.math_w.calculate_emissions()

        if module.is_without():
            log.debug("Calculating emissions for WITHOUT")

            inputs_wo = {
                "implementation_time": self.activity.implementation_years,
                "capitalization_time": self.activity.capitalization_years,
                "rate_type": self.change_rate.name,
                "methane_constant": project.gwp.ch4,
                "head_number_start": module.heads_number_start,
                "head_number_end": module.heads_number_wo,
                "specific_factor_default_start": self.enteric_ch4_start.value,
                "specific_factor_default_end": self.enteric_ch4_wo.value,
                "specific_factor_start_tier_2": module.enteric_fermentation_t2_start,
                "specific_factor_end_tier_2": module.enteric_fermentation_t2_wo,
                "ef_prp_methane_start": self.ef_ch4_prp_start.value,
                "ef_prp_methane_end": self.ef_ch4_prp_wo.value,
                "percentage_prp_default_start": self.animal_waste_prp_start.value,
                "percentage_prp_default_end": self.animal_waste_prp_wo.value,
                "percentage_prp_tier_2_start": module.prp_percentage_t2_start * 100 if module.prp_percentage_t2_start is not None else None,
                "percentage_prp_tier_2_end": module.prp_percentage_t2_wo * 100 if module.prp_percentage_t2_wo is not None else None,
                "ef_system_methane_start": self.ef_ch4_system_values_start,
                "ef_system_methane_end": self.ef_ch4_system_values_wo,
                "ch4_prp_tier_2_start": module.prp_ch4_t2_start,
                "ch4_prp_tier_2_end": module.prp_ch4_t2_wo,
                "ch4_system_default_start": self.ch4_ef_t2_start,
                "ch4_system_default_end": self.ch4_ef_t2_wo,
                "ch4_system_tier_2_start": module.emission_factor_ch4_t2_start,
                "ch4_system_tier_2_end": module.emission_factor_ch4_t2_wo,
                "percentage_system_default_start": self.animal_waste_management_systems_values_start,
                "percentage_system_default_end": self.animal_waste_management_systems_values_wo,
                "tam_start": self.tam_ch4_start.value,
                "tam_end": self.tam_ch4_wo.value,
                "vser_start": self.vser_ch4_start.value,
                "vser_end": self.vser_ch4_wo.value,
                "ef_prp_nitrous_direct_start": self.prp_n2o_direct_ef_start.value,
                "ef_prp_nitrous_direct_end": self.prp_n2o_direct_ef_wo.value,
                "ef_system_nitrous_direct_start": self.ef_n2o_direct_systems_start,
                "ef_system_nitrous_direct_end": self.ef_n2o_direct_systems_wo,
                "n2o_prp_tier_2_start_direct": module.prp_n2o_t2_start,
                "n2o_prp_tier_2_end_direct": module.prp_n2o_t2_wo,
                "n2o_system_direct_default_start": self.n2o_ef_t2_start,
                "n2o_system_direct_default_end": self.n2o_ef_t2_wo,
                "n2o_system_direct_tier_2_start": module.emission_factor_n2o_t2_start,
                "n2o_system_direct_tier_2_end": module.emission_factor_n2o_t2_wo,
                "ner_start": self.ner_start.value,
                "ner_end": self.ner_wo.value,
                "ef_prp_nitrous_indirect_volatization_start": self.prp_n2o_volatilization_ef_start.value,
                "ef_prp_nitrous_indirect_volatization_end": self.prp_n2o_volatilization_ef_wo.value,
                "ef_system_nitrous_indirect_volatization_start": self.ef_n2o_volatilization_systems_start,
                "ef_system_nitrous_indirect_volatization_end": self.ef_n2o_volatilization_systems_wo,
                "n2o_prp_tier_2_start_indirect_volatization": module.prp_n2o_t2_start,
                "n2o_prp_tier_2_end_indirect_volatization": module.prp_n2o_t2_wo,
                "n20_system_indirect_volatization_default_start": self.n2o_volatilization_ef_t2_start,
                "n20_system_indirect_volatization_default_end": self.n2o_volatilization_ef_t2_wo,
                "n20_system_indirect_volatization_tier_2_start": module.emission_factor_n2o_t2_start,
                "n20_system_indirect_volatization_tier_2_end": module.emission_factor_n2o_t2_wo,
                "ef_prp_nitrous_indirect_leaching_start": self.prp_n2o_leaching_ef_start.value,
                "ef_prp_nitrous_indirect_leaching_end": self.prp_n2o_leaching_ef_wo.value,
                "ef_system_nitrous_indirect_leaching_start": self.ef_n2o_leaching_systems_start,
                "ef_system_nitrous_indirect_leaching_end": self.ef_n2o_leaching_systems_wo,
                "n2o_prp_tier_2_start_indirect_leaching": module.prp_n2o_t2_start,
                "n2o_prp_tier_2_end_indirect_leaching": module.prp_n2o_t2_wo,
                "n20_system_indirect_leaching_default_start": self.n2o_leaching_ef_t2_start,
                "n20_system_indirect_leaching_default_end": self.n2o_leaching_ef_t2_wo,
                "n20_system_indirect_leaching_tier_2_start": module.emission_factor_n2o_t2_start,
                "n20_system_indirect_leaching_tier_2_end": module.emission_factor_n2o_t2_wo,
                "nitrous_constant": project.gwp.n2o,
                "volatilization_multiplier": self.volatilization_multi.value,
                "leaching_multiplier": self.LEACHING_MULTI,
                "delay": self.activity.delay,
            }

            log.debug(f"Inputs for WITHOUT: {inputs_wo}")

            self.math_wo = MathLivestock(**inputs_wo)
            self.math_wo.calculate_emissions()

        self.results_w = self.math_w.result if self.math_w else MathResult(self.activity.implementation_years, self.activity.capitalization_years, self.activity.delay)
        self.results_wo = self.math_wo.result if self.math_wo else MathResult(self.activity.implementation_years, self.activity.capitalization_years, self.activity.delay)

        if PLOT_GRAPHS:
            self.results_w.plot_emissions_and_aggregate_by_activity("livestock_w")
            self.results_wo.plot_emissions_and_aggregate_by_activity("livestock_wo")

        return (self.results_w, self.results_wo)


class IrrigationCalculator(BaseCalculator):
    def calculate(self) -> list[Result]:
        module: Irrigation = self.data
        self.results_w = MathResult(self.activity.implementation_years, self.activity.capitalization_years, self.activity.delay)
        self.results_wo = MathResult(self.activity.implementation_years, self.activity.capitalization_years, self.activity.delay)
        self._reset_entry_calculators()

        for system in module.irrigation_systems.all():
            r_w, r_wo = self._track_entry_calculator(IrrigationSystemCalculator, system).calculate()
            self.results_w += r_w
            self.results_wo += r_wo

        for phase in module.irrigation_phases.all():
            r_w, r_wo = self._track_entry_calculator(IrrigationPhaseCalculator, phase).calculate()
            self.results_w += r_w
            self.results_wo += r_wo

        if PLOT_GRAPHS:
            self.results_w.plot_emissions_and_aggregate_by_activity("irrigation_w")
            self.results_wo.plot_emissions_and_aggregate_by_activity("irrigation_wo")

        return (self.results_w, self.results_wo)

    def get_defaults(self, calculate=False) -> dict:
        return super().get_defaults(calculate)


class IrrigationSystemCalculator(BaseCalculator):
    """
    Calculates the emissions of the irrigation system.
    """

    def __init__(self, input) -> None:
        super().__init__(input)

        self.module: IrrigationSystem
        self.ef: ipcc.IrrigationSystemData = ipcc.IrrigationSystemData()

    def get_defaults(self, calculate=False) -> dict:
        super().get_defaults(calculate)

        try:
            self.ef = ipcc.IrrigationSystemData.objects.get(irrigation_system_type=self.module.irrigation_system_type)
        except ipcc.IrrigationSystemData.DoesNotExist:
            missing_scenarios = utils.find_empty_scenarios(self.module, "ef_t2")
            if missing_scenarios:
                log.error(f"Emission Factor for {self.module.irrigation_system_type} not found.")
                raise ValueError(f"Emission Factor for {self.module.irrigation_system_type} is missing. Please provide a tier 2 value for the following scenarios: {', '.join(missing_scenarios)}")

    def calculate(self) -> list[Result]:
        """
        Calculates the emissions of the irrigation system.
        """

        self.get_defaults()

        self.inputs_w = {
            "ef_ref": self.ef.value,
            "ef_tier_2": self.module.ef_t2_start,
            "units_start": self.module.ha_start,
            "units_end": self.module.ha_w,
            "implementation_time": self.activity.implementation_years,
            "capitalization_time": self.activity.capitalization_years,
            "rate_type": self.change_rate.name,
            "delay": self.activity.delay,
        }

        self.math_w = NewIrrigation(**self.inputs_w)
        self.math_w.calculate_emissions()

        self.inputs_wo = {
            "ef_ref": self.ef.value,
            "ef_tier_2": self.module.ef_t2_wo,
            "units_start": self.module.ha_start,
            "units_end": self.module.ha_wo,
            "implementation_time": self.activity.implementation_years,
            "capitalization_time": self.activity.capitalization_years,
            "rate_type": self.change_rate.name,
            "delay": self.activity.delay,
        }

        self.math_wo = NewIrrigation(**self.inputs_wo)
        self.math_wo.calculate_emissions()

        self.results_w = self.math_w.result if self.math_w else MathResult(self.activity.implementation_years, self.activity.capitalization_years, self.activity.delay)
        self.results_wo = self.math_wo.result if self.math_wo else MathResult(self.activity.implementation_years, self.activity.capitalization_years, self.activity.delay)

        if PLOT_GRAPHS:
            self.results_w.plot_emissions_and_aggregate_by_activity("irrigation_system_w")
            self.results_wo.plot_emissions_and_aggregate_by_activity("irrigation_system_wo")

        results_tuple = (self.results_w, self.results_wo)

        return results_tuple


class IrrigationPhaseCalculator(BaseCalculator):
    def __init__(self, input) -> None:
        super().__init__(input)

        self.module: IrrigationPhase

        self.DEFAULT_TRANSMISSION_LOSS = ApplicationParameter.objects.get(name="transmission_loss").value
        self.irrigation_data_start: ipcc.IrrigationPhaseData = ipcc.IrrigationPhaseData()
        self.irrigation_data_w: ipcc.IrrigationPhaseData = ipcc.IrrigationPhaseData()
        self.irrigation_data_wo: ipcc.IrrigationPhaseData = ipcc.IrrigationPhaseData()
        self.energy_ef_default = ipcc.EnergyDefaultEmissionFactor()
        self.pressure_default = ipcc.IrrigationPressureRequirement()
        self.erh_electricity_default = ApplicationParameter()
        self.transportation_loss_default = ApplicationParameter()
        self.pumping_efficiency_default = ApplicationParameter()

        self.energy_calculator_start: EnergyEntryCalculator = EnergyEntryCalculator(self.module)
        self.energy_calculator_w: EnergyEntryCalculator = EnergyEntryCalculator(self.module)
        self.energy_calculator_wo: EnergyEntryCalculator = EnergyEntryCalculator(self.module)

        self.ef_default_start: ipcc.EnergyDefaultEmissionFactor = ipcc.EnergyDefaultEmissionFactor()
        self.ef_default_w: ipcc.EnergyDefaultEmissionFactor = ipcc.EnergyDefaultEmissionFactor()
        self.ef_default_wo: ipcc.EnergyDefaultEmissionFactor = ipcc.EnergyDefaultEmissionFactor()

    def get_defaults(self, calculate=False) -> dict:
        super().get_defaults(calculate)

        self.energy_calculator_start.get_defaults()
        self.energy_calculator_w.get_defaults()
        self.energy_calculator_wo.get_defaults()

        self.ef_default_start.co2 = self.energy_calculator_start.energy_ef_default_start.co2 if self.module.fuel_type_start.name_en not in ["Renewable", "Electricity"] else self.energy_calculator_start.electricity_ef_selected_start.value
        self.ef_default_start.ch4 = self.energy_calculator_start.energy_ef_default_start.ch4 if self.module.fuel_type_start.name_en not in ["Renewable", "Electricity"] else 0
        self.ef_default_start.n2o = self.energy_calculator_start.energy_ef_default_start.n2o if self.module.fuel_type_start.name_en not in ["Renewable", "Electricity"] else 0

        self.ef_default_w.co2 = self.energy_calculator_w.energy_ef_default_w.co2 if self.module.fuel_type_w.name_en not in ["Renewable", "Electricity"] else self.energy_calculator_w.electricity_ef_selected_w.value
        self.ef_default_w.ch4 = self.energy_calculator_w.energy_ef_default_w.ch4 if self.module.fuel_type_w.name_en not in ["Renewable", "Electricity"] else 0
        self.ef_default_w.n2o = self.energy_calculator_w.energy_ef_default_w.n2o if self.module.fuel_type_w.name_en not in ["Renewable", "Electricity"] else 0

        self.ef_default_wo.co2 = self.energy_calculator_wo.energy_ef_default_wo.co2 if self.module.fuel_type_wo.name_en not in ["Renewable", "Electricity"] else self.energy_calculator_wo.electricity_ef_selected_wo.value
        self.ef_default_wo.ch4 = self.energy_calculator_wo.energy_ef_default_wo.ch4 if self.module.fuel_type_wo.name_en not in ["Renewable", "Electricity"] else 0
        self.ef_default_wo.n2o = self.energy_calculator_wo.energy_ef_default_wo.n2o if self.module.fuel_type_wo.name_en not in ["Renewable", "Electricity"] else 0

        if self.module.is_start():
            self.irrigation_data_start = ipcc.IrrigationPhaseData.objects.get(fuel_type=self.module.fuel_type_start)
        if self.module.is_with():
            self.irrigation_data_w = ipcc.IrrigationPhaseData.objects.get(fuel_type=self.module.fuel_type_w)
        if self.module.is_without():
            self.irrigation_data_wo = ipcc.IrrigationPhaseData.objects.get(fuel_type=self.module.fuel_type_wo)

        try:
            self.pressure_default = ipcc.IrrigationPressureRequirement.objects.get(irrigation_system_type=self.module.irrigation_system_type)
        except ipcc.IrrigationPressureRequirement.DoesNotExist:
            if self.module.average_pressure_t2 is None:
                raise ValueError(f"Pressure Requirement for {self.module.irrigation_system_type} is missing. Please provide a tier 2 value.")

        try:
            self.pumping_efficiency_default = ApplicationParameter.objects.get(name="pumping_efficiency")
        except ApplicationParameter.DoesNotExist:
            missing_scenarios = utils.find_empty_scenarios(self.module, "pumping_efficiency_t2")
            if missing_scenarios:
                raise ValueError(f"Pumping Efficiency is missing. Please provide a tier 2 value for the following scenarios: {', '.join(missing_scenarios)}")

        self.erh_electricity_default: ApplicationParameter = utils.get_or_raise(ApplicationParameter, {"name__iexact": "erh_electricity"}, f"Could not find erh_electricity")
        self.transportation_loss_default: ApplicationParameter = utils.get_or_raise(ApplicationParameter, {"name__iexact": "transportation_loss"}, f"Could not find transportation_loss")

    def calculate(self) -> list[Result]:
        self.get_defaults()

        if self.module.is_start():
            self.inputs_start = {
                "ef_co2_default": self.ef_default_start.co2,
                "ef_co2_tier_2": self.module.ef_co2_t2_start,
                "ef_ch4_default": self.ef_default_start.ch4,
                "ef_ch4_tier_2": self.module.ef_ch4_t2_start,
                "ef_n2o_default": self.ef_default_start.n2o,
                "ef_n2o_tier_2": self.module.ef_n2o_t2_start,
                "total_dynamic_head_tier_2": self.module.total_dynamic_head_t2,
                "average_pressure_default": self.pressure_default.avg_pressure,
                "average_pressure_tier_2": self.module.average_pressure_t2,
                "pumping_efficiency_default": self.pumping_efficiency_default.value,
                "pumping_efficiency_tier_2": self.module.pumping_efficiency_t2_start,
                "erh_electricity": self.erh_electricity_default.value if self.module.fuel_type_start.name_en in ["Renewable", "Electricity"] else None,
                "fuel_net_calorific_values": self.irrigation_data_start.calorific_value,
                "fuel_density": self.irrigation_data_start.density,
                "depth": self.module.well_depth,
                "units_start": self.module.ha_start,
                "units_end": 0,
                "rate_type": self.change_rate.name,
                "implementation_time": self.activity.implementation_years,
                "capitalization_time": self.activity.capitalization_years,
                "transportation_loss": self.DEFAULT_TRANSMISSION_LOSS if self.module.fuel_type_start.name_en in ["Renewable", "Electricity"] else 0,
                "gwir": self.module.gross_irrigation_water_start,
                "delay": self.activity.delay,
            }

            self.math_start = OperationPhaseIrrigation(**self.inputs_start)
            self.math_start.calculate_emissions()

        if self.module.is_with():
            self.inputs_w = {
                "ef_co2_default": self.ef_default_w.co2,
                "ef_co2_tier_2": self.module.ef_co2_t2_w,
                "ef_ch4_default": self.ef_default_w.ch4,
                "ef_ch4_tier_2": self.module.ef_ch4_t2_w,
                "ef_n2o_default": self.ef_default_w.n2o,
                "ef_n2o_tier_2": self.module.ef_n2o_t2_w,
                "total_dynamic_head_tier_2": self.module.total_dynamic_head_t2,
                "average_pressure_default": self.pressure_default.avg_pressure,
                "average_pressure_tier_2": self.module.average_pressure_t2,
                "pumping_efficiency_default": self.pumping_efficiency_default.value,
                "pumping_efficiency_tier_2": self.module.pumping_efficiency_t2_w,
                "erh_electricity": self.erh_electricity_default.value if self.module.fuel_type_w.name_en in ["Renewable", "Electricity"] else None,
                "fuel_net_calorific_values": self.irrigation_data_w.calorific_value,
                "fuel_density": self.irrigation_data_w.density,
                "depth": self.module.well_depth,
                "units_start": 0,
                "units_end": self.module.ha_w,
                "rate_type": self.change_rate.name,
                "implementation_time": self.activity.implementation_years,
                "capitalization_time": self.activity.capitalization_years,
                "transportation_loss": self.DEFAULT_TRANSMISSION_LOSS if self.module.fuel_type_w.name_en in ["Renewable", "Electricity"] else 0,
                "gwir": self.module.gross_irrigation_water_w,
                "delay": self.activity.delay,
            }

            self.math_w = OperationPhaseIrrigation(**self.inputs_w)
            self.math_w.calculate_emissions()

        if self.module.is_without():
            self.inputs_wo = {
                "ef_co2_default": self.ef_default_wo.co2,
                "ef_co2_tier_2": self.module.ef_co2_t2_wo,
                "ef_ch4_default": self.ef_default_wo.ch4,
                "ef_ch4_tier_2": self.module.ef_ch4_t2_wo,
                "ef_n2o_default": self.ef_default_wo.n2o,
                "ef_n2o_tier_2": self.module.ef_n2o_t2_wo,
                "total_dynamic_head_tier_2": self.module.total_dynamic_head_t2,
                "average_pressure_default": self.pressure_default.avg_pressure,
                "average_pressure_tier_2": self.module.average_pressure_t2,
                "pumping_efficiency_default": self.pumping_efficiency_default.value,
                "pumping_efficiency_tier_2": self.module.pumping_efficiency_t2_wo,
                "erh_electricity": self.erh_electricity_default.value if self.module.fuel_type_wo.name_en in ["Renewable", "Electricity"] else None,
                "fuel_net_calorific_values": self.irrigation_data_wo.calorific_value,
                "fuel_density": self.irrigation_data_wo.density,
                "depth": self.module.well_depth,
                "units_start": 0,
                "units_end": self.module.ha_wo,
                "rate_type": self.change_rate.name,
                "implementation_time": self.activity.implementation_years,
                "capitalization_time": self.activity.capitalization_years,
                "transportation_loss": self.DEFAULT_TRANSMISSION_LOSS if self.module.fuel_type_wo.name_en in ["Renewable", "Electricity"] else 0,
                "gwir": self.module.gross_irrigation_water_wo,
                "delay": self.activity.delay,
            }

            self.math_wo = OperationPhaseIrrigation(**self.inputs_wo)
            self.math_wo.calculate_emissions()

        self.results_start = self.math_start.result if self.math_start else MathResult(self.activity.implementation_years, self.activity.capitalization_years, self.activity.delay)
        self.results_w = self.math_w.result if self.math_w else MathResult(self.activity.implementation_years, self.activity.capitalization_years, self.activity.delay)
        self.results_wo = self.math_wo.result if self.math_wo else MathResult(self.activity.implementation_years, self.activity.capitalization_years, self.activity.delay)

        if PLOT_GRAPHS:
            self.results_start.plot_emissions_and_aggregate_by_activity("irrigation_phase_start")
            self.results_w.plot_emissions_and_aggregate_by_activity("irrigation_phase_w")
            self.results_wo.plot_emissions_and_aggregate_by_activity("irrigation_phase_wo")

        results_tuple = (self.results_w + self.results_start, self.results_wo + self.results_start)

        return results_tuple


class CoastalWetlandCalculator(BaseCalculator):
    """
    Calculates the emissions of the coastal wetland
    """

    def __init__(self, input) -> None:
        super().__init__(input)
        self.module: CoastalWetland

        self.agb = ipcc.CoastalAGB()
        self.bgb = ipcc.CoastalBGB()
        self.litter = ipcc.CoastalLitter()
        self.dw = ipcc.CoastalDeadwood()
        self.soil_1m = ipcc.DefaultSoilCarbonStock()
        self.ef_drainage = ipcc.DrainageEmissionFactor()
        self.pc_c_lost_excavation = ApplicationParameter()
        self.rewetting_c = ipcc.RewettingCarbonFactor()
        self.rewetting_ch4 = ipcc.RewettingMethaneFactor()

        self.salinity_type = SalinityType.objects.get(value="<18")
        if self.module.avg_salinity_t2:
            self.salinity_type = self.module.avg_salinity_t2

        self.soil_type_name = "Mineral"
        self.soil_type_filter = {"soil_type__name": "Mineral"}
        if self.module.soil_type_t2:
            self.soil_type_name = self.module.soil_type_t2.name
            # .name is translated; filter by instance so the lookup does not depend on the active language.
            self.soil_type_filter = {"soil_type": self.module.soil_type_t2}

        self.agb_default = ipcc.CoastalAGB()
        self.bgb_default = ipcc.CoastalBGB()

    def get_defaults(self, calculate=False) -> dict:
        super().get_defaults(calculate)

        cm = {
            "climate": self.climate,
            "moisture": self.moisture,
        }

        if self.module.is_ready() and calculate:
            self.calculate()
            self.agb_default.value = getattr_or_default(self.math_w, "agb_tier_2_default") or getattr_or_default(self.math_wo, "agb_tier_2_default")
            self.bgb_default.value = getattr_or_default(self.math_w, "bgb_tier_2_default") or getattr_or_default(self.math_wo, "bgb_tier_2_default")

        try:
            self.agb = ipcc.CoastalAGB.objects.get(**cm, land_use_type=self.module.land_use_type)
        except ipcc.CoastalAGB.DoesNotExist:
            missing_scenarios = utils.find_empty_scenarios(self.module, "agb_t2")
            if missing_scenarios:
                raise ValueError(f"AGB for {self.module.land_use_type} is missing. Please provide a tier 2 value for the following scenarios: {', '.join(missing_scenarios)}")

        try:
            self.bgb = ipcc.CoastalBGB.objects.get(**cm, land_use_type=self.module.land_use_type)
        except ipcc.CoastalBGB.DoesNotExist:
            missing_scenarios = utils.find_empty_scenarios(self.module, "bgb_t2")
            if missing_scenarios:
                raise ValueError(f"BGB for {self.module.land_use_type} {self.climate} {self.moisture} is missing. Please provide a tier 2 value for the following scenarios: {', '.join(missing_scenarios)}")

        try:
            self.litter = ipcc.CoastalLitter.objects.get(**cm, land_use_type=self.module.land_use_type)
        except ipcc.CoastalLitter.DoesNotExist:
            missing_scenarios = utils.find_empty_scenarios(self.module, "litter_t2")
            if missing_scenarios:
                raise ValueError(f"Litter for {self.module.land_use_type} {self.climate} {self.moisture} is missing. Please provide a tier 2 value for the following scenarios: {', '.join(missing_scenarios)}")

        try:
            self.dw = ipcc.CoastalDeadwood.objects.get(**cm, land_use_type=self.module.land_use_type)
        except ipcc.CoastalDeadwood.DoesNotExist:
            missing_scenarios = utils.find_empty_scenarios(self.module, "deadwood_t2")
            if missing_scenarios:
                raise ValueError(f"Deadwood for {self.module.land_use_type} {self.climate} {self.moisture} is missing. Please provide a tier 2 value for the following scenarios: {', '.join(missing_scenarios)}")

        try:
            self.soil_1m = ipcc.DefaultSoilCarbonStock.objects.get(**cm, land_use_type=self.module.land_use_type, **self.soil_type_filter)
        except ipcc.DefaultSoilCarbonStock.DoesNotExist:
            missing_scenarios = utils.find_empty_scenarios(self.module, "soc_t2")
            if missing_scenarios:
                raise ValueError(f"Soil 1m for {self.module.land_use_type} {self.climate} {self.moisture} in {self.soil_type_name} soil is missing. Please provide a tier 2 value for the following scenarios: {', '.join(missing_scenarios)}")

        try:
            self.ef_drainage = ipcc.DrainageEmissionFactor.objects.get(**cm, land_use_type=self.module.land_use_type)
        except ipcc.DrainageEmissionFactor.DoesNotExist:
            missing_scenarios = utils.find_empty_scenarios(self.module, "drainage_ef_t2")
            if missing_scenarios:
                raise ValueError(f"Drainage Emission Factor for {self.module.land_use_type} is missing. Please provide a tier 2 value for the following scenarios: {', '.join(missing_scenarios)}")

        try:
            self.pc_c_lost_excavation = ApplicationParameter.objects.get(name="percentage_c_lost_excavation")
        except ApplicationParameter.DoesNotExist:
            missing_scenarios = utils.find_empty_scenarios(self.module, "pc_c_lost_after_excavation_t2")
            if missing_scenarios:
                raise ValueError(f"Percentage C Lost After Excavation is missing. Please provide a tier 2 value for the following scenarios: {', '.join(missing_scenarios)}")

        try:
            self.rewetting_c = ipcc.RewettingCarbonFactor.objects.get(**cm, land_use_type=self.module.land_use_type, **self.soil_type_filter)
        except ipcc.RewettingCarbonFactor.DoesNotExist:
            missing_scenarios = utils.find_empty_scenarios(self.module, "co2_rewetting_t2")
            if missing_scenarios:
                raise ValueError(f"Rewetting CO2 for {self.module.land_use_type} {self.project.climate} {self.project.moisture} in {self.soil_type_name} is missing. Please insert tier 2 values for the relevant scenarios.")

        try:
            self.rewetting_ch4 = ipcc.RewettingMethaneFactor.objects.get(**cm, land_use_type=self.module.land_use_type, salinity=self.salinity_type)
        except ipcc.RewettingMethaneFactor.DoesNotExist:
            missing_scenarios = utils.find_empty_scenarios(self.module, "ch4_rewetting_t2")
            if missing_scenarios:
                raise ValueError(f"Rewetting CH4 for {self.module.land_use_type} {self.project.climate} {self.project.moisture} with {self.salinity_type} salinity is missing. Please insert tier 2 values for the relevant scenarios.")

    def calculate(self) -> Result:
        """
        Calculates the emissions of the coastal wetland
        """

        self.get_defaults()

        if self.module.is_with():
            self.inputs_w = {
                "maximum_area_for_water_management": self.area,
                "area_drained_start": self.module.area_under_drainage_start,
                "area_drained_end": self.module.area_under_drainage_w,
                "rate_type": self.change_rate.name,
                "implementation_time": self.activity.implementation_years,
                "capitalization_time": self.activity.capitalization_years,
                "agb_default": self.agb.value,
                "bgb_default": self.bgb.value,
                "litter_default": self.litter.value,
                "deadwood_default": self.dw.value,
                "soil_1m_default": self.soil_1m.value,
                "EF_drainage_default": self.ef_drainage.value,
                "agb_tier_2": self.module.agb_t2_w,
                "bgb_tier_2": self.module.bgb_t2_w,
                "litter_tier_2": self.module.litter_t2_w,
                "deadwood_tier_2": self.module.deadwood_t2_w,
                "soil_1m_tier_2": self.module.soc_t2_w,
                "EF_drainage_tier_2": self.module.drainage_ef_t2_w,
                "area_excavated_start": self.module.drained_area_excavated_start,
                "area_excavated_end": self.module.drained_area_excavated_w,
                "area_revegated_start": self.module.area_w_restored_vegetation_start,
                "area_revegated_end": self.module.area_w_restored_vegetation_w,
                "percentage_c_lost_excavation_default": self.pc_c_lost_excavation.value,
                "percentage_c_lost_excavation_tier_2": self.module.pc_c_lost_after_excavation_t2_w,
                "ef_rewetting_carbon_default": self.rewetting_c.value,
                "ef_rewetting_methane_default": self.rewetting_ch4.value,
                "ef_rewetting_carbon_tier_2": self.module.co2_rewetting_t2_w,
                "ef_rewetting_methane_tier_2": self.module.ch4_rewetting_t2_w,
                "methane_constant": self.project.gwp.ch4,
                "delay": self.activity.delay,
                "mangrove_factor": utils.MANGROVE_FACTOR if "mangrove" in self.module.land_use_type.name_en.casefold() else utils.NON_MANGROVE_FACTOR,
            }

            self.math_w = MathCoastalWetland(**self.inputs_w)
            self.math_w.calculate_emissions()

        if self.module.is_without():
            self.inputs_wo = {
                "maximum_area_for_water_management": self.area,
                "area_drained_start": self.module.area_under_drainage_start,
                "area_drained_end": self.module.area_under_drainage_wo,
                "rate_type": self.change_rate.name,
                "implementation_time": self.activity.implementation_years,
                "capitalization_time": self.activity.capitalization_years,
                "agb_default": self.agb.value,
                "bgb_default": self.bgb.value,
                "litter_default": self.litter.value,
                "deadwood_default": self.dw.value,
                "soil_1m_default": self.soil_1m.value,
                "EF_drainage_default": self.ef_drainage.value,
                "agb_tier_2": self.module.agb_t2_wo,
                "bgb_tier_2": self.module.bgb_t2_wo,
                "litter_tier_2": self.module.litter_t2_wo,
                "deadwood_tier_2": self.module.deadwood_t2_wo,
                "soil_1m_tier_2": self.module.soc_t2_wo,
                "EF_drainage_tier_2": self.module.drainage_ef_t2_wo,
                "area_excavated_start": self.module.drained_area_excavated_start,
                "area_excavated_end": self.module.drained_area_excavated_wo,
                "area_revegated_start": self.module.area_w_restored_vegetation_start,
                "area_revegated_end": self.module.area_w_restored_vegetation_wo,
                "percentage_c_lost_excavation_default": self.pc_c_lost_excavation.value,
                "percentage_c_lost_excavation_tier_2": self.module.pc_c_lost_after_excavation_t2_wo,
                "ef_rewetting_carbon_default": self.rewetting_c.value,
                "ef_rewetting_methane_default": self.rewetting_ch4.value,
                "ef_rewetting_carbon_tier_2": self.module.co2_rewetting_t2_wo,
                "ef_rewetting_methane_tier_2": self.module.ch4_rewetting_t2_wo,
                "methane_constant": self.project.gwp.ch4,
                "delay": self.activity.delay,
                "mangrove_factor": utils.MANGROVE_FACTOR if "mangrove" in self.module.land_use_type.name_en.casefold() else utils.NON_MANGROVE_FACTOR,
            }

            self.math_wo = MathCoastalWetland(**self.inputs_wo)
            self.math_wo.calculate_emissions()

        self.results_w = self.math_w.result if self.math_w else MathResult(self.activity.implementation_years, self.activity.capitalization_years, self.activity.delay)
        self.results_wo = self.math_wo.result if self.math_wo else MathResult(self.activity.implementation_years, self.activity.capitalization_years, self.activity.delay)

        results_tuple = (self.results_w, self.results_wo)

        return results_tuple


class WaterbodyCalculator(BaseCalculator):
    """
    Calculator for waterbody modules.
    """

    def __init__(self, input) -> None:
        super().__init__(input)
        self.module: Waterbody

        self.methane_emission_factor = ipcc.OtherConstructedWaterbodiesEmissionFactor()
        self.trophic_state_start = ipcc.TrophicStateFactor()
        self.trophic_state_w = ipcc.TrophicStateFactor()
        self.trophic_state_wo = ipcc.TrophicStateFactor()

    def get_defaults(self, calculate=False) -> dict:
        super().get_defaults(calculate)

        if self.module.is_reservoir():
            self.reservoir_ef = reservoirs.reservoir_emission_factor(self.climate, self.moisture)
        else:
            try:
                self.methane_emission_factor = ipcc.OtherConstructedWaterbodiesEmissionFactor.objects.get(climate=self.climate, moisture=self.moisture, waterbody_type=self.module.waterbody_type)
            except ipcc.OtherConstructedWaterbodiesEmissionFactor.DoesNotExist:
                missing_scenarios = utils.find_empty_scenarios(self.module, "ch4_ef_t2")
                if missing_scenarios:
                    raise ValueError(f"Methane Emission Factor for {self.module.waterbody_type.name} is missing. Please provide a tier 2 value for the following scenarios: {', '.join(missing_scenarios)}")

        if self.module.is_start():
            try:
                self.trophic_state_start = ipcc.TrophicStateFactor.objects.get(trophic_type=self.module.trophic_type_start)
            except ipcc.TrophicStateFactor.DoesNotExist:
                if self.module.alpha_t2_start is None:
                    raise ValueError(f"Could not find Trophic State Factor for {self.module.trophic_type_start.name}. Please provide a tier 2 value for the starting scenario.")

        if self.module.is_with():
            try:
                self.trophic_state_w = ipcc.TrophicStateFactor.objects.get(trophic_type=self.module.trophic_type_w)
            except ipcc.TrophicStateFactor.DoesNotExist:
                if self.module.alpha_t2_w is None:
                    raise ValueError(f"Could not find Trophic State Factor for {self.module.trophic_type_w.name}. Please provide a tier 2 value for the 'with' scenario.")

        if self.module.is_without():
            try:
                self.trophic_state_wo = ipcc.TrophicStateFactor.objects.get(trophic_type=self.module.trophic_type_wo)
            except ipcc.TrophicStateFactor.DoesNotExist:
                if self.module.alpha_t2_wo is None:
                    raise ValueError(f"Could not find Trophic State Factor for {self.module.trophic_type_wo.name}. Please provide a tier 2 value for the 'without' scenario.")

    def calculate(self) -> Result:
        """
        Calculate emissions for a single Waterbody module.
        """

        module: Waterbody = self.data
        activity: Activity = module.activity
        project: Project = activity.project

        self.get_defaults()

        if module.is_reservoir():
            return reservoirs.calculate(self)

        # Inputs for the starting scenario
        inputs_start = {
            "area_start": module.area,
            "area_end": 0,
            "trophic_state_default": self.trophic_state_start.value,
            "methane_emission_factor_default": self.methane_emission_factor.value,
            "trophic_state_tier_2_start": module.alpha_t2_start,
            "trophic_state_tier_2_end": 0,
            "methane_emission_factor_start_tier_2": module.ch4_ef_t2_start,
            "methane_emission_factor_end_tier_2": 0,
            "methane_constant": project.gwp.ch4,
            "capitalization_time": self.activity.capitalization_years,
            "implementation_time": self.activity.implementation_years,
            "rate_type": self.change_rate.name,
            "chlo_A_start": module.mean_annual_t2_start,
            "chlo_A_end": 0,
            "delay": self.activity.delay,
        }

        self.math_start = MathWaterbodies(**inputs_start)
        self.math_start.calculate_emissions()

        if module.is_with():
            # Inputs for the "with" scenario
            inputs_w = {
                "area_start": 0,
                "area_end": module.area,
                "trophic_state_default": self.trophic_state_w.value,
                "methane_emission_factor_default": self.methane_emission_factor.value,
                "trophic_state_tier_2_start": module.alpha_t2_start,
                "trophic_state_tier_2_end": module.alpha_t2_w,
                "methane_emission_factor_start_tier_2": module.ch4_ef_t2_start,
                "methane_emission_factor_end_tier_2": module.ch4_ef_t2_w,
                "methane_constant": project.gwp.ch4,
                "capitalization_time": self.activity.capitalization_years,
                "implementation_time": self.activity.implementation_years,
                "rate_type": self.change_rate.name,
                "chlo_A_start": module.mean_annual_t2_start,
                "chlo_A_end": module.mean_annual_t2_w,
                "delay": self.activity.delay,
            }

            self.math_w = MathWaterbodies(**inputs_w)
            self.math_w.calculate_emissions()

        if module.is_without():
            # Inputs for the "without" scenario
            inputs_wo = {
                "area_start": 0,
                "area_end": module.area,
                "trophic_state_default": self.trophic_state_wo.value,
                "methane_emission_factor_default": self.methane_emission_factor.value,
                "trophic_state_tier_2_start": module.alpha_t2_start,
                "trophic_state_tier_2_end": module.alpha_t2_wo,
                "methane_emission_factor_start_tier_2": module.ch4_ef_t2_start,
                "methane_emission_factor_end_tier_2": module.ch4_ef_t2_wo,
                "methane_constant": project.gwp.ch4,
                "capitalization_time": self.activity.capitalization_years,
                "implementation_time": self.activity.implementation_years,
                "rate_type": self.change_rate.name,
                "chlo_A_start": module.mean_annual_t2_start,
                "chlo_A_end": module.mean_annual_t2_wo,
                "delay": self.activity.delay,
            }

            self.math_wo = MathWaterbodies(**inputs_wo)
            self.math_wo.calculate_emissions()

        # Collect results
        self.results_start = self.math_start.result if self.math_start else MathResult(self.activity.implementation_years, self.activity.capitalization_years, self.activity.delay)
        self.results_w = self.math_w.result if self.math_w else MathResult(self.activity.implementation_years, self.activity.capitalization_years, self.activity.delay)
        self.results_wo = self.math_wo.result if self.math_wo else MathResult(self.activity.implementation_years, self.activity.capitalization_years, self.activity.delay)

        # Combine results
        results_tuple = (self.results_w + self.results_start, self.results_wo + self.results_start)

        return results_tuple


class OrganicSoilCalculator(BaseCalculator):
    def __init__(self, input) -> None:
        super().__init__(input)

        self.module: OrganicSoil

        self.ef_onsite_start = ipcc.OrganicSoilDrainageEmissionFactor()
        self.ef_onsite_w = ipcc.OrganicSoilDrainageEmissionFactor()
        self.ef_onsite_wo = ipcc.OrganicSoilDrainageEmissionFactor()

        self.ef_offsite_start = ipcc.OrganicSoilDrainageEmissionFactor()
        self.ef_offsite_w = ipcc.OrganicSoilDrainageEmissionFactor()
        self.ef_offsite_wo = ipcc.OrganicSoilDrainageEmissionFactor()

        self.dry_matter_w = ipcc.OrganicSoilFuelConsumption()
        self.dry_matter_wo = ipcc.OrganicSoilFuelConsumption()

        self.fire_ref = ipcc.OrganicSoilGefEmissionFactor()

        self.rewetting_start = ipcc.OrganicSoilRewettingEmissionFactor()
        self.rewetting_w = ipcc.OrganicSoilRewettingEmissionFactor()
        self.rewetting_wo = ipcc.OrganicSoilRewettingEmissionFactor()

        self.onsite_ef_w = ipcc.OrganicSoilDrainageEmissionFactor()
        self.onsite_ef_wo = ipcc.OrganicSoilDrainageEmissionFactor()

        self.offsite_ef_w = ipcc.OrganicSoilDrainageEmissionFactor()
        self.offsite_ef_wo = ipcc.OrganicSoilDrainageEmissionFactor()

        self.conversion_factor_w = ipcc.PeatExtractionConversionFactor()
        self.conversion_factor_wo = ipcc.PeatExtractionConversionFactor()

        self.organic_soil_math_w = None
        self.organic_soil_math_wo = None
        self.peat_extraction_math_w = None
        self.peat_extraction_math_wo = None

        self.organic_soil_inputs_w = {}
        self.organic_soil_inputs_wo = {}
        self.peat_extraction_inputs_w = {}
        self.peat_extraction_inputs_wo = {}

        self.organic_soil_results_w = None
        self.organic_soil_results_wo = None

        self.peat_extraction_results_w = None
        self.peat_extraction_results_wo = None

        self.area_affected_by_module = 0

        self.is_fire_used_w = False
        self.is_fire_used_wo = False

    # Peat wildfires burn only the part of the area with that water regime; a prescribed fire burns all of it.
    def fire_area(self, fire_type, drainage_area) -> float:
        drained = min(drainage_area or 0, self.area_affected_by_module)
        name = fire_type.name_en if fire_type is not None else None
        if name == "Wildfire Drained Peat":
            return drained
        if name == "Wildfire Undrained Peat":
            return self.area_affected_by_module - drained
        return self.area_affected_by_module

    def get_defaults(self, calculate=False) -> dict:
        super().get_defaults(calculate)

        module: OrganicSoil = self.data
        project: Project = module.activity.project
        luc: LandUseChange = module.land_use_change

        # Filter EFs by ModuleType instance: .name is translated, but module_type__name hits the English column.
        if luc:
            mt_start, mt_w, mt_wo = luc.module_type_start, luc.module_type_w, luc.module_type_wo
            module_type_start = mt_start.name
            module_type_w = mt_w.name
            module_type_wo = mt_wo.name
            module_types = (mt_start, mt_w, mt_wo)
            self.area_affected_by_module = luc.area
        else:
            parent_module, parent_module_type = utils.find_organic_soil_parent_module(module)
            mt_start = mt_w = mt_wo = parent_module_type
            module_type_start = module_type_w = module_type_wo = parent_module_type.name
            module_types = (parent_module_type,) * 3

            self.area_affected_by_module = 0 if module_type_start == "ForestManagement" else parent_module.area

        cm = {
            "climate": self.climate,
            "moisture": self.moisture,
        }

        ##### Organic Soil Inputs #####
        try:
            self.fire_ref = ipcc.OrganicSoilGefEmissionFactor.objects.get(**cm)
        except ipcc.OrganicSoilGefEmissionFactor.DoesNotExist:
            raise ValueError(f"Could not find Fire Reference for {self.climate}, {self.moisture}")

        try:
            self.ef_onsite_start = ipcc.OrganicSoilDrainageEmissionFactor.objects.get(**cm, module_type=mt_start, peat_type=module.peat_type, site_location_type__name="On-Site")
            if self.ef_onsite_start.co2 is None and module.onsite_co2_drainage_t2_start is None:
                raise ValueError(f"Could not find CO2 value of EF On-Site Drainage Start for {module_type_start}, {module.peat_type}, {self.climate}, {self.moisture}. Please provide tier 2 values.")
            if self.ef_onsite_start.ch4 is None and module.onsite_ch4_drainage_t2_start is None:
                raise ValueError(f"Could not find CH4 value of EF On-Site Drainage Start for {module_type_start}, {module.peat_type}, {self.climate}, {self.moisture}. Please provide tier 2 values.")
            if self.ef_onsite_start.n2o is None and module.onsite_n2o_drainage_t2_start is None:
                raise ValueError(f"Could not find N2O value of EF On-Site Drainage Start for {module_type_start}, {module.peat_type}, {self.climate}, {self.moisture}. Please provide tier 2 values.")
        except ipcc.OrganicSoilDrainageEmissionFactor.DoesNotExist:
            if any(v is None for v in [module.onsite_co2_drainage_t2_start, module.onsite_ch4_drainage_t2_start, module.onsite_n2o_drainage_t2_start]):
                raise ValueError(f"Could not find EF On-Site Drainage Start for {module_type_start}, {module.peat_type}, {self.climate}, {self.moisture}. Please provide tier 2 values.")

        try:
            self.ef_offsite_start = ipcc.OrganicSoilDrainageEmissionFactor.objects.get(**cm, module_type=mt_start, peat_type=module.peat_type, site_location_type__name="Off-Site")
            if self.ef_offsite_start.doc is None and module.offsite_doc_drainage_t2_start is None:
                raise ValueError(f"Could not find DOC value of EF Off-Site Drainage Start for {module_type_start}, {module.peat_type}, {self.climate}, {self.moisture}. Please provide tier 2 values.")
            if self.ef_offsite_start.ch4 is None and module.offsite_ch4_drainage_t2_start is None:
                raise ValueError(f"Could not find CH4 value of EF Off-Site Drainage Start for {module_type_start}, {module.peat_type}, {self.climate}, {self.moisture}. Please provide tier 2 values.")
        except ipcc.OrganicSoilDrainageEmissionFactor.DoesNotExist:
            if any(v is None for v in [module.offsite_doc_drainage_t2_start, module.offsite_ch4_drainage_t2_start]):
                raise ValueError(f"Could not find EF Off-Site Drainage Start for {module_type_start}, {module.peat_type}, {self.climate}, {self.moisture}. Please provide tier 2 values.")

        try:
            self.rewetting_start = ipcc.OrganicSoilRewettingEmissionFactor.objects.get(**cm, peat_type=module.peat_type, module_type=mt_start)
            if self.rewetting_start.co2 is None and module.onsite_co2_rewetting_t2_start is None:
                raise ValueError(f"Could not find CO2 value of Rewetting Start for {module.peat_type}, {module_type_start}, {self.climate}, {self.moisture}. Please provide tier 2 values.")
            if self.rewetting_start.ch4 is None and module.onsite_ch4_rewetting_t2_start is None:
                raise ValueError(f"Could not find CH4 value of Rewetting Start for {module.peat_type}, {module_type_start}, {self.climate}, {self.moisture}. Please provide tier 2 values.")
            if self.rewetting_start.n2o is None and module.onsite_n2o_rewetting_t2_start is None:
                raise ValueError(f"Could not find N2O value of Rewetting Start for {module.peat_type}, {module_type_start}, {self.climate}, {self.moisture}. Please provide tier 2 values.")
            if self.rewetting_start.doc is None and module.offsite_doc_rewetting_t2_start is None:
                raise ValueError(f"Could not find DOC value of Rewetting Start for {module.peat_type}, {module_type_start}, {self.climate}, {self.moisture}. Please provide tier 2 values.")
        except ipcc.OrganicSoilRewettingEmissionFactor.DoesNotExist:
            if any(v is None for v in [module.onsite_co2_rewetting_t2_start, module.onsite_ch4_rewetting_t2_start, module.onsite_n2o_rewetting_t2_start, module.offsite_doc_rewetting_t2_start]):
                raise ValueError(f"Could not find Rewetting EF Start for {module.peat_type}, {module_type_start}, {self.climate}, {self.moisture}. Please provide tier 2 values.")

        try:
            self.ef_onsite_w = ipcc.OrganicSoilDrainageEmissionFactor.objects.get(**cm, module_type=mt_w, peat_type=module.peat_type, site_location_type__name="On-Site")
            if self.ef_onsite_w.co2 is None and module.onsite_co2_drainage_t2_w is None:
                raise ValueError(f"Could not find CO2 value of EF On-Site Drainage W for {module_type_w}, {module.peat_type}, {self.climate}, {self.moisture}. Please provide tier 2 values.")
            if self.ef_onsite_w.ch4 is None and module.onsite_ch4_drainage_t2_w is None:
                raise ValueError(f"Could not find CH4 value of EF On-Site Drainage W for {module_type_w}, {module.peat_type}, {self.climate}, {self.moisture}. Please provide tier 2 values.")
            if self.ef_onsite_w.n2o is None and module.onsite_n2o_drainage_t2_w is None:
                raise ValueError(f"Could not find N2O value of EF On-Site Drainage W for {module_type_w}, {module.peat_type}, {self.climate}, {self.moisture}. Please provide tier 2 values.")
        except ipcc.OrganicSoilDrainageEmissionFactor.DoesNotExist:
            if any(v is None for v in [module.onsite_co2_drainage_t2_w, module.onsite_ch4_drainage_t2_w, module.onsite_n2o_drainage_t2_w]):
                raise ValueError(f"Could not find EF On-Site Drainage W for {module_type_w}, {module.peat_type}, {self.climate}, {self.moisture}. Please provide tier 2 values.")

        try:
            self.ef_offsite_w = ipcc.OrganicSoilDrainageEmissionFactor.objects.get(**cm, module_type=mt_w, peat_type=module.peat_type, site_location_type__name="Off-Site")
            if self.ef_offsite_w.doc is None and module.offsite_doc_drainage_t2_w is None:
                raise ValueError(f"Could not find DOC value of EF Off-Site Drainage W for {module_type_w}, {module.peat_type}, {self.climate}, {self.moisture}. Please provide tier 2 values.")
            if self.ef_offsite_w.ch4 is None and module.offsite_ch4_drainage_t2_w is None:
                raise ValueError(f"Could not find CH4 value of EF Off-Site Drainage W for {module_type_w}, {module.peat_type}, {self.climate}, {self.moisture}. Please provide tier 2 values.")
        except ipcc.OrganicSoilDrainageEmissionFactor.DoesNotExist:
            if any(v is None for v in [module.offsite_doc_drainage_t2_w, module.offsite_ch4_drainage_t2_w]):
                raise ValueError(f"Could not find EF Off-Site Drainage W for {module_type_w}, {module.peat_type}, {self.climate}, {self.moisture}. Please provide tier 2 values.")

        self.is_fire_used_w = module.fire_type_w is not None
        if self.is_fire_used_w:
            try:
                self.dry_matter_w = ipcc.OrganicSoilFuelConsumption.objects.get(**cm, fire_type=module.fire_type_w)
            except ipcc.OrganicSoilFuelConsumption.DoesNotExist:
                if self.module.mean_dry_matter_t2_w is None:
                    raise ValueError(f"Could not find Dry Matter W for {module.fire_type_w.name}, {self.climate}, {self.moisture}")
        try:
            self.rewetting_w = ipcc.OrganicSoilRewettingEmissionFactor.objects.get(**cm, peat_type=module.peat_type, module_type=mt_w)
            if self.rewetting_w.co2 is None and module.onsite_co2_rewetting_t2_w is None:
                raise ValueError(f"Could not find CO2 value of Rewetting W for {module.peat_type}, {module_type_w}, {self.climate}, {self.moisture}. Please provide tier 2 values.")
            if self.rewetting_w.ch4 is None and module.onsite_ch4_rewetting_t2_w is None:
                raise ValueError(f"Could not find CH4 value of Rewetting W for {module.peat_type}, {module_type_w}, {self.climate}, {self.moisture}. Please provide tier 2 values.")
            if self.rewetting_w.n2o is None and module.onsite_n2o_rewetting_t2_w is None:
                raise ValueError(f"Could not find N2O value of Rewetting W for {module.peat_type}, {module_type_w}, {self.climate}, {self.moisture}. Please provide tier 2 values.")
            if self.rewetting_w.doc is None and module.offsite_doc_rewetting_t2_w is None:
                raise ValueError(f"Could not find DOC value of Rewetting W for {module.peat_type}, {module_type_w}, {self.climate}, {self.moisture}. Please provide tier 2 values.")
        except ipcc.OrganicSoilRewettingEmissionFactor.DoesNotExist:
            if any(v is None for v in [module.onsite_co2_rewetting_t2_w, module.onsite_ch4_rewetting_t2_w, module.onsite_n2o_rewetting_t2_w, module.offsite_doc_rewetting_t2_w]):
                raise ValueError(f"Could not find Rewetting W for {module.peat_type}, {module_type_w}, {self.climate}, {self.moisture}. Please provide tier 2 values.")

        try:
            self.onsite_ef_w = ipcc.PeatExtractionEmissionFactor.objects.get(**cm, peat_type=module.peat_type, site_location_type__name="On-Site")
            if self.onsite_ef_w.co2 is None and module.onsite_co2_peat_t2_w is None:
                raise ValueError(f"Could not find CO2 value of On-Site Peat Extraction W for {module.peat_type}, {self.climate}, {self.moisture}. Please provide tier 2 values.")
            if self.onsite_ef_w.n2o is None and module.onsite_n2o_peat_t2_w is None:
                raise ValueError(f"Could not find N2O value of On-Site Peat Extraction W for {module.peat_type}, {self.climate}, {self.moisture}. Please provide tier 2 values.")
        except ipcc.PeatExtractionEmissionFactor.DoesNotExist:
            if any(v is None for v in [module.onsite_co2_peat_t2_w, module.onsite_ch4_peat_t2_w, module.onsite_n2o_peat_t2_w]):
                raise ValueError(f"Could not find On-Site Peat Extraction W for {module.peat_type}, {self.climate}, {self.moisture}. Please provide tier 2 values.")

        try:
            self.offsite_ef_w = ipcc.PeatExtractionEmissionFactor.objects.get(**cm, peat_type=module.peat_type, site_location_type__name="Off-Site")
            if self.offsite_ef_w.doc is None and module.offsite_doc_peat_t2_w is None:
                raise ValueError(f"Could not find DOC value of Off-Site Peat Extraction W for {module.peat_type}, {self.climate}, {self.moisture}. Please provide tier 2 values.")
            if self.offsite_ef_w.ch4 is None and module.offsite_ch4_peat_t2_w is None:
                raise ValueError(f"Could not find CH4 value of Off-Site Peat Extraction W for {module.peat_type}, {self.climate}, {self.moisture}. Please provide tier 2 values.")
        except ipcc.PeatExtractionEmissionFactor.DoesNotExist:
            if any(v is None for v in [module.offsite_doc_peat_t2_w, module.offsite_ch4_peat_t2_w]):
                raise ValueError(f"Could not find Off-Site Peat Extraction W for {module.peat_type}, {self.climate}, {self.moisture}. Please provide tier 2 values.")

        try:
            self.conversion_factor_w = ipcc.PeatExtractionConversionFactor.objects.get(**cm, peat_type=module.peat_type)
        except ipcc.PeatExtractionConversionFactor.DoesNotExist:
            if module.peat_density_t2_w is None:
                raise ValueError(f"Could not find Peat Extraction Conversion Factor W for {module.peat_type}, {self.climate}, {self.moisture}. Please provide tier 2 values.")

        try:
            self.ef_onsite_wo = ipcc.OrganicSoilDrainageEmissionFactor.objects.get(**cm, module_type=mt_wo, peat_type=module.peat_type, site_location_type__name="On-Site")
            if self.ef_onsite_wo.co2 is None and module.onsite_co2_drainage_t2_wo is None:
                raise ValueError(f"Could not find CO2 value of EF On-Site Drainage WO for {module_type_wo}, {module.peat_type}, {self.climate}, {self.moisture}. Please provide tier 2 values.")
            if self.ef_onsite_wo.ch4 is None and module.onsite_ch4_drainage_t2_wo is None:
                raise ValueError(f"Could not find CH4 value of EF On-Site Drainage WO for {module_type_wo}, {module.peat_type}, {self.climate}, {self.moisture}. Please provide tier 2 values.")
            if self.ef_onsite_wo.n2o is None and module.onsite_n2o_drainage_t2_wo is None:
                raise ValueError(f"Could not find N2O value of EF On-Site Drainage WO for {module_type_wo}, {module.peat_type}, {self.climate}, {self.moisture}. Please provide tier 2 values.")
        except ipcc.OrganicSoilDrainageEmissionFactor.DoesNotExist:
            if any(v is None for v in [module.onsite_co2_drainage_t2_wo, module.onsite_ch4_drainage_t2_wo, module.onsite_n2o_drainage_t2_wo]):
                raise ValueError(f"Could not find EF On-Site Drainage WO for {module_type_wo}, {module.peat_type}, {self.climate}, {self.moisture}. Please provide tier 2 values.")

        try:
            self.ef_offsite_wo = ipcc.OrganicSoilDrainageEmissionFactor.objects.get(**cm, module_type=mt_wo, peat_type=module.peat_type, site_location_type__name="Off-Site")
            if self.ef_offsite_wo.doc is None and module.offsite_doc_drainage_t2_wo is None:
                raise ValueError(f"Could not find DOC value of EF Off-Site Drainage WO for {module_type_wo}, {module.peat_type}, {self.climate}, {self.moisture}. Please provide tier 2 values.")
            if self.ef_offsite_wo.ch4 is None and module.offsite_ch4_drainage_t2_wo is None:
                raise ValueError(f"Could not find CH4 value of EF Off-Site Drainage WO for {module_type_wo}, {module.peat_type}, {self.climate}, {self.moisture}. Please provide tier 2 values.")
        except ipcc.OrganicSoilDrainageEmissionFactor.DoesNotExist:
            if any(v is None for v in [module.offsite_doc_drainage_t2_wo, module.offsite_ch4_drainage_t2_wo]):
                raise ValueError(f"Could not find EF Off-Site Drainage WO for {module_type_wo}, {module.peat_type}, {self.climate}, {self.moisture}. Please provide tier 2 values.")

        self.is_fire_used_wo = module.fire_type_wo is not None
        if self.is_fire_used_wo:
            try:
                self.dry_matter_wo = ipcc.OrganicSoilFuelConsumption.objects.get(**cm, fire_type=module.fire_type_wo)
            except ipcc.OrganicSoilFuelConsumption.DoesNotExist:
                if self.module.mean_dry_matter_t2_wo is None:
                    raise ValueError(f"Could not find Dry Matter WO for {module.fire_type_wo.name}, {self.climate}, {self.moisture}")

        try:
            self.rewetting_wo = ipcc.OrganicSoilRewettingEmissionFactor.objects.get(**cm, peat_type=module.peat_type, module_type=mt_wo)
            if self.rewetting_wo.co2 is None and module.onsite_co2_rewetting_t2_wo is None:
                raise ValueError(f"Could not find CO2 value of Rewetting WO for {module.peat_type}, {module_type_wo}, {self.climate}, {self.moisture}. Please provide tier 2 values.")
            if self.rewetting_wo.ch4 is None and module.onsite_ch4_rewetting_t2_wo is None:
                raise ValueError(f"Could not find CH4 value of Rewetting WO for {module.peat_type}, {module_type_wo}, {self.climate}, {self.moisture}. Please provide tier 2 values.")
            if self.rewetting_wo.n2o is None and module.onsite_n2o_rewetting_t2_wo is None:
                raise ValueError(f"Could not find N2O value of Rewetting WO for {module.peat_type}, {module_type_wo}, {self.climate}, {self.moisture}. Please provide tier 2 values.")
            if self.rewetting_wo.doc is None and module.offsite_doc_rewetting_t2_wo is None:
                raise ValueError(f"Could not find DOC value of Rewetting WO for {module.peat_type}, {module_type_wo}, {self.climate}, {self.moisture}. Please provide tier 2 values.")
        except ipcc.OrganicSoilRewettingEmissionFactor.DoesNotExist:
            if any(v is None for v in [module.onsite_co2_rewetting_t2_wo, module.onsite_ch4_rewetting_t2_wo, module.onsite_n2o_rewetting_t2_wo, module.offsite_doc_rewetting_t2_wo]):
                raise ValueError(f"Could not find Rewetting EF WO for {module.peat_type}, {module_type_wo}, {self.climate}, {self.moisture}. Please provide tier 2 values.")

        ##### Peat Extraction Inputs #####
        try:
            self.onsite_ef_wo = ipcc.PeatExtractionEmissionFactor.objects.get(**cm, peat_type=module.peat_type, site_location_type__name="On-Site")
            if self.onsite_ef_wo.co2 is None and module.onsite_co2_peat_t2_wo is None:
                raise ValueError(f"Could not find CO2 value of On-Site Peat Extraction WO for {module.peat_type}, {self.climate}, {self.moisture}. Please provide tier 2 values.")
            if self.onsite_ef_wo.ch4 is None and module.onsite_ch4_peat_t2_wo is None:
                raise ValueError(f"Could not find CH4 value of On-Site Peat Extraction WO for {module.peat_type}, {self.climate}, {self.moisture}. Please provide tier 2 values.")
            if self.onsite_ef_wo.n2o is None and module.onsite_n2o_peat_t2_wo is None:
                raise ValueError(f"Could not find N2O value of On-Site Peat Extraction WO for {module.peat_type}, {self.climate}, {self.moisture}. Please provide tier 2 values.")
        except ipcc.PeatExtractionEmissionFactor.DoesNotExist:
            if any(v is None for v in [module.onsite_co2_peat_t2_wo, module.onsite_ch4_peat_t2_wo, module.onsite_n2o_peat_t2_wo]):
                raise ValueError(f"Could not find On-Site Peat Extraction WO for {module.peat_type}, {self.climate}, {self.moisture}. Please provide tier 2 values.")

        try:
            self.offsite_ef_wo = ipcc.PeatExtractionEmissionFactor.objects.get(**cm, peat_type=module.peat_type, site_location_type__name="Off-Site")
            if self.offsite_ef_wo.doc is None and module.offsite_doc_peat_t2_wo is None:
                raise ValueError(f"Could not find DOC value of Off-Site Peat Extraction WO for {module.peat_type}, {self.climate}, {self.moisture}. Please provide tier 2 values.")
            if self.offsite_ef_wo.ch4 is None and module.offsite_ch4_peat_t2_wo is None:
                raise ValueError(f"Could not find CH4 value of Off-Site Peat Extraction WO for {module.peat_type}, {self.climate}, {self.moisture}. Please provide tier 2 values.")
        except ipcc.PeatExtractionEmissionFactor.DoesNotExist:
            if any(v is None for v in [module.offsite_doc_peat_t2_wo, module.offsite_ch4_peat_t2_wo]):
                raise ValueError(f"Could not find Off-Site Peat Extraction WO for {module.peat_type}, {self.climate}, {self.moisture}. Please provide tier 2 values.")

        try:
            self.conversion_factor_wo = ipcc.PeatExtractionConversionFactor.objects.get(**cm, peat_type=module.peat_type)
        except ipcc.PeatExtractionConversionFactor.DoesNotExist:
            raise ValueError(f"Could not find Peat Extraction Conversion Factor WO for {module.peat_type}, {self.climate}, {self.moisture}")

        water_table_classes = (module.water_table_class_start, module.water_table_class_w, module.water_table_class_wo)
        for ef, water_table_class, module_type in zip((self.ef_onsite_start, self.ef_onsite_w, self.ef_onsite_wo), water_table_classes, module_types):
            apply_water_table_class(ef, water_table_class, module_type, self.climate, module.peat_type)

    def calculate(self) -> Result:
        super().calculate(self.module)

        input: OrganicSoil = self.data
        project: Project = input.activity.project

        self.get_defaults()

        ##### Calculate Emissions #####

        self.results_w = MathResult(self.activity.implementation_years, self.activity.capitalization_years, self.activity.delay)
        self.results_wo = MathResult(self.activity.implementation_years, self.activity.capitalization_years, self.activity.delay)

        self.organic_soil_math_w = None
        self.organic_soil_math_wo = None
        self.peat_extraction_math_w = None
        self.peat_extraction_math_wo = None

        self.organic_soil_inputs_w = {
            "fire_boolean_end": self.is_fire_used_w,
            "fire_periodicity_end": input.soil_fire_periodicity_w,
            "area_affected_by_action_end": self.area_affected_by_module,
            "fire_area_end": self.fire_area(input.fire_type_w, input.drainage_area_w),
            "dry_matter_ref_fire": self.dry_matter_w.value if self.is_fire_used_w else None,
            "dry_matter_tier_2_fire": input.mean_dry_matter_t2_w,
            "percentage_area_burned_end": input.soil_fire_impact_percentage_w,
            "ef_co2_ref_fire": self.fire_ref.co2,
            "ef_co2_tier_2_fire": input.fire_on_soil_co2_t2_w,
            "ef_co_ref_fire": self.fire_ref.co,
            "ef_co_tier_2_fire": input.fire_on_soil_co_t2_w,
            "ef_ch4_ref_fire": self.fire_ref.ch4,
            "ef_ch4_tier_2_fire": input.fire_on_soil_ch4_t2_w,
            "methane_constant": project.gwp.ch4,
            "rate_type": self.change_rate.name,
            "implementation_time": self.activity.implementation_years,
            "capitalization_time": self.activity.capitalization_years,
            "nitrous_constant": project.gwp.n2o,
            "ef_doc_ref_drainage_initial": self.ef_offsite_start.doc,
            "ef_doc_tier_2_drainage_initial": input.offsite_doc_drainage_t2_start,
            "area_drained_start": input.drainage_area_start,
            "area_drained_end": input.drainage_area_w,
            "ef_co2_ref_drainage_initial": self.ef_onsite_start.co2,
            "ef_co2_tier_2_drainage_initial": input.onsite_co2_drainage_t2_start,
            "percentage_ditches_start": input.ditches_area_start,
            "percentage_ditches_end": input.ditches_area_w,
            "ef_ch4_onsite_ref_drainage_initial": self.ef_onsite_start.ch4,
            "ef_ch4_onsite_tier_2_drainage_initial": input.onsite_ch4_drainage_t2_start,
            "ef_ch4_offsite_ref_drainage_initial": self.ef_offsite_start.ch4,
            "ef_ch4_offsite_tier_2_drainage_initial": input.offsite_ch4_drainage_t2_start,
            "ef_n2o_ref_drainage_initial": self.ef_onsite_start.n2o,
            "ef_n2o_tier_2_drainage_initial": input.onsite_n2o_drainage_t2_start,
            "ef_doc_ref_drainage_final": self.ef_offsite_w.doc,
            "ef_doc_tier_2_drainage_final": input.offsite_doc_drainage_t2_w,
            "ef_co2_ref_drainage_final": self.ef_onsite_w.co2,
            "ef_co2_tier_2_drainage_final": input.onsite_co2_drainage_t2_w,
            "ef_ch4_onsite_ref_drainage_final": self.ef_onsite_w.ch4,
            "ef_ch4_onsite_tier_2_drainage_final": input.onsite_ch4_drainage_t2_w,
            "ef_ch4_offsite_ref_drainage_final": self.ef_offsite_w.ch4,
            "ef_ch4_offsite_tier_2_drainage_final": input.offsite_ch4_drainage_t2_w,
            "ef_n2o_ref_drainage_final": self.ef_onsite_w.n2o,
            "ef_n2o_tier_2_drainage_final": input.onsite_n2o_drainage_t2_w,
            "ef_doc_rewetting_initial": self.rewetting_start.doc,
            "ef_doc_rewetting_initial_tier_2": input.offsite_doc_rewetting_t2_start,
            "ef_co2_rewetting_initial": self.rewetting_start.co2,
            "ef_co2_rewetting_initial_tier_2": input.onsite_co2_rewetting_t2_start,
            "ef_ch4_rewetting_initial": self.rewetting_start.ch4,
            "ef_ch4_rewetting_initial_tier_2": input.onsite_ch4_rewetting_t2_start,
            "ef_n2o_rewetting_initial": self.rewetting_start.n2o,
            "ef_n2o_rewetting_initial_tier_2": input.onsite_n2o_rewetting_t2_start,
            "ef_doc_rewetting_final": self.rewetting_w.doc,
            "ef_doc_rewetting_final_tier_2": input.offsite_doc_rewetting_t2_w,
            "ef_co2_rewetting_final": self.rewetting_w.co2,
            "ef_co2_rewetting_final_tier_2": input.onsite_co2_rewetting_t2_w,
            "ef_ch4_rewetting_final": self.rewetting_w.ch4,
            "ef_ch4_rewetting_final_tier_2": input.onsite_ch4_rewetting_t2_w,
            "ef_n2o_rewetting_final": self.rewetting_w.n2o,
            "ef_n2o_rewetting_final_tier_2": input.onsite_n2o_rewetting_t2_w,
            "maximum_area_for_water_management": self.area_affected_by_module,
            "delay": self.activity.delay,
        }

        self.organic_soil_math_w = MathOrganicSoil(**self.organic_soil_inputs_w)
        self.organic_soil_math_w.calculate_emissions()

        if input.peat_area_w is not None:
            self.peat_extraction_inputs_w = {
                "hectares_start": input.peat_area_start if input.peat_area_start is not None else 0,
                "hectares_end": input.peat_area_w,
                "percentage_ditches_start": input.peat_ditches_area_start if input.peat_ditches_area_start is not None else 0,
                "percentage_ditches_end": input.peat_ditches_area_w if input.peat_ditches_area_w is not None else 0,
                "rate_type": self.change_rate.name,
                "ef_co2_onsite_ref": self.onsite_ef_w.co2,
                "ef_co2_onsite_tier_2": input.onsite_co2_peat_t2_w,
                "ef_ch4_onsite_ref": self.onsite_ef_w.ch4,
                "ef_ch4_onsite_tier_2": input.onsite_ch4_peat_t2_w,
                "ef_n2o_onsite_ref": self.onsite_ef_w.n2o,
                "ef_n2o_onsite_tier_2": input.onsite_n2o_peat_t2_w,
                "ef_doc_offsite_ref": self.offsite_ef_w.doc,
                "ef_doc_offsite_tier_2": input.offsite_doc_peat_t2_w,
                "ef_ch4_offsite_ref": self.offsite_ef_w.ch4,
                "ef_ch4_offsite_tier_2": input.offsite_ch4_peat_t2_w,
                "methane_constant": project.gwp.ch4,
                "nitrous_constant": project.gwp.n2o,
                "weight_peat": self.conversion_factor_wo.weight,
                "mass_tonnes_tier_2": input.peat_density_t2_w,  # TODO: Change to volume of air dry peat for excavated area
                "conversion_factor_volume": self.conversion_factor_wo.volume,
                "c_fraction_ref": 1,  # TODO: Should be conversion_factor_w.volume,
                "extraction_height_start": input.peat_extraction_height_start if input.peat_extraction_height_start is not None else 0,
                "extraction_height_end": input.peat_extraction_height_w if input.peat_extraction_height_w is not None else 0,
                "delay": self.activity.delay,
                "implementation_time": self.activity.implementation_years,
                "capitalization_time": self.activity.capitalization_years,
            }

            self.peat_extraction_math_w = MathPeatExtraction(**self.peat_extraction_inputs_w)
            self.peat_extraction_math_w.calculate_emissions()

        self.organic_soil_inputs_wo = {
            "fire_boolean_end": self.is_fire_used_wo,
            "fire_periodicity_end": input.soil_fire_periodicity_wo,
            "area_affected_by_action_end": self.area_affected_by_module,
            "fire_area_end": self.fire_area(input.fire_type_wo, input.drainage_area_wo),
            "dry_matter_ref_fire": self.dry_matter_wo.value if self.is_fire_used_wo else None,
            "dry_matter_tier_2_fire": input.mean_dry_matter_t2_wo,
            "percentage_area_burned_end": input.soil_fire_impact_percentage_wo,
            "ef_co2_ref_fire": self.fire_ref.co2,
            "ef_co2_tier_2_fire": input.fire_on_soil_co2_t2_wo,
            "ef_co_ref_fire": self.fire_ref.co,
            "ef_co_tier_2_fire": input.fire_on_soil_co_t2_wo,
            "ef_ch4_ref_fire": self.fire_ref.ch4,
            "ef_ch4_tier_2_fire": input.fire_on_soil_ch4_t2_wo,
            "methane_constant": project.gwp.ch4,
            "rate_type": self.change_rate.name,
            "implementation_time": self.activity.implementation_years,
            "capitalization_time": self.activity.capitalization_years,
            "nitrous_constant": project.gwp.n2o,
            "ef_doc_ref_drainage_initial": self.ef_offsite_start.doc,
            "ef_doc_tier_2_drainage_initial": input.offsite_doc_drainage_t2_start,
            "area_drained_start": input.drainage_area_start,
            "area_drained_end": input.drainage_area_wo,
            "ef_co2_ref_drainage_initial": self.ef_onsite_start.co2,
            "ef_co2_tier_2_drainage_initial": input.onsite_co2_drainage_t2_start,
            "percentage_ditches_start": input.ditches_area_start,
            "percentage_ditches_end": input.ditches_area_wo,
            "ef_ch4_onsite_ref_drainage_initial": self.ef_onsite_start.ch4,
            "ef_ch4_onsite_tier_2_drainage_initial": input.onsite_ch4_drainage_t2_start,
            "ef_ch4_offsite_ref_drainage_initial": self.ef_offsite_start.ch4,
            "ef_ch4_offsite_tier_2_drainage_initial": input.offsite_ch4_drainage_t2_start,
            "ef_n2o_ref_drainage_initial": self.ef_onsite_start.n2o,
            "ef_n2o_tier_2_drainage_initial": input.onsite_n2o_drainage_t2_start,
            "ef_doc_ref_drainage_final": self.ef_offsite_wo.doc,
            "ef_doc_tier_2_drainage_final": input.offsite_doc_drainage_t2_wo,
            "ef_co2_ref_drainage_final": self.ef_onsite_wo.co2,
            "ef_co2_tier_2_drainage_final": input.onsite_co2_drainage_t2_wo,
            "ef_ch4_onsite_ref_drainage_final": self.ef_onsite_wo.ch4,
            "ef_ch4_onsite_tier_2_drainage_final": input.onsite_ch4_drainage_t2_wo,
            "ef_ch4_offsite_ref_drainage_final": self.ef_offsite_wo.ch4,
            "ef_ch4_offsite_tier_2_drainage_final": input.offsite_ch4_drainage_t2_wo,
            "ef_n2o_ref_drainage_final": self.ef_onsite_wo.n2o,
            "ef_n2o_tier_2_drainage_final": input.onsite_n2o_drainage_t2_wo,
            "ef_doc_rewetting_initial": self.rewetting_start.doc,
            "ef_doc_rewetting_initial_tier_2": input.offsite_doc_rewetting_t2_start,
            "ef_co2_rewetting_initial": self.rewetting_start.co2,
            "ef_co2_rewetting_initial_tier_2": input.onsite_co2_rewetting_t2_start,
            "ef_ch4_rewetting_initial": self.rewetting_start.ch4,
            "ef_ch4_rewetting_initial_tier_2": input.onsite_ch4_rewetting_t2_start,
            "ef_n2o_rewetting_initial": self.rewetting_start.n2o,
            "ef_n2o_rewetting_initial_tier_2": input.onsite_n2o_rewetting_t2_start,
            "ef_doc_rewetting_final": self.rewetting_wo.doc,
            "ef_doc_rewetting_final_tier_2": input.offsite_doc_rewetting_t2_wo,
            "ef_co2_rewetting_final": self.rewetting_wo.co2,
            "ef_co2_rewetting_final_tier_2": input.onsite_co2_rewetting_t2_wo,
            "ef_ch4_rewetting_final": self.rewetting_wo.ch4,
            "ef_ch4_rewetting_final_tier_2": input.onsite_ch4_rewetting_t2_wo,
            "ef_n2o_rewetting_final": self.rewetting_wo.n2o,
            "ef_n2o_rewetting_final_tier_2": input.onsite_n2o_rewetting_t2_wo,
            "maximum_area_for_water_management": self.area_affected_by_module,
            "delay": self.activity.delay,
        }

        self.organic_soil_math_wo = MathOrganicSoil(**self.organic_soil_inputs_wo)
        self.organic_soil_math_wo.calculate_emissions()

        if input.peat_area_wo is not None:
            self.peat_extraction_inputs_wo = {
                "hectares_start": input.peat_area_start if input.peat_area_start is not None else 0,
                "hectares_end": input.peat_area_wo,
                "percentage_ditches_start": input.peat_ditches_area_start if input.peat_ditches_area_start is not None else 0,
                "percentage_ditches_end": input.peat_ditches_area_wo if input.peat_ditches_area_wo is not None else 0,
                "rate_type": self.change_rate.name,
                "ef_co2_onsite_ref": self.onsite_ef_wo.co2,
                "ef_co2_onsite_tier_2": input.onsite_co2_peat_t2_wo,
                "ef_ch4_onsite_ref": self.onsite_ef_wo.ch4,
                "ef_ch4_onsite_tier_2": input.onsite_ch4_peat_t2_wo,
                "ef_n2o_onsite_ref": self.onsite_ef_wo.n2o,
                "ef_n2o_onsite_tier_2": input.onsite_n2o_peat_t2_wo,
                "ef_doc_offsite_ref": self.offsite_ef_wo.doc,
                "ef_doc_offsite_tier_2": input.offsite_doc_peat_t2_wo,
                "ef_ch4_offsite_ref": self.offsite_ef_wo.ch4,
                "ef_ch4_offsite_tier_2": input.offsite_ch4_peat_t2_wo,
                "methane_constant": project.gwp.ch4,
                "nitrous_constant": project.gwp.n2o,
                "weight_peat": self.conversion_factor_wo.weight,
                "mass_tonnes_tier_2": input.peat_density_t2_wo,  # TODO: Change to volume of air dry peat for excavated area
                "conversion_factor_volume": self.conversion_factor_wo.volume,
                "c_fraction_ref": 1,  # TODO: Should be conversion_factor_wo.volume,
                "extraction_height_start": input.peat_extraction_height_start if input.peat_extraction_height_start is not None else 0,
                "extraction_height_end": input.peat_extraction_height_wo if input.peat_extraction_height_wo is not None else 0,
                "delay": self.activity.delay,
                "implementation_time": self.activity.implementation_years,
                "capitalization_time": self.activity.capitalization_years,
            }

            self.peat_extraction_math_wo = MathPeatExtraction(**self.peat_extraction_inputs_wo)
            self.peat_extraction_math_wo.calculate_emissions()

        self.inputs_w = {
            "organic_soil": self.organic_soil_inputs_w,
            "peat_extraction": self.peat_extraction_inputs_w,
        }

        self.inputs_wo = {
            "organic_soil": self.organic_soil_inputs_wo,
            "peat_extraction": self.peat_extraction_inputs_wo,
        }

        self.organic_soil_results_w = self.organic_soil_math_w.result if self.organic_soil_math_w else MathResult(self.activity.implementation_years, self.activity.capitalization_years, self.activity.delay)
        self.organic_soil_results_wo = self.organic_soil_math_wo.result if self.organic_soil_math_wo else MathResult(self.activity.implementation_years, self.activity.capitalization_years, self.activity.delay)

        if input.peat_area_w is not None:
            self.peat_extraction_results_w = self.peat_extraction_math_w.result if self.peat_extraction_math_w else MathResult(self.activity.implementation_years, self.activity.capitalization_years, self.activity.delay)
            self.results_w += self.peat_extraction_results_w
        if input.peat_area_wo is not None:
            self.peat_extraction_results_wo = self.peat_extraction_math_wo.result if self.peat_extraction_math_wo else MathResult(self.activity.implementation_years, self.activity.capitalization_years, self.activity.delay)
            self.results_wo += self.peat_extraction_results_wo

        self.results_w += self.organic_soil_results_w
        self.results_wo += self.organic_soil_results_wo

        results_tuple = (self.results_w, self.results_wo)

        return results_tuple


class ForestManagementCalculator(LandModuleCalculator):
    def __init__(self, module: LandModule) -> None:
        super().__init__(module)

        self.forest: ForestManagement = self.luc.forestmanagement if self.luc else self.module
        self.math_start_w: MathForestManagement = None
        self.math_start_wo: MathForestManagement = None
        self.math_w: MathForestManagement = None
        self.math_wo: MathForestManagement = None

        self.is_afforestation_w = False
        self.is_afforestation_wo = False

        self.has_t2_growth_start = False
        self.has_t2_growth_w = False
        self.has_t2_growth_wo = False

        # TODO: Rename all BGB to RootToShoot
        self.litter_dw = ipcc.LitterDeadwoodCarbonStock()
        self.agb_growth = ipcc.ForestManagementAGBGrowth()
        self.rshoot_before_20_yrs = ipcc.ForestManagementRootToShoot()
        self.rshoot_after_20_yrs = ipcc.ForestManagementRootToShoot()
        self.agb_under_20_yrs = ipcc.ForestManagementAGB()
        self.agb_over_20_yrs = ipcc.ForestManagementAGB()

        self.fra_carbon_stock = ipcc.FRACarbonStock()

        self.agb_max_start = None
        self.bgb_max_start = None
        self.agb_growth_over_20_start = None
        self.agb_growth_under_20_start = None
        self.agb_start_start = None
        self.litter_dw_start_start = None
        self.litter_dw_max_start = None

        self.agb_max_w = None
        self.bgb_max_w = None
        self.agb_growth_over_20_w = None
        self.agb_growth_under_20_w = None
        self.agb_start_w = None
        self.litter_dw_start_w = None
        self.litter_dw_max_w = None

        self.agb_max_wo = None
        self.bgb_max_wo = None
        self.agb_growth_over_20_wo = None
        self.agb_growth_under_20_wo = None
        self.agb_start_wo = None
        self.litter_dw_start_wo = None
        self.litter_dw_max_wo = None

        self.bgb_max_start = None
        self.bgb_max_w = None
        self.bgb_max_wo = None

        self.agb_under_20_start = None
        self.agb_over_20_start = None

        self.agb_under_20_w = None
        self.agb_over_20_w = None

        self.agb_under_20_wo = None
        self.agb_over_20_wo = None

        self.disturbances = None

    def get_defaults(self, calculate=False) -> dict:
        super().get_defaults(calculate)

        if calculate:
            self.calculate()
            self.bgb_max_start = getattr(self.math_start, "max_bgb_value", 0)
            self.bgb_max_w = getattr(self.math_w, "max_bgb_value", 0)
            self.bgb_max_wo = getattr(self.math_wo, "max_bgb_value", 0)

        land_use_type = self.module.land_use_type_start

        # The lookup error messages below format these names, so a missing one would surface as
        # an AttributeError on None instead of telling the analyst what to fill in.
        missing = [
            label
            for label, value in (
                ("land use type (start)", land_use_type),
                ("land use type (with project)", self.module.land_use_type_w),
                ("land use type (without project)", self.module.land_use_type_wo),
                ("forest type", self.forest.forest_type),
                ("project climate", self.climate),
                ("project region", self.region),
            )
            if value is None
        ]
        if missing:
            raise ValueError(f"Forest Management cannot be calculated: missing {', '.join(missing)}.")

        self.is_afforestation_w = self.luc and self.luc.module_type_w.class_name == "ForestManagement" and self.luc.module_type_start.class_name != "ForestManagement"
        self.is_afforestation_wo = self.luc and self.luc.module_type_wo.class_name == "ForestManagement" and self.luc.module_type_start.class_name != "ForestManagement"

        self.has_t2_growth_start = self.forest.agb_growth_rate_gt_20_yrs_t2_start and self.forest.agb_growth_rate_le_20_yrs_t2_start
        self.has_t2_growth_w = self.forest.agb_growth_rate_gt_20_yrs_t2_w and self.forest.agb_growth_rate_le_20_yrs_t2_w
        self.has_t2_growth_wo = self.forest.agb_growth_rate_gt_20_yrs_t2_wo and self.forest.agb_growth_rate_le_20_yrs_t2_wo

        crluft = {
            "climate": self.climate,
            "region": self.region,
            "land_use_type": land_use_type,
            "forest_type": self.forest.forest_type,
        }

        AGB_GROWTH_NOT_FOUND = f"AGB Growth not found for ({self.forest.forest_type.name}) {land_use_type.name} in {self.climate.name} climate, {self.region.name} region. Please insert t2 values for AGB Growth Rate for all scenarios."
        RSHOOT_UNDER_20_NOT_FOUND = f"Root-to-shoot (under 20 years) not found for ({self.forest.forest_type.name}) {land_use_type.name} in {self.climate.name} climate, {self.region.name} region. Please insert t2 values for Root-to-shoot (under 20 years) for all scenarios."
        RSHOOT_OVER_20_NOT_FOUND = f"Root-to-shoot (over 20 years) not found for ({self.forest.forest_type.name}) {land_use_type.name} in {self.climate.name} climate, {self.region.name} region. Please insert t2 values for Root-to-shoot (over 20 years) for all scenarios."
        LITTER_DW_NOT_FOUND = f"Litter/Deadwood Carbon Stock reference value not found for ({self.forest.forest_type.name}) {land_use_type.name} in {self.climate.name} climate, {self.region.name} region."

        # NOTE: For non-forest is ipcc.AfforestationCombustionFactor (used in OLUC?)
        self.combustion_factor_start: ipcc.ForestCombustionFactor = utils.get_or_raise(
            ipcc.ForestCombustionFactor,
            {"land_use_type": self.module.land_use_type_start, "climate": self.climate, "forest_type": self.forest.forest_type},
            f"Combustion Factor Start not found for {self.module.land_use_type_start.name}, {self.climate.name}, {self.forest.forest_type.name}",
        )
        self.combustion_factor_w: ipcc.ForestCombustionFactor = utils.get_or_raise(
            ipcc.ForestCombustionFactor,
            {"land_use_type": self.module.land_use_type_w, "climate": self.climate, "forest_type": self.forest.forest_type},
            f"Combustion Factor W not found for {self.module.land_use_type_w.name}, {self.climate.name}, {self.forest.forest_type.name}",
        )
        self.combustion_factor_wo: ipcc.ForestCombustionFactor = utils.get_or_raise(
            ipcc.ForestCombustionFactor,
            {"land_use_type": self.module.land_use_type_wo, "climate": self.climate, "forest_type": self.forest.forest_type},
            f"Combustion Factor WO not found for {self.module.land_use_type_wo.name}, {self.climate.name}, {self.forest.forest_type.name}",
        )

        try:
            self.litter_dw = ipcc.LitterDeadwoodCarbonStock.objects.get(climate=self.climate, forest_type=self.forest.forest_type, land_use_type=land_use_type)
        except ipcc.LitterDeadwoodCarbonStock.DoesNotExist:
            raise ValueError(LITTER_DW_NOT_FOUND)

        try:
            self.agb_growth = ipcc.ForestManagementAGBGrowth.objects.get(**crluft)
        except ipcc.ForestManagementAGBGrowth.DoesNotExist:
            self.agb_growth = None

        if not self.agb_growth and (not self.has_t2_growth_start or not self.has_t2_growth_w or not self.has_t2_growth_wo):
            raise ValueError(AGB_GROWTH_NOT_FOUND)

        before_2_yrs = self.agb_growth.value_upto_20_years
        after_20_yrs = self.agb_growth.value_after_20_years

        self.rshoot_before_20_yrs = ipcc.ForestManagementRootToShoot.objects.get_max_below_threshold(**crluft, threshold=before_2_yrs)
        if not self.rshoot_before_20_yrs:
            raise ValueError(RSHOOT_UNDER_20_NOT_FOUND)
        if self.rshoot_before_20_yrs.threshold is None:
            self.rshoot_before_20_yrs.threshold = 0

        self.rshoot_after_20_yrs = ipcc.ForestManagementRootToShoot.objects.get_max_below_threshold(**crluft, threshold=after_20_yrs)
        if not self.rshoot_after_20_yrs:
            raise ValueError(RSHOOT_OVER_20_NOT_FOUND)

        self.agb_under_20 = self.forest.get_agb_growth_ref(land_use_type=land_use_type, from_year=0)

        if self.agb_under_20 is None:
            self.agb_under_20 = ipcc.ForestManagementAGB()

        self.agb_under_20_start = self.agb_under_20_w = self.agb_under_20_wo = self.agb_under_20

        if self.module.is_start() and (self.agb_under_20 is None or any(x is None for x in [self.agb_under_20.agb_min, self.agb_under_20.agb_max])):
            if self.forest.agb_t2_start is None:
                raise ValueError(f"Reference values for AGB under 20 years for {self.climate.name} {self.forest.forest_condition_type.name} {self.forest.forest_type.name} {land_use_type.name}, in {self.region.name} are missing. Please fill the relevant tier 2 values.")
            self.agb_under_20_start.agb_min = self.agb_under_20_start.agb_max = self.forest.agb_t2_start

        # Check AGB under 20 years for with scenario
        if self.module.is_with() and (self.agb_under_20 is None or any(x is None for x in [self.agb_under_20.agb_min, self.agb_under_20.agb_max])):
            if self.forest.agb_t2_w is None:
                raise ValueError(f"Reference values for AGB under 20 years for {self.climate.name} {self.forest.forest_condition_type.name} {self.forest.forest_type.name} {land_use_type.name}, in {self.region.name} are missing. Please fill the relevant tier 2 values.")
            self.agb_under_20_w.agb_min = self.agb_under_20_w.agb_max = self.forest.agb_t2_w

        # Check AGB under 20 years for without scenario
        if self.module.is_without() and (self.agb_under_20 is None or any(x is None for x in [self.agb_under_20.agb_min, self.agb_under_20.agb_max])):
            if self.forest.agb_t2_wo is None:
                raise ValueError(f"Reference values for AGB under 20 years for {self.climate.name} {self.forest.forest_condition_type.name} {self.forest.forest_type.name} {land_use_type.name}, in {self.region.name} are missing. Please fill the relevant tier 2 values.")
            self.agb_under_20_wo.agb_min = self.agb_under_20_wo.agb_max = self.forest.agb_t2_wo

        if self.module.is_start() and (self.agb_under_20 is None or any(x is None for x in [self.agb_under_20.agb_growth_min, self.agb_under_20.agb_growth_max])):
            if self.forest.agb_growth_rate_le_20_yrs_t2_start is None:
                raise ValueError(f"Reference values for AGB growth under 20 years for {self.climate.name} {self.forest.forest_condition_type.name} {self.forest.forest_type.name} {land_use_type.name}, in {self.region.name} are missing. Please fill the relevant tier 2 values.")
            self.agb_under_20_start.agb_growth_min = self.agb_under_20_start.agb_growth_max = self.forest.agb_growth_rate_le_20_yrs_t2_start

        # Check AGB growth under 20 years for with scenario
        if self.module.is_with() and (self.agb_under_20 is None or any(x is None for x in [self.agb_under_20.agb_growth_min, self.agb_under_20.agb_growth_max])):
            if self.forest.agb_growth_rate_le_20_yrs_t2_w is None:
                raise ValueError(f"Reference values for AGB growth under 20 years for {self.climate.name} {self.forest.forest_condition_type.name} {self.forest.forest_type.name} {land_use_type.name}, in {self.region.name} are missing. Please fill the relevant tier 2 values.")
            self.agb_under_20_w.agb_growth_min = self.agb_under_20_w.agb_growth_max = self.forest.agb_growth_rate_le_20_yrs_t2_w

        # Check AGB growth under 20 years for without scenario
        if self.module.is_without() and (self.agb_under_20 is None or any(x is None for x in [self.agb_under_20.agb_growth_min, self.agb_under_20.agb_growth_max])):
            if self.forest.agb_growth_rate_le_20_yrs_t2_wo is None:
                raise ValueError(f"Reference values for AGB growth under 20 years for {self.climate.name} {self.forest.forest_condition_type.name} {self.forest.forest_type.name} {land_use_type.name}, in {self.region.name} are missing. Please fill the relevant tier 2 values.")
            self.agb_under_20_wo.agb_growth_min = self.agb_under_20_wo.agb_growth_max = self.forest.agb_growth_rate_le_20_yrs_t2_wo

        self.agb_over_20 = self.forest.get_agb_growth_ref(land_use_type=land_use_type, from_year=21 if "Secondary" in self.forest.forest_condition_type.name else 0)

        if self.agb_over_20 is None:
            self.agb_over_20 = ipcc.ForestManagementAGB()

        self.agb_over_20_start = self.agb_over_20_w = self.agb_over_20_wo = self.agb_over_20

        # Check AGB over 20 years for with scenario
        if self.module.is_with() and (any(x is None for x in [self.agb_over_20.agb_min, self.agb_over_20.agb_max])):
            if self.forest.agb_t2_w is None:
                raise ValueError(f"Reference values for AGB over 20 years for {self.climate.name} {self.forest.forest_condition_type.name} {self.forest.forest_type.name} {land_use_type.name}, in {self.region.name} are missing. Please fill the relevant tier 2 values.")
            self.agb_over_20_w.agb_min = self.agb_over_20_w.agb_max = self.forest.agb_t2_w

        # Check AGB over 20 years for without scenario
        if self.module.is_without() and (any(x is None for x in [self.agb_over_20.agb_min, self.agb_over_20.agb_max])):
            if self.forest.agb_t2_wo is None:
                raise ValueError(f"Reference values for AGB over 20 years for {self.climate.name} {self.forest.forest_condition_type.name} {self.forest.forest_type.name} {land_use_type.name}, in {self.region.name} are missing. Please fill the relevant tier 2 values.")
            self.agb_over_20_wo.agb_min = self.agb_over_20_wo.agb_max = self.forest.agb_t2_wo

        # Check AGB growth over 20 years for with scenario
        if self.module.is_with() and (any(x is None for x in [self.agb_over_20.agb_growth_min, self.agb_over_20.agb_growth_max])):
            if self.forest.agb_growth_rate_gt_20_yrs_t2_w is None:
                raise ValueError(f"Reference values for AGB growth over 20 years for {self.climate.name} {self.forest.forest_condition_type.name} {self.forest.forest_type.name} {land_use_type.name}, in {self.region.name} are missing. Please fill the relevant tier 2 values.")
            self.agb_over_20_w.agb_growth_min = self.agb_over_20_w.agb_growth_max = self.forest.agb_growth_rate_gt_20_yrs_t2_w

        # Check AGB growth over 20 years for without scenario
        if self.module.is_without() and (any(x is None for x in [self.agb_over_20.agb_growth_min, self.agb_over_20.agb_growth_max])):
            if self.forest.agb_growth_rate_gt_20_yrs_t2_wo is None:
                raise ValueError(f"Reference values for AGB growth over 20 years for {self.climate.name} {self.forest.forest_condition_type.name} {self.forest.forest_type.name} {land_use_type.name}, in {self.region.name} are missing. Please fill the relevant tier 2 values.")
            self.agb_over_20_wo.agb_growth_min = self.agb_over_20_wo.agb_growth_max = self.forest.agb_growth_rate_gt_20_yrs_t2_wo

        # START - Reference Values for forest remaining forest

        self.agb_max_start = statistics.mean([self.agb_over_20_start.agb_min, self.agb_over_20_start.agb_max]) if all([self.agb_over_20_start.agb_min, self.agb_over_20_start.agb_max]) else self.forest.agb_t2_start
        self.agb_growth_over_20_start = statistics.mean([self.agb_over_20_start.agb_growth_max, self.agb_over_20_start.agb_growth_min]) if all([self.agb_over_20_start.agb_growth_max, self.agb_over_20_start.agb_growth_min]) else self.forest.agb_growth_rate_gt_20_yrs_t2_start
        self.agb_growth_under_20_start = 0
        self.agb_start_start = self.agb_max_start
        self.litter_dw_start_start = self.litter_dw
        self.litter_dw_max_start = self.litter_dw

        self.agb_max_w = statistics.mean([self.agb_over_20_w.agb_min, self.agb_over_20_w.agb_max]) if all([self.agb_over_20_w.agb_min, self.agb_over_20_w.agb_max]) else self.forest.agb_t2_w
        self.agb_growth_over_20_w = statistics.mean([self.agb_over_20_w.agb_growth_max, self.agb_over_20_w.agb_growth_min]) if all([self.agb_over_20_w.agb_growth_max, self.agb_over_20_w.agb_growth_min]) else self.forest.agb_growth_rate_gt_20_yrs_t2_w
        self.agb_growth_under_20_w = 0
        self.agb_start_w = self.agb_max_w
        self.litter_dw_start_w = self.litter_dw
        self.litter_dw_max_w = self.litter_dw

        # TODO: What reference values do I choose for the start scenario?
        # TODO: Add litter start, litter end. Affo -> start=0, end=reference_values. Forest -> start=reference_values, end=refernce_values

        self.agb_max_wo = statistics.mean([self.agb_over_20_wo.agb_min, self.agb_over_20_wo.agb_max]) if all([self.agb_over_20_wo.agb_min, self.agb_over_20_wo.agb_max]) else self.forest.agb_t2_wo
        self.agb_growth_over_20_wo = statistics.mean([self.agb_over_20_wo.agb_growth_max, self.agb_over_20_wo.agb_growth_min]) if all([self.agb_over_20_wo.agb_growth_max, self.agb_over_20_wo.agb_growth_min]) else self.forest.agb_growth_rate_gt_20_yrs_t2_wo
        self.agb_growth_under_20_wo = 0
        self.agb_start_wo = self.agb_max_wo
        self.litter_dw_start_wo = self.litter_dw
        self.litter_dw_max_wo = self.litter_dw
        # END - Reference Values for forest remaining forest

        if self.is_afforestation_w:
            self.agb_max_w = statistics.mean([self.agb_over_20_w.agb_min, self.agb_over_20_w.agb_max]) if self.activity.implementation_years > 20 else statistics.mean([self.agb_under_20_w.agb_min, self.agb_under_20_w.agb_max]) if all([self.agb_under_20_w.agb_min, self.agb_under_20_w.agb_max]) else self.forest.agb_t2_w
            self.agb_growth_under_20_w = statistics.mean([self.agb_under_20_w.agb_growth_max, self.agb_under_20_w.agb_growth_min]) if all([self.agb_under_20_w.agb_growth_max, self.agb_under_20_w.agb_growth_min]) else self.forest.agb_growth_rate_le_20_yrs_t2_w
            self.agb_start_w = 0
            self.litter_dw_start_w = SimpleNamespace(litter=0, dw=0)

        if self.is_afforestation_wo:
            self.agb_max_wo = (
                statistics.mean([self.agb_over_20_wo.agb_min, self.agb_over_20_wo.agb_max]) if self.activity.implementation_years > 20 else statistics.mean([self.agb_under_20_wo.agb_min, self.agb_under_20_wo.agb_max]) if all([self.agb_under_20_wo.agb_min, self.agb_under_20_wo.agb_max]) else self.forest.agb_t2_wo
            )
            self.agb_growth_under_20_wo = statistics.mean([self.agb_under_20_wo.agb_growth_max, self.agb_under_20_wo.agb_growth_min]) if all([self.agb_under_20_wo.agb_growth_max, self.agb_under_20_wo.agb_growth_min]) else self.forest.agb_growth_rate_le_20_yrs_t2_wo
            self.agb_start_wo = 0
            self.litter_dw_start_wo = SimpleNamespace(litter=0, dw=0)

        has_fra_as_data_source = self.module.data_source is not None and self.module.data_source.short_name == "FRA"

        if has_fra_as_data_source:
            self.fra_carbon_stock: ipcc.FRACarbonStock = ipcc.FRACarbonStock.objects.filter(country=self.country).first()
            if self.fra_carbon_stock is None:
                raise ValueError(f"FRA carbon stock data not found for {self.country.name}")
            self.agb_max_start = self.fra_carbon_stock.agb if self.fra_carbon_stock.agb is not None else 0
            self.agb_max_w = self.fra_carbon_stock.agb if self.fra_carbon_stock.agb is not None else 0
            self.agb_max_wo = self.fra_carbon_stock.agb if self.fra_carbon_stock.agb is not None else 0
            self.agb_start_start = self.agb_max_start  # NOTE: Lorenzo 31/07/2025: AGB is basically AGB Max, so they can be set as equal
            self.agb_start_w = self.agb_max_w  # NOTE: Lorenzo 31/07/2025: AGB is basically AGB Max, so they can be set as equal
            self.agb_start_wo = self.agb_max_wo  # NOTE: Lorenzo 31/07/2025: AGB is basically AGB Max, so they can be set as equal
            self.bgb_max_start = self.fra_carbon_stock.bgb if self.fra_carbon_stock.bgb is not None else 0
            self.bgb_max_w = self.fra_carbon_stock.bgb if self.fra_carbon_stock.bgb is not None else 0
            self.bgb_max_wo = self.fra_carbon_stock.bgb if self.fra_carbon_stock.bgb is not None else 0
            self.bgb_start_start = self.bgb_max_start  # NOTE: Lorenzo 29/01/2026: BGB is basically BGB Max, so they can be set as equal
            self.bgb_start_w = self.bgb_max_w  # NOTE: Lorenzo 29/01/2026: BGB is basically BGB Max, so they can be set as equal
            self.bgb_start_wo = self.bgb_max_wo  # NOTE: Lorenzo 29/01/2026: BGB is basically BGB Max, so they can be set as equal
            self.litter_dw_max_start.litter = self.fra_carbon_stock.litter if self.fra_carbon_stock.litter is not None else 0
            self.litter_dw_max_w.litter = self.fra_carbon_stock.litter if self.fra_carbon_stock.litter is not None else 0
            self.litter_dw_max_wo.litter = self.fra_carbon_stock.litter if self.fra_carbon_stock.litter is not None else 0
            self.litter_dw_max_start.dw = self.fra_carbon_stock.deadwood if self.fra_carbon_stock.deadwood is not None else 0
            self.litter_dw_max_w.dw = self.fra_carbon_stock.deadwood if self.fra_carbon_stock.deadwood is not None else 0
            self.litter_dw_max_wo.dw = self.fra_carbon_stock.deadwood if self.fra_carbon_stock.deadwood is not None else 0

            # NOTE: Lorenzo 01/08/2025: For forest remaining forest (no affo), the litter and deadwood start are the same as the max values
            if not self.is_afforestation_w:
                self.litter_dw_start_w.litter = self.litter_dw_max_start.litter
                self.litter_dw_start_w.dw = self.litter_dw_max_start.dw
            if not self.is_afforestation_wo:
                self.litter_dw_start_wo.litter = self.litter_dw_max_wo.litter
                self.litter_dw_start_wo.dw = self.litter_dw_max_wo.dw

        # Reverse-relation managers raise on unsaved ForestManagement
        # instances (same pattern as Settlement / FloodedRice). The
        # permutation runner builds ForestManagement unsaved — without a
        # pk the related disturbances queryset is empty by construction.
        # Downstream code calls ``self.disturbances.values_list(...)`` so we
        # keep a queryset shape via ``ForestDisturbance.objects.none()``.
        self.disturbances: list[ForestDisturbance] = (
            self.module.disturbances.all() if self.module.pk else ForestDisturbance.objects.none()
        )

        return super().get_defaults(calculate)

    def calculate(self) -> Result:
        super().calculate(self)

        if self.forest.is_stock_difference():
            return calculate_stock_difference(self)

        self.get_defaults()

        if self.module.is_start():
            self.inputs_start = {
                "capitalization_time": self.activity.capitalization_years,
                "implementation_time": self.activity.implementation_years,
                "rate_type": self.change_rate.name,
                "hectares_start": self.area,
                "hectares_end": 0,
                "rotation_recurrence": self.forest.rotation_length_yrs_start,
                "rotation_start_year": self.forest.rotation_start_year_t2_start,
                "rotation_percentage_energy": self.forest.rotation_percentage_biomass_for_energy_start,
                "bgb_ratio_threshold": self.rshoot_before_20_yrs.threshold,
                "bgb_ratio_under_threshold": self.rshoot_before_20_yrs.value,
                "bgb_ratio_over_threshold": self.rshoot_after_20_yrs.value,
                "bgb_yearly_growth_under_20_tier_2": self.forest.bgb_growth_rate_le_20_yrs_t2_start,
                "bgb_yearly_growth_over_20_tier_2": self.forest.bgb_growth_rate_gt_20_yrs_t2_start,
                "agb_start_default": self.agb_start_start,
                "agb_start_tier_2": self.forest.agb_t2_start if self.forest.agb_t2_start else self.agb_start_start,  # TODO: Lorenzo 18/07/2025: Discuss all afforestation-related tier 2 values
                "agb_yearly_growth_under_20_default": self.agb_growth_under_20_start,
                "agb_yearly_growth_under_20_tier_2": self.forest.agb_growth_rate_le_20_yrs_t2_start,
                "agb_yearly_growth_over_20_default": self.agb_growth_over_20_start,
                "agb_yearly_growth_over_20_tier_2": self.forest.agb_growth_rate_gt_20_yrs_t2_start,
                "max_agb_value_default": self.agb_max_start,
                "max_agb_value_tier_2": self.forest.agb_max_t2_start,
                "max_bgb_value_default": self.bgb_max_start,
                "max_bgb_value_tier_2": self.forest.bgb_max_t2_start,
                "disturbance_recurrence": list(self.disturbances.values_list("recurrence_yrs_start", flat=True)) if self.disturbances else None,
                "disturbance_percentage": list(self.disturbances.values_list("percentage_biomass_destruction_start", flat=True)) if self.disturbances else None,
                "disturbance_year_of_start": list(self.disturbances.values_list("start_year_t2_start", flat=True)) if self.disturbances else None,
                "disturbance_percentage_fire": [1 if "fire" in d.disturbance_type.name.casefold() else 0 for d in self.disturbances] if self.disturbances.count() > 0 else [],
                "logging_recurrence": self.forest.logging_recurrence_yrs_start,
                "logging_percentage": self.forest.logging_percentage_agb_logged_start,
                "logging_percentage_energy": self.forest.logging_percentage_biomass_for_energy_start,
                "logging_year_of_start": self.forest.logging_start_year_t2_start,
                "litter_20_years_default": self.litter_dw.litter,
                "litter_start": self.litter_dw_start_start.litter,
                "litter_max": self.litter_dw_max_start.litter,
                "litter_20_years_tier_2": self.forest.litter_t2_start,
                "deadwood_20_years_default": self.litter_dw.dw,
                "deadwood_start": self.litter_dw_start_start.dw,
                "deadwood_max": self.litter_dw_max_start.dw,
                "deadwood_20_years_tier_2": self.forest.deadwood_t2_start,
                "soc_start_default": self.soc_start.value,
                "soc_end_default": self.soc_start.value,
                "soc_start_tier_2": self.soc_t2_start,
                "soc_end_tier_2": self.soc_t2_start,
                "fmg_start_default": self.fmg_start.value,
                "fmg_end_default": self.fmg_start.value,
                "fmg_start_tier_2": self.module_start.fmg_t2_start,
                "fmg_end_tier_2": self.forest.fmg_t2_start,
                "flu_start_default": self.flu_start.value,
                "flu_end_default": self.flu_start.value,
                "flu_start_tier_2": self.module_start.flu_t2_start,
                "flu_end_tier_2": self.forest.flu_t2_start,
                "fi_start_default": self.fi_start.value,
                "fi_end_default": self.fi_start.value,
                "fi_start_tier_2": self.module_start.fi_t2_start,
                "fi_end_tier_2": self.forest.fi_t2_start,
                "ef_methane": self.project.gwp.ch4,
                "ef_nitrous": self.project.gwp.n2o,
                "forest_cf": self.combustion_factor_start.value,
                "forest_gef_ch4": self.combustion_factor_start.ch4,
                "forest_gef_n2o": self.combustion_factor_start.n2o,
                "forest_gef_co2": self.combustion_factor_start.co2,
                "mangrove_factor": utils.NON_MANGROVE_FACTOR,
                "degradation_percentage": self.forest.average_yearly_degradation_percentage_start,
                "ef_nitrous_som": self.som.value,
                "nitrous_constant": self.project.gwp.n2o,
                "methane_constant": self.project.gwp.ch4,
                "delay": self.activity.delay,
                "is_same_forest_type": False,
                "forest_start": None,
            }

            log.debug(f"Forest inputs start: {self.inputs_start}")

            self.math_start = MathForestManagement(**self.inputs_start)
            self.math_start.calculate_emissions()

        self.results_start = self.math_start.result if self.math_start else MathResult(self.activity.implementation_years, self.activity.capitalization_years, self.activity.delay)

        if self.module.is_with():
            self.inputs_w = {
                "capitalization_time": self.activity.capitalization_years,
                "implementation_time": self.activity.implementation_years,
                "rate_type": self.change_rate.name,
                "hectares_start": 0,
                "hectares_end": self.area,
                "rotation_recurrence": self.forest.rotation_length_yrs_w,
                "rotation_start_year": self.forest.rotation_start_year_t2_w,
                "rotation_percentage_energy": self.forest.rotation_percentage_biomass_for_energy_w,
                "bgb_ratio_threshold": self.rshoot_before_20_yrs.threshold,
                "bgb_ratio_under_threshold": self.rshoot_before_20_yrs.value,
                "bgb_ratio_over_threshold": self.rshoot_after_20_yrs.value,
                "bgb_yearly_growth_under_20_tier_2": self.forest.bgb_growth_rate_le_20_yrs_t2_w,
                "bgb_yearly_growth_over_20_tier_2": self.forest.bgb_growth_rate_gt_20_yrs_t2_w,
                "agb_start_default": self.agb_start_w,
                "agb_start_tier_2": self.forest.agb_t2_w if not self.is_afforestation_w else self.agb_start_w,
                "agb_yearly_growth_under_20_default": self.agb_growth_under_20_w,
                "agb_yearly_growth_under_20_tier_2": self.forest.agb_growth_rate_le_20_yrs_t2_w,
                "agb_yearly_growth_over_20_default": self.agb_growth_over_20_w,
                "agb_yearly_growth_over_20_tier_2": self.forest.agb_growth_rate_gt_20_yrs_t2_w,
                "max_agb_value_default": self.agb_max_w,
                "max_agb_value_tier_2": self.forest.agb_max_t2_w,
                "max_bgb_value_default": self.bgb_max_w,
                "max_bgb_value_tier_2": self.forest.bgb_max_t2_w,
                "disturbance_recurrence": list(self.disturbances.values_list("recurrence_yrs_w", flat=True)) if self.disturbances else None,
                "disturbance_percentage": list(self.disturbances.values_list("percentage_biomass_destruction_w", flat=True)) if self.disturbances else None,
                "disturbance_year_of_start": list(self.disturbances.values_list("start_year_t2_w", flat=True)) if self.disturbances else None,
                "disturbance_percentage_fire": [1 if "fire" in d.disturbance_type.name.casefold() else 0 for d in self.disturbances] if self.disturbances.count() > 0 else [],
                "logging_recurrence": self.forest.logging_recurrence_yrs_w,
                "logging_percentage": self.forest.logging_percentage_agb_logged_w,
                "logging_percentage_energy": self.forest.logging_percentage_biomass_for_energy_w,
                "logging_year_of_start": self.forest.logging_start_year_t2_w,
                "litter_20_years_default": self.litter_dw.litter,
                "litter_start": self.litter_dw_start_w.litter,  # -----> added litter start, initial value, if forest is already there it is value of litter if afforestation it is 0
                "litter_max": self.litter_dw_max_w.litter,  # -----> added litter max, maximum value of litter, value of forest being present
                "litter_20_years_tier_2": self.forest.litter_t2_w,
                "deadwood_20_years_default": self.litter_dw.dw,
                "deadwood_start": self.litter_dw_start_w.dw,  # -----> added deadwood start, initial value, if forest is already there it is value of deadwood if afforestation it is 0
                "deadwood_max": self.litter_dw_max_w.dw,  # -----> added deadwood max, maximum value of deadwood, value of forest being present
                "deadwood_20_years_tier_2": self.forest.deadwood_t2_w,
                "soc_start_default": self.soc_start.value,
                "soc_end_default": self.soc_w.value,
                "soc_start_tier_2": self.soc_t2_start,
                "soc_end_tier_2": self.soc_t2_w,
                "fmg_start_default": self.fmg_start.value,
                "fmg_end_default": self.fmg_w.value,
                "fmg_start_tier_2": self.module_start.fmg_t2_start,
                "fmg_end_tier_2": self.forest.fmg_t2_w,
                "flu_start_default": self.flu_start.value,
                "flu_end_default": self.flu_w.value,
                "flu_start_tier_2": self.module_start.flu_t2_start,
                "flu_end_tier_2": self.forest.flu_t2_w,
                "fi_start_default": self.fi_start.value,
                "fi_end_default": self.fi_w.value,
                "fi_start_tier_2": self.module_start.fi_t2_start,
                "fi_end_tier_2": self.forest.fi_t2_w,
                "ef_methane": self.project.gwp.ch4,
                "ef_nitrous": self.project.gwp.n2o,
                "forest_cf": self.combustion_factor_w.value,
                "forest_gef_ch4": self.combustion_factor_w.ch4,
                "forest_gef_n2o": self.combustion_factor_w.n2o,
                "forest_gef_co2": self.combustion_factor_w.co2,
                "mangrove_factor": utils.NON_MANGROVE_FACTOR,  # set to 0.47 if not mangrove else 0.451 # TODO: (@Peter) Can be removed as it's not used anymore (also check Deforestation)
                "degradation_percentage": self.forest.average_yearly_degradation_percentage_w,
                "ef_nitrous_som": self.som.value,
                "nitrous_constant": self.project.gwp.n2o,
                "methane_constant": self.project.gwp.ch4,
                "delay": self.activity.delay,
                "is_same_forest_type": self.forest.forest_type == self.forest.forest_type,  # TODO: Becomes forest_type_start == forest_type_w
                "forest_start": self.math_start,  # TODO: Becomes math_start_w
            }

            log.debug(f"Forest inputs with: {self.inputs_w}")

            self.math_w = MathForestManagement(**self.inputs_w)
            self.math_w.calculate_emissions()

        if self.module.is_without():
            self.inputs_wo = {
                "capitalization_time": self.activity.capitalization_years,
                "implementation_time": self.activity.implementation_years,
                "rate_type": self.change_rate.name,
                "hectares_start": 0,
                "hectares_end": self.area,
                "rotation_recurrence": self.forest.rotation_length_yrs_wo,
                "rotation_start_year": self.forest.rotation_start_year_t2_wo,
                "rotation_percentage_energy": self.forest.rotation_percentage_biomass_for_energy_wo,
                "bgb_ratio_threshold": self.rshoot_before_20_yrs.threshold,
                "bgb_ratio_under_threshold": self.rshoot_before_20_yrs.value,
                "bgb_ratio_over_threshold": self.rshoot_after_20_yrs.value,
                "bgb_yearly_growth_under_20_tier_2": self.forest.bgb_growth_rate_le_20_yrs_t2_wo,
                "bgb_yearly_growth_over_20_tier_2": self.forest.bgb_growth_rate_gt_20_yrs_t2_wo,
                "agb_start_default": self.agb_start_wo,
                "agb_start_tier_2": self.forest.agb_t2_wo if not self.is_afforestation_wo else self.agb_start_wo,
                "agb_yearly_growth_under_20_default": self.agb_growth_under_20_wo,
                "agb_yearly_growth_under_20_tier_2": self.forest.agb_growth_rate_le_20_yrs_t2_wo,
                "agb_yearly_growth_over_20_default": self.agb_growth_over_20_wo,
                "agb_yearly_growth_over_20_tier_2": self.forest.agb_growth_rate_gt_20_yrs_t2_wo,
                "max_agb_value_default": self.agb_max_wo,
                "max_agb_value_tier_2": self.forest.agb_max_t2_wo,
                "max_bgb_value_default": self.bgb_max_wo,
                "max_bgb_value_tier_2": self.forest.bgb_max_t2_wo,
                "disturbance_recurrence": list(self.disturbances.values_list("recurrence_yrs_wo", flat=True)) if self.disturbances else None,
                "disturbance_percentage": list(self.disturbances.values_list("percentage_biomass_destruction_wo", flat=True)) if self.disturbances else None,
                "disturbance_year_of_start": list(self.disturbances.values_list("start_year_t2_wo", flat=True)) if self.disturbances else None,
                "disturbance_percentage_fire": [1 if "fire" in d.disturbance_type.name.casefold() else 0 for d in self.disturbances] if self.disturbances.count() > 0 else [],
                "logging_recurrence": self.forest.logging_recurrence_yrs_wo,
                "logging_percentage": self.forest.logging_percentage_agb_logged_wo,
                "logging_percentage_energy": self.forest.logging_percentage_biomass_for_energy_wo,
                "logging_year_of_start": self.forest.logging_start_year_t2_wo,
                "litter_20_years_default": self.litter_dw.litter,
                "litter_start": self.litter_dw_start_wo.litter,  # -----> added litter start, initial value, if forest is already there it is value of litter if afforestation it is 0
                "litter_max": self.litter_dw_max_wo.litter,  # -----> added litter max, maximum value of litter, value of forest being present
                "litter_20_years_tier_2": self.forest.litter_t2_wo,
                "deadwood_20_years_default": self.litter_dw.dw,
                "deadwood_start": self.litter_dw_start_wo.dw,  # -----> added deadwood start, initial value, if forest is already there it is value of deadwood if afforestation it is 0
                "deadwood_max": self.litter_dw_max_wo.dw,  # -----> added deadwood max, maximum value of deadwood, value of forest being present
                "deadwood_20_years_tier_2": self.forest.deadwood_t2_wo,
                "soc_start_default": self.soc_start.value,
                "soc_end_default": self.soc_wo.value,
                "soc_start_tier_2": self.soc_t2_start,
                "soc_end_tier_2": self.soc_t2_wo,
                "fmg_start_default": self.fmg_start.value,
                "fmg_end_default": self.fmg_wo.value,
                "fmg_start_tier_2": self.module_start.fmg_t2_start,
                "fmg_end_tier_2": self.forest.fmg_t2_wo,
                "flu_start_default": self.flu_start.value,
                "flu_end_default": self.flu_wo.value,
                "flu_start_tier_2": self.module_start.flu_t2_start,
                "flu_end_tier_2": self.forest.flu_t2_wo,
                "fi_start_default": self.fi_start.value,
                "fi_end_default": self.fi_wo.value,
                "fi_start_tier_2": self.module_start.fi_t2_start,
                "fi_end_tier_2": self.forest.fi_t2_wo,
                "ef_methane": self.project.gwp.ch4,
                "ef_nitrous": self.project.gwp.n2o,
                "forest_cf": self.combustion_factor_wo.value,
                "forest_gef_ch4": self.combustion_factor_wo.ch4,
                "forest_gef_n2o": self.combustion_factor_wo.n2o,
                "forest_gef_co2": self.combustion_factor_wo.co2,
                "mangrove_factor": utils.NON_MANGROVE_FACTOR,  # set to 0.47 if not mangrove else 0.451 # TODO: (@Peter) Can be removed as it's not used anymore (also check Deforestation)
                "degradation_percentage": self.forest.average_yearly_degradation_percentage_wo,
                "ef_nitrous_som": self.som.value,
                "nitrous_constant": self.project.gwp.n2o,
                "methane_constant": self.project.gwp.ch4,
                "delay": self.activity.delay,
                "is_same_forest_type": self.forest.forest_type == self.forest.forest_type,  # TODO: Becomes forest_type_start == forest_type_wo
                "forest_start": self.math_start,  # TODO: Becomes math_start_w
            }

            log.debug(f"Forest inputs without: {self.inputs_wo}")

            self.math_wo = MathForestManagement(**self.inputs_wo)
            self.math_wo.calculate_emissions()

        self.results_w = self.math_w.result if self.math_w else MathResult(self.activity.implementation_years, self.activity.capitalization_years, self.activity.delay)
        self.results_wo = self.math_wo.result if self.math_wo else MathResult(self.activity.implementation_years, self.activity.capitalization_years, self.activity.delay)

        if PLOT_GRAPHS:
            self.results_start.plot_emissions_and_aggregate_by_activity("forest_start")
            self.results_w.plot_emissions_and_aggregate_by_activity("forest_w")
            self.results_wo.plot_emissions_and_aggregate_by_activity("forest_wo")

        results_tuple = (self.results_start + self.results_w, self.results_start + self.results_wo)

        return results_tuple

    def defaults(self) -> DefaultData:
        return super().defaults()


class OtherLandCalculator(LandModuleCalculator):
    """
    Calculator for annual cropping modules.
    """

    def __init__(self, input) -> None:
        super().__init__(input)

    def get_defaults(self, calculate=False) -> dict:
        super().get_defaults(calculate)

    def calculate(self) -> Result:
        self.get_defaults()

        if self.module.is_start():
            self.inputs_start_w = {
                "hectares_start": self.area,
                "hectares_end": 0,
                "implementation_time": self.activity.implementation_years,
                "capitalization_time": self.activity.capitalization_years,
                "rate_type": self.change_rate.name,
                "nitrous_constant": self.project.gwp.n2o,
                "ef_nitrous_som": self.som.value,
                "soc_start_default": self.soc_start.value,
                "soc_end_default": self.soc_w.value,
                "soc_start_tier_2": self.soc_t2_start,
                "soc_end_tier_2": self.soc_t2_w,
                "calculate_soc_som": self.calculate_soc_som_start_w,
                "fmg_start_default": self.fmg_start.value,
                "fmg_end_default": self.fmg_w.value,
                "fmg_start_tier_2": self.module_start.fmg_t2_start,
                "fmg_end_tier_2": self.module_w.fmg_t2_w,
                "flu_start_default": self.flu_start.value,
                "flu_end_default": self.flu_w.value,
                "flu_start_tier_2": self.module_start.flu_t2_start,
                "flu_end_tier_2": self.module_w.flu_t2_w,
                "fi_start_default": self.fi_start.value,
                "fi_end_default": self.fi_w.value,
                "fi_start_tier_2": self.module_start.fi_t2_start,
                "fi_end_tier_2": self.module_w.fi_t2_w,
                "delay": self.activity.delay,
                "biomass_start_default": self.biomass_ef_start.value,
                "biomass_end_default": self.biomass_ef_w.value,
                "calculate_biomass": self.calculate_biomass_start_w,
                "biomass_start_tier_2": self.module_start.biomass_t2_start,
                "biomass_end_tier_2": self.module_w.biomass_t2_w,
            }

            log.debug(f"Inputs start w: {self.inputs_start_w}")

            self.math_start_w = MathNotCultivatedLand(**self.inputs_start_w)
            self.math_start_w.calculate_emissions()

            self.inputs_start_wo = {
                "hectares_start": self.area,
                "hectares_end": 0,
                "implementation_time": self.activity.implementation_years,
                "capitalization_time": self.activity.capitalization_years,
                "rate_type": self.change_rate.name,
                "nitrous_constant": self.project.gwp.n2o,
                "ef_nitrous_som": self.som.value,
                "soc_start_default": self.soc_start.value,
                "soc_end_default": self.soc_wo.value,
                "soc_start_tier_2": self.soc_t2_start,
                "soc_end_tier_2": self.soc_t2_wo,
                "calculate_soc_som": self.calculate_soc_som_start_wo,
                "fmg_start_default": self.fmg_start.value,
                "fmg_end_default": self.fmg_wo.value,
                "fmg_start_tier_2": self.module_start.fmg_t2_start,
                "fmg_end_tier_2": self.module_wo.fmg_t2_wo,
                "flu_start_default": self.flu_start.value,
                "flu_end_default": self.flu_wo.value,
                "flu_start_tier_2": self.module_start.flu_t2_start,
                "flu_end_tier_2": self.module_wo.flu_t2_wo,
                "fi_start_default": self.fi_start.value,
                "fi_end_default": self.fi_wo.value,
                "fi_start_tier_2": self.module_start.fi_t2_start,
                "fi_end_tier_2": self.module_wo.fi_t2_wo,
                "delay": self.activity.delay,
                "biomass_start_default": self.biomass_ef_start.value,
                "biomass_end_default": self.biomass_ef_wo.value,
                "calculate_biomass": self.calculate_biomass_start_wo,
                "biomass_start_tier_2": self.module_start.biomass_t2_start,
                "biomass_end_tier_2": self.module_wo.biomass_t2_wo,
            }

            log.debug(f"Inputs start wo: {self.inputs_start_wo}")

            self.math_start_wo = MathNotCultivatedLand(**self.inputs_start_wo)
            self.math_start_wo.calculate_emissions()

        if self.module.is_with():
            self.inputs_w = {
                "hectares_start": 0,
                "hectares_end": self.area,
                "implementation_time": self.activity.implementation_years,
                "capitalization_time": self.activity.capitalization_years,
                "rate_type": self.change_rate.name,
                "nitrous_constant": self.project.gwp.n2o,
                "ef_nitrous_som": self.som.value,
                "soc_start_default": self.soc_start.value,
                "soc_end_default": self.soc_w.value,
                "soc_start_tier_2": self.soc_t2_start,
                "soc_end_tier_2": self.soc_t2_w,
                "calculate_soc_som": self.calculate_soc_som_w,
                "fmg_start_default": self.fmg_start.value,
                "fmg_end_default": self.fmg_w.value,
                "fmg_start_tier_2": self.module_start.fmg_t2_start,
                "fmg_end_tier_2": self.module_w.fmg_t2_w,
                "flu_start_default": self.flu_start.value,
                "flu_end_default": self.flu_w.value,
                "flu_start_tier_2": self.module_start.flu_t2_start,
                "flu_end_tier_2": self.module_w.flu_t2_w,
                "fi_start_default": self.fi_start.value,
                "fi_end_default": self.fi_w.value,
                "fi_start_tier_2": self.module_start.fi_t2_start,
                "fi_end_tier_2": self.module_w.fi_t2_w,
                "delay": self.activity.delay,
                "calculate_biomass": self.calculate_biomass_w,
                "biomass_start_default": self.biomass_ef_start.value,
                "biomass_end_default": self.biomass_ef_w.value,
                "biomass_start_tier_2": self.module_start.biomass_t2_start,
                "biomass_end_tier_2": self.module_w.biomass_t2_w,
            }

            log.debug(f"Inputs w: {self.inputs_w}")

            self.math_w = MathNotCultivatedLand(**self.inputs_w)
            self.math_w.calculate_emissions()

        if self.module.is_without():
            self.inputs_wo = {
                "hectares_start": 0,
                "hectares_end": self.area,
                "implementation_time": self.activity.implementation_years,
                "capitalization_time": self.activity.capitalization_years,
                "rate_type": self.change_rate.name,
                "nitrous_constant": self.project.gwp.n2o,
                "ef_nitrous_som": self.som.value,
                "soc_start_default": self.soc_start.value,
                "soc_end_default": self.soc_wo.value,
                "soc_start_tier_2": self.soc_t2_start,
                "soc_end_tier_2": self.soc_t2_wo,
                "calculate_soc_som": self.calculate_soc_som_wo,
                "fmg_start_default": self.fmg_start.value,
                "fmg_end_default": self.fmg_wo.value,
                "fmg_start_tier_2": self.module_start.fmg_t2_start,
                "fmg_end_tier_2": self.module_wo.fmg_t2_wo,
                "flu_start_default": self.flu_start.value,
                "flu_end_default": self.flu_wo.value,
                "flu_start_tier_2": self.module_start.flu_t2_start,
                "flu_end_tier_2": self.module_wo.flu_t2_wo,
                "fi_start_default": self.fi_start.value,
                "fi_end_default": self.fi_wo.value,
                "fi_start_tier_2": self.module_start.fi_t2_start,
                "fi_end_tier_2": self.module_wo.fi_t2_wo,
                "delay": self.activity.delay,
                "calculate_biomass": self.calculate_biomass_wo,
                "biomass_start_default": self.biomass_ef_start.value,
                "biomass_end_default": self.biomass_ef_wo.value,
                "biomass_start_tier_2": self.module_start.biomass_t2_start,
                "biomass_end_tier_2": self.module_wo.biomass_t2_wo,
            }

            log.debug(f"Inputs wo: {self.inputs_wo}")

            self.math_wo = MathNotCultivatedLand(**self.inputs_wo)
            self.math_wo.calculate_emissions()

        self.results_start_w = self.math_start_w.result if self.math_start_w else MathResult(self.activity.implementation_years, self.activity.capitalization_years, self.activity.delay)
        self.results_start_wo = self.math_start_wo.result if self.math_start_wo else MathResult(self.activity.implementation_years, self.activity.capitalization_years, self.activity.delay)
        self.results_w = self.math_w.result if self.math_w else MathResult(self.activity.implementation_years, self.activity.capitalization_years, self.activity.delay)
        self.results_wo = self.math_wo.result if self.math_wo else MathResult(self.activity.implementation_years, self.activity.capitalization_years, self.activity.delay)

        results_tuple = (self.results_w + self.results_start_w, self.results_wo + self.results_start_wo)

        return results_tuple


class SetAsideCalculator(LandModuleCalculator):
    """
    Calculator for annual cropping modules.
    """

    def __init__(self, input) -> None:
        super().__init__(input)
        self.module: SetAside

    def get_defaults(self, calculate=False) -> dict:
        super().get_defaults(calculate)

    def calculate(self) -> Result:
        self.get_defaults()

        if self.module.is_start():
            self.inputs_start_w = {
                "hectares_start": self.area,
                "hectares_end": 0,
                "implementation_time": self.activity.implementation_years,
                "capitalization_time": self.activity.capitalization_years,
                "rate_type": self.change_rate.name,
                "nitrous_constant": self.project.gwp.n2o,
                "ef_nitrous_som": self.som.value,
                "soc_start_default": self.soc_start.value,
                "soc_end_default": self.soc_w.value,
                "soc_start_tier_2": self.soc_t2_start,
                "soc_end_tier_2": self.soc_t2_w,
                "calculate_soc_som": self.calculate_soc_som_start_w,
                "fmg_start_default": self.fmg_start.value,
                "fmg_end_default": self.fmg_w.value,
                "fmg_start_tier_2": self.module_start.fmg_t2_start,
                "fmg_end_tier_2": self.module_w.fmg_t2_w,
                "flu_start_default": self.flu_start.value,
                "flu_end_default": self.flu_w.value,
                "flu_start_tier_2": self.module_start.flu_t2_start,
                "flu_end_tier_2": self.module_w.flu_t2_w,
                "fi_start_default": self.fi_start.value,
                "fi_end_default": self.fi_w.value,
                "fi_start_tier_2": self.module_start.fi_t2_start,
                "fi_end_tier_2": self.module_w.fi_t2_w,
                "delay": self.activity.delay,
                "biomass_start_default": self.biomass_ef_start.value,
                "biomass_end_default": self.biomass_ef_w.value,
                "calculate_biomass": self.calculate_biomass_start_w,
                "biomass_start_tier_2": self.module_start.biomass_t2_start,
                "biomass_end_tier_2": self.module_w.biomass_t2_w,
            }

            self.math_start_w = MathNotCultivatedLand(**self.inputs_start_w)
            self.math_start_w.calculate_emissions()

            self.inputs_start_wo = {
                "hectares_start": self.area,
                "hectares_end": 0,
                "implementation_time": self.activity.implementation_years,
                "capitalization_time": self.activity.capitalization_years,
                "rate_type": self.change_rate.name,
                "nitrous_constant": self.project.gwp.n2o,
                "ef_nitrous_som": self.som.value,
                "soc_start_default": self.soc_start.value,
                "soc_end_default": self.soc_wo.value,
                "soc_start_tier_2": self.soc_t2_start,
                "soc_end_tier_2": self.soc_t2_wo,
                "calculate_soc_som": self.calculate_soc_som_start_wo,
                "fmg_start_default": self.fmg_start.value,
                "fmg_end_default": self.fmg_wo.value,
                "fmg_start_tier_2": self.module_start.fmg_t2_start,
                "fmg_end_tier_2": self.module_wo.fmg_t2_wo,
                "flu_start_default": self.flu_start.value,
                "flu_end_default": self.flu_wo.value,
                "flu_start_tier_2": self.module_start.flu_t2_start,
                "flu_end_tier_2": self.module_wo.flu_t2_wo,
                "fi_start_default": self.fi_start.value,
                "fi_end_default": self.fi_wo.value,
                "fi_start_tier_2": self.module_start.fi_t2_start,
                "fi_end_tier_2": self.module_wo.fi_t2_wo,
                "delay": self.activity.delay,
                "biomass_start_default": self.biomass_ef_start.value,
                "biomass_end_default": self.biomass_ef_wo.value,
                "calculate_biomass": self.calculate_biomass_start_wo,
                "biomass_start_tier_2": self.module_start.biomass_t2_start,
                "biomass_end_tier_2": self.module_wo.biomass_t2_wo,
            }

            self.math_start_wo = MathNotCultivatedLand(**self.inputs_start_wo)
            self.math_start_wo.calculate_emissions()

        if self.module.is_with():
            self.inputs_w = {
                "hectares_start": 0,
                "hectares_end": self.area,
                "implementation_time": self.activity.implementation_years,
                "capitalization_time": self.activity.capitalization_years,
                "rate_type": self.change_rate.name,
                "nitrous_constant": self.project.gwp.n2o,
                "ef_nitrous_som": self.som.value,
                "soc_start_default": self.soc_start.value,
                "soc_end_default": self.soc_w.value,
                "soc_start_tier_2": self.soc_t2_start,
                "soc_end_tier_2": self.soc_t2_w,
                "calculate_soc_som": self.calculate_soc_som_w,
                "fmg_start_default": self.fmg_start.value,
                "fmg_end_default": self.fmg_w.value,
                "fmg_start_tier_2": self.module_start.fmg_t2_start,
                "fmg_end_tier_2": self.module_w.fmg_t2_w,
                "flu_start_default": self.flu_start.value,
                "flu_end_default": self.flu_w.value,
                "flu_start_tier_2": self.module_start.flu_t2_start,
                "flu_end_tier_2": self.module_w.flu_t2_w,
                "fi_start_default": self.fi_start.value,
                "fi_end_default": self.fi_w.value,
                "fi_start_tier_2": self.module_start.fi_t2_start,
                "fi_end_tier_2": self.module_w.fi_t2_w,
                "delay": self.activity.delay,
                "calculate_biomass": self.calculate_biomass_w,
                "biomass_start_default": self.biomass_ef_start.value,
                "biomass_end_default": self.biomass_ef_w.value,
                "biomass_start_tier_2": self.module_start.biomass_t2_start,
                "biomass_end_tier_2": self.module_w.biomass_t2_w,
            }

            self.math_w = MathNotCultivatedLand(**self.inputs_w)
            self.math_w.calculate_emissions()

        if self.module.is_without():
            self.inputs_wo = {
                "hectares_start": 0,
                "hectares_end": self.area,
                "implementation_time": self.activity.implementation_years,
                "capitalization_time": self.activity.capitalization_years,
                "rate_type": self.change_rate.name,
                "nitrous_constant": self.project.gwp.n2o,
                "ef_nitrous_som": self.som.value,
                "soc_start_default": self.soc_start.value,
                "soc_end_default": self.soc_wo.value,
                "soc_start_tier_2": self.soc_t2_start,
                "soc_end_tier_2": self.soc_t2_wo,
                "calculate_soc_som": self.calculate_soc_som_wo,
                "fmg_start_default": self.fmg_start.value,
                "fmg_end_default": self.fmg_wo.value,
                "fmg_start_tier_2": self.module_start.fmg_t2_start,
                "fmg_end_tier_2": self.module_wo.fmg_t2_wo,
                "flu_start_default": self.flu_start.value,
                "flu_end_default": self.flu_wo.value,
                "flu_start_tier_2": self.module_start.flu_t2_start,
                "flu_end_tier_2": self.module_wo.flu_t2_wo,
                "fi_start_default": self.fi_start.value,
                "fi_end_default": self.fi_wo.value,
                "fi_start_tier_2": self.module_start.fi_t2_start,
                "fi_end_tier_2": self.module_wo.fi_t2_wo,
                "delay": self.activity.delay,
                "calculate_biomass": self.calculate_biomass_wo,
                "biomass_start_default": self.biomass_ef_start.value,
                "biomass_end_default": self.biomass_ef_wo.value,
                "biomass_start_tier_2": self.module_start.biomass_t2_start,
                "biomass_end_tier_2": self.module_wo.biomass_t2_wo,
            }

            self.math_wo = MathNotCultivatedLand(**self.inputs_wo)
            self.math_wo.calculate_emissions()

        self.results_start_w = self.math_start_w.result if self.math_start_w else MathResult(self.activity.implementation_years, self.activity.capitalization_years, self.activity.delay)
        self.results_start_wo = self.math_start_wo.result if self.math_start_wo else MathResult(self.activity.implementation_years, self.activity.capitalization_years, self.activity.delay)
        self.results_w = self.math_w.result if self.math_w else MathResult(self.activity.implementation_years, self.activity.capitalization_years, self.activity.delay)
        self.results_wo = self.math_wo.result if self.math_wo else MathResult(self.activity.implementation_years, self.activity.capitalization_years, self.activity.delay)

        results_tuple = (self.results_w + self.results_start_w, self.results_wo + self.results_start_wo)

        return results_tuple


class BaseValueChainCalculator(BaseCalculator):
    def __init__(self, input) -> None:
        super().__init__(input)

        self.module: ValueChainSubmodule

        self.energy_calculator_w: EnergyEntryCalculator = None
        self.energy_calculator_wo: EnergyEntryCalculator = None

        if self.module.is_ready():
            if self.module.is_with():
                self.energy_calculator_w = EnergyEntryCalculator(self.module)
            if self.module.is_without():
                self.energy_calculator_wo = EnergyEntryCalculator(self.module)

        self.energy_math_start_w = None
        self.energy_math_start_wo = None
        self.energy_math_w = None
        self.energy_math_wo = None

        self.energy_inputs_start_w = None
        self.energy_inputs_start_wo = None
        self.energy_inputs_w = None
        self.energy_inputs_wo = None

        self.energy_results_start_w = None
        self.energy_results_start_wo = None
        self.energy_results_w = None
        self.energy_results_wo = None

    def get_defaults(self, calculate=False):
        at_least_one = any([self.module.fuel_type_start, self.module.fuel_type_w, self.module.fuel_type_wo])
        _all = all([self.module.fuel_type_start, self.module.fuel_type_w, self.module.fuel_type_wo])

        if at_least_one and not _all:
            log.error("Please select fuel type for all scenarios.")
            raise ValueError("Please select fuel type for all scenarios.")

        if _all:
            if self.module.is_with():
                self.energy_calculator_w.get_defaults()

            if self.module.is_without():
                self.energy_calculator_wo.get_defaults()

        return super().get_defaults(calculate)


class StorageCalculator(BaseCalculator):
    def __init__(self, input) -> None:
        super().__init__(input)
        self.module: Storage

    def get_defaults(self, calculate=False) -> dict:
        return super().get_defaults(calculate)

    def calculate(self) -> list[MathResult]:
        self.results_w = MathResult(self.activity.implementation_years, self.activity.capitalization_years, self.activity.delay)
        self.results_wo = MathResult(self.activity.implementation_years, self.activity.capitalization_years, self.activity.delay)

        self._reset_entry_calculators()

        for entry in self.module.submodules:
            r_w, r_wo = self._track_entry_calculator(StorageEntryCalculator, entry).calculate()

            self.results_w += r_w
            self.results_wo += r_wo

        return (self.results_w, self.results_wo)


class StorageEntryCalculator(BaseValueChainCalculator):
    def __init__(self, input) -> None:
        super().__init__(input)

        self.module: StorageEntry

        self.refrigerant_ef_start = ipcc.ValueChainRefrigerantEmissionFactor()
        self.refrigerant_ef_w = ipcc.ValueChainRefrigerantEmissionFactor()
        self.refrigerant_ef_wo = ipcc.ValueChainRefrigerantEmissionFactor()

    def get_defaults(self, calculate=False) -> dict:
        if self.module.is_start():
            if self.module.is_refrigerant_used:
                try:
                    self.refrigerant_ef_start = ipcc.ValueChainRefrigerantEmissionFactor.objects.get(refrigerant_type=self.module.refrigerant_type_start, gwp=self.project.gwp)
                except ipcc.ValueChainRefrigerantEmissionFactor.DoesNotExist:
                    if self.module.emission_factor_t2_start is None:
                        log.error(f"Refrigerant emission factor for {self.module.refrigerant_type_start} not found. Plase select tier2 value for start scenario.")
                        raise ValueError(f"Refrigerant emission factor for {self.module.refrigerant_type_start} not found. Plase select tier2 value for start scenario.")
                    self.refrigerant_ef_start.value = self.module.emission_factor_t2_start
            else:
                self.refrigerant_ef_start.value = 0

        if self.module.is_with():
            if self.module.is_refrigerant_used:
                try:
                    self.refrigerant_ef_w = ipcc.ValueChainRefrigerantEmissionFactor.objects.get(refrigerant_type=self.module.refrigerant_type_w, gwp=self.project.gwp)
                except ipcc.ValueChainRefrigerantEmissionFactor.DoesNotExist:
                    if self.module.emission_factor_t2_w is None:
                        log.error(f"Refrigerant emission factor for {self.module.refrigerant_type_w} not found. Plase select tier2 value for with scenario.")
                        raise ValueError(f"Refrigerant emission factor for {self.module.refrigerant_type_w} not found. Plase select tier2 value for with scenario.")
                    self.refrigerant_ef_w.value = self.module.emission_factor_t2_w
            else:
                self.refrigerant_ef_w.value = 0

        if self.module.is_without():
            if self.module.is_refrigerant_used:
                try:
                    self.refrigerant_ef_wo = ipcc.ValueChainRefrigerantEmissionFactor.objects.get(refrigerant_type=self.module.refrigerant_type_wo, gwp=self.project.gwp)
                except ipcc.ValueChainRefrigerantEmissionFactor.DoesNotExist:
                    if self.module.emission_factor_t2_wo is None:
                        log.error(f"Refrigerant emission factor for {self.module.refrigerant_type_wo} not found. Plase select tier2 value for without scenario.")
                        raise ValueError(f"Refrigerant emission factor for {self.module.refrigerant_type_wo} not found. Plase select tier2 value for without scenario.")
                    self.refrigerant_ef_wo.value = self.module.emission_factor_t2_wo
            else:
                self.refrigerant_ef_wo.value = 0

        return super().get_defaults()

    def calculate(self) -> Result:
        self.get_defaults()

        shared_inputs = {
            "implementation_time": self.activity.implementation_years,
            "capitalization_time": self.activity.capitalization_years,
            "rate_type": self.change_rate.name,
            "delay": self.activity.delay,
        }

        if self.module.is_with():
            if self.module.is_refrigerant_used:
                self.inputs_w = {
                    **shared_inputs,
                    "activity_type": MathActivityTypes.STORAGE,
                    "emission_factor_start_default": self.refrigerant_ef_start.value,
                    "emission_factor_end_default": self.refrigerant_ef_w.value,
                    "emission_factor_start_tier_2": self.module.emission_factor_t2_start,
                    "emission_factor_end_tier_2": self.module.emission_factor_t2_w,
                    "input_quantity_start": self.module.total_refrigerant_leakage_start,
                    "input_quantity_end": self.module.total_refrigerant_leakage_w,
                }

                self.math_w = MathValueChain(**self.inputs_w)
                self.math_w.calculate_emissions()

            self.energy_calculator_w.calculate()
            self.electricity_math_w = self.energy_calculator_w.math_w

        if self.module.is_without():
            if self.module.is_refrigerant_used:
                self.inputs_wo = {
                    **shared_inputs,
                    "activity_type": MathActivityTypes.STORAGE,
                    "emission_factor_start_default": self.refrigerant_ef_start.value,
                    "emission_factor_end_default": self.refrigerant_ef_wo.value,
                    "emission_factor_start_tier_2": self.module.emission_factor_t2_start,
                    "emission_factor_end_tier_2": self.module.emission_factor_t2_wo,
                    "input_quantity_start": self.module.total_refrigerant_leakage_start,
                    "input_quantity_end": self.module.total_refrigerant_leakage_wo,
                }

                self.math_wo = MathValueChain(**self.inputs_wo)
                self.math_wo.calculate_emissions()

            self.energy_calculator_wo.calculate()
            self.electricity_math_wo = self.energy_calculator_wo.math_wo

        self.results_start_w = self.math_start_w.result if self.math_start_w else MathResult(self.activity.implementation_years, self.activity.capitalization_years, self.activity.delay)
        self.results_start_wo = self.math_start_wo.result if self.math_start_wo else MathResult(self.activity.implementation_years, self.activity.capitalization_years, self.activity.delay)
        self.results_w = self.math_w.result if self.math_w else MathResult(self.activity.implementation_years, self.activity.capitalization_years, self.activity.delay)
        self.results_wo = self.math_wo.result if self.math_wo else MathResult(self.activity.implementation_years, self.activity.capitalization_years, self.activity.delay)

        self.results_start_w += self.energy_math_start_w.result if self.energy_math_start_w else MathResult(self.activity.implementation_years, self.activity.capitalization_years, self.activity.delay)
        self.results_start_wo += self.energy_math_start_wo.result if self.energy_math_start_wo else MathResult(self.activity.implementation_years, self.activity.capitalization_years, self.activity.delay)
        self.results_w += self.electricity_math_w.result if self.electricity_math_w else MathResult(self.activity.implementation_years, self.activity.capitalization_years, self.activity.delay)
        self.results_wo += self.electricity_math_wo.result if self.electricity_math_wo else MathResult(self.activity.implementation_years, self.activity.capitalization_years, self.activity.delay)

        results_tuple = (self.results_w + self.results_start_w, self.results_wo + self.results_start_wo)

        return results_tuple


class ProcessingCalculator(BaseCalculator):
    def __init__(self, input) -> None:
        super().__init__(input)
        self.module: Processing

    def get_defaults(self, calculate=False) -> dict:
        return super().get_defaults(calculate)

    def calculate(self) -> list[MathResult]:
        self.results_w = MathResult(self.activity.implementation_years, self.activity.capitalization_years, self.activity.delay)
        self.results_wo = MathResult(self.activity.implementation_years, self.activity.capitalization_years, self.activity.delay)

        self._reset_entry_calculators()

        for entry in self.module.submodules:
            r_w, r_wo = self._track_entry_calculator(ProcessingEntryCalculator, entry).calculate()

            self.results_w += r_w
            self.results_wo += r_wo

        return (self.results_w, self.results_wo)


class ProcessingEntryCalculator(BaseValueChainCalculator):
    # TODO: This is basically only the Energy module. The model needs to extend energy if we want to maintain consistency.

    def __init__(self, input) -> None:
        super().__init__(input)

        self.module: ProcessingEntry

    def get_defaults(self, calculate=False) -> dict:
        return super().get_defaults(calculate)

    def calculate(self) -> Result:
        self.get_defaults()

        if self.module.is_with():
            self.energy_calculator_w.calculate()
            self.math_w = self.energy_calculator_w.math_w

        if self.module.is_without():
            self.energy_calculator_wo.calculate()
            self.math_wo = self.energy_calculator_wo.math_wo

        self.results_start_w = self.math_start_w.result if self.math_start_w else MathResult(self.activity.implementation_years, self.activity.capitalization_years, self.activity.delay)
        self.results_start_wo = self.math_start_wo.result if self.math_start_wo else MathResult(self.activity.implementation_years, self.activity.capitalization_years, self.activity.delay)
        self.results_w = self.math_w.result if self.math_w else MathResult(self.activity.implementation_years, self.activity.capitalization_years, self.activity.delay)
        self.results_wo = self.math_wo.result if self.math_wo else MathResult(self.activity.implementation_years, self.activity.capitalization_years, self.activity.delay)

        results_tuple = (self.results_w + self.results_start_w, self.results_wo + self.results_start_wo)

        return results_tuple


class PackagingCalculator(BaseCalculator):
    def __init__(self, input) -> None:
        super().__init__(input)
        self.module: Packaging

    def get_defaults(self, calculate=False) -> dict:
        return super().get_defaults(calculate)

    def calculate(self) -> list[MathResult]:
        self.results_w = MathResult(self.activity.implementation_years, self.activity.capitalization_years, self.activity.delay)
        self.results_wo = MathResult(self.activity.implementation_years, self.activity.capitalization_years, self.activity.delay)

        self._reset_entry_calculators()

        for entry in self.module.submodules:
            r_w, r_wo = self._track_entry_calculator(PackagingEntryCalculator, entry).calculate()

            self.results_w += r_w
            self.results_wo += r_wo

        return (self.results_w, self.results_wo)


class PackagingEntryCalculator(BaseValueChainCalculator):
    def __init__(self, input) -> None:
        super().__init__(input)

        self.module: PackagingEntry

        self.packaging_ef_start = ipcc.ValueChainPackagingEmissionFactor()
        self.packaging_ef_w = ipcc.ValueChainPackagingEmissionFactor()
        self.packaging_ef_wo = ipcc.ValueChainPackagingEmissionFactor()

    def get_defaults(self, calculate=False) -> dict:
        if self.module.is_start():
            try:
                self.packaging_ef_start = ipcc.ValueChainPackagingEmissionFactor.objects.get(packaging_material_type=self.module.packaging_material_type_start)
            except ipcc.ValueChainPackagingEmissionFactor.DoesNotExist:
                if self.module.emission_factor_t2_start is None:
                    log.error(f"Packaging emission factor for {self.module.packaging_material_type_start} not found. Plase select tier2 value for start scenario.")
                    raise ValueError(f"Packaging emission factor for {self.module.packaging_material_type_start} not found. Plase select tier2 value for start scenario.")
                self.packaging_ef_start.value = self.module.emission_factor_t2_start

        if self.module.is_with():
            try:
                self.packaging_ef_w = ipcc.ValueChainPackagingEmissionFactor.objects.get(packaging_material_type=self.module.packaging_material_type_w)
            except ipcc.ValueChainPackagingEmissionFactor.DoesNotExist:
                if self.module.emission_factor_t2_w is None:
                    log.error(f"Packaging emission factor for {self.module.packaging_material_type_w} not found. Plase select tier2 value for with scenario.")
                    raise ValueError(f"Packaging emission factor for {self.module.packaging_material_type_w} not found. Plase select tier2 value for with scenario.")
                self.packaging_ef_w.value = self.module.emission_factor_t2_w

        if self.module.is_without():
            try:
                self.packaging_ef_wo = ipcc.ValueChainPackagingEmissionFactor.objects.get(packaging_material_type=self.module.packaging_material_type_wo)
            except ipcc.ValueChainPackagingEmissionFactor.DoesNotExist:
                if self.module.emission_factor_t2_wo is None:
                    log.error(f"Packaging emission factor for {self.module.packaging_material_type_wo} not found. Plase select tier2 value for without scenario.")
                    raise ValueError(f"Packaging emission factor for {self.module.packaging_material_type_wo} not found. Plase select tier2 value for without scenario.")
                self.packaging_ef_wo.value = self.module.emission_factor_t2_wo

        return super().get_defaults(calculate)

    def calculate(self) -> Result:
        self.get_defaults()

        shared_inputs = {
            "implementation_time": self.activity.implementation_years,
            "capitalization_time": self.activity.capitalization_years,
            "rate_type": self.change_rate.name,
            "delay": self.activity.delay,
        }

        if self.module.is_with():
            self.inputs_w = {
                **shared_inputs,
                "activity_type": MathActivityTypes.PACKAGING,
                "emission_factor_start_default": self.packaging_ef_start.value,
                "emission_factor_end_default": self.packaging_ef_w.value,
                "emission_factor_start_tier_2": self.module.emission_factor_t2_start,
                "emission_factor_end_tier_2": self.module.emission_factor_t2_w,
                "input_quantity_start": self.module.kg_of_packaging_material_start,
                "input_quantity_end": self.module.kg_of_packaging_material_w,
            }

            self.math_w = MathValueChain(**self.inputs_w)
            self.math_w.calculate_emissions()

            if self.module.is_electric:
                self.energy_calculator_w.calculate()
                self.energy_math_w = self.energy_calculator_w.math_w

        if self.module.is_without():
            self.inputs_wo = {
                **shared_inputs,
                "activity_type": MathActivityTypes.PACKAGING,
                "emission_factor_start_default": self.packaging_ef_start.value,
                "emission_factor_end_default": self.packaging_ef_wo.value,
                "emission_factor_start_tier_2": self.module.emission_factor_t2_start,
                "emission_factor_end_tier_2": self.module.emission_factor_t2_wo,
                "input_quantity_start": self.module.kg_of_packaging_material_start,
                "input_quantity_end": self.module.kg_of_packaging_material_wo,
            }

            self.math_wo = MathValueChain(**self.inputs_wo)
            self.math_wo.calculate_emissions()

            if self.module.is_electric:
                self.energy_calculator_wo.calculate()
                self.energy_math_wo = self.energy_calculator_wo.math_wo

        self.results_start_w = self.math_start_w.result if self.math_start_w else MathResult(self.activity.implementation_years, self.activity.capitalization_years, self.activity.delay)
        self.results_start_wo = self.math_start_wo.result if self.math_start_wo else MathResult(self.activity.implementation_years, self.activity.capitalization_years, self.activity.delay)
        self.results_w = self.math_w.result if self.math_w else MathResult(self.activity.implementation_years, self.activity.capitalization_years, self.activity.delay)
        self.results_wo = self.math_wo.result if self.math_wo else MathResult(self.activity.implementation_years, self.activity.capitalization_years, self.activity.delay)

        self.results_start_w += self.energy_math_start_w.result if self.energy_math_start_w else MathResult(self.activity.implementation_years, self.activity.capitalization_years, self.activity.delay)
        self.results_start_wo += self.energy_math_start_wo.result if self.energy_math_start_wo else MathResult(self.activity.implementation_years, self.activity.capitalization_years, self.activity.delay)
        self.results_w += self.energy_math_w.result if self.energy_math_w else MathResult(self.activity.implementation_years, self.activity.capitalization_years, self.activity.delay)
        self.results_wo += self.energy_math_wo.result if self.energy_math_wo else MathResult(self.activity.implementation_years, self.activity.capitalization_years, self.activity.delay)

        results_tuple = (self.results_w + self.results_start_w, self.results_wo + self.results_start_wo)

        return results_tuple


class TransportCalculator(BaseCalculator):
    def __init__(self, input) -> None:
        super().__init__(input)
        self.module: Transport

    def get_defaults(self, calculate=False) -> dict:
        return super().get_defaults(calculate)

    def calculate(self) -> list[MathResult]:
        self.results_w = MathResult(self.activity.implementation_years, self.activity.capitalization_years, self.activity.delay)
        self.results_wo = MathResult(self.activity.implementation_years, self.activity.capitalization_years, self.activity.delay)

        self._reset_entry_calculators()

        for entry in self.module.submodules:
            r_w, r_wo = self._track_entry_calculator(TransportEntryCalculator, entry).calculate()

            self.results_w += r_w
            self.results_wo += r_wo

        return (self.results_w, self.results_wo)


class TransportEntryCalculator(BaseValueChainCalculator):
    def __init__(self, input) -> None:
        super().__init__(input)
        self.module: TransportEntry

    def get_defaults(self, calculate=False) -> dict:
        super().get_defaults(calculate)

    def calculate(self) -> Result:
        self.get_defaults()

        if self.module.is_with():
            self.energy_calculator_w.calculate()
            self.energy_math_w = self.energy_calculator_w.math_w

        if self.module.is_without():
            self.energy_calculator_wo.calculate()
            self.energy_math_wo = self.energy_calculator_wo.math_wo

        self.results_start_w = self.energy_math_start_w.result if self.energy_math_start_w else MathResult(self.activity.implementation_years, self.activity.capitalization_years, self.activity.delay)
        self.results_start_wo = self.energy_math_start_wo.result if self.energy_math_start_wo else MathResult(self.activity.implementation_years, self.activity.capitalization_years, self.activity.delay)
        self.results_w = self.energy_math_w.result if self.energy_math_w else MathResult(self.activity.implementation_years, self.activity.capitalization_years, self.activity.delay)
        self.results_wo = self.energy_math_wo.result if self.energy_math_wo else MathResult(self.activity.implementation_years, self.activity.capitalization_years, self.activity.delay)

        results_tuple = (self.results_w + self.results_start_w, self.results_wo + self.results_start_wo)

        return results_tuple


# Kept in api/services to keep this file from growing; imported here so CalculatorFactory finds it by name.
from api.services.solid_waste import SolidWasteCalculator  # noqa: E402,F401


# Kept in its own module to keep this file from growing; imported here so CalculatorFactory finds it by name.
from api.hwp_calculator import HarvestedWoodProductsCalculator  # noqa: E402,F401
