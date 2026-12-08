#!/usr/bin/env python3
"""Rotina da carta REA a cada ciclo AIRAC, no servidor da Hostinger (spec 012, fase 2).

Cada execucao (cron a cada 3 h):
 1. trava; confere disco;
 2. le a lista oficial de cartas REA do AISWEB (Cartas > Visuais, todas as vigencias);
 3. compara com o estado: carta nova ou com (amdt, efetivacao) diferente vira trabalho;
 4. gera a parte da carta (GeoTIFF do GeoAISWEB se for desta emenda, senao o GeoPDF do AISWEB),
    junta com as outras partes, confere contra a publicada e deixa pronta;
 5. publica a partir da efetivacao (00:00Z), uma vez por emenda: servidor com volta automatica, S3 com nome
    novo, Remote Config (versao + 1, file_name novo, ?v= na URL online), aviso;
 6. uma vez por dia, avisa quais cartas em vigor estao com os corredores atrasados no WFS do DECEA.
Nada e publicado se algo falhar; a versao no ar continua e o Discord recebe a etapa e o erro.

Uso: python3 rea_airac.py [--dry-run] [--now ISO]
     python3 rea_airac.py --seed <file_name publicado no S3>   (uma vez, estado inicial)
"""
import datetime as dt
import hashlib
import html as htmllib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import time
import unicodedata
import urllib.request

BUILD = os.environ.get("REA_BUILD", "/opt/rea-build")
HERE = os.path.dirname(os.path.abspath(__file__))
STATE_DIR = os.path.join(BUILD, "airac", "state")
STATE_FILE = os.path.join(STATE_DIR, "charts.json")
LOG_DIR = os.path.join(BUILD, "airac", "log")
PARTS = os.path.join(BUILD, "tmp", "g2t_parts")
PARTS_OLD = os.path.join(BUILD, "tmp", "g2t_parts_old")
WORK = os.path.join(BUILD, "tmp", "airac")
OUT = os.path.join(BUILD, "out")

UUID = "9fd58876-dfa6-4e8b-927a-98155cb31258"
MBTILES_DIR = "/opt/alfaero-tileserver/mbtiles"
SERVED = os.path.join(MBTILES_DIR, f"{UUID}.mbtiles")
BUCKET = "alfaero"
DISTRIBUTION = "E2N82UK4937317"
TOPIC_DISCORD = "arn:aws:sns:us-east-1:954222311704:alfaero-discord-alertas"
TOPIC_EMAIL = "arn:aws:sns:us-east-1:954222311704:ec2-alertas"
BACKOFFICE = "alfaero-backoffice-alfaero-1"
ONLINE_URL = f"https://raster.alfaero.com/data/{UUID}/{{z}}/{{x}}/{{y}}.webp?v={{v}}"

AISWEB_LIST = "https://aisweb.decea.mil.br/?i=cartas&p=visuais"
AISWEB = "https://aisweb.decea.mil.br"
GEOTIFFS = "https://geoaisweb.decea.mil.br/src/geotiffs"
WFS = ("https://geoaisweb.decea.mil.br/geoserver/wfs?service=WFS&version=2.0.0&request=GetFeature"
       "&typeNames=ICA:CV_REA_BR_COMPLETO&outputFormat=application/json&srsName=EPSG:4326")
UA = "Mozilla/5.0 (X11; Linux x86_64) AlfaeroREA/1.0"

GDAL = "ghcr.io/osgeo/gdal:ubuntu-full-latest"
PY = "rea-py"   # python:3.12-slim + pillow (construida por ensure_images)
DOCKER_LIMITS = ["--cpus=2", "--memory=6g"]
MIN_FREE_GB = 15
MIN_ROWS = 20
PDF_DPI = 300


class StepError(RuntimeError):
    def __init__(self, step, msg):
        super().__init__(f"{step}: {msg}")
        self.step = step


# ---------------------------------------------------------------- lista oficial

ROW = re.compile(r'<tr><td data-order="REA">REA</td>(.*?)</tr>', re.S)
TD = re.compile(r'<td data-order="([^"]*)"')
PDF = re.compile(r'href="(/cartas/visuais/rea/[^"]+\.pdf)"', re.I)


