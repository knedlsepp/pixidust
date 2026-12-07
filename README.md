# pixi dust ✨

How much dust has settled on your `pixi.lock`? For every package, pixi dust shows when the locked version was released and what the latest version is today, as a dumbbell plot: locked version on one end, latest on the other, the line in between is how far behind you are.

**Try it:** https://knedlsepp.github.io/pixidust/

![Screenshot](screenshot.png)

## Usage

1. Open the app, or `index.html` locally.
2. Drop in your `pixi.lock` (or pick it, or paste it with Ctrl+V). Add your `pixi.toml` or `pyproject.toml` too, to tell direct from transitive dependencies.
3. Choose the environment and platform, then click **Analyze**.

You can search, filter by type (conda/PyPI) and by direct/transitive, sort by age or lag, show only outdated packages, and export the plot as SVG/PNG and the data as CSV.

Your files never leave the browser. Only package names are sent to conda-forge and PyPI, so the browser needs to reach `conda.anaconda.org` and `pypi.org`.

## How it works

| | locked version date | latest version |
|---|---|---|
| **conda** | `timestamp` in the pixi.lock, else the package history | sharded repodata (CEP 16) of the original channel |
| **PyPI** | `pypi.org/pypi/<name>/json` | same |

- **Latest** is the highest stable version in the channel, whether or not it fits your other pins.
- **Direct** dependencies are those declared in the manifest for the selected environment (default feature plus the environment's features, including `pypi-dependencies` and `target.*`; for `pyproject.toml` also `project.dependencies`, optional dependencies and dependency groups). Everything else is transitive.
- **Mirrors:** if the lock file points to a mirror, the latest version is still looked up in the original channel, guessed from the mirror URL (e.g. `…/conda-forge-remote` → conda-forge). Adjust it under **Channel mapping**; leave it empty to compare against the mirror.

`index.html` is self-contained with no build step. Embedded libraries: [js-yaml](https://github.com/nodeca/js-yaml) 4.1.0 (MIT), [fzstd](https://github.com/101arrowz/fzstd) 0.1.1 (MIT), [@msgpack/msgpack](https://github.com/msgpack/msgpack-javascript) 3.1.3 (ISC).

## Command line

`pixi_dust.py` does the same from the command line, with a matplotlib plot:

```bash
pip install pyyaml requests matplotlib packaging
python pixi_dust.py pixi.lock -o age.png --csv age.csv
python pixi_dust.py pixi.lock --map https://mirror.example.com/conda/cf=conda-forge --only-outdated
python pixi_dust.py pixi.lock --manifest pixi.toml --direct-only
```

If a `pixi.toml` (or a `pyproject.toml` with `[tool.pixi]`) sits next to the lock file, the script picks it up automatically and marks direct dependencies in bold, with `*` in the console and a `direct` column in the CSV. Use `--no-manifest` to turn that off. On Python < 3.11 it also needs `tomli`.
