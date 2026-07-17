# Research: `install_from_github()` consistency check for the ROCmFP4 backend

**Date:** 2026-07-13
**Question:** How does the lemonade fork's `install_from_github()` consistency
check relate `backend_versions.json`'s `llamacpp-rocmfp4.rocm` value to the
staged rocmfp4 backend? What version-string formats pass? Does `--use-local`
introduce a new failure mode?

**Scope:** Local primary sources only — the fork at
`/home/rute/ai/projgit/lemonade`. No web lookups.

---

## TL;DR verdicts

- **Sub-question 2:** A SHA-derived version string **IS viable.** The check is
  a plain string `!=` between `version.txt` and `backend_versions.json`'s
  `llamacpp-rocmfp4.rocm`. No regex, no parser. Any string passes as long as
  both places hold the identical bytes.
- **Sub-question 3:** `--use-local` **DOES NOT** introduce a new
  consistency-check failure mode. The version string is operator-controlled
  (`BACKEND_VERSION` env / `--version` flag), never derived from `git rev-parse`
  or `git describe` inside the image. Removing the in-image `.git` dir is
  harmless because nothing reads it for versioning.

---

## Sub-question 1: Exact consistency-check logic

### Where the check lives

The function is `BackendUtils::install_from_github` in
`src/cpp/server/backends/backend_utils.cpp:441`. It is called from
`BackendManager::install_backend` at
`src/cpp/server/backend_manager.cpp:700`, which is in turn called by
`RoCmFP4Server::load` at
`src/cpp/server/backends/rocmfp4/rocmfp4_server.cpp:105`.

### The load-bearing comparison

`src/cpp/server/backends/backend_utils.cpp:441-486` (key lines quoted):

```cpp
441:     void BackendUtils::install_from_github(const BackendSpec& spec,
442:                                            const std::string& expected_version,
443:                                            const std::string& repo,
444:                                            const std::string& asset_pattern,
445:                                            const std::string& backend,
446:                                            DownloadProgressCallback progress_cb) {
447:         std::string install_dir;
448:         std::string version_file;
449:         std::string exe_path = find_external_backend_binary(spec.recipe, backend);
450:         bool needs_install = exe_path.empty();
451:
452:         if (needs_install) {
453:             install_dir = get_install_directory(spec.recipe, backend);
454:             version_file = get_version_file(install_dir);
455:
456:             // Check if already installed with correct version
457:             exe_path = find_executable_in_install_dir(install_dir, spec.binary);
458:             needs_install = exe_path.empty();
459:
460:             if (!needs_install && fs::exists(version_file)) {
461:                 std::string installed_version;
462:                 std::ifstream vf(version_file);
463:                 std::getline(vf, installed_version);
464:                 vf.close();
465:
466:                 if (installed_version != expected_version) {
467:                     LOG(INFO, spec.log_name()) << "Upgrading " << spec.binary << " from " << installed_version
468:                             << " to " << expected_version << std::endl;
469:                     needs_install = true;
...
476:             } else if (!needs_install && !expected_version.empty()) {
477:                 // If the executable exists but version.txt is missing, SystemInfo
478:                 // reports update_required because it cannot prove the installed
479:                 // binary matches the current Lemonade baseline. Treat this like a
480:                 // version mismatch rather than a 0B no-op completion.
481:                 LOG(INFO, spec.log_name()) << "Installed executable is missing version.txt; reinstalling "
482:                         << spec.binary << " version " << expected_version << std::endl;
483:                 needs_install = true;
...
485:             }
486:         }
```

**The check is `installed_version != expected_version` at line 466** — a plain
`std::string !=` between:

- **`installed_version`** — the first line of
  `/root/.cache/lemonade/bin/llamacpp-rocmfp4/rocm/version.txt` (read via
  `std::getline` at lines 462-463, so the trailing newline is stripped).
