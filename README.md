# MCP Result Compat

Chequeo de contrato, offline y determinista, para equipos que mantienen clientes MCP con dos revisiones activas de la especificación.

## Objetivo

Detectar incompatibilidades de forma entre el resultado estructurado (`structuredContent`) de una herramienta MCP y lo que espera el consumidor según la revisión de destino:

- Revisión [2025-11-25](https://modelcontextprotocol.io/specification/2025-11-25/server/tools#structured-content): `structuredContent` es un objeto JSON.
- Revisión [2026-07-28](https://modelcontextprotocol.io/specification/2026-07-28/server/tools#structured-content): `structuredContent` puede ser cualquier valor JSON conforme a `outputSchema` cuando este exista.

Ambas revisiones recomiendan una copia textual para compatibilidad, pero eso no convierte un array en un objeto válido para la revisión anterior. Por ejemplo, un mismo resultado `[]` con contrato array es compatible con 2026-07-28 e incompatible en la raíz para 2025-11-25.

Contexto: [post del equipo MCP, 28/07/2026](https://blog.modelcontextprotocol.io/posts/2026-07-28/).

## Alcance (PR1, MVP offline)

- CLI de biblioteca estándar: `python -m mcp_result_compat CASES.json`.
- Solo fixtures sintéticos de resultados finales. No invoca servidores ni herramientas.
- Contrato de fixture v1: ID, revisión explícita de destino, si el consumidor exige resultado estructurado, tipo esperado (`object`, `array`, `string`, `number`, `integer`, `boolean`, `null`) y resultado reducido a `structuredContent`.
- Evalúa únicamente la forma raíz y la política de presencia declarada.
- Resultados:
  - `NOT_EVALUATED`, nunca PASS, ante esquema completo, revisión desconocida o intención no modelada.
  - `INVALID` ante JSON ambiguo o con claves duplicadas, o ante exceso de límites.
- Distingue ausencia de `null`; un booleano no cuenta como número.
- Salida JSON determinista, ordenada por ID y razón, sin copiar valores ni payloads.
- Límites: 64 KiB y 100 casos por entrada; no sigue symlinks.
- Rutas previstas: `src/mcp_result_compat/**`, `tests/**`, `fixtures/**` y este README.

## No objetivos

- No es un validador de JSON Schema 2020-12 ni de toda la especificación MCP.
- No instala SDKs, no usa red, credenciales ni agentes.
- No mide adopción de SDKs ni el comportamiento de clientes reales.
- No copia SDKs, schemas ni ejemplos textuales de terceros; los fixtures son propios y se enlazan las especificaciones.
- No abre capturas de clientes, secretos ni resultados de producción.
- Sin servicios pagos.

## Licencia

Pendiente: la elige el mantenedor más adelante.
