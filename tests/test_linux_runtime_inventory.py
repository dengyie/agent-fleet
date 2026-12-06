"""Synthetic ELF coverage; these fixtures do not qualify a Linux sandbox."""
from __future__ import annotations

import struct

import pytest

from fleet_core.process import linux_runtime_inventory as inventory


def elf(path, *, needed=(), interpreter=None, runpath=None, rpath=None, machine=62,
        exports=(), undefined=(), local=(), hidden=(), symbol_hash="sysv"):
    strings = bytearray(b"\0")
    dynamic = []
    for tag, values in ((1, needed), (29, () if runpath is None else (runpath,)),
                        (15, () if rpath is None else (rpath,))):
        for value in values:
            dynamic.append((tag, len(strings)))
            strings.extend(value.encode() + b"\0")
    symbols = []
    for names, info, other, section in ((exports, 0x12, 0, 1), (undefined, 0x12, 0, 0),
                                        (local, 0x02, 0, 1), (hidden, 0x12, 2, 1)):
        for name in names:
            symbols.append((len(strings), info, other, section, 0x400000 + 256, 8))
            strings.extend(name.encode() + b"\0")
    address = 0x400000
    if symbols:
        dynamic.extend(((6, address + 768), (11, 24)))
        if symbol_hash == "sysv":
            dynamic.append((4, address + 896))
        elif symbol_hash == "gnu":
            dynamic.append((0x6FFFFEF5, address + 896))
    dynamic.extend(((5, address + 1024), (10, len(strings)), (0, 0)))
    data = bytearray(1024 + len(strings))
    phnum = 2 + (interpreter is not None)
    struct.pack_into("<16sHHIQQQIHHHHHH", data, 0,
                     b"\x7fELF\x02\x01\x01" + b"\0" * 9, 3, machine, 1,
                     0, 64, 0, 0, 64, 56, phnum, 0, 0, 0)
    headers = [(1, 5, 0, address, address, len(data), len(data), 4096),
               (2, 6, 512, address + 512, address + 512,
                16 * len(dynamic), 16 * len(dynamic), 8)]
    if interpreter is not None:
        value = str(interpreter).encode() + b"\0"
        assert len(value) < 256
        data[256:256 + len(value)] = value
        headers.append((3, 4, 256, address + 256, address + 256,
                        len(value), len(value), 1))
    for index, header in enumerate(headers):
        struct.pack_into("<IIQQQQQQ", data, 64 + 56 * index, *header)
    for index, entry in enumerate(dynamic):
        struct.pack_into("<qQ", data, 512 + 16 * index, *entry)
    for index, symbol in enumerate(symbols, 1):
        struct.pack_into("<IBBHQQ", data, 768 + 24 * index, *symbol)
    if symbols and symbol_hash == "sysv":
        struct.pack_into("<II", data, 896, 1, len(symbols) + 1)
        struct.pack_into("<I", data, 904, 1)
    elif symbols and symbol_hash == "gnu":
        struct.pack_into("<IIIIQI", data, 896, 1, 1, 1, 0, 0, 1)
        for index in range(len(symbols)):
            struct.pack_into("<I", data, 924 + index * 4, 1 if index == len(symbols) - 1 else 2)
    data[1024:] = strings
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


@pytest.fixture
def runtime(tmp_path, monkeypatch):
    prefix = tmp_path / "python"
    prefix.mkdir()
    system = tmp_path / "system"
    system.mkdir()
    monkeypatch.setattr(inventory, "_DEFAULT_LIBRARY_DIRS", (str(system),))
    executable = elf(prefix / "bin/python")
    return prefix, system, executable


def discover(runtime):
    prefix, _system, executable = runtime
    return inventory.discover_runtime_dependencies(executable=str(executable), prefix=str(prefix))


def test_recursive_dependencies_extension_and_loader_alias(runtime):
    prefix, system, executable = runtime
    loader = elf(system / "ld-real.so")
    alias = system / "ld-linux.so"
    alias.symlink_to(loader.name)
    elf(executable, needed=("libpython.so",), interpreter=alias, runpath="$ORIGIN/../lib")
    python = elf(prefix / "lib/libpython.so", needed=("libc.so",))
    libc = elf(system / "libc.so", needed=("libm.so",))
    libm = elf(system / "libm.so", needed=("libc.so",))
    extension = elf(prefix / "lib/python3.11/lib-dynload/_ssl.so", needed=("libcrypto.so",), exports=("PyInit__ssl",))
    crypto = elf(system / "libcrypto.so")
    (prefix / "readme.txt").write_text("not ELF", encoding="utf-8")
    result = set(discover(runtime))
    assert (str(alias), str(loader.resolve())) in result
    for file in (executable, python, libc, libm, extension, crypto):
        assert (str(file), str(file.resolve())) in result


