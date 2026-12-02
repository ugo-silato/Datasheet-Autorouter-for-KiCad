"""
i18n.py - languages of the plugin window.

The texts are written in English in the code and passed through tr().
For another language tr() looks the English text up in that language's
table; a text missing from the table stays in English, so a forgotten
translation never breaks the window.

To add a language: add its name to LANGUAGES and a table to TABLES
(same keys as ITALIAN). The engine's own output (log, HTML report) stays
in English.
"""

LANGUAGES = {"en": "English", "it": "Italiano"}     # code -> name shown in the window
_current = "en"


def set_language(code):
    """Choose the language used by tr() from now on (unknown code -> English)."""
    global _current
    _current = code if code in LANGUAGES else "en"


def language():
    """Code of the language in use."""
    return _current


def tr(text, **values):
    """The text in the current language; {name} fields are filled from values."""
    out = TABLES.get(_current, {}).get(text, text)
    return out.format(**values) if values else out


# ---------------------------------------------------------------------------
# Italian
# ---------------------------------------------------------------------------
ITALIAN = {
    # window, bottom buttons, tabs
    "Datasheet Autorouter": "Datasheet Autorouter",
    "Datasheet Autorouter for KiCad": "Datasheet Autorouter for KiCad",
    "Independent project, not affiliated with or endorsed by the KiCad project.": "Progetto indipendente, non affiliato né approvato dal progetto KiCad.",
    "< Previous": "< Indietro",
    "Next >": "Avanti >",
    "Close": "Chiudi",
    "Setup": "Impostazioni",
    "Constraints": "Vincoli",
    "Layers": "Layer",
    "Critical nets": "Net critiche",
    "Route": "Routing",
    "Report": "Report",
    "Help": "Aiuto",

    # Setup
    "Language": "Lingua",
    "The new language is used from the next time the window opens. Reopen it now?":
        "La nuova lingua viene usata dalla prossima apertura della finestra. Riaprirla adesso?",
    "Board:  {path}": "Scheda:  {path}",
    "The router reads the board AS LAST SAVED on disk: save it (Ctrl+S) before starting.\n"
    "It works on a copy in the folder '{work}' next to the board. Your board is changed only\n"
    "when you press 'Apply tracks to the board', and tracks already on the board are never touched.":
        "Il router legge la scheda COME È SALVATA su disco: salvala (Ctrl+S) prima di partire.\n"
        "Lavora su una copia nella cartella '{work}' accanto alla scheda. La tua scheda cambia solo\n"
        "quando premi 'Applica le tracce alla scheda', e le tracce già presenti non vengono mai toccate.",
    "Routing engine": "Motore di routing",
    "Check again": "Controlla di nuovo",
    "Install the missing packages": "Installa i pacchetti mancanti",
    "Choose another Python...": "Scegli un altro Python...",
    "READY - compiled search (Numba)": "PRONTO - ricerca compilata (Numba)",
    "USABLE BUT SLOW - Numba is missing (about 20 times slower). Press 'Install the missing packages'.":
        "UTILIZZABILE MA LENTO - manca Numba (circa 20 volte più lento). Premi 'Installa i pacchetti mancanti'.",
    "NOT READY - numpy / scipy are missing. Press 'Install the missing packages'.":
        "NON PRONTO - mancano numpy / scipy. Premi 'Installa i pacchetti mancanti'.",
    "NOT READY - no Python found. Press 'Check again' or 'Choose another Python...'.":
        "NON PRONTO - nessun Python trovato. Premi 'Controlla di nuovo' o 'Scegli un altro Python...'.",
    "Python interpreters found:": "Interpreti Python trovati:",
    "Choose the Python interpreter": "Scegli l'interprete Python",
    "That Python could not be used (it does not start, or numpy / scipy are missing and nothing was "
    "installed yet). Another one was chosen instead, if available.":
        "Quel Python non si può usare (non parte, oppure mancano numpy / scipy e non è ancora stato "
        "installato niente). Ne è stato scelto un altro, se disponibile.",
    "The routing engine needs three Python packages: numpy, scipy and Numba.\n\n"
    "They will be downloaded from the internet (about 150 MB) and installed ONLY in this folder:\n{target}\n\n"
    "using this Python:\n{python}\n\n"
    "Nothing else on the computer is changed, and no administrator rights are needed. "
    "Deleting that folder removes them.\n\nInstall now?":
        "Il motore di routing ha bisogno di tre pacchetti Python: numpy, scipy e Numba.\n\n"
        "Verranno scaricati da internet (circa 150 MB) e installati SOLO in questa cartella:\n{target}\n\n"
        "usando questo Python:\n{python}\n\n"
        "Nient'altro sul computer viene cambiato e non servono diritti di amministratore. "
        "Cancellando quella cartella vengono rimossi.\n\nInstallare adesso?",
    "Could not start the installation:\n{err}": "Impossibile avviare l'installazione:\n{err}",
    "Installing... (this takes a few minutes)": "Installazione in corso... (richiede qualche minuto)",
    "Installation finished.": "Installazione completata.",
    "INSTALLATION FAILED - the text below says why.": "INSTALLAZIONE FALLITA - il testo qui sotto spiega perché.",

    "Final check with KiCad's DRC": "Controllo finale con il DRC di KiCad",
    "kicad-cli (KiCad's DRC for the final check): {path}": "kicad-cli (DRC di KiCad per il controllo finale): {path}",
    "NOT FOUND - the final check with KiCad's DRC is skipped": "NON TROVATO - il controllo finale con il DRC di KiCad viene saltato",
    "Choose kicad-cli...": "Scegli kicad-cli...",
    "Python on this computer": "Python di questo computer",
    "KiCad's Python": "Python di KiCad",
    "KiCad DRC: {v}": "DRC di KiCad: {v}",
    "KiCad DRC": "DRC di KiCad",
    "At the end KiCad itself fills the zones and runs its DRC on the routed copy,\nwith the project rules; problems already in your board are not counted.":
        "Alla fine KiCad stesso riempie le zone e fa il suo DRC sulla copia tracciata,\ncon le regole del progetto; i problemi già presenti nella tua scheda non contano.",

    # Constraints
    "Layout constraints come from the components' datasheets: decoupling capacitors close to the right pins,\n"
    "nets without vias, keep-out areas, track widths... They are OPTIONAL: a component without them is routed\n"
    "with the general rules (net classes, clearance, board edge).\n\n"
    "For each component the last column says where its constraints come from:\n"
    "  library    a ready-made file shipped with the plugin, found from the component value\n"
    "  datasheet  a PDF you chose, read with Claude when the routing starts\n"
    "  file       a constraints file (JSON) you chose, e.g. one extracted with Claude in a chat\n"
    "  none       general rules only\n"
    "Select a row and use the buttons. What you choose always wins over the library.":
        "I vincoli di layout vengono dai datasheet dei componenti: condensatori di disaccoppiamento vicini ai pin\n"
        "giusti, net senza via, zone da lasciare libere, larghezze delle tracce... Sono FACOLTATIVI: un componente\n"
        "senza vincoli viene tracciato con le regole generali (net class, clearance, bordo della scheda).\n\n"
        "Per ogni componente l'ultima colonna dice da dove arrivano i suoi vincoli:\n"
        "  libreria   un file pronto fornito col plugin, trovato dal valore del componente\n"
        "  datasheet  un PDF scelto da te, letto con Claude quando parte il routing\n"
        "  file       un file di vincoli (JSON) scelto da te, per esempio estratto con Claude in una chat\n"
        "  nessuno    solo regole generali\n"
        "Seleziona una riga e usa i pulsanti. Quello che scegli tu vince sempre sulla libreria.",
    "Ref": "Rif.",
    "Value": "Valore",
    "Pads": "Pad",
    "Datasheet (PDF)...": "Datasheet (PDF)...",
    "Constraints file (JSON)...": "File di vincoli (JSON)...",
    "Remove": "Rimuovi",
    "Use the built-in library (matched to the component value)":
        "Usa la libreria interna (abbinata al valore del componente)",
    "Read datasheets (PDF) with:": "Leggi i datasheet (PDF) con:",
    "Claude Code (installed on this computer)": "Claude Code (installato su questo computer)",
    "Anthropic API key (ANTHROPIC_API_KEY)": "Chiave API Anthropic (ANTHROPIC_API_KEY)",
    "library: {name}": "libreria: {name}",
    "file: {name}": "file: {name}",
    "datasheet: {name}": "datasheet: {name}",
    "(none - general rules)": "(nessuno - regole generali)",
    "Select a component in the list first.": "Prima seleziona un componente nell'elenco.",
    "File for {ref}": "File per {ref}",

    # Layers
    "What every copper layer is for:\n"
    "  signal   signals go here\n"
    "  power    supply nets go here, as tracks\n"
    "  ground   a ground plane: no tracks at all (the router adds a GND zone if the layer has none)\n"
    "  any      no preference\n"
    "Signal and power are preferences, not walls: a net may still use another layer when there is no other way.":
        "A cosa serve ogni layer di rame:\n"
        "  signal   qui vanno i segnali\n"
        "  power    qui vanno le alimentazioni, a tracce\n"
        "  ground   piano di massa: nessuna traccia (il router aggiunge una zona GND se il layer non ne ha)\n"
        "  any      nessuna preferenza\n"
        "Signal e power sono preferenze, non muri: una net può usare un altro layer quando non c'è altra strada.",
    "Layer": "Layer",
    "Type in KiCad": "Tipo in KiCad",
    "Use": "Uso",
    "Values read from the layer types of the KiCad board.":
        "Valori letti dai tipi di layer della scheda KiCad.",
    "Your choices from last time (the KiCad layer types have not changed since).":
        "Le tue scelte dell'ultima volta (i tipi di layer in KiCad non sono cambiati da allora).",
    "The KiCad layer types have changed since last time: values read again from KiCad.":
        "I tipi di layer in KiCad sono cambiati dall'ultima volta: valori riletti da KiCad.",
    "The KiCad layer types are all 'signal' (KiCad's default): ground planes guessed from the GND zones "
    "and from the inner layers.":
        "I tipi di layer in KiCad sono tutti 'signal' (il valore di partenza di KiCad): piani di massa dedotti "
        "dalle zone GND e dai layer interni.",
    "Read again from KiCad": "Rileggi da KiCad",
    "Save the layer types in KiCad": "Salva i tipi di layer in KiCad",
    "Saved in KiCad as:  signal -> signal,  power -> mixed,  ground -> power (KiCad's name for a plane layer).\n"
    "'any' has no KiCad type: it is saved as 'signal' and read back as 'signal'.":
        "Salvato in KiCad come:  signal -> signal,  power -> mixed,  ground -> power (il nome che KiCad dà a un "
        "layer piano).\n'any' non ha un tipo in KiCad: viene salvato come 'signal' e riletto come 'signal'.",
    "Set these layer types on the open board?\n\n{lines}\n\nThen save the board (Ctrl+S) to keep them.":
        "Impostare questi tipi di layer sulla scheda aperta?\n\n{lines}\n\nPoi salva la scheda (Ctrl+S) per "
        "conservarli.",
    "Layer types set on the open board. Save it (Ctrl+S) to keep them.":
        "Tipi di layer impostati sulla scheda aperta. Salvala (Ctrl+S) per conservarli.",
    "The layer types could not be set:\n{err}": "Impossibile impostare i tipi di layer:\n{err}",
    "Only available when the window is opened from KiCad.":
        "Disponibile solo quando la finestra è aperta da KiCad.",

    "Supply as a copper zone": "Alimentazione come zona di rame",
    "(tracks)": "(tracce)",
    "Zones for the main rails": "Zone per le alimentazioni principali",
    "A supply net can be a copper ZONE on a power layer instead of tracks: each capacitor and part gets a short\n"
    "track and a via down to the zone, an IC supply pin is joined to its decoupling capacitor (the via goes at the\n"
    "capacitor). The other nets avoid that layer; if they still cut the zone in pieces, the pieces are joined\n"
    "with tracks. One zone per layer. In KiCad press B to fill the zones.":
        "Un'alimentazione può essere una ZONA di rame su un layer power invece che tracce: ogni condensatore e\n"
        "componente riceve una breve traccia e una via verso la zona, un pin di alimentazione di un integrato viene\n"
        "collegato al suo condensatore di disaccoppiamento (la via va al condensatore). Le altre net evitano quel\n"
        "layer; se la tagliano comunque in pezzi, i pezzi vengono uniti con tracce. Una zona per layer. In KiCad\n"
        "premi B per riempire le zone.",
    "Supply currents (A)": "Correnti delle alimentazioni (A)",
    "The tracks of a supply net are made at least as wide as its current needs (IPC-2221, outer layer,\n"
    "35 um copper, 10 C rise). 0 = use the net class width.":
        "Le tracce di un'alimentazione vengono fatte larghe almeno quanto serve per la sua corrente (IPC-2221,\n"
        "layer esterno, rame 35 um, 10 C di aumento). 0 = larghezza della net class.",
    "needs {w} mm": "servono {w} mm",
    "No supply net found.": "Nessuna alimentazione trovata.",

    # Critical nets
    "Critical nets are made AS SHORT AS POSSIBLE: they are routed first, on the empty board, they are never\n"
    "moved to make room for other nets, and they may change layer freely when that makes them shorter\n"
    "(a short track with a via is better than a long detour). Use them for amplifier inputs, feedback,\n"
    "clocks, RF... Tick a net class (all its nets) or single nets.":
        "Le net critiche vengono fatte IL PIÙ CORTE POSSIBILE: sono tracciate per prime, sulla scheda vuota, non\n"
        "vengono mai spostate per fare posto ad altre net e possono cambiare layer liberamente quando così si\n"
        "accorciano (una traccia corta con una via è meglio di un lungo giro). Usale per ingressi di amplificatori,\n"
        "retroazioni, clock, RF... Spunta una net class (tutte le sue net) o singole net.",
    "Net class: {name}  ({n} nets)": "Net class: {name}  ({n} net)",
    "Suggest (amplifier inputs)": "Suggerisci (ingressi degli amplificatori)",
    "Clear all": "Togli tutte",
    "Suggested: nets on pins named +, -, IN+, IN-, +IN, -IN, INP, INN of components with 5 pads or more.":
        "Suggerite: net sui pin chiamati +, -, IN+, IN-, +IN, -IN, INP, INN dei componenti con 5 pad o più.",
    "No amplifier input found (no pin named +, -, IN+, IN-...).":
        "Nessun ingresso di amplificatore trovato (nessun pin chiamato +, -, IN+, IN-...).",
    "{n} critical nets": "{n} net critiche",
    "Too many critical nets make them fight each other: keep them few.":
        "Troppe net critiche si ostacolano a vicenda: tienile poche.",

    # Differential pairs
    "Differential pairs": "Coppie differenziali",
    "A differential pair (USB D+/D-, Ethernet, LVDS...) is routed as two tracks side by side at constant\n"
    "distance, on one layer, from one component to the next; only the short legs to the pads are separate.\n"
    "Width and gap come from the net class of the pair (KiCad: Board Setup > Net Classes, 'DP Width' and\n"
    "'DP Gap'): set them there for the impedance you need (e.g. 90 ohm for USB).\n"
    "Pairs are found by name, like KiCad does: two nets that differ only in the last character, + / - or P / N.":
        "Una coppia differenziale (USB D+/D-, Ethernet, LVDS...) viene tracciata come due tracce affiancate a\n"
        "distanza costante, su un layer, da un componente al successivo; solo i brevi tratti verso i pad sono separati.\n"
        "Larghezza e distanza vengono dalla net class della coppia (KiCad: Board Setup > Net Classes, 'DP Width' e\n"
        "'DP Gap'): impostale lì per l'impedenza che ti serve (per esempio 90 ohm per USB).\n"
        "Le coppie vengono trovate dal nome, come fa KiCad: due net che differiscono solo nell'ultimo carattere, + / - o P / N.",
    "WARNING: do not couple nets that carry a high voltage between them (e.g. the two inputs of a 500 V probe):\n"
    "two tracks at a fraction of a millimetre need the right insulation distance, not the pair gap.":
        "ATTENZIONE: non accoppiare net che hanno un'alta tensione tra loro (per esempio i due ingressi di una sonda\n"
        "da 500 V): due tracce a frazioni di millimetro hanno bisogno della distanza di isolamento giusta, non della\n"
        "distanza della coppia.",
    "Tick all the pairs found": "Spunta tutte le coppie trovate",
    "Add a pair:": "Aggiungi una coppia:",
    "Add": "Aggiungi",
    "Remove the selected pair": "Rimuovi la coppia selezionata",
    "No pair found by name: add them by hand below.": "Nessuna coppia trovata dal nome: aggiungile a mano qui sotto.",
    "Choose two different nets.": "Scegli due net diverse.",
    "{n} pairs ticked": "{n} coppie spuntate",

    # Route
    "Priority": "Priorità",
    "Signals first": "Prima i segnali",
    "Power first": "Prima le alimentazioni",
    "Retries on incomplete nets": "Tentativi sulle net incomplete",
    "After the first round over all the nets, the nets still\nincomplete are tried again, each time moving other\n"
    "nets more boldly. This is the total number of rounds.\nMore = fewer open nets, but longer.":
        "Dopo il primo giro su tutte le net, quelle ancora\nincomplete vengono ritentate, ogni volta spostando\n"
        "le altre net con più decisione. È il numero totale\ndi giri. Di più = meno net aperte, ma più tempo.",
    "Start": "Avvia",
    "Stop": "Ferma",
    "Force stop": "Forza l'arresto",
    "Apply tracks to the board": "Applica le tracce alla scheda",
    "Not started.": "Non avviato.",
    "Show layers": "Mostra layer",
    "Bright = new tracks\nDim = tracks already on the board\nYellow = net being routed\n\n"
    "Wheel = zoom, drag = move,\ndouble click = whole board":
        "Brillante = tracce nuove\nScuro = tracce già presenti\nGiallo = net in lavorazione\n\n"
        "Rotella = zoom, trascina = sposta,\ndoppio clic = tutta la scheda",
    "The preview appears here when the routing starts.": "L'anteprima compare qui quando parte il routing.",
    "The routing engine is not ready: see the Setup tab.":
        "Il motore di routing non è pronto: vedi la scheda Impostazioni.",
    "Numba is not installed: the search runs in pure Python, about 20 times slower "
    "(minutes instead of seconds on a small board).\n\nStart anyway?":
        "Numba non è installato: la ricerca gira in Python puro, circa 20 volte più lenta "
        "(minuti invece di secondi su una scheda piccola).\n\nAvviare comunque?",
    "The board has never been saved: save it first.": "La scheda non è mai stata salvata: salvala prima.",
    "Could not start the router:\n{err}": "Impossibile avviare il router:\n{err}",
    "Step {n}/5: {name}": "Passo {n}/5: {name}",
    "Constraints_step": "Vincoli",
    "Placement check": "Controllo piazzamento",
    "Rules": "Regole",
    "Routing": "Routing",
    "Phase: {name}": "Fase: {name}",
    "Ground: vias for isolated pieces of the pour": "Massa: vie per i pezzi isolati della colata",
    "Cleanup: straight exits from narrow pads": "Pulizia: uscite dritte dai pad stretti",
    "Cleanup: signals apart (3W rule)": "Pulizia: segnali distanziati (regola 3W)",
    "Keep signals apart (3W rule) from": "Distanzia i segnali (regola 3W) da",
    "Two signals running side by side closer than 3 track widths (centre to centre) disturb each other (crosstalk). At the end the router moves them apart where they run together for at least this many mm; the ones it cannot separate are listed in the report. Coupled pairs are not touched: they must run together.": "Due segnali affiancati a meno di 3 larghezze di traccia (da centro a centro) si disturbano a vicenda (diafonia). Alla fine il router li allontana dove corrono insieme per almeno questi mm; quelli che non riesce a separare sono elencati nel report. Le coppie differenziali non vengono toccate: devono correre insieme.",
    "Shortest side-by-side length (mm) worth separating. 5 mm suits most boards; lower it for very fast edges.": "Lunghezza minima di affiancamento (mm) da separare. 5 mm va bene per la maggior parte delle schede; abbassala per fronti molto veloci.",
    "Final optimization (routes every net again)": "Ottimizzazione finale (ritraccia ogni net)",
    "Time limit (s)": "Tempo massimo (s)",
    "Warning: it can take a long time (minutes).": "Attenzione: può richiedere molto tempo (minuti).",
    "When the board is complete, every net is taken away and routed again with the whole board known; the new route is kept only if it is shorter, has fewer vias or fewer bends. Critical nets, pairs and your tracks are not touched. It can take a long time and often gains little: you decide.": "A scheda completa, ogni net viene tolta e ritracciata conoscendo tutta la scheda; il nuovo percorso si tiene solo se è più corto, con meno vie o meno curve. Net critiche, coppie e tracce tue non vengono toccate. Può richiedere molto tempo e spesso guadagna poco: decidi tu.",
    "The optimization stops after this many seconds and keeps what it improved so far.": "L'ottimizzazione si ferma dopo questi secondi e tiene quello che ha migliorato fino a quel momento.",
    "Retries on open nets": "Nuovi tentativi sulle net aperte",
    "Ground: pads to the planes": "Massa: pad collegati ai piani",
    "Ground: stitching and fence vias": "Massa: vie di cucitura e recinto",
    "Pairs: length matching": "Coppie: pareggio delle lunghezze",
    "Optimization: routing nets again": "Ottimizzazione: net ritracciate",
    "Cleanup: straightening the tracks": "Pulizia: raddrizzo le tracce",
    "Cleanup: tidying the vias": "Pulizia: sistemo le vie",
    "Cleanup: removing useless bends": "Pulizia: tolgo curve inutili e scalette",
    "Cleanup: tracks to the middle of their corridor": "Pulizia: tracce al centro dei corridoi",
    "Verification": "Verifica",
    "Starting...": "Avvio...",
    "Time elapsed: {t}": "Tempo trascorso: {t}",
    "Nets complete: {done} of {total}": "Net complete: {done} di {total}",
    "Round: {n}": "Giro: {n}",
    "Now: {net}": "In corso: {net}",
    "Track segments: {n}": "Segmenti di traccia: {n}",
    "Vias: {n}": "Via: {n}",
    "Segments removed and redone: {n}": "Segmenti tolti e rifatti: {n}",
    "Stopping...": "Arresto in corso...",
    "STOPPED by you. ": "FERMATO da te. ",
    "All {total} nets connected, no errors found.": "Tutte le {total} net collegate, nessun errore trovato.",
    "{done} of {total} nets connected - see the Report tab.": "{done} di {total} net collegate - vedi la scheda Report.",
    "Verification: {v}": "Verifica: {v}",
    "Total time: {s} s": "Tempo totale: {s} s",
    "Stopped before any result was written.": "Fermato prima che venisse scritto un risultato.",
    "The engine ended with an error. The text below says why.":
        "Il motore si è fermato con un errore. Il testo qui sotto spiega perché.",
    "Add {t} track segments and {v} vias to the open board?\n\n"
    "Tracks already on the board are not touched. Nothing is saved to disk: "
    "you can take it away with 'Undo the last Apply' or close without saving.":
        "Aggiungere {t} segmenti di traccia e {v} via alla scheda aperta?\n\n"
        "Le tracce già presenti non vengono toccate. Niente viene salvato su disco: "
        "puoi toglierlo con 'Annulla l'ultima applicazione' o chiudere senza salvare.",
    "\n\nNOTE: the routing is NOT complete or the verification found problems (see the Report tab). "
    "The tracks are added as they are.":
        "\n\nNOTA: il routing NON è completo oppure la verifica ha trovato problemi (vedi la scheda Report). "
        "Le tracce vengono aggiunte così come sono.",
    "Work is still in progress. Stop it and close?": "C'è un lavoro in corso. Fermarlo e chiudere?",

    # Report
    "Open the full report in the browser": "Apri il report completo nel browser",
    "Open the work folder": "Apri la cartella di lavoro",
    "The text of the engine below is in English.": "Il testo del motore qui sotto è in inglese.",

    # plugin.py
    "Open a board and save it first: the router reads the saved file.":
        "Apri una scheda e salvala prima: il router legge il file salvato.",
    "The plugin stopped with an error. Your board was not saved or changed on disk.\n\n":
        "Il plugin si è fermato con un errore. La tua scheda non è stata salvata né cambiata su disco.\n\n",
    "Added to the board: {t} track segments, {v} vias": "Aggiunti alla scheda: {t} segmenti di traccia, {v} via",
    ", {z} zones": ", {z} zone",
    ".\n\nPress B to refill the zones, then run the DRC. Nothing has been saved yet.":
        ".\n\nPremi B per riempire le zone, poi lancia il DRC. Non è ancora stato salvato niente.",
    "\n\nNOT added:\n": "\n\nNON aggiunti:\n",
}


