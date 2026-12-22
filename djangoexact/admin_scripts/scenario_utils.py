import math
import statistics as stats_module
from collections import defaultdict

from django.db.models import Avg, Count, Max, Min, Q, Sum

from admin_scripts.luc_permutations import display_value

# Every ChangeRecord total was computed under these settings, pinned in
# api.tests.factories.ProjectFactory (a test checks they still match).
# The calculator counts the period as last year - start year: the team fixed
# it at 1 year implementation + 19 years capitalization = 20 years.
ACCOUNTING_START = 2024
ACCOUNTING_END = 2044
IMPLEMENTATION_YEARS = 1
ACCOUNTING_YEARS = ACCOUNTING_END - ACCOUNTING_START
ASSUMPTIONS = (
    f"tCO2e per unit (1 ha, or 1 head for livestock) over {ACCOUNTING_YEARS} years "
    f"({ACCOUNTING_START}-{ACCOUNTING_END}; implementation {IMPLEMENTATION_YEARS} yr, "
    f"capitalization {ACCOUNTING_YEARS - IMPLEMENTATION_YEARS} yr), GWP AR6, "
    "compared with no change. Negative values are emission reductions."
)

# How many inputs to list as drivers of a change's spread.
_DRIVERS_SHOWN = 5
# An input with more distinct values than this is continuous or random, not a
# setting someone picks, and grouping by it says nothing.
_DRIVER_MAX_LEVELS = 25


def _coerce_unit(value):
    """Convert a POSTed unit (hectares, heads, ...) to a float multiplier.

    Blank means 1 unit. Anything else must be a finite number >= 0: a typo such
    as "-100" or "1,5" used to fall back to 1.0 silently and skew the scenario.
    """
    if value is None or str(value).strip() == "":
        return 1.0
    try:
        f = float(value)
    except (TypeError, ValueError, OverflowError):
        f = math.nan
    if not math.isfinite(f) or f < 0:
        raise ValueError(f"Invalid unit {value!r}: enter a number of 0 or more.")
    return f


def stats_for(qs):
    """Compute descriptive statistics for a ChangeRecord queryset's 'total' field."""
    agg = qs.aggregate(
        n=Count("id"),
        s=Sum("total"),
        mean=Avg("total"),
        minv=Min("total"),
        maxv=Max("total"),
    )
    n, s = agg["n"] or 0, agg["s"] or 0.0
    mean = agg["mean"] if n else None

    std = se = ci95 = ci99 = None
    q1 = median = q3 = None

    if n > 0:
        total_values = list(qs.values_list("total", flat=True))

        if n > 1:
            std = stats_module.stdev(total_values)
            se = std / (n**0.5)
            ci95 = 1.96 * se
            ci99 = 2.58 * se
            q1, median, q3 = stats_module.quantiles(total_values, n=4, method="inclusive")
        else:
            median = q1 = q3 = total_values[0]

    iqr = (q3 - q1) if (q1 is not None and q3 is not None) else None

    return {
        "count": n,
        "sum_total": s,
        "mean": mean,
        "median": median,
        "min": agg["minv"],
        "max": agg["maxv"],
        "std": std,
        "q1": q1,
        "q3": q3,
        "iqr": iqr,
        "ci_95": ci95,
        "ci_99": ci99,
    }


def _create_flexible_value_query(field_name, value):
    """Handle numeric values that may be stored as int or float strings."""
    try:
        float_val = float(value)
        if float_val.is_integer():
            return Q(**{field_name: str(int(float_val))}) | Q(**{field_name: str(float_val)})
        else:
            return Q(**{field_name: str(float_val)})
    except (ValueError, TypeError):
        return Q(**{field_name: str(value)})


def _build_single_change_q(change, global_filters):
    """Build a Q object matching ChangeRecords for one change in a scenario.

    Returns ``Q(pk__in=[])`` (a sentinel that matches nothing — a bare
    ``Q()`` would match *everything*) when the change has no module_type,
    so the helper is safe to call standalone. Callers that OR results
    together should still skip such changes to avoid noise.
    """
    module_type = change.get("module_type")
    if not module_type:
        return Q(pk__in=[])

    change_filters = {**global_filters, **change.get("filters", {})}
    csv_row_filters = change.get("csv_row_filters", {})

    change_q = (
        Q(module_type=module_type, field=change["start"]["field"])
        & _create_flexible_value_query("from_value", change["start"]["value"])
        & _create_flexible_value_query("to_value", change["end"]["value"])
    )

    for col in ("region", "climate", "moisture", "soil_type"):
        if change_filters.get(col):
            values = change_filters[col] if isinstance(change_filters[col], list) else [change_filters[col]]
            col_q = Q()
            for val in values:
                col_q |= Q(**{col: val})
            change_q &= col_q

    for filter_key, filter_value in change_filters.items():
        if filter_key in ("region", "climate", "moisture", "soil_type"):
            continue
        filter_values = filter_value if isinstance(filter_value, list) else [filter_value]
        filter_q = Q()
        for val in filter_values:
            filter_q |= Q(**{f"csv_row_data__{filter_key}": val}) | Q(**{f"custom_filters__{filter_key}": val})
        change_q &= filter_q

    for filter_key, filter_value in csv_row_filters.items():
        if filter_key in ("module_start_type", "module_w_type"):
            continue
        filter_values = filter_value if isinstance(filter_value, list) else [filter_value]
        csv_filter_q = Q()
        for val in filter_values:
            csv_filter_q |= Q(**{f"csv_row_data__{filter_key}": val})
        change_q &= csv_filter_q

    return change_q


