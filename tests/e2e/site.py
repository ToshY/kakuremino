"""The unit tests' fake site as a server for the end-to-end tests (the `e2e-site` service).

HTTP on port 9000, HTTPS on port 9443 with a certificate for `tls-site` from a throwaway CA (the
engine for `tls-site` doesn't verify it).
"""

import threading
from http.server import ThreadingHTTPServer

from kakuremino.ca import CertificateAuthority
from tests.conftest import FakeSite

HTTP_PORT = 9000
HTTPS_PORT = 9443


def main() -> None:
    http = ThreadingHTTPServer(("0.0.0.0", HTTP_PORT), FakeSite)
    https = ThreadingHTTPServer(("0.0.0.0", HTTPS_PORT), FakeSite)
    context = CertificateAuthority.load_or_create(None).context_for("tls-site")
    https.socket = context.wrap_socket(https.socket, server_side=True)
    threading.Thread(target=https.serve_forever, daemon=True).start()
    print(f"fake site on :{HTTP_PORT} (http) and :{HTTPS_PORT} (https)", flush=True)
    http.serve_forever()


if __name__ == "__main__":
    main()
