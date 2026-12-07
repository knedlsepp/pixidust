#!/usr/bin/env python3
"""
pixi_dust.py (pixi dust ✨) - Wie alt sind die Dependencies in einer pixi.lock wirklich?

Liest eine pixi.lock, ermittelt für jedes Paket
  * das Release-Datum der gelockten Version und
  * die neueste verfügbare Version samt Release-Datum
und zeichnet daraus einen "Hantel"-Plot (gelockt ● ─── ● neueste).

Quellen:
  * conda-Pakete: Zeitstempel aus der pixi.lock selbst, neueste Version aus
    <channel>/<subdir>/current_repodata.json (einmal pro Tag gecacht).
    Fehlt ein Zeitstempel in der Lock-Datei, wird api.anaconda.org gefragt.
  * PyPI-Pakete: https://pypi.org/pypi/<name>/json

Beispiele:
  python pixi_dust.py pixi.lock
  python pixi_dust.py pixi.lock -e dev -p linux-64 -o alter.png
  python pixi_dust.py pixi.lock --only-outdated --top 40 --csv alter.csv
  python pixi_dust.py pixi.lock --manifest pixi.toml --direct-only

Abhängigkeiten: pyyaml, requests, matplotlib, packaging (Python < 3.11 zusätzlich tomli)
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import platform as _platform
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

import requests
import yaml
from packaging.version import InvalidVersion, Version

CACHE_DIR = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / "pixi-dust"
CACHE_TTL = 24 * 3600
SESSION = requests.Session()
SESSION.headers["User-Agent"] = "pixi-dust/1.0"


# --------------------------------------------------------------------------- #
# Datenmodell
# --------------------------------------------------------------------------- #
@dataclass
class Dep:
    name: str
    version: str
    kind: str                      # "conda" | "pypi"
    url: str
    channel: str | None = None     # conda: Basis-URL des Channels (laut Lockdatei)
    upstream: str | None = None    # conda: Referenz-Channel für "neueste Version"
    subdir: str | None = None      # conda: linux-64, noarch, ...
    locked_date: datetime | None = None
    latest_version: str | None = None
    latest_date: datetime | None = None
    note: str = ""
    direct: bool | None = None     # laut pixi.toml/pyproject.toml direkt deklariert (None = kein Manifest)

    @property
    def age_days(self) -> float | None:
        if not self.locked_date:
            return None
        return (datetime.now(timezone.utc) - self.locked_date).total_seconds() / 86400

    @property
    def lag_days(self) -> float | None:
        """Wie viel älter die gelockte Version als die neueste ist."""
        if not (self.locked_date and self.latest_date):
            return None
        return max(0.0, (self.latest_date - self.locked_date).total_seconds() / 86400)

    @property
    def outdated(self) -> bool:
        return bool(self.latest_version) and norm_ver(self.latest_version) != norm_ver(self.version)


# --------------------------------------------------------------------------- #
# Hilfsfunktionen
# --------------------------------------------------------------------------- #
def ts_to_dt(ts) -> datetime | None:
    if ts in (None, "", 0):
        return None
    ts = float(ts)
    if ts > 1e11:          # Millisekunden
        ts /= 1000
    return datetime.fromtimestamp(ts, tz=timezone.utc)


def iso_to_dt(s: str | None) -> datetime | None:
    if not s:
        return None
    s = s.replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def norm_ver(v: str) -> str:
    try:
        return str(Version(v))
    except InvalidVersion:
        return v.strip().lower()


def ver_key(v: str):
    """Sortierschlüssel, der auch mit nicht-PEP440-conda-Versionen klarkommt."""
    try:
        return (1, Version(v), ())
    except InvalidVersion:
        parts = tuple((0, int(p)) if p.isdigit() else (-1, p) for p in re.split(r"[._\-+]", v))
        return (0, Version("0"), parts)


def cached_get_json(url: str, cache_name: str, ttl: int = CACHE_TTL):
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    path = CACHE_DIR / cache_name
    if path.exists() and time.time() - path.stat().st_mtime < ttl:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    r = SESSION.get(url, timeout=300)
    if r.status_code == 404:
        return None
    r.raise_for_status()
    data = r.json()
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f)
    return data


def split_conda_filename(url: str):
    """https://.../conda-forge/linux-64/numpy-1.26.4-py312h...conda
       -> (channel_url, subdir, name, version)"""
    p = urlparse(url)
    parts = p.path.rstrip("/").split("/")
    fname = parts[-1]
    subdir = parts[-2] if len(parts) >= 2 else None
    channel = f"{p.scheme}://{p.netloc}" + "/".join(parts[:-2])
    stem = re.sub(r"(\.tar\.bz2|\.conda)$", "", fname)
    try:
        name, version, _build = stem.rsplit("-", 2)
    except ValueError:
        name, version = stem, ""
    return channel, subdir, name, version


def normalize_channel(channel: str) -> str:
    """prefix.dev-Spiegel von conda-forge & Co. auf conda.anaconda.org abbilden."""
    p = urlparse(channel)
    if p.netloc in ("prefix.dev", "repo.prefix.dev", "fast.prefix.dev"):
        return "https://conda.anaconda.org" + p.path
    return channel.rstrip("/")


KNOWN_UPSTREAM = {
    "conda-forge": "https://conda.anaconda.org/conda-forge",
    "bioconda": "https://conda.anaconda.org/bioconda",
    "pytorch": "https://conda.anaconda.org/pytorch",
    "nvidia": "https://conda.anaconda.org/nvidia",
    "robostack": "https://conda.anaconda.org/robostack",
    "robostack-staging": "https://conda.anaconda.org/robostack-staging",
    "main": "https://repo.anaconda.com/pkgs/main",
    "free": "https://repo.anaconda.com/pkgs/free",
    "r": "https://repo.anaconda.com/pkgs/r",
}
DEFAULT_UPSTREAM = KNOWN_UPSTREAM["conda-forge"]


def resolve_upstream(channel: str, channel_map: dict[str, str], use_lock: bool) -> str:
    """Welcher Channel gilt als Referenz für "neueste Version"?"""
    ch = channel.rstrip("/")
    if use_lock:
        return ch
    for src, dst in channel_map.items():            # explizite Zuordnung (Präfix-Match)
        if ch.startswith(src.rstrip("/")):
            return dst.rstrip("/")
    if urlparse(ch).netloc in ("conda.anaconda.org", "repo.anaconda.com"):
        return ch                                   # ist schon das Original
    # Mirror: anhand des Namens erraten (…/conda-forge, …/conda-forge-remote, …/bioconda-mirror)
    segs = [x for x in urlparse(ch).path.lower().split("/") if x]
    for seg in reversed(segs):
        for name in sorted(KNOWN_UPSTREAM, key=len, reverse=True):
            if seg == name or seg.startswith(name + "-") or seg.startswith(name + "_") \
                    or seg.endswith("-" + name) or seg.endswith("_" + name):
                return KNOWN_UPSTREAM[name]
    return DEFAULT_UPSTREAM


# --------------------------------------------------------------------------- #
# pixi.lock einlesen
# --------------------------------------------------------------------------- #
def host_platform() -> str:
    sysname = sys.platform
    m = _platform.machine().lower()
    arm = m in ("arm64", "aarch64")
    if sysname.startswith("linux"):
        return "linux-aarch64" if arm else "linux-64"
    if sysname == "darwin":
        return "osx-arm64" if arm else "osx-64"
    if sysname.startswith("win"):
        return "win-arm64" if arm else "win-64"
    return "linux-64"


def entry_url(e: dict) -> tuple[str | None, str | None]:
    if "conda" in e:
        return "conda", e["conda"]
    if "pypi" in e:
        return "pypi", e["pypi"]
    if "url" in e:                      # Lock-Format v4
        return e.get("kind", "conda"), e["url"]
    return None, None


def parse_lock(path: Path, env: str, plat: str | None) -> tuple[list[Dep], str]:
    with open(path, encoding="utf-8") as f:
        lock = yaml.safe_load(f)

    envs = lock.get("environments", {})
    if env not in envs:
        sys.exit(f"Environment '{env}' nicht gefunden. Vorhanden: {', '.join(envs)}")
    per_plat = envs[env].get("packages", {})
    if not per_plat:
        sys.exit(f"Environment '{env}' hat keine Pakete.")
    if plat is None:
        plat = host_platform() if host_platform() in per_plat else next(iter(per_plat))
    if plat not in per_plat:
        sys.exit(f"Plattform '{plat}' nicht im Environment. Vorhanden: {', '.join(per_plat)}")

    wanted = {entry_url(r)[1] for r in per_plat[plat]}
    chans = envs[env].get("channels", [])
    default_channel = None
    if chans:
        c0 = chans[0]["url"] if isinstance(chans[0], dict) else str(chans[0])
        default_channel = c0 if c0.startswith("http") else f"https://conda.anaconda.org/{c0}"
    deps: list[Dep] = []
    seen = set()
    for e in lock.get("packages", []):
        kind, url = entry_url(e)
        if url not in wanted or url in seen:
            continue
        seen.add(url)
        if kind == "conda":
            full = url
            if not url.startswith(("http://", "https://")):
                if re.search(r"\.(conda|tar\.bz2)$", url) and default_channel:
                    # nur Dateiname/relativer Pfad -> mit erstem Channel der Umgebung ergänzen
                    rel = url if "/" in url else f"{e.get('subdir', plat)}/{url}"
                    full = default_channel.rstrip("/") + "/" + rel.lstrip("./")
                else:
                    deps.append(Dep(e.get("name", url), str(e.get("version", "?")), "conda", url,
                                    note="lokales/Source-Paket"))
                    continue
            channel, subdir, fname_name, fname_ver = split_conda_filename(full)
            deps.append(Dep(
                name=e.get("name", fname_name),
                version=str(e.get("version", fname_ver)),
                kind="conda", url=url,
                channel=normalize_channel(channel),
                subdir=e.get("subdir", subdir),
                locked_date=ts_to_dt(e.get("timestamp")),
            ))
        elif kind == "pypi":
            name = e.get("name") or Path(urlparse(url).path).name.split("-")[0]
            d = Dep(name=name, version=str(e.get("version", "?")), kind="pypi", url=url)
            if not url.startswith("http") or "files.pythonhosted.org" not in url and "pypi" not in url:
                d.note = "Mirror/lokal/git – per Name auf pypi.org nachgeschlagen"
            deps.append(d)
    return deps, plat


# --------------------------------------------------------------------------- #
# Manifest (pixi.toml / pyproject.toml): direkte Dependencies
# --------------------------------------------------------------------------- #
DEP_TABLES = ("dependencies", "pypi-dependencies", "host-dependencies",
              "build-dependencies", "run-dependencies")


def norm_name(n: str) -> str:
    return re.sub(r"[-_.]+", "-", n.strip().lower())


def pep508_name(s: str) -> str | None:
    m = re.match(r"\s*([A-Za-z0-9][A-Za-z0-9._-]*)", s)
    return m.group(1) if m else None


def _dep_names(table: dict) -> set[str]:
    """Namen aus allen Dependency-Tabellen eines Features (inkl. target.<plattform>)."""
    names = set()
    for key in DEP_TABLES:
        names |= {norm_name(n) for n in table.get(key, {}) or {}}
    for tgt in (table.get("target") or {}).values():
        for key in DEP_TABLES:
            names |= {norm_name(n) for n in tgt.get(key, {}) or {}}
    return names


def parse_manifest(path: Path) -> tuple[dict[str, set[str]], dict[str, tuple[list[str], bool]]]:
    """-> ({feature: {namen}}, {environment: (features, no_default_feature)})"""
    try:
        import tomllib
    except ModuleNotFoundError:            # Python < 3.11
        import tomli as tomllib
    with open(path, "rb") as f:
        data = tomllib.load(f)
    pixi = data.get("tool", {}).get("pixi", {}) if path.name == "pyproject.toml" else data
    features: dict[str, set[str]] = {"default": _dep_names(pixi) | _dep_names(pixi.get("package", {}))}
    project = data.get("project", {}) if path.name == "pyproject.toml" else {}
    features["default"] |= {norm_name(n) for n in map(pep508_name, project.get("dependencies", [])) if n}
    groups = {**project.get("optional-dependencies", {}), **data.get("dependency-groups", {})}
    for g, reqs in groups.items():
        features.setdefault(g, set()).update(
            norm_name(n) for n in (pep508_name(r) for r in reqs if isinstance(r, str)) if n)
    for name, feat in (pixi.get("feature") or {}).items():
        features.setdefault(name, set()).update(_dep_names(feat))
    envs = {}
    for name, e in (pixi.get("environments") or {}).items():
        if isinstance(e, list):
            envs[name] = (e, False)
        else:
            envs[name] = (e.get("features", []), bool(e.get("no-default-feature", False)))
    return features, envs


def direct_names(manifest, env: str) -> set[str]:
    features, envs = manifest
    if env in envs:
        feats, no_default = envs[env]
        use = ([] if no_default else ["default"]) + list(feats)
    elif env == "default":
        use = ["default"]
    elif env in features:
        use = ["default", env]
    else:
        use = list(features)
    return set().union(*(features.get(f, set()) for f in use))


def find_manifest(lockfile: Path) -> Path | None:
    for name in ("pixi.toml", "pyproject.toml"):
        p = lockfile.parent / name
        if p.exists() and (name == "pixi.toml" or "[tool.pixi" in p.read_text(encoding="utf-8")):
            return p
    return None


# --------------------------------------------------------------------------- #
# Neueste Versionen nachschlagen
# --------------------------------------------------------------------------- #
def channel_latest_index(channel: str, subdir: str) -> dict[str, tuple[str, datetime | None]]:
    """name -> (neueste Version, frühester Zeitstempel dieser Version) aus current_repodata."""
    safe = re.sub(r"[^A-Za-z0-9]+", "_", f"{channel}_{subdir}")
    print(f"  lade {channel}/{subdir}/current_repodata.json …", file=sys.stderr)
    data = cached_get_json(f"{channel}/{subdir}/current_repodata.json", f"{safe}.json")
    if data is None:
        print(f"  ! kein current_repodata.json für {channel}/{subdir}", file=sys.stderr)
        return {}
    best: dict[str, tuple[str, datetime | None]] = {}
    for section in ("packages", "packages.conda"):
        for rec in data.get(section, {}).values():
            n, v = rec["name"], rec["version"]
            t = ts_to_dt(rec.get("timestamp"))
            cur = best.get(n)
            if cur is None or ver_key(v) > ver_key(cur[0]):
                best[n] = (v, t)
            elif norm_ver(v) == norm_ver(cur[0]) and t and (cur[1] is None or t < cur[1]):
                best[n] = (v, t)
    return best


def anaconda_versions(channel: str, name: str):
    """api.anaconda.org: (neueste Version, {version: erstes Upload-Datum}) oder None."""
    ch = urlparse(channel).path.strip("/").split("/")[-1] or "conda-forge"
    try:
        data = cached_get_json(f"https://api.anaconda.org/package/{ch}/{name}",
                               f"anaconda_{ch}_{name}.json")
    except (requests.RequestException, ValueError) as exc:
        print(f"  ! api.anaconda.org {ch}/{name}: {exc}", file=sys.stderr)
        return None
    if not data:
        return None
    dates: dict[str, datetime] = {}
    for f in data.get("files", []):
        if "main" not in f.get("labels", ["main"]):
            continue
        dt = ts_to_dt(f.get("attrs", {}).get("timestamp")) or iso_to_dt(f.get("upload_time"))
        v = f.get("version")
        if v and dt and (v not in dates or dt < dates[v]):
            dates[v] = dt
    latest = data.get("latest_version")
    if dates and (not latest or latest not in dates):
        latest = max(dates, key=ver_key)
    return latest, dates


def fill_conda(deps: list[Dep], channel_map: dict[str, str] | None = None, use_lock: bool = False) -> None:
    conda = [d for d in deps if d.kind == "conda" and d.channel]
    for d in conda:
        d.upstream = resolve_upstream(d.channel, channel_map or {}, use_lock)
    print("  conda-Channels (Lockdatei → Referenz für neueste Version):", file=sys.stderr)
    for lock_ch, up in sorted({(d.channel, d.upstream) for d in conda}):
        print(f"    {lock_ch}  →  {up}", file=sys.stderr)

    # 1) schnell: current_repodata.json pro Channel/Subdir
    indexes: dict[tuple[str, str], dict] = {}
    for ch, sd in sorted({(d.upstream, s) for d in conda for s in (d.subdir, "noarch") if s}):
        try:
            indexes[(ch, sd)] = channel_latest_index(ch, sd)
            print(f"    {ch}/{sd}: {len(indexes[(ch, sd)])} Pakete im Index", file=sys.stderr)
        except (requests.RequestException, ValueError, OSError) as exc:
            print(f"  ! {ch}/{sd}: {exc}", file=sys.stderr)
            indexes[(ch, sd)] = {}

    for d in conda:
        candidates = [indexes.get((d.upstream, s), {}).get(d.name) for s in (d.subdir, "noarch")]
        candidates = [c for c in candidates if c]
        if candidates:
            d.latest_version, d.latest_date = max(candidates, key=lambda c: ver_key(c[0]))

    # 2) Fallback pro Paket: api.anaconda.org (fehlende neueste Version oder fehlender Zeitstempel)
    todo = [d for d in conda if d.latest_version is None or d.locked_date is None]
    if todo:
        print(f"  {len(todo)} conda-Pakete per api.anaconda.org nachschlagen …", file=sys.stderr)
        with ThreadPoolExecutor(8) as ex:
            results = list(ex.map(lambda d: anaconda_versions(d.upstream, d.name), todo))
        for d, res in zip(todo, results):
            if not res:
                continue
            latest, dates = res
            if d.latest_version is None and latest:
                d.latest_version, d.latest_date = latest, dates.get(latest)
            if d.locked_date is None:
                d.locked_date = next((dt for v, dt in dates.items() if norm_ver(v) == norm_ver(d.version)), None)

    for d in conda:
        if d.locked_date is None and not d.outdated and d.latest_date:
            d.locked_date = d.latest_date          # gelockt == neueste
        if d.latest_version is None:
            d.note = d.note or "neueste Version nicht gefunden"
        elif d.locked_date is None:
            d.note = d.note or "kein Release-Datum gefunden"
        if not d.outdated and d.locked_date:
            d.latest_date = d.locked_date

    n_found = sum(1 for d in conda if d.latest_version)
    print(f"  neueste Version gefunden für {n_found}/{len(conda)} conda-Pakete", file=sys.stderr)


def pypi_info(name: str):
    try:
        return cached_get_json(f"https://pypi.org/pypi/{name}/json",
                               f"pypi_{name.lower()}.json")
    except requests.RequestException as exc:
        print(f"  ! PyPI {name}: {exc}", file=sys.stderr)
        return None


def first_upload(files: list[dict]) -> datetime | None:
    ds = [iso_to_dt(f.get("upload_time_iso_8601") or f.get("upload_time")) for f in files]
    ds = [d for d in ds if d]
    return min(ds) if ds else None


def fill_pypi(deps: list[Dep]) -> None:
    pypi = [d for d in deps if d.kind == "pypi"]
    if not pypi:
        return
    print(f"  frage PyPI nach {len(pypi)} Paketen …", file=sys.stderr)
    with ThreadPoolExecutor(8) as ex:
        infos = list(ex.map(lambda d: pypi_info(d.name), pypi))
    for d, info in zip(pypi, infos):
        if not info:
            d.note = d.note or "nicht auf PyPI gefunden"
            continue
        rel = info.get("releases", {})
        d.latest_version = info["info"]["version"]
        d.latest_date = first_upload(rel.get(d.latest_version, []))
        match = next((k for k in rel if norm_ver(k) == norm_ver(d.version)), None)
        if match:
            d.locked_date = first_upload(rel[match])


# --------------------------------------------------------------------------- #
# Plot
# --------------------------------------------------------------------------- #
LOCKED_C = "#257de0"   # gelockte Version
LATEST_C = "#f47230"   # neueste Version
CURRENT_C = "#00b894"  # bereits aktuell
INK, INK2, GRID = "#191919", "#666666", "#e6e6e6"


def fmt_age(days: float) -> str:
    if days >= 365:
        return f"{days / 365.25:.1f} J."
    if days >= 60:
        return f"{days / 30.44:.0f} Mon."
    return f"{days:.0f} T."


def plot(deps: list[Dep], out: Path, title: str) -> None:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.dates as mdates
    import matplotlib.pyplot as plt
    from matplotlib.lines import Line2D

    rows = [d for d in deps if d.locked_date]
    rows.sort(key=lambda d: d.locked_date)            # ältestes oben
    n = len(rows)
    if n == 0:
        sys.exit("Keine Pakete mit Datum – nichts zu plotten.")

    fig_h = max(3.5, 0.24 * n + 1.6)
    fig, ax = plt.subplots(figsize=(13, fig_h), dpi=130, layout="constrained")
    fig.patch.set_facecolor("white")
    now = datetime.now(timezone.utc)

    for i, d in enumerate(rows):
        y = n - 1 - i
        if d.outdated and d.latest_date:
            ax.plot([d.locked_date, d.latest_date], [y, y], color="#b3b3b3", lw=2,
                    solid_capstyle="round", zorder=1)
            ax.scatter(d.latest_date, y, s=46, color=LATEST_C, edgecolor="white", lw=1.5, zorder=3)
            ax.scatter(d.locked_date, y, s=46, color=LOCKED_C, edgecolor="white", lw=1.5, zorder=3)
        else:
            ax.scatter(d.locked_date, y, s=46, color=CURRENT_C if d.latest_version else "#999999",
                       edgecolor="white", lw=1.5, zorder=3)

    ax.set_yticks(range(n))
    ax.set_yticklabels([f"{d.name}  {d.version}" for d in reversed(rows)], fontsize=8, color=INK)
    for lbl, d in zip(ax.get_yticklabels(), reversed(rows)):
        if d.kind == "pypi":
            lbl.set_fontstyle("italic")
        if d.direct:
            lbl.set_fontweight("bold")

    # rechte Spalte: Alter + neueste Version
    right = ax.secondary_yaxis("right")
    right.set_yticks(range(n))
    labels = []
    for d in reversed(rows):
        s = f"{fmt_age(d.age_days)} alt"
        if d.outdated and d.latest_version:
            s += f"   →  {d.latest_version}"
            if d.lag_days is not None:
                s += f"  ({fmt_age(d.lag_days)} neuer)"
        elif d.latest_version:
            s += "   ✓ aktuell"
        labels.append(s)
    right.set_yticklabels(labels, fontsize=8, color=INK2)
    right.tick_params(length=0)
    right.spines["right"].set_visible(False)

    ax.axvline(now, color=INK2, lw=1, ls=(0, (3, 3)), zorder=0)
    ax.text(now, -0.65, " heute", color=INK2, fontsize=8, va="bottom")
    ax.set_ylim(-0.7, n - 0.2)
    ax.xaxis.set_major_locator(mdates.YearLocator())
    ax.xaxis.set_major_formatter(mdates.DateFormatter("%Y"))
    ax.xaxis.tick_top()
    ax.tick_params(axis="x", colors=INK2, labelsize=8, length=0)
    ax.tick_params(axis="y", length=0)
    ax.grid(axis="x", color=GRID, lw=0.8)
    ax.set_axisbelow(True)
    for s in ax.spines.values():
        s.set_visible(False)

    outdated = [d for d in rows if d.outdated]
    ages = sorted(d.age_days for d in rows)
    median = ages[len(ages) // 2]
    subtitle = (f"{n} Pakete · {len(outdated)} nicht aktuell · Median-Alter {fmt_age(median)} · "
                f"älteste: {rows[0].name} ({fmt_age(rows[0].age_days)})   —  kursiv = PyPI"
                + ("  ·  fett = direkte Dependency" if any(d.direct is not None for d in rows) else ""))
    fig.suptitle(title, x=0.01, ha="left", fontsize=13, color=INK, fontweight="bold")
    ax.set_title(subtitle, loc="left", fontsize=9, color=INK2, pad=26)

    legend = [
        Line2D([], [], marker="o", ls="", color=LOCKED_C, label="gelockte Version (Release-Datum)"),
        Line2D([], [], marker="o", ls="", color=LATEST_C, label="neueste Version"),
        Line2D([], [], marker="o", ls="", color=CURRENT_C, label="gelockt = neueste"),
    ]
    fig.legend(handles=legend, loc="outside lower left", ncol=3, frameon=False, fontsize=8,
               labelcolor=INK2)
    fig.savefig(out, bbox_inches="tight")
    print(f"Plot gespeichert: {out}", file=sys.stderr)


# --------------------------------------------------------------------------- #
# main
# --------------------------------------------------------------------------- #
def main() -> None:
    ap = argparse.ArgumentParser(description="Plottet, wie alt die Dependencies einer pixi.lock sind.")
    ap.add_argument("lockfile", type=Path, nargs="?", default=Path("pixi.lock"))
    ap.add_argument("-e", "--env", default="default", help="Environment (Standard: default)")
    ap.add_argument("-p", "--platform", help="z.B. linux-64, osx-arm64 (Standard: eigene Plattform)")
    ap.add_argument("-o", "--output", type=Path, default=Path("pixi-dust.png"),
                    help="Ausgabedatei, .png/.svg/.pdf (Standard: pixi-dust.png)")
    ap.add_argument("--csv", type=Path, help="Tabelle zusätzlich als CSV speichern")
    ap.add_argument("--only-outdated", action="store_true", help="nur Pakete mit neuerer Version zeigen")
    ap.add_argument("--top", type=int, help="nur die N ältesten Pakete zeigen")
    ap.add_argument("--pypi-only", action="store_true")
    ap.add_argument("--conda-only", action="store_true")
    ap.add_argument("--refresh", action="store_true", help="Cache ignorieren")
    ap.add_argument("-m", "--manifest", type=Path,
                    help="pixi.toml oder pyproject.toml, um direkte von transitiven Dependencies zu "
                         "unterscheiden (Standard: liegt neben der Lockdatei)")
    ap.add_argument("--no-manifest", action="store_true", help="kein Manifest verwenden")
    ap.add_argument("--direct-only", action="store_true", help="nur direkte Dependencies zeigen")
    ap.add_argument("--map", action="append", default=[], metavar="MIRROR=UPSTREAM",
                    help="Mirror-Channel einem Original zuordnen, z.B. "
                         "https://mirror.firma.at/conda/cf=conda-forge (mehrfach möglich)")
    ap.add_argument("--use-lock-channels", action="store_true",
                    help="neueste Version im Channel aus der Lockdatei (Mirror) suchen statt im Original")
    args = ap.parse_args()

    global CACHE_TTL
    if args.refresh:
        CACHE_TTL = 0

    deps, plat = parse_lock(args.lockfile, args.env, args.platform)
    manifest_path = None if args.no_manifest else (args.manifest or find_manifest(args.lockfile))
    if manifest_path:
        direct = direct_names(parse_manifest(manifest_path), args.env)
        for d in deps:
            d.direct = norm_name(d.name) in direct
        print(f"Manifest: {manifest_path} · {sum(d.direct for d in deps)} direkte Dependencies",
              file=sys.stderr)
    elif args.direct_only:
        sys.exit("--direct-only braucht eine pixi.toml/pyproject.toml (--manifest).")
    if args.direct_only:
        deps = [d for d in deps if d.direct]
    if args.pypi_only:
        deps = [d for d in deps if d.kind == "pypi"]
    if args.conda_only:
        deps = [d for d in deps if d.kind == "conda"]
    print(f"{len(deps)} Pakete in '{args.env}' / {plat}", file=sys.stderr)

    channel_map = {}
    for m in args.map:
        src, _, dst = m.partition("=")
        if not dst:
            sys.exit(f"--map erwartet MIRROR=UPSTREAM, bekam: {m}")
        channel_map[src] = KNOWN_UPSTREAM.get(dst, dst if dst.startswith("http")
                                              else f"https://conda.anaconda.org/{dst}")
    fill_conda(deps, channel_map, args.use_lock_channels)
    fill_pypi(deps)

    shown = deps
    if args.only_outdated:
        shown = [d for d in shown if d.outdated]
    shown = sorted((d for d in shown if d.locked_date), key=lambda d: d.locked_date)
    if args.top:
        shown = shown[: args.top]

    # Konsolen-Tabelle
    print(f"\n{'Paket':32} {'Typ':5} {'gelockt':>14} {'vom':>10} {'Alter':>9}   {'neueste':>14} {'vom':>10}")
    for d in shown:
        ld = d.latest_date.strftime("%Y-%m-%d") if d.latest_date else "?"
        mark = "*" if d.direct else " "
        print(f"{mark}{d.name[:31]:31} {d.kind:5} {d.version[:14]:>14} {d.locked_date:%Y-%m-%d} "
              f"{fmt_age(d.age_days):>9}   {(d.latest_version or '?')[:14]:>14} {ld:>10}"
              + ("" if d.outdated or not d.latest_version else "  ✓"))
    if manifest_path:
        print("* = direkte Dependency")
    unknown = [d for d in deps if not d.locked_date]
    if unknown:
        print(f"\nOhne Datum (nicht im Plot): " + ", ".join(f"{d.name} ({d.note or '?'})" for d in unknown))

    if args.csv:
        with open(args.csv, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(["name", "kind", "direct", "locked_version", "locked_date", "age_days",
                        "latest_version", "latest_date", "lag_days", "outdated", "note"])
            for d in deps:
                w.writerow([d.name, d.kind, "" if d.direct is None else d.direct, d.version,
                            d.locked_date.date().isoformat() if d.locked_date else "",
                            f"{d.age_days:.0f}" if d.age_days is not None else "",
                            d.latest_version or "",
                            d.latest_date.date().isoformat() if d.latest_date else "",
                            f"{d.lag_days:.0f}" if d.lag_days is not None else "",
                            d.outdated, d.note])
        print(f"CSV gespeichert: {args.csv}", file=sys.stderr)

    plot(shown, args.output, f"Dependency-Alter · {args.lockfile.name} · {args.env} / {plat}")


if __name__ == "__main__":
    main()
