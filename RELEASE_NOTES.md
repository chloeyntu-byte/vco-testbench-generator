# VCO TB Generator 1.2.1

- New testbenches use `vco_decimal_register_wN` for every supported width (1–30), including `vco_decimal_register_w4`.
- Existing testbenches and Maestro setups continue to use their original register cells. The register interface, bit order and behavior are unchanged.

See the [cell name mapping](docs/SPEC.md#fixture-spec-v1) and [changelog](CHANGELOG.md).
