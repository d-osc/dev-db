# DevDB — notes for coding agents

Realtime document database written in DevLang (native build). See README.md (Thai) and docs/DESIGN.md.

## Build and test

```powershell
.\build.ps1                      # Windows -> bin\devdb.exe  (release, -O3, ThinLTO)
./build.sh                       # Linux (glibc) -> bin/devdb  (clang+lld ThinLTO if available)
python tests\run_all.py          # every suite
python tests\test_server.py      # 52 end-to-end cases over TCP/HTTP/SSE + WAL restart
# also: test_recovery, test_auth, test_features, test_sql, test_ecosystem, test_replication,
#       test_tls, test_paged, test_checkpoint, test_ckpt_live, test_router, test_mcp, test_parallel,
#       test_integrity, test_limits, test_monitor, test_failover, test_chaos, test_raft, test_memory
# (set PYTHONIOENCODING=utf-8 when the console code page is not UTF-8)
.\bin\devdb.exe bench --rows 1000000
```

The Windows x64 binary of a release is cross-built on the ARM64 host by adding
`--cflag --target=x86_64-pc-windows-msvc --ldflag --target=x86_64-pc-windows-msvc` to the `d build` line
with another `--output` name; run `tests\run_all.py` on that file as well.

## CI and releases

- `.github/workflows/ci.yml` compiles and runs every suite on Linux amd64 and arm64 (the `build` stage of the
  Dockerfile) and on Windows x64 and arm64 (`windows-11-arm`), for pushes to `main`, pull requests and manual runs.
- `.github/workflows/release.yml` runs on a pushed `v*` tag. Each platform is built on its own runner; the Linux
  images are pushed by digest after the suites passed on the pushed image, then the `publish` job merges them into
  `ghcr.io/d-osc/dev-db:<version>` and `latest`, packs the archives with `tools/package.py`, writes `SHA256SUMS` and
  creates the GitHub Release. A manual run rehearses everything but only pushes a `sha-<commit>` image tag and keeps
  the archives as a workflow artifact. A manual run on a tag repeats that release and replaces its assets.
- To release: bump `fn VERSION()` in `src/main.dev`, the image tag and the `DEVDB_VERSION` build argument in
  `compose.yaml`, the image tag in README.md and docs/OPERATIONS.md, commit, then
  `git tag -a vX.Y.Z -m "DevDB vX.Y.Z"` and push the tag. The workflow fails if the tag and the version in the
  binaries differ.
- `tools/package.py <folder>` turns every `devdb-v<version>-<platform>` folder in it (binary, `README.md`, `LICENSE`)
  into `.zip` for Windows and `.tar.gz` for Linux with mode 0755 on `devdb`, and writes `SHA256SUMS`.
- The image can only be pushed because the `dev-db` repository is granted write access to the `d-osc/dev-db` package
  under Package settings on GitHub. A new package needs that once, by hand, because there is no API for it.
- Bumping DevLang means the checksums in the Dockerfile and in `.github/actions/setup-devlang/action.yml` together.

After editing `docs/help.txt` or `web/ui.html`, regenerate `src/help.dev` / `src/ui.dev` with `python tools/embed.py`.

## Docker

```sh
docker compose up -d --build      # build and run with the defaults: 1 CPU, 1 GiB, data in volume devdb-data
docker buildx build --platform linux/amd64,linux/arm64 -t ghcr.io/d-osc/dev-db:0.1.0 --push .
# The runtime image has no python3, so the suites run in a throwaway root shell with the repo mounted:
docker run --rm --user root --entrypoint bash -v "$PWD:/src:ro" devdb:0.1.0 -c \
  'apt-get update && apt-get install -y --no-install-recommends python3 openssl; mkdir /w; cp -r /src/tests /src/clients /w/; cd /w/tests && python3 run_all.py /usr/local/bin/devdb'
```

- The image `CMD` is the documented default (`--workers 1 --query-threads 0 --query-memory-mb 64 --max-memory-mb 704
  --max-rss-mb 832 --sync always`). Keep it, `compose.yaml`, the Docker section of README.md and docs/OPERATIONS.md in step.
- The image compiles with clang 18 from Ubuntu 24.04, so run the suites on that binary, not only on the host build.
- On this ARM64 host the amd64 image runs under emulation (about ten times slower). Start-up waits in tests must be
  generous enough for it: `ts.start` allows 25 s, `test_paged.start` 30 s, and `wait_for` treats an error reply as not ready.
- The image downloads DevLang by checksum, so bump the version and both checksums together.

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
- The parser stops at 32 nested frames: a long `else if` chain counts each branch, so move branch bodies into helper
  functions (see `router.run`) instead of adding nested blocks to the chain.
