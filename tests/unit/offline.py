"""Imported by every unit-test module: any real HTTP request fails loudly instead of reaching the network.

httpx clients (fetch's shared client, MCP sessions) all send through httpx.Client.send; replacing it makes a missed
stub an AssertionError (which fetch's retry loop does not swallow) rather than a silent live call.
"""
import httpx


def _blocked(self, request, *a, **k):
    raise AssertionError(f"network call in an offline unit test: {request.method} {request.url.host}")


httpx.Client.send = _blocked
