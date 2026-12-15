#!/usr/bin/env python3
"""Prepare a reproducible image build of an OmniRoute source checkout.

Steps (all fail closed):
  1. check the checkout's tree hash against --expect-tree (when given);
  2. normalise permission bits of the build context (files 0644, or 0755 when any
     exec bit is set; directories 0755) so the image does not depend on the
     checkout method or the builder's umask (Docker COPY keeps modes);
  3. apply the exact-text pins from pins.json to a copy of the Dockerfile;
  4. require every external FROM image to be pinned by digest and emit the
     matching --build-context flags (the Dockerfile itself is not changed).

Writes a JSON plan (buildx argv + what was applied) to --out.
"""
import argparse
import hashlib
import json
import os
import re
import subprocess
import sys

DIGEST_RE = re.compile(r'^sha256:[0-9a-f]{64}$')
NPM_RE = re.compile(r'^[0-9]+\.[0-9]+\.[0-9]+$')
SNAP_RE = re.compile(r'^[0-9]{8}T[0-9]{6}Z$')
REF_RE = re.compile(r'^[a-z0-9][a-z0-9._/-]*:[A-Za-z0-9._-]+$')


def die(msg):
    print(f'::error::{msg}', file=sys.stderr)
    sys.exit(1)


def tree_of(src):
    return subprocess.run(['git', '-C', src, 'rev-parse', 'HEAD^{tree}'], check=True,
                          capture_output=True, text=True).stdout.strip()


def normalize_modes(root):
    n = 0
    for d, dirs, files in os.walk(root):
        dirs[:] = [x for x in dirs if not (d == root and x == '.git')]
        os.chmod(d, 0o755)
        for f in files:
            p = os.path.join(d, f)
            if os.path.islink(p):
                continue
            m = os.lstat(p).st_mode
            os.chmod(p, 0o755 if m & 0o111 else 0o644)
            n += 1
    return n


def apply_pins(text, pins, values):
    applied = []
    for p in pins:
        v = values.get(p['input'], '')
        if not v:
            applied.append({'id': p['id'], 'applied': False})
            continue
        n = text.count(p['find'])
        if n != int(p.get('count', 1)):
            die(f"pin {p['id']}: found {n} occurrences in the Dockerfile, expected {p.get('count', 1)}; refusing to build")
        text = text.replace(p['find'], p['replace'].replace('{' + p['input'] + '}', v))
        applied.append({'id': p['id'], 'applied': True, 'value': v,
                        'find_sha256': hashlib.sha256(p['find'].encode()).hexdigest()[:16]})
    return text, applied


def external_froms(dockerfile_text):
    stages, refs = set(), []
    for line in dockerfile_text.splitlines():
        m = re.match(r'^\s*FROM\s+(?:--platform=\S+\s+)?(\S+)(?:\s+AS\s+(\S+))?', line, re.I)
        if not m:
            continue
        ref = m.group(1)
        if ref.lower() not in stages and ref not in refs:
            refs.append(ref)
        if m.group(2):
            stages.add(m.group(2).lower())
    return refs


