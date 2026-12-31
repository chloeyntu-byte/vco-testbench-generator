# VCO TB Generator

[简体中文](README.zh-CN.md)

Generate a Virtuoso testbench and Maestro analysis setup for an LC VCO.

![Offline example in a terminal](docs/screenshots/offline-plan.png)

## What it does

- Browse OA libraries and inspect DUT terminals before assigning their roles.
- Build a fixture with supplies, voltage or current controls, and a decimal-to-binary Verilog-A register for multi-bit controls.
- Create a schematic and config, then add HB and HBNOISE with frequency, phase-noise and supply-power outputs.
- Add a test to an existing Maestro setup or build an ISF test with HB, HBNOISE, HBXF and selected probes.
- Build a delivery test (L-e): power, swing, harmonics, phase noise and FoM at four offsets, one corner per code, supply pushing and temperature drift.
- Build a suite: HB, noise, start-up, common-mode 2f impedance, bias and capacitor-bank tests on one fixture, run by Maestro or as a command-line Spectre netlist with the same output names.
- Prepare the testbench for the Maestro Circuit Optimizer (MCO): three code corners, a metric map and a configuration file.
- Run the saved test and qualify required outputs, saves and corner/sweep coverage.

## Requirements

The Python 3.11+ CLI and API can validate and plan a request offline. Native operations require your own licensed Virtuoso IC6.1.8-class and Spectre installation, matching PDK, and OA library mapping. The editor uses Tkinter. The package has no third-party Python runtime dependencies.

Existing IC6.1.8 setups can inherit saved global model-group corners. The
generator qualifies reported model files and sections alongside the sweep
variables. See [calling rules](docs/CALLING_RULES.md).

## Install and run the offline example

From the repository root, in a Python 3.11+ environment:

```sh
python -m pip install .
vco-tbgen plan examples/generic-request.json --json
```

The install builds the package and needs `setuptools>=77`, which pip normally downloads. On a machine without network access, have it in the environment beforehand and run `python -m pip install --no-build-isolation .`, or install a wheel built elsewhere.

The plan returns `status: ready` for a fictional L-c fixture. Planning reads the request and validates the spec. It works without a Cadence installation, OA libraries or model files. See [the example](examples/README.md) for its inputs.

## Using with Cadence

Provide the DUT's OA identity, a `cds.lib` mapping, an owned workspace, and your [PDK binding file](docs/BINDINGS.md). Set `TBGEN_VIRTUOSO` for a Virtuoso executable outside `PATH`, and set `TBGEN_ENVIRONMENT_SCRIPT` if your site uses a shell setup script. A [site file](docs/SITE.md) can hold these and the other local settings. Requests can override them under `runtime`.

Use an exported VCO Design Studio project, a saved Maestro test or a new fixture around a selected DUT cell. The [API guide](docs/API.md) describes all three entry modes and an optional command wrapper for site locks or scheduling.

Open a Studio request with `vco-tbgen ui --request REQUEST.json`. Review the DUT interface, edit
the operating point and generate all three views in one work-library cell. See the
[work-library request contract](docs/TB_REQUEST.md).

### With VCO Design Studio and Flux Studio

