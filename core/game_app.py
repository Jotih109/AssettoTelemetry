"""
core/game_app.py — O app de dentro do jogo, visto do lado do ApexView
=====================================================================

O overlay que se instala pelo Content Manager e se abre na barra de apps do
Assetto Corsa. Quem desenha é o jogo, então ele aparece em tela cheia e em VR,
onde uma janela do Windows não aparece.

* `GameApp` entrega os quadros. Só há conta a fazer enquanto o app está aberto
  na tela do jogo; fechado, `is_open` é uma leitura de 4 bytes.
* `build_package` monta o zip para arrastar no Content Manager.

O app em si está em `ingame/`, na mesma árvore de pastas do jogo.
"""

from __future__ import annotations

import logging
import os
import time
import zipfile
from typing import Dict, Tuple

import numpy as np

from core import apexview_link as link
from core.paths import get_base_dir

log = logging.getLogger(__name__)

PACKAGE_NAME = "ApexView_app_do_jogo.zip"
APP_FOLDER = "apps/python/ApexView"

#: Sem batida por este tempo, o app foi fechado (ou o jogo).
BEAT_TIMEOUT_S = 1.0
#: De quanto em quanto tempo tentar de novo se o bloco não abriu.
RETRY_S = 5.0
#: Menor diferença de pedal que ainda vale um ponto.
STEP = 0.01


def simplify(xs, ys, start: float, end: float) -> Tuple[float, ...]:
    """
    A linha recortada em `[start, end]` e só com os pontos que mudam o desenho,
    em `(x0, y0, x1, y1, ...)`.

    O recorte é aqui porque dentro do jogo não há como cortar o que passa da
    borda. E pé embaixo na reta são dezenas de pontos iguais: cada um a menos é
    trabalho a menos no quadro do jogo.
    """
    xs, ys = np.asarray(xs, dtype=float), np.asarray(ys, dtype=float)
    ok = np.isfinite(xs) & np.isfinite(ys)
    xs, ys = xs[ok], ys[ok]
    if len(xs) < 2 or xs[-1] <= start or xs[0] >= end:
        return ()
    lo, hi = max(start, xs[0]), min(end, xs[-1])
    inside = (xs > lo) & (xs < hi)
    x = np.concatenate([[lo], xs[inside], [hi]])
    y = np.concatenate([[np.interp(lo, xs, ys)], ys[inside], [np.interp(hi, xs, ys)]])
    y = np.clip(y, 0.0, 1.0)

    # O arredondado só escolhe os pontos. Desenhado, faria degraus na rampa
    changed = np.diff(np.round(y / STEP)) != 0
    keep = np.ones(len(x), dtype=bool)
    keep[1:-1] = changed[:-1] | changed[1:]
    x, y = x[keep], y[keep]
    if len(x) > link.MAX_POINTS:
        pick = np.linspace(0, len(x) - 1, link.MAX_POINTS).round().astype(int)
        x, y = x[pick], y[pick]
    return tuple(np.column_stack([x, y]).ravel().tolist())


class GameApp:
    """Entrega quadros ao app do jogo. Tudo na thread da interface."""

    def __init__(self):
        self._link = None
        self._retry_at = 0.0
        self._warned = False
        self._last_beat = float("-inf")

    def _connect(self, now: float) -> bool:
        if self._link is None and now >= self._retry_at:
            self._retry_at = now + RETRY_S
            try:
                self._link = link.Publisher()
            except OSError as e:
                if not self._warned:
                    self._warned = True
                    log.warning(
                        "Sem conversa com o app do jogo (%s). Se o Assetto Corsa "
                        "roda como administrador, abra o ApexView também assim.", e)
        return self._link is not None

    def is_open(self) -> bool:
        """O app está aberto na tela do jogo?"""
        now = time.monotonic()
        if not self._connect(now):
            return False
        if self._link.beat_changed():
            self._last_beat = now
        return now - self._last_beat < BEAT_TIMEOUT_S

    def publish(self, on_track: bool, delta, reference: str,
                mine: Dict[str, tuple], theirs: Dict[str, tuple],
                behind_s: float, ahead_s: float):
        """`mine` e `theirs` no formato de `ui.overlay.PedalTrace.window`."""
        if self._link is None:
            return
        lines = {}
        for prefix, channels in (("", mine), ("ref_", theirs)):
            for ch, (xs, ys) in (channels or {}).items():
                lines[prefix + ch] = simplify(xs, ys, -behind_s, ahead_s)
        self._link.publish(link.Frame(on_track, delta, behind_s, ahead_s,
                                      reference, lines))

    def close(self):
        if self._link is not None:
            self._link.close()
            self._link = None


def build_package(folder: str) -> str:
    """
    Monta em `folder` o zip do app e devolve o caminho dele.

    Montado na hora, e não guardado pronto no projeto: assim ele sai sempre do
    código que está rodando, e os dois lados falam a mesma língua.
    """
    source = os.path.join(get_base_dir(), "ingame")
    files = {}
    for root, dirs, names in os.walk(source):
        dirs[:] = sorted(d for d in dirs if d != "__pycache__")
        for name in sorted(names):
            full = os.path.join(root, name)
            # settings.ini é de quem instalou: no zip, uma atualização pelo
            # Content Manager apagaria o tamanho escolhido
            if name != "settings.ini":
                files[os.path.relpath(full, source).replace(os.sep, "/")] = full
    if APP_FOLDER + "/ApexView.py" not in files:
        raise FileNotFoundError(f"A pasta do app não está completa: {source}")
    files[APP_FOLDER + "/apexview_link.py"] = os.path.abspath(link.__file__)

    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, PACKAGE_NAME)
    tmp = path + ".tmp"
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as z:
        for arcname, full in sorted(files.items()):
            z.write(full, arcname)
    os.replace(tmp, path)
    return path
