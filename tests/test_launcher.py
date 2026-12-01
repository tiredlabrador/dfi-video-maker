"""
Tests for picking the port the app runs on.

Found when restarting the app: right after the previous copy stopped, its port
was briefly in the operating system's "just closed" state. The server itself
can reuse a port in that state, but the launcher's check couldn't, so it
wrongly decided the port was taken and fell back to a random one — and the
Raycast shortcut, which looks on the usual port, found nothing.
"""
import socket

from app.__main__ import _first_free_port


def test_a_port_that_has_only_just_been_closed_is_still_used():
    server = socket.socket()
    server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    server.bind(("127.0.0.1", 0))
    port = server.getsockname()[1]
    server.listen()
    client = socket.create_connection(("127.0.0.1", port))
    conn, _ = server.accept()
    conn.close()                      # server side closes first: TIME_WAIT
    client.close()
    server.close()
    assert _first_free_port("127.0.0.1", port) == port


def test_a_port_genuinely_in_use_is_not_used():
    busy = socket.socket()
    busy.bind(("127.0.0.1", 0))
    busy.listen()
    try:
        assert _first_free_port("127.0.0.1", busy.getsockname()[1]) == 0
    finally:
        busy.close()


def test_a_second_launch_finds_the_copy_already_running(tmp_path):
    """
    A second copy would open on another port, where the browser keeps a
    separate memory: the track list would look lost.
    """
    import threading
    from app.__main__ import _already_running
    from app.server import app_version, create_server
    srv = create_server(port=0, work_dir=str(tmp_path))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    port = srv.server_address[1]
    try:
        assert _already_running("127.0.0.1", port) == app_version()
    finally:
        srv.shutdown()
        srv.server_close()
    assert _already_running("127.0.0.1", port) is None


def test_something_else_on_the_port_is_not_mistaken_for_the_app():
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer
    from app.__main__ import _already_running

    class Other(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"<h1>hello</h1>")

        def log_message(self, *args):
            pass
    other = HTTPServer(("127.0.0.1", 0), Other)
    threading.Thread(target=other.serve_forever, daemon=True).start()
    try:
        assert _already_running("127.0.0.1", other.server_address[1]) is None
    finally:
        other.shutdown()
        other.server_close()


def test_something_that_is_not_a_web_server_is_not_mistaken_for_the_app():
    import threading
    from app.__main__ import _already_running
    other = socket.socket()
    other.bind(("127.0.0.1", 0))
    other.listen()

    def answer():
        conn, _ = other.accept()
        conn.recv(1000)
        conn.sendall(b"220 mail.example ready\r\n")
        conn.close()
    threading.Thread(target=answer, daemon=True).start()
    try:
        assert _already_running("127.0.0.1", other.getsockname()[1]) is None
    finally:
        other.close()
