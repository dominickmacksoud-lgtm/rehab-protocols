#!/usr/bin/env python3
"""
test-check-links.py - regression tests for check-links.py classification logic.

Runs offline in ~2 seconds against a throwaway localhost server, so it needs no
network and cannot be thrown off by a real site changing its behaviour.

    python test-check-links.py        # exit 0 = all passed, 1 = something regressed

Each case pins down a decision that is easy to undo by accident. The two that
matter most:

  * soft-404 vs. interstitial. A .pdf URL that answers 200 with HTML is either a
    dead link wearing a page costume (must fail the run) or a download gate like
    PMC's "Preparing to download" (must NOT fail the run -- a browser gets the PDF
    fine). Collapsing these two into one status is what makes a link checker cry
    wolf until people stop reading it.
  * headers are not evidence. Servers mislabel PDFs, and servers reject HEAD on
    URLs that GET perfectly well. Both are settled by looking at the actual bytes.

The TLS cases also run on localhost, with throwaway certificates made by the
openssl CLI (skipped with a notice if it is missing). A server that leaves its
intermediate out of the chain, as hsc.unm.edu does, must read as WARN, and a file
missing from it must still read as BROKEN; a self-signed server must stay ERROR.
"""

import importlib.util
import shutil
import ssl
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

TARGET = Path(__file__).resolve().parent / "check-links.py"

spec = importlib.util.spec_from_file_location("checklinks", TARGET)
cl = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cl)


# Fixtures

REAL_PDF = b"%PDF-1.4\n" + b"x" * 4000       # valid magic, comfortably over MIN_PDF_BYTES
TINY_PDF = b"%PDF-1.4\n" + b"x" * 50         # valid magic but implausibly small
DEAD_PAGE = b"<html><body>Page not found</body></html>" * 40
INTERSTITIAL = (b"<html><head><title>Preparing to download ...</title></head>"
                b"<body>Please wait</body></html>") * 20
# A genuine marketing page: 200, real content, and none of DEAD_PAGE_MARKERS.
# This is what a host serves after it retires an asset tree and blanket-redirects
# it, which is why text matching alone cannot catch that case.
MARKETING = (b"<html><head><title>About Our Hospital</title></head><body>"
             b"A teaching hospital committed to excellence in patient care, "
             b"research and education.</body></html>") * 20

# path -> (status, content-type, body)
ROUTES = {
    "/real.pdf":     (200, "application/pdf", REAL_PDF),
    "/soft404.pdf":  (200, "text/html; charset=utf-8", DEAD_PAGE),
    "/tiny.pdf":     (200, "application/pdf", TINY_PDF),
    "/missing.pdf":  (404, "text/html", b"nope"),
    "/moved.pdf":    (301, None, None),
    "/temp.pdf":     (302, None, None),
    "/headless.pdf": (200, "application/pdf", REAL_PDF),   # but 403s on HEAD, see below
    "/liar.pdf":     (200, "text/plain", REAL_PDF),
    "/interst.pdf":  (200, "text/html; charset=utf-8", INTERSTITIAL),
    "/retired-protocol-for-acl.pdf": (301, None, None),
    "/kept-protocol-for-mcl.pdf":    (301, None, None),
    "/en/about/our-hospital": (200, "text/html; charset=utf-8", MARKETING),
    "/viewer":                (200, "text/html; charset=utf-8", INTERSTITIAL),
}

# Where each redirecting route points. Anything not listed lands on /real.pdf.
REDIRECTS = {
    "/retired-protocol-for-acl.pdf": "/en/about/our-hospital",
    "/kept-protocol-for-mcl.pdf":    "/viewer?file=kept-protocol-for-mcl.pdf",
}

# path -> (expected status, why this case exists)
CASES = {
    "/real.pdf":     (cl.OK, "ordinary healthy PDF"),
    "/soft404.pdf":  (cl.WRONG_TYPE, "200 + HTML naming a dead page must fail the run"),
    "/tiny.pdf":     (cl.WARN, "valid PDF under MIN_PDF_BYTES is probably an error page"),
    "/missing.pdf":  (cl.BROKEN, "a real 404 is broken"),
    "/moved.pdf":    (cl.REDIRECT_PERM, "301/308 means the CSV should be updated"),
    "/temp.pdf":     (cl.REDIRECT_TEMP, "302/307 must NOT invite a CSV edit"),
    "/headless.pdf": (cl.OK, "HEAD rejected with 403, ranged GET rescues it"),
    "/liar.pdf":     (cl.OK, "content-type lies; %PDF magic bytes win"),
    "/interst.pdf":  (cl.WARN, "download gate, not a dead link, so it must not fail"),
    "/retired-protocol-for-acl.pdf":
        (cl.WRONG_TYPE, "301 onto an unrelated real page is a soft-404 in disguise"),
    "/kept-protocol-for-mcl.pdf":
        (cl.WARN, "redirect that still names the document is a viewer, not a death"),
}


# host -> (expected per-request delay, why this case exists)
PACING = [
    ("web.archive.org", 2.5, "archive.org throttles at DELAY and serves HTML, not PDFs"),
    ("WEB.ARCHIVE.ORG", 2.5, "host casing must not defeat the override"),
    ("example.org", 0.3, "ordinary hosts keep the default DELAY"),
]


# path on the incomplete-chain server -> (expected status, why this case exists)
TLS_CASES = {
    "/real.pdf":    (cl.WARN, "missing intermediate: browsers cope, so warn, never fail"),
    "/missing.pdf": (cl.BROKEN, "verification-off retry must still catch a dead file"),
}
SELF_SIGNED_CASE = (cl.ERROR, "self-signed is a real fault, not a chain gap; stays ERROR")