def parse_rea(html):
    """Linhas REA da pagina de cartas visuais: aic, nome, amdt, publicacao, efetivacao, pdf."""
    out = []
    for body in ROW.findall(html):
        tds = [htmllib.unescape(v) for v in TD.findall(body)]
        link = PDF.search(body)
        if len(tds) < 5 or not link:
            continue
        aic, name, _, pub, eff = tds[:5]
        amdt = re.search(r'data-search="([^"]*)"', body)
        out.append({
            "aic": aic.strip(), "name": name.strip(), "amdt": amdt.group(1) if amdt else "",
            "published": pub.replace("/", "-"), "effective": eff.replace("/", "-"), "pdf": link.group(1),
            "key": city_key(name),
        })
    return out


def ascii_upper(s):
    return unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode().upper()


def city_key(name):
    """Cidade da carta, estavel entre emendas: 'CCV REA XM-MACEIÓ' -> 'MACEIO', 'TMA Londrina' -> 'LONDRINA'."""
    s = ascii_upper(name)
    s = re.sub(r"\b(CCV|REA|TMA|CTR)\b", " ", s)
    s = s.strip()
    if "-" in s:
        s = s.split("-", 1)[1]
    else:
        parts = s.split()
        if len(parts) > 1 and re.fullmatch(r"[A-Z]{1,2}\d?", parts[0]):
            s = " ".join(parts[1:])
    return re.sub(r"\s+", " ", re.sub(r"[^A-Z ]", " ", s)).strip()


def chart_code(name):
    m = re.search(r"\b([A-Z]{2}\d?)[- ]", ascii_upper(name).replace("CCV REA ", "").replace("CCV ", ""))
    return m.group(1) if m else "XX"


def new_part_name(row):
    return f"CCV_REA_{chart_code(row['name'])}_{row['key'].replace(' ', '_')}"


# Cartas no ar em 08/12/2026 (spec 012): parte em tmp/g2t_parts e GeoTIFF no GeoAISWEB (None = so GeoPDF).
SEED_PARTS = {
    "TABATINGA": "CCV_REA_WA_TABATINGA", "BRASILIA": "CCV_REA_WR_BRASILIA", "MACAPA": "CCV_REA_XK_MACAPA",
    "PARINTINS": "CCV_REA_PI-PARINTINS", "VITORIA": "CCV_REA_XR_VITORIA", "FLORIANOPOLIS": "CCV_REA_XF_FLORIANOPOLIS",
    "SANTAREM": "CCV_REA_WX_SANTAREM", "SALVADOR": "CCV_REA_XS_SALVADOR", "CAMPO GRANDE": "CCV_REA_WG_CAMPO_GRANDE",
    "NATAL": "CCV_REA_XT_NATAL", "SAO LUIS": "CCV_REA_WS_SAO_LUIS", "PORTO ALEGRE": "CCV_REA_WP_PORTO_ALEGRE",
    "MANAUS": "CCV_REA_WN2_MANAUS", "BELEM": "CCV_REA_WB_BELEM", "CUIABA": "CCV_REA_CY_CUIABA",
    "FORTALEZA": "CCV_REA_WZ_FORTALEZA", "PORTO SEGURO": "CCV_REA_WK_PORTO_SEGURO", "RECIFE": "CCV_REA_WF_RECIFE",
    "MACEIO": "CCV_REA_XM_MACEIO", "RIO DE JANEIRO": "CCV_REA_WJ1_RIO_DE_JANEIRO",
    "SAO PAULO": "CCV_REA_XP1_SAO_PAULO", "BELO HORIZONTE": "CCV_REA_WH_BELO_HORIZONTE",
    "ANAPOLIS": "CCV_REA_XN-ANAPOLIS", "LONDRINA": "REA_LONDRINA", "CURITIBA": "REA_CURITIBA",
    "RIBEIRAO PRETO": "REA_RIBEIRAO_PRETO",
}
SEED_NO_TIF = {"MACEIO"}


