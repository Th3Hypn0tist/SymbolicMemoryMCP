# SymbolicMemoryMCP

Explicit, deterministic symbolic memory for AI systems via MCP. Store curated text at stable addresses and retrieve it on demand, independently of model context windows.

> Store truth (semantics). Compute meaning when needed.

## Runtime

Python 3.10+ standard library only for the server. SQLite storage and a standalone HTTP server; no FastAPI, Uvicorn or external database required.

```bash
python3 server.py /absolute/data/sm.db 9998
```

Create the database parent directory first. The database is initialized automatically. Endpoint: `http://127.0.0.1:9998/mcp`. Standalone defaults are sm.db and port 9998.

Compatible with [MCP-ControlPanel](https://github.com/Th3Hypn0tist/MCP-ControlPanel), source ID SM. Use a separate database path and port for each independent instance. The manifest currently reports version 1.0.0 while the server reports 1.2.0; these are not synchronized.

## Addressing

Canonical addresses use the prefix `MCP#:SM:` and colon-separated segments, for example `MCP#:SM:project:definition`. The root `MCP#:SM:` is valid for listing and searching. Text is stored at exact addresses; intermediate tree nodes may be implicit. Reads can resolve existing aliases.

## Advertised MCP tools (server 1.2.0)

| Tool | Arguments | Behavior |
|---|---|---|
| memory_list | optional symbol, offset, limit, recursive | List tree entries |
| memory_read | symbol | Return canonical symbol, text and SHA-256 hash |
| memory_write | symbol, text | Create or overwrite |
| memory_create | symbol, text | Create only; reject existing symbol or alias |
| memory_replace | symbol, text, expected_hash | Conditional replacement; reject conflicts |
| memory_edit | symbol, old_text, new_text | Replace exactly one literal occurrence with hash check |
| memory_search | query; optional symbol, offset, limit | Literal search in symbols and text |
| memory_create_session | symbol, task, handover | Atomically create task and handover child texts under an unused root |

Pagination defaults to offset 0 and limit 100 (maximum 1000). Text writes are limited to 2 MiB UTF-8. Use memory_create and memory_replace for explicit non-overwriting and conditional updates.

Example JSON-RPC request:

```json
{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"memory_create","arguments":{"symbol":"MCP#:SM:project:definition","text":"Canonical project definition"}}}
```

Send via HTTP POST to /mcp. Tool results contain JSON text in the MCP content array; tool validation errors use isError.

## Compatibility

The server also accepts the older sm.texts.save tool (not advertised in tools/list) and resources/read with resource://sm/v1/texts/<symbol_or_alias>. Legacy save supports category, subcategory and aliases; saving an existing alias can reassign it. Existing symbols take precedence over aliases on read. Taxonomy suggestion helper code remains present but is not returned by the current dispatch.

The repository's older CLI client, smoke tests and LLM bridge are legacy examples, not required server dependencies. Their compatibility with the current tool surface has not been verified here.

## Storage and boundaries

SQLite transactions protect conditional writes and session creation. The HTTP server handles requests serially. No distributed replication or cross-instance coordination is provided. Use separate database files for independent instances.

The server binds to loopback, restricts Host, rejects Origin and Transfer-Encoding headers, limits request bodies to 3 MiB and uses a 10-second socket timeout. It has no authentication; do not expose directly over a network. The JSON-RPC surface supports initialize, ping, tools/list, tools/call and resources/read; no SSE transport is provided.

## Design pattern

Symbolic memory complements approximate vector retrieval with exact, curated definitions, policies and invariants. Retrieve only what is needed; do not silently invent missing canonical definitions.

See the [JIT Symbolic Memory design pattern](https://github.com/Th3Hypn0tist/random/blob/main/jit-symbolic-memory-design-pattern). Its licensing is separate from this repository.

## License

Business Source License 1.1 (BUSL 1.1). See [LICENSE.md](LICENSE.md) for authoritative terms.

Author: Aki Hirvilammi.
