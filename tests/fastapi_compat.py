"""Runs tests/xitoapi_app as a binary and as `python app.py`, which is FastAPI, and compares
every response. Run scripts/test.sh first, which builds the binary:

    uv run tests/fastapi_compat.py
"""
import json
import os
import pathlib
import signal
import socket
import subprocess
import sys
import tempfile
import time
from urllib.parse import quote

ROOT = pathlib.Path(__file__).resolve().parent.parent
APP = ROOT / "tests/xitoapi_app/app.py"
ENVIRONMENT = os.environ | {"PYTHONPATH": str(ROOT), "PYTHONDONTWRITEBYTECODE": "1"}
IGNORED = ("date", "server", "connection", "content-length")

PATHS = """/started /query /query?s= /query?s=x&i=&tag= /query?s=x&s=y&i=1&i=2 /query?s=x&tag=1&tag=x&tag=2
/query?s=x&more=a&more= /query?s=x&more /query?s=%C3%A9&%C3%A9=%F0%9F%98%80 /query?s=x&o=3&last=4
/query?s=x&last=null /query?s=x&tags=3 /query?i=x&f=x&b=x&o=x&last=x&tag=x /required /required?tag=1.5&the-n=2
/required?tag=x&tag=&n=3 /me /me?token=bob /me?token= /me?token=bob&size=99 /me?token=b&size=x /me?size=x
/counts /counts /same-signature /errors/x /errors/x?m=y /errors/1?q=1&m=y /maybe /maybe?name=q /maybe?name=
/classes /classes?size=3&by=z /classes?size=x
/inherited /inherited?size=3&page=4 /inherited?size=x&page= /inherited?low=9&high=x&name=z /text /html /away /nothing /plain-dict /numbers /mismatch
/converted /crash /teapot /empty-error /unchanged /explicit-empty /explicit-unchanged /nope /tags /tags /tags/ /secret /slash /slash/ /files/a/b.txt /files/
/two /users /docs /redoc /openapi.json /values/1/2/yes/a%20b /values/x/y/z/w
/with-headers /response-direct /response-error""".split()

TEXTS = ["", "0", "1", "-1", "+1", "--1", "007", "1.0", "1.", ".0", "1.5", "1e2", "1E400", "1_000", "1__0", "_1", "1_",
         "2.0_0", " 1 ", "\t1\n", "\u00a01", "\u0661", "0x10", "inf", "-Infinity", "nan", "NaN", "infinit", "1,5",
         "9223372036854775807", "-9223372036854775808",  # larger ones the binary rejects
         "true", "TRUE", "True", " true", "on", "off", "yes", "No", "t", "F", "y", "n", "2", "null", "None",
         "caf\u00e9", "\U0001f600", "a/b?c#d%e&f=g+h"]

VALUES = ["null", "true", "false", "0", "1", "2", "-0", "1.0", "0.0", "1.5", "-0.0", "1e2", "1e400", "NaN", "-Infinity",
          "9223372036854775807", "-9223372036854775808", "1e30", "9.3e18",
          "[]", "[1]", "[null]", '[["1"], 2]', "{}", '{"a": 1}', '{"1": 2, " 2 ": "3", "x": 4}', '{"name": "n"}',
          '{"name": 1, "price": "x", "tags": "y"}', '{"name": "n", "price": "2.5", "tags": ["a", 1], "more": 1}',
          '{"name": "a", "name": "b"}', *(json.dumps(text) for text in TEXTS)]

BODIES = [b"", b"null", b"[]", b"{}", b"{", b'{"a" 1}', b'{"a":1,}', b"[1,]", b"[1 2]", b"nul", b'"a', b'"\\x"', b"{} x",
          b" {} ", b'"\xff"', b"\xef\xbb\xbf{}", b"\n\n  [", b'{"name": "a"}', b'{"name": "a", "password": "b"}',
          '{"name": "é😀", "password": "\\ud83d\\ude00"}'.encode(), b"[" * 50, b"01", b"'a'"]

TYPES = [None, "application/json", "application/json; charset=utf-8", "Application/JSON", "application/vnd.api+json",
         "application/jsonx", "text/plain", "text/json", "application/x-www-form-urlencoded"]


