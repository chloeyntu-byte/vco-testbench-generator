# Changelog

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
