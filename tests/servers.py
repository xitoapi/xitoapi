"""Starts the programs under test and talks HTTP to them."""
import socket
import subprocess
import time


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def connect(port, timeout=5):
    return socket.create_connection(("127.0.0.1", port), timeout=timeout)


def start(command, port):
    proc = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    for _ in range(200):
        try:
            connect(port).close()
            return proc
        except ConnectionRefusedError:
            if proc.poll() is not None:
                raise AssertionError(proc.stderr.read().decode())
            time.sleep(0.02)
    proc.kill()
    raise AssertionError("server did not start")


def stop(proc):
    proc.kill()
    proc.communicate()


def read_response(f, head=False):
    """Reads one response; returns (status, headers, body)."""
    line = f.readline()
    if not line:
        raise EOFError("connection closed")
    status = int(line.split()[1])
    headers = {}
    while (line := f.readline()) not in (b"\r\n", b""):
        name, value = line.decode().split(":", 1)
        headers[name.lower()] = value.strip()
    body = b"" if head else f.read(int(headers.get("content-length", 0)))
    return status, headers, body
