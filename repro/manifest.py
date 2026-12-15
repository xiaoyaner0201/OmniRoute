#!/usr/bin/env python3
"""Per-file manifest of a `docker save` archive, without loading the image.

Layers are applied in manifest order and whiteouts (`.wh.<name>`, `.wh..wh..opq`)
are honoured, so the result is the image's final filesystem. Output: JSON object
path -> [type, octal mode, size, sha256 | ->linktarget | -], plus a sha256sum-style
text file for regular files. Two builds of the same source can be compared by diffing
these files.
"""
import hashlib
import json
import os
import sys
import tarfile


def manifest(archive):
    files = {}
    with tarfile.open(archive, 'r:*') as outer:
        mf = outer.extractfile('manifest.json')
        assert mf is not None
        m = json.load(mf)
        if not isinstance(m, list) or len(m) != 1:
            raise SystemExit('expected a docker save archive of exactly one image')
        for layer in m[0]['Layers']:
            with tarfile.open(fileobj=outer.extractfile(layer), mode='r|*') as tf:
                for t in tf:
                    name = (t.name[2:] if t.name.startswith('./') else t.name).rstrip('/')
                    d, b = os.path.split(name)
                    if b == '.wh..wh..opq':
                        for k in [k for k in files if k.startswith(d + '/')]:
                            del files[k]
                        continue
                    if b.startswith('.wh.'):
                        gone = os.path.join(d, b[4:])
                        files.pop(gone, None)
                        for k in [k for k in files if k.startswith(gone + '/')]:
                            del files[k]
                        continue
                    if t.isfile():
                        h = hashlib.sha256()
                        f = tf.extractfile(t)
                        assert f is not None
                        for blk in iter(lambda: f.read(1 << 20), b''):
                            h.update(blk)
                        v = h.hexdigest()
                    elif t.issym() or t.islnk():
                        v = '->' + t.linkname
                    else:
                        v = '-'
                    kind = 'f' if t.isfile() else 'l' if (t.issym() or t.islnk()) else 'd' if t.isdir() else 'o'
                    files[name] = (kind, oct(t.mode & 0o7777), t.size if t.isfile() else 0, v)
    return files


def main():
    archive, out_json, out_sums = sys.argv[1:4]
    files = manifest(archive)
    with open(out_json, 'w') as f:
        json.dump(dict(sorted(files.items())), f, separators=(',', ':'))
    with open(out_sums, 'w') as f:
        for p, (kind, _mode, _size, v) in sorted(files.items()):
            if kind == 'f':
                f.write(f'{v}  {p}\n')
    print(json.dumps({'entries': len(files), 'regular_files': sum(1 for x in files.values() if x[0] == 'f')}))


if __name__ == '__main__':
    main()
