// Obstáculos da visão sintética do app (spec 006; formato AOB1 da spec 389 do
// alfaero-mobile) em tiles.alfaero.com/obstacles/{versao}/{z}/{x}/{y}.bin.
// Um PMTiles por base no R2. Tile sem obstáculo devolve 204. Base que ainda
// não está no R2 devolve 503 sem cache: o app trata 404 e 204 como "sem
// obstáculo" e gravaria o vazio como base atual; 503 ele tenta de novo depois.
import {
  EtagMismatch,
  PMTiles,
  type RangeResponse,
  ResolvedValueCache,
  type Source,
} from "pmtiles";
import {
  ATTRIBUTION,
  BUILDINGS_ATTRIBUTION,
  archiveFor,
  buildingsArchiveFor,
  parseBuildingsPath,
  parseObstaclesPath,
} from "./routing";

interface Env {
  // biome-ignore lint: config name
  ALLOWED_ORIGINS?: string;
  // biome-ignore lint: config name
  BUCKET: R2Bucket;
  // biome-ignore lint: config name
  CACHE_CONTROL?: string;
  // biome-ignore lint: config name
  PUBLIC_HOSTNAME?: string;
}

class KeyNotFoundError extends Error {}

const CACHE = new ResolvedValueCache(25, undefined);

class R2Source implements Source {
  constructor(
    private env: Env,
    private key: string
  ) {}

  getKey() {
    return this.key;
  }

  async getBytes(
    offset: number,
    length: number,
    _signal?: AbortSignal,
    etag?: string
  ): Promise<RangeResponse> {
    const resp = await this.env.BUCKET.get(this.key, {
      range: { offset, length },
      onlyIf: { etagMatches: etag },
    });
    if (!resp) throw new KeyNotFoundError("Archive not found");
    const o = resp as R2ObjectBody;
    if (!o.body) throw new EtagMismatch();
    return { data: await o.arrayBuffer(), etag: o.etag };
  }
}

export default {
  async fetch(request: Request, env: Env, ctx: ExecutionContext): Promise<Response> {
    if (request.method !== "GET" && request.method !== "HEAD") {
      return new Response(undefined, { status: 405 });
    }
    const url = new URL(request.url);
    // Prédios (spec 011) e obstáculos dividem o worker: só muda o arquivo, o nome e o crédito.
    const buildings = url.pathname.startsWith("/buildings/");
    const route = buildings ? parseBuildingsPath(url.pathname) : parseObstaclesPath(url.pathname);
    const dataset = buildings ? "buildings" : "obstacles";
    if (route.kind === "invalid") return new Response("Invalid URL", { status: 404 });

    const origin = env.ALLOWED_ORIGINS?.split(",").find(
      (o) => o === "*" || o === request.headers.get("Origin")
    );
    const withCors = (r: Response) => {
      const h = new Headers(r.headers);
      if (origin) h.set("Access-Control-Allow-Origin", origin);
      h.set("Vary", "Origin");
      return new Response(r.body, { headers: h, status: r.status });
    };

    const cache = caches.default;
    const cached = await cache.match(request.url);
    if (cached) return withCors(cached);

    const respond = (body: ArrayBuffer | string | undefined, type: string | null, status: number) => {
      const h = new Headers();
      if (type) h.set("Content-Type", type);
      const cacheable = status === 200 || status === 204;
      h.set("Cache-Control", cacheable ? env.CACHE_CONTROL || "public, max-age=86400" : "no-store");
      const r = new Response(body, { headers: h, status });
      // Erro não fica preso no cache.
      if (cacheable) ctx.waitUntil(cache.put(request.url, r.clone()));
      return withCors(r);
    };

    try {
      const archive = buildings ? buildingsArchiveFor(route.version) : archiveFor(route.version);
      const p = new PMTiles(new R2Source(env, archive), CACHE);
      const h = await p.getHeader();
      if (route.kind === "tilejson") {
        const json = {
          tilejson: "3.0.0",
          name: buildings ? "Alfaero buildings" : "Alfaero obstacles",
          format: buildings ? "abd1" : "aob1",
          version: route.version,
          tiles: [
            `https://${env.PUBLIC_HOSTNAME || url.hostname}/${dataset}/${route.version}/{z}/{x}/{y}.bin`,
          ],
          minzoom: h.minZoom,
          maxzoom: h.maxZoom,
          attribution: buildings ? BUILDINGS_ATTRIBUTION : ATTRIBUTION,
        };
        return respond(JSON.stringify(json), "application/json", 200);
      }
      if (route.z < h.minZoom || route.z > h.maxZoom) {
        return respond(undefined, null, 204);
      }
      const tile = await p.getZxy(route.z, route.x, route.y);
      if (!tile) return respond(undefined, null, 204);
      return respond(tile.data, "application/octet-stream", 200);
    } catch (e) {
      if (e instanceof KeyNotFoundError) return respond("Archive not available", "text/plain", 503);
      throw e;
    }
  },
};
