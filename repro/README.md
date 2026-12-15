# Reproducible image build

Tooling only. This branch holds a manually dispatched workflow that rebuilds the
OmniRoute runner image from any ref of this repository with every input that
otherwise drifts between builds pinned, and publishes:

- `ghcr.io/<owner>/omniroute-repro:<app version>-<12-char source tree id>` (public), and
- an artifact `manifest-<tag>` with a per-file sha256 list of the final image
  filesystem (`files.sha256`, `files.json`), the pinned Dockerfile, the build plan
  and the build log.

Two independent builds of the same source can then be compared file by file.

## Inputs

| input | effect |
|---|---|
| `source_ref` | branch/tag/commit of this repository to build |
| `expect_tree` | optional full git tree id; the build is refused if the checkout differs |
| `base_images` | every external `FROM` image as `name:tag@sha256:<digest>`; a missing pin refuses the build. Applied with `--build-context`, the Dockerfile is not edited |
| `npm_version` | replaces `npm install -g npm@latest` with that version |
| `apt_snapshot` | reads Debian packages from `snapshot.debian.org` at that timestamp (`YYYYMMDDTHHMMSSZ`) instead of the day's mirror; Valid-Until is disabled for old snapshots |
| `normalize_modes` | build context files 0644 (0755 if any exec bit), directories 0755, so the checkout method or umask does not leak into the image |
| `publish` | push to ghcr.io |

Pins are exact text replacements (`repro/pins.json`) applied to a copy of the
Dockerfile; each must match exactly the expected number of times or the build stops,
so an upstream rewording cannot silently drop a pin.

## What still differs between two builds

Next.js generates per-build random values (BUILD_ID, preview-mode keys, server-action
ids and their encryption key, `Date.now()` stamps) and webpack's chunk/module order can
vary on a cold cache. Those cannot be pinned without changing the source; a comparison
has to canonicalise them. Native modules (`*.node`), `package.json` files and the node
binary are expected to be byte-identical.

## Security

- Dispatch only (pushes to this branch just register the workflow; jobs are skipped).
- The build job, which runs third-party install/build scripts, has `contents: read`
  only. A separate publish job that never runs project code has `packages: write`.
- All actions are pinned by commit SHA.

## Run

```sh
gh workflow run repro-build.yml --ref repro-build \
  -f source_ref=<ref> -f expect_tree=<tree> \
  -f base_images='node:26.12.1-trixie-slim@sha256:<digest>' \
  -f npm_version=<x.y.z> -f apt_snapshot=<YYYYMMDDTHHMMSSZ>
```
