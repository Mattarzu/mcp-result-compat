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

Este proyecto se distribuye bajo la [Apache License 2.0](LICENSE). Los nombres y logotipos no están incluidos en esa licencia; ver [marcas](TRADEMARKS.md).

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

Por defecto, cada envoltorio se evalúa contra siete perfiles: `legacy-2024-11-05`,
`spec-2025-11-25`, `spec-2026-07-28`, `client-strict`, `client-text-only`,
`client-size-capped` y `json-utf8-safe`. Cubren tipos de bloque, `isError`,
`structuredContent` con copia textual, límites de tamaño/truncado y seguridad
UTF-8/JSON.

La comparación `--baseline`/`--current` marca regresiones si desaparece un
resultado o un perfil, un perfil pasa de compatible a incompatible, cambia el
tipo de contenido o de `structuredContent`, o aparece un truncado nuevo.

La matriz empareja por ID. Para comparar archivos en distinto orden, usá IDs
sintéticos, únicos y estables. Los IDs aparecen en el informe y deben estar
libres de datos privados.

- Los IDs de texto cumplen `[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}`. Si una respuesta
  JSON-RPC 2.0 está dentro de un caso con ID propio, prevalece el ID del caso.
- Las respuestas JSON-RPC también admiten números enteros exactos. Tanto el
  número de entrada como su escritura entera con signo admiten hasta 64
  caracteres. `7`, `7.0` y `7e0` son el mismo ID, distinto de `"7"`. El JSON
  conserva el tipo. En Markdown el entero se muestra como `#7`. Si el lector
  JSON redondea enteros grandes, usá IDs de texto en ambos archivos.
- Si falta el ID o es `null`, se conserva `item-N` en JSON o `line-N` en JSONL.
  En esos casos la identidad depende de la posición.
  En JSONL los separadores Unicode U+0085, U+2028 y U+2029 dentro de una
  cadena se conservan y no alteran la numeración de las líneas.
- Un ID inválido produce `result_id` y una colisión produce `duplicate_id`,
  incluso si coincide con un ID posicional. Ambos devuelven `INVALID` sin
  incluir el dato rechazado.

Códigos: `0` compatible y sin regresiones; `1` incompatibilidad o regresión;
`2` entrada, argumentos, symlink o tamaño inválidos. Los informes no copian
payloads, secretos ni rutas. Biblioteca: `mcp_result_compat.matrix`.

### Perfiles de destino e identidad explícita

Para evaluar los clientes de un despliegue, repetí `--profile` una vez por
perfil. Sin la opción se mantienen los siete perfiles. Los dos lados de una
comparación usan la misma selección, en el orden canónico. Un perfil desconocido
o repetido invalida la invocación. El informe indica los perfiles elegidos
para que quede claro el alcance del resultado.

```sh
export PYTHONPATH=src
python -m mcp_result_compat matrix fixtures/matrix_baseline.json \
  --profile spec-2026-07-28 --profile client-strict --require-id
python -m mcp_result_compat matrix \
  --baseline fixtures/matrix_baseline.json --current fixtures/matrix_current.json \
  --profile spec-2026-07-28 --require-id --format markdown
```

El primer ejemplo devuelve 0. El segundo devuelve 1 porque cambió el tipo de
`structuredContent` y apareció un truncado. Aunque un perfil acepte ambos
tipos, el comparador conserva esos controles de regresión, al igual que los
de desaparición de resultados y cambios de bloques.

Usá `--require-id` en CI para rechazar entradas sin identificador explícito
o con ID nulo (`missing_id`, salida 2). Se aplica a JSON y JSONL, incluidos
ambos archivos en la comparación. Las etiquetas explícitas de caso siguen
teniendo prioridad sobre los IDs de transporte. La biblioteca admite
`load_results(path, require_id=True)` y `profiles=[...]` en `evaluate_records`
y `compare_records`. La lista de perfiles debe ser no vacía y sin duplicados.

Si la comparación conserva incompatibilidades anteriores, devuelve 1 incluso
sin regresiones nuevas. El Markdown incluye los perfiles y motivos afectados.

### Verificar la copia JSON para clientes de texto

`client-strict` comprueba que haya texto, pero no que diga lo mismo que
`structuredContent`. Para detectar, por ejemplo, una temperatura de 19 en la
copia textual y de 21 en el objeto, agregá el perfil optativo `client-json-fallback`:

```sh
PYTHONPATH=src python -m mcp_result_compat matrix fixtures/matrix_baseline.json \
  --profile client-strict --profile client-json-fallback
```

Si existe `structuredContent` (incluso `null`), al menos un bloque `text` debe
contener por sí solo el mismo valor JSON. Se ignora el orden de las claves, no
el de los arrays. `1` y `1.0` coinciden; `true` y `1` no. Sin copia coincidente,
el perfil distingue falta de texto (`missing_text_fallback`), ningún JSON válido
(`invalid_json_fallback`) y contenido distinto (`json_fallback_mismatch`).
En `diff` y `matrix --baseline … --current …`, perder una copia válida produce
`profile_regressed` y salida 1. Los perfiles por defecto y el corpus v1 no cambian.

## Corpus de regresión e informes offline

Un comando valida el corpus versionado integrado contra los siete perfiles.
El corpus cubre interoperabilidad válida, bordes que rompen clientes y
payloads malformados. Los informes no copian payloads.

```sh
export PYTHONPATH=src
python -m mcp_result_compat corpus
python -m mcp_result_compat corpus --format markdown
python -m mcp_result_compat corpus --format html
python -m mcp_result_compat matrix fixtures/matrix_compatible.json --format html
python -m mcp_result_compat diff --baseline fixtures/matrix_baseline.json --current fixtures/matrix_current.json --format json
python -m mcp_result_compat report fixtures/matrix_compatible.json --format html
python -m mcp_result_compat corpus > corpus.json
python -m mcp_result_compat report corpus.json --format markdown
```

`--format` admite `json`, `markdown` y `html`. El HTML es un documento
autocontenido, con CSS inline y cada valor escapado; no incluye scripts ni
recursos externos. `report` reexporta un informe JSON ya guardado o evalúa un
fixture de resultados. Conserva los IDs enteros exactos y los distingue
de los de texto.

Antes de reexportar, `report` comprueba que los estados coincidan con los
resultados de cada perfil o caso. Rechaza campos extra, motivos desconocidos
y regresiones por perfil o por ID que falten o sobren. Un informe incoherente
devuelve `INVALID` en JSON y salida 2, incluso si pediste HTML o Markdown.
El motivo general es `report_shape`. Se conservan los motivos específicos
para IDs inválidos o repetidos y `report_counts` si los conteos `PASS` y
`FAIL` del corpus difieren de los casos.

Para confirmar cambios de tipo o truncados, volvé a ejecutar `diff` con los
fixtures originales. El informe solo guarda los códigos de esos cambios.

Contrato, perfiles y códigos: [docs/matrix-corpus.md](docs/matrix-corpus.md).

Códigos del corpus y de `diff`/`report`: `0` compatible o sin regresiones;
`1` incompatibilidad o expectativa congelada incumplida; `2` entrada inválida.