# ---- texts added with the update of 11 Nov 2026 (steps, tooltips, warnings, order) ----
ITALIAN.update({
    'Language of this window. The window reopens in the new language.':
        'Lingua di questa finestra. La finestra si riapre nella nuova lingua.',
    "Looks again for a Python that can run the routing engine (KiCad's own or one installed on the computer).":
        'Cerca di nuovo un Python che possa far girare il motore di routing (quello di KiCad o uno installato sul computer).',
    'Downloads numpy, scipy and Numba into the plugin folder (asks first). Nothing else on the computer changes.':
        "Scarica numpy, scipy e Numba nella cartella del plugin (chiede prima). Nient'altro sul computer cambia.",
    'Point at a python.exe of your choice.':
        'Indica tu un python.exe.',
    "kicad-cli is in KiCad's 'bin' folder, e.g. C:\\Program Files\\KiCad\\10.0\\bin\\kicad-cli.exe":
        "kicad-cli è nella cartella 'bin' di KiCad, per esempio C:\\Program Files\\KiCad\\10.0\\bin\\kicad-cli.exe",
    'Shows again the purposes that follow from the layer types set in KiCad (Board Setup > Board Stackup).':
        'Mostra di nuovo gli usi che derivano dai tipi di layer impostati in KiCad (Board Setup > Board Stackup).',
    'Writes these purposes as layer types in the open board (then save the board with Ctrl+S).':
        'Scrive questi usi come tipi di layer nella scheda aperta (poi salva la scheda con Ctrl+S).',
    "Each 'power' layer gets as zone the supply with most pads that is not used yet.":
        "Ogni layer 'power' riceve come zona l'alimentazione con più pad non ancora usata.",
    'Tick a net (or a whole net class) to make it critical.':
        "Spunta una net (o un'intera net class) per renderla critica.",
    "The first net is routed first and gets the straightest path; when two critical nets are in each other's way, the lower one gives way.":
        'La prima net viene tracciata per prima e ha la strada più diritta; quando due net critiche si ostacolano, cede quella più in basso.',
    'Ticks the nets on pins named +, -, IN+, IN-, +IN, -IN, INP, INN of components with 5 pads or more.':
        'Spunta le net sui pin chiamati +, -, IN+, IN-, +IN, -IN, INP, INN dei componenti con 5 pad o più.',
    'Which nets get the direct paths first: signals (supplies go around them) or supplies. Critical nets and pairs always come first.':
        'Quali net hanno per prime le strade dirette: i segnali (le alimentazioni girano attorno) o le alimentazioni. Net critiche e coppie vengono sempre per prime.',
    'How many rounds over the nets still incomplete. More = fewer open nets, but longer.':
        'Quanti giri sulle net ancora incomplete. Di più = meno net aperte, ma più tempo.',
    "Copies the saved board into 'autorouter_work' and routes the copy. Your board is not touched.":
        "Copia la scheda salvata in 'autorouter_work' e traccia la copia. La tua scheda non viene toccata.",
    'First press: stops cleanly and keeps what is routed. Second press: stops at once.':
        'Prima pressione: ferma in modo pulito e tiene quello che è tracciato. Seconda pressione: ferma subito.',
    "Adds the new tracks, vias and zones to the open board (asks first). Undo with 'Undo the last Apply'; nothing is saved.":
        "Aggiunge le nuove tracce, via e zone alla scheda aperta (chiede prima). Si annulla con 'Annulla l'ultima applicazione'; non viene salvato niente.",
    'How to':
        'Come fare',
    'signal: signals.  power: supplies (tracks or a zone).  ground: ground plane, no tracks.  crossings: ground plane that a track may cross when there is no other way.  any: no preference.':
        "signal: segnali.  power: alimentazioni (tracce o zona).  ground: piano di massa, nessuna traccia.  crossings: piano di massa che una traccia può attraversare quando non c'è altra strada.  any: nessuna preferenza.",
    "Only on a 'power' layer: the chosen supply becomes a copper zone covering the board on this layer. Its pads get a short track and a via down to it.":
        "Solo su un layer 'power': l'alimentazione scelta diventa una zona di rame che copre la scheda su questo layer. I suoi pad ricevono una traccia corta e una via verso la zona.",
    'Current of this supply in ampere: its tracks are made at least as wide as it needs (IPC-2221). 0 = width of the net class.':
        'Corrente di questa alimentazione in ampere: le sue tracce vengono fatte larghe almeno quanto serve (IPC-2221). 0 = larghezza della net class.',
    "1. Save the board in KiCad (Ctrl+S): the router reads the saved file.\n2. Check that the routing engine says READY. If not, press 'Install the missing packages'.\n3. Check that kicad-cli is found (for the final check). Then go on with 'Next >'.":
        "1. Salva la scheda in KiCad (Ctrl+S): il router legge il file salvato.\n2. Controlla che il motore di routing dica PRONTO. Altrimenti premi 'Installa i pacchetti mancanti'.\n3. Controlla che kicad-cli sia trovato (per il controllo finale). Poi prosegui con 'Avanti >'.",
    "1. Look at the last column: components found in the library already have their constraints.\n2. For another component: select its row, then 'Datasheet (PDF)...' or 'Constraints file (JSON)...'.\n3. Nothing to do? Go on: the components without constraints follow the general rules.":
        "1. Guarda l'ultima colonna: i componenti trovati nella libreria hanno già i loro vincoli.\n2. Per un altro componente: seleziona la sua riga, poi 'Datasheet (PDF)...' o 'File di vincoli (JSON)...'.\n3. Niente da fare? Prosegui: i componenti senza vincoli seguono le regole generali.",
    "1. In the 'Use' column say what each copper layer is for (they start from the layer types set in KiCad).\n2. Optional: on a 'power' layer choose a supply that becomes a copper ZONE instead of tracks.\n3. Optional: write the currents of the supplies that stay as tracks.\n4. Read the warnings in red, if any, before starting.":
        "1. Nella colonna 'Uso' indica a cosa serve ogni layer di rame (si parte dai tipi di layer impostati in KiCad).\n2. Facoltativo: su un layer 'power' scegli un'alimentazione che diventa una ZONA di rame invece che tracce.\n3. Facoltativo: scrivi le correnti delle alimentazioni che restano a tracce.\n4. Leggi gli avvisi in rosso, se ci sono, prima di partire.",
    "1. Tick on the left the net classes or the single nets that must be as short as possible (or press 'Suggest').\n2. On the right, put them in order: the first one is routed first and gets the straightest path.\n   The nets the datasheets want short are added there by themselves (marked 'datasheet'):\n   move them like the others, or 'Remove' the ones you do not want.\n3. Go on to the next tab.":
        "1. Spunta a sinistra le net class o le singole net che devono essere il più corte possibile (o premi 'Suggerisci').\n2. A destra mettile in ordine: la prima viene tracciata per prima e ha la strada più diritta.\n   Le net che i datasheet vogliono corte vengono aggiunte lì da sole (segnate 'datasheet'):\n   spostale come le altre, o togli con 'Rimuovi' quelle che non vuoi.\n3. Prosegui con la scheda successiva.",
    'To the top':
        'In cima',
    'Up':
        'Su',
    'Down':
        'Giù',
    'To the bottom':
        'In fondo',
    "1. Set width and gap of the pairs in KiCad: Board Setup > Net Classes, 'DP Width' and 'DP Gap'.\n2. Tick the pairs to route coupled ('Tick all the pairs found', or one by one; add missing ones below).\n3. Never tick two nets with a high voltage between them.":
        "1. Imposta larghezza e distanza delle coppie in KiCad: Board Setup > Net Classes, 'DP Width' e 'DP Gap'.\n2. Spunta le coppie da tracciare affiancate ('Spunta tutte le coppie trovate', o una per una; aggiungi sotto quelle mancanti).\n3. Non spuntare mai due net con un'alta tensione tra loro.",
    "1. Start.\n2. Watch; Stop if you\n    do not like it.\n3. Read the result,\n    then 'Apply'.":
        "1. Avvia.\n2. Guarda; Ferma se non\n    ti piace.\n3. Leggi il risultato,\n    poi 'Applica'.",
    'What every copper layer is for:\n  signal     signals go here\n  power      supply nets go here, as tracks (or as a zone, see the last column)\n  ground     a ground plane: no tracks at all (the router adds a GND zone if the layer has none)\n  crossings  a ground plane that a track may cross, only when there is no other way, as short as possible\n  any        no preference\nF.Cu and B.Cu always carry components: the short tracks to the pads of that side are always allowed there.\nSignal and power are preferences, not walls: a net may still use another layer when there is no other way.':
        "A cosa serve ogni layer di rame:\n  signal     qui vanno i segnali\n  power      qui vanno le alimentazioni, a tracce (o come zona, vedi l'ultima colonna)\n  ground     piano di massa: nessuna traccia (il router aggiunge una zona GND se il layer non ne ha)\n  crossings  piano di massa che una traccia può attraversare solo quando non c'è altra strada, il più corta possibile\n  any        nessuna preferenza\nF.Cu e B.Cu hanno sempre dei componenti: le tracce corte verso i pad di quel lato sono sempre permesse.\nSignal e power sono preferenze, non muri: una net può usare un altro layer quando non c'è altra strada.",
    "Saved in KiCad as:  signal -> signal,  power -> mixed,  ground -> power (KiCad's name for a plane layer).\n'any' has no KiCad type: it is saved as 'signal' and read back as 'signal'; 'crossings' is saved as 'power'\nand read back as 'ground'.":
        "Salvato in KiCad come:  signal -> signal,  power -> mixed,  ground -> power (il nome che KiCad dà a un layer piano).\n'any' non ha un tipo in KiCad: viene salvato come 'signal' e riletto come 'signal'; 'crossings' viene salvato come 'power'\ne riletto come 'ground'.",
    '{layer} already has your zone of {other}: the zone {net} gets a higher priority and covers it (in KiCad your zone fills only what is left). Remove or shrink your zone if you want the layer all for {net}.':
        '{layer} ha già una tua zona di {other}: la zona {net} riceve una priorità più alta e la copre (in KiCad la tua zona riempie solo quello che resta). Togli o restringi la tua zona se vuoi il layer tutto per {net}.',
    'Nets and net classes':
        'Net e net class',
    'Order of priority (first = most important)':
        'Ordine di priorità (la prima è la più importante)',
    "{layer} has your GND zone but is set to '{use}': tracks routed there cut the ground plane. Use 'ground', or 'crossings' to allow only short crossings.":
        "{layer} ha la tua zona GND ma è impostato su '{use}': le tracce che ci passano tagliano il piano di massa. Usa 'ground', oppure 'crossings' per permettere solo brevi attraversamenti.",
    '{layer} becomes a supply zone: its {n} GND pads are joined to the inner ground plane with a short track and a via each.':
        '{layer} diventa una zona di alimentazione: i suoi {n} pad GND vengono collegati al piano di massa interno con una traccia corta e una via ciascuno.',
    'The datasheet of the selected component, read with Claude when the routing starts.':
        'Il datasheet del componente selezionato, letto con Claude quando parte il routing.',
    'A constraints file already made (e.g. extracted with Claude in a chat).':
        'Un file di vincoli già pronto (per esempio estratto con Claude in una chat).',
    'The selected component goes back to the library, or to the general rules.':
        'Il componente selezionato torna alla libreria, o alle regole generali.',
})


