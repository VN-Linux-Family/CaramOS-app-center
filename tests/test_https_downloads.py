"""Every download of a recipe goes over https, also where a server sends it on to another address."""

from __future__ import annotations

import http.server
import os
import re
import shutil
import ssl
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path

RECIPES = Path(__file__).resolve().parents[1] / "usr/share/caramos-app-center/recipes"
PYTHON_RECIPES = sorted(path for path in RECIPES.iterdir() if path.is_file()
                        and re.search(r"(?m)^import urllib\.request$", path.read_text(encoding="utf-8")))
# Starts the recipe as the helper does, with no action (it ends with its usage line), then downloads as it would.
OPEN = """
import runpy, sys, urllib.request
sys.argv = sys.argv[1:]
try:
    runpy.run_path(sys.argv[0], run_name="__main__")
except SystemExit:
    pass
sys.stdout.buffer.write(urllib.request.urlopen(sys.argv[1], timeout=10).read())
"""


@unittest.skipUnless(shutil.which("openssl") and shutil.which("curl"), "needs openssl and curl")
class RedirectTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.folder = Path(tmp.name)
        cls.cert = cls.folder / "cert.pem"
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2", "-subj", "/CN=localhost",
                        "-addext", "subjectAltName=DNS:localhost", "-keyout", str(cls.folder / "key.pem"),
                        "-out", str(cls.cert)], check=True, capture_output=True)
        cls.asked: list[str] = []   # what the server without https was asked for

        class Answer(http.server.BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                if not isinstance(self.connection, ssl.SSLSocket):
                    cls.asked.append(self.path)
                goes = {"/to-http": f"http://localhost:{cls.plain}/file", "/to-https": "/file"}.get(self.path)
                self.send_response(302 if goes else 200)
                if goes:
                    self.send_header("Location", goes)
                self.send_header("Content-Length", "0" if goes else "4")
                self.end_headers()
                if not goes and self.command == "GET":
                    self.wfile.write(b"file")

            do_HEAD = do_GET

            def log_message(self, *_args) -> None:
                pass

        def serve(tls: bool) -> int:
            server = http.server.ThreadingHTTPServer(("localhost", 0), Answer)
            if tls:
                context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
                context.load_cert_chain(cls.cert, cls.folder / "key.pem")
                server.socket = context.wrap_socket(server.socket, server_side=True)
            threading.Thread(target=server.serve_forever, daemon=True).start()
            cls.addClassCleanup(server.server_close)
            cls.addClassCleanup(server.shutdown)
            return server.server_address[1]

        cls.plain = serve(False)
        cls.secure = f"https://localhost:{serve(True)}"
        cls.env = {**os.environ, "SSL_CERT_FILE": str(cls.cert), "CURL_CA_BUNDLE": str(cls.cert), "no_proxy": "*"}

    def setUp(self) -> None:
        self.asked.clear()

    def fetch(self, recipe: Path, page: str) -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, "-I", "-c", OPEN, str(recipe), self.secure + page], env=self.env,
                              capture_output=True, check=False, timeout=60)

    def test_python_recipes(self) -> None:
        self.assertGreaterEqual(len(PYTHON_RECIPES), 8)
        for recipe in PYTHON_RECIPES:
            with self.subTest(recipe=recipe.name):
                self.assertEqual(b"file", self.fetch(recipe, "/to-https").stdout)
                done = self.fetch(recipe, "/to-http")
                self.assertNotEqual(0, done.returncode)
                self.assertIn(b"an address without https (localhost)", done.stderr)
                self.assertEqual([], self.asked)

    def test_shell_recipes_say_why_and_do_not_try_again(self) -> None:
        script = f'. {RECIPES}/lib/common.sh; download "$1" "$WORK_DIR/out"; cat "$WORK_DIR/out"'
        for page, code in (("/to-https", 0), ("/to-http", 1)):
            with self.subTest(page=page):
                done = subprocess.run(["bash", "-c", script, "recipe", self.secure + page], env=self.env, text=True,
                                      capture_output=True, check=False, timeout=60)
                self.assertEqual(code, done.returncode, done.stderr)
                if code == 0:
                    self.assertIn("file", done.stdout)
                else:
                    self.assertTrue(done.stderr.strip().splitlines()[-1].startswith("The download was sent on to an address "
                                                                                    "without https"), done.stderr)
                    self.assertNotIn("trying again", done.stdout)
                self.assertEqual([], self.asked)


if __name__ == "__main__":
    unittest.main()
