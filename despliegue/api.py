"""La API de la demo publicada: una función de Vercel que arranca con su propia base, en /tmp y ya sembrada.

La base se pierde con la función: lo que haga un visitante no se queda para nadie más.
"""
import os
import sys
from pathlib import Path

CODIGO = Path(__file__).resolve().parent / "_tally"      # con «_», Vercel no hace una función de cada archivo
sys.path[:0] = [str(CODIGO), str(CODIGO / "seed")]
os.environ["FM_DATABASE_URL"] = "sqlite:////tmp/tally-demo.db"

from sembrar import sembrar  # noqa: E402

from app.main import app  # noqa: E402

__all__ = ["app"]

sembrar()
