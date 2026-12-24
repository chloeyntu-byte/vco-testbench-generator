# VCO TB Generator

Python 3.11+, no third-party packages. Read README.md and docs/SPEC.md before changing the contract.
If `private/AGENTS.md` exists, read it too: it holds the rules of this installation.

- One code tree. Paths, accounts, process names and lock commands go into the site file (docs/SITE.md), process
  examples and bindings into `private/`. The public tree is an unmodified export (`tools/publish_public.py`).
- Commands, the public names of `vco_tbgen/__init__.py` and the JSON schemas stay compatible: host applications call them.
- Native writes go only to a library the caller owns, with a private HOME and cds.lib. Never remove or move OA lock files.
- Adding a test to an existing Maestro is qualified only for IC618 setupdb v6 / statedb v5. Do not widen this without
  a native test that the original tests are preserved.
- Tests: `python3.11 tools/run_tests.py`. The files of the single-test paths are pinned byte for byte by
  `tests/test_compat.py`; regenerate that snapshot only for an intended contract change.
- Native tests are skipped by default; see docs/API.md, "Tests".
- Commit source, docs and tests only: no OA databases, PSF/RDB, locks, credentials or build products.