ITALIAN.update({
    "Bright = new tracks": "Brillante = tracce nuove",
    "Dim = tracks already on the board": "Scuro = tracce già presenti",
    "Yellow = net being routed": "Giallo = net in lavorazione",
    "Wheel = zoom, drag = move, double click = whole board": "Rotella = zoom, trascina = sposta, doppio clic = tutta la scheda",
})


ITALIAN.update({
    "Open the report in the browser\nif there are problems": "Apri il report nel browser\nse ci sono problemi",
    "When the routing ends with open nets, errors of the check or of KiCad's DRC, the full HTML report opens by itself.":
        "Quando il routing finisce con net aperte, errori della verifica o del DRC di KiCad, il report HTML completo si apre da solo.",
})


ITALIAN.update({
    "   The nets the datasheets want short are added there by themselves (marked 'datasheet'):\n"
    "   move them like the others, or 'Remove' the ones you do not want.\n":
        "   Le net che i datasheet vogliono corte vengono aggiunte lì da sole (segnate 'datasheet'):\n"
        "   spostale come le altre, o togli con 'Rimuovi' quelle che non vuoi.\n",
    "Remove": "Rimuovi",
    "Take the selected net out of the critical ones. A datasheet net stays out until you press 'Read the datasheets again'.":
        "Toglie la net selezionata dalle critiche. Una net del datasheet resta fuori finché non premi 'Rileggi i datasheet'.",
    "Read the datasheets again": "Rileggi i datasheet",
    "Looks again in the constraints for the nets the datasheets want short and puts back the ones you removed.":
        "Cerca di nuovo nei vincoli le net che i datasheet vogliono corte e rimette quelle che avevi tolto.",
    "datasheet {id}": "datasheet {id}",
    "datasheet": "datasheet",
})


