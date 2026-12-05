"""Atomic create-only GitHub tag claims for Actions notification attempts."""
from __future__ import annotations

import json
from typing import Callable
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from .notifications import Event


def _request(method: str, url: str, token: str, body: dict | None) -> tuple[int, dict]:
    data = json.dumps(body).encode() if body is not None else None
    req = Request(url, data=data, method=method, headers={
        "Accept": "application/vnd.github+json", "Authorization": f"Bearer {token}",
        "X-GitHub-Api-Version": "2022-11-28", "Content-Type": "application/json",
    })
    try:
        with urlopen(req, timeout=5) as response:
            return response.status, json.load(response)
    except HTTPError as error:
        return error.code, {}


def claim_ref(event: Event, token: str, *,
              request: Callable[[str, str, str, dict | None], tuple[int, dict]] = _request) -> bool:
    """Create a permanent per-run/kind marker. Never update or delete markers."""
    if not token:
        raise ValueError("GitHub token missing")
    root = f"https://api.github.com/repos/{event.repository}/git"
    name = f"tags/factory-notifications/{event.run_id}/{event.kind.value}"
    status, result = request("POST", f"{root}/refs", token, {"ref": f"refs/{name}", "sha": event.commit})
    if status == 201:
        return True
    if status in (409, 422):
        status, result = request("GET", f"{root}/ref/{name}", token, None)
        if (status == 200 and result.get("ref") == f"refs/{name}"
                and result.get("object", {}).get("type") == "commit"
                and result.get("object", {}).get("sha") == event.commit):
            return False
    raise RuntimeError("GitHub notification claim unavailable")