- **`expected_version`** — the `backend_versions.json` value for
  `llamacpp-rocmfp4.rocm`, threaded through:
  - `BackendManager::get_version_from_config` at
    `src/cpp/server/backend_manager.cpp:325-342` (reads
    `backend_versions_[recipe][resolved_backend]`).
  - `BackendManager::get_install_params` at
    `src/cpp/server/backend_manager.cpp:507-531`, which calls
    `resolve_user_version` then passes the result as `params.version`.
  - `install_from_github(*spec, params.version, ...)` at
    `src/cpp/server/backend_manager.cpp:700-701`.

There is **no** comparison against a git SHA baked into the image, and **no**
comparison against `contrib/rocmfp4/version.txt` directly. The only on-disk
file the runtime check reads is the image's
`/root/.cache/lemonade/bin/llamacpp-rocmfp4/rocm/version.txt`.

### How `version.txt` gets into the image

The main lemonade Dockerfile writes it **from `backend_versions.json`**, not
from `contrib/rocmfp4/version.txt`:

`Dockerfile:73-82`:
```
73: # Pre-install ROCmFP4 llama-server binary, ROCm runtime libs, and ggml libs.
74: # Must include a version.txt file matching backend_versions.json, otherwise
75: # install_from_github() treats a bare binary as a version mismatch and deletes it.
76: COPY --from=builder /app/contrib/rocmfp4/llama-rocmfp4-server /root/.cache/lemonade/bin/llamacpp-rocmfp4/rocm/llama-rocmfp4-server
77: COPY --from=builder /app/contrib/rocmfp4/rocm-libs /root/.cache/lemonade/bin/llamacpp-rocmfp4/rocm/rocm-libs/
78: COPY --from=builder /app/contrib/rocmfp4/libggml*.so* /root/.cache/lemonade/bin/llamacpp-rocmfp4/rocm/
79: COPY --from=builder /app/contrib/rocmfp4/libllama*.so* /root/.cache/lemonade/bin/llamacpp-rocmfp4/rocm/
80: COPY --from=builder /app/contrib/rocmfp4/libmtmd*.so* /root/.cache/lemonade/bin/llamacpp-rocmfp4/rocm/
81: RUN ROCMFP4_VERSION=$(jq -r '.["llamacpp-rocmfp4"].rocm' ./resources/backend_versions.json) && \
82:     echo "$ROCMFP4_VERSION" > /root/.cache/lemonade/bin/llamacpp-rocmfp4/rocm/version.txt
```

Note lines 76-80 COPY the binary and libs from `contrib/rocmfp4/` but do **not**
COPY `contrib/rocmfp4/version.txt`. Line 81-82 writes `version.txt` fresh from
`backend_versions.json`. So at runtime, `installed_version` and
`expected_version` both derive from the same JSON at the same build — the
content comparison is a **tautology for a freshly-built image**. The check
effectively degrades to "is `version.txt` present and non-empty" (the
`else if` at line 476-485 covers the missing-file case).

### What `contrib/rocmfp4/version.txt` is for

It is a staging-side record written by
`scripts/build-llamacpp-rocmfp4/build-and-stage.sh:174`:
```bash
173: # 2d. version.txt
174: echo "$BACKEND_VERSION" > "$CONTRIB/version.txt"
```
It is **not** consumed by the main Dockerfile and **not** read at runtime. Its
purpose is to be the source of truth that the auto-bump commit copies into
`backend_versions.json` so that the Dockerfile's line-81 write labels the
image with the version that actually reflects the staged binary. The
consistency between `contrib/rocmfp4/version.txt` and `backend_versions.json`
is enforced by the auto-bump process (per `CONTEXT.md`), **not** by any
runtime check.

### Current values

- `src/cpp/resources/backend_versions.json:124-126`:
  ```json
  "llamacpp-rocmfp4": {
    "rocm": "b1293"
  },
  ```
- `contrib/rocmfp4/version.txt` (on disk): `b1293` (6 bytes incl. newline).

---

## Sub-question 2: Version-string format

### Verdict: a SHA-derived version string IS viable.

The check is `installed_version != expected_version` — a plain `std::string`
equality. There is **no regex, no parser, no pattern match** anywhere in the
path. Any byte string passes as long as:

1. `backend_versions.json`'s `llamacpp-rocmfp4.rocm` value, and
2. the first line of the image's
   `/root/.cache/lemonade/bin/llamacpp-rocmfp4/rocm/version.txt`

