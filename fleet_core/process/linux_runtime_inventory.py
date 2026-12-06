"""Bounded ELF dependency discovery without executing host loader commands.

The result is an inventory of exact regular files, not permission to retain a
system directory.  The controller independently opens and hashes these paths.
Only ELF64 little-endian x86_64 and AArch64 runtimes are supported.  No loader
cache, environment search paths, ld.so.conf, or executable code is consulted.
"""
from __future__ import annotations

import os
import stat
import struct
from collections import deque
from dataclasses import dataclass

_DEFAULT_LIBRARY_DIRS = (
    "/lib", "/lib64", "/usr/lib", "/usr/lib64",
    "/lib/x86_64-linux-gnu", "/usr/lib/x86_64-linux-gnu",
    "/lib/aarch64-linux-gnu", "/usr/lib/aarch64-linux-gnu",
)
_BROAD_ROOTS = frozenset({
    "/", "/usr", "/usr/local", "/lib", "/lib64", "/usr/lib", "/usr/lib64",
    "/bin", "/sbin", "/usr/bin", "/usr/sbin", "/opt", "/home", "/root", "/var",
    *_DEFAULT_LIBRARY_DIRS,
})
_MAX_PREFIX_ENTRIES = 100_000
_MAX_PREFIX_BYTES = 512 * 1024 * 1024
_MAX_ELF_BYTES = 64 * 1024 * 1024
_MAX_GRAPH_BYTES = 512 * 1024 * 1024
_MAX_GRAPH_FILES = 4096
_MAX_GRAPH_EDGES = 16_384
_MAX_PROGRAM_HEADERS = 1024
_MAX_DYNAMIC_ENTRIES = 16_384
_MAX_STRING_TABLE_BYTES = 8 * 1024 * 1024
_MAX_NEEDED = 1024
_MAX_SEARCH_DIRS = 64
_MAX_PATH_BYTES = 4096
_MAX_DIRECTORY_DEPTH = 128
_MAX_DYNAMIC_SYMBOLS = 262_144
_MAX_HASH_BUCKETS = 262_144


class RuntimeDependencyError(ValueError):
    """A fail-closed inventory error with a stable controller-facing code."""

    def __init__(self, code: str, detail: str = "") -> None:
        self.code = code
        super().__init__(f"{code}: {detail}" if detail else code)


def _fail(code: str, detail: str = "") -> None:
    raise RuntimeDependencyError("sandbox_runtime_" + code, detail)


def _path(value: str) -> str:
    if (not isinstance(value, str) or not value.startswith("/")
            or len(value.encode("utf-8", "surrogateescape")) > _MAX_PATH_BYTES
            or any(ord(char) < 32 or ord(char) == 127 for char in value)
            or ".." in value.split("/")):
        _fail("path_invalid")
    return os.path.normpath(value)


def _inside(path: str, root: str) -> bool:
    return path == root or path.startswith(root.rstrip("/") + "/")


def _regular(path: str) -> tuple[str, os.stat_result]:
    try:
        canonical = _path(os.path.realpath(path, strict=True))
        info = os.stat(canonical, follow_symlinks=False)
    except (OSError, ValueError) as exc:
        if isinstance(exc, RuntimeDependencyError):
            raise
        _fail("dependency_missing", path)
    if not stat.S_ISREG(info.st_mode):
        _fail("file_invalid", path)
    return canonical, info


def _read_elf(path: str, *, required: bool) -> tuple[str, bytes] | None:
    canonical, before = _regular(path)
    descriptor = -1
    try:
        descriptor = os.open(canonical, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
                             | getattr(os, "O_CLOEXEC", 0))
        opened = os.fstat(descriptor)
        if (not stat.S_ISREG(opened.st_mode)
                or (opened.st_dev, opened.st_ino) != (before.st_dev, before.st_ino)):
            _fail("changed", path)
        magic = os.read(descriptor, 4)
        if magic != b"\x7fELF":
            if required:
                _fail("elf_invalid", path)
            return None
        if opened.st_size > _MAX_ELF_BYTES:
            _fail("inventory_limit", "ELF file size")
        data = bytearray(magic)
        while len(data) < opened.st_size:
            block = os.read(descriptor, min(1024 * 1024, opened.st_size - len(data)))
            if not block:
                _fail("changed", path)
            data.extend(block)
        after = os.fstat(descriptor)
        if ((opened.st_dev, opened.st_ino, opened.st_size, opened.st_mtime_ns, opened.st_ctime_ns)
                != (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns, after.st_ctime_ns)
                or os.path.realpath(path) != canonical):
            _fail("changed", path)
        return canonical, bytes(data)
    except OSError:
        _fail("file_invalid", path)
    finally:
        if descriptor >= 0:
            os.close(descriptor)


