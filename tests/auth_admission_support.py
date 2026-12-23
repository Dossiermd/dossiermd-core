"""Explicit deterministic auth policy, never an arbitrary Redis.eval fallback."""

import json


class MemoryAuthPolicy:
    def __init__(self):
        self.now = 0
        self.failures = {}
        self.reservations = {}
        self.pending = {}
        self.ceremonies = {}
        self.counters = {}
        self.passkeys = {}
        self.global_calls = 0

    def advance(self, seconds):
        self.now += seconds * 1000

    async def admit_global(self):
        self.global_calls += 1

    def evaluate(self, script, keys, args):
        from app.services import ratelimit as r

        self.failures = {k: v for k, v in self.failures.items() if v["expires"] > self.now}
        self.counters = {k: v for k, v in self.counters.items() if v[1] > self.now}
        self.reservations = {k: v for k, v in self.reservations.items() if v["expires"] > self.now}
        self.ceremonies = {k: v for k, v in self.ceremonies.items() if v["expires"] > self.now}
        for key in self.pending:
            self.pending[key] = {k: v for k, v in self.pending[key].items() if v > self.now}
        from app.services.auth_links import _LINK_LOOKUP, _LINK_STATE

        if script in (_LINK_LOOKUP, _LINK_STATE):
            from tests.auth_links_support import evaluate_links

            return evaluate_links(self, script, keys, args)
        from app.services.passkeys import _PASSKEY_STATE

        if script == r._CONNECTION_ADMIT:
            policies = json.loads(args[0])
            wait = max(
                (
                    max(1, self.counters[k][1] - self.now)
                    for k, (cap, _) in zip(keys, policies, strict=True)
                    if self.counters.get(k, (0, 0))[0] >= cap
                ),
                default=0,
            )
            if wait:
                return [0, wait]
            for key, (_, window) in zip(keys, policies, strict=True):
                count, expiry = self.counters.get(key, (0, self.now + window))
                self.counters[key] = (count + 1, expiry)
            return [1, 0]
        if script == _PASSKEY_STATE:
            a = json.loads(args[0])
            self.passkeys = {k: v for k, v in self.passkeys.items() if v["expires"] > self.now}
            if a["mode"] == "begin":
                group = [v for v in self.passkeys.values() if v["network"] == keys[1]]
                if len(group) >= a["cap"] or len(self.passkeys) >= 120:
                    ready = self.now + 1
                    if len(group) >= a["cap"]:
                        ready = max(ready, min(v["expires"] for v in group))
                    if len(self.passkeys) >= 120:
                        ready = max(ready, min(v["expires"] for v in self.passkeys.values()))
                    return [0, ready - self.now, ""]
                self.passkeys[keys[0]] = {
                    "challenge": a["challenge"],
                    "network": keys[1],
                    "expires": self.now + 300000,
                }
                return [1, 0, ""]
            state = self.passkeys.get(keys[0])
            if state is None:
                return [0, 0, ""]
            if a["mode"] == "claim":
                if state.get("owner_until", 0) > self.now:
                    return [0, state["owner_until"] - self.now, ""]
                state.update(owner=a["id"], owner_until=self.now + 30000)
                return [1, 0, state["challenge"]]
            if state.get("owner") != a["id"] or state.get("owner_until", 0) <= self.now:
                return [0, 0, ""]
            if a["mode"] == "consume":
                del self.passkeys[keys[0]]
            else:
                state.pop("owner", None)
                state.pop("owner_until", None)
            return [1, 0, ""]
        if script == r._AUTH_NETWORK:
            count, expiry = self.counters.get(keys[0], (0, self.now + args[1]))
            if count >= args[0]:
                return [0, max(1, expiry - self.now)]
            self.counters[keys[0]] = count + 1, expiry
            return [1, 0]
        if script == r._AUTH_FACTOR_ALERT:
            state = self.ceremonies.get(keys[0].removeprefix("auth:v1:ceremony:"))
            if state and state.get("alert_id") == args[0]:
                del state["alert_id"]
                return [1, 0]
            return [0, 0]
        a = json.loads(args[0])
        if script == r._AUTH_RESERVE:
            account, ceremony = a["account"], a["ceremony"]
            pending_account = ("owner:" if ":owner_pending:" in keys[1] else "") + account
            expiry = self.now + 30000
            if a["continuation"]:
                old = self.reservations.get(a["id"])
                if not old or old["purpose"] != a["purpose"] or old["account"]:
                    return [0, 5000]
                expiry = old["expires"]
            authority_expiry = (a["authority_expires_at"] - 1700000000) * 1000
            if a["authority_expires_at"]:
                expiry = min(expiry, authority_expiry)
                if expiry <= self.now:
                    return [0, 5000]
            state = self.failures.get(account, {"count": 0, "ready": 0})
            pending = self.pending.get(pending_account, {})
            if account:
                if a["waits"] and state["ready"] > self.now:
                    return [0, state["ready"] - self.now]
                cap = 1 if a["failures"] and state["count"] >= 5 else 5
                if len(pending) >= cap:
                    return [0, max(1, min(pending.values()) - self.now)]
            ceremony_state = self.ceremonies.get(ceremony)
            ceremony_pending = self.pending.get("ceremony:" + ceremony, {})
            if ceremony_state and (
                ceremony_state["used"] or ceremony_state["misses"] + len(ceremony_pending) >= 5
            ):
                return [0, max(1, ceremony_state["expires"] - self.now)]
            for key, (cap, window) in zip(keys[3:5], a["caps"], strict=True):
                count, expires = self.counters.get(key, (0, self.now + window))
                if cap and count >= cap:
                    return [0, max(1, expires - self.now)]
            for key, (cap, window) in zip(keys[3:5], a["caps"], strict=True):
                if cap:
                    count, expires = self.counters.get(key, (0, self.now + window))
                    self.counters[key] = count + 1, expires
            self.reservations[a["id"]] = {**a, "expires": expiry}
            if account:
                self.pending.setdefault(pending_account, {})[a["id"]] = expiry
                if a["waits"] and state["count"] >= 5:
                    state["ready"] = self.now + r.auth_delay_seconds(state["count"]) * 1000
            if ceremony:
                ceremony_expiry = self.now + a["ceremony_ttl"] * 1000
                if a["authority_expires_at"]:
                    ceremony_expiry = min(ceremony_expiry, authority_expiry)
                self.ceremonies.setdefault(
                    ceremony,
                    {"misses": 0, "used": False, "expires": ceremony_expiry},
                )
                self.pending.setdefault("ceremony:" + ceremony, {})[a["id"]] = expiry
            return [1, 0]
        if script == r._AUTH_FINISH:
            old = self.reservations.get(a["id"])
            account, ceremony = a["account"], a["ceremony"]
            pending_account = ("owner:" if ":owner_pending:" in keys[1] else "") + account
            if (
                not old
                or old["account"] != account
                or old["purpose"] != a["purpose"]
                or old["ceremony"] != ceremony
            ):
                return [0, 0]
            if account and a["id"] not in self.pending.get(pending_account, {}):
                return [0, 0]
            if ceremony:
                state = self.ceremonies.get(ceremony)
                if (
                    not state
                    or state["used"]
                    or a["id"] not in self.pending.get("ceremony:" + ceremony, {})
                ):
                    return [0, 0]
                if a["outcome"] == "complete":
                    state["used"] = True
                if a["outcome"] == "failed":
                    state["misses"] += 1
                    if state["misses"] == 5:
                        state["alert_id"] = a["id"]
                self.pending["ceremony:" + ceremony].pop(a["id"])
            del self.reservations[a["id"]]
            self.pending.get(pending_account, {}).pop(a["id"], None)
            count = 0
            if account and a["outcome"] == "failed" and a["failures"]:
                state = self.failures.setdefault(
                    account, {"count": 0, "ready": 0, "expires": self.now + 900000}
                )
                state["count"] += 1
                count = state["count"]
                state["ready"] = max(state["ready"], self.now + r.auth_delay_seconds(count) * 1000)
            if a["outcome"] == "refunded" and self.failures.get(account, {}).get("count"):
                self.failures[account]["count"] -= 1
            if account and a["outcome"] == "complete":
                self.pending.pop(account, None)
                self.pending.pop(pending_account, None)
                self.pending.pop("owner:" + account, None)
                self.failures.pop(account, None)
            return [1, count]
        raise AssertionError("Unimplemented auth script in explicit test policy")