hold the identical bytes. Since the Dockerfile writes (2) from (1) at build
time (Dockerfile:81-82), they are always identical for a freshly-built image
regardless of format.

A short git SHA like `4795079b0` would pass. So would `b1293`, `v1.2.3`,
`deadbeef`, or any arbitrary string. The only format-related subtlety:

- `std::getline(vf, installed_version)` (backend_utils.cpp:463) reads only the
  first line, stripping the trailing `\n`. The Dockerfile's
  `echo "$VAR" > file` appends a single `\n`. So `"4795079b0\n"` on disk
  becomes `"4795079b0"` in memory, matching the JSON value `"4795079b0"`. No
  newline mismatch.
- A version string containing an embedded newline would be truncated at the
  first newline by `getline`. A SHA string has no newline, so it's safe.

### What happens on mismatch

If `installed_version != expected_version` (line 466) or `version.txt` is
missing (line 476), `needs_install` is set to `true` and `install_from_github`
attempts a **fresh download from GitHub**. The download URL is built at
`backend_utils.cpp:556-557`:

```cpp
556:             const std::string base_download_url = "https://github.com/" + repo + "/releases/download/" +
557:                                                   expected_version + "/";
```

with `repo = "lemonade-sdk/llama.cpp"` (from
`rocmfp4_server.cpp:75`) and `filename = "llama-rocmfp4-" + version +
"-linux-x64.tar.gz"` (from `rocmfp4_server.cpp:79`). So a mismatch triggers a
GET against
`https://github.com/lemonade-sdk/llama.cpp/releases/download/<version>/llama-rocmfp4-<version>-linux-x64.tar.gz`.

**Failure mode for a SHA string:** if the version strings ever fall out of
sync (e.g. auto-bump forgot to update `backend_versions.json`), the mismatch
path tries to download a GitHub release tagged with the SHA. No such release
exists for `lemonade-sdk/llama.cpp` at a rocmfp4 SHA tag → HTTP 404 →
exception thrown → `install_backend` throws → `RoCmFP4Server::load` fails →
model load fails. This is a hard failure, not a warning and not a skip.

**Note on `resolve_user_version` passthrough:** if the user sets
`backends.llamacpp-rocmfp4.rocm_bin` in `config.json` to a bare version tag
(not a path, not `"builtin"`, not `"latest"`),
`src/cpp/server/backend_manager.cpp:485-486` passes it through as
`expected_version`:
```cpp
485:     // Otherwise: a bare upstream release tag (e.g. "b8664"). Pass through.
486:     return raw;
```
In that case `expected_version` comes from the user's `config.json`, not
`backend_versions.json`, and the tautology breaks — a mismatch becomes
possible and triggers the download path above. This is a user-driven flow,
not the auto-bump flow, but it's the one scenario where the content of
`version.txt` actually matters at runtime.

---

## Sub-question 3: `--use-local` interaction

### Verdict: `--use-local` DOES NOT introduce a new consistency-check failure mode.

### What `--use-local` does

`scripts/build-llamacpp-rocmfp4/build-and-stage.sh:106-134`:

```bash
106:     if [[ $USE_LOCAL -eq 1 ]]; then
107:         # Copy the local tree into the build context as ./rocmfp4-src so we
108:         # can COPY it into the image and avoid the in-image git clone.
109:         echo "==> Copying local tree into build context"
110:         rm -rf "$HERE/rocmfp4-src"
111:         rsync -a --exclude='.git' --exclude='build*' "$ROCMFP4_ROOT"/ "$HERE/rocmfp4-src"/
112:
113:         # Inject COPY + override the clone inside a wrapper Dockerfile.
114:         cat > "$HERE/Dockerfile.local" <<EOF
115: $(cat "$HERE/Dockerfile")
116: EOF
117:         # Replace the git clone RUN with a COPY from local context.
118:         python3 - <<PYEOF
...
123: src = re.sub(
124:     r"RUN git clone -b \\\${BRANCH} --single-branch --recursive \\\${REPO} \.",
125:     "COPY rocmfp4-src/ /opt/llama.cpp/",
126:     src,
127: )
...
131:         BUILD_FILE="$HERE/Dockerfile.local"
132:     else
133:         BUILD_FILE="$HERE/Dockerfile"
134:     fi
```