@dataclass(frozen=True)
class _Elf:
    machine: int
    interpreter: str | None
    needed: tuple[str, ...]
    runpath: str | None
    rpath: str | None
    python_extension: bool = False


def _python_extension(data: bytes, *, tags: dict[int, int], loads, string) -> bool:
    """Find defined, externally visible CPython initializers in dynamic symbols.

    Dynamic hash tables supply a bounded symbol count even for stripped ELF
    files with no section headers. A name merely present in .dynstr (including
    an undefined import) does not establish a loadable Python extension.
    """
    if 6 not in tags:
        if any(tag in tags for tag in (4, 11, 0x6FFFFEF5)):
            _fail("elf_invalid", "missing dynamic symbol table")
        return False
    if tags.get(11) != 24:
        _fail("elf_invalid", "dynamic symbol entry size")

    def mapped(address: int, size: int) -> tuple[int, int]:
        candidates = [(offset + address - base, length - (address - base))
                      for base, offset, length in loads
                      if base <= address and address - base <= length
                      and size <= length - (address - base)]
        if len(candidates) != 1:
            _fail("elf_invalid", "unmapped or ambiguous symbol metadata")
        return candidates[0]

    counts = []
    if 4 in tags:
        offset, _available = mapped(tags[4], 8)
        buckets, count = struct.unpack_from("<II", data, offset)
        if count > _MAX_DYNAMIC_SYMBOLS or buckets > _MAX_HASH_BUCKETS:
            _fail("inventory_limit", "dynamic symbol hash")
        if not buckets or not count:
            _fail("elf_invalid", "empty dynamic symbol hash")
        mapped(tags[4], 8 + 4 * (buckets + count))
        for index in range(buckets + count):
            if struct.unpack_from("<I", data, offset + 8 + 4 * index)[0] >= count:
                _fail("elf_invalid", "dynamic symbol hash index")
        counts.append(count)
    if 0x6FFFFEF5 in tags:
        offset, available = mapped(tags[0x6FFFFEF5], 16)
        buckets, first_symbol, bloom_size, bloom_shift = struct.unpack_from("<IIII", data, offset)
        if (buckets > _MAX_HASH_BUCKETS or bloom_size > _MAX_HASH_BUCKETS
                or first_symbol > _MAX_DYNAMIC_SYMBOLS):
            _fail("inventory_limit", "GNU symbol hash")
        if not buckets or not bloom_size or bloom_size & (bloom_size - 1) or bloom_shift >= 64:
            _fail("elf_invalid", "GNU symbol hash header")
        chain_start = 16 + bloom_size * 8 + buckets * 4
        mapped(tags[0x6FFFFEF5], chain_start)
        seen = set()
        count = first_symbol
        for bucket in range(buckets):
            symbol = struct.unpack_from("<I", data, offset + 16 + bloom_size * 8 + bucket * 4)[0]
            if symbol == 0:
                continue
            if symbol < first_symbol:
                _fail("elf_invalid", "GNU symbol hash bucket")
            while True:
                if symbol >= _MAX_DYNAMIC_SYMBOLS:
                    _fail("inventory_limit", "GNU symbol hash chain")
                at = chain_start + (symbol - first_symbol) * 4
                if at + 4 > available or symbol in seen:
                    _fail("elf_invalid", "GNU symbol hash chain")
                seen.add(symbol)
                count = max(count, symbol + 1)
                if struct.unpack_from("<I", data, offset + at)[0] & 1:
                    break
                symbol += 1
        counts.append(count)
    if not counts or not counts[0] or any(count != counts[0] for count in counts):
        _fail("elf_invalid", "missing or inconsistent dynamic symbol count")
    symbols, _available = mapped(tags[6], counts[0] * 24)
    found = False
    for index in range(counts[0]):
        name, info, other, section, _value, _size = struct.unpack_from("<IBBHQQ", data, symbols + index * 24)
        symbol_name = string(name)
        if (section != 0 and info >> 4 in (1, 2) and info & 15 in (0, 2, 10)
                and other & 3 in (0, 3)
                and any(symbol_name.startswith(prefix) and len(symbol_name) > len(prefix)
                        for prefix in ("PyInit_", "PyInitU_"))):
            found = True
    return found


