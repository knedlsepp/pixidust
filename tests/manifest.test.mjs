// Tests for the pixi.toml / pyproject.toml reader in index.html.
// Run with: node --test (Node 18 or newer)
//
// index.html has no build step, so this test cuts the manifest section out of the page's
// script and evaluates it on its own. Each fixture in tests/fixtures/*.toml has a matching
// *.expected.json listing, per environment, the dependencies that count as direct.

import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync, readdirSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { dirname, join } from "node:path";

const here = dirname(fileURLToPath(import.meta.url));
const fixtures = join(here, "fixtures");

function loadManifestReader() {
  const html = readFileSync(join(here, "..", "index.html"), "utf8");
  const start = html.lastIndexOf("/*", html.indexOf(" * Reading pixi.toml"));
  const end = html.indexOf("function buildMapTable");
  assert.ok(start > 0 && end > start, "manifest section not found in index.html");
  const code = html.slice(start, end);
  const stub = () => ({});
  return new Function("$", "status", "render", "document",
    `${code}; return { parseManifest, directNames, use: (m) => { MANIFEST = m; } };`)(stub, () => {}, () => {}, {});
}

const reader = loadManifestReader();

for (const file of readdirSync(fixtures).filter((f) => f.endsWith(".toml"))) {
  const expected = JSON.parse(readFileSync(join(fixtures, file.replace(/\.toml$/, ".expected.json")), "utf8"));
  test(`direct dependencies per environment: ${file}`, () => {
    reader.use(reader.parseManifest(readFileSync(join(fixtures, file), "utf8")));
    for (const [env, names] of Object.entries(expected)) {
      assert.deepEqual([...reader.directNames(env)].sort(), [...names].sort(), `environment "${env}"`);
    }
  });
}

test("non-default environments do not fall back to the default feature only", () => {
  reader.use(reader.parseManifest(`
[dependencies]
python = "*"

[feature.dev.dependencies]
pytest = "*"

[environments]
dev = ["dev"]
lint = { features = ["dev"], no-default-feature = true }
`));
  assert.deepEqual([...reader.directNames("default")].sort(), ["python"]);
  assert.deepEqual([...reader.directNames("dev")].sort(), ["pytest", "python"]);
  assert.deepEqual([...reader.directNames("lint")].sort(), ["pytest"]);
});
