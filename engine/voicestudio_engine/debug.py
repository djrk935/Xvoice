"""Test-only methods, registered when VS_ENGINE_DEBUG=1."""
import os
import time
from concurrent.futures import ThreadPoolExecutor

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
    with ThreadPoolExecutor(1) as pool:  # a pool's thread, as a model download's: the interpreter waits for it at exit
        pool.submit(time.sleep, params.get("seconds", 1)).result()
    return {}


@register("debug.exit")
def _exit(params, emit):
    os._exit(3)


@register("debug.env")
def _env(params, emit):
    return os.environ.get(params["name"])
