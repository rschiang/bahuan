"""Nothing in the package may shadow a name the eval kernel defines (`tool`, `read`, …)."""

import importlib
import pkgutil
from pathlib import Path

import steamer

ROOT = Path(__file__).resolve().parent.parent

KERNEL = {
    "tool", "read", "write", "output", "wait", "env", "log", "phase", "sh", "agent", "judge",
    "completion", "archive", "commit", "browser", "budget", "workpool", "dsm",
}


def test_no_module_or_public_name_shadows_the_kernel():
    assert Path(steamer.__file__).resolve().parent == ROOT / "steamer"
    names = [f"steamer.{m.name}" for m in pkgutil.iter_modules(steamer.__path__)]
    for name in [*names, "flags.waveflag"]:
        mod = importlib.import_module(name)
        assert name.rsplit(".", 1)[-1] not in KERNEL, name
        own = {
            k for k, v in vars(mod).items()
            if not k.startswith("_") and getattr(v, "__module__", None) == name
        }
        assert not own & KERNEL, f"{name} defines {sorted(own & KERNEL)}"