ITALIAN.update({
    "Undo the last Apply": "Annulla l'ultima applicazione",
    "Takes away the tracks, vias and zones the last Apply put on the board. KiCad's Ctrl+Z does not see them, because the window works beside the editor.":
        "Toglie le tracce, le vie e le zone messe sulla scheda dall'ultima applicazione. Il Ctrl+Z di KiCad non le vede, perché la finestra lavora accanto all'editor.",
    "Take away the tracks, vias and zones added by the last Apply?": "Togliere le tracce, le vie e le zone aggiunte dall'ultima applicazione?",
    "{n} items taken away from the board.": "{n} elementi tolti dalla scheda.",
    "Could not add the tracks:\n{err}": "Non è stato possibile aggiungere le tracce:\n{err}",
    "\n\nWARNING: the board has changed since the routing started:\n": "\n\nATTENZIONE: la scheda è cambiata da quando è partito il routing:\n",
    "\nThe new tracks may not fit any more: better route again.": "\nLe nuove tracce potrebbero non andare più bene: meglio rifare il Route.",
    "The board open in KiCad has changes that are not saved:\n{list}\n\nThe router reads the saved file, so it would not see them. Save the board (Ctrl+S in the editor) and press Route again.\n\nRoute the saved version anyway?":
        "La scheda aperta in KiCad ha modifiche non salvate:\n{list}\n\nIl router legge il file salvato, quindi non le vedrebbe. Salva la scheda (Ctrl+S nell'editor) e premi di nuovo Route.\n\nFare comunque il Route della versione salvata?",
    "{ref} added": "{ref} aggiunto",
    "{ref} removed": "{ref} tolto",
    "{ref} moved": "{ref} spostato",
    "{ref} rotated or flipped": "{ref} ruotato o girato di lato",
    "nets changed (schematic updated?)": "net cambiate (schema aggiornato?)",
    "tracks or vias added or deleted by hand": "tracce o vie aggiunte o cancellate a mano",
    "The window is open for another board: close it first.": "La finestra è aperta per un'altra scheda: chiudila prima.",
    ".\n\nPress B to refill the zones, then run the DRC. Nothing has been saved yet.\nTo take it all away again: 'Undo the last Apply' (KiCad's Ctrl+Z does not see it).":
        ".\n\nPremi B per riempire le zone, poi lancia il DRC. Non è ancora stato salvato nulla.\nPer togliere tutto di nuovo: 'Annulla l'ultima applicazione' (il Ctrl+Z di KiCad non lo vede).",
    ".\n\nZones refilled. Run the DRC. Nothing has been saved yet.\nTo take it all away again: 'Undo the last Apply' (KiCad's Ctrl+Z does not see it).":
        ".\n\nZone riempite. Lancia il DRC. Non è ancora stato salvato nulla.\nPer togliere tutto di nuovo: 'Annulla l'ultima applicazione' (il Ctrl+Z di KiCad non lo vede).",
})


ITALIAN.update({
    "Stitching vias between the ground planes": "Vie di cucitura tra i piani di massa",
    "Vias on a square grid all over the board that tie the ground planes together (inner planes and outer pours). Never at the pads: pads inside the ground pour of their layer need nothing.":
        "Vie su una maglia quadrata su tutta la scheda che collegano tra loro i piani di massa (piani interni e coperture esterne). Mai sui pad: i pad dentro la copertura di massa del loro layer non hanno bisogno di nulla.",
    "Grid spacing (mm)": "Passo della maglia (mm)",
    "Distance between the stitching vias. Proposed: 10 mm (enough up to a few hundred MHz); 5 mm for fast signals. Smaller = more vias.":
        "Distanza tra le vie di cucitura. Proposto: 10 mm (basta fino a qualche centinaio di MHz); 5 mm per segnali veloci. Più piccolo = più vie.",
    "from max frequency (MHz)": "dalla frequenza massima (MHz)",
    "Propose": "Proponi",
    "The highest frequency on the board, harmonics included (a 100 MHz clock: about 500 MHz). The grid spacing becomes a twentieth of the wavelength in the board (lambda/20), between 2 and 30 mm.":
        "La frequenza più alta della scheda, armoniche comprese (un clock a 100 MHz: circa 500 MHz). Il passo della maglia diventa un ventesimo della lunghezza d'onda nella scheda (lambda/20), tra 2 e 30 mm.",
    "Via fence along the board edge": "Recinto di vie sul bordo della scheda",
    "Ground vias in a row all along the edge of the board (and around the cut-outs): they keep the fields inside the board. Never at the pads or inside parts, only where two ground planes overlap.":
        "Vie di massa in fila lungo tutto il bordo della scheda (e attorno ai cut-out): tengono i campi dentro la scheda. Mai sui pad o dentro i componenti, solo dove due piani di massa si sovrappongono.",
    "One via every (mm)": "Una via ogni (mm)",
    "Distance between the vias of the fence; usually half the stitching spacing. The row is 1 mm inside the edge.":
        "Distanza tra le vie del recinto; di solito la metà del passo della cucitura. La fila sta 1 mm dentro il bordo.",
    "Ground via beside each signal via": "Via di massa accanto a ogni via di segnale",
    "When a signal changes layer, its return current must change ground plane too: a ground via within 1.5 mm gives it a short way (less noise, cleaner fast signals).":
        "Quando un segnale cambia layer, anche la sua corrente di ritorno deve cambiare piano di massa: una via di massa entro 1,5 mm le dà una strada corta (meno disturbi, segnali veloci più puliti).",
    "Thermal vias in the exposed pads": "Vie termiche nei pad esposti",
    "Ground vias along the pairs, one every (mm)": "Vie di massa lungo le coppie, una ogni (mm)",
    "Ground vias on both sides of the coupled tracks: a close return path and a screen from the nearby signals. Only where two ground planes overlap, never at pads or inside parts; on a crowded board they go where there is room.":
        "Vie di massa ai due lati delle tracce accoppiate: un ritorno vicino e uno schermo dai segnali accanto. Solo dove due piani di massa si sovrappongono, mai sui pad o dentro i componenti; su una scheda affollata vanno dove c'è posto.",
    "A grid of vias inside the big pad under QFN/DFN/PowerPAD chips (when it belongs to a ground plane): heat and current go down to the plane. Check with your maker whether vias in pads must be filled.":
        "Una griglia di vie dentro il pad grande sotto i chip QFN/DFN/PowerPAD (quando appartiene a un piano di massa): calore e corrente scendono al piano. Chiedi al tuo fornitore se le vie nei pad vanno chiuse.",
})


ITALIAN.update({
    "Reading the datasheets...": "Lettura dei datasheet...",
    "Still reading the datasheets (Critical nets tab): try again in a moment.":
        "Sto ancora leggendo i datasheet (scheda Net critiche): riprova tra un momento.",
})


ITALIAN.update({
    "Price": "Prezzo",
    "How much the router pays to use this layer. 1 = normal. 2-3 = only when it saves a long detour. 0.5 = preferred. Applies on top of the use chosen beside it.":
        "Quanto paga il router per usare questo layer. 1 = normale. 2-3 = solo se evita un giro lungo. 0,5 = preferito. Si somma all'uso scelto accanto.",
    "Router areas on layer": "Aree per il router sul layer",
    "(none)": "(nessuno)",
    "Closed shapes (rectangles, polygons, circles) drawn on this layer guide the router. No text inside: no tracks and no vias there. Text 'nopour': no copper pour there (no ground plane, no supply zone, no stitching vias). Text 'net NAME': a corridor for that net, the other nets keep out.":
        "Le forme chiuse (rettangoli, poligoni, cerchi) disegnate su questo layer guidano il router. Senza testo dentro: niente tracce e niente vie. Testo 'nopour': niente copertura in rame (niente piano di massa, zona di alimentazione o vie di cucitura). Testo 'net NOME': corridoio per quella net, le altre ne restano fuori.",
    "From the KiCad selection": "Dalla selezione di KiCad",
    "Select tracks, pads or footprints in the editor, then press here: their nets are ticked and put at the top of the priority order.":
        "Seleziona tracce, pad o componenti nell'editor e poi premi qui: le loro net vengono spuntate e messe in cima all'ordine di priorità.",
    "Nothing usable is selected in the editor: select tracks, pads or footprints of the nets you want first.":
        "Nell'editor non è selezionato niente di utile: seleziona prima tracce, pad o componenti delle net che vuoi.",
})


ITALIAN.update({
    "Lengths": "Lunghezze",
    "1. In KiCad select a piece of each track to match (the window stays open beside the editor) and save the board (Ctrl+S).\n2. Press 'From the KiCad selection': the nets and their lengths appear below.\n3. Choose the target (the longest net, or a length) and the tolerance, then press 'Match the lengths'.\n4. Check the result in the table, then 'Apply'. 'Undo' takes it away again.":
        "1. In KiCad seleziona un pezzo di ogni traccia da pareggiare (la finestra resta aperta accanto all'editor) e salva la scheda (Ctrl+S).\n2. Premi 'Dalla selezione di KiCad': le net e le loro lunghezze compaiono sotto.\n3. Scegli l'obiettivo (la net più lunga, o una lunghezza) e la tolleranza, poi premi 'Pareggia le lunghezze'.\n4. Controlla il risultato nella tabella, poi 'Applica'. 'Annulla' lo toglie di nuovo.",
    "The shorter tracks get serpentines (45-degree corners, the clearances of the board) on their straight\nstretches, until they are as long as the target. Nothing else on the board is moved. The length is the\ncopper of the net from pad to pad; on a net that branches it is the total of its branches.":
        "Le tracce più corte ricevono delle serpentine (angoli a 45 gradi, isolamenti della scheda) sui tratti\ndiritti, finché sono lunghe quanto l'obiettivo. Nient'altro sulla scheda viene spostato. La lunghezza è il\nrame della net da pad a pad; su una net che si dirama è il totale dei suoi rami.",
    "Takes the nets of the tracks, pads or footprints selected in the editor.": "Prende le net delle tracce, dei pad o dei componenti selezionati nell'editor.",
    "Clear": "Svuota",
    "Target": "Obiettivo",
    "the longest net": "la net più lunga",
    "this length (mm):": "questa lunghezza (mm):",
    "Tolerance (mm)": "Tolleranza (mm)",
    "Net": "Net",
    "Before (mm)": "Prima (mm)",
    "After (mm)": "Dopo (mm)",
    "Result": "Risultato",
    "NOT reached": "NON raggiunta",
    "Match the lengths": "Pareggia le lunghezze",
    "Apply": "Applica",
    "Undo": "Annulla",
    "Working...": "Al lavoro...",
    "Choose at least two nets (or one net and a length).": "Scegli almeno due net (oppure una net e una lunghezza).",
    "The engine is not ready: see the Setup tab.": "Il motore non è pronto: vedi la scheda Impostazioni.",
    "Length tuning failed:\n{err}": "Il pareggio delle lunghezze non è riuscito:\n{err}",
    "Target {t} mm: {n} serpentine pieces to add.": "Obiettivo {t} mm: {n} pezzi di serpentina da aggiungere.",
    "Replace {r} straight pieces with serpentines ({a} pieces) on the open board?":
        "Sostituire {r} tratti diritti con serpentine ({a} pezzi) sulla scheda aperta?",
    "Serpentines added. Target {t} mm:": "Serpentine aggiunte. Obiettivo {t} mm:",
    "\n\nNothing has been saved yet. 'Undo' takes it away again.": "\n\nNon è ancora stato salvato nulla. 'Annulla' lo toglie di nuovo.",
})


