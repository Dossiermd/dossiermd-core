"""Close route registration after startup, including mounts and deferred includes, then build it."""

from typing import Any, cast

_FROZEN_TYPES: dict[type[Any], type[Any]] = {}


def _routes(router: Any) -> tuple[Any, ...]:
    return cast(tuple[Any, ...], router._frozen_routes)


def _reject_routes(router: Any, routes: Any) -> None:
    raise AttributeError("Route registration is frozen")


def _frozen_type(router_type: type[Any]) -> type[Any]:
    if router_type not in _FROZEN_TYPES:
        _FROZEN_TYPES[router_type] = type(
            f"Frozen{router_type.__name__}",
            (router_type,),
            {"routes": property(_routes, _reject_routes)},
        )
    return _FROZEN_TYPES[router_type]


def freeze_routes(application: Any, seen: set[int] | None = None) -> None:
    seen = set() if seen is None else seen
    router = getattr(application, "router", application)
    if id(router) in seen or not hasattr(router, "routes"):
        return
    seen.add(id(router))
    for route in router.routes:
        included = getattr(route, "original_router", None)
        mounted = getattr(route, "app", None)
        if included is not None:
            freeze_routes(included, seen)
        elif mounted is not None:
            freeze_routes(mounted, seen)
    if not hasattr(router, "_frozen_routes"):
        router._frozen_routes = tuple(router.routes)
        router.__class__ = _frozen_type(type(router))


def build_routes(application: Any) -> None:
    """Build every included route now, before the server reports ready.

    FastAPI builds an included router's parameters and validators at the first request that
    looks for a route in it. Over this app's routes that is seconds of CPU, during which the
    worker answers nobody: the first visitor after a start waited for it. A path that matches
    no route makes each router look through all of its own. A mounted app is built the same way.
    """
    scope = {"type": "http", "method": "GET", "path": "/-", "root_path": "", "headers": []}
    for route in application.router.routes:
        route.matches(dict(scope))
        if hasattr(getattr(route, "app", None), "router"):
            build_routes(route.app)