It patches the rocmfp4 image Dockerfile
(`scripts/build-llamacpp-rocmfp4/Dockerfile:53`) — replacing
`RUN git clone -b ${BRANCH} --single-branch --recursive ${REPO} .`
with `COPY rocmfp4-src/ /opt/llama.cpp/` — and the `rsync` at line 111
excludes `.git` from the copied tree.

### Why this is harmless for the consistency check

1. **Nothing in the build pipeline derives a version from git.** A grep for
   `git rev-parse`, `git describe`, and `git log` across
   `scripts/build-llamacpp-rocmfp4/` returns zero matches. The version string
   is purely operator-controlled: `BACKEND_VERSION` env var (default `b1293`,
   `build-and-stage.sh:25`) or `--version` flag (`build-and-stage.sh:71`),
   written verbatim to `contrib/rocmfp4/version.txt` at line 174.

2. **The rocmfp4 image Dockerfile does not write a `version.txt` or run any
   version-deriving git command.** Its only git commands are
   `git clean -xdf` and `git submodule update --recursive` at lines 58-59,
   both build-step operations that don't depend on `.git` being present in
   the COPY'd tree (and indeed `git clean` would be a no-op without `.git`).
   The runtime stage (lines 89-136) copies `/usr/local/` and binaries; no
   version file is produced inside the rocmfp4 image.

3. **The main lemonade Dockerfile writes `version.txt` from
   `backend_versions.json`** (Dockerfile:81-82), not from any git SHA in the
   rocmfp4 image. The rocmfp4 image's `.git` dir (or lack thereof) has no
   influence on this write.

4. **The runtime consistency check reads `version.txt`, not a git-derived
   SHA.** See sub-question 1: `installed_version` comes from
   `std::getline` on `version.txt`, never from `git rev-parse` inside the
   container.

### What `--use-local` removes

It removes the in-image `.git` directory (via the `rsync --exclude='.git'` at
`build-and-stage.sh:111` and the COPY-instead-of-clone patch). If anything in
the build or runtime pipeline did `git rev-parse` / `git describe` inside the
container to derive a version, that would break under `--use-local`. But
nothing does. The build's `git clean -xdf` / `git submodule update` at
`Dockerfile:58-59` would also fail without `.git`, but these run in the
builder stage **before** the `COPY rocmfp4-src/` replaces the clone —
actually, looking again: with `--use-local`, the `RUN git clone ...` line is
replaced by `COPY rocmfp4-src/ /opt/llama.cpp/`, so lines 58-59
(`git clean -xdf && git submodule update --recursive`) would run against a
tree with no `.git` and fail.