ITALIAN.update({
    "{p} % - step {n}/5: {name}": "{p} % - passo {n}/5: {name}",
})


ITALIAN.update({
    "WARNING: {a} / {b} are the + and - inputs of {ref}, not a differential pair: coupling them adds capacitance between the inputs. Make them critical nets instead.":
        "ATTENZIONE: {a} / {b} sono gli ingressi + e - di {ref}, non una coppia differenziale: accoppiarli aggiunge capacità tra gli ingressi. Mettili invece tra le net critiche.",
})


ITALIAN.update({
    "About": "Informazioni",
    "Autorouter for KiCad that follows the layout rules of the datasheets": "Autorouter per KiCad che segue le regole di layout dei datasheet",
    "Version": "Versione",
    "Author": "Autore",
    "Licence": "Licenza",
    "GitHub page": "Pagina GitHub",
    "Licence text (GPL-3.0)": "Testo della licenza (GPL-3.0)",
    "Donate on Ko-fi": "Fai una donazione su Ko-fi",
    "Free and open source (GPL-3.0). If it saves you time, a donation helps to keep it growing.":
        "Gratuito e open source (GPL-3.0). Se ti fa risparmiare tempo, una donazione aiuta a farlo crescere.",
    "Open the log folder": "Apri la cartella dei log",
    "Opens the plugin folder: load_error.txt, last_error.txt, install_log.txt.": "Apre la cartella del plugin: load_error.txt, last_error.txt, install_log.txt.",
    "Open the work folder": "Apri la cartella di lavoro",
    "Opens autorouter_work next to the board: the routed copy, the report, run_log.txt.": "Apre autorouter_work accanto alla scheda: la copia tracciata, il report, run_log.txt.",
    "Reset all settings": "Ripristina tutte le impostazioni",
    "Forgets every choice: language, engine, window, and the choices made for this board. The board itself is not touched.":
        "Dimentica tutte le scelte: lingua, motore, finestra e le scelte fatte per questa scheda. La scheda non viene toccata.",
    "Forget every saved choice (language, engine, window and the choices made for this board)? The board is not touched.":
        "Dimenticare tutte le scelte salvate (lingua, motore, finestra e scelte di questa scheda)? La scheda non viene toccata.",
})


ITALIAN.update({
    "Differential impedance (ohm), 0 = from the net class": "Impedenza differenziale (ohm), 0 = dalla net class",
    "E.g. 90 for USB, 100 for Ethernet and LVDS. Width and gap are worked out from the stack-up of the board (Board Setup > Board Stackup: thicknesses and epsilon_r) with the usual formulas; the pairs then stay on the outer layers. Check the result with your PCB maker's impedance table.":
        "Per esempio 90 per l'USB, 100 per Ethernet e LVDS. Larghezza e distanza vengono calcolate dallo stackup della scheda (Board Setup > Board Stackup: spessori ed epsilon_r) con le formule usuali; le coppie restano poi sui layer esterni. Controlla il risultato con la tabella delle impedenze del tuo produttore.",
})


ITALIAN.update({
    "Nets to route": "Net da tracciare",
    "all": "tutte",
    "only the chosen ones": "solo quelle scelte",
    "All the nets, or only the ones chosen with 'Choose...': the others are left as they are (their pads stay obstacles). Useful to route the critical part first, check it, then the rest.":
        "Tutte le net, oppure solo quelle scelte con 'Scegli...': le altre restano come sono (i loro pad restano ostacoli). Utile per tracciare prima la parte critica, controllarla, e poi il resto.",
    "Choose...": "Scegli...",
    "Board in KiCad - nets: {t}  |  complete: {c}  |  to route: {r}  |  chosen: {s}": "Scheda in KiCad - net: {t}  |  complete: {c}  |  da tracciare: {r}  |  scelte: {s}",
    "These counts are about the board open in KiCad, as it is now.\nThe router's result counts here only after 'Apply tracks to the board'\n(before that, see 'Nets complete' in the Route tab).": "Questi numeri riguardano la scheda aperta in KiCad, così com'è adesso.\nIl risultato del router conta qui solo dopo 'Applica le tracce alla scheda'\n(prima, guarda 'Net complete' nella scheda Routing).",
    "Name contains": "Il nome contiene",
    "Part": "Componente",
    "(all)": "(tutti)",
    "Hide the nets already complete": "Nascondi le net già complete",
    "{n} shown, {c} chosen": "{n} mostrate, {c} scelte",
    "Tick the shown": "Spunta quelle mostrate",
    "Untick the shown": "Togli la spunta a quelle mostrate",
})

TABLES = {"it": ITALIAN}


# ---------------------------------------------------------------------------
# Help text (one per language)
# ---------------------------------------------------------------------------
HELP = {
    "en": """DATASHEET AUTOROUTER - HELP

BEFORE STARTING
  * Save the board (Ctrl+S): the router reads the file as it is on disk.
  * Keep the KiCad project file (.kicad_pro) next to the board: net classes, track widths,
    clearance, via size and the distance from the board edge are taken from it.
  * The board edge (Edge.Cuts) must be closed. Every line on Edge.Cuts is a wall:
    outer contour, slots and holes are all respected.

WHAT IS NEVER TOUCHED
  * Your board file: the router works on a copy in the folder 'autorouter_work' next to it.
  * Tracks and vias already on the board: they are kept exactly as they are, and the
    router continues from them.
  * The open board changes only when you press 'Apply tracks to the board' and confirm.
    Undo with 'Undo the last Apply' (the window stays open beside KiCad, so
    KiCad's Ctrl+Z does not see it); nothing is saved to disk by the plugin.

AREAS WITHOUT TRACKS (KEEP-OUTS)
  * Area forbidden to EVERYBODY: draw a Rule Area in KiCad (Place > Add Rule Area) with
    'Keep out tracks' and/or 'Keep out vias'. KiCad's DRC checks it too.
  * Area forbidden to the AUTOROUTER ONLY (your own tracks there stay valid): draw a
    Rule Area and give it a name starting with  noroute  (e.g. 'noroute_input'), or
    'no route' / 'no-route' / 'autorouter'. You can leave its keep-out boxes unticked:
    KiCad ignores it, the autorouter never routes inside it.

TABS
  Setup         language, the Python that runs the engine, installation of numpy/scipy/Numba.
  Constraints   datasheet constraints per component (library, PDF read with Claude, JSON file).
  Layers        what each copper layer is for: signal, power (supply tracks), ground (plane,
                no tracks), any. Read from the KiCad layer types; can be saved back to KiCad.
                A supply net can be a copper zone on a power layer; supply currents set the
                minimum track width (IPC-2221).
  Critical nets nets to make as short as possible (amplifier inputs, feedback, clocks...).
  Diff pairs    differential pairs routed as two coupled tracks (USB, Ethernet, LVDS...).
  Route         priority, retries, Start / Stop, live preview, Apply.
  Report        what the engine printed, and the full HTML report.

PRIORITY
  Signals first: signals take the direct paths, supply nets go around them afterwards.
  Power first:   the opposite. Critical nets always come before both, then the
                 tiny local links, then the differential pairs.

FINAL CHECK WITH KICAD
  At the end KiCad itself (kicad-cli) fills the zones and runs its DRC on the routed
  copy, with the rules of your project. Problems that were already in your board
  are set aside: only what the router added counts. kicad-cli comes with KiCad and
  is found automatically; if not, choose it in Setup.

STOP
  The first press stops the router cleanly: it finishes the step it is in and keeps
  everything routed so far (you can still apply it). A second press kills it at once.

LAYER TYPES IN KICAD
  KiCad has the types signal, power, mixed and jumper (Board Setup > Board Stackup >
  Board Editor Layers). In KiCad 'power' means a PLANE layer. So:
     signal -> signal     power (supply tracks) -> mixed     ground (plane) -> power
     any    -> saved as signal (KiCad has no 'any')

FILES IF SOMETHING GOES WRONG (in the plugin folder)
  load_error.txt    the plugin did not load (no button)
  last_error.txt    the plugin stopped with an error
  install_log.txt   output of the package installation
  autorouter_work/run_log.txt   output of the last routing run (next to the board)
""",
    "it": """DATASHEET AUTOROUTER - AIUTO

PRIMA DI PARTIRE
  * Salva la scheda (Ctrl+S): il router legge il file com'è su disco.
  * Tieni il file di progetto KiCad (.kicad_pro) accanto alla scheda: net class, larghezze
    delle tracce, clearance, dimensione delle via e distanza dal bordo vengono presi da lì.
  * Il bordo della scheda (Edge.Cuts) deve essere chiuso. Ogni linea su Edge.Cuts è un muro:
    contorno, fresature e fori vengono tutti rispettati.

COSA NON VIENE MAI TOCCATO
  * Il file della tua scheda: il router lavora su una copia nella cartella 'autorouter_work'
    accanto alla scheda.
  * Le tracce e le via già presenti: restano esattamente come sono e il router parte da lì.
  * La scheda aperta cambia solo quando premi 'Applica le tracce alla scheda' e confermi.
    Si annulla con 'Annulla l'ultima applicazione' (la finestra resta aperta accanto a
    KiCad, quindi il Ctrl+Z di KiCad non lo vede); il plugin non salva niente su disco.

ZONE SENZA TRACCE
  * Zona vietata a TUTTI: disegna una Rule Area in KiCad (Place > Add Rule Area) con
    'Keep out tracks' e/o 'Keep out vias'. Anche il DRC di KiCad la controlla.
  * Zona vietata al SOLO AUTOROUTER (le tue tracce già lì restano valide): disegna una
    Rule Area e dalle un nome che inizia con  noroute  (per esempio 'noroute_ingresso'),
    oppure 'no route' / 'no-route' / 'autorouter'. Le caselle di divieto si possono lasciare
    vuote: KiCad la ignora, l'autorouter non ci passa mai dentro.

SCHEDE DELLA FINESTRA
  Impostazioni  lingua, il Python che fa girare il motore, installazione di numpy/scipy/Numba.
  Vincoli       vincoli dei datasheet per componente (libreria, PDF letto con Claude, file JSON).
  Layer         a cosa serve ogni layer: signal, power (alimentazioni a tracce), ground (piano,
                nessuna traccia), any. Letto dai tipi di layer di KiCad; si può risalvare in KiCad.
                Un'alimentazione può essere una zona di rame su un layer power; le correnti delle
                alimentazioni fissano la larghezza minima delle tracce (IPC-2221).
  Net critiche  net da fare il più corte possibile (ingressi degli amplificatori, retroazioni, clock...).
  Coppie diff.  coppie differenziali tracciate come due tracce affiancate (USB, Ethernet, LVDS...).
  Routing       priorità, tentativi, Avvia / Ferma, anteprima dal vivo, Applica.
  Report        cosa ha scritto il motore, e il report HTML completo.

PRIORITÀ
  Prima i segnali: i segnali prendono le strade dirette, le alimentazioni girano attorno dopo.
  Prima le alimentazioni: il contrario. Le net critiche vengono sempre prima di tutte, poi i
  piccoli collegamenti locali, poi le coppie differenziali.

CONTROLLO FINALE CON KICAD
  Alla fine KiCad stesso (kicad-cli) riempie le zone e fa il suo DRC sulla copia
  tracciata, con le regole del tuo progetto. I problemi già presenti nella tua scheda
  vengono messi da parte: conta solo quello che ha aggiunto il router. kicad-cli è
  installato con KiCad e viene trovato da solo; altrimenti sceglilo in Impostazioni.

FERMA
  La prima pressione ferma il router in modo pulito: finisce il passo in corso e tiene tutto
  quello che ha già tracciato (lo puoi comunque applicare). La seconda lo ferma subito.

TIPI DI LAYER IN KICAD
  KiCad ha i tipi signal, power, mixed e jumper (Board Setup > Board Stackup > Board Editor
  Layers). In KiCad 'power' vuol dire layer PIANO. Quindi:
     signal -> signal     power (alimentazioni a tracce) -> mixed     ground (piano) -> power
     any    -> salvato come signal (KiCad non ha 'any')

FILE SE QUALCOSA NON VA (nella cartella del plugin)
  load_error.txt    il plugin non si è caricato (manca il pulsante)
  last_error.txt    il plugin si è fermato con un errore
  install_log.txt   uscita dell'installazione dei pacchetti
  autorouter_work/run_log.txt   uscita dell'ultimo routing (accanto alla scheda)
""",
}


