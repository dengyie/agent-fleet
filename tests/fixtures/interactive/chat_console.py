"""A real console child for bounded chat input, without any Hub or provider."""
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from tools.agf_chat_terminal import ChatTerminal

if os.name == 'nt' and os.environ.get('CHAT_INPUT_CP'):
    import ctypes
    assert ctypes.windll.kernel32.SetConsoleCP(int(os.environ['CHAT_INPUT_CP']))

with ChatTerminal() as terminal:
    print('CHAT_READY', flush=True)
    try:
        while True:
            line = terminal.poll(.05)
            if line is not None:
                print('LENGTH=' + str(len(line)), flush=True)
                print('DIGEST=' + __import__('hashlib').sha256(line.encode('utf-8')).hexdigest(), flush=True)
                if os.environ.get('CHAT_FINISH_AFTER_LINE') == '1':
                    break
    except EOFError:
        print('CHAT_EOF', flush=True)
    except KeyboardInterrupt:
        print('CHAT_INTERRUPT', flush=True)