def build_scenario_query(changes, global_filters):
    """
    Build a combined Q object for filtering ChangeRecords based on scenario changes.

    Args:
        changes: List of change dicts, each with keys:
            - module_type (str)
            - start: {field, value}
            - end: {field, value}
            - filters (optional dict): region, climate, moisture, soil_type, or custom
            - csv_row_filters (optional dict): filters on csv_row_data JSONField
        global_filters: Dict of filters applied to ALL changes (same keys as change filters)

    Returns:
        Q object suitable for ChangeRecord.objects.filter()
    """
    q_objects = Q()
    for change in changes:
        if not change.get("module_type"):
            continue
        q_objects |= _build_single_change_q(change, global_filters)
    return q_objects


# Keys of a distribution that scale linearly with the unit and add up across
# changes when the changes move together (see ``stats_for_scenario``).
_ADDITIVE_KEYS = ("mean", "median", "min", "max", "q1", "q3", "p5", "p95")


def _distribution(values):
    """Count, mean, std and the min/P5/Q1/median/Q3/P95/max of *values*.

    One quantile method throughout (``inclusive``, as ``stats_for`` uses);
    the previous code switched methods at n=4.
    """
    n = len(values)
    out = {"count": n, "std": None, **{k: None for k in _ADDITIVE_KEYS}}
    if n == 0:
        return out
    out["mean"] = stats_module.fmean(values)
    out["min"], out["max"] = min(values), max(values)
    if n == 1:
        out.update(p5=values[0], q1=values[0], median=values[0], q3=values[0], p95=values[0])
        return out
    out["std"] = stats_module.stdev(values)
    cuts = stats_module.quantiles(values, n=20, method="inclusive")  # 5%, 10%, ..., 95%
    out.update(p5=cuts[0], q1=cuts[4], median=cuts[9], q3=cuts[14], p95=cuts[18])
    return out


def _outliers(values, dist):
    """Counts below Q1 - 1.5*IQR and above Q3 + 1.5*IQR; 0 for n < 4."""
    if len(values) < 4:
        return 0, 0
    iqr = dist["q3"] - dist["q1"]
    lo, hi = dist["q1"] - 1.5 * iqr, dist["q3"] + 1.5 * iqr
    return sum(v < lo for v in values), sum(v > hi for v in values)


def _share_reducing(values):
    """Share of contexts where the change lowers emissions (total < 0)."""
    return sum(v < 0 for v in values) / len(values) if values else None


def _summary(values):
    """The figures the team reads: count, mean, median, P5-P95, share reducing."""
    dist = _distribution(values)
    return {
        "count": dist["count"],
        "mean": dist["mean"],
        "median": dist["median"],
        "p5": dist["p5"],
        "p95": dist["p95"],
        "share_reducing": _share_reducing(values),
    }


def _breakdown(rows, key):
    """``_summary`` per group of rows, sorted by group name."""
    groups = defaultdict(list)
    for row in rows:
        groups[key(row)].append(row["total"])
    return [{"group": group, **_summary(values)} for group, values in sorted(groups.items())]


def _drivers(rows, changed_field):
    """Inputs ranked by how far the change's mean moves across their values.

    Each row's ``csv_row_data`` holds the inputs of one context. For every
    input that varies (other than the changed field), group the totals by its
    value and take the gap between the highest and lowest group mean. ``_w``
    and ``_wo`` copies are skipped: other fields keep start == with-project.
    """
    by_input = defaultdict(lambda: defaultdict(list))
    for row in rows:
        for key, value in row["csv_row_data"].items():
            if key in ("module", "total", f"{changed_field}_start") or key.endswith(("_w", "_wo")):
                continue
            if isinstance(value, (dict, list)):
                continue
            by_input[key.removesuffix("_start")][str(display_value(value))].append(row["total"])

    drivers = []
    for name, by_value in by_input.items():
        if not 2 <= len(by_value) <= _DRIVER_MAX_LEVELS:
            continue
        means = sorted((stats_module.fmean(totals), value) for value, totals in by_value.items())
        (low_mean, low_value), (high_mean, high_value) = means[0], means[-1]
        drivers.append({
            "input": name,
            "spread": high_mean - low_mean,
            "lowest": low_value,
            "lowest_mean": low_mean,
            "highest": high_value,
            "highest_mean": high_mean,
        })
    drivers.sort(key=lambda d: d["spread"], reverse=True)
    return drivers[:_DRIVERS_SHOWN]