def _parse_elf(data: bytes) -> _Elf:
    def valid_range(offset: int, size: int) -> None:
        if offset < 0 or size < 0 or offset > len(data) or size > len(data) - offset:
            _fail("elf_invalid", "file range")

    valid_range(0, 64)
    header = struct.unpack_from("<16sHHIQQQIHHHHHH", data)
    ident, kind, machine, version, _entry, phoff, _shoff, _flags, ehsize, phentsize, phnum, *_ = header
    if ident[:4] != b"\x7fELF":
        _fail("elf_invalid", "magic")
    if ident[4:7] != b"\x02\x01\x01" or machine not in (62, 183):
        _fail("elf_unsupported")
    if kind not in (2, 3) or version != 1 or ehsize != 64 or phentsize != 56 or not phnum:
        _fail("elf_invalid", "header")
    if phnum > _MAX_PROGRAM_HEADERS:
        _fail("inventory_limit", "program headers")
    valid_range(phoff, phnum * phentsize)
    loads = []
    dynamic = None
    interpreter = None
    for index in range(phnum):
        ptype, _flags, offset, address, _physical, size, memsize, alignment = struct.unpack_from(
            "<IIQQQQQQ", data, phoff + index * phentsize)
        valid_range(offset, size)
        if address + memsize >= 1 << 64 or size > memsize:
            _fail("elf_invalid", "segment size")
        if alignment not in (0, 1) and alignment & (alignment - 1):
            _fail("elf_invalid", "segment alignment")
        if ptype == 1:
            loads.append((address, offset, size))
        elif ptype == 2:
            if dynamic is not None or not size or size % 16:
                _fail("elf_invalid", "dynamic segment")
            if size // 16 > _MAX_DYNAMIC_ENTRIES:
                _fail("inventory_limit", "dynamic entries")
            dynamic = (offset, size)
        elif ptype == 3:
            if interpreter is not None or size < 2 or size > _MAX_PATH_BYTES:
                _fail("elf_invalid", "interpreter")
            value = data[offset:offset + size]
            if value[-1:] != b"\0" or b"\0" in value[:-1]:
                _fail("elf_invalid", "interpreter string")
            try:
                interpreter = _path(value[:-1].decode("utf-8"))
            except UnicodeDecodeError:
                _fail("elf_invalid", "interpreter encoding")
    if not loads:
        _fail("elf_invalid", "missing load segment")
    if dynamic is None:
        return _Elf(machine, interpreter, (), None, None)
    needed = []
    tags = {}
    offset, size = dynamic
    terminated = False
    for at in range(offset, offset + size, 16):
        tag, value = struct.unpack_from("<qQ", data, at)
        if tag == 0:
            terminated = True
            break
        if tag == 1:
            needed.append(value)
            if len(needed) > _MAX_NEEDED:
                _fail("inventory_limit", "needed libraries")
        elif tag in (4, 5, 6, 10, 11, 15, 29, 0x6FFFFEF5):
            if tag in tags:
                _fail("elf_invalid", "duplicate dynamic tag")
            tags[tag] = value
    if not terminated:
        _fail("elf_invalid", "unterminated dynamic segment")
    if not needed and not tags:
        return _Elf(machine, interpreter, (), None, None)
    if 5 not in tags or 10 not in tags or not tags[10]:
        _fail("elf_invalid", "missing string table")
    if tags[10] > _MAX_STRING_TABLE_BYTES:
        _fail("elf_invalid", "string table size")
    addresses = [file_offset + tags[5] - address for address, file_offset, file_size in loads
                 if address <= tags[5] and tags[5] - address <= file_size
                 and tags[10] <= file_size - (tags[5] - address)]
    if len(addresses) != 1:
        _fail("elf_invalid", "unmapped or ambiguous string table")
    start = addresses[0]
    valid_range(start, tags[10])
    strings = data[start:start + tags[10]]

    def string(index: int) -> str:
        if index >= len(strings):
            _fail("elf_invalid", "string offset")
        end = strings.find(b"\0", index, min(len(strings), index + _MAX_PATH_BYTES + 1))
        if end < 0:
            _fail("elf_invalid", "unterminated or oversized string")
        try:
            value = strings[index:end].decode("utf-8")
        except UnicodeDecodeError:
            _fail("elf_invalid", "string encoding")
        if any(ord(char) < 32 or ord(char) == 127 for char in value):
            _fail("elf_invalid", "string control character")
        return value

    names = tuple(string(index) for index in needed)
    for name in names:
        origin_suffix = (name[len("$ORIGIN/"):] if name.startswith("$ORIGIN/")
                         else name[len("${ORIGIN}/"):] if name.startswith("${ORIGIN}/") else None)
        if origin_suffix is not None:
            if not origin_suffix or "$" in origin_suffix:
                _fail("dependency_invalid", "invalid ORIGIN dependency")
        elif not name or name in (".", "..") or "/" in name or "$" in name:
            _fail("dependency_invalid", "DT_NEEDED must be a basename or constrained ORIGIN path")
    return _Elf(machine, interpreter, names,
                string(tags[29]) if 29 in tags else None, string(tags[15]) if 15 in tags else None,
                _python_extension(data, tags=tags, loads=loads, string=string))