def seed_state(rows, published_file, served_sha):
    """Estado inicial: todas as cartas da lista ja geradas e publicadas como estao hoje."""
    keys = {r["key"] for r in rows}
    if keys != set(SEED_PARTS):
        raise SystemExit(f"lista do AISWEB difere do mapa de partes: {sorted(keys ^ set(SEED_PARTS))}")
    charts = {}
    for r in rows:
        part = SEED_PARTS[r["key"]]
        charts[r["key"]] = {"part": part, "tif": None if r["key"] in SEED_NO_TIF else part,
                            "built": edition(r), "published": edition(r), "name": r["name"], "aic": r["aic"]}
    return {"charts": charts, "published_file": published_file, "served_sha256": served_sha,
            "data_overrides": {}}


# ---------------------------------------------------------------- estado

def load_state():
    with open(STATE_FILE, encoding="utf-8") as f:
        return json.load(f)


def save_state(state):
    tmp = STATE_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=1, sort_keys=True)
    os.replace(tmp, STATE_FILE)


def edition(row):
    return f"{row['amdt']}|{row['effective']}"


def pending(rows, state):
    """Cartas da lista cuja emenda ainda nao foi gerada. Devolve (trabalhos, cartas que sumiram da lista)."""
    charts = state["charts"]
    jobs = [r for r in rows if charts.get(r["key"], {}).get("built") != edition(r)]
    listed = {r["key"] for r in rows}
    gone = sorted(k for k in charts if k not in listed)
    return jobs, gone


def next_group(jobs):
    """Trabalhos da efetivacao mais proxima (publicados juntos)."""
    if not jobs:
        return []
    first = min(j["effective"] for j in jobs)
    return [j for j in jobs if j["effective"] == first]


def effective_at(day):
    return dt.datetime.fromisoformat(day).replace(tzinfo=dt.timezone.utc)


# ---------------------------------------------------------------- rede

