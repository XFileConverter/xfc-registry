# xfc-registry

The list of modules XFileConverter can install. **Browse it:**
<https://xfileconverter.github.io/xfc-registry/>

## How it works

- `modules/<id>.toml` is the source of truth: one file per module.
- [`build-index`](.github/workflows/build-index.yml) runs hourly, after every merge and whenever
  a module publishes a release. It reads each module's latest releases (verifying their
  checksums) and publishes **`index.json`** together with the web viewer on GitHub Pages.
  The manager downloads only this file, so it doesn't use the GitHub API.
- The index also contains a derived **format catalog** and **conversion list**, which the viewer and
  the CLI use to answer "which module converts X to Y?".

## Adding or changing a module

**Easiest:** open a [Register or update a module](../../issues/new?template=register-module.yml)
issue. A bot opens the pull request; a maintainer merges it.

**By hand:** add `modules/<id>.toml` and open a pull request:

```toml
id = "conv.pillow"
kind = "converter"            # core | manager | entrypoint | converter | format | library
repo = "XFileConverter/xfc-conv-pillow"
description = "Raster images via Pillow"
tags = ["image"]
default = true                # installed on first run
platforms = ["linux", "macos", "windows"]
maintainers = ["LTaranowicz"]
# deprecated = "Replaced by conv.foo"
```

The repository name must follow the convention for the kind (`conv.<name>` → `xfc-conv-<name>`, …).
CI checks the entry, the repository and its releases.

## Runtime components

[`runtime.toml`](runtime.toml) names the uv version, the Python minor version and the Windows
launcher (`xfc-launcher-stub`) version that every XFileConverter folder should use. The index
publishes them, with their download URLs and sha256 checksums, under `"runtime"`, and
`xfc-cli modules update` brings folders up to them. To roll out a new uv, change the version here.

## Tooling

```sh
python scripts/registry.py validate [--online]
python scripts/registry.py build-index --out _site/index.json
uv run --no-project --with pytest pytest scripts/tests
```

The tool uses only the standard library. Set `GITHUB_TOKEN` for higher API limits.
