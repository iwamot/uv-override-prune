# uv-override-prune

[![pypi](https://img.shields.io/pypi/v/uv-override-prune.svg)](https://pypi.org/project/uv-override-prune/)
[![python](https://img.shields.io/pypi/pyversions/uv-override-prune.svg)](https://pypi.org/project/uv-override-prune/)

Detect prunable `override-dependencies` / `constraint-dependencies` entries in uv projects.

## Install

Requires `uv` on `PATH`, since the audit runs `uv lock`.

```bash
uv tool install uv-override-prune
```

Or run it without installing — useful for one-off checks:

```bash
uvx uv-override-prune
```

## Usage

```bash
# Detect prunable entries (default)
uv-override-prune                          # checks ./pyproject.toml
uv-override-prune path/to/pyproject.toml   # checks given file

# Remove prunable entries in place
uv-override-prune --fix
```

Example output:

```
=== override-dependencies (3 entries) ===
[KEEP]  aiohttp>=3.13.5  3.13.3
[PRUNE] httpx~=0.28      0.28.1
[SKIP]  foo===1.0        (unsupported-specifier)

Run with --fix to prune entries marked [PRUNE].
```

Exit codes:

| Code | Meaning |
|------|---------|
| `0`  | No prunable entries (or `--fix` succeeded) |
| `1`  | Prunable entries found (without `--fix`) |
| `2`  | `pyproject.toml` not found, unreadable or malformed, `--fix` could not write it, the output could not be written, or an entry marked `[ERROR]` (the audit is incomplete, even when other entries were pruned) |

## Why

uv lets you pin a transitive dependency version via `[tool.uv] override-dependencies` and `constraint-dependencies`.

A common reason to reach for these is CVE mitigation: a vulnerability is disclosed in a transitive package, and you force the patched minimum version while direct deps catch up.

Once they do, the entry is no longer doing anything — but it's easy to forget which ones are still load-bearing. Stale overrides become a judgment cost at every audit or upgrade ("is this still needed, or just history?").

`uv-override-prune` answers that mechanically: it checks whether what `uv lock` would resolve without the override already meets each entry's specifier, starting from the versions in your current `uv.lock`.

## How it works

For each candidate entry, the tool removes it in a temp copy of `pyproject.toml` and `uv.lock`, runs `uv lock` there, and looks at the resulting natural resolution. The entry is `[PRUNE]` when both of these hold, and `[KEEP]` otherwise:

- The resolved version satisfies the entry's specifier.
- It can't go past the entry's upper bound later, if there is one. Removing the only thing that enforces an upper bound is unsafe, even while no published version crosses it.

With 2.5.0 as the newest version of a package that one dependency requires, for example:

| Entry | Range the dependency declares | Resolves to | Verdict |
|---|---|---|---|
| `~=2.1` | `>=2.0,<3` | 2.5.0 | `[PRUNE]` |
| `~=2.1` | `~=2.0.0` | 2.0.9 | `[KEEP]`: below the entry |
| `~=2.1` | `>=2.0` | 2.5.0 | `[KEEP]`: 3.0 could come in later |
| `>=2.1` | `>=2.0` | 2.5.0 | `[PRUNE]`: no upper bound to protect |
| `==2.5.0` | `>=2.0,<3` | 2.5.0 | `[KEEP]`: 2.5.1 could come in later |

When several packages depend on the target, one of them declaring a low enough range is enough, since uv picks a version that satisfies them all. Only dependencies that apply in every environment count, so a range behind an environment marker doesn't.

`uv.lock` records the declared ranges only for local packages. For the others, the tool downloads the metadata file that the index serves next to the wheel. This happens only for entries with an upper bound that the local ranges don't settle.

Pruning an entry can lower the locked version, as long as the lower one still satisfies the entry's specifier. Such an entry is reported with both versions:

```
[PRUNE] urllib3>=1.26,<3  2.8.1 -> 1.26.20 (downgrade)
```

To hold on to the newer version, raise the lower bound of the entry before running `--fix`.

Starting from the existing `uv.lock` matters because `uv lock` keeps already-locked versions wherever it can. A from-scratch resolution would upgrade every package first, which can make an entry look redundant even though removing it in the real project would downgrade the package. To evaluate against the newest versions instead, run `uv lock --upgrade` before the tool. Without a `uv.lock`, the tool falls back to a from-scratch resolution and says so on stderr.

## Scope

- Targets entries in `[tool.uv] override-dependencies` and `constraint-dependencies`.
- Specifiers made of `>=`, `>`, `<=`, `<`, `==`, `~=` and `!=` are checked. Entries using `===` (alone or mixed) are skipped. A version that `!=` excludes is treated like what is past an upper bound while it is above the resolved version, and holds nothing once a later version is resolved.
- An override with extras (e.g. `httpx[http2]>=0.27`) is `[KEEP]` while no locked package asks for those extras, since removing it would remove what they install.
- Entries with an environment marker (e.g. `foo>=1.0; python_version >= "3.10"`) are skipped, since the natural `uv lock` resolution doesn't reflect the marker's intent.
- Scoped overrides (tables such as `{ package = { name = "httpx" }, dependencies = ["anyio>=4.0"] }`) are evaluated requirement by requirement, and pruned only when none of them is needed. One whose package is not locked, or not in the version it names, is `(unused)`. A dependency that the package does not declare itself is `[KEEP]` as `(added to httpx)`.
- When uv forked the resolution on environment markers and locked several versions of the package (one per fork), the entry is `[PRUNE]` only if every version satisfies it. `[KEEP]` lists the versions below the bound; `[PRUNE]` lists them all.
- An entry that repeats an earlier entry in the same section (same package and specifier, ignoring spelling) is reported as `[PRUNE]` with `(duplicate)`. The first copy is evaluated with every copy removed, so its verdict reflects the natural resolution and `--fix` leaves exactly one copy.

## Known limitations

- An entry with an upper bound is `[SKIP]`ped as `(no metadata: ...)` when the verdict depends on a package whose metadata file can't be read: one without a wheel, one from a git or direct URL source or a non-HTTPS index, one on an index that requires credentials or doesn't serve the file, or an old one that declares the target in a form that isn't a valid requirement, such as `pytz (>dev)`.
- An upper bound is `[KEEP]` when, apart from the entry, only an override or constraint enforces it, since both could otherwise be removed at once. The same goes for any upper bound on a package that another override also targets.
- The temp copy holds only `pyproject.toml` and `uv.lock`, so metadata that needs a build to read is out of reach. A project whose `dependencies`, `optional-dependencies`, or `requires-python` are declared `dynamic` has every entry `[SKIP]`ped as `(dynamic-metadata)`. A dynamic `version` is fine (the copy pins a placeholder) unless the entry names that package itself, such as a workspace member: `uv.lock` doesn't record the version, so the entry is `[SKIP]`ped the same way. `[tool.uv.sources]` path deps and workspaces, workspace members, and `[project] readme` are rewritten to absolute paths.
- One-at-a-time evaluation: if overrides interact (e.g. cascade redundancy, shared transitive deps), individual runs may miss some prunable entries. Re-run after applying removals to surface the next layer.

## License

MIT
