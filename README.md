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

## RQ-0128 · comparación offline de resultados MCP

CLI sin dependencias para fixtures sintéticos congelados. Compara la **forma raíz** de
structuredContent con dos revisiones y una política explícita del consumidor. No
conecta clientes o servidores, no llama herramientas y **no valida JSON Schema
completo**. Para ver el cambio entre versiones, consultá [2025-11-25][legacy] y
los [tipos del SDK oficial de Python][types], que documentan la ampliación de
2026-07-28.

[legacy]: https://modelcontextprotocol.io/specification/2025-11-25/server/tools#structured-content
[types]: https://py.sdk.modelcontextprotocol.io/api/mcp_types/mcp_types/_types.py

Python 3.11+ en POSIX con apertura de archivos sin seguir enlaces. Desde el
checkout, no hace falta instalar nada:

    export PYTHONPATH=src
    python -m mcp_result_compat fixtures/compatible.json
    python -m mcp_result_compat fixtures/comparacion.json
    python -m unittest discover -s tests -v

El envoltorio de entrada es {"schema":"mcp-result-compat/v1","cases":[...]}.
Cada caso declara id (identificador ASCII sintético sin datos privados),
target_revision, consumer con required y root_type, y result con el campo
opcional structuredContent. Los tipos son object, array, string, number,
integer, boolean y null. Una cantidad matemáticamente entera también cuenta como
number; los booleanos no. Un campo ausente no equivale a null. Un campo requerido
por el consumidor es una política del caso, no un requisito universal de MCP.

Salida determinista, sin valor del resultado ni texto introducido por el consumidor.
Límites de 64 KiB y 100 casos, sin enlaces simbólicos ni archivos no regulares.
Los estados y códigos son: 0 COMPATIBLE para todos los casos; 1 INCOMPATIBLE si
hay una contradicción aunque otros casos no sean evaluables; 2 INVALID para
fixtures inválidos; 3 NOT_EVALUATED cuando no hay contradicción conocida pero
alguna revisión, intención o esquema completo queda fuera de alcance. Los casos
bien conocidos siguen visibles aunque haya casos no evaluados.

### Vista Markdown opcional

```sh
PYTHONPATH=src python -m mcp_result_compat fixtures/comparacion.json --formato md
```

Muestra el estado general, una fila por caso y los conteos por estado.
El JSON sigue siendo la salida por defecto, y los informes `INVALID` siempre
salen en JSON. Los códigos de salida no dependen del formato.

## Matriz de compatibilidad de envoltorios (offline)

Comando adicional, de solo lectura, para resultados finales de herramientas MCP
en JSON o JSONL. No abre sockets, no llama servicios y no modifica los archivos
de entrada. Rechaza enlaces simbólicos y aplica un tope de 1 MiB y 500
resultados. El CLI histórico (`CASES.json`, `--formato`) no cambia.

```sh
PYTHONPATH=src python -m mcp_result_compat matrix fixtures/matrix_compatible.json
PYTHONPATH=src python -m mcp_result_compat matrix fixtures/matrix_compatible.jsonl --format markdown
PYTHONPATH=src python -m mcp_result_compat matrix --baseline fixtures/matrix_baseline.json --current fixtures/matrix_current.json
```

Cada envoltorio se evalúa contra perfiles fijos: `legacy-2024-11-05`,
`spec-2025-11-25`, `spec-2026-07-28`, `client-strict`, `client-text-only`,
`client-size-capped` y `json-utf8-safe`. Cubren tipos de bloque, `isError`,
`structuredContent` con copia textual, límites de tamaño/truncado y seguridad
UTF-8/JSON.

La comparación `--baseline`/`--current` marca regresiones si desaparece un
resultado o un perfil, un perfil pasa de compatible a incompatible, cambia el
tipo de contenido o de `structuredContent`, o aparece un truncado nuevo.

Códigos: `0` compatible o sin regresiones; `1` incompatibilidad o regresión;
`2` entrada, argumentos, symlink o tamaño inválidos. Los informes no copian
payloads, secretos ni rutas. Biblioteca: `mcp_result_compat.matrix`.
