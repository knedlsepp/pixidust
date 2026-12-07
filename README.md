# pixi dust ✨

Wie viel Staub liegt auf deiner `pixi.lock`? Zeigt, wie alt die Dependencies wirklich sind.

Die Web-App zeigt für jedes Paket, wann die gelockte Version erschienen ist und welche Version heute die neueste ist. Dafür zeichnet sie einen Hantel-Plot: Ein Punkt markiert die gelockte Version, der andere die neueste, die Linie dazwischen ist der Rückstand.

![Screenshot](screenshot.png)

## Benutzung

1. `index.html` öffnen (GitHub Pages, lokal per Doppelklick oder über einen beliebigen Webserver).
2. `pixi.lock` hineinziehen, auswählen oder mit Strg+V einfügen.
3. Environment und Plattform wählen, dann **Analysieren** klicken.

Danach kannst du suchen, nach Typ (conda/PyPI) filtern, nach Alter oder Rückstand sortieren und nur veraltete Pakete anzeigen. Der Plot lässt sich als SVG oder PNG speichern, die Daten als CSV.

Die Lockdatei verlässt den Browser nicht. Die App schickt nur Paketnamen an conda-forge bzw. PyPI.

## Woher die Daten kommen

| | gelockte Version (Datum) | neueste Version |
|---|---|---|
| **conda** | `timestamp` aus der pixi.lock, sonst aus der Paket-Historie | sharded repodata (CEP 16) des Original-Channels (eine kleine Datei pro Paket) |
| **PyPI** | `pypi.org/pypi/<name>/json` | ebenda |

**Mirrors:** Zeigt die Lockdatei auf einen internen Mirror, sucht die App die neueste Version trotzdem im Original-Channel, sonst würde der veraltete Stand des Mirrors als „neueste“ gelten. Welcher Channel das Original ist, errät die App aus der Mirror-URL, zum Beispiel wird `…/conda-forge-remote` zu conda-forge. Unter **Channel-Zuordnung** kannst du das anpassen. Leer lassen heißt: Es wird mit dem Mirror verglichen.

Als „neueste“ gilt die höchste stabile Version im Channel, unabhängig davon, ob sie zu deinen anderen Pins passt. Für Python ist das also zum Beispiel 3.15, auch wenn das Projekt bewusst 3.11 nutzt.

## Auf GitHub Pages veröffentlichen

```bash
git init pixi-dust && cd pixi-dust
# index.html, README.md, screenshot.png, pixi_dust.py hineinkopieren
git add . && git commit -m "pixi dust"
gh repo create pixi-dust --public --source=. --push
```

Danach unter *Settings → Pages → Build and deployment* die Option „Deploy from a branch“ wählen, dann `main` und `/ (root)`. Nach ungefähr einer Minute ist die App unter `https://<user>.github.io/pixi-dust/` erreichbar.

Es gibt keinen Build-Schritt. `index.html` ist eigenständig, die Bibliotheken sind eingebettet: [js-yaml](https://github.com/nodeca/js-yaml) 4.1.0 (MIT), [fzstd](https://github.com/101arrowz/fzstd) 0.1.1 (MIT) und [@msgpack/msgpack](https://github.com/msgpack/msgpack-javascript) 3.1.3 (ISC).

## Kommandozeile

`pixi_dust.py` macht dasselbe als Python-Skript mit matplotlib-Plot:

```bash
pip install pyyaml requests matplotlib packaging
python pixi_dust.py pixi.lock -o alter.png --csv alter.csv
python pixi_dust.py pixi.lock --map https://mirror.firma.at/conda/cf=conda-forge --only-outdated
```

## Voraussetzungen

Der Browser muss `conda.anaconda.org` und `pypi.org` erreichen können. Beide erlauben Abfragen direkt aus dem Browser (CORS).
