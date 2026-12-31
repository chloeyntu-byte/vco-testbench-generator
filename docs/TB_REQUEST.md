# Work-library testbench request

VCO Design Studio writes a JSON object with schema `vco.tb-request.v1`. VCO TB Generator opens it with
`vco-tbgen ui --request REQUEST.json`. The **Generate TB** action checks the edited fixture plan and creates
`schematic`, `config`, and `maestro` under one TB cell in the mapped work library. The config binds the DUT view.
Maestro prepares DC (operating point saved), HB and HBNOISE with frequency, phase noise, FoM and per-supply power outputs.

| Field | Type and meaning |
| --- | --- |
| `schema` | Required string `vco.tb-request.v1`. |
| `workspace` | Required absolute artifact directory. Native receipts, logs and run inputs are written here. |
| `cds_lib`, `library_path` | Required absolute paths to the selected mapping and its work-library directory. |
| `dut` | Required object with OA `lib`, `cell`, `view` and optional `symbol_view` (defaults to `symbol`). |
| `maestro` | Required object with `lib` (the DUT work library), a distinct `cell`, `view` set to `maestro`, and `test`. The Studio suggests `<DUT>_TB`. |
| `ports` | Required list of scalar `name`, `net`, `direction` and `role` objects. Roles are `supply`, `ground`, `output_p`, `output_n`, `bias`, `control`, `register`, `external`, `unused` and `unknown`. Assign an explicit role to every port. Ground uses net `0`. L-c requires one positive and one negative output net. |
| `buses` | Optional list of original OA bus names such as `MAIN<3:0>`. Include each expanded member in `ports`. The generator restores the original OA terminal and connects members in declared bus order. |
| `supplies`, `controls` | `supplies` is required and `controls` defaults to an empty list. Driver objects use `name`, `positive`, `negative`, `value` (a numeric string or a variable name), plus `domain` for a supply or `kind` (`voltage` or `current`) for a control. List the core rail first for oscillator initial conditions. |
| `registers` | Optional objects with `name`, `width`, `members_lsb_first`, `code_variable`, `vdd`, `vss`, `implementation` (`veriloga`) and optional `invert`. Members name fixture nets. |
| `variables`, `temperature_c` | Required numeric design variables, including an integer default for each code variable. Each register code variable becomes a Maestro **global** variable with that default, and the register instance reads it (`DEC_CODE`); change codes in the Maestro Variables view. Other variables are test variables. Temperature defaults to 27 °C. |
| `models`, `runtime` | Optional ordered model inclusions with `path` and optional `section`, plus a runtime object with `virtuoso`, `environment_script`, `timeout_seconds` and `min_free_bytes` as needed. |
| `analysis` | Required object with positive `frequency_hz`, positive integer `harmonics` (default 15), and either `noise_sweep` or a list of positive `offsets_hz` (default 10000 Hz). The editor displays frequency in GHz. `frequency_hz` is the HB fundamental guess for the default register codes; the Studio writes the design's frequency guess. HB needs the guess near the oscillation, so after changing a code in Maestro also update the hb fundamental guess (the tuning direction of a code depends on the DUT, for example a set bit may switch a capacitor off). The suite level reads `profile` (`design`, default / `delivery` / `converge`), optional `profiles` {name: {harmonics, tstab_ns, oversample}} (`oversample`: the HB oversampling factor, written only when a profile states it), `oscic`, `start_stop_ns`, `cm2f_lo`, `cm2f_hi`, `cm2f_points_per_decade`, `cm2f_dm` (true: the differential excitation also without a swept register) and does not use `harmonics`. |
| `analysis.noise_sweep` | The HBNOISE range of the editor and of L-c: `{start_hz, stop_hz, scale, points}`, default 100 kHz to 10 MHz, `log`, 1. `scale: "log"` counts points per decade, `"linear"` the points in all with both ends. PN and FoM outputs are made for 100 kHz, 1 MHz and 10 MHz as far as the range covers them (for the two ends when it covers none); one that falls between two points is computed as an extra point, never interpolated. It takes the place of `offsets_hz`; a request with `offsets_hz` only keeps its listed offsets from the command line, and the editor opens it with the default range. L-e uses `offsets_hz`, or the covered offsets of the range; the suite does the same. |
| `analysis.dc_operating_point` | `true` adds a DC analysis with **Save DC Operating Point** (L-c and L-e), run before HB. The Studio and the editor set it; absent means no DC analysis. |
| `model_group_file` | Optional absolute path of a Maestro setup file (`.sdb`) with model groups: a `maestro.sdb`, or corners saved from the Corners Setup form. Its model groups and corners are merged into the new setup before the corners of the request, by Maestro's own loader; every group is checked afterwards and listed in the receipt (`MODEL_GROUPS`). With a `corners` list, only the listed corners stay enabled; without one, the corners of the file keep the state they have there. See “Model groups” below. |
| `corners` | Optional list of objects with `name`, `variables` and optional `enabled`. |
| `cell_views` | Optional list of `vco.cell_view.v1` documents `{schema, library, cell, view, variables?}`: the cell simulates with that view in the TB config, and the variables the view reads become design variables. The window shows and changes them under **DUT views**. |
| `lock_command` | Optional site wrapper argv prefix. The Studio resolves `{library}` in its `sim_lock_command` before writing this field. The generator serializes work-library writes with an advisory lock on the mapped directory. |
| `delivery` | Optional L-e CLI options. The editor generates L-c. |
| `spectre_lock_command` | Optional argv prefix of the command-line Spectre runs (`run --backend spectre`); default `lock_command`. A solver run touches no library, so this prefix can leave out a per-library lock and let points run in parallel. |
| `structure` | Suite level only (lower levels ignore it). What the design declares: `bias` = `{scheme: "current_source", variable, replica}` or `{scheme: "self_biased"}`; `replica` = `{device, role: nmos\|pmos, terminals: [gate\|drain\|rail\|ground, …] in netlist order, model, parameters (one line), supply_variable, sweep: {start, stop, step}}`; `two_f` (optional) = `{scheme: none\|aux_per_code\|ratio\|cmr_z11, sweep_register}`, both optional: a stated `scheme` decides `CM2F_AC` (`none`: absent; otherwise present, `cm_modes` required); without it a non-empty `cm_modes` adds `CM2F_AC` and, with `core`, the Z2 outputs. `sweep_register` names the register `CM2F_AC` sweeps (`null`: none). Without `scheme` and `sweep_register`, a testbench with a register `aux` takes it from the native cell of its bank in `banks`: a single-ended bank (second terminal `RTN`) is swept, a differential one (`N`) is not, and a request that shows neither is rejected; other registers are swept only when named. With `scheme: aux_per_code` the register `aux` is the default; `cm_modes` = list of `{name, nodes: {DUT node: weight}, ref: DUT node or null, role}` (first = design mode; a DUT port or a node below the DUT); optional `dm_mode`, `internal_nodes` = `{node: {maestro, spectre}}` when a node's path below the DUT differs between the two netlists (a split export: `{"SN": {"spectre": "SN", "maestro": "SN__GM"}}`), `core` = list of `{instance: path or {maestro, spectre}, drain: mode node, terminal}` for the Z2 outputs (split export: `maestro` = `Active_TOP.GM.MN1`), `tail_r`, `hierarchy` (`flat` / `split`, informative). With a tail-resistor array under the bias device the replica also has `terminals` with one `source`, `subckts` (list of subcircuit definitions, netlist text: the array cell and what it instantiates, with names that cannot collide with the DUT netlist) and `array` = `{cell, terminals: [source\|ground\|logic\|bit<k>, …] in netlist order, bits, style: binary, devices, code_variable, logic_supply}`. `banks` = list of `{register, bits (default: the register width), spectre: {subckt, terminals: [p\|n\|vdd\|vss\|bit<k>, …] in netlist order}, maestro: {cell, lib (default: the DUT library), view (default symbol), terminals: {symbol terminal: p\|n\|vdd\|vss\|bit<k>\|bits}}, vcm, logic_supply, frequency_hz}`: one stand-alone test per capacitor bank (`BANK_AC` for the register `main`, `BANK_AC_<REGISTER>` otherwise); `bits` marks an OA bus terminal (`MAIN<3:0>`), several terminals may share `p` or `n` (the per-bit pairs of a split export), `vcm` and `logic_supply` are voltages or expressions of the testbench variables (`VDD*0.5`, `VDDB`), `frequency_hz` defaults to `analysis.frequency_hz`. Without a 2f scheme the testbench has no `CM2F_AC`; without a current-source bias (or its replica) no `BIAS_DC`; without `banks` no `BANK_AC`. |
| `pvt` | Suite level only. The PVT corners and their condition transform: `process` {corner: [{path, section}]}, `scaled_variables`, `points` {name: {corner, temp_c, vdd_pct, code}}, `codes` {code: {variable: value}}, `grid` {corners, temps_c, vdd_pct, code}, `variables` {corner name: {variable: value}}, `nominal` {corner} (default `tt`, which needs no model sections). |
| `netlist` | DUT netlist of the command-line Spectre back end: `generated_dir` (Design Studio design directory; `circuit.scs`, `graph.json` and `registers.json` are read there), optional `file`, `subckt`, `port_map` {netlist port: request port}. Recorded as `source.netlist` at every level. |
| `initial_conditions` | Suite level only. Start-up kick {node: value or expression of the variables}; a node below the DUT is `DUT.<node>`. Default: ±0.5 mV on the outputs around the first supply. |

