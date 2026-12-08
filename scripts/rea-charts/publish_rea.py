#!/usr/bin/env python3
"""Publica a carta REA conferida a partir da vigencia do ciclo (spec 009, AC4 e AC5).

Mesmo caminho das cartas dos EUA (scripts/us-charts/publish.py): copia da carta em uso -> envio
como .new com sha256 -> mv + reinicio com volta automatica -> purga do nginx -> S3 + CloudFront ->
conferencia. Sem o passo do Remote Config `?v=` (ver spec 009). Feito para a tarefa agendada:
antes da vigencia, ou sem `conferido.json` ok, ou ja publicado, nao faz nada.

Uso: python -I publish_rea.py <pasta_estado> [--now ISO]
"""
import hashlib
import json
import os
import sqlite3
import subprocess
import sys
from datetime import datetime, timezone

UUID = "9fd58876-dfa6-4e8b-927a-98155cb31258"
# Padrao = publicacao do ciclo de 26/11 (spec 009). A spec 012 publica outras edicoes pelas variaveis
# REA_CYCLE, REA_PREV, REA_EFFECTIVE (ISO), REA_SERVER_OUT e REA_NOTE.
EFFECTIVE = datetime.fromisoformat(os.environ.get("REA_EFFECTIVE", "2026-11-26T00:00:00+00:00"))
CYCLE = os.environ.get("REA_CYCLE", "20261126")
PREV = os.environ.get("REA_PREV", "20260613")
NOTE = os.environ.get("REA_NOTE", "Carta REA (SP, RJ, BH, Anapolis, Recife e as 4 que faltavam) "
                                  "publicada: servidor, S3, CloudFront.")
HOST = "root@2.25.136.129"
SSH_KEY = os.path.expanduser("~/.ssh/alfaero_hostinger")
MBTILES_DIR = "/opt/alfaero-tileserver/mbtiles"
SERVER_OUT = os.environ.get("REA_SERVER_OUT", "/opt/rea-build/out/REA_g2t.mbtiles")
SERVER_BACKUP = f"/opt/rea-build/served_bak_{PREV}"
BUCKET = "alfaero"
DISTRIBUTION = "E2N82UK4937317"
TOPIC = "arn:aws:sns:us-east-1:954222311704:ec2-alertas"
ENV = {**os.environ, "MSYS_NO_PATHCONV": "1", "AWS_PAGER": ""}


class PublishError(RuntimeError):
    pass


def run(step, cmd, timeout=3600, input_text=None):
    # Entrada em bytes: no Windows o pipe em modo texto troca LF por CRLF e o bash do servidor
    # recusa o script (publicacao de 26/11/2026 00:05Z falhou assim).
    data = input_text.encode("utf-8") if input_text is not None else None
    r = subprocess.run(cmd, capture_output=True, timeout=timeout, input=data, env=ENV)
    out = r.stdout.decode("utf-8", "replace")
    if r.returncode != 0:
        raise PublishError(f"{step}: {(r.stderr.decode('utf-8', 'replace') or out).strip()[-800:]}")
    return out


def ssh(step, script, timeout=900):
    return run(step, ["ssh", "-i", SSH_KEY, "-o", "BatchMode=yes", HOST, "bash -s"], timeout, script)


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(8 << 20), b""):
            h.update(b)
    return h.hexdigest()


def probe_tile(path):
    """Um tile de Sao Paulo em z9 (XYZ) que exista no arquivo novo, para a checagem de saude."""
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        for x, y in ((189, 290), (189, 289), (190, 290)):
            if con.execute("SELECT 1 FROM tiles WHERE zoom_level=9 AND tile_column=? AND tile_row=?",
                           (x, 511 - y)).fetchone():
                return 9, x, y
        raise PublishError("tile de teste: nenhum tile de SP em z9 no arquivo novo")
    finally:
        con.close()


def notify(subject, body):
    subprocess.run(["aws", "sns", "publish", "--topic-arn", TOPIC, "--subject", subject[:99], "--message", body],
                   capture_output=True, env=ENV)


