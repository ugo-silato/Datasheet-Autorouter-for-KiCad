DATASHEET AUTOROUTER FOR KICAD - KiCad plugin (beta)
====================================================
https://github.com/ugo-silato/kicad-datasheet-autorouter
Independent project, not affiliated with or endorsed by the KiCad project.

INSTALL
  1. In the KiCad PCB editor: Tools > External Plugins > Open Plugin Directory.
  2. Copy the whole folder "datasheet_autorouter" there.
  3. Tools > External Plugins > Refresh Plugins (or restart KiCad).
  The button appears on the top toolbar and under Tools > External Plugins.

FIRST RUN
  The Setup tab looks for a Python that can run the routing engine:
  KiCad's own Python, or one installed on the computer. The engine needs
  numpy, scipy and Numba. If something is missing, "Install the missing
  packages" downloads them into the plugin folder (_deps), after asking.

USE
  Save the board (Ctrl+S), press the plugin button, then:
    Setup          language (English / Italiano), Python of the engine
    Constraints    optional: datasheet (PDF) or constraints file per component
    Layers         what every copper layer is for (any / signal / power / ground),
                   read from KiCad; can be saved back to KiCad
    Critical nets  nets to make as short as possible (Suggest = amplifier inputs)
    Diff. pairs    differential pairs (USB, Ethernet...) as two coupled tracks
    Route          Start. The preview shows the tracks as they are made.
                   Stop ends the run cleanly and keeps what was routed.
                   "Apply tracks to the board" adds them to the open board.
    Report         what the engine printed; button for the full HTML report
    Help           everything in detail, keep-out areas included
  Every choice is saved at once (per board), and so are the language and
  the size and position of the window. Nothing is saved to the board file.

WHAT IT NEVER DOES
  It never changes the board file: the engine works on a copy in the folder
  "autorouter_work" next to the board. It never touches tracks already on
  the board.

IF SOMETHING GOES WRONG
  load_error.txt   the plugin did not load (button missing)
  last_error.txt   the plugin stopped with an error
  install_log.txt  output of the package installation
  autorouter_work/run_log.txt   output of the last routing run

FILES
  __init__.py, plugin.py   KiCad side (button, adding the tracks)
  dialog.py                the window
  i18n.py                  languages (texts and help)
  runner.py                engine process, events, preview data
  engine/                  the standalone scripts; they still work from a
                           terminal:  python engine/autoroute.py board.kicad_pcb
