# Changelog

## 1.5.0

- One code tree for the development and the public edition: the public tree is an unmodified export of the
  repository (`tools/publish_public.py`), without the files an installation keeps for itself.
- Site file for local settings: executables, environment script, limits, run folder, lock commands
  ([docs/SITE.md](docs/SITE.md)). Without one nothing local is assumed. `TBGEN_VIRTUOSO`,
  `TBGEN_ENVIRONMENT_SCRIPT`, `TBGEN_RUN_ROOT` and `TBGEN_COMMAND_TEMPLATE` still work and take precedence;
  `{library}` may now be part of an argument.
- `tools/run_tests.py` runs the test files in parallel.

## 1.4.2

- `mco_compat` is off by default; the MCO profile requires MCO 3.2.6, with `switch_mode: multiplier` 3.2.7.

## 1.4.1

- Suite: stand-alone capacitor-bank tests `BANK_AC`, bias replica on a tail-resistor array, separate device paths of
  a split export, start-up verdict with rising crossings.

## 1.4.0

- `--level suite`: several named tests on one fixture with independent corner groups and analysis profiles.
- Command-line Spectre back end (`run --backend spectre`, `netlist`) and `catalog`.

## 1.3.0 to 1.3.3

- MCO profile for L-c and L-e (`--mco`): three code corners, a metric map and an MCO configuration file next to the
  Maestro setup. `--mco-switch-mode linked | multiplier` for per-bit bank switches; `mco_compat` for older MCO.
- HB steady state: the Spectre 18.1 one-tier confirmation is read, `SPCRTRF-15311` fails the point, and a converged HB
  without a confirmation is a warning in `run.warnings`.

## 1.2.2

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