With a selected work library, use **Advanced tools → Open VCO TB Generator** in the Studio or run:

```sh
./launch tb --project design.json --open-ui
```

Omit `--open-ui` to prepare the request without opening the editor. The Studio exports the selected DUT if its cell
is absent. When the cell exists, the Studio requires its schematic and symbol and the generator checks the symbol
interface against the request. The selected existing DUT supplies the circuit for that run. The Studio searches for a
nearby checkout, then site `tools.tbgen` and `VCO_TBGEN_PATH`. The UI offers a folder picker if discovery fails.
Use the corresponding VCO TB Generator release with work-library request support.

The scriptable path converts the same request into a fixture spec and uses the same plan and materialization:

```sh
vco-tbgen from-design-lab REQUEST.json --level L-c --output spec.json
vco-tbgen plan spec.json --output plan.json
vco-tbgen materialize spec.json --plan plan.json --output materialized.json
```

`--level suite` builds the multi-test testbench from the same request (specification, “Suite”): the tests the
`structure` section calls for, the corner groups, and both back ends (`run --backend maestro | spectre`).

Sources follow the DUT ports: a supply or control whose positive net is neither a DUT port net nor a register rail
is left out of the TB (for example no `VDC` source for a DUT without a `VDC` pin), together with a variable only it
used. The spec lists them in `source.dropped_sources`.