def http(url, method="GET", timeout=120, tries=3):
    last = None
    for i in range(tries):
        try:
            req = urllib.request.Request(url, method=method, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.status, dict(r.headers), (r.read() if method == "GET" else b"")
        except urllib.error.HTTPError as e:
            if e.code < 500 and e.code != 429:
                return e.code, dict(e.headers or {}), b""
            last = e
        except Exception as e:  # noqa: BLE001 - rede: tenta de novo
            last = e
        time.sleep(5 * (i + 1))
    raise last


def download(url, path):
    tmp = path + ".part"
    cmd = ["curl", "-sS", "-f", "-L", "--retry", "3", "--retry-delay", "10", "-A", UA, "-m", "1800", "-o", tmp, url]
    run("download", cmd, timeout=1900)
    os.replace(tmp, path)


def choose_source(row, entry):
    """GeoTIFF do GeoAISWEB se ele for desta emenda (Last-Modified >= publicacao), senao o GeoPDF."""
    tif = entry.get("tif")
    if tif:
        status, headers, _ = http(f"{GEOTIFFS}/{tif}.tif", method="HEAD", timeout=60)
        if status == 200:
            lm = headers.get("Last-Modified") or headers.get("last-modified")
            if lm:
                when = dt.datetime.strptime(lm, "%a, %d %b %Y %H:%M:%S GMT").date()
                if when >= dt.date.fromisoformat(row["published"]):
                    return "tif", f"{GEOTIFFS}/{tif}.tif"
    return "pdf", AISWEB + row["pdf"]


# ---------------------------------------------------------------- execucao

def run(step, cmd, timeout=7200, input_bytes=None):
    r = subprocess.run(cmd, capture_output=True, timeout=timeout, input=input_bytes)
    out = r.stdout.decode("utf-8", "replace")
    if r.returncode != 0:
        raise StepError(step, (r.stderr.decode("utf-8", "replace") or out).strip()[-800:])
    return out


def docker(step, image, script, timeout=7200):
    return run(step, ["docker", "run", "--rm", *DOCKER_LIMITS, "-v", f"{BUILD}:{BUILD}",
                      "-v", f"{MBTILES_DIR}:{MBTILES_DIR}:ro", "-w", BUILD, image, "bash", "-ec", script], timeout)


def ensure_images():
    probe = subprocess.run(["docker", "image", "inspect", PY], capture_output=True)
    if probe.returncode != 0:
        run("imagem python", ["docker", "build", "-q", "-t", PY, "-"],
            input_bytes=b"FROM python:3.12-slim\nRUN pip install -q pillow\n", timeout=900)


def native_zoom_script(src):
    return (f'res=$(gdalinfo "{src}" | grep -m1 "Pixel Size" | sed -E "s/.*\\(([0-9.]+),.*/\\1/"); '
            'nz=$(awk -v r="$res" "BEGIN{z=int(log(40075017/(512*r))/log(2)); print z}"); '
            '[ "$nz" -gt 13 ] && nz=13; [ "$nz" -lt 8 ] && nz=8; echo $nz')


def build_part(row, entry, log):
    """Gera WORK/<chave>/<PARTE> (saida do gdal2tiles) e devolve o caminho."""
    part = entry["part"]
    wdir = os.path.join(WORK, row["key"].replace(" ", "_"))
    shutil.rmtree(wdir, ignore_errors=True)
    os.makedirs(wdir)
    kind, url = choose_source(row, entry)
    src = os.path.join(wdir, "fonte." + kind)
    log(f"{row['key']}: fonte {kind} {url}")
    download(url, src)
    reproj = os.path.join(wdir, "reproj.tif")
    if kind == "pdf":
        page = os.path.join(wdir, "pagina.tif")
        docker("render do GeoPDF", GDAL,
               f'gdal_translate -q --config GDAL_PDF_DPI {PDF_DPI} -co COMPRESS=DEFLATE -co TILED=YES '
               f'-co BIGTIFF=YES "{src}" "{page}"')
        frame = json.loads(docker("moldura", GDAL, f'python3 "{HERE}/rea_frame.py" "{page}"').strip().splitlines()[-1])
        log(f"{row['key']}: moldura {frame}")
        crop = os.path.join(wdir, "recorte.tif")
        docker("recorte", GDAL,
               f'gdal_translate -q -srcwin {frame["x"]} {frame["y"]} {frame["w"]} {frame["h"]} '
               f'-co COMPRESS=DEFLATE -co TILED=YES "{page}" "{crop}"')
        src = crop
    docker("warp", GDAL,
           f'if gdalinfo "{src}" | grep -q "ColorInterp=Alpha"; then a=""; else a="-dstalpha"; fi; '
           f'gdalwarp -q -t_srs EPSG:3857 -r lanczos -multi -wo NUM_THREADS=2 $a '
           f'-co COMPRESS=DEFLATE -co TILED=YES "{src}" "{reproj}"')
    out = os.path.join(wdir, part)
    nz = docker("zoom nativo", GDAL, native_zoom_script(reproj)).strip().splitlines()[-1]
    docker("gdal2tiles", GDAL,
           f'gdal2tiles.py --profile=mercator --zoom=1-{nz} --resampling=average --tilesize=512 '
           f'--tiledriver=WEBP --webp-quality=90 --processes=2 "{reproj}" "{out}" >/dev/null')
    log(f"{row['key']}: parte {part} z1-{nz}")
    return out, kind


def stage(group, state, log, today):
    """Gera as partes do grupo, junta, confere. Devolve o registro da edicao pronta (sem publicar)."""
    new_parts = {}
    sources = {}
    for row in group:
        entry = state["charts"].setdefault(row["key"], {"part": new_part_name(row), "tif": None})
        new_parts[entry["part"]], sources[row["key"]] = build_part(row, entry, log)
    dirs = [os.path.join(PARTS, p) for p in sorted(os.listdir(PARTS)) if p not in new_parts]
    dirs += list(new_parts.values())
    tag = group[0]["effective"].replace("-", "")
    out = os.path.join(OUT, f"REA_{tag}.mbtiles")
    docker("merge", PY, f'python3 "{HERE}/rea_merge.py" "{out}" ' + " ".join(f'"{d}"' for d in dirs))
    pairs = " ".join(f'"{new}:{os.path.join(PARTS, p)}"' for p, new in new_parts.items())
    res = json.loads(docker("conferencia", PY,
                            f'python3 "{HERE}/rea_check.py" "{out}" "{SERVED}" {pairs}').strip().splitlines()[-1])
    if not res["ok"]:
        raise StepError("conferencia", "; ".join(res["problems"]))
    return {"file": out, "sha256": sha256(out), "effective": group[0]["effective"], "tag": tag,
            "charts": {r["key"]: edition(r) for r in group}, "parts": new_parts, "sources": sources,
            "check": res, "built_at": today.isoformat(timespec="seconds")}


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(8 << 20), b""):
            h.update(b)
    return h.hexdigest()


