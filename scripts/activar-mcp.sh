#!/usr/bin/env bash
# Activa el puente MCP (Claude Duet) en ESTA instancia. Se puede repetir sin riesgo.
#
#   cd /opt/puiky/instances/<instancia> && bash scripts/activar-mcp.sh <usuario>
#
# No muestra la clave: queda en el .env como MCP_TOKEN.
set -euo pipefail

cd "$(dirname "$0")/.."
USUARIO="${1:?Uso: bash scripts/activar-mcp.sh <usuario de Puiky>}"
[[ "$USUARIO" =~ ^[A-Za-z0-9_.@-]+$ ]] || { echo "Usuario inválido"; exit 1; }
[[ -f .env ]] || { echo "No hay .env en $(pwd)"; exit 1; }

dc() { docker compose -p "puiky-$(basename "$PWD")" -f docker-compose.prod.yml --profile mcp "$@"; }
leer() { sed -n "s/^$1=//p" .env | tail -1 | tr -d '\r"'; }
poner() {  # reemplaza la clave, o la añade al final
  sed -i "/^$1=/d" .env
  [[ -z "$(tail -c1 .env)" ]] || echo >> .env
  echo "$1=$2" >> .env
}

echo "== 1/4 Usuario y clave =="
ID="$(dc exec -T db sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -tA' \
  <<< "SELECT id FROM public.app_user WHERE usuario = '$USUARIO' AND activo;" | tr -d '[:space:]')" || true
[[ "$ID" =~ ^[0-9a-f-]{36}$ ]] || { echo "No encontré al usuario activo «$USUARIO»"; exit 1; }
[[ -n "$(leer SERVICE_TOKEN)" ]] || { echo "Falta SERVICE_TOKEN en .env"; exit 1; }
cp -p .env .env.antes-mcp
poner MCP_TENANT_USER "$ID"
[[ -n "$(leer MCP_TOKEN)" ]] || poner MCP_TOKEN "$(openssl rand -hex 32)"

echo "== 2/4 Construir y validar =="
dc build mcp web
dc run --rm --no-deps -T web nginx -t   # si la configuración falla, no se toca nada

echo "== 3/4 Levantar =="
dc up -d --no-deps mcp web

echo "== 4/4 Comprobar =="
URL="http://127.0.0.1:$(leer WEB_PORT | grep . || echo 8080)/mcp"
CUERPO='{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18","capabilities":{},"clientInfo":{"name":"prueba","version":"1"}}}'
probar() {  # la clave va por stdin para que no se vea en la lista de procesos
  curl -s -o /dev/null -m 10 -w '%{http_code}' -H 'Content-Type: application/json' \
    -H 'Accept: application/json, text/event-stream' -d "$CUERPO" -K - "$URL" || true
}
for _ in $(seq 1 20); do
  CON="$(echo "header = \"Authorization: Bearer $(leer MCP_TOKEN)\"" | probar)"
  [[ "$CON" == 200 ]] && break
  sleep 2
done
SIN="$(probar < /dev/null)"
echo "con clave: $CON (debe ser 200) · sin clave: $SIN (debe ser 401)"
[[ "$CON" == 200 && "$SIN" == 401 ]] || { echo "Algo no quedó bien. Mira: docker logs puiky-$(basename "$PWD")-mcp-1"; exit 1; }
echo "Listo. Dirección del conector: https://<tu dominio>/mcp"
echo "Para ver la clave (no la compartas): grep '^MCP_TOKEN=' $(pwd)/.env"
