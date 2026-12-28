"""Authorize a Toon gateway app from a local browser."""

import argparse
import hmac
import secrets
import sys
import time
from getpass import getpass
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from gateway import (
    GatewayError, PROFILES, agreements, authorize_url, locked_store, required_text,
    save_store, token_request,
)


def callback_code(target, callback_path, state):
    parsed = urlsplit(target)
    if parsed.path != callback_path:
        return None
    query = parse_qs(parsed.query)
    returned = query.get("state", [])
    if len(returned) != 1 or not hmac.compare_digest(returned[0].encode("utf-8"), state.encode("ascii")):
        return None
    codes = query.get("code", [])
    if "error" in query or len(codes) != 1:
        raise GatewayError("Toon authorization was denied or returned no code")
    return codes[0]


def receive_code(environment, client_id, port, *, paste_callback=False):
    path = "/oauth/callback"
    callback = f"http://127.0.0.1:{port}{path}"
    state = secrets.token_urlsafe(32)
    if paste_callback:
        deadline = time.monotonic() + 300
        print("Open this link in your browser within five minutes:")
        print(authorize_url(environment, client_id, callback, state), flush=True)
        target = getpass("Paste the final callback URL from the browser address bar: ").strip()
        if time.monotonic() >= deadline:
            raise GatewayError("The Toon authorization attempt expired")
        return callback, pasted_callback_code(target, callback, state)
    result = []

    class CallbackHandler(BaseHTTPRequestHandler):
        timeout = 5

        def log_message(self, *_):
            pass

        def do_GET(self):
            if self.headers.get("Host") != f"127.0.0.1:{port}" or result:
                self.reply(400, "Invalid callback.")
                return
            try:
                code = callback_code(self.path, path, state)
                if code is None:
                    self.reply(400, "Invalid callback.")
                    return
                result.append(code)
                self.reply(200, "Callback received. Return to the terminal to finish setup.")
            except GatewayError as exc:
                result.append(exc)
                self.reply(400, "Authorization failed. Return to the terminal.")

        def reply(self, status, message):
            self.send_response(status)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "no-referrer")
            self.end_headers()
            self.wfile.write(message.encode("utf-8"))

    with HTTPServer(("127.0.0.1", port), CallbackHandler) as server:
        server.timeout = 1
        deadline = time.monotonic() + 300
        print("Open this link in a browser on this machine within five minutes:")
        print(authorize_url(environment, client_id, callback, state), flush=True)
        while not result and time.monotonic() < deadline:
            server.handle_request()
    if not result:
        raise GatewayError("No matching Toon callback received within five minutes")
    if isinstance(result[0], GatewayError):
        raise result[0]
    return callback, result[0]


def pasted_callback_code(target, callback, state):
    try:
        parsed = urlsplit(target)
    except ValueError:
        raise GatewayError("Invalid Toon callback URL") from None
    expected = urlsplit(callback)
    if (parsed.scheme, parsed.netloc, parsed.path, parsed.fragment) != (
        expected.scheme, expected.netloc, expected.path, "",
    ):
        raise GatewayError("The callback URL does not match the registered redirect")
    code = callback_code(target, expected.path, state)
    if code is None:
        raise GatewayError("The callback does not match this authorization attempt")
    return code


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("environment", choices=PROFILES)
    parser.add_argument("store", type=Path, help="Token file in a private directory")
    parser.add_argument("--port", type=int, default=18081)
    parser.add_argument("--paste-callback", action="store_true",
                        help="Read the callback URL in the terminal instead of listening on loopback")
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("--port must be between 1 and 65535")
    if not sys.stdin.isatty():
        parser.error("run this helper from an interactive terminal")
    try:
        if args.store.parent.stat().st_mode & 0o077:
            raise GatewayError("Create a private token directory (mode 0700) first")
        credentials = {
            "environment": args.environment,
            "client_id": required_text(input("Toon consumer key: ").strip()),
            "client_secret": required_text(getpass("Toon consumer secret: ").strip()),
        }
        callback, code = receive_code(
            args.environment, credentials["client_id"], args.port,
            paste_callback=args.paste_callback,
        )
        with locked_store(args.store):
            credentials.update(token_request(
                credentials, "authorization_code", code=code, redirect_uri=callback,
            ))
            choices = agreements(credentials)
            if len(choices) > 1:
                for index, item in enumerate(choices, 1):
                    print(f"{index}. {item['name']}")
                selection = int(input("Select the intended Toon by number: "))
                if not 1 <= selection <= len(choices):
                    raise ValueError
            else:
                selection = 1
            credentials["agreement"] = choices[selection - 1]
            save_store(args.store, credentials)
    except GatewayError as exc:
        parser.exit(1, f"{exc}\n")
    except (ValueError, EOFError):
        parser.exit(1, "Missing credentials or invalid agreement selection.\n")
    except OSError:
        parser.exit(1, "Could not open the private token store or bind the callback port.\n")
    print("Toon authorization and agreement discovery succeeded. Enable the plugin to verify status.")


if __name__ == "__main__":
    main()