def _coverage(change):
    """What the latest completed job for this change covered, or None."""
    from admin_scripts.models import ComputationJob

    job = (
        ComputationJob.objects.filter(
            module_type=change["module_type"],
            attribute=change["start"]["field"],
            from_value=str(change["start"]["value"]),
            to_value=str(change["end"]["value"]),
            status=ComputationJob.Status.COMPLETED,
            filters={},  # a filtered job covers one slice, not the grid
        )
        .exclude(coverage={})
        .order_by("-completed_at")
        .first()
    )
    return job.coverage if job else None


def _per_year(value):
    return None if value is None else value / ACCOUNTING_YEARS


def stats_for_scenario(changes, global_filters):
    """Statistics of a scenario's total emissions change.

    Each change has a distribution of per-unit results (one ChangeRecord
    ``total`` per computed context) and a unit (hectares, heads, ...). The
    scenario total is the sum over changes of ``unit x result``, so the
    headline mean is ``sum(unit_i * mean_i)``. The other headline statistics
    (median, quartiles, P5/P95, min/max, std) are ``sum(unit_i * stat_i)``,
    which is exact when the changes move together (they share region, climate
    and soil) and otherwise the widest honest band.

    Pooling the records of different changes into one list, as before, gave a
    record-count-weighted average of different interventions, and its
    ``sum_total`` and 95% CI grew or shrank with how many rows had been
    computed rather than with the scenario.

    The headline is ``None`` when a change matches no records: a partial sum
    would silently understate the scenario. ``incomplete`` flags that case.

    Each ``per_change`` entry also carries what explains its range: the share
    of contexts where it reduces emissions, the figures by climate/moisture and
    by soil, the inputs that move it most (``drivers``) and how much of the
    permutation grid was computed (``coverage``). P5-P95 is the spread across
    contexts, not an uncertainty band: EX-ACT Tier 1 is deterministic.

    Raises ``ValueError`` for an invalid unit, or for two changes in the same
    module: each change is a separate hectare under its own module, and
    ChangeRecord has no permutations of two fields changing together.
    """
    from minitool.models import ChangeRecord

    modules = [c["module_type"] for c in changes if c.get("module_type")]
    repeated = sorted({m for m in modules if modules.count(m) > 1})
    if repeated:
        raise ValueError(f"Only one change per module is supported; repeated: {', '.join(repeated)}.")

    per_change = []
    count = outliers_low = outliers_high = 0
    any_spread = False
    for change in changes:
        if not change.get("module_type"):
            continue
        unit = _coerce_unit(change.get("unit"))
        rows = list(
            ChangeRecord.objects.filter(_build_single_change_q(change, global_filters))
            .values("total", "climate", "moisture", "soil_type", "csv_row_data")
        )
        totals = [row["total"] for row in rows]
        dist = _distribution(totals)
        low, high = _outliers(totals, dist)
        count += dist["count"]
        outliers_low += low
        outliers_high += high
        any_spread = any_spread or dist["std"] is not None
        from_value = change["start"]["value"]
        to_value = change["end"]["value"]
        per_change.append({
            "label": f"{change['module_type']} {change['start']['field']}: "
                     f"{display_value(from_value)} → {display_value(to_value)}",
            "module_type": change["module_type"],
            "field": change["start"]["field"],
            "from_value": from_value,
            "to_value": to_value,
            "unit": unit,
            "count": dist["count"],
            "mean": dist["mean"],
            "median": dist["median"],
            "p5": dist["p5"],
            "p95": dist["p95"],
            "mean_per_year": _per_year(dist["mean"]),
            "share_reducing": _share_reducing(totals),
            "contribution": None if dist["mean"] is None else unit * dist["mean"],
            "breakdowns": [
                {"title": "By climate / moisture",
                 "groups": _breakdown(rows, lambda r: f"{r['climate']} / {r['moisture']}")},
                {"title": "By soil", "groups": _breakdown(rows, lambda r: r["soil_type"])},
            ],
            "drivers": _drivers(rows, change["start"]["field"]),
            "coverage": _coverage(change),
            "_dist": dist,
        })

    complete = bool(per_change) and all(pc["count"] for pc in per_change)
    stats = {"count": count, "std": None, **{k: None for k in _ADDITIVE_KEYS}}
    if complete:
        for key in _ADDITIVE_KEYS:
            stats[key] = sum(pc["unit"] * pc["_dist"][key] for pc in per_change)
        if any_spread:
            stats["std"] = sum(pc["unit"] * (pc["_dist"]["std"] or 0.0) for pc in per_change)
    stats["iqr"] = None if stats["q1"] is None else stats["q3"] - stats["q1"]
    stats["per_year"] = {key: _per_year(stats[key]) for key in ("mean", "median", "p5", "p95")}
    stats["assumptions"] = ASSUMPTIONS
    stats["incomplete"] = bool(per_change) and not complete
    stats["outliers_low"] = outliers_low
    stats["outliers_high"] = outliers_high
    for pc in per_change:
        del pc["_dist"]
    stats["per_change"] = per_change
    return stats
