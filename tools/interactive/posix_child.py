"""Acquire the controlling terminal in a fresh Python process, then exec argv.

No preexec_fn runs inside the multi-threaded Fleet parent.  This helper has no
application imports, credentials, protocol parsing or shell evaluation.
"""
import fcntl
import os
import sys
import termios


def main():
    if len(sys.argv) < 3:
        return 64
    error_fd = int(sys.argv[1])
    try:
        os.set_inheritable(error_fd, False)
        fcntl.ioctl(0, termios.TIOCSCTTY, 0)
        os.tcsetpgrp(0, os.getpgrp())
        os.execvpe(sys.argv[2], sys.argv[2:], os.environ)
    except OSError:
        os.write(error_fd, b'terminal_spawn_failed')
        os.write(2, b'agf: terminal_spawn_failed\n')
        return 127


if __name__ == '__main__':
    raise SystemExit(main())
