"""Find endpoint functions of a FastAPI app, for tests that call them directly."""


def all_routes(app):
    """Every route, those of included routers too. New FastAPI versions keep them nested."""
    found = []
    for route in app.routes:
        nested = getattr(route, "original_router", None)
        found += all_routes(nested) if nested is not None else [route] if hasattr(route, "endpoint") else []
    return found
