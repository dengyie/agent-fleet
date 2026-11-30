"""Inert Python-only ConPTY fixture; no provider/model/authentication use."""
import ctypes
import hashlib
import io
import os
import signal
import subprocess
import sys
import time
from pathlib import Path


def main():
    mode = sys.argv[1]
    if mode == 'argv':
        print('中文原生终端 TTY=' + str(os.isatty(0)), flush=True)
        print('ARG_SHA256=' + hashlib.sha256(sys.argv[2].encode('utf-8')).hexdigest(), flush=True)
    elif mode == 'interrupt':
        signal.signal(signal.SIGINT, lambda *_: sys.exit(42))
        print(input(), flush=True)
        size = os.get_terminal_size(1)
        print(f'{size.columns}x{size.lines} READY', flush=True)
        time.sleep(30)
    elif mode == 'sleep':
        time.sleep(60)
    elif mode == 'descendant':
        child = subprocess.Popen([sys.executable, str(Path(__file__).resolve()), 'sleep'])
        Path(sys.argv[2]).write_text(str(child.pid), encoding='utf-8')
    elif mode == 'tree':
        child = subprocess.Popen([sys.executable, str(Path(__file__).resolve()), 'sleep'])
        Path(sys.argv[2]).write_text(str(child.pid), encoding='utf-8')
        time.sleep(60)
    elif mode in ('owner', 'restoration'):
        # Insert only our repository so an outer Python process can exercise
        # real OS kill-on-close semantics without depending on PYTHONPATH.
        root = Path(__file__).resolve().parents[3]
        sys.path.insert(0, str(root))
        from tools.interactive.windows_terminal import WindowsTerminalSession, _Win32
        if mode == 'owner':
            terminal = WindowsTerminalSession(stdin=io.BytesIO(), stdout=io.BytesIO())
            terminal.spawn([sys.executable, str(Path(__file__).resolve()), 'tree', sys.argv[2] + '.grandchild'],
                Path.cwd(), dict(os.environ), size=(80, 24))
            Path(sys.argv[2]).write_text(str(terminal.child.pid), encoding='utf-8')
            time.sleep(60)
        else:
            api = _Win32()
            def snapshot():
                modes = []
                for stream in (sys.stdin.buffer, sys.stdout.buffer):
                    value = ctypes.c_ulong()
                    assert api.GetConsoleMode(api.stream_handle(stream), ctypes.byref(value))
                    modes.append(value.value)
                return modes, api.GetConsoleCP(), api.GetConsoleOutputCP()
            original = snapshot()
            terminal = WindowsTerminalSession()
            terminal.spawn([sys.executable, '-c', 'print("nested fixture")'],
                Path.cwd(), dict(os.environ), size=(80, 24))
            try:
                assert terminal.pump() == 0
            finally:
                terminal.close()
            assert snapshot() == original
            assert terminal.cleanup_verified
            print('RESTORED', flush=True)
    else:
        raise SystemExit(2)


if __name__ == '__main__':
    main()
