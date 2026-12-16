import importlib.util
import logging
import os
from types import ModuleType

from spog.store import CONFIG_DIR

PLUGIN_DIR = os.environ.get("SPOG_PLUGIN_DIR") or os.path.join(CONFIG_DIR, "providers")

log = logging.getLogger("spog")


def load() -> list[ModuleType]:
    if not os.path.isdir(PLUGIN_DIR):
        return []
    modules = []
    for filename in sorted(os.listdir(PLUGIN_DIR)):
        if not filename.endswith(".py") or filename.startswith("_"):
            continue
        path = os.path.join(PLUGIN_DIR, filename)
        spec = importlib.util.spec_from_file_location(
            f"spog_plugin_{filename[:-3]}", path
        )
        module = importlib.util.module_from_spec(spec)
        try:
            spec.loader.exec_module(module)
        except Exception:  # noqa: BLE001 - a broken plugin must not stop the server
            log.exception("cannot load plugin %s", path)
            continue
        modules.append(module)
        log.info("loaded plugin %s from %s", module.NAME, path)
    return modules


def describe(module: ModuleType) -> dict:
    return {
        "label": getattr(module, "LABEL", module.NAME),
        "hue": getattr(module, "HUE", None),
        "icon": getattr(module, "ICON", ""),
        "filters": getattr(module, "FILTERS", {}),
    }
