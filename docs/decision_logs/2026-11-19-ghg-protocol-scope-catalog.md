# GHG Protocol scope catalog

**Date**: 2026-11-19, updated 2026-11-30 with the team's review
**Status**: accepted

## Context

Analysts want EX-ACT results split by GHG Protocol scope (1, 2, 3). EX-ACT computes each flux as an
`ActivityTypes` member plus a `GasTypes` member, emitted by a module or a submodule entry, per scenario, per year.
Nothing in the calculation knows about scopes, and the scope of some fluxes depends on facts EX-ACT does not
collect yet (who owns the vessel, who runs the pump, where the waste is treated).

This first slice adds the catalog only: `djangoexact/api/scopes.py` and its tests. A later slice writes the Excel
scope sheets from it, and Phase 2 exposes it (and user choices) through the API.

## Decision

- **Scopes apply to gross per-scenario emissions, not to the balance.** The balance (with minus without) is not an
  inventory; a scope total only means something for one scenario. Emissions and removals are reported as separate
  per-year series inside each scope, so a removal never silently nets off an emission.
- **An outside-scopes bucket** (`Scope.OUTSIDE_SCOPES`) holds fluxes the team doc excludes from the scopes, today
  CO from fire on soil. `Scope.UNASSIGNED` exists only as the fallback for a flux with no rule; a test fails if any
  emitted activity reaches it, and at runtime it logs an error instead of failing the report.
- **The catalog is keyed by Python class name**, mirroring `api/inventory_labels.py`: default rules per activity
  (optionally per gas), then per-class overrides keyed by `type(source).__name__`. Never by `module_type.name`, which
  is translated. One input-dependent rule: irrigation pumping CO2 is Scope 2 for an electric pump and Scope 1 for a
  fuel pump, read from that scenario's `fuel_type_*` with the calculator's exact-case check. A missing fuel type
  stays UNASSIGNED (with a note): `IrrigationPhaseCalculator` raises in that case, so there are no numbers whose
  pumping type the scope could follow.
- **Defaults come from the team's scope document, as reviewed by the team (23-27 November 2026).** Each rule also
  lists the scopes a user may pick (`allowed`) and the Scope 3 category where known. The topics that were open:
  1. Harvested wood products (`HWP_*`): Scope 3 category 11, no other option (LSR v1.1 chapter 15, product carbon
     storage). Wood used as fuel is accounted for in the energy modules.
  2. Offsite peat extraction: Scope 1, selectable 1 or 3.
  3. Waterbodies (`Coastal Waterbodies`): Scope 1, selectable 1 or 3.
  4. Reservoirs (`Flooded Land CH4/CO2`): Scope 1, selectable 1 or 3.
  5. Fisheries refrigerant: follows vessel ownership, which EX-ACT does not know, so Scope 1, selectable 1 or 3.
  6. Fisheries ice: presumed made with electricity, so Scope 2, selectable 2 or 3 (made by a third party).
  7. Manufacturing of inputs (`CO2 Equivalent VC`): Scope 3 category 1, no other option.
  8. Biogenic CO2 from biomass fuels: Scope 1 like any fuel CO2. Reporting it separately would need LSR criteria
     (p. 60-61) that projects are not assumed to meet.
  9. Electricity: Scope 2, selectable 2 or 3 (used by contractors, in the Scope 3 category of the entry's fuel).
     Aquaculture electricity is Scope 2 only. Grid losses are Scope 3 category 3, see below.
  10. Irrigation pumping: Scope 2 if electric, 1 if fuel, derived per scenario, selectable 1 or 2. Irrigation is on
      field by definition, so pumping is never Scope 3.
  11. Solid waste (5 activities): Scope 3 category 5, selectable 1 or 3.
- **Grid losses get their own rows.** The math multiplies electricity by `(1 + loss)`, so `api/reports/scope_rows.py`
  books `loss / (1 + loss)` of the flux as Scope 3 category 3 and the rest under the electricity's own scope. The two
  add up to the flux, so totals do not change. This covers electricity of Energy, Transport, Storage, Processing and
  Packaging entries (the entry's `transmission_loss_t2_*`) and electric irrigation pumping (the `transmission_loss`
  application parameter, which is what its calculator reads). Aquaculture and ice contain no losses in the math.
- **The Excel shows one row and one dropdown per flux, with With, Without and Balance side by side** (2026-11-30;
  before, each scenario had its own row). With two dropdowns, changing the scope of one scenario only moved its
  emissions to another scope and distorted the balance per scope, although the project had not changed. The balance is
  labelled as the project's effect: scopes still classify the gross emissions of each scenario. A flux whose scope
  differs between the scenarios (a pump switched from diesel to electricity) has one row per scope, zero in the other
  scenario.
- **Ownership and control are a Phase 2 question.** Where the scope depends on ownership (vessels, contracted
  pumping, outsourced storage or transport, waste treated off site), the default follows the team doc and the
  alternative is listed in `allowed`. Phase 2 lets the user choose; this slice stores no choice.

## Tradeoffs

- Rejected: **scope as a calculator input.** Each calculator would tag its emission sets with a scope. It spreads a
  reporting concern across about 50 calculators and the pure `math_model`, invalidates every cached result, and a
  scope correction would mean recomputing results whose numbers did not change.
- Rejected: **a provenance-preserving `Result` restructure** (keep the source entry and scenario on every emission
  set through `Result.__add__`). It is the clean long-term model but touches every calculator and the result cache.
  The report already walks modules and entries, so it knows the source of each flux; the catalog only needs that.
- Cost of the chosen design: the rules are data maintained by hand next to the calculators. The completeness test
  catches a new activity without a rule, but not a flux whose meaning changes under an existing activity.
- The loss split uses one loss share per scenario series. It is exact when the start and the scenario share the loss
  (the default), and approximate in the ramp years when they differ or when irrigation switches between fuel and
  electric pumps.
- Rejected: **grid losses as their own flux in the math model.** Exact in every year, but it changes every calculator
  that uses electricity, the result cache and the frozen snapshots of finalized projects.
- A module-level row (an entry that cannot be calculated alone) knows no loss, so its losses stay in Scope 2.

## Sources

- GHG Protocol, Land Sector and Removals Standard v1.1 (2026):
  https://ghgprotocol.org/sites/default/files/2026-06/Land-Sector-and-Removals-Standard-v1.1.pdf
- IFI Harmonised GHG Accounting Guideline, v02.0 (2021).
- The team's scope mapping document (internal).