**This is a potential build-time failure, not a consistency-check failure.**
If `--use-local` is used and the rocmfp4 Dockerfile's `git clean` / `git
submodule update` lines execute, they would error because `.git` is absent.
However, this is a build-stage issue (the rocmfp4 docker image build), not a
runtime consistency-check issue, and it would surface as a `docker buildx
build` failure during ROCmFP4 staging — long before the main lemonade
Dockerfile or `install_from_github` ever run. It is also possible the
`git clean` / `git submodule update` lines are themselves patched out by the
operator's workflow, or that the local tree already has submodules checked
out (the `rsync` copies them in). I did not find evidence that
`build-and-stage.sh` patches lines 58-59, only line 53. This is flagged
below as an uncertainty.

---

## Uncertainties / things I couldn't determine from source alone

1. **`--use-local` vs. `git clean` / `git submodule update` in the rocmfp4
   Dockerfile.** `build-and-stage.sh` only patches line 53
   (`RUN git clone ...`) of `scripts/build-llamacpp-rocmfp4/Dockerfile`. Lines
   58-59 (`RUN git clean -xdf && git submodule update --recursive && patch ...`)
   still execute. Without `.git` (excluded by the `rsync` at
   `build-and-stage.sh:111`), `git clean -xdf` would print `fatal: not a
   git repository` and the `&&` chain would abort the RUN. **However**, this
   would manifest as a `docker buildx build` failure during ROCmFP4 staging
   (Gate-A-adjacent), not as a consistency-check failure at runtime. I could
   not confirm from the source alone whether (a) the operator's local tree
   always has submodules populated so `git submodule update` is a no-op, (b)
   `set -e` + the `&&` chain makes `git clean`'s failure abort the build, or
   (c) there's an unpatched dependency on `.git` that the script doesn't
   handle. This warrants a test build with `--use-local` to confirm. It does
   not affect the verdict on sub-question 3's runtime consistency-check
   angle.

2. **Whether `lemonade-sdk/llama.cpp` ever publishes releases at SHA tags.**
   The mismatch fallback at `backend_utils.cpp:556-557` builds a URL against
   `https://github.com/lemonade-sdk/llama.cpp/releases/download/<version>/...`.
   If the auto-bump ever produces a SHA that has no corresponding GitHub
   release, a mismatch (triggered by user `rocm_bin` override or a missing
   `version.txt`) would 404. I could not verify from local sources whether
   such releases exist; this is a runtime concern only when the tautology
   breaks (see sub-question 2's note on `resolve_user_version`).

3. **The `clear_bin_if_lemonade_below` key.** `backend_versions.json:127`
   contains `"clear_bin_if_lemonade_below": "9.4.0"`. I did not trace whether
   this gates the rocmfp4 install flow. It appears unrelated to the
   `install_from_github` version-string check for rocmfp4 (which has its own
   `llamacpp-rocmfp4.rocm` key), but I did not exhaustively rule out an
   interaction.

---

## Key file:line references (quick index)

| What | Where |
|---|---|
| `install_from_github` definition | `src/cpp/server/backends/backend_utils.cpp:441` |
| The `!=` consistency check | `src/cpp/server/backends/backend_utils.cpp:466` |
| Missing-`version.txt` branch | `src/cpp/server/backends/backend_utils.cpp:476-485` |
| `getline` reads first line of `version.txt` | `src/cpp/server/backends/backend_utils.cpp:463` |
| Download URL construction (mismatch fallback) | `src/cpp/server/backends/backend_utils.cpp:556-557` |
| `get_version_file` (path helper) | `src/cpp/server/backends/backend_utils.cpp:384-386` |
| Call site from `install_backend` | `src/cpp/server/backend_manager.cpp:700-701` |
| `get_install_params` threads version through | `src/cpp/server/backend_manager.cpp:507-531` |
| `get_version_from_config` reads `backend_versions.json` | `src/cpp/server/backend_manager.cpp:325-342` |
| `resolve_user_version` bare-tag passthrough | `src/cpp/server/backend_manager.cpp:485-486` |
| `RoCmFP4Server::load` triggers install | `src/cpp/server/backends/rocmfp4/rocmfp4_server.cpp:105` |
| `RoCmFP4Server::get_install_params` (repo + filename) | `src/cpp/server/backends/rocmfp4/rocmfp4_server.cpp:73-84` |
| Dockerfile writes `version.txt` from JSON | `Dockerfile:81-82` |
| Dockerfile comment on the check | `Dockerfile:73-75` |
| `backend_versions.json` rocmfp4 entry | `src/cpp/resources/backend_versions.json:124-126` |
| `build-and-stage.sh` writes `contrib/rocmfp4/version.txt` | `scripts/build-llamacpp-rocmfp4/build-and-stage.sh:173-174` |
| `BACKEND_VERSION` default | `scripts/build-llamacpp-rocmfp4/build-and-stage.sh:25` |
| `--use-local` patch logic | `scripts/build-llamacpp-rocmfp4/build-and-stage.sh:106-134` |
| `rsync` excludes `.git` | `scripts/build-llamacpp-rocmfp4/build-and-stage.sh:111` |
| rocmfp4 Dockerfile `git clone` line (patched) | `scripts/build-llamacpp-rocmfp4/Dockerfile:53` |
| rocmfp4 Dockerfile `git clean`/`submodule update` (unpatched) | `scripts/build-llamacpp-rocmfp4/Dockerfile:58-59` |