def publish(state_dir, log):
    conf = json.load(open(os.path.join(state_dir, "conferido.json"), encoding="utf-8"))
    local = conf["file"]
    if not conf.get("ok"):
        raise PublishError(f"conferencia nao passou: {conf.get('problems')}")
    if sha256(local) != conf["sha256"]:
        raise PublishError("arquivo local mudou depois da conferencia")
    z, x, y = probe_tile(local)

    log("copia da carta em uso (S3 e servidor)")
    run("copia S3", ["aws", "s3", "cp", "--only-show-errors", f"s3://{BUCKET}/{UUID}.mbtiles",
                     f"s3://{BUCKET}/backup/rea/{PREV}/{UUID}.mbtiles"])
    ssh("copia servidor", f"set -e; mkdir -p {SERVER_BACKUP}; cp -p {MBTILES_DIR}/{UUID}.mbtiles {SERVER_BACKUP}/")

    log("envio ao servidor (.new) e sha256")
    out = ssh("envio", f"set -e; cp {SERVER_OUT} {MBTILES_DIR}/{UUID}.mbtiles.new; sha256sum {MBTILES_DIR}/{UUID}.mbtiles.new")
    if out.split()[0] != conf["sha256"]:
        raise PublishError("sha256 do .new no servidor diferente do conferido")

    log("troca no servidor com volta automatica")
    out = ssh("troca", f"""set -u
cd {MBTILES_DIR}
mv -f {UUID}.mbtiles.new {UUID}.mbtiles
docker restart alfaero-tileserver >/dev/null
ok=0
for i in $(seq 1 30); do
  st=$(docker inspect -f "{{{{.State.Health.Status}}}}" alfaero-tileserver 2>/dev/null)
  c=$(curl -s -o /dev/null -w "%{{http_code}}" http://127.0.0.1:8006/data/{UUID}/{z}/{x}/{y}.webp)
  if [ "$st" = healthy ] && [ "$c" = 200 ]; then ok=1; break; fi
  sleep 4
done
if [ $ok != 1 ]; then
  cp -p {SERVER_BACKUP}/{UUID}.mbtiles {UUID}.mbtiles
  docker restart alfaero-tileserver >/dev/null
  echo "ROLLBACK health=$st tile=$c"
else
  echo OK
fi
""")
    if "ROLLBACK" in out:
        raise PublishError(f"servidor nao ficou saudavel; carta anterior restaurada ({out.strip()})")

    log("purga do nginx")
    ssh("purga", f"/opt/alfaero-tileserver/purge-raster-cache.sh --prefix /data/{UUID}")

    log("S3 e CloudFront")
    run("S3", ["aws", "s3", "cp", "--only-show-errors", local, f"s3://{BUCKET}/{UUID}.mbtiles"], timeout=7200)
    run("CloudFront", ["aws", "cloudfront", "create-invalidation", "--distribution-id", DISTRIBUTION,
                       "--paths", f"/{UUID}.mbtiles"])

    log("conferencia: S3 e tile do servidor iguais ao gerado")
    size = int(run("S3 head", ["aws", "s3api", "head-object", "--bucket", BUCKET, "--key", f"{UUID}.mbtiles",
                               "--query", "ContentLength", "--output", "text"]).strip())
    if size != os.path.getsize(local):
        raise PublishError(f"S3 com {size} B, gerado com {os.path.getsize(local)} B")
    con = sqlite3.connect(f"file:{local}?mode=ro", uri=True)
    row = con.execute("SELECT tile_data FROM tiles WHERE zoom_level=? AND tile_column=? AND tile_row=?",
                      (z, x, (1 << z) - 1 - y)).fetchone()
    con.close()
    # o tileserver responde com Content-Encoding gzip; --compressed devolve o tile como esta no mbtiles
    served = ssh("tile servido", f"curl -s --compressed http://127.0.0.1:8006/data/{UUID}/{z}/{x}/{y}.webp | sha256sum")
    if served.split()[0] != hashlib.sha256(row[0]).hexdigest():
        raise PublishError("tile servido diferente do gerado")


def main():
    state_dir = sys.argv[1]
    now = datetime.fromisoformat(sys.argv[3]) if len(sys.argv) > 3 and sys.argv[2] == "--now" else datetime.now(timezone.utc)
    os.makedirs(state_dir, exist_ok=True)
    logf = open(os.path.join(state_dir, "publicacao.log"), "a", encoding="utf-8")

    def log(msg):
        line = f"[{datetime.now(timezone.utc).isoformat(timespec='seconds')}] {msg}"
        print(line)
        logf.write(line + "\n")
        logf.flush()

    done = os.path.join(state_dir, f"publicado_{CYCLE}")
    if os.path.exists(done):
        log("ja publicado; nada a fazer")
        return 0
    if now < EFFECTIVE:
        log(f"antes da vigencia ({EFFECTIVE.isoformat()}); nada a fazer")
        return 0
    lock = os.path.join(state_dir, "publicando.lock")
    try:
        fd = os.open(lock, os.O_CREAT | os.O_EXCL)
        os.close(fd)
    except FileExistsError:
        log("outra publicacao em andamento; nada a fazer")
        return 0
    try:
        publish(state_dir, log)
        open(done, "w").write(datetime.now(timezone.utc).isoformat())
        log("PUBLICADO")
        notify(f"Carta REA {CYCLE} publicada",
               NOTE + "\n"
               "Remote Config ?v= NAO foi trocado: tiles online pela Cloudflare podem seguir antigos ate a purga.")
        return 0
    except Exception as e:  # noqa: BLE001 - qualquer falha vira aviso e saida != 0
        log(f"FALHOU: {e}")
        notify(f"Carta REA {CYCLE}: publicacao falhou", str(e))
        return 1
    finally:
        os.remove(lock)


if __name__ == "__main__":
    sys.exit(main())