def test_executable_outside_venv_is_still_parsed(runtime):
    prefix, system, _executable = runtime
    executable = elf(system / "python", needed=("libc.so",))
    libc = elf(system / "libc.so")
    result = inventory.discover_runtime_dependencies(executable=str(executable), prefix=str(prefix))
    assert (str(libc), str(libc.resolve())) in result


def test_venv_executable_origin_can_use_canonical_base_installation(runtime):
    prefix, system, _executable = runtime
    base_executable = elf(system / "base/bin/python", needed=("libpython.so",),
                          runpath="$ORIGIN/../lib")
    library = elf(system / "base/lib/libpython.so")
    alias = prefix / "bin/venv-python"
    alias.symlink_to(base_executable)
    result = inventory.discover_runtime_dependencies(executable=str(alias), prefix=str(prefix))
    assert (str(alias), str(base_executable.resolve())) in result
    assert (str(library), str(library.resolve())) in result


def test_elf_shaped_non_library_data_does_not_become_dependency_root(runtime):
    fixture = runtime[0] / "lib/python3.11/test/test_elf_fixture.dat"
    fixture.parent.mkdir(parents=True)
    fixture.write_bytes(b"\x7fELFnot a runtime executable")
    assert discover(runtime)


def test_unreferenced_optional_tcl_build_runpath_is_not_a_root(runtime):
    prefix, _system, executable = runtime
    optional = elf(prefix / "lib/libtcl9.0.so", runpath="/tools/deps/lib")
    assert discover(runtime) == ((str(executable), str(executable.resolve())),)
    assert (str(optional), str(optional.resolve())) not in discover(runtime)


@pytest.mark.parametrize("origin", ["executable", "extension", "chained-library"])
def test_reachable_tcl_build_runpath_is_still_rejected(runtime, origin):
    prefix, _system, executable = runtime
    elf(prefix / "lib/libtcl9.0.so", runpath="/tools/deps/lib")
    if origin == "executable":
        elf(executable, needed=("libtcl9.0.so",))
    elif origin == "extension":
        elf(prefix / "lib/python3.11/lib-dynload/_tkinter.so", needed=("libtcl9.0.so",),
            exports=("PyInit__tkinter",))
    else:
        elf(executable, needed=("first.so",))
        elf(prefix / "lib/first.so", needed=("libtcl9.0.so",))
    with pytest.raises(inventory.RuntimeDependencyError, match="sandbox_runtime_search_path_invalid"):
        discover(runtime)


@pytest.mark.parametrize("name", [
    "lib/python3.11/lib-dynload/_ssl.cpython-311-x86_64-linux-gnu.so",
    "lib/python3.11/site-packages/native/_speedups.abi3.so",
    "lib/python3.11/site-packages/native/libunusual.so",
    "lib/python3.11/dist-packages/native/_fast.so",
    "custom-modules/native.so",
])
@pytest.mark.parametrize("symbol_hash", ["sysv", "gnu"])
def test_exported_python_initializers_establish_roots_in_all_prefix_locations(runtime, name, symbol_hash):
    prefix, system, _executable = runtime
    extension = elf(prefix / name, exports=("PyInit_native",), needed=("libnative.so",), symbol_hash=symbol_hash)
    dependency = elf(system / "libnative.so")
    result = discover(runtime)
    assert (str(extension), str(extension.resolve())) in result
    assert (str(dependency), str(dependency.resolve())) in result


@pytest.mark.parametrize("symbol_field", ["undefined", "local", "hidden"])
def test_non_exported_initializer_does_not_make_library_a_root(runtime, symbol_field):
    optional = elf(runtime[0] / "lib/python3.11/site-packages/vendor/liboptional.so",
        **{symbol_field: ("PyInit_optional",)}, runpath="/tools/deps/lib")
    assert (str(optional), str(optional.resolve())) not in discover(runtime)


def test_initializer_name_in_strings_is_not_an_export(runtime):
    optional = elf(runtime[0] / "lib/liboptional.so", needed=("PyInit_decoy",), runpath="/tools/deps/lib")
    assert (str(optional), str(optional.resolve())) not in discover(runtime)


