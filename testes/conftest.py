from __future__ import annotations

import os
import sys
from pathlib import Path

_LIB = Path(__file__).resolve().parents[1] / "lib"
if str(_LIB) not in sys.path:
    sys.path.insert(0, str(_LIB))

# A política do escritor mora em platafirma-leitor-escritor desde a #4515; a suíte isolada não
# enxerga a release servida, e o cliente dos verbos lê a cópia da fixture.
os.environ.setdefault("PF_ESCRITA_CONFIG", str(Path(__file__).resolve().parent / "fixtures" / "escrita.yaml"))

pytest_plugins = ("suite.marcas",)
