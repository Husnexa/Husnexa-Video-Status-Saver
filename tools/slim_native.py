"""Builds slimmer copies of the Python and FFmpeg bundles that youtubedl-android ships.

youtubedl-android packs Python and FFmpeg as zips named lib*.zip.so. They contain files the
app never uses (encoders' helper libs, Python's test suite, IDLE, curses, a static QuickJS
library, ...). This script copies each zip without those files, keeping symlinks, and writes
the result to app/src/main/jniLibs/<abi>/, where it replaces the library's copy in the APK.

Usage (from the HusnexaAndroid folder):
    python tools/slim_native.py <library-0.18.1.aar> <ffmpeg-0.18.1.aar> arm64-v8a [x86_64 ...]

Run it again whenever the youtubedl-android version in app/build.gradle.kts changes.
"""
import os
import posixpath
import struct
import sys
import zipfile

PY = "usr/lib/python3.12/"
PYTHON_DROP_PREFIXES = (
    "usr/include/", "usr/share/", "usr/lib/pkgconfig/", "usr/lib/quickjs/",
    PY + "lib2to3/", PY + "idlelib/", PY + "tkinter/", PY + "turtledemo/", PY + "ensurepip/",
    PY + "pydoc_data/", PY + "test/", PY + "venv/", PY + "unittest/test/",
)
PYTHON_DROP_NAME_PREFIXES = (
    # extension modules for things the app never does
    "_testcapi", "_testinternalcapi", "_testbuffer", "_testimportmultiple", "_testmultiphase",
    "_testsinglephase", "_testclinic", "_xxtestfuzz", "_xxinterpchannels", "_xxsubinterpreters",
    "xxlimited", "xxsubtype", "_ctypes_test", "_curses", "readline", "_gdbm", "_dbm",
    # shared libraries only those modules use
    "libncursesw", "libformw", "libmenuw", "libpanelw", "libreadline", "libhistory", "libgdbm",
)


