"""A signed-in API client for the helper scripts."""

import sys
from getpass import getpass

import httpx

URL = "http://127.0.0.1:8000"


def signed_in_client():
    name = input("Name: ")
    password = getpass("Password (hidden as you type): ")
    reply = httpx.post(
        URL + "/login", json={"username": name, "password": password}, timeout=30
    )
    if reply.status_code != 200:
        sys.exit(reply.json()["detail"])
    return httpx.Client(base_url=URL, cookies=reply.cookies, timeout=30)