# ---------------------------------------------------------------- publicacao

def aws(step, args, timeout=3600):
    return run(step, ["aws", "--profile", "alfaero-rea", "--region", "us-east-1", *args], timeout)


def probe(path, parts):
    """Um tile da carta nova no maior zoom, (z, x, y_xyz, sha do tile no arquivo)."""
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        for pdir in parts.values():
            zs = sorted((int(z) for z in os.listdir(pdir) if z.isdigit()), reverse=True)
            for z in zs:
                for x in sorted(os.listdir(os.path.join(pdir, str(z)))):
                    for yf in sorted(os.listdir(os.path.join(pdir, str(z), x))):
                        if not yf.endswith(".webp"):
                            continue
                        y = int(yf[:-5])
                        row = con.execute("SELECT tile_data FROM tiles WHERE zoom_level=? AND tile_column=? "
                                          "AND tile_row=?", (z, int(x), y)).fetchone()
                        if row:
                            return z, int(x), (1 << z) - 1 - y, hashlib.sha256(row[0]).hexdigest()
    finally:
        con.close()
    raise StepError("tile de teste", "nenhum tile da carta nova no arquivo")


def publish(ready, state, log):
    local = ready["file"]
    if sha256(local) != ready["sha256"]:
        raise StepError("publicacao", "arquivo mudou depois da conferencia")
    z, x, y, tile_sha = probe(local, ready["parts"])
    prev_file = state["published_file"]
    tag = ready["tag"]
    new_file = f"{UUID}_{tag}.mbtiles"
    if new_file == prev_file:
        new_file = f"{UUID}_{tag}_{int(time.time())}.mbtiles"

    log("copia da carta em uso (S3 e servidor)")
    aws("copia S3", ["s3", "cp", "--only-show-errors", f"s3://{BUCKET}/{prev_file}",
                     f"s3://{BUCKET}/backup/rea/{tag}/{prev_file}"])
    backup_dir = os.path.join(BUILD, f"served_bak_{tag}")
    os.makedirs(backup_dir, exist_ok=True)
    shutil.copy2(SERVED, os.path.join(backup_dir, f"{UUID}.mbtiles"))

    log("troca no servidor com volta automatica")
    shutil.copyfile(local, SERVED + ".new")
    if sha256(SERVED + ".new") != ready["sha256"]:
        raise StepError("envio", "sha256 do .new diferente do conferido")
    os.replace(SERVED + ".new", SERVED)
    run("restart", ["docker", "restart", "alfaero-tileserver"], 300)
    url = f"http://127.0.0.1:8006/data/{UUID}/{z}/{x}/{y}.webp"
    healthy = False
    for _ in range(30):
        st = subprocess.run(["docker", "inspect", "-f", "{{.State.Health.Status}}", "alfaero-tileserver"],
                            capture_output=True).stdout.decode().strip()
        code = subprocess.run(["curl", "-s", "-o", "/dev/null", "-w", "%{http_code}", url],
                              capture_output=True).stdout.decode().strip()
        if st == "healthy" and code == "200":
            healthy = True
            break
        time.sleep(4)
    if not healthy:
        shutil.copy2(os.path.join(backup_dir, f"{UUID}.mbtiles"), SERVED)
        subprocess.run(["docker", "restart", "alfaero-tileserver"], capture_output=True)
        raise StepError("troca", "servidor nao ficou saudavel; carta anterior restaurada")
    served = subprocess.run(["bash", "-c", f"curl -s --compressed {url} | sha256sum"],
                            capture_output=True).stdout.decode().split()[0]
    if served != tile_sha:
        raise StepError("tile servido", "tile servido diferente do gerado")

    log("purga do nginx")
    run("purga", ["/opt/alfaero-tileserver/purge-raster-cache.sh", "--prefix", f"/data/{UUID}"], 600)

    log(f"S3 {new_file}")
    aws("S3", ["s3", "cp", "--only-show-errors", local, f"s3://{BUCKET}/{new_file}"], 7200)
    size = int(aws("S3 head", ["s3api", "head-object", "--bucket", BUCKET, "--key", new_file,
                               "--query", "ContentLength", "--output", "text"]).strip())
    if size != os.path.getsize(local):
        raise StepError("S3", f"S3 com {size} B, gerado com {os.path.getsize(local)} B")
    aws("CloudFront", ["cloudfront", "create-invalidation", "--distribution-id", DISTRIBUTION,
                       "--paths", f"/{new_file}"])

    log("Remote Config")
    rc = remote_config(new_file, ONLINE_URL.replace("{v}", tag))
    if not rc.get("ok"):
        raise StepError("Remote Config", json.dumps(rc))
    return {"file": new_file, "rc": rc}


