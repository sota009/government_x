"""Post-deploy health, with the release script's own probe.

`probe_protected` asks the site root once and expects the redirect to the
team's Access login. It is a plain HTTPS request to the deployed site, not a
Cloudflare API call, and it only runs when the operator starts the agent with
--probe-health on a machine that has the release variables in its environment.
An environment that is not configured is skipped, not reported.
"""
from __future__ import annotations

from .lessons import release_module


def probe(env, fetch=None):
    """[{"env", "ok", "reason"}] for dev and production. `reason` is a fixed word."""
    release = release_module()
    out = []
    if release is None:
        return out
    for name in (release.DEV, release.PRODUCTION):
        try:
            target = release.load_target(env, name)
            team = env.get("CF_ACCESS_TEAM_DOMAIN", "")
            if not target.project or not release.TEAM_DOMAIN.match(team):
                continue
        except release.GuardError:
            continue
        kwargs = {"fetch": fetch} if fetch else {}
        try:
            release.probe_protected(target.url, team, **kwargs)
            out.append({"env": name, "ok": True, "reason": "protected"})
        except release.GuardError as error:
            out.append({"env": name, "ok": False,
                        "reason": "public" if "NOT behind" in str(error) else "unreachable"})
    return out