[VCO Design Studio](https://github.com/chloeyntu-byte/vco-design-studio) opens the generator from **Advanced tools** >
**Open VCO TB Generator** and passes the design, its codes and the view of every cell with an EM model. That EM model comes
from [Flux Studio](https://github.com/chloeyntu-byte/flux-studio), imported in Design Studio first. Release 1.10.0 pairs
with Design Studio 1.4.0 and Flux Studio 1.5.0. Walk-through: [the tools together](https://rf-fieldwork.com/vco/#flow).

## CLI

| Command | Input and result |
| --- | --- |
| `browse --cds-lib PATH` | Native library and cell inventory |
| `describe --cds-lib PATH --lib LIB --cell CELL` | Native symbol terminals |
| `classify DESCRIPTOR.json` | Offline port role and bus suggestions |
| `dut-only REQUEST.json` | L-a native DUT readback |
| `ui [--request REQUEST.json]` | Edit a work-library request and generate L-c |
| `from-design-lab REQUEST.json --level L-c` | Create a spec from a work-library request, export or project. L-b creates the fixture alone. L-e adds delivery metrics and corners (`--delivery OPTIONS.json`), `suite` the named tests. `--mco FILE` adds the MCO profile to L-c or L-e. `--cell-view FILE` (repeatable) simulates a DUT cell with another view, such as a fitted inductor model. |
| `delivery-summary RUN.json --spec SPEC.json` | Summarize L-e code, supply and temperature points |
| `plan SPEC.json` | Offline validation, operations and spec hash |
| `materialize SPEC.json --plan PLAN.json` | Native schematic/config or Maestro setup |
| `run MATERIALIZED.json` | Run the named saved Maestro test. A suite accepts `--test`, `--corner` and `--profile`. |
| `run SPEC.json --backend spectre --test OSC_HB --output DIR` | Write, run and measure the same test as a Spectre netlist; `--set NAME=VALUE`, `--parallel N`, `--command-wrapper ARGV` |
| `netlist SPEC.json --test OSC_PN --corner CODE_08 --output DIR` | Write that netlist only |
| `catalog SPEC.json` | List the tests, analyses, outputs and corners of a suite |
| `results RECEIPT.json` | Retrieve recorded results or poll a run handle |

## Calling rules

- [Calling rules for host applications](docs/CALLING_RULES.md): discovery, levels, lifecycle, writing rules and how VCO ISF Explorer calls the generator.

## Limitations

Historical native verification covered one Virtuoso IC6.1.8 and Spectre 18.1 installation and three CMOS processes. Process names are withheld. The example uses fictional bindings and synthetic input values. Existing-test preservation is qualified for setupdb v6 and statedb v5. The generator prepares and checks the testbench and results. Oscillator design, broader tool qualification, and circuit sign-off are the user's responsibility.

See the [specification](docs/SPEC.md) for levels L-a through L-e, the suite, the MCO profile, session preservation and result qualification.

## Not included in this repository

The following are not part of this repository:

- Bindings and examples for real PDKs. `examples/generic-binding.json` is fictional; write your own as described in [docs/BINDINGS.md](docs/BINDINGS.md).
- Your Cadence Virtuoso, Maestro and Spectre installation, OA libraries, models and licences, needed for every native step.
- Oscillator design and sign-off. The generator builds and checks testbenches; it does not size or verify the circuit.
- Qualification data from real processes. The example request and snapshots are synthetic.

If you need one of these, or an example for your setup, please open a [GitHub issue](https://github.com/chloeyntu-byte/vco-testbench-generator/issues); the maintainer will reply there.

## RF-FIELDWORK

- Lab home (all tools, narrated films and progress): https://rf-fieldwork.com/?lang=en
- This tool's page: https://rf-fieldwork.com/tbgen/?lang=en

Other open-source tools:

- [Flux Studio](https://github.com/chloeyntu-byte/flux-studio): parametric RF passives, EMX sweeps, multi-objective search and SNPFit
- [Tank Scan Lab](https://github.com/chloeyntu-byte/tank-scan-lab): LC tank scans (f0, Rp, gm, startup margin, loss shares), capacitor-array C/Q and resonance
- [Layout 3D Viewer](https://github.com/chloeyntu-byte/layout-3d-viewer): read IC layouts in 3D, locate pins and trace connections
- [VCO ISF Explorer](https://github.com/chloeyntu-byte/vco-isf-explorer): ISF, flicker-noise up-conversion and phase-noise contributions
- [VCO Design Studio](https://github.com/chloeyntu-byte/vco-design-studio): LC VCO structures from packs (Class-B included), packaged schematics and native export

## License

[MIT](LICENSE)
