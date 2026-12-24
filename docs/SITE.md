# Site settings and personal files

The code holds no path, account, process name or lock command. An installation puts them in one JSON file:

1. `$TBGEN_SITE` (an empty value means no file; a missing file is an error), else
2. `private/site.json` in the checkout.

Without a file the generator takes `virtuoso` and `spectre` from `PATH`, sources no environment script and runs its
native commands directly.

```json
{
  "schema": "vco-tbgen.site.v1",
  "virtuoso": "/path/to/virtuoso",
  "environment_script": "/path/to/cadence_env.sh",
  "command_template": ["site-lock", "lib:{library}", "--", "{command}"]
}
```

| Key | Meaning | Without it |
| --- | --- | --- |
| `virtuoso` | Virtuoso executable | `virtuoso` on `PATH` |
| `environment_script` | Shell script sourced before Virtuoso and Spectre | none |
| `spectre` | Spectre executable of the command-line back end | `spectre` on `PATH` |
| `timeout_seconds`, `min_free_bytes` | Limits of a native call | 1800 s, 2 GiB |
| `run_root` | Folder of library and cell reads without a workspace | `~/.cache/vco-tbgen` |
| `command_template` | Argv list around a native command, for a lock or a scheduler. `{command}` (one whole argument) becomes the command, `{library}` inside an argument the library name | no wrapper |
| `spectre_command_prefix` | Argv prefix of command-line Spectre runs; used when its executable exists | no prefix |
| `environment_defaults` | Environment variables set for native commands when the caller left them unset; `{pid}` is the generator's process ID | none |
| `mco_compat_resistor_cells` | Resistor cell names for the `mco_compat` link rule, besides the device role `res` | none |
| `python` | Python of the `vco-tbgen` script, unless `TBGEN_PYTHON` is set | `python3` |

A request's `runtime`, `lock_command` and `spectre_lock_command` come first. Then `TBGEN_VIRTUOSO`,
`TBGEN_ENVIRONMENT_SCRIPT`, `TBGEN_RUN_ROOT`, `TBGEN_COMMAND_TEMPLATE` and `TBGEN_SPECTRE_WRAPPER`, then the file.
`TBGEN_SPECTRE` also overrides a request. Unknown keys and wrong types are refused; keys that start with `_` are notes.

## Personal files

`private/` holds the site file and other local files (process examples, records, their tests).
`private/publish.json` lists the tracked files outside `private/` that also stay local. Everything else is the public
tree:

```sh
python3.11 tools/publish_public.py --out NEW_DIR --scan RELEASE_SCAN.py --compare PUBLIC_CHECKOUT
python3.11 tools/publish_public.py --out NEW_DIR --scan RELEASE_SCAN.py --commit-to PUBLIC_CHECKOUT \
    --message TEXT --author-name NAME --author-email EMAIL
```

The export copies the committed tree without changing any file. It commits only when the scan passes, and it never
pushes. `tests/test_publish.py` checks that the listed files are the only difference.
