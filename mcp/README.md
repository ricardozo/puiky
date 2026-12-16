# Puente MCP: Puiky por voz desde Claude Duet

Servidor MCP remoto (streamable HTTP) que recibe lo que dices en Duet y se lo pasa
al agente de Puiky (`POST /nlu/interpret`). Devuelve texto corto y sin formato.

Herramientas: `puiky(texto)` y `puiky_reiniciar()`.

## Probar sin servidor

```bash
cd mcp && uv run python tests/probar_puente.py
```

## Activarlo en producción (opt-in)

En el `.env` de la instancia: `MCP_TENANT_USER` (UUID del usuario en `app_user`) y
`MCP_TOKEN` (`openssl rand -hex 32`). Luego:

```bash
docker compose -p puiky-ricardozo -f docker-compose.prod.yml --profile mcp up -d --build mcp
```

Escucha solo en `127.0.0.1:8100`; Cloudflare Tunnel lo publica por HTTPS.
Health: `GET /health`. Autenticación actual: `Authorization: Bearer <MCP_TOKEN>`
(pendiente decidir si Duet exige OAuth).
