"""Acquire a PTY in an independent session, then exec the native program; no Shell parsing or Agent loop."""
import fcntl
import os
import sys
import termios


def main():
    command = sys.argv[1:]
    if not command or command.pop(0) != "--" or not command:
        raise SystemExit("terminal worker requires explicit argv")
    fcntl.ioctl(0, termios.TIOCSCTTY, 0)
    os.execvpe(command[0], command, os.environ)


if __name__ == "__main__":
    main()
