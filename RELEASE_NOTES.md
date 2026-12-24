# VCO TB Generator 1.5.0

- Suite: several named tests (HB, noise, start-up, common-mode 2f impedance, bias, capacitor banks) on one fixture,
  with corner groups and analysis profiles. Run them in Maestro or as command-line Spectre netlists.
- MCO profile for L-c and L-e testbenches: code corners, metric map and a configuration file.
- Site file for local paths and lock commands. The `TBGEN_*` variables keep working.
- Steady-state reading: the one-tier confirmation of Spectre 18.1 is recognised, and a converged HB without a
  confirmation is a warning instead of a failure.
