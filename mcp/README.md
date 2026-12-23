# Puente MCP: Puiky por voz desde Claude Duet

Servidor MCP remoto (streamable HTTP) que recibe lo que dices en Duet y se lo pasa
al agente de Puiky (`POST /nlu/interpret`). Devuelve texto corto y sin formato.

Herramientas: `puiky(texto)` y `puiky_reiniciar()`.

## Probar sin servidor

```bash
cd mcp && uv run python tests/probar_puente.py
```

## Activarlo en producción (opt-in)

En la carpeta de la instancia, tras `git pull`:

```bash
bash scripts/activar-mcp.sh ricardozo
```

Completa `MCP_TENANT_USER` y `MCP_TOKEN` en el `.env`, levanta el puente y comprueba
que responda. Queda en `https://<tu dominio>/mcp`, publicado por nginx (`web`).
Health (solo local): `GET 127.0.0.1:8100/health`. Para apagarlo:
`docker compose -p puiky-<instancia> -f docker-compose.prod.yml --profile mcp stop mcp`. Autenticación actual: `Authorization: Bearer <MCP_TOKEN>`
(pendiente decidir si Duet exige OAuth).