- Reserved-looking names fail to parse as functions: `new`, `str`, `int`, `float`.
- Hex literals must fit in i64; write `~(0 as u64)` instead of `0xFFFFFFFFFFFFFFFF`.
- String escapes: only `\n \r \t \0 \" \' \\ \$`; `${...}` interpolates, so escape `$` as `\$`.
- No global variables: shared state is passed as pointers (`*exec.DB`, `*conn.Conn`, ...).
- Cross-module calls are not inlined without LTO; keep hot loops on raw pointers.
- In this environment bash heredocs drop backslashes; write `.dev` files with the editor tool.
- OS code lives only in `src/platform/{windows,linux}/sys.dev` (same API); modules `use "os/sys"`.
- Linux: `-D_POSIX_C_SOURCE=199506L` keeps pthread.h from declaring `pthread_rwlock_*` so sys.dev can
  declare them with `*void`; glibc's `__pthread_*` aliases are compat-only and do not link.
  DevLang uses `cc` (gcc) unless `--cc clang` is passed.
- Never type-pun (e.g. `(&i64var) as *f64`): builds rely on strict aliasing. Floats live in their own
  arrays (`Col.fval`, `Plan.fv`, search scores as `*f64`). Punning once made clang -O3 miscompile on Linux.
- Windows TLS: SChannel only accepts keys in a Windows key store, so the PFX key is imported into the user store
  (`PFXImportCertStore` with CRYPT_USER_KEYSET) and deleted again (`forget_key`) once AcquireCredentialsHandle has
  loaded it. Linux needs `libssl-dev` at build time.
- To test Linux on this Windows machine: Docker Desktop + an ubuntu:24.04 container with clang, lld,
  python3, Rust (build DevLang from source), then `./build.sh && python3 tests/run_all.py`.

## Raft and memory limits

- `raft.dev` handles fixed groups of three or five voters. See `docs/RAFT.md` for the private network,
  storage and restart constraints. Keep application writes on the committed path in `apply_to`.
  `raftwire.dev` must verify the destination pin through `raftcert.c` before transmitting the token.
  Compaction requires every voter to have persisted the prefix. Never reduce that test to a majority.
  Keep absolute Raft indices separate from offsets relative to the snapshot base.
  See `docs/SOAK.md` for the opt-in 72-hour load driver.
  `raftlog.dev` owns the journal, persisted votes and commit position. Never route it through standalone WAL repair.
- `src/platform/memory.c` wraps raw heap allocations when either limit is enabled. Keep the callback in
  `exec.bounded_read` synchronous. It can abort during parsing or reads and can hold only tracked read locks.
  Mutations, subscriptions, replay and tasks on other threads must stay outside that scope.
  Heap and RSS thresholds are admission limits. Pair every successful dbmem_claim with dbmem_return.
  Do not fail or unwind an in-flight mutation just because it crossed a configured threshold.
  Check the adapter and context fields of the generated native callable for `fn(i64) i64` on compiler upgrades.
  Run both `test_memory.py` and `test_raft.py` after changes to the parser, allocator, executor or native ABI.
- The build scripts also link `src/platform/linux/clock.c` on Linux to expose CLOCK_MONOTONIC to DevLang.

## Code map

`sys` OS layer · `buf` byte buffer + JSON writer · `vec` vectors/bitmaps · `strmap` interning dictionary ·
`json` scanner · `text` tokenizer · `store` columnar storage · `query` DQL parser · `engine` filter/sort/search ·
`exec` commands, watch, WAL, transactions, join, backup, replication (leader) · `repl` replication (follower) ·
`conn` connection state · `server` network · `mcp` MCP server · `bench` benchmarks · `help`/`ui` generated by tools/embed.py ·
`sql` SQL → DQL · `index` sorted numeric index · `page` file-backed memory for `--paged` · `stream` blocking client
connection (optional TLS) · `router` sharding (`devdb router`) · `tls/tls` per-platform TLS (SChannel / OpenSSL / none) ·
Router rebalance keeps ids stable: a moved document stores its original global id in `_gid` on the new shard;
the router shows `_gid` as `id`, hides the field, routes moved ids through its id → shard table (`where_is` / `remember`,
reloaded at start by `load_moved`) and falls back to `where _gid in [...]` on every shard when the table does not know.
`par` thread pool for parallel scans inside one query (`engine.par_run`, `--query-threads`) ·
`ckpt` binary checkpoint written by `checkpoint`, `compact` and the automatic checkpointer (`--checkpoint-mb`); compact
rebuilds indexes with `store.rx_build/rx_swap/rx_clear_dirty` while writers keep going; WAL line
`#ckpt <id>` loads `devdb-<id>.ckpt` at startup, and `db.wbase` is the log position at the start of the WAL file.

Checkpoints run while writers keep going: any new store code that changes a row must call `store.touch(c, row)`
(under the collection write lock), and code that wipes a collection must go through `coll_reset`, or the checkpoint
will miss the change. `test_ckpt_live` checks this end to end.

Large collection arrays go through `page.alloc/grow/free(pg, p, size)`: an array is mapped iff a pager is set and its size
is at least 1 MB, so always pass the same size that was allocated.

WAL v1 begins with #wal 1 and checksums every subsequent line, including metadata.
Legacy WAL and DEVDBCK3 are upgraded on checkpoint. See docs/OPERATIONS.md for offline promotion.
`monitor` records per-worker query statistics at server dispatch and exposes GET /metrics.

Lock order: `db.cklk` (if needed) → `db.lock` → `coll.lock` → `db.walk` → `db.synclk`. Writers emit watch events while holding the collection
write lock, so event order equals commit order.