def test_unused_other_executable_is_not_a_root(runtime):
    optional = elf(runtime[0] / "bin/optional-helper", needed=("missing.so",))
    optional.chmod(0o755)
    assert (str(optional), str(optional.resolve())) not in discover(runtime)


def test_optional_library_under_lib_dynload_does_not_get_path_based_exception(runtime):
    optional = elf(runtime[0] / "lib/python3.11/lib-dynload/libtcl9.0.so",
        exports=("Tcl_Init",), runpath="/tools/deps/lib")
    assert (str(optional), str(optional.resolve())) not in discover(runtime)


@pytest.mark.parametrize("name", ["PyInit_native", "PyInitU_mnchen_3ya"])
def test_actual_extension_unsafe_runpath_always_rejected(runtime, name):
    elf(runtime[0] / "lib/libtcl9.0.so", exports=(name,), runpath="/tools/deps/lib")
    with pytest.raises(inventory.RuntimeDependencyError, match="sandbox_runtime_search_path_invalid"):
        discover(runtime)


def test_weak_visible_initializer_establishes_extension_root(runtime):
    extension = elf(runtime[0] / "lib/python3.11/site-packages/native.so", exports=("PyInit_native",))
    data = bytearray(extension.read_bytes())
    data[768 + 24 + 4] = 0x22
    extension.write_bytes(data)
    assert (str(extension), str(extension.resolve())) in discover(runtime)


def test_extension_symlink_is_retained_without_recursing_directory_links(runtime):
    prefix, system, _executable = runtime
    extension = elf(system / "external-extension.so", exports=("PyInit_native",), needed=("libnative.so",))
    dependency = elf(system / "libnative.so")
    alias = prefix / "lib/python3.11/site-packages/native.so"
    alias.parent.mkdir(parents=True)
    alias.symlink_to(extension)
    result = discover(runtime)
    assert (str(alias), str(extension.resolve())) in result
    assert (str(dependency), str(dependency.resolve())) in result


@pytest.mark.parametrize("symbol_hash", ["sysv", "gnu"])
@pytest.mark.parametrize("mutation", ["table_offset", "entry_size", "hash_offset", "name_offset"])
def test_malformed_dynamic_symbols_fail_closed(runtime, symbol_hash, mutation):
    extension = elf(runtime[0] / "lib/python3.11/site-packages/native.so", exports=("PyInit_native",),
        symbol_hash=symbol_hash)
    data = bytearray(extension.read_bytes())
    if mutation == "name_offset":
        struct.pack_into("<I", data, 768 + 24, 0xFFFFFFFF)
    else:
        entry = {"table_offset": 0, "entry_size": 1, "hash_offset": 2}[mutation]
        struct.pack_into("<Q", data, 512 + entry * 16 + 8, 1 << 63)
    extension.write_bytes(data)
    with pytest.raises(inventory.RuntimeDependencyError, match="sandbox_runtime_elf_invalid"):
        discover(runtime)


@pytest.mark.parametrize("symbol_hash", ["sysv", "gnu"])
def test_dynamic_symbol_count_is_bounded(runtime, monkeypatch, symbol_hash):
    elf(runtime[0] / "lib/python3.11/site-packages/native.so", exports=("PyInit_native",),
        symbol_hash=symbol_hash)
    monkeypatch.setattr(inventory, "_MAX_DYNAMIC_SYMBOLS", 1)
    with pytest.raises(inventory.RuntimeDependencyError, match="sandbox_runtime_inventory_limit"):
        discover(runtime)


@pytest.mark.parametrize("offset,value", [(896, 0), (896 + 8, 3), (896 + 24, 0xFFFFFFFF)])
def test_malformed_gnu_hash_header_and_bucket_fail_closed(runtime, offset, value):
    extension = elf(runtime[0] / "lib/python3.11/site-packages/native.so", exports=("PyInit_native",),
        symbol_hash="gnu")
    data = bytearray(extension.read_bytes())
    struct.pack_into("<I", data, offset, value)
    extension.write_bytes(data)
    with pytest.raises(inventory.RuntimeDependencyError):
        discover(runtime)


def test_wrong_architecture_python_extension_cannot_be_ignored(runtime):
    elf(runtime[0] / "lib/native.so", machine=183, exports=("PyInit_native",))
    with pytest.raises(inventory.RuntimeDependencyError, match="sandbox_runtime_elf_unsupported"):
        discover(runtime)