def remote_config(file_name, url, dry_run=False):
    req = json.dumps({"file_name": file_name, "url": url, "dry_run": dry_run}).encode()
    run("RC entrada", ["docker", "exec", "-i", BACKOFFICE, "bash", "-c", "cat > /tmp/rea_rc_req.json"],
        120, req)
    with open(os.path.join(HERE, "rc_rea.php"), "rb") as f:
        out = run("RC", ["docker", "exec", "-i", BACKOFFICE, "php", "artisan", "tinker", "--no-interaction"],
                  300, f.read())
    m = re.search(r"REA_RC_RESULT (\{.*\})", out)
    if not m:
        raise StepError("Remote Config", out.strip()[-400:])
    return json.loads(m.group(1))


def promote(ready, state, published, rows_by_key, now):
    """Depois de publicar: partes novas viram as oficiais e o estado registra a emenda."""
    os.makedirs(PARTS_OLD, exist_ok=True)
    for part, new_dir in ready["parts"].items():
        cur = os.path.join(PARTS, part)
        if os.path.isdir(cur):
            shutil.move(cur, os.path.join(PARTS_OLD, f"{part}_{ready['tag']}"))
        shutil.move(new_dir, cur)
    for key, ed in ready["charts"].items():
        entry = state["charts"][key]
        entry["built"] = entry["published"] = ed
        row = rows_by_key.get(key)
        if row:
            entry["name"], entry["aic"] = row["name"], row["aic"]
    state["published_file"] = published["file"]
    state["served_sha256"] = ready["sha256"]
    state["last_published"] = now.isoformat(timespec="seconds")
    state.pop("ready", None)


# ---------------------------------------------------------------- dados atrasados no WFS

def wfs_dates():
    _, _, body = http(WFS, timeout=240)
    feats = json.loads(body.decode("utf-8"))["features"]
    out = {}
    for f in feats:
        p = f["properties"]
        key = city_key(p.get("carta_nome") or "")
        eff = str(p.get("efetivacao") or "")[:10]
        if key and eff and eff > out.get(key, ""):
            out[key] = eff
    return out


def data_lag(rows, wfs, today, overrides):
    """Cartas em vigor cujo WFS e mais antigo (ou ausente) e sem dado nosso valendo no lugar."""
    lag = []
    for r in rows:
        if r["effective"] > today.isoformat():
            continue
        have = wfs.get(r["key"])
        if have and have >= r["effective"]:
            continue
        if overrides.get(r["key"]) == r["effective"]:
            continue
        lag.append((r["key"], r["effective"], have))
    return lag


# ---------------------------------------------------------------- avisos

def notify(text, email=False):
    for topic in ([TOPIC_DISCORD, TOPIC_EMAIL] if email else [TOPIC_DISCORD]):
        subprocess.run(["aws", "--profile", "alfaero-rea", "--region", "us-east-1", "sns", "publish",
                        "--topic-arn", topic, "--subject", "Carta REA", "--message", text[:1800]],
                       capture_output=True)


# ---------------------------------------------------------------- principal

