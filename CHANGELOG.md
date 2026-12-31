# Changelog

## Unreleased

## 1.10.0

- HB / Noise: the noise analysis sweeps a range (start, stop, logarithmic or linear, points; default 100 kHz to 10 MHz, one
  point per decade) in place of single offsets. PN and FoM at 100 kHz, 1 MHz and 10 MHz are outputs as far as the range
  covers them. Requests that list `offsets_hz` still open, and give the same specs from the command line.
- A DC analysis with a saved DC operating point is part of the testbench (`analysis.dc_operating_point`).
- Model group file: the editor loads the model groups of a Maestro setup file into the new testbench, by default
  `VCO_TB_gen_model_group.sdb` in the program folder (`model_group_file`).
- **DUT views:** the window shows the cells of the DUT with several views (ideal, fitted model, EM data) and which one the
  testbench simulates with; a hand-off with `cell_views` presets it, **Add view file…** adds a fitted model with its variables.
- The window follows the screen resolution, and **Generate TB** and the log stay visible in a low window. A wrong entry is
  named in the message. A second hand-off brings the window to the front.
- The receipt and the log name pins of the DUT hierarchy that no net reaches.
- A block other than the VCO is known when its module is in the package; a request for a missing one says so.
- The editor no longer carries the model group file of one request over to another that names none.
- The command-line Spectre back end warns when a corner has no models besides those of `model_group_file`, which it does not read.
- The command-line Spectre netlist runs the DC analysis before HB.
- The editor refuses a request of a block that is not installed with the message of the command line.
- The default grid of real-valued MCO device knobs is a named constant; no change in behaviour.
- README: what an offline install needs.

## 1.9.0

- Release of the block modules; nothing changes for VCO testbenches.

## 1.8.0

- A line `TBGEN ISSUE: ...` in the solver log is an issue of the run.
- MCO variables of a design knob that sets devices of different widths have no step: MCO refuses at Start a link group
  whose members differ in their number of steps. A knob is left out when its present value is 0 or when it sets only some
  uses of a cell, because MCO changes every use.

## 1.7.0

- Suite stimulus that contains brackets goes into Maestro as a definition file, because ADE reads a stimulus file as a
  template; results of sampled pnoise are read; an instance of a stand-alone fixture can name its view.

## 1.6.0

- A Verilog-A cell that a spec carries is used only when the cell already in the library has the same source.
- Ready-made files of a suite (`suite.sidecars`) must be plain file names that the maestro view does not have yet;
  both the spec schema and materialize check this.
- Suites of other blocks (`block` of a request) are modules of their own (docs/TB_REQUEST.md).

## 1.5.10

- `from_design_lab` with a project instead of a generated design finds the generator of Design Studio at its present place
  (`vco_studio.kernel.generator`) and falls back to the place it had before; both work. No other change.

## 1.5.9

- Command-line back end: relative file names in the DUT netlist (`source.netlist.file`) work. The text of the netlist is
  copied into `input.scs` of the run directory, where a relative `file=` (an S-parameter file beside the netlist) or
  `include` / `ahdl_include` no longer pointed to the file; the copy now has them completed with the folder of the
  netlist. A netlist without a relative name gives the same text as with 1.5.8.

## 1.5.8

- Suite level: a profile may state `oversample`, the oversampling factor of the HB analysis (positive integer,
  `analysis.profiles = {design: {oversample: 2}}`). It becomes the design variable `VCO_HB_OVERSAMPLE`: the command-line
  netlist has `oversample=[VCO_HB_OVERSAMPLE]` on its hb line and Maestro the analysis options `oversample` and
  `HBSample1` (the pair ADE keeps as it keeps `maxharms` and `HBHarm1`; names read from saved IC618 states and their
  netlists). `run --profile NAME` sets it with the harmonics and the tstab; a profile that states none runs at 1, the
  default of Spectre. With 7 harmonics and no oversampling the HB time samples alias, and equivalent netlists can
  converge to different solutions. Additions only: a request without the field gives the same spec, netlist and
  outputs as 1.5.7. The Maestro side has not been run in Virtuoso.

## 1.5.7

- Maestro back end, split (Active_TOP / Passive_TOP) export: a start-up kick on a node below the DUT
  (`initial_conditions` with `DUT.<node>`) is written to the stimulus file with the name of that node in the Maestro
  netlist (`structure.internal_nodes`), as the injection sources and saves already are. Before, the `ic` line named
  the node of the reference netlist, which the split netlist does not have; Spectre drops such an entry without an
  error or a warning, so the kick on that node was silently missing (`OSC_START`, and `oscic=default`). A flat
  export, a kick on ports only, and the command-line back end are unchanged. Found by reading the code; not yet run
  in Virtuoso.

## 1.5.6

- Suite test `CM2F_AC`: `analysis.cm2f_dm: true` adds the differential tank excitation (`dm`: the HB output pair,
  +-0.5) to the excitation points of a structure without a swept register; with a swept register it is there as
  before. The 2f ratio design of Design Studio follows the fundamental of a trial with the passive differential
  resonance; with this field it reads it from the same test (`cm2f_lo` / `cm2f_hi` give its sweep). Additions only:
  a request without the field gives the same spec, netlist and outputs as 1.5.5.
