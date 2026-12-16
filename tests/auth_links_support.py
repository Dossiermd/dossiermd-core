"""Explicit in-memory counterpart for owner-link state, never a runtime fallback."""

import copy
import json


def evaluate_links(policy, script, keys, args):
    from app.services.auth_links import _LINK_LOOKUP

    now = 1700000000 + policy.now // 1000
    if not hasattr(policy, "links"):
        policy.links = {}
    if not hasattr(policy, "link_aliases"):
        policy.link_aliases = {}
    if script == _LINK_LOOKUP:
        alias = policy.link_aliases.get(keys[0])
        return json.dumps(alias[0]) if alias and alias[1] > now else ""
    a = json.loads(args[0])
    s = copy.deepcopy(
        policy.links.get(keys[0], {"records": {}, "grants": {}, "factors": {}, "last": {}})
    )
    for id, r in list(s["records"].items()):
        if r["resend_expires_at"] <= now:
            del s["records"][id]
    for group in ("grants", "factors"):
        s[group] = {k: v for k, v in s[group].items() if v["expires_at"] > now}
    if a["action"] == "invalidate":
        for id, r in list(s["records"].items()):
            if r["credential_epoch"] == a["credential_epoch"]:
                for key in r.get("aliases", []):
                    policy.link_aliases.pop(key, None)
                del s["records"][id]
        for group in ("grants", "factors"):
            s[group] = {
                k: v for k, v in s[group].items() if v["credential_epoch"] != a["credential_epoch"]
            }
        policy.links[keys[0]] = s
        return "{}"
    if a["action"] == "store":
        r = a["record"]
        live = sum(
            v["purpose"] == r["purpose"] and not v.get("used") and v["auth_expires_at"] > now
            for v in s["records"].values()
        )
        if live >= 3 or s["last"].get(r["purpose"], 0) > now - 60:
            return ""
        r["aliases"] = keys[1:]
        r.update(
            issued_at=now,
            auth_expires_at=min(now + 1800, r["auth_expires_at"]),
            resend_expires_at=now + 604800,
        )
        s["records"][r["id"]] = r
        s["last"][r["purpose"]] = now
        policy.links[keys[0]] = s
        for key in keys[1:]:
            policy.link_aliases[key] = (
                {"id": r["id"], "account_key": r["account_key"]},
                r["resend_expires_at"],
            )
        return json.dumps(r)
    if a["action"] in ("peek", "consume"):
        r = s["records"].get(a["id"])
        if not r or (
            a.get("live")
            and (
                r.get("used")
                or r["auth_expires_at"] <= now
                or r["purpose"] != a.get("purpose", "signin")
            )
        ):
            return ""
        if a["action"] == "consume":
            for sibling in s["records"].values():
                if sibling["purpose"] == r["purpose"]:
                    sibling["used"] = True
            if "grant" in a:
                s["grants"][a["grant_hash"]] = {
                    **a["grant"],
                    "authority_id": r["id"],
                    "expires_at": now + 300,
                }
            policy.links[keys[0]] = s
        return json.dumps(r)
    # Counterpart: app/services/auth_links.py _LINK_STATE enrollment.
    if a["action"] == "enrollment":
        r = s["records"].get(a["id"])
        if not r or r["purpose"] != "signin" or a["expires_at"] <= now:
            return ""
        return json.dumps(r)
    if a["action"] in ("claim", "peek_grant"):
        g = s["grants"].get(a["grant_hash"])
        if not g or any(
            k in a and g[k] != a[k]
            for k in ("nonce_hash", "user_id", "stage", "credential_epoch", "session_key")
        ):
            return ""
        if a["action"] == "peek_grant":
            return json.dumps(g)
        del s["grants"][a["grant_hash"]]
        policy.links[keys[0]] = s
        return json.dumps(g)
    if a["action"] == "advance":
        g = a["owner"]
        lease = policy.reservations.get(g["id"])
        pending = policy.pending.get("owner:" + a["account_key"], {})
        if (
            not lease
            or lease["expires"] <= policy.now
            or lease["account"] != a["account_key"]
            or g["id"] not in pending
        ):
            return ""
        g["expires_at"] = min(g["expires_at"], a["expires_at"])
        if g["expires_at"] <= now:
            return ""
        g["factor_jti_hash"] = a["jti_hash"]
        s["factors"][a["jti_hash"]] = g
        policy.reservations.pop(g["id"])
        pending.pop(g["id"])
        policy.links[keys[0]] = s
        return json.dumps(g)
    if a["action"] == "factor":
        g = s["factors"].get(a["jti_hash"])
        if not g or any(g[k] != a[k] for k in ("user_id", "credential_epoch")):
            return ""
        return json.dumps(g)
    raise AssertionError(a["action"])
