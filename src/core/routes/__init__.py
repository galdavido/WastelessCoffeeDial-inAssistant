"""The HTTP API, one router per part of the app.

* meta     -- the app shell, health, version, identity
* recipe   -- scan a bag, get a recipe, log the shot you pulled
* coffees  -- the library of coffees and each one's shot history
* gear     -- equipment, setups and settings
* account  -- signing in with an e-mailed code (accounts mode only)
* reports  -- reporting a problem (accounts mode only)
"""

from __future__ import annotations

from fastapi import FastAPI

from . import account, coffees, gear, meta, recipe, reports


def register_routes(app: FastAPI) -> None:
    for module in (meta, recipe, coffees, gear, account, reports):
        app.include_router(module.router)
