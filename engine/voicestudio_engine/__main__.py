import os
import sys

os.environ["HF_HUB_OFFLINE"] = "1"  # before any model library is imported
if not os.environ.get("VS_MODELS_DIR"):
    print("VS_MODELS_DIR is required", file=sys.stderr)
    sys.exit(2)

# importing registers their methods; this engine never resumes dubs (the server does, at start)
from . import __version__, analyze, changer, clone, design, dub, models, narrate, rpc, stt, tts  # noqa: E402,F401


@rpc.register("ping")
def ping(params, emit):
    return {"version": __version__}


if os.environ.get("VS_ENGINE_DEBUG") == "1":
    from . import debug  # noqa: F401

rpc.serve()
