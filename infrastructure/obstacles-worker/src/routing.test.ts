import assert from "node:assert/strict";
import { ATTRIBUTION, archiveFor, parseObstaclesPath, BUILDINGS_ATTRIBUTION, buildingsArchiveFor, parseBuildingsPath } from "./routing";

assert.deepEqual(parseObstaclesPath("/obstacles/20261018/10/409/527.bin"), {
  kind: "tile",
  version: "20261018",
  z: 10,
  x: 409,
  y: 527,
});
assert.deepEqual(parseObstaclesPath("/obstacles/20261018.json"), { kind: "tilejson", version: "20261018" });
assert.equal(parseObstaclesPath("/obstacles/10/409/527.bin").kind, "invalid", "sem versão");
assert.equal(parseObstaclesPath("/obstacles/2026101/10/409/527.bin").kind, "invalid", "versão curta");
assert.equal(parseObstaclesPath("/obstacles/20261018/10/409/527.webp").kind, "invalid");
assert.equal(parseObstaclesPath("/obstacles/20261018/2/4/0.bin").kind, "invalid", "x fora da grade");
assert.equal(parseObstaclesPath("/obstacles/../terrain/11/1/1.bin").kind, "invalid");

assert.equal(archiveFor("20261018"), "obstacles-sa-z10-20261018.pmtiles");
assert.match(ATTRIBUTION, /ANEEL/);
assert.match(ATTRIBUTION, /NATS/);
assert.match(ATTRIBUTION, /DECEA\/ICA/);
assert.match(ATTRIBUTION, /DFS Deutsche Flugsicherung GmbH/);
assert.match(ATTRIBUTION, /creativecommons\.org\/licenses\/by\/4\.0/);
assert.match(ATTRIBUTION, /OpenStreetMap/);
// Prédios (spec 011)
assert.deepEqual(parseBuildingsPath("/buildings/20261207/14/6068/9295.bin"),
  { kind: "tile", version: "20261207", z: 14, x: 6068, y: 9295 });
assert.deepEqual(parseBuildingsPath("/buildings/20261207.json"), { kind: "tilejson", version: "20261207" });
assert.equal(parseBuildingsPath("/buildings/20261207/14/99999/1.bin").kind, "invalid", "x fora da grade");
assert.equal(parseBuildingsPath("/obstacles/20261207/10/1/1.bin").kind, "invalid", "rota dos obstaculos nao serve predio");
assert.equal(parseObstaclesPath("/buildings/20261207/14/1/1.bin").kind, "invalid", "rota dos predios nao serve obstaculo");
assert.equal(buildingsArchiveFor("20261207"), "buildings-br-z14-20261207.pmtiles");
assert.match(BUILDINGS_ATTRIBUTION, /Overture Maps Foundation/);
assert.match(BUILDINGS_ATTRIBUTION, /OpenStreetMap/);
console.log("routing ok");