def help_text():
    """The help in the current language."""
    return HELP.get(_current, HELP["en"])


# ---------------------------------------------------------------------------
# Help with pictures (HTML shown in the Help tab). {img} = folder of the
# pictures. The plain-text HELP above stays as a fallback.
# ---------------------------------------------------------------------------
HELP_HTML = {
    "en": """<html><body>
<h2>Datasheet Autorouter for KiCad - Help</h2>
<p>The router works on a <b>copy</b> of the board as it is saved on disk. Your board changes only when you press
<b>Apply tracks to the board</b> in the Route tab, and tracks already on the board are never touched. Undo with <b>Undo the last Apply</b> (KiCad's Ctrl+Z does not see it: the window works beside the editor).</p>

<h3>1. Before starting</h3>
<ul>
<li>Save the board (Ctrl+S).</li>
<li>Keep the project file (<i>.kicad_pro</i>) next to the board: net classes, track widths, clearance, via size and the
distance from the board edge are taken from it.</li>
<li>The board outline (Edge.Cuts) must be closed. Every line on Edge.Cuts is a wall: contour, slots and holes.</li>
<li>Tab <b>Setup</b>: the routing engine must say READY; kicad-cli must be found (final check).</li>
</ul>

<h3>2. Layers: what each copper layer is for</h3>
<p><img src="{img}/stackup.png"></p>
<table border="1" cellpadding="4">
<tr><td><b>signal</b></td><td>signals go here.</td></tr>
<tr><td><b>power</b></td><td>supplies go here, as tracks, or as a copper ZONE (column "Supply as a copper zone").</td></tr>
<tr><td><b>ground</b></td><td>a ground plane: no tracks at all.</td></tr>
<tr><td><b>crossings</b></td><td>a ground plane that a track may cross only when there is no other way, as short as possible: the track goes down right at the obstacle and comes back right after (critical nets too).</td></tr>
<tr><td><b>any</b></td><td>no preference.</td></tr>
</table>
<p><b>F.Cu and B.Cu always carry components</b>: the short tracks to the pads of that side are always allowed there,
whatever the use. The values start from the layer types you set in KiCad (Board Setup &gt; Board Stackup);
"Save the layer types in KiCad" writes them back (signal&rarr;signal, power&rarr;mixed, ground&rarr;power, any&rarr;signal,
crossings&rarr;power).</p>
<p>Example, the differential probe: F.Cu <i>signal</i>, In1.Cu <i>ground</i>, In2.Cu <i>crossings</i>, B.Cu <i>power</i>
with the +5V zone.</p>

<h3>3. Supplies as zones, and the ground</h3>
<p><img src="{img}/drop.png"></p>
<ul>
<li>On a <i>power</i> layer you can choose a supply that becomes a copper zone on that layer.</li>
<li><b>Where the zone goes</b>: if you draw a zone of that net on that layer yourself (even empty), its outline is
used and no new zone is written; outside your outline the layer is free for the other nets. With no zone of yours it
covers the whole board. Rule areas without copper pour are kept free.</li>
<li>Each capacitor gets a short track and a via down to the zone. An IC supply pin is joined to its decoupling
capacitor: the via goes at the capacitor, not at the pin. Pads outside the zone get a track.</li>
<li><b>Ground</b>: a GND pad that lies inside the ground pour of its own layer gets <b>nothing</b> - no via, no track:
the pour joins it. Only GND pads outside every ground pour of their layer get a track and a via down to the plane.
If the tracks around a pad leave room for fewer than 2 thermal spokes, the pad gets a <b>solid</b> connection to the
pour (no "starved thermal" in the DRC).</li>
<li><b>Stitching vias</b> (Route tab): vias on a square grid that tie the ground planes together, only where two
ground planes lie on top of each other; never at the pads, never in a component's courtyard.</li>
<li><b>Spacing from the frequency</b>: write the highest frequency on the board (harmonics included: a 100 MHz
clock is about 500 MHz) and press <b>Propose</b>. The spacing becomes a twentieth of the wavelength in the board
(lambda/20, with the permittivity of the stack-up, 4.3 if the board has none), between 2 and 30 mm; the fence
spacing becomes half of it.</li>
<li><b>Via fence along the board edge</b>: a row of ground vias 1 mm inside the edge (and around the cut-outs), one
every N mm. It keeps the fields inside the board: less radiation from the edge. Same rules as the stitching vias.</li>
<li><b>Ground via beside each signal via</b>: when a signal changes layer, its return current has to change ground
plane too; a ground via within 1.5 mm gives it a short way.</li>
<li><b>Thermal vias in the exposed pads</b>: a grid of vias (1.2 mm) inside the big pad in the middle of QFN, DFN or
PowerPAD chips, when that pad belongs to a ground plane: heat and current go down to the plane. Ask your maker
whether vias in pads must be filled (tented or plugged), otherwise solder can run down them.</li>
<li><b>Final cleanup of the tracks</b> (always on): at the end every piece of track is rebuilt in its cleanest
version: useless bends and staircases go, and small jogs (two runs offset by a few hundredths of a millimetre, usually
next to a pin that is off the grid) are removed by moving one run onto the line of the other. Nothing changes unless
it keeps every clearance, every joint with pads, vias and branches, the entry direction into fine-pitch pins and the
'not parallel' rules, and it never puts a track right over a track of another layer. The coupled pairs and your own
tracks are never touched; the critical nets lose bends but never get longer. The report says how many bends went
(UNBEND line).</li>
<li><b>Tracks in the middle of their corridor</b> (always on, after the cleanup): a straight run that passes
closer to one neighbour than to the other is pushed sideways, like dragging it in KiCad: the legs beside it keep
their angle and just get longer or shorter. It goes where its room to the copper of the other nets is the most even,
up to 1 mm away, only if it gains at least 0.05 mm and passes the same checks as the cleanup. Runs that start or end
at a pad, a via or a junction do not move; coupled pairs, critical nets and your own tracks are never touched. The
report says how many runs moved (CENTER line).</li>
<li><b>Teardrops</b>: the router does not make them, KiCad does it better: <i>Edit - Add Teardrops</i> (or the
teardrop settings in each pad's and via's properties).</li>
<li>A ground plane made of zones that only touch at their border is filled by KiCad as separate pieces: let them
overlap a little, or the router joins them with a track.</li>
<li>If your board already has a zone of another net on the same layer, the supply zone gets a higher priority and
covers it (a red warning in the Layers tab tells you).</li>
<li>In KiCad press <b>B</b> to fill the zones.</li>
</ul>
<p><img src="{img}/zone_cut.png"></p>
<p>If other tracks cut a zone into pieces, the pieces are joined again with a track; if that is not possible the
report says so.</p>
<p><b>Supply currents</b>: the tracks of a supply get at least the width its current needs (IPC-2221, outer layer,
35 &micro;m copper, 10 &deg;C rise). Example: 1 A &rarr; 0.31 mm.</p>
<p><b>Price</b> (Layers tab): how much the router pays to use each layer. 1 = normal, 2-3 = only when it saves a long
detour, 0.5 = preferred.</p>

<h3>4. Critical nets</h3>
<p><img src="{img}/critical.png"></p>
<p>Nets that must be as short as possible (amplifier inputs, feedback, clocks): routed first, never moved by the
others, and allowed to change layer when that makes them shorter. Put them in order on the right: the first one gets
the straightest path.</p>
<ul>
<li><b>Suggest</b> ticks the nets on pins named +, -, IN+, IN-, +IN, -IN, INP, INN.</li>
<li><b>From the KiCad selection</b>: select tracks, pads or footprints in the editor (the window stays open beside
it), press the button: their nets go to the top of the order.</li>
<li>The nets the datasheets want <b>short</b> are added by themselves, marked "datasheet": move them like the others,
or <b>Remove</b> them. <b>Read the datasheets again</b> puts back the ones you removed.</li>
</ul>
<p><b>Datasheet rules applied by the router</b>, besides the short nets: "wide trace" with no number = at least
0.3 mm (marked INTERPRETED in the report); plane cut-outs under sensitive pins (rule areas without copper pour);
"output not parallel to the inputs" = no stretch of the output track running alongside an input track closer than
1 mm, on the same or a facing layer (INTERPRETED; the report says "NOT-PARALLEL ... respected" or where it is not).</p>

<h3>5. Differential pairs</h3>
<p><img src="{img}/pair.png"></p>
<p>Two tracks side by side at constant gap, on one layer, from one component to the next. Width and gap come from the
net class (KiCad: Board Setup &gt; Net Classes, <i>DP Width</i> and <i>DP Gap</i>): set them for the impedance you need.
Never couple two nets with a high voltage between them.</p>
<p><b>Impedance</b>: type the differential impedance you need (e.g. 90 ohm for USB, 100 for Ethernet/LVDS) and width
and gap are worked out from the stack-up of the board (Board Setup &gt; Board Stackup: thickness of each layer and
epsilon_r), with the classic closed-form formulas (IPC-2141). The pairs then stay on the outer layers. The report gives
the values; check them with your PCB maker's impedance table. 0 = width and gap of the net class.</p>
<p>The two inputs (+ and -) of an amplifier are NOT a differential pair: coupling them adds capacitance between
the inputs. The tab warns you in red; make them critical nets instead.</p>
<p>After routing, the two tracks of each pair are made equally long (skew within 0.1 mm): the shorter one gets small
serpentines where they fit, usually on its separate legs near the pads. A difference above 3 mm is not tuned (it
means a detour or a branch of the net): the report says so. The report gives both lengths.</p>
<p><b>Layer change</b>: the pair stays on one layer whenever it can. When one layer has no room, the coupled part may
change layer <i>together</i>: a via for each net, side by side across the direction of travel, each on the side of its
own track (the polarity never swaps), joined with short 45-degree pieces. Every piece is checked with the exact
clearances; if it does not fit, the pair is routed the usual way.</p>
<p><b>Ground vias along the pairs</b>: ground vias on both sides of the coupled tracks, one every N mm (3 mm is a good
start): a close return path and a screen from the nearby signals. Only where two ground planes overlap; on a crowded
board they go only where there is room.</p>
<p><b>Nets between the pins of a pair</b>: on a connector where a pair has two pads per net (USB-C: D+ and D- twice),
the nets whose pads sit right beside them (the CC pins) are routed before the pair, so the pair cannot close them in.</p>

<h3>6. Areas for the router</h3>
<p><img src="{img}/noroute.png"></p>
<ul>
<li><b>Forbidden to everybody</b>: a Rule Area (Place &gt; Add Rule Area) with "Keep out tracks" / "Keep out vias".
KiCad's DRC checks it too.</li>
<li><b>Forbidden to the autorouter only</b> (your tracks there stay valid): a Rule Area whose name starts with
<b>noroute</b> (e.g. noroute_input), or "no route", "no-route", "autorouter". Its keep-out boxes can stay unticked.</li>
</ul>
<p><b>Areas drawn on a User layer</b> - quicker, nothing is left in the project. In the Route tab choose the layer at
"Router areas on layer" (e.g. User.1). Then in KiCad:</p>
<ol>
<li>Select the User layer (e.g. User.1) in the Appearance panel.</li>
<li>Draw a closed shape: <i>Place &gt; Draw Rectangle</i>, <i>Draw Polygon</i> or <i>Draw Circle</i>.</li>
<li>To say what the area is, put a text INSIDE it, on the same layer (<i>Place &gt; Add Text</i>):
<table border="1" cellpadding="4">
<tr><td><i>no text</i></td><td>no tracks and no vias of the router there</td></tr>
<tr><td><b>nopour</b></td><td>no copper pour: no ground plane, no supply zone, no stitching vias (tracks allowed).
The router writes a rule area "no copper pour" on all copper layers, so your own ground zones stay out too.</td></tr>
<tr><td><b>net NAME</b></td><td>a corridor for that net (e.g. <i>net /VOUT</i>): the other nets enter only when there
is no other way</td></tr>
</table></li>
<li>Save the board (Ctrl+S) and press Route.</li>
</ol>
<p>Do not cover pads with a no-route area: the router could not reach them (the report warns you).</p>

<h3>7b. Lengths: equal tracks with serpentines</h3>
<p>For tracks that must be equally long (the outputs of two amplifiers going to a third one, a bus, a clock and its
data), also tracks you drew yourself:</p>
<ol>
<li>In KiCad select a piece of each track (the window stays open beside the editor) and save the board.</li>
<li>Tab <b>Lengths</b>: <b>From the KiCad selection</b> lists the nets and their length.</li>
<li>Target: <i>the longest net</i> or a length you type; tolerance (e.g. 0.1 mm). <b>Match the lengths</b>.</li>
<li>The shorter tracks get serpentines on their straight stretches: 45-degree corners, the clearances of the board,
nothing else moved. The table shows before / after; where there is no room it says how much is missing.</li>
<li><b>Apply</b> puts them on the board, <b>Undo</b> takes them away (and puts back the straight pieces).</li>
</ol>
<p>The length is the copper of the net from pad to pad; on a net that branches it is the total of its branches.
The serpentines are plain tracks (not KiCad tuning patterns).</p>

<h3>7. Route and result</h3>
<ul>
<li><b>Nets to route</b>: <i>all</i>, or <i>only the chosen ones</i> (button <b>Choose...</b>: a list with filters by
name, by part and "hide the nets already complete", and the nets of the KiCad selection). The other nets are left as
they are. Useful to route the critical part first, check it in KiCad, then the rest. The bar at the bottom of the
window says how many nets there are, how many are complete, how many are left and how many are chosen. <b>It is about
the board open in KiCad as it is now</b>: the router's tracks count there only after <b>Apply tracks to the board</b>.
The router's own result is the line <i>Nets complete</i> under the progress bar. Hover over the bar: if a net is not
complete, the tooltip shows its pads that are still apart.</li>
<li><b>Priority</b>: signals first (supplies go around them) or supplies first. Critical nets and pairs always first.</li>
<li><b>Isolated pieces of the ground pour</b> (always on): a patch of the pour closed in by tracks, with no ground
pad, track or via inside, would be removed by KiCad as an island (no ground there). The router puts one ground via in
the middle of each such piece bigger than 1.5 mm², so it is tied to the planes and stays. If there is no room for a
via, the report says so (ISLANDS line).</li>
<li><b>Signals apart (3W rule)</b> (on, from 5 mm): two signals side by side closer than 3 track widths (centre to
centre) for at least the length you set are moved apart at the end: a run is dragged sideways, and where it starts on a
pad or a via a short 45-degree jog joins it. Supplies, ground and coupled pairs are not considered; critical nets are
not moved (the others move away from them). The pairs it cannot separate are listed in the report (3W CHECK).</li>
<li><b>Straight exits from narrow pads</b> (always on): a track that bends inside a fine-pitch pad is rebuilt so it
leaves the pad centre along the pad's axis and bends only outside the copper (on wide pads a 45-degree bend stays
allowed).</li>
<li><b>Final optimization</b> (off by default): when the board is complete every net is routed again with the
whole board known, and the new route is kept only when it is better (shorter, fewer vias, fewer bends). Critical nets,
pairs and your tracks are not touched. <b>It can take minutes</b> and often gains little: set a time limit; Stop keeps
what it improved.</li>
<li><b>Retries on incomplete nets</b>: rounds over the nets still open, each time moving other nets more boldly.</li>
<li><b>Stop</b>: the first press stops cleanly and keeps what is routed; the second press stops at once.</li>
<li><b>Final check with KiCad's DRC</b>: KiCad fills the zones and runs its DRC on the copy with your project rules;
problems already in your board are not counted.</li>
<li>Preview: bright = new tracks, dim = tracks already there, yellow = net being routed. Wheel = zoom,
drag = move, double click = whole board.</li><li><b>Open the report in the browser if there are problems</b>: on by default.</li>
<li><b>The window is not modal</b>: you can work in KiCad while it is open. Save the board before Route (the router
reads the saved file; you are warned about unsaved changes). Before Apply you are warned if the board changed since
the routing. <b>Undo the last Apply</b> takes away what Apply added (KiCad's Ctrl+Z does not see it).</li>
<li>At the end the router moves vias to straighten their tracks, and removes vias that join nothing.</li>
</ul>

<h3>8. If something goes wrong</h3>
<ul>
<li><i>load_error.txt</i> (plugin folder): the plugin did not load.</li>
<li><i>last_error.txt</i>: the plugin stopped with an error.</li>
<li><i>install_log.txt</i>: installation of the packages.</li>
<li><i>autorouter_work/run_log.txt</i> (next to the board): the last routing run; the full report is the HTML file there.</li>
</ul>
</body></html>""",
    "it": """<html><body>
<h2>Datasheet Autorouter for KiCad - Aiuto</h2>
<p>Il router lavora su una <b>copia</b> della scheda così come è salvata su disco. La tua scheda cambia solo quando premi
<b>Applica le tracce alla scheda</b> nella scheda Routing, e le tracce già presenti non vengono mai toccate.
Si annulla con <b>Annulla l'ultima applicazione</b> (il Ctrl+Z di KiCad non lo vede: la finestra lavora accanto all'editor).</p>

<h3>1. Prima di partire</h3>
<ul>
<li>Salva la scheda (Ctrl+S).</li>
<li>Tieni il file di progetto (<i>.kicad_pro</i>) accanto alla scheda: net class, larghezze delle tracce, clearance,
dimensione delle via e distanza dal bordo vengono presi da lì.</li>
<li>Il contorno della scheda (Edge.Cuts) deve essere chiuso. Ogni linea su Edge.Cuts è un muro: contorno, fresature e fori.</li>
<li>Scheda <b>Impostazioni</b>: il motore di routing deve dire PRONTO; kicad-cli deve essere trovato (controllo finale).</li>
</ul>

<h3>2. Layer: a cosa serve ogni layer di rame</h3>
<p><img src="{img}/stackup.png"></p>
<table border="1" cellpadding="4">
<tr><td><b>signal</b></td><td>qui vanno i segnali.</td></tr>
<tr><td><b>power</b></td><td>qui vanno le alimentazioni, a tracce oppure come ZONA di rame (colonna "Alimentazione come zona di rame").</td></tr>
<tr><td><b>ground</b></td><td>piano di massa: nessuna traccia.</td></tr>
<tr><td><b>crossings</b></td><td>piano di massa che una traccia può attraversare solo quando non c'è altra strada, il più corta possibile: la traccia scende proprio all'ostacolo e risale subito dopo (anche le net critiche).</td></tr>
<tr><td><b>any</b></td><td>nessuna preferenza.</td></tr>
</table>
<p><b>F.Cu e B.Cu hanno sempre dei componenti</b>: le tracce corte verso i pad di quel lato sono sempre permesse,
qualunque sia l'uso. I valori partono dai tipi di layer impostati in KiCad (Board Setup &gt; Board Stackup);
"Salva i tipi di layer in KiCad" li riscrive (signal&rarr;signal, power&rarr;mixed, ground&rarr;power, any&rarr;signal,
crossings&rarr;power).</p>
<p>Esempio, la sonda differenziale: F.Cu <i>signal</i>, In1.Cu <i>ground</i>, In2.Cu <i>crossings</i>, B.Cu <i>power</i>
con la zona +5V.</p>

<h3>3. Alimentazioni a zone, e la massa</h3>
<p><img src="{img}/drop.png"></p>
<ul>
<li>Su un layer <i>power</i> puoi scegliere un'alimentazione che diventa una zona di rame su quel layer.</li>
<li><b>Dove va la zona</b>: se disegni tu una zona di quella net su quel layer (anche vuota), viene usato il suo
contorno e non viene scritta una zona nuova; fuori dal tuo contorno il layer è libero per le altre net. Senza una tua
zona copre tutta la scheda. Le rule area senza copper pour restano libere.</li>
<li>Ogni condensatore riceve una traccia corta e una via verso la zona. Un pin di alimentazione di un integrato viene
collegato al suo condensatore di disaccoppiamento: la via va al condensatore, non al pin. I pad fuori dalla zona
ricevono una traccia.</li>
<li><b>Massa</b>: un pad GND che sta dentro la copertura di massa del suo layer non riceve <b>nulla</b> - né via né
traccia: lo collega la copertura. Solo i pad GND fuori da ogni copertura di massa del loro layer ricevono una traccia
e una via verso il piano. Se le tracce attorno a un pad lasciano posto per meno di 2 raggi del thermal, il pad riceve
un collegamento <b>pieno</b> alla copertura (niente "starved thermal" nel DRC).</li>
<li><b>Vie di cucitura</b> (scheda Routing): vie su una maglia quadrata che collegano tra loro i piani di massa, solo
dove due piani di massa si sovrappongono; mai sui pad, mai nel courtyard di un componente.</li>
<li><b>Passo dalla frequenza</b>: scrivi la frequenza più alta della scheda (armoniche comprese: un clock a 100 MHz
vale circa 500 MHz) e premi <b>Proponi</b>. Il passo diventa un ventesimo della lunghezza d'onda nella scheda
(lambda/20, con la permittività dello stackup, 4,3 se la scheda non ne ha uno), tra 2 e 30 mm; il passo del recinto
diventa la metà.</li>
<li><b>Recinto di vie sul bordo della scheda</b>: una fila di vie di massa 1 mm dentro il bordo (e attorno ai
cut-out), una ogni N mm. Tiene i campi dentro la scheda: meno emissioni dal bordo. Stesse regole delle vie di
cucitura.</li>
<li><b>Via di massa accanto a ogni via di segnale</b>: quando un segnale cambia layer, anche la sua corrente di ritorno
deve cambiare piano di massa; una via di massa entro 1,5 mm le dà una strada corta.</li>
<li><b>Vie termiche nei pad esposti</b>: una griglia di vie (1,2 mm) dentro il pad grande al centro dei chip QFN, DFN
o PowerPAD, quando quel pad appartiene a un piano di massa: calore e corrente scendono al piano. Chiedi al tuo
fornitore se le vie nei pad vanno chiuse (tented o plugged), altrimenti la pasta saldante ci cola dentro.</li>
<li><b>Pulizia finale delle tracce</b> (sempre attiva): alla fine ogni pezzo di traccia viene rifatto nella sua
versione più pulita: spariscono le curve inutili e le scalette, e i piccoli scalini (due tratti sfalsati di pochi
centesimi di millimetro, di solito accanto a un pin fuori griglia) vengono tolti spostando un tratto sulla linea
dell'altro. Non cambia nulla se non rispetta tutti gli isolamenti, tutti i collegamenti con pad, vie e rami, la
direzione di ingresso nei pin a passo fine e le regole "non parallelo", e non mette mai una traccia sopra una traccia
di un altro layer. Le coppie differenziali e le tue tracce non vengono mai toccate; le net critiche perdono curve ma
non si allungano mai. Il report dice quante curve sono state tolte (riga UNBEND).</li>
<li><b>Tracce al centro del corridoio</b> (sempre attivo, dopo la pulizia): un tratto dritto che passa più
vicino a un vicino che all'altro viene spostato di lato, come trascinarlo in KiCad: i tratti accanto tengono il loro
angolo e si allungano o accorciano soltanto. Va dove lo spazio verso il rame delle altre net è più uguale sui due
lati, fino a 1 mm di spostamento, solo se guadagna almeno 0,05 mm e supera gli stessi controlli della pulizia. I
tratti che partono o arrivano su un pad, una via o una giunzione non si spostano; coppie differenziali, net critiche e
tracce tue non vengono mai toccate. Il report dice quanti tratti sono stati spostati (riga CENTER).</li>
<li><b>Teardrop</b>: il router non li fa, KiCad li fa meglio: <i>Modifica - Aggiungi teardrop</i> (oppure le
impostazioni teardrop nelle proprietà di ogni pad e via).</li>
<li>Un piano di massa fatto di zone che si toccano solo sul bordo viene riempito da KiCad in pezzi separati: falle
sovrapporre un po', altrimenti il router le unisce con una traccia.</li>
<li>Se la tua scheda ha già una zona di un'altra net sullo stesso layer, la zona di alimentazione riceve una priorità
più alta e la copre (un avviso in rosso nella scheda Layer te lo dice).</li>
<li>In KiCad premi <b>B</b> per riempire le zone.</li>
</ul>
<p><img src="{img}/zone_cut.png"></p>
<p>Se altre tracce tagliano una zona in pezzi, i pezzi vengono riuniti con una traccia; se non è possibile il report
lo dice.</p>
<p><b>Correnti delle alimentazioni</b>: le tracce di un'alimentazione ricevono almeno la larghezza che serve per la sua
corrente (IPC-2221, layer esterno, rame 35 &micro;m, 10 &deg;C di aumento). Esempio: 1 A &rarr; 0,31 mm.</p>
<p><b>Prezzo</b> (scheda Layer): quanto paga il router per usare ogni layer. 1 = normale, 2-3 = solo se evita un giro
lungo, 0,5 = preferito.</p>

<h3>4. Net critiche</h3>
<p><img src="{img}/critical.png"></p>
<p>Net che devono essere il più corte possibile (ingressi degli amplificatori, retroazioni, clock): tracciate per
prime, mai spostate dalle altre, e possono cambiare layer quando così si accorciano. Mettile in ordine a destra: la
prima ha la strada più diritta.</p>
<ul>
<li><b>Suggerisci</b> spunta le net sui pin chiamati +, -, IN+, IN-, +IN, -IN, INP, INN.</li>
<li><b>Dalla selezione di KiCad</b>: seleziona tracce, pad o componenti nell'editor (la finestra resta aperta accanto),
premi il pulsante: le loro net vanno in cima all'ordine.</li>
<li>Le net che i datasheet vogliono <b>corte</b> vengono aggiunte da sole, segnate "datasheet": spostale come le
altre, oppure toglile con <b>Rimuovi</b>. <b>Rileggi i datasheet</b> rimette quelle tolte.</li>
</ul>
<p><b>Regole dei datasheet applicate dal router</b>, oltre alle net corte: "traccia larga" senza numero = almeno
0,3 mm (segnato INTERPRETED nel report); aperture nei piani sotto i pin sensibili (rule area senza copper pour);
"uscita non parallela agli ingressi" = nessun tratto della traccia di uscita affiancato a una traccia di ingresso a
meno di 1 mm, sullo stesso layer o su quello adiacente (INTERPRETED; il report scrive "NOT-PARALLEL ... respected"
oppure dove non lo è).</p>

<h3>5. Coppie differenziali</h3>
<p><img src="{img}/pair.png"></p>
<p>Due tracce affiancate a distanza costante, su un layer, da un componente al successivo. Larghezza e distanza
vengono dalla net class (KiCad: Board Setup &gt; Net Classes, <i>DP Width</i> e <i>DP Gap</i>): impostale per
l'impedenza che ti serve. Non accoppiare mai due net con un'alta tensione tra loro.</p>
<p><b>Impedenza</b>: scrivi l'impedenza differenziale che ti serve (per esempio 90 ohm per l'USB, 100 per
Ethernet/LVDS) e larghezza e distanza vengono calcolate dallo stackup della scheda (Board Setup &gt; Board Stackup:
spessore di ogni layer ed epsilon_r), con le formule classiche (IPC-2141). Le coppie restano poi sui layer esterni. Il
report dà i valori; controllali con la tabella delle impedenze del tuo produttore. 0 = larghezza e distanza della net
class.</p>
<p>I due ingressi (+ e -) di un amplificatore NON sono una coppia differenziale: accoppiarli aggiunge capacità tra
gli ingressi. La scheda te lo segnala in rosso; mettili invece tra le net critiche.</p>
<p>Dopo il routing le due tracce di ogni coppia vengono rese lunghe uguali (differenza entro 0,1 mm): la più corta
riceve piccole serpentine dove ci stanno, di solito sui tratti separati vicino ai pad. Una differenza oltre 3 mm non
viene corretta (vuol dire una deviazione o un ramo della net): il report lo dice. Il report dà le due lunghezze.</p>
<p><b>Cambio di layer</b>: la coppia resta su un layer ogni volta che può. Quando su un layer non c'è posto, il tratto
accoppiato può cambiare layer <i>insieme</i>: una via per ogni net, affiancate di traverso alla direzione di marcia,
ognuna dal lato della propria traccia (la polarità non si inverte mai), unite con brevi tratti a 45 gradi. Ogni pezzo
viene controllato con gli isolamenti esatti; se non ci sta, la coppia viene tracciata nel modo solito.</p>
<p><b>Vie di massa lungo le coppie</b>: vie di massa ai due lati delle tracce accoppiate, una ogni N mm (3 mm è un buon
inizio): un ritorno vicino e uno schermo dai segnali accanto. Solo dove due piani di massa si sovrappongono; su una
scheda affollata vanno solo dove c'è posto.</p>
<p><b>Net tra i pin di una coppia</b>: su un connettore dove una coppia ha due pad per net (USB-C: D+ e D- due volte),
le net con i pad subito accanto (i pin CC) vengono tracciate prima della coppia, così la coppia non le può chiudere
dentro.</p>

<h3>6. Aree per il router</h3>
<p><img src="{img}/noroute.png"></p>
<ul>
<li><b>Vietata a tutti</b>: una Rule Area (Place &gt; Add Rule Area) con "Keep out tracks" / "Keep out vias".
Anche il DRC di KiCad la controlla.</li>
<li><b>Vietata al solo autorouter</b> (le tue tracce lì restano valide): una Rule Area con un nome che inizia per
<b>noroute</b> (per esempio noroute_ingresso), oppure "no route", "no-route", "autorouter". Le caselle di divieto
possono restare vuote.</li>
</ul>
<p><b>Aree disegnate su un layer User</b> - più veloce, nel progetto non resta niente. Nella scheda Routing scegli il
layer in "Aree per il router sul layer" (per esempio User.1). Poi in KiCad:</p>
<ol>
<li>Seleziona il layer User (per esempio User.1) nel pannello Appearance.</li>
<li>Disegna una forma chiusa: <i>Place &gt; Draw Rectangle</i>, <i>Draw Polygon</i> o <i>Draw Circle</i>.</li>
<li>Per dire che area è, metti un testo DENTRO la forma, sullo stesso layer (<i>Place &gt; Add Text</i>):
<table border="1" cellpadding="4">
<tr><td><i>nessun testo</i></td><td>niente tracce e niente vie del router</td></tr>
<tr><td><b>nopour</b></td><td>niente copertura in rame: niente piano di massa, zona di alimentazione o vie di
cucitura (le tracce possono passare). Il router scrive una rule area "no copper pour" su tutti i layer di rame, così
ne restano fuori anche le tue zone di massa.</td></tr>
<tr><td><b>net NOME</b></td><td>un corridoio per quella net (per esempio <i>net /VOUT</i>): le altre net ci entrano
solo se non c'è altra strada</td></tr>
</table></li>
<li>Salva la scheda (Ctrl+S) e premi Route.</li>
</ol>
<p>Non coprire dei pad con un'area senza testo: il router non potrebbe raggiungerli (il report te lo segnala).</p>

<h3>7b. Lunghezze: tracce uguali con le serpentine</h3>
<p>Per le tracce che devono essere lunghe uguali (le uscite di due amplificatori che vanno a un terzo, un bus, un clock
e i suoi dati), anche tracce disegnate da te:</p>
<ol>
<li>In KiCad seleziona un pezzo di ogni traccia (la finestra resta aperta accanto all'editor) e salva la scheda.</li>
<li>Scheda <b>Lunghezze</b>: <b>Dalla selezione di KiCad</b> elenca le net e la loro lunghezza.</li>
<li>Obiettivo: <i>la net più lunga</i> oppure una lunghezza che scrivi tu; tolleranza (per esempio 0,1 mm).
<b>Pareggia le lunghezze</b>.</li>
<li>Le tracce più corte ricevono delle serpentine sui tratti diritti: angoli a 45 gradi, isolamenti della scheda,
nient'altro spostato. La tabella mostra prima / dopo; dove non c'è posto dice quanto manca.</li>
<li><b>Applica</b> le mette sulla scheda, <b>Annulla</b> le toglie (e rimette i tratti diritti).</li>
</ol>
<p>La lunghezza è il rame della net da pad a pad; su una net che si dirama è il totale dei suoi rami. Le serpentine
sono tracce normali (non i "tuning pattern" di KiCad).</p>

<h3>7. Routing e risultato</h3>
<ul>
<li><b>Net da tracciare</b>: <i>tutte</i>, oppure <i>solo quelle scelte</i> (pulsante <b>Scegli...</b>: una lista con
filtri per nome, per componente e "nascondi le net già complete", e le net della selezione di KiCad). Le altre net
restano come sono. Utile per tracciare prima la parte critica, controllarla in KiCad, e poi il resto. La barra in fondo
alla finestra dice quante net ci sono, quante sono complete, quante restano e quante sono scelte. <b>Riguarda la scheda
aperta in KiCad così com'è adesso</b>: le tracce del router contano lì solo dopo <b>Applica le tracce alla scheda</b>.
Il risultato del router è la riga <i>Net complete</i> sotto la barra di avanzamento. Passa il mouse sulla barra in fondo:
se una net non è completa, il suggerimento mostra i suoi pad ancora separati.</li>
<li><b>Priorità</b>: prima i segnali (le alimentazioni girano attorno) oppure prima le alimentazioni. Net critiche e
coppie sempre per prime.</li>
<li><b>Pezzi isolati della colata di massa</b> (sempre attiva): un pezzo di colata chiuso tra le tracce, senza pad,
tracce o vie di massa al suo interno, verrebbe tolto da KiCad come isola (lì niente massa). Il router mette una via di
massa al centro di ogni pezzo così più grande di 1,5 mm², che resta collegato ai piani. Se non c'è posto per la via, il
report lo dice (riga ISLANDS).</li>
<li><b>Segnali distanziati (regola 3W)</b> (attiva, da 5 mm): due segnali affiancati a meno di 3 larghezze di traccia
(da centro a centro) per almeno la lunghezza impostata vengono allontanati alla fine: un tratto viene trascinato di lato
e, dove parte da un pad o da una via, un piccolo scalino a 45° lo raccorda. Alimentazioni, massa e coppie differenziali
non sono considerate; le net critiche non si spostano (sono le altre ad allontanarsi). Le coppie che non riesce a
separare sono elencate nel report (3W CHECK).</li>
<li><b>Uscite dritte dai pad stretti</b> (sempre attiva): una traccia che piega dentro un pad a passo fine viene rifatta
in modo che esca dal centro lungo l'asse del pad e pieghi solo fuori dal rame (sui pad larghi la piega a 45° resta
permessa).</li>
<li><b>Ottimizzazione finale</b> (spenta di default): a scheda completa ogni net viene ritracciata conoscendo tutta
la scheda, e il nuovo percorso si tiene solo se è migliore (più corto, meno vie, meno curve). Net critiche, coppie e
tracce tue non vengono toccate. <b>Può richiedere minuti</b> e spesso guadagna poco: imposta un tempo massimo; Ferma
tiene quello che ha già migliorato.</li>
<li><b>Tentativi sulle net incomplete</b>: giri sulle net ancora aperte, ogni volta spostando le altre con più decisione.</li>
<li><b>Ferma</b>: la prima pressione ferma in modo pulito e tiene quello che è tracciato; la seconda ferma subito.</li>
<li><b>Controllo finale con il DRC di KiCad</b>: KiCad riempie le zone e fa il suo DRC sulla copia con le regole del tuo
progetto; i problemi già presenti nella tua scheda non contano.</li>
<li>Anteprima: brillante = tracce nuove, scuro = tracce già presenti, giallo = net in lavorazione. Rotella = zoom,
trascina = sposta, doppio clic = tutta la scheda.</li><li><b>Apri il report nel browser se ci sono problemi</b>: attivo di default.</li>
<li><b>La finestra non è modale</b>: puoi lavorare in KiCad mentre è aperta. Salva la scheda prima del Route (il
router legge il file salvato; ti avvisa delle modifiche non salvate). Prima di Applica ti avvisa se la scheda è
cambiata dal routing. <b>Annulla l'ultima applicazione</b> toglie quello che Applica ha aggiunto (il Ctrl+Z di KiCad
non lo vede).</li>
<li>Alla fine il router sposta le vie per raddrizzare le tracce e toglie le vie che non collegano niente.</li>
</ul>

<h3>8. Se qualcosa non va</h3>
<ul>
<li><i>load_error.txt</i> (cartella del plugin): il plugin non si è caricato.</li>
<li><i>last_error.txt</i>: il plugin si è fermato con un errore.</li>
<li><i>install_log.txt</i>: installazione dei pacchetti.</li>
<li><i>autorouter_work/run_log.txt</i> (accanto alla scheda): l'ultimo routing; il report completo è il file HTML lì.</li>
</ul>
</body></html>""",
}


def help_html(img_dir):
    """The help with pictures in the current language ('img_dir' = folder of the pictures)."""
    return HELP_HTML.get(_current, HELP_HTML["en"]).replace("{img}", str(img_dir).replace("\\", "/"))