def test_rpath_inherits_but_runpath_does_not(runtime):
    prefix, _system, executable = runtime
    vendor = prefix / "vendor"
    elf(executable, needed=("first.so",), rpath="$ORIGIN/../vendor")
    elf(vendor / "first.so", needed=("second.so",))
    elf(vendor / "second.so")
    assert discover(runtime)
    elf(executable, needed=("first.so",), runpath="$ORIGIN/../vendor")
    with pytest.raises(inventory.RuntimeDependencyError, match="sandbox_runtime_dependency_missing"):
        discover(runtime)


def test_aarch64_recursive_runtime(runtime):
    elf(runtime[2], needed=("libc.so",), machine=183)
    elf(runtime[1] / "libc.so", machine=183)
    assert len(discover(runtime)) == 2


def test_external_absolute_runpath_cannot_borrow_base_installation(runtime):
    prefix, system, _executable = runtime
    executable = elf(system / "base/bin/python", needed=("external.so",))
    elf(system / "external.so", runpath=str(system / "base/private"))
    with pytest.raises(inventory.RuntimeDependencyError, match="sandbox_runtime_search_path_invalid"):
        inventory.discover_runtime_dependencies(executable=str(executable), prefix=str(prefix))


def test_origin_search_rejects_symlink_escape(runtime):
    prefix, system, executable = runtime
    (prefix / "linked").symlink_to(system, target_is_directory=True)
    elf(executable, runpath="$ORIGIN/../linked")
    with pytest.raises(inventory.RuntimeDependencyError, match="sandbox_runtime_search_path_invalid"):
        discover(runtime)


def test_origin_needed_relative_library_in_portable_runtime(runtime):
    prefix, _system, executable = runtime
    elf(executable, needed=("libpython3.so",))
    elf(prefix / "lib/libpython3.so", needed=("$ORIGIN/../lib/libpython3.11.so.1.0",))
    library = elf(prefix / "lib/libpython3.11.so.1.0")
    assert (str(library), str(library.resolve())) in discover(runtime)


def test_origin_needed_relative_library_in_base_runtime(runtime):
    prefix, system, _executable = runtime
    executable = elf(system / "base/bin/python", needed=("${ORIGIN}/../lib/libpython.so",))
    library = elf(system / "base/lib/libpython.so")
    result = inventory.discover_runtime_dependencies(executable=str(executable), prefix=str(prefix))
    assert (str(library), str(library.resolve())) in result


@pytest.mark.parametrize("needed", ["$ORIGIN/../../../../escape.so", "${ORIGIN}/../../../escape.so"])
def test_origin_needed_cannot_escape_installation(runtime, needed):
    elf(runtime[2], needed=(needed,))
    with pytest.raises(inventory.RuntimeDependencyError, match="sandbox_runtime_dependency_invalid"):
        discover(runtime)


def test_origin_needed_cannot_escape_through_symlink(runtime):
    prefix, system, executable = runtime
    external = elf(system / "escape.so")
    (prefix / "bin/escape.so").symlink_to(external)
    elf(executable, needed=("$ORIGIN/escape.so",))
    with pytest.raises(inventory.RuntimeDependencyError, match="sandbox_runtime_dependency_invalid"):
        discover(runtime)


def test_directory_used_as_dependency_is_rejected(runtime):
    elf(runtime[2], needed=("libdirectory.so",))
    (runtime[1] / "libdirectory.so").mkdir()
    with pytest.raises(inventory.RuntimeDependencyError, match="sandbox_runtime_file_invalid"):
        discover(runtime)


@pytest.mark.parametrize("name", ["../escape.so", "/tmp/escape.so", "$HOME/escape.so", ""])
def test_needed_must_be_plain_basename(runtime, name):
    elf(runtime[2], needed=(name,))
    with pytest.raises(inventory.RuntimeDependencyError, match="sandbox_runtime_dependency_invalid"):
        discover(runtime)


def test_truncated_dynamic_string_is_rejected(runtime):
    elf(runtime[2], needed=("libc.so",))
    data = bytearray(runtime[2].read_bytes())
    data[-1] = 65
    runtime[2].write_bytes(data)
    with pytest.raises(inventory.RuntimeDependencyError, match="sandbox_runtime_elf_invalid"):
        discover(runtime)


def test_unterminated_dynamic_table_is_rejected(runtime):
    data = bytearray(runtime[2].read_bytes())
    struct.pack_into("<qQ", data, 512 + 32, 21, 0)
    runtime[2].write_bytes(data)
    with pytest.raises(inventory.RuntimeDependencyError, match="sandbox_runtime_elf_invalid"):
        discover(runtime)


