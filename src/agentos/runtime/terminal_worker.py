"""在独立 session 中取得 PTY 后 exec 原生程序；不解析 Shell，不运行 Agent 循环。"""
import fcntl
import os
import sys
import termios


def main():
    command = sys.argv[1:]
    if not command or command.pop(0) != "--" or not command:
        raise SystemExit("terminal worker 需要明确 argv")
    fcntl.ioctl(0, termios.TIOCSCTTY, 0)
    os.execvpe(command[0], command, os.environ)


if __name__ == "__main__":
    main()
