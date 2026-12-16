"""Execute the production Lua against a deterministic in-process Redis command fake.

Uses the host Lua library when present; real Redis integration stays a separate gate.
"""

import ctypes
import ctypes.util
import json

import pytest

from app.services import email_budgets as budgets

_REDIS = """
values = {}
expires = {}
redis = {call = function(command, key, ...)
    local args = {...}
    if command == 'TIME' then return {tostring(now), '0'} end
    if command == 'HGET' then return values[key] and values[key][args[1]] end
    if command == 'HSET' then
        values[key] = values[key] or {}
        for i = 1, #args, 2 do values[key][args[i]] = tostring(args[i+1]) end
        return 1
    end
    if command == 'GET' then return values[key] end
    if command == 'EXISTS' then return values[key] and 1 or 0 end
    if command == 'TTL' then return expires[key] and expires[key] - now or -1 end
    if command == 'EXPIRE' then expires[key] = now + args[1]; return 1 end
    if command == 'EXPIREAT' then expires[key] = args[1]; return 1 end
    if command == 'INCR' then values[key] = (values[key] or 0) + 1; return values[key] end
    if command == 'SET' then values[key] = args[1]; expires[key] = now + args[3]; return 'OK' end
    error('unsupported Redis command: ' .. command)
end}
function encode(value)
    if type(value) == 'table' then
        local parts = {}
        for key, item in pairs(value) do
            parts[#parts+1] = string.format('%q', key) .. ':' .. encode(item)
        end
        return '{' .. table.concat(parts, ',') .. '}'
    end
    if type(value) == 'string' then return string.format('%q', value) end
    return tostring(value)
end
"""


class LuaRedisFake:
    def __init__(self):
        library = ctypes.util.find_library("lua5.4")
        if library is None:
            pytest.skip("host Lua library absent; real Lua gate requires DM_TEST_REDIS_URL")
        self.lua = ctypes.CDLL(library)
        self.lua.luaL_newstate.restype = ctypes.c_void_p
        self.lua.luaL_openlibs.argtypes = [ctypes.c_void_p]
        self.lua.luaL_loadstring.argtypes = [ctypes.c_void_p, ctypes.c_char_p]
        self.lua.lua_pcallk.argtypes = [
            ctypes.c_void_p,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_longlong,
            ctypes.c_void_p,
        ]
        self.lua.lua_tolstring.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p]
        self.lua.lua_tolstring.restype = ctypes.c_char_p
        self.lua.lua_settop.argtypes = [ctypes.c_void_p, ctypes.c_int]
        self.lua.lua_close.argtypes = [ctypes.c_void_p]
        self.state = self.lua.luaL_newstate()
        self.lua.luaL_openlibs(self.state)
        self.run(_REDIS)

    def close(self):
        self.lua.lua_close(self.state)

    def run(self, code):
        assert self.lua.luaL_loadstring(self.state, code.encode()) == 0
        result = self.lua.lua_pcallk(self.state, 0, 1, 0, 0, None)
        raw = self.lua.lua_tolstring(self.state, -1, None)
        assert result == 0, raw
        self.lua.lua_settop(self.state, 0)
        return json.loads(raw) if raw else None

    def evaluate(self, keys, args):
        keys_lua = "{" + ",".join(json.dumps(k) for k in keys) + "}"
        args_lua = "{" + ",".join(json.dumps(str(a)) for a in args) + "}"
        result = self.run(
            f"now = {int(budgets.time.time())}; KEYS = {keys_lua}; ARGV = {args_lua}\n"
            "for key, expiry in pairs(expires) do\n"
            "    if expiry <= now then values[key] = nil; expires[key] = nil end\n"
            "end\n"
            "local result = (function()\n" + budgets._EVENT + "\nend)()\n"
            "return encode({state=result[1], wait=result[2]})"
        )
        return result["state"], result["wait"]

    @property
    def values(self):
        snapshot = self.run("return encode({values=values, expires=expires})")
        return {key: (value, snapshot["expires"][key]) for key, value in snapshot["values"].items()}