def test_file_changes_while_reading_are_rejected(runtime, monkeypatch):
    import os

    original = os.read
    changed = False

    def changing_read(fd, size):
        nonlocal changed
        result = original(fd, size)
        if not changed:
            changed = True
            runtime[2].write_bytes(b"changed")
        return result

    monkeypatch.setattr(os, "read", changing_read)
    with pytest.raises(inventory.RuntimeDependencyError, match="sandbox_runtime_changed"):
        discover(runtime)


@pytest.mark.parametrize("prefix", ["/", "/usr", "/usr/lib", "/lib/x86_64-linux-gnu"])
def test_system_directories_never_become_scan_roots(runtime, prefix, monkeypatch):
    def no_scan(*args, **kwargs):
        raise AssertionError("system directory scan attempted")

    monkeypatch.setattr(inventory, "_prefix_files", no_scan)
    with pytest.raises(inventory.RuntimeDependencyError, match="sandbox_runtime_path_invalid"):
        inventory.discover_runtime_dependencies(executable=str(runtime[2]), prefix=prefix)


def test_missing_dependency_is_explicit(runtime):
    elf(runtime[2], needed=("libmissing.so",))
    with pytest.raises(inventory.RuntimeDependencyError, match="sandbox_runtime_dependency_missing"):
        discover(runtime)


@pytest.mark.parametrize("search", ["", ".", "$ORIGIN:/tmp", "$ORIGIN/../../../escape",
                                     "$HOME/lib", "$ORIGIN/../lib:", "/tmp", "$ORIGINoops"])
def test_unsafe_search_paths_are_rejected(runtime, search):
    elf(runtime[2], runpath=search)
    with pytest.raises(inventory.RuntimeDependencyError, match="sandbox_runtime_search_path_invalid"):
        discover(runtime)


@pytest.mark.parametrize("offset,value", [(32, 1 << 63), (64 + 56 + 8, 1 << 63),
                                         (512 + 8, 1 << 63), (512 + 16 + 8, 1 << 63)])
def test_malformed_offsets_and_string_ranges_are_rejected(runtime, offset, value):
    data = bytearray(runtime[2].read_bytes())
    struct.pack_into("<Q", data, offset, value)
    runtime[2].write_bytes(data)
    with pytest.raises(inventory.RuntimeDependencyError, match="sandbox_runtime_elf_invalid"):
        discover(runtime)


def test_unsupported_and_mixed_architecture_are_rejected(runtime):
    elf(runtime[2], machine=3)
    with pytest.raises(inventory.RuntimeDependencyError, match="sandbox_runtime_elf_unsupported"):
        discover(runtime)
    elf(runtime[2], needed=("wrong.so",))
    elf(runtime[1] / "wrong.so", machine=183)
    with pytest.raises(inventory.RuntimeDependencyError, match="sandbox_runtime_elf_unsupported"):
        discover(runtime)


@pytest.mark.parametrize("limit", ["_MAX_PREFIX_ENTRIES", "_MAX_PREFIX_BYTES", "_MAX_ELF_BYTES",
                                  "_MAX_GRAPH_FILES", "_MAX_GRAPH_EDGES"])
def test_inventory_limits_fail_closed(runtime, monkeypatch, limit):
    elf(runtime[2], needed=("libc.so",))
    elf(runtime[1] / "libc.so")
    monkeypatch.setattr(inventory, limit, 1)
    with pytest.raises(inventory.RuntimeDependencyError, match="sandbox_runtime_inventory_limit"):
        discover(runtime)


def test_prefix_directory_symlinks_are_not_walked(runtime):
    prefix, system, _executable = runtime
    (prefix / "loop").symlink_to(prefix, target_is_directory=True)
    (prefix / "external").symlink_to(system, target_is_directory=True)
    elf(system / "unrelated.so", needed=("missing.so",))
    assert discover(runtime)


def test_no_external_loader_or_system_directory_scan(runtime, monkeypatch):
    import os
    import subprocess

    prefix, system, executable = runtime
    elf(executable, needed=("libc.so",))
    elf(system / "libc.so")
    real_scandir = os.scandir

    def limited_scandir(path):
        assert str(path).startswith(str(prefix))
        return real_scandir(path)

    def no_command(*args, **kwargs):
        raise AssertionError("external command executed")

    monkeypatch.setattr(os, "scandir", limited_scandir)
    monkeypatch.setattr(subprocess, "run", no_command)
    monkeypatch.setattr(subprocess, "Popen", no_command)
    assert discover(runtime)
