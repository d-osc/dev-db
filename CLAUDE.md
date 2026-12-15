# DevDB — notes for coding agents

Realtime document database written in DevLang (native build). See README.md (Thai) and docs/DESIGN.md.

## Build and test

```powershell
.\build.ps1                      # -> bin\devdb.exe  (release, -O3, ThinLTO)
python tests\test_server.py      # 52 end-to-end cases over TCP/HTTP/SSE + WAL restart
python tests\test_mcp.py         # MCP stdio protocol
.\bin\devdb.exe bench --rows 1000000
```

After editing `docs/help.txt` or `web/ui.html`, regenerate `src/help.dev` / `src/ui.dev` with `python tools/embed.py`.

## DevLang gotchas learned while building this

- `extern fn` names may not start with `_`. CRT functions such as `_write` are declared as
  `sys_write` and mapped with `--cflag -Dsys_write=_write` in `build.ps1`.
- An extern signature must match any declaration in the headers the generated C includes
  (stdlib/stdio/string/windows.h): `str` is `const char*`, `*void` is `void*`. Functions using
  `DWORD`/`HANDLE*`/`struct` pointers conflict — use ntdll `Rtl*` exports or undeclared CRT names.
  `WIN32_LEAN_AND_MEAN` keeps winsock out of windows.h so socket functions can be declared freely.
- Every function body and every closure body that touches raw pointers needs its own `unsafe { }`.
  `python tools/wrap_unsafe.py src/x.dev` wraps function bodies. In `spawn(fn() ...)` closures,
  pass an `i64` and cast it back to a pointer inside a helper function.
- `else` / `else if` must be on the same line as the closing `}`.
- Reserved-looking names fail to parse as functions: `new`, `str`, `int`, `float`.
- Hex literals must fit in i64; write `~(0 as u64)` instead of `0xFFFFFFFFFFFFFFFF`.
- String escapes: only `\n \r \t \0 \" \' \\ \$`; `${...}` interpolates, so escape `$` as `\$`.
- No global variables: shared state is passed as pointers (`*exec.DB`, `*conn.Conn`, ...).
- Cross-module calls are not inlined without LTO; keep hot loops on raw pointers.
- In this environment bash heredocs drop backslashes; write `.dev` files with the editor tool.

## Code map

`sys` OS layer · `buf` byte buffer + JSON writer · `vec` vectors/bitmaps · `strmap` interning dictionary ·
`json` scanner · `text` tokenizer · `store` columnar storage · `query` DQL parser · `engine` filter/sort/search ·
`exec` commands, watch, WAL · `conn` connection state · `server` network · `mcp` MCP server · `bench` benchmarks.

Lock order: `db.lock` → `coll.lock` → `db.walk`. Writers emit watch events while holding the collection
write lock, so event order equals commit order.
