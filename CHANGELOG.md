# Changelog

## Unreleased

Version 1.2.2.

- Register code variables are Maestro global variables with the request's default codes; the register instances
  read them. Change codes in the Maestro Variables view. The editor and the docs explain the HB frequency guess.
- `VCO_HBNOISE_FOM_<offset>Hz_dB` is the positive FoM, 20log10(f0/offset) - PN - 10log10(Pdc/mW), the same figure
  VCO Design Studio reports. The delivery summary still reads the signed value of older results.
- A supply or control whose net is not a DUT port (for example `VDC` of a DUT without that pin) is left out of
  the testbench; the spec lists it in `source.dropped_sources`.
- Every newly created TB (standalone `create_new` spec or work-library request) declares its register codes as
  Maestro global variables. A sweep of a code variable sweeps the global variable, whatever its `scope`.
- Replacing a TB cell keeps the Maestro results of its histories: their result folder is renamed instead of being
  overwritten by the new `Interactive.0`. All result roots are checked for locks before the first rename, each
  rename is journaled, and a failure restores every renamed folder together with the old cell.
- Opening the editor again on the same display reuses the open window and keeps edited HB / Noise settings
  (`VCO_TBGEN_SINGLE_WINDOW=0` opens a new window).

## 1.2.1

- Use `vco_decimal_register_wN` in new fixtures for every register width from 1 to 30.
- Keep existing testbenches and copied Maestro tests compatible with their saved register cell names.

## 1.2.0

- Add the Tk editor and Studio work-library request. Generate the schematic, config and Maestro test in one cell.
- Expand DUT bus members for role assignment while retaining the original OA bus terminals.
- Add the L-e delivery test and qualified code, pushing and temperature-drift summaries.

## 1.1.0

- Inherit supported Maestro model-group corners when adding a test to an existing setup.
- Qualify each corner's model files and sections against its native point alongside its variable values.
- Document the supported model-group scope and cover it with a fictional offline fixture.

## 1.0.0

- First public release of the standalone CLI and Python package.
- Support L-a DUT readback, L-b schematic/config, L-c oscillator tests, and L-d ISF tests.
- Document user-provided PDK bindings and ship a fictional binding and offline request.
- Configure native executables, environment setup and command wrapping at the site.
- Add bilingual quick starts, offline tests and package checks on Python 3.11 through 3.13.
