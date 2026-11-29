"""Device plugin registry.

Add a new plugin by importing its module here and appending the class to
PLUGINS. ``template.py`` is deliberately NOT imported — it is a copy-paste
starter, not a live detector.
"""

from . import sim7600x  # noqa: F401  (import for side effect of registration)

PLUGINS = [
    sim7600x.SIM7600XPlugin,
]


def discover_all(cfg):
    """Run every registered plugin; return {name: {capabilities, info}}.

    A plugin that raises is skipped — one broken detector must never take
    the collector down.
    """
    hat_cfg = cfg.get('hat_config') or {}
    found = {}
    for plugin_cls in PLUGINS:
        try:
            plugin = plugin_cls(hat_cfg)
            if not plugin.detect():
                continue
            found[plugin.name] = {
                'capabilities': list(plugin.capabilities()),
                'info': dict(plugin.read()),
            }
        except Exception:
            continue
    return found