def docker_hub_ref(ref):
    first = ref.split('/')[0]
    if '/' not in ref:
        return f'docker.io/library/{ref}'
    if '.' in first or ':' in first or first == 'localhost':
        return ref
    return f'docker.io/{ref}'


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--src', required=True)
    ap.add_argument('--expect-tree', default='')
    ap.add_argument('--base-images', default='', help='space/newline separated <ref>@sha256:<digest>')
    ap.add_argument('--npm-version', default='')
    ap.add_argument('--apt-snapshot', default='')
    ap.add_argument('--apt-mirror', default='http://snapshot.debian.org/archive')
    ap.add_argument('--normalize-modes', choices=['true', 'false'], default='true')
    ap.add_argument('--target', default='runner-base')
    ap.add_argument('--platform', default='linux/amd64')
    ap.add_argument('--image', required=True)
    ap.add_argument('--pins', required=True)
    ap.add_argument('--pinned-dockerfile', required=True)
    ap.add_argument('--out', required=True)
    a = ap.parse_args()

    if a.npm_version and not NPM_RE.match(a.npm_version):
        die('npm_version must look like 12.2.2')
    if a.apt_snapshot and not SNAP_RE.match(a.apt_snapshot):
        die('apt_snapshot must look like 20261115T000000Z')
    if not re.fullmatch(r'[a-z0-9-]+', a.target):
        die('bad target')
    if a.expect_tree and not re.fullmatch(r'[0-9a-f]{40}', a.expect_tree):
        die('expect_tree must be a full 40-hex tree id')

    tree = tree_of(a.src)
    commit = subprocess.run(['git', '-C', a.src, 'rev-parse', 'HEAD'], check=True, capture_output=True, text=True).stdout.strip()
    if a.expect_tree and tree != a.expect_tree:
        die(f'source tree is {tree}, expected {a.expect_tree}')

    with open(os.path.join(a.src, 'package.json')) as f:
        version = json.load(f)['version']

    modes = normalize_modes(a.src) if a.normalize_modes == 'true' else None

    with open(a.pins) as f:
        pins = json.load(f)['pins']
    with open(os.path.join(a.src, 'Dockerfile')) as f:
        original = f.read()
    text, applied = apply_pins(original, pins, {'npm_version': a.npm_version, 'apt_snapshot': a.apt_snapshot})
    with open(a.pinned_dockerfile, 'w') as f:
        f.write(text)

    given = {}
    for item in a.base_images.split():
        ref, _, dg = item.partition('@')
        if not REF_RE.match(ref) or not DIGEST_RE.match(dg):
            die(f'base image must be <name>:<tag>@sha256:<64 hex>, got {item!r}')
        given[ref] = dg
    contexts, missing = [], []
    for ref in external_froms(text):
        if '@sha256:' in ref:
            continue
        if ref not in given:
            missing.append(ref)
            continue
        contexts += ['--build-context', f'{ref}=docker-image://{docker_hub_ref(ref)}@{given[ref]}']
    if missing:
        die('base images not pinned by digest (pass them in base_images): ' + ', '.join(missing))
    unused = sorted(set(given) - set(external_froms(text)))
    if unused:
        die('base_images names that the Dockerfile does not use: ' + ', '.join(unused))

    build_args = {
        'OMNIROUTE_USE_TURBOPACK': '0',
        'OMNIROUTE_BUILD_MEMORY_MB': '12288',
        'OMNIROUTE_BUILD_WORKERS': '2',
    }
    if a.apt_snapshot:
        build_args['APT_MIRROR'] = a.apt_mirror
    argv = ['docker', 'buildx', 'build', '--progress', 'plain', '--platform', a.platform,
            '--file', a.pinned_dockerfile, '--provenance=false', '--sbom=false',
            '--label', f'org.opencontainers.image.revision={commit}',
            '--label', f'org.opencontainers.image.version={version}',
            '--label', 'org.opencontainers.image.source=https://github.com/' + os.environ.get('GITHUB_REPOSITORY', ''),
            '--label', f'io.github.repro.source-tree={tree}',
            '--target', a.target, '-t', a.image] + contexts
    for k, v in sorted(build_args.items()):
        argv += ['--build-arg', f'{k}={v}']
    argv += ['--load', a.src]

    plan = {'commit': commit, 'tree': tree, 'version': version, 'normalized_files': modes,
            'pins': applied, 'base_images': given, 'build_args': build_args, 'target': a.target,
            'platform': a.platform, 'image': a.image, 'argv': argv}
    with open(a.out, 'w') as f:
        json.dump(plan, f, indent=1)
    print(json.dumps({k: v for k, v in plan.items() if k != 'argv'}, indent=1))


if __name__ == '__main__':
    main()
