"""Test-only methods, registered when VS_ENGINE_DEBUG=1."""
import os
import time

from .rpc import register


@register("debug.raise")
def _raise(params, emit):
    raise RuntimeError("boom")


@register("debug.progress")
def _progress(params, emit):
    for f in (0.25, 0.5, 1.0):
        emit(f, f"step {f}")
    return {}


@register("debug.sleep")
def _sleep(params, emit):
    time.sleep(params.get("seconds", 1))
    return {}


@register("debug.exit")
def _exit(params, emit):
    os._exit(3)


@register("debug.env")
def _env(params, emit):
    return os.environ.get(params["name"])