def main(argv):
    dry = "--dry-run" in argv
    now = dt.datetime.now(dt.timezone.utc)
    if "--now" in argv:
        now = dt.datetime.fromisoformat(argv[argv.index("--now") + 1])
    os.makedirs(LOG_DIR, exist_ok=True)
    os.makedirs(STATE_DIR, exist_ok=True)
    logf = open(os.path.join(LOG_DIR, "rea_airac.log"), "a", encoding="utf-8")
    if "--seed" in argv:
        if os.path.exists(STATE_FILE):
            raise SystemExit("estado ja existe; nao sobrescrevo")
        _, _, body = http(AISWEB_LIST)
        i = argv.index("--seed")
        save_state(seed_state(parse_rea(body.decode("utf-8", "replace")), argv[i + 1], sha256(SERVED)))
        print("estado semeado")
        return 0

    def log(msg):
        line = f"[{dt.datetime.now(dt.timezone.utc).isoformat(timespec='seconds')}] {msg}"
        print(line)
        logf.write(line + "\n")
        logf.flush()

    import fcntl  # so no servidor (Linux); os testes importam o modulo no Windows
    lockf = open(os.path.join(STATE_DIR, "lock"), "w")
    try:
        fcntl.flock(lockf, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        log("outra execucao em andamento; nada a fazer")
        return 0

    state = load_state()
    step = "lista do AISWEB"
    try:
        status, _, body = http(AISWEB_LIST)
        rows = parse_rea(body.decode("utf-8", "replace")) if status == 200 else []
        if len(rows) < MIN_ROWS:
            raise StepError(step, f"so {len(rows)} carta(s) REA na pagina (HTTP {status}); leiaute mudou?")
        rows_by_key = {r["key"]: r for r in rows}
        jobs, gone = pending(rows, state)
        if gone and state.get("gone_alert") != gone:
            notify(f"Carta REA: sumiram da lista do AISWEB (nada removido do mapa): {', '.join(gone)}")
            state["gone_alert"] = gone

        step = "dados atrasados"
        today = now.date()
        if state.get("lag_day") != today.isoformat():
            try:
                lag = data_lag(rows, wfs_dates(), today, state.get("data_overrides", {}))
                if lag:
                    txt = "; ".join(f"{k} (carta {e}, WFS {w or 'ausente'})" for k, e, w in lag)
                    notify(f"REA: corredores do WFS do DECEA atrasados em relacao as cartas em vigor: {txt}")
                state["lag_day"] = today.isoformat()
                state["lag"] = lag
            except Exception as e:  # noqa: BLE001 - o alarme de dados nao para a carta
                log(f"dados atrasados: falhou ({e})")

        step = "geracao"
        ready = state.get("ready")
        if ready and any(rows_by_key.get(k) is None or edition(rows_by_key[k]) != ed
                         for k, ed in ready["charts"].items()):
            log("edicao pronta ficou velha (DECEA mudou a lista de novo); gerando outra")
            ready = None
        if not ready:
            group = next_group(jobs)
            if not group:
                log("nada a gerar")
                state.pop("last_error", None)
                save_state(state)
                return 0
            if shutil.disk_usage(BUILD).free < MIN_FREE_GB * 2 ** 30:
                raise StepError("disco", f"menos de {MIN_FREE_GB} GB livres")
            log("gerando: " + ", ".join(f"{r['key']} {edition(r)}" for r in group))
            if dry:
                log("--dry-run: parando antes de gerar")
                return 0
            ensure_images()
            ready = stage(group, state, log, now)
            state["ready"] = ready
            save_state(state)
            notify(f"Carta REA gerada e conferida: {', '.join(ready['charts'])} "
                   f"(vigencia {ready['effective']}); publica sozinha na vigencia.")

        step = "publicacao"
        if now < effective_at(ready["effective"]):
            log(f"pronta, aguardando a vigencia {ready['effective']}")
            save_state(state)
            return 0
        if dry:
            log("--dry-run: parando antes de publicar")
            return 0
        published = publish(ready, state, log)
        promote(ready, state, published, rows_by_key, now)
        state.pop("last_error", None)
        save_state(state)
        log(f"PUBLICADO {published['file']} (Remote Config v{published['rc']['to']})")
        notify(f"Carta REA publicada: {', '.join(ready['charts'])} (vigencia {ready['effective']}). "
               f"Arquivo {published['file']}, versao do mapa {published['rc']['to']}.")
        return 0
    except Exception as e:  # noqa: BLE001 - qualquer falha vira aviso
        etapa = getattr(e, "step", step)
        log(f"FALHOU em {etapa}: {e}")
        save_state(state)
        last = state.get("last_error")
        if last != f"{etapa}|{e}":
            notify(f"Carta REA: falhou em {etapa}. Nada foi publicado. {e}", email=True)
            state["last_error"] = f"{etapa}|{e}"
            save_state(state)
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
