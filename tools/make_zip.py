# -*- coding: utf-8 -*-
"""把目录打成 zip；用 Python 的 zipfile 写入 UTF-8 文件名标记，
避免 Windows 自带压缩在中文名上出现乱码。用法：python make_zip.py SRC_DIR OUT_ZIP"""
import os
import sys
import zipfile


def main():
    if len(sys.argv) < 3:
        print("usage: make_zip.py SRC_DIR OUT_ZIP")
        return 2
    src, out = os.path.abspath(sys.argv[1]), os.path.abspath(sys.argv[2])
    base = os.path.dirname(src)
    count = 0
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for root, _dirs, files in os.walk(src):
            for name in files:
                full = os.path.join(root, name)
                zf.write(full, os.path.relpath(full, base))
                count += 1
    print("zip ok: %s (%d files, %.1f MB)" % (out, count, os.path.getsize(out) / 1048576.0))
    return 0


if __name__ == "__main__":
    sys.exit(main())
