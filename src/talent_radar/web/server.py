"""Run the jobs page on this computer only."""

from __future__ import annotations

import contextlib
import socket
import webbrowser

import uvicorn

from talent_radar.web.app import create_app

HOST = "127.0.0.1"


class PortInUse(Exception):
    """Something else is already listening on the port."""


def serve(port: int, *, open_browser: bool = True) -> None:
    """Serve the page until Ctrl+C."""
    with listen(port) as listener:
        url = f"http://{HOST}:{port}"
        print(f"Jobs page: {url}  (Ctrl+C to stop)", flush=True)
        # The socket is already listening, so the browser waits until the app is ready.
        if open_browser:
            webbrowser.open(url)
        app = create_app(port)
        config = uvicorn.Config(app, log_config=None, log_level="warning")
        with contextlib.suppress(KeyboardInterrupt):
            uvicorn.Server(config).run(sockets=[listener])
        for job_id in app.state.resumes.active():
            print(f"Stopped before the resume for #{job_id} was done. Nothing was saved.")


def listen(port: int) -> socket.socket:
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        listener.bind((HOST, port))
        listener.listen()
    except OSError as error:
        listener.close()
        raise PortInUse(str(error)) from error
    return listener
