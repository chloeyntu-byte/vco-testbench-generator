# VCO TB Generator 1.10.0

- **DUT views:** the window shows which view each cell of the DUT simulates with (ideal, fitted model, EM data). A hand-off
  from VCO Design Studio presets it; **Add view file…** adds a fitted model.
- **Noise sweep over a range** (default 100 kHz to 10 MHz) with PN and FoM at 100 kHz, 1 MHz and 10 MHz, and a saved DC
  operating point.
- **Model group file:** the model groups of a Maestro setup file are loaded into the new testbench.
- The window follows the screen resolution, its buttons stay visible in a low window, and a wrong entry is named.
- Pins of the DUT hierarchy that no net reaches are listed.

Works with VCO Design Studio 1.4.0. See CHANGELOG.md.

# VCO TB Generator 1.5.0

- Suite: several named tests (HB, noise, start-up, common-mode 2f impedance, bias, capacitor banks) on one fixture,
  with corner groups and analysis profiles. Run them in Maestro or as command-line Spectre netlists.
- MCO profile for L-c and L-e testbenches: code corners, metric map and a configuration file.
- Site file for local paths and lock commands. The `TBGEN_*` variables keep working.
- Steady-state reading: the one-tier confirmation of Spectre 18.1 is recognised, and a converged HB without a
  confirmation is a warning instead of a failure.
