# pixi dust ✨

How much dust has settled on your `pixi.lock`? Shows how old your dependencies really are.

For every package, the web app shows when the locked version was released and which version is the latest today. It draws this as a dumbbell plot: one dot marks the locked version, the other the latest one, and the line between them is how far behind you are.

![Screenshot](screenshot.png)

## Usage

1. Open `index.html` (via GitHub Pages, by double-clicking it locally, or from any web server).
2. Drag in your `pixi.lock`, pick it with the file dialog, or paste it with Ctrl+V. Optionally add your `pixi.toml` (or `pyproject.toml`) the same way, to tell direct from transitive dependencies.
3. Choose the environment and platform, then click **Analyze**.

You can then search, filter by type (conda/PyPI) or by direct/transitive dependencies, sort by age or lag, and show only outdated packages. The plot can be saved as SVG or PNG, the data as CSV.

With a manifest loaded, direct dependencies are shown in bold. Direct means declared in the manifest for the selected environment: the default feature plus the environment's features, including `[pypi-dependencies]`, `[target.*]` tables and, for a `pyproject.toml`, `[project.dependencies]`, optional dependencies and dependency groups. Everything else in the lock file is transitive.

The lock file never leaves your browser. The app only sends package names to conda-forge or PyPI.

## Where the data comes from

| | locked version (date) | latest version |
|---|---|---|
| **conda** | `timestamp` from the pixi.lock, otherwise from the package history | sharded repodata (CEP 16) of the original channel (one small file per package) |
| **PyPI** | `pypi.org/pypi/<name>/json` | same |

**Mirrors:** If the lock file points to an internal mirror, the app still looks up the latest version in the original channel. Otherwise the mirror's stale state would count as "latest". The app guesses the original channel from the mirror URL, for example `…/conda-forge-remote` becomes conda-forge. You can adjust this under **Channel mapping**. Leaving it empty means the mirror is used for comparison.

"Latest" means the highest stable version in the channel, regardless of whether it fits your other pins. For Python that might be 3.15, even if the project deliberately uses 3.11.

## Publishing on GitHub Pages

Under *Settings → Pages → Build and deployment*, choose "Deploy from a branch", then `main` and `/ (root)`. After about a minute the app is available at `https://knedlsepp.github.io/pixidust/`.

There is no build step. `index.html` is self-contained, with the libraries embedded: [js-yaml](https://github.com/nodeca/js-yaml) 4.1.0 (MIT), [fzstd](https://github.com/101arrowz/fzstd) 0.1.1 (MIT) and [@msgpack/msgpack](https://github.com/msgpack/msgpack-javascript) 3.1.3 (ISC).

## Command line

`pixi_dust.py` does the same as a Python script with a matplotlib plot:

```bash
pip install pyyaml requests matplotlib packaging
python pixi_dust.py pixi.lock -o age.png --csv age.csv
python pixi_dust.py pixi.lock --map https://mirror.example.com/conda/cf=conda-forge --only-outdated
python pixi_dust.py pixi.lock --manifest pixi.toml --direct-only
```

If a `pixi.toml` (or a `pyproject.toml` with `[tool.pixi]`) sits next to the lock file, the script picks it up automatically and marks direct dependencies in bold, with `*` in the console and a `direct` column in the CSV. Use `--no-manifest` to turn that off. On Python < 3.11 it also needs `tomli`.

## Requirements

The browser must be able to reach `conda.anaconda.org` and `pypi.org`. Both allow requests directly from the browser (CORS).
