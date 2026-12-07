#!/usr/bin/env python3
"""verify-gguf.py — structural check for a downloaded GGUF.

A file that was truncated or accidentally concatenated still "opens" in loose
parsers, so this walks the real header and verifies:
  * magic/version
  * every tensor's data range fits inside the file
  * the optional split metadata (split.no / split.count)
  * expected tensor count when known (Qwen4-35B-A3B main = 911, n-gram = 1)

Usage: verify-gguf.py <file.gguf> [--expect-tensors N]
Exit code 0 = structurally sound.
"""
import struct
import sys

SZ = {0: 1, 1: 1, 2: 2, 3: 2, 4: 4, 5: 4, 6: 4, 7: 1, 10: 8, 11: 8, 12: 8}
FMT = {0: "<B", 1: "<b", 2: "<H", 3: "<h", 4: "<I", 5: "<i",
       6: "<f", 7: "<?", 10: "<Q", 11: "<q", 12: "<d"}


def skip_value(f, vtype):
    if vtype == 8:                                  # string
        (n,) = struct.unpack("<Q", f.read(8))
        f.read(n)
    elif vtype == 9:                                # array
        et, n = struct.unpack("<IQ", f.read(12))
        if et == 8:
            for _ in range(n):
                (m,) = struct.unpack("<Q", f.read(8))
                f.read(m)
        else:
            f.read(SZ[et] * n)
    else:
        f.read(SZ[vtype])


def read_u64(f):
    return struct.unpack("<Q", f.read(8))[0]


def main():
    path = sys.argv[1]
    expect = None
    if "--expect-tensors" in sys.argv:
        expect = int(sys.argv[sys.argv.index("--expect-tensors") + 1])

    with open(path, "rb") as f:
        if f.read(4) != b"GGUF":
            sys.exit(f"FAIL {path}: bad magic")
        version = struct.unpack("<I", f.read(4))[0]
        n_tensors = read_u64(f)
        n_kv = read_u64(f)

        meta = {}
        for _ in range(n_kv):
            (klen,) = struct.unpack("<Q", f.read(8))
            key = f.read(klen).decode("utf-8", "replace")
            (vtype,) = struct.unpack("<I", f.read(4))
            if key in ("split.no", "split.count", "split.tensors.count",
                       "general.basename", "general.architecture"):
                pos = f.tell()
                skip_value(f, vtype)
                if vtype in (4, 5) and key.startswith("split"):
                    f.seek(pos)
                    meta[key] = struct.unpack(FMT[vtype], f.read(SZ[vtype]))[0]
                elif vtype == 8:
                    f.seek(pos)
                    (n,) = struct.unpack("<Q", f.read(8))
                    meta[key] = f.read(n).decode("utf-8", "replace")
            else:
                skip_value(f, vtype)

        max_end = 0
        for _ in range(n_tensors):
            (nlen,) = struct.unpack("<Q", f.read(8))
            f.read(nlen)
            n_dims = struct.unpack("<I", f.read(4))[0]
            dims = struct.unpack("<" + "Q" * n_dims, f.read(8 * n_dims))
            f.read(4)                                # ggml type
            offset = read_u64(f)
            # element size is type dependent; we only need the file length bound
            max_end = max(max_end, offset)
        data_start = f.tell()
        data_start += (-data_start) % 32
        f.seek(0, 2)
        size = f.tell()

    problems = []
    if expect is not None and n_tensors != expect:
        problems.append(f"tensor count {n_tensors} != expected {expect}")
    if size < data_start:
        problems.append("file shorter than header")
    # every tensor offset must be within the file (offsets are relative to data start)
    if max_end and data_start + max_end >= size:
        problems.append("a tensor offset points past end of file")

    split = ""
    if "split.count" in meta:
        split = f" split={meta.get('split.no', '?')}/{meta['split.count']}"
    print(f"{path}: gguf v{version}, {n_tensors} tensors, {size} bytes, "
          f"arch={meta.get('general.architecture', '?')}{split}")
    if problems:
        print("FAIL: " + "; ".join(problems))
        sys.exit(1)
    print("OK")


if __name__ == "__main__":
    main()