- Command-line Spectre back end: `command.json` of a solver process records its `pid` (the process the run started:
  the lock wrapper when there is one), so a caller that keeps a ledger of solver processes can close its entry with
  it. Additions only.
- Measured in Virtuoso with this version (hegazi/tail and guo/wideband, 10 GHz): the six suite tests on the Maestro
  back end against the command-line back end at the same points - `OSC_HB`, `OSC_PN` (`design` and `delivery`),
  `OSC_START`, `CM2F_AC` (also with `analysis.cm2f_dm`), `BIAS_DC`, `BANK_AC`. 1025 compared values, none missing;
  `delivery` within the limits (PN within 0.008 dB); 28 values of the `design` profile (7 harmonics) outside them,
  the harmonic scatter known since 1.5.3; one `CM2F_AC` resonance one sweep sample apart on a flat peak. Not run on
  Maestro: PUSH / TEMP / MCO corners, `OSC_HB` at `delivery`, `cell_views`.

## 1.5.5

- `cell_views` (`from_design_lab(..., cell_views=)`, a field of the work-library request, CLI `--cell-view FILE`,
  repeatable): simulate chosen DUT cells with another view, from `vco.cell_view.v1` documents
  (`{library, cell, view, variables: [{name, value, min, max, step, unit}]}`). The TB config binds exactly those cells;
  the default view list stays. The variables of the views become design variables of the test, and with an MCO profile
  the ones with a range become MCO rows, while DS rows of devices inside a replaced cell are skipped with a note.
  New single tests only (not `suite`). flux-modelpack writes these files (`fmp views --cell-view-out`).
- MCO option `bias_delta` (`{minimum, maximum[, step]}` in volt): the range of the per-code bias offset; default
  unchanged (-0.2..0.2 V, 5 mV).
- Requests without these fields give the same spec, SKILL and sidecars as 1.5.4.

## 1.5.4

- Command-line Spectre back end, additions only (requests, netlists and the existing result fields are unchanged):
  - `vco_tbgen.spectre.run(..., cancel_event=, before_run=)`. A set `cancel_event` (`threading.Event`) stops the
    solver processes of the run, wrapper and Spectre together, and keeps the others from starting; the result is a
    failed run with `cancelled: true` and the point issue `Spectre cancelled`. `before_run(folder)` is called before
    every solver process starts; an exception it raises keeps that process and the later ones from running and is
    raised again by `run`.
  - Every point lists the message codes of its Spectre log with their counts (`log_codes`, for example
    `{"CMI-2375": 2, "SPCRTRF-15310": 1}`).
  - The noise table `VCO_HBNOISE_CONTRIB_1MHz` adds `rows`: every noisy instance as `[instance, total, flicker]` in
    V²/Hz (`instances` stays the eight largest).
- Documented: the time limit of a solver process is the request's `runtime.timeout_seconds` (else the site file's,
  else 1800 s); it includes the time a lock wrapper waits.
  Not run on Maestro: the additions are of the command-line back end; the Maestro runner is unchanged.

## 1.5.3

- Maestro back end, fixes of 1.5.2 found by running it in Virtuoso (hegazi/tail and guo/wideband, three codes,
  `OSC_HB` and `OSC_PN`):
  - a design with register bus bits failed `OSC_HB` / `OSC_PN` altogether (`SFE-874`): the save line of the new
    source outputs lost its bus escapes when ADE copied the stimulus file. The Maestro stimulus now writes them
    doubled.
  - `VCO_HB_<source>_IDC_A` of a single-branch source evaluated to `nil`; its OCEAN expression is now `0-real(...)`.
  With both fixes the source outputs agree with the command-line back end: at `delivery` 204 outputs within the
  limits (worst new output 2.0e-4); at `design` (7 harmonics) the nA-level leakage of an ideal bias source differs
  by up to 2.2 % (1.6e-10 A).
  Not run on Maestro: `OSC_START`, `CM2F_AC`, `BIAS_DC`, `BANK_AC` with this version, PUSH / TEMP / PVT corners.

## 1.5.2

- Suite: `OSC_HB` / `OSC_PN` report the DC current and power of every control source and of every register
  (`VCO_HB_<NAME>_IDC_A` / `_PDC_W`, both back ends; optional outputs). `VCO_HB_PDC_TOTAL_W` and the FoM outputs
  stay the supplies only. The single-test paths are unchanged.
  Not measured yet in Virtuoso: on the Maestro back end the new outputs (register terminal currents, the save lines
  of the stimulus file) have only been checked offline; being optional, a missing one does not fail a run.

## 1.5.1

- Suite: `structure.two_f.scheme` is optional. Without it a non-empty `structure.cm_modes` adds `CM2F_AC` and the Z2
  outputs; the swept register is `two_f.sweep_register`, or follows from the terminals of the `aux` bank cell.
  Requests that state a scheme are unchanged.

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
