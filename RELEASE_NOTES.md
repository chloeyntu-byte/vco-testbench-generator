# VCO TB Generator 1.2.0

- **Editor.** `vco-tbgen ui --request REQUEST.json` opens a Studio work-library request: review the DUT ports and
  roles, set the operating point (supplies, bias, temperature, default codes), HB / noise settings and optional
  corners, then **Generate TB** writes the schematic, config and Maestro test into one cell of the same work library.
  Existing cells are protected; replacing one needs a confirmation and keeps a backup.
- **Work-library request** `vco.tb-request.v1` ([contract](docs/TB_REQUEST.md)); bus DUT terminals such as
  `MAIN<3:0>` are expanded for role assignment and kept as OA buses.
- **L-e delivery test** with per-code corners, supply pushing and temperature drift, and `delivery-summary`.

See [CHANGELOG.md](CHANGELOG.md).