def _openssl(*args, cwd):
    subprocess.run(["openssl", *args], cwd=cwd, check=True, capture_output=True)


def make_certs(d):
    """Root CA -> intermediate -> leaf, plus an unrelated self-signed leaf."""
    ext = {
        "ca.ext":   "basicConstraints=critical,CA:TRUE\nkeyUsage=critical,keyCertSign,cRLSign\n"
                    "subjectKeyIdentifier=hash\nauthorityKeyIdentifier=keyid:always\n",
        "leaf.ext": "basicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature,keyEncipherment\n"
                    "extendedKeyUsage=serverAuth\nsubjectAltName=IP:127.0.0.1\n"
                    "subjectKeyIdentifier=hash\nauthorityKeyIdentifier=keyid:always\n",
    }
    for name, body in ext.items():
        (d / name).write_text(body)
    _openssl("req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2",
             "-subj", "/CN=Test Root", "-keyout", "root.key", "-out", "root.pem",
             "-addext", "basicConstraints=critical,CA:TRUE",
             "-addext", "keyUsage=critical,keyCertSign,cRLSign", cwd=d)
    for name, signer, extfile in (("inter", "root", "ca.ext"), ("leaf", "inter", "leaf.ext")):
        _openssl("req", "-new", "-newkey", "rsa:2048", "-nodes", "-subj", f"/CN=Test {name}",
                 "-keyout", f"{name}.key", "-out", f"{name}.csr", cwd=d)
        _openssl("x509", "-req", "-in", f"{name}.csr", "-CA", f"{signer}.pem",
                 "-CAkey", f"{signer}.key", "-CAcreateserial", "-days", "2",
                 "-extfile", extfile, "-out", f"{name}.pem", cwd=d)
    _openssl("req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2",
             "-subj", "/CN=Self Signed", "-keyout", "self.key", "-out", "self.pem",
             "-addext", "subjectAltName=IP:127.0.0.1", cwd=d)


def https_server(certfile, keyfile):
    """Serves ROUTES over TLS presenting only certfile, i.e. no intermediate."""
    server = HTTPServer(("127.0.0.1", 0), Handler)
    sctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    sctx.load_cert_chain(certfile, keyfile)
    server.socket = sctx.wrap_socket(server.socket, server_side=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"https://127.0.0.1:{server.server_address[1]}"


def run_tls_cases(report):
    """Returns the number of cases run (0 if openssl is unavailable)."""
    if not shutil.which("openssl"):
        print("  SKIP  TLS cases: openssl CLI not found")
        return 0
    with tempfile.TemporaryDirectory() as tmp:
        d = Path(tmp)
        make_certs(d)
        # Trust the test root, the way the system store trusts SSL.com's root.
        ctx = cl.make_ssl_context()
        ctx.load_verify_locations(str(d / "root.pem"))
        opener, tracker = cl.make_opener(ctx)

        server, base = https_server(d / "leaf.pem", d / "leaf.key")
        try:
            for path, (expected, why) in TLS_CASES.items():
                report("tls" + path, expected,
                       cl.check_url(opener, tracker, base + path)["status"], why)
        finally:
            server.shutdown()

        server, base = https_server(d / "self.pem", d / "self.key")
        try:
            expected, why = SELF_SIGNED_CASE
            report("tls-self-signed", expected,
                   cl.check_url(opener, tracker, base + "/real.pdf")["status"], why)
        finally:
            server.shutdown()
    return len(TLS_CASES) + 1


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _serve(self, with_body):
        path = self.path.split("?")[0]
        if path not in ROUTES:
            self.send_response(404)
            self.end_headers()
            return

        code, ctype, body = ROUTES[path]

        # Mimic the servers that answer GET but slam the door on HEAD.
        if path == "/headless.pdf" and not with_body:
            self.send_response(403)
            self.end_headers()
            return

        if code in (301, 302):
            self.send_response(code)
            self.send_header("Location", REDIRECTS.get(path, "/real.pdf"))
            self.end_headers()
            return

        self.send_response(code)
        if ctype:
            self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if with_body:
            self.wfile.write(body)

    def do_HEAD(self):
        self._serve(False)

    def do_GET(self):
        self._serve(True)


def main():
    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"

    default_delay = cl.DELAY
    cl.DELAY = 0   # no politeness pause against ourselves
    opener, tracker = cl.make_opener(cl.make_ssl_context())

    print(f"\n  testing {TARGET.name} against {base}\n")
    failures = []

    def report(name, expected, got, why):
        ok = got == expected
        if not ok:
            failures.append((name, expected, got, why))
        print(f"  {'PASS' if ok else 'FAIL'}  {name:<15} "
              f"{got if ok else f'{expected} -> {got}':<28} {why}")

    try:
        for path, (expected, why) in CASES.items():
            report(path, expected, cl.check_url(opener, tracker, base + path)["status"], why)
        # Throttle-prone hosts get their own pause. Checked as a lookup
        # rather than by timing a request: what matters is that the table
        # is consulted at all and that host casing cannot defeat it.
        for host, expected_delay, why in PACING:
            got = cl.HOST_DELAY.get(host.lower(), default_delay)
            ok = got == expected_delay
            if not ok:
                failures.append((host, expected_delay, got, why))
            print(f"  {'PASS' if ok else 'FAIL'}  {host:<15} "
                  f"{f'{got}s' if ok else f'{expected_delay} -> {got}':<28} {why}")
    finally:
        server.shutdown()

    tls_run = run_tls_cases(report)

    total = len(CASES) + len(PACING) + tls_run
    print(f"\n  {total - len(failures)}/{total} passed\n")
    for path, expected, got, why in failures:
        print(f"  {path} expected {expected}, got {got}\n      {why}")

    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
