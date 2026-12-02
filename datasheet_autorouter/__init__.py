"""
Datasheet Autorouter for KiCad - KiCad action plugin.

Copy this whole folder into KiCad's plugin folder
(PCB editor: Tools > External Plugins > Open Plugin Directory), then
Tools > External Plugins > Refresh Plugins.
"""
import os
import traceback

try:
    from .plugin import AutorouterPlugin
    AutorouterPlugin().register()
except Exception:
    # KiCad would hide the error: keep it in a file next to the plugin
    try:
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "load_error.txt"),
                  "w", encoding="utf-8") as f:
            f.write(traceback.format_exc())
    except Exception:
        pass