def _origin_dependency(name: str, *, owner: str, prefix: str,
                       executable_root: str | None) -> str:
    suffix = name[len("$ORIGIN"):] if name.startswith("$ORIGIN/") else name[len("${ORIGIN}"):]
    expanded = os.path.dirname(owner) + suffix
    lexical = _path(os.path.normpath(expanded))
    canonical = os.path.realpath(expanded)
    roots = [prefix]
    if executable_root is not None and _inside(os.path.realpath(owner), executable_root):
        roots.append(executable_root)
    if (os.path.realpath(lexical) != canonical
            or not any(_inside(lexical, root) and _inside(canonical, root) for root in roots)):
        _fail("dependency_invalid", "ORIGIN dependency escapes portable runtime")
    return lexical


def _search_paths(value: str | None, *, owner: str, prefix: str,
                  defaults: tuple[str, ...], executable_root: str | None = None) -> tuple[str, ...]:
    if value is None:
        return ()
    pieces = value.split(":")
    if len(pieces) > _MAX_SEARCH_DIRS:
        _fail("inventory_limit", "search directories")
    result = []
    for piece in pieces:
        if not piece:
            _fail("search_path_invalid")
        origin_relative = False
        if piece == "$ORIGIN" or piece.startswith("$ORIGIN/"):
            expanded = os.path.dirname(owner) + piece[len("$ORIGIN"):]
            origin_relative = True
        elif piece == "${ORIGIN}" or piece.startswith("${ORIGIN}/"):
            expanded = os.path.dirname(owner) + piece[len("${ORIGIN}"):]
            origin_relative = True
        elif piece.startswith("/"):
            expanded = piece
        else:
            _fail("search_path_invalid", piece)
        if "$" in expanded or "\x00" in expanded:
            _fail("search_path_invalid", piece)
        canonical = os.path.realpath(expanded)
        expanded = os.path.normpath(expanded)
        if os.path.realpath(expanded) != canonical:
            _fail("search_path_invalid", piece)
        in_prefix = _inside(expanded, prefix) and _inside(canonical, prefix)
        in_executable_root = (origin_relative and executable_root is not None
                              and _inside(os.path.realpath(owner), executable_root)
                              and _inside(expanded, executable_root)
                              and _inside(canonical, executable_root))
        in_default = (expanded in defaults
                      and canonical in tuple(os.path.realpath(item) for item in defaults))
        if not (in_prefix or in_executable_root or in_default):
            _fail("search_path_invalid", piece)
        result.append(_path(expanded))
    return tuple(dict.fromkeys(result))


def _prefix_files(prefix: str):
    pending = [(prefix, 0)]
    entries = total_bytes = 0
    while pending:
        directory, depth = pending.pop()
        if depth > _MAX_DIRECTORY_DEPTH:
            _fail("inventory_limit", "prefix depth")
        if os.path.islink(directory) or os.path.realpath(directory) != directory:
            _fail("changed", directory)
        try:
            with os.scandir(directory) as children:
                for child in children:
                    entries += 1
                    if entries > _MAX_PREFIX_ENTRIES:
                        _fail("inventory_limit", "prefix entries")
                    path = _path(child.path)
                    info = child.stat(follow_symlinks=False)
                    if stat.S_ISDIR(info.st_mode):
                        pending.append((path, depth + 1))
                    elif stat.S_ISREG(info.st_mode):
                        total_bytes += info.st_size
                        if total_bytes > _MAX_PREFIX_BYTES:
                            _fail("inventory_limit", "prefix bytes")
                        if ".so" in child.name or info.st_mode & 0o111:
                            yield path
                    elif stat.S_ISLNK(info.st_mode) and ".so" in child.name:
                        # Do not recurse through directory links or inspect
                        # arbitrary non-library links in a Python installation.
                        _canonical, target = _regular(path)
                        total_bytes += target.st_size
                        if total_bytes > _MAX_PREFIX_BYTES:
                            _fail("inventory_limit", "prefix bytes")
                        yield path
        except OSError:
            _fail("file_invalid", directory)