def elf_needed(data):
    """DT_NEEDED names of an ELF file, or None if data is not ELF."""
    if data[:4] != b"\x7fELF":
        return None
    is64 = data[4] == 2
    if is64:
        shoff, = struct.unpack_from("<Q", data, 0x28)
        shentsize, shnum = struct.unpack_from("<HH", data, 0x3A)
        fmt, entsz = "<IIQQQQI", 16
    else:
        shoff, = struct.unpack_from("<I", data, 0x20)
        shentsize, shnum = struct.unpack_from("<HH", data, 0x2E)
        fmt, entsz = "<IIIIIII", 8
    secs = [struct.unpack_from(fmt, data, shoff + i * shentsize) for i in range(shnum)]
    out = []
    for _name, typ, _fl, _addr, offset, size, link in secs:
        if typ != 6:
            continue
        stroff = secs[link][4]
        for j in range(size // entsz):
            tag, val = struct.unpack_from("<qQ" if is64 else "<iI", data, offset + j * entsz)
            if tag == 0:
                break
            if tag == 1:
                end = data.index(b"\0", stroff + val)
                out.append(data[stroff + val:end].decode())
    return out


def is_symlink(info):
    return (info.external_attr >> 16) & 0o170000 == 0o120000


def read_aar(aar, member):
    with zipfile.ZipFile(aar) as z:
        return z.read(member)


def lib_graph(zf):
    """basename -> list of basenames it needs (symlinks point at their target)."""
    graph = {}
    for info in zf.infolist():
        base = posixpath.basename(info.filename)
        if info.is_dir() or ".so" not in base:
            continue
        data = zf.read(info)
        if is_symlink(info):
            graph[base] = [posixpath.basename(data.decode())]
        else:
            graph[base] = elf_needed(data) or []
    return graph


def reachable(graph, roots):
    seen, stack = set(), list(roots)
    while stack:
        name = stack.pop()
        if name in seen:
            continue
        seen.add(name)
        stack.extend(graph.get(name, []))
    return seen


def copy_zip(src_bytes, out_path, keep):
    import io
    kept_size = dropped = 0
    with zipfile.ZipFile(io.BytesIO(src_bytes)) as src, \
            zipfile.ZipFile(out_path, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as dst:
        for info in src.infolist():
            if keep(info):
                data = src.read(info)
                new = zipfile.ZipInfo(info.filename, info.date_time)
                new.external_attr = info.external_attr
                new.create_system = info.create_system
                new.compress_type = zipfile.ZIP_STORED if info.is_dir() else zipfile.ZIP_DEFLATED
                dst.writestr(new, data)
            else:
                dropped += 1
    kept_size = os.path.getsize(out_path)
    return kept_size, dropped


def slim_python(lib_aar, abi, out_dir):
    raw = read_aar(lib_aar, f"jni/{abi}/libpython.zip.so")

    def keep(info):
        name = info.filename
        base = posixpath.basename(name.rstrip("/"))
        if name.startswith(PYTHON_DROP_PREFIXES):
            return False
        if base.endswith(".a"):
            return False
        if base.startswith(PYTHON_DROP_NAME_PREFIXES):
            return False
        return True

    out = os.path.join(out_dir, "libpython.zip.so")
    size, dropped = copy_zip(raw, out, keep)
    check_python(out, lib_aar, abi)
    print(f"  python  {len(raw) / 1e6:6.1f} MB -> {size / 1e6:6.1f} MB  ({dropped} files dropped)")


def check_python(zip_path, lib_aar, abi):
    """Fails if a kept Python module or the interpreter needs a library that was dropped."""
    with zipfile.ZipFile(zip_path) as z:
        graph = lib_graph(z)
        names = set(graph)
    roots = elf_needed(read_aar(lib_aar, f"jni/{abi}/libpython.so")) + [
        posixpath.basename(n) for n in names if n.endswith((".cpython-312.so", ".abi3.so"))
    ]
    roots += [n for n in names if n.endswith(".cpython-312.so") or n.endswith(".abi3.so")]
    missing = sorted(n for n in reachable(graph, roots) if n not in names and not is_system(n))
    if missing:
        raise SystemExit(f"python bundle for {abi} is missing libraries: {missing}")


def slim_ffmpeg(ff_aar, py_zip, abi, out_dir):
    raw = read_aar(ff_aar, f"jni/{abi}/libffmpeg.zip.so")
    import io
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        graph = lib_graph(z)
    roots = []
    for exe in ("libffmpeg.so", "libffprobe.so"):
        roots += elf_needed(read_aar(ff_aar, f"jni/{abi}/{exe}"))
    used = reachable(graph, roots)

    def keep(info):
        base = posixpath.basename(info.filename.rstrip("/"))
        if info.is_dir():
            return True
        return ".so" in base and base in used

    out = os.path.join(out_dir, "libffmpeg.zip.so")
    size, dropped = copy_zip(raw, out, keep)

    # Everything FFmpeg needs must be in its bundle, the Python bundle, or Android itself.
    with zipfile.ZipFile(py_zip) as pz:
        py_names = {posixpath.basename(i.filename) for i in pz.infolist()}
    missing = sorted(n for n in used if n not in graph and n not in py_names and not is_system(n))
    if missing:
        raise SystemExit(f"ffmpeg for {abi} needs libraries that are not shipped: {missing}")
    print(f"  ffmpeg  {len(raw) / 1e6:6.1f} MB -> {size / 1e6:6.1f} MB  ({dropped} files dropped)")


SYSTEM_LIBS = {"libc.so", "libm.so", "libdl.so", "liblog.so", "libz.so", "libandroid.so",
               "libOpenSLES.so", "libmediandk.so", "libEGL.so", "libGLESv2.so", "libvulkan.so",
               "libandroid-support.so", "libandroid-posix-semaphore.so", "libc++_shared.so"}


def is_system(name):
    return name in SYSTEM_LIBS


def load_alignment(data):
    """Smallest LOAD segment alignment of an ELF file (phones with 16 KB pages need >= 16384)."""
    if data[:4] != b"\x7fELF":
        return None
    is64 = data[4] == 2
    if is64:
        phoff, = struct.unpack_from("<Q", data, 0x20)
        phentsize, phnum = struct.unpack_from("<HH", data, 0x36)
    else:
        phoff, = struct.unpack_from("<I", data, 0x1C)
        phentsize, phnum = struct.unpack_from("<HH", data, 0x2A)
    aligns = []
    for i in range(phnum):
        off = phoff + i * phentsize
        if struct.unpack_from("<I", data, off)[0] == 1:  # PT_LOAD
            aligns.append(struct.unpack_from("<Q", data, off + 48)[0] if is64 else struct.unpack_from("<I", data, off + 28)[0])
    return min(aligns) if aligns else None


def warn_16k(zip_path, abi):
    """Lists libraries that won't load on 16 KB-page phones (newer Android devices)."""
    if abi not in ("arm64-v8a", "x86_64"):
        return
    bad = []
    with zipfile.ZipFile(zip_path) as z:
        for info in z.infolist():
            if info.is_dir() or is_symlink(info) or ".so" not in info.filename:
                continue
            align = load_alignment(z.read(info))
            if align is not None and align < 16384:
                bad.append(posixpath.basename(info.filename))
    if bad:
        print(f"  WARNING: not 16 KB-page ready in {os.path.basename(zip_path)}: {', '.join(sorted(bad))}")
        print("           Check for a newer youtubedl-android release that rebuilds them.")


def main():
    if len(sys.argv) < 4:
        raise SystemExit(__doc__)
    lib_aar, ff_aar, abis = sys.argv[1], sys.argv[2], sys.argv[3:]
    root = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "app", "src", "main", "jniLibs")
    for abi in abis:
        out_dir = os.path.normpath(os.path.join(root, abi))
        os.makedirs(out_dir, exist_ok=True)
        print(abi)
        slim_python(lib_aar, abi, out_dir)
        slim_ffmpeg(ff_aar, os.path.join(out_dir, "libpython.zip.so"), abi, out_dir)
        for name in ("libpython.zip.so", "libffmpeg.zip.so"):
            warn_16k(os.path.join(out_dir, name), abi)


if __name__ == "__main__":
    main()
