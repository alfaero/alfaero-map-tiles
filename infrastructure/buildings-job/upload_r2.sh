#!/bin/bash
# Sobe a base de prédios (spec 011) para o R2 `alfaero-map-tiles`, com o sha256 ao lado.
# As chaves vêm do segredo alfaero/map-tiles-pipeline e vão só pelo ambiente do aws cli.
#
# Uso: bash infrastructure/buildings-job/upload_r2.sh <arquivo.pmtiles>
set -euo pipefail
FILE="$1"
NAME="$(basename "$FILE")"
[[ "$NAME" =~ ^buildings-br-z14-[0-9]{8}\.pmtiles$ ]] || { echo "nome inesperado: $NAME" >&2; exit 2; }

SECRETS=$(aws secretsmanager get-secret-value --secret-id alfaero/map-tiles-pipeline \
  --region us-east-1 --query SecretString --output text)
field() {
  printf '%s' "$SECRETS" | python -c "import json,sys; print(json.load(sys.stdin).get('$1') or '')"
}
ENDPOINT="$(field R2_ENDPOINT)"
export AWS_ACCESS_KEY_ID="$(field R2_ACCESS_KEY_ID)"
export AWS_SECRET_ACCESS_KEY="$(field R2_SECRET_ACCESS_KEY)"
unset SECRETS
for v in ENDPOINT AWS_ACCESS_KEY_ID AWS_SECRET_ACCESS_KEY; do
  [[ -n "${!v}" ]] || { echo "segredo sem $v" >&2; exit 1; }
done
export AWS_DEFAULT_REGION=auto AWS_PAGER=""

SUM="$(sha256sum "$FILE" | cut -d' ' -f1)"
echo "$SUM  $NAME" > "${FILE}.sha256"
aws s3 cp "$FILE" "s3://alfaero-map-tiles/$NAME" --endpoint-url "$ENDPOINT" --only-show-errors
aws s3 cp "${FILE}.sha256" "s3://alfaero-map-tiles/${NAME%.pmtiles}.sha256" --endpoint-url "$ENDPOINT" --only-show-errors
# Confere o tamanho do que ficou no bucket.
REMOTE=$(aws s3api head-object --bucket alfaero-map-tiles --key "$NAME" --endpoint-url "$ENDPOINT" \
  --query ContentLength --output text)
LOCAL=$(stat -c %s "$FILE")
[[ "$REMOTE" == "$LOCAL" ]] || { echo "tamanho no R2 ($REMOTE) difere do local ($LOCAL)" >&2; exit 3; }
echo "R2: $NAME ($LOCAL bytes, sha256 $SUM)"