def discover_runtime_dependencies(*, executable: str, prefix: str) -> tuple[tuple[str, str], ...]:
    """Return bounded lexical/canonical ELF files for a portable Python runtime.

    The executable may resolve outside ``prefix`` (a virtual environment).
    Roots are the explicit executable and prefix ELF libraries exporting a
    defined Python initializer. Other libraries enter only through DT_NEEDED;
    an unused optional library's build RUNPATH does not become a requirement.
    This covers lib-dynload, site-packages, and custom extension locations
    without importing modules or depending on the inventory host's Python ABI.
    RPATH inheritance is preserved; RUNPATH applies only to direct dependencies.
    """
    executable = _path(executable)
    prefix = _path(os.path.realpath(_path(prefix)))
    if (prefix in _BROAD_ROOTS or prefix in {os.path.realpath(item) for item in _BROAD_ROOTS}
            or not os.path.isdir(prefix)):
        _fail("path_invalid", prefix)
    canonical_executable, _executable_info = _regular(executable)
    executable_directory = os.path.dirname(canonical_executable)
    executable_root = (os.path.dirname(executable_directory)
                       if os.path.basename(executable_directory) == "bin" else None)
    if executable_root in _BROAD_ROOTS:
        executable_root = None
    defaults = tuple(_path(item) for item in _DEFAULT_LIBRARY_DIRS)
    fallback = tuple(dict.fromkeys((os.path.join(prefix, "lib"), *defaults)))
    parsed: dict[str, _Elf] = {}
    pairs: set[tuple[str, str]] = set()
    pending = deque()
    visited = set()
    graph_bytes = edges = 0
    machine = None

    def add(path: str, inherited: tuple[str, ...] = (), *, required: bool = True,
            extension_only: bool = False) -> None:
        nonlocal graph_bytes, machine
        path = _path(path)
        canonical, _info = _regular(path)
        metadata = parsed.get(canonical)
        if metadata is None:
            loaded = _read_elf(path, required=required)
            if loaded is None:
                return
            canonical, data = loaded
            graph_bytes += len(data)
            if len(parsed) >= _MAX_GRAPH_FILES or graph_bytes > _MAX_GRAPH_BYTES:
                _fail("inventory_limit", "dependency files or bytes")
            metadata = _parse_elf(data)
            parsed[canonical] = metadata
        if extension_only and not metadata.python_extension:
            return
        if machine is None:
            machine = metadata.machine
        if machine != metadata.machine:
            _fail("elf_unsupported", "mixed architectures")
        pairs.add((path, canonical))
        if len(pairs) > _MAX_GRAPH_FILES:
            _fail("inventory_limit", "dependency aliases")
        owner = canonical if path == executable else path
        state = (owner, canonical, inherited)
        if state not in visited:
            visited.add(state)
            if len(visited) > _MAX_GRAPH_EDGES:
                _fail("inventory_limit", "dependency contexts")
            pending.append((owner, metadata, inherited))

    add(executable)
    executable_metadata = parsed[canonical_executable]
    executable_rpath = _search_paths(executable_metadata.rpath, owner=canonical_executable,
                                     prefix=prefix, defaults=defaults, executable_root=executable_root)
    initial_inherited = executable_rpath if executable_metadata.runpath is None else ()
    for path in _prefix_files(prefix):
        add(path, initial_inherited, required=False, extension_only=True)
    while pending:
        owner, metadata, inherited = pending.popleft()
        runpath = _search_paths(metadata.runpath, owner=owner, prefix=prefix, defaults=defaults,
                                executable_root=executable_root)
        rpath = _search_paths(metadata.rpath, owner=owner, prefix=prefix, defaults=defaults,
                              executable_root=executable_root)
        own_rpath = rpath if metadata.runpath is None else ()
        inherited_next = tuple(dict.fromkeys((*own_rpath, *inherited)))
        if len(inherited_next) > _MAX_SEARCH_DIRS:
            _fail("inventory_limit", "inherited search directories")
        search = tuple(dict.fromkeys((*own_rpath, *inherited, *runpath, *fallback)))
        if metadata.interpreter:
            edges += 1
            add(metadata.interpreter)
        for name in metadata.needed:
            edges += 1
            if edges > _MAX_GRAPH_EDGES:
                _fail("inventory_limit", "dependency edges")
            if name.startswith(("$ORIGIN/", "${ORIGIN}/")):
                add(_origin_dependency(name, owner=owner, prefix=prefix,
                                       executable_root=executable_root), inherited_next)
                continue
            for directory in search:
                candidate = _path(os.path.join(directory, name))
                if os.path.lexists(candidate):
                    add(candidate, inherited_next)
                    break
            else:
                _fail("dependency_missing", f"{name} required by {owner}")
        if edges > _MAX_GRAPH_EDGES:
            _fail("inventory_limit", "dependency edges")
    return tuple(sorted(pairs))