The outputs include `VCO_HBNOISE_FOM_<offset>Hz_dB = 20log10(f0/offset) - PN - 10log10(Pdc/mW)`, the positive
figure of merit (larger is better) that the Studio reports.

Opening the editor again on the same display (for example a second **Open VCO TB Generator** in the Studio) reuses
the open window: the new request is loaded there and HB / Noise fields the designer edited are kept unless the new
request changes their defaults. Set `VCO_TBGEN_SINGLE_WINDOW=0` to always open a new window.

CLI materialization refuses a same-name cell. The editor asks for replacement consent, checks that the cell revision
still matches and that no OA locks are present, and records the original-cell backup in the generation receipt. The Maestro histories of the replaced cell keep
their simulation results: the result folder that a saved history points to
(`<project>/<lib>/<cell>/maestro/results/maestro`) is renamed to `maestro-replaced-<timestamp>` next to it, so the
new setup's `Interactive.0` cannot overwrite it. The receipt lists the moves in `history_backups`.
Close the targeted cell in Virtuoso before replacement. The backup and the work-library directory must be on the
same filesystem. Keep the receipt directory with the Maestro setup because it contains the initialization stimulus.

### Model groups

The editor offers every `*.sdb` in the program folder (the one that holds `vco-tbgen`) and chooses
`VCO_TB_gen_model_group.sdb` first; **Browse…** takes a file from anywhere. The line below the field names the groups
found, or says why the file cannot be used; the testbench is then generated without model groups. To make the file: set up
the model groups once in a Maestro view, then copy its `maestro.sdb` under that name. Git ignores `*.sdb` files here,
because they hold the paths of a PDK.

### Pins of the DUT

The receipt lists pins in the DUT hierarchy that no net reaches (`dut_warnings`), and the editor logs them. A schematic
saved while Virtuoso still held an earlier symbol of a cell has lost such connections; the solver then reports that an
instance “requires 4 terminals, but has only 3”.

## Other blocks (`block`)

A request with `"block": "<name>"` builds the suite of another circuit instead of the VCO fixture. A block is the module
`vco_tbgen/suite_<name>.py` with its Verilog-A resources; a request for a block that is not installed is refused. No block
comes with this package.