def requests():
    for path in PATHS:
        yield "GET", path, None, b""
    for path in ("/tags", "/tags/", "/two", "/nope", "/me", "/gone", "/teapot"):
        for method in ("HEAD", "PUT", "DELETE", "OPTIONS"):
            yield method, path, None, b""
    for text in TEXTS:
        part = quote(text, safe="")
        if text:
            yield "GET", f"/values/{part}/{part}/{part}/{part}", None, b""
        yield "GET", f"/query?s={part}&i={part}&f={part}&b={part}&o={part}&tag={part}&last={part}", None, b""
    good = {"i": "1", "f": "1", "b": "true", "s": '"s"'}
    for name in ("i", "f", "b", "s", "o", "items", "names", "ids", "part"):
        for value in VALUES:
            fields = good | {name: value}
            body = "{" + ", ".join(f'"{key}": {item}' for key, item in fields.items()) + "}"
            yield "POST", "/everything", "application/json", body.encode()
    for name in good:
        fields = {key: item for key, item in good.items() if key != name}
        yield "POST", "/everything", "application/json", json.dumps(fields).encode()
    for path in ("/list", "/dict/1?q=1", "/optional", "/default"):
        for value in VALUES:
            yield "POST", path, "application/json", value.encode()
    for path in ("/users", "/optional", "/default", "/order-of-errors", "/dict/x"):
        for body in BODIES:
            yield "POST", path, "application/json", body
    for kind in TYPES:
        for body in (b"", b'{"name": "a", "password": "b"}', b"{", b"\xff"):
            yield "POST", "/users", kind, body
    user = b'{"name": "a", "password": "hunter2"}'
    for path in ("/users/all", "/users/wrapped", "/gone", "/two", "/tags", "/with-body-headers"):
        yield "POST", path, "application/json", user
    for path in ("/things/1", "/things/x", "/things/2?q=a", "/things"):
        for method in ("GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"):
            for body in (b"", user, b"[" + user + b"]", b'["a", "b"]', b"[1]", b"{", b"null"):
                yield method, path, "application/json", body
    for order in ('{"items": []}', '{"items": [{"name": "a"}]}', '{"items": [{}, 1]}',
                  '{"items": [{"name": "a"}], "buyer": {"name": "b", "password": "x"}}',
                  '{"items": [{"name": "a"}], "buyer": {"email": 1}}'):
        yield "POST", "/order", "application/json", order.encode()


def exchange(port, method, path, kind, body):
    head = f"{method} {path} HTTP/1.1\r\nHost: example.com\r\nConnection: close\r\n"
    if kind:
        head += f"Content-Type: {kind}\r\n"
    if body or method == "POST":
        head += f"Content-Length: {len(body)}\r\n"
    with socket.create_connection(("127.0.0.1", port), timeout=5) as s:
        s.sendall(head.encode() + b"\r\n" + body)
        data = b""
        while chunk := s.recv(65536):
            data += chunk
    head, _, body = data.partition(b"\r\n\r\n")
    status, *lines = head.decode("latin-1").split("\r\n")
    headers = sorted((k.lower(), v) for line in lines for k, v in (line.split(": ", 1),) if k.lower() not in IGNORED)
    return int(status.split()[1]), headers, body


def same(ours, theirs):
    if ours[:2] != theirs[:2]:
        return False
    if ours[2] == theirs[2]:
        return True
    try:
        # Pydantic writes 1e-7 and Codon 1e-07. repr() keeps 1 and 1.0 apart.
        return repr(json.loads(ours[2])) == repr(json.loads(theirs[2]))
    except ValueError:
        return False


def start(*command):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    process = subprocess.Popen([*command, str(port), "1"], env=ENVIRONMENT, start_new_session=True,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(500):
        try:
            socket.create_connection(("127.0.0.1", port)).close()
            return process, port
        except ConnectionRefusedError:
            time.sleep(0.02)
    process.kill()
    sys.exit(f"{command[0]} did not start")


def development():
    """Checks what `python app.py` adds to FastAPI: reload, and the errors of the build."""
    with tempfile.TemporaryDirectory() as tmp:
        app = pathlib.Path(tmp).resolve() / "app.py"
        source = ("import sys\nfrom xitoapi import XitoAPI\napp = XitoAPI()\n@app.get('/')\n"
                  "def f(n: int = 1) -> int:\n    return n\nif __name__ == '__main__':\n    app.run(port=int(sys.argv[1]))\n")
        app.write_text(source)
        process, port = start(sys.executable, app)
        try:
            assert exchange(port, "GET", "/", None, b"")[2] == b"1"
            app.write_text(source.replace("n: int = 1", "n: int = 23"))
            for _ in range(100):
                time.sleep(0.1)
                try:
                    if exchange(port, "GET", "/", None, b"")[2] == b"23":
                        break
                except OSError:
                    pass
            else:
                sys.exit("an edit did not reload the app")
        finally:
            os.killpg(process.pid, signal.SIGKILL)
            process.wait()
        app.write_text(source.replace("n: int = 1", "n: dict"))
        said = [subprocess.run([sys.executable, *command, app], env=ENVIRONMENT, capture_output=True, text=True)
                for command in ([], ["-m", "xito_cli", "check"])]
        assert said[0].returncode and said[0].stderr == said[1].stderr, said


def main():
    development()
    servers = [start(ROOT / "build/xitoapi_app"), start(sys.executable, APP)]
    count = different = 0
    try:
        for request in requests():
            count += 1
            ours, theirs = (exchange(port, *request) for _, port in servers)
            if not same(ours, theirs):
                different += 1
                print(f"{request}\n  binary  {ours}\n  fastapi {theirs}")
    finally:
        for process, _ in servers:
            os.killpg(process.pid, signal.SIGKILL)  # the reloader has a child
            process.wait()
    print(f"{count} requests, {different} answered differently")
    sys.exit(different != 0)


main()
