# Puente MCP: Puiky por voz desde Claude Duet

Servidor MCP remoto (streamable HTTP). Devuelve texto corto y sin formato.

- **Directas a la API:** `ver_tareas`, `crear_tarea`, `iniciar_tiempo`, `parar_tiempo`,
  `completar_tarea`, `ver_proyectos`, `ver_cuentas`, `registrar_movimiento`, `ver_pagos`,
  `registrar_pago`.
- **Todo lo demás**, con el agente de Puiky (`POST /nlu/interpret`): `puiky`, `puiky_reiniciar`.
- **`confirmar`**: borrados y gastos desde 5 millones quedan pendientes con un código de un
  solo uso (15 min, en memoria) y no se ejecutan hasta confirmarlos.

Completar y registrar pagos exigen la fecha que vio el usuario: si ya no coincide, no hacen
nada, para no saltarse un periodo de algo recurrente.

## Probar sin servidor

```bash
cd mcp && uv run python tests/probar_puente.py && uv run python tests/probar_acciones.py
```

## Activarlo en producción (opt-in)

En la carpeta de la instancia, tras `git pull`:

```bash
bash scripts/activar-mcp.sh ricardozo
```

Completa `MCP_TENANT_USER` y `MCP_TOKEN` en el `.env`, levanta el puente y comprueba
que responda. Queda en `https://<tu dominio>/mcp`, publicado por nginx (`web`).
Health (solo local): `GET 127.0.0.1:8100/health`. Para apagarlo:
`docker compose -p puiky-<instancia> -f docker-compose.prod.yml --profile mcp stop mcp`. Autenticación actual: `Authorization: Bearer <MCP_TOKEN>` (en Claude: conector
personalizado con «API key» enviada como `Authorization: Bearer`; Duet lo acepta).
