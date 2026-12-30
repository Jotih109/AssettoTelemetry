"""
ui/overlay.py — Mini-overlay sobre o jogo
==========================================

Uma janelinha sem moldura, por cima do jogo, com o que se consegue ler guiando:
o delta e os pedais contra a referência, incluindo o que ela VAI fazer nos
próximos segundos — a freada aparece antes de você chegar nela.

Em três pedaços que não dependem um do outro:

* `PedalTrace` — a conta: recorta a referência e a volta atual em torno do
  carro. Não sabe nada de tela, e serve também ao app de dentro do jogo.
* `OverlayFrame` — o que o dashboard entrega a cada atualização.
* `OverlayWindow` — a janela (posição, trava, transparência) e o desenho, que
  está inteiro em `paint`. Um overlay diferente é outro `paint`.

Limites: o jogo precisa estar em janela ou janela sem borda (em tela cheia
exclusiva nada aparece por cima dele) e não aparece dentro do visor de VR. Quem
não tem esses limites é o app instalado no próprio jogo (`core/game_app.py`).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, List, Optional

import numpy as np
from PyQt5.QtCore import (QLineF, QPoint, QPointF, QRect, QRectF, Qt,
                          pyqtSignal)
from PyQt5.QtGui import QColor, QFont, QPainter, QPen, QPolygonF
from PyQt5.QtWidgets import QApplication, QWidget

from ui import theme as T

#: Segundos já percorridos que continuam à vista
BEHIND_S = 2.0

#: Amostras da volta atual examinadas a cada quadro (3 s a 60 Hz)
TAIL_SAMPLES = 180

#: Intervalo entre os pontos da referência na tela. A 60 Hz haveria quase um
#: ponto por pixel, e desenhar custa por ponto.
REF_STEP_S = 0.05

CHANNELS = ("gas", "brake")


@dataclass
class OverlayFrame:
    """Um instante, já pronto para desenhar."""
    #: Segundos contra a referência; None = não há referência
    delta: Optional[float] = None
    #: "Ana 1:32.450", ou só o tempo
    reference: str = ""
    #: `{"gas": (x, y), "brake": (x, y)}`: x em segundos a partir do carro
    #: (negativo = já passou), y de 0 a 1. A referência pode passar um pouco das
    #: bordas; quem desenha corta.
    mine: Dict[str, tuple] = None
    theirs: Dict[str, tuple] = None


class PedalTrace:
    """
    Pedais da referência e da volta atual no mesmo trecho de pista.

    O eixo é o TEMPO DA REFERÊNCIA contado a partir de onde o carro está. As
    duas voltas são casadas por distância, e não pelo relógio: quem está 2 s
    atrás precisa ver o ponto de freada da curva à frente, e não onde a outra
    volta estava 2 s atrás.
    """

    def __init__(self):
        self._source = None
        self._ref: Optional[Dict[str, np.ndarray]] = None
        self._step = 1

    def _reference(self, telemetry: dict) -> Optional[Dict[str, np.ndarray]]:
        """Referência em numpy, convertida só quando ela troca."""
        if telemetry is self._source:
            return self._ref
        self._source = telemetry
        self._ref = None
        dist = np.asarray(telemetry.get("distance") or [], dtype=float)
        times = np.asarray(telemetry.get("times") or [], dtype=float)
        n = len(times)
        if n < 2 or len(dist) != n or times[-1] <= times[0]:
            return None
        ref = {"distance": np.maximum.accumulate(dist),
               "times": np.maximum.accumulate(times)}
        self._step = max(1, int(round(REF_STEP_S * (n - 1) / (times[-1] - times[0]))))
        for ch in CHANNELS:
            values = telemetry.get(ch) or []
            ref[ch] = (np.asarray(values, dtype=float) if len(values) == n
                       else np.zeros(n))
        self._ref = ref
        return ref

    def window(self, reference: dict, current: dict, distance: float,
               ahead_s: float) -> tuple:
        """`(minha, dela)` no formato de `OverlayFrame`. Vazio onde não há dado."""
        ref = self._reference(reference or {})
        tail = {k: np.asarray((current.get(k) or [])[-TAIL_SAMPLES:], dtype=float)
                for k in ("times", "distance") + CHANNELS}
        n = min((len(v) for v in tail.values()), default=0)
        mine: Dict[str, tuple] = {}
        theirs: Dict[str, tuple] = {}

        if ref is None:
            # Sem referência: só o que você fez, no relógio da própria volta
            if n:
                x = tail["times"][-n:] - tail["times"][-1]
                keep = x >= -BEHIND_S
                mine = {ch: (x[keep], tail[ch][-n:][keep]) for ch in CHANNELS}
            return mine, theirs

        here = float(np.interp(distance, ref["distance"], ref["times"]))
        if n:
            x = np.interp(tail["distance"][-n:], ref["distance"], ref["times"]) - here
            keep = (x >= -BEHIND_S) & (x <= 0.0)
            mine = {ch: (x[keep], tail[ch][-n:][keep]) for ch in CHANNELS}

        # A volta emenda nela mesma: na reta dos boxes, a freada da curva 1 está
        # à frente do carro, mas no COMEÇO da referência.
        times = ref["times"]
        lap = float(times[-1] - times[0])
        # Os pontos escolhidos são sempre os mesmos da volta (múltiplos de
        # `pair`), e não os primeiros da janela: senão o pontilhado tremeria
        pair = 2 * self._step
        pieces = []
        for shift in (-lap, 0.0, lap):
            x = times + shift - here
            # Um ponto antes da borda: começando depois dela, a ponta esquerda
            # da linha tremeria de um quadro para o outro
            lo = max(0, int(np.searchsorted(x, -BEHIND_S)) - 1)
            hi = int(np.searchsorted(x, ahead_s, side="right"))
            if hi > lo and x[-1] > -BEHIND_S:
                part = slice(lo - lo % pair, hi + pair, self._step)
                pieces.append((x[part], part))
        if pieces:
            xs = np.concatenate([x for x, _ in pieces])
            theirs = {ch: (xs, np.concatenate([ref[ch][s] for _, s in pieces]))
                      for ch in CHANNELS}
        return mine, theirs


class OverlayWindow(QWidget):
    """
    A janela sobre o jogo.

    Destravada, ela aparece sempre e dá para arrastar e redimensionar. Travada,
    o clique atravessa para o jogo e ela só aparece com o carro na pista. Como
    travada ela não recebe clique, quem destrava é o botão do dashboard.
    """

    DEFAULT_SIZE = (420, 130)
    MIN_SIZE = (240, 80)
    GRIP = 18       # canto que redimensiona

    #: [x, y, largura, altura] depois de arrastar ou redimensionar
    sig_geometry = pyqtSignal(list)
    #: Pedido de travar (duplo clique)
    sig_locked = pyqtSignal(bool)

    def __init__(self, geometry: List[int] = None, locked: bool = False,
                 ahead_s: float = 4.0):
        # Sem janela mãe de propósito: filha do dashboard, ela sumiria junto
        # quando o piloto o minimizasse para jogar.
        super().__init__(None, Qt.Tool | Qt.FramelessWindowHint
                         | Qt.WindowStaysOnTopHint | Qt.WindowDoesNotAcceptFocus)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setWindowTitle("ApexView — overlay")
        self.setMinimumSize(*self.MIN_SIZE)
        self.ahead_s = max(1.0, float(ahead_s))
        self.frame = OverlayFrame()
        self.locked = False
        self._on_track = False
        self._enabled = False
        self._drag = None       # (onde clicou, geometria, redimensionando?)
        self.setGeometry(self._usable(geometry))
        self.set_locked(locked)

    # -- posição -------------------------------------------------------------

    def _usable(self, geometry) -> QRect:
        """
        A geometria salva, se ainda estiver em alguma tela.

        O overlay largado num segundo monitor que foi desligado ficaria ligado
        e invisível, sem moldura nem barra de tarefas para trazê-lo de volta.
        """
        screens = [s.availableGeometry() for s in QApplication.screens()]
        try:
            x, y, w, h = (int(v) for v in geometry)
            rect = QRect(x, y, max(w, self.MIN_SIZE[0]), max(h, self.MIN_SIZE[1]))
            visible = [rect.intersected(s) for s in screens]
            if any(v.width() >= 60 and v.height() >= 40 for v in visible):
                return rect
        except (TypeError, ValueError, OverflowError):
            pass
        w, h = self.DEFAULT_SIZE
        screen = screens[0] if screens else QRect(0, 0, 1280, 720)
        return QRect(screen.center().x() - w // 2,
                     screen.top() + screen.height() // 12, w, h)

    def reset_position(self):
        self.setGeometry(self._usable(None))
        self._announce_geometry()

    def _announce_geometry(self):
        g = self.geometry()
        self.sig_geometry.emit([g.x(), g.y(), g.width(), g.height()])

    # -- quando aparece ------------------------------------------------------

    def set_enabled(self, enabled: bool):
        self._enabled = bool(enabled)
        self._sync_visibility()

    def set_on_track(self, on_track: bool):
        if on_track != self._on_track:
            self._on_track = on_track
            self._sync_visibility()

    def set_locked(self, locked: bool):
        self.locked = bool(locked)
        # Trocar a flag recria a janela no Windows, e ela volta escondida
        self.setWindowFlag(Qt.WindowTransparentForInput, self.locked)
        self.setCursor(Qt.ArrowCursor if self.locked else Qt.SizeAllCursor)
        self._sync_visibility()

    def _sync_visibility(self):
        visible = self._enabled and (self._on_track or not self.locked)
        if visible != self.isVisible():
            self.setVisible(visible)

    # -- dados ---------------------------------------------------------------

    def show_frame(self, frame: OverlayFrame):
        self.frame = frame
        self.update()

    # -- mouse (só destravada) -----------------------------------------------

    def _on_grip(self, pos: QPoint) -> bool:
        return (pos.x() >= self.width() - self.GRIP
                and pos.y() >= self.height() - self.GRIP)

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self._drag = (event.globalPos(), self.geometry(), self._on_grip(event.pos()))

    def mouseMoveEvent(self, event):
        if self._drag is None:
            return
        start, rect, resizing = self._drag
        d = event.globalPos() - start
        if resizing:
            self.resize(max(self.MIN_SIZE[0], rect.width() + d.x()),
                        max(self.MIN_SIZE[1], rect.height() + d.y()))
        else:
            self.move(rect.topLeft() + d)

    def mouseReleaseEvent(self, _event):
        if self._drag is not None:
            self._drag = None
            self._announce_geometry()

    def mouseDoubleClickEvent(self, _event):
        self._drag = None
        self.sig_locked.emit(True)

    # -- desenho -------------------------------------------------------------

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        self.paint(painter, QRectF(self.rect()))
        painter.end()

    def paint(self, p: QPainter, area: QRectF):
        """Tudo o que aparece. Trocar o overlay é trocar daqui para baixo."""
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(8, 11, 13, 185))
        p.drawRoundedRect(area, 6, 6)

        m = max(6.0, area.height() * 0.06)
        inner = area.adjusted(m, m, -m, -m)
        top = inner.height() * 0.38
        self._paint_delta(p, QRectF(inner.left(), inner.top(), inner.width(), top))
        self._paint_pedals(p, QRectF(inner.left(), inner.top() + top + m / 2,
                                     inner.width(), inner.height() - top - m / 2))
        if not self.locked:
            self._paint_edit_hint(p, area)

    @staticmethod
    def _font(family: str, pixels: float, bold: bool = True) -> QFont:
        f = QFont(family)
        f.setPixelSize(max(9, int(pixels)))
        f.setBold(bold)
        return f

    def _paint_delta(self, p: QPainter, r: QRectF):
        """Número grande e uma barra que cresce para o lado de quem ganha."""
        delta = self.frame.delta
        color = QColor(T.TXT_LABEL)
        if delta is not None:
            color = QColor(T.CH_THROTTLE if delta < 0 else T.BAD)
        text = "--.--" if delta is None else f"{delta:+.2f}"

        bar_h = max(3.0, r.height() * 0.12)
        line = QRectF(r.left(), r.top(), r.width(), r.height() - bar_h - 2)
        p.setPen(color)
        p.setFont(self._font(T.FONT_MONO, line.height() * 0.95))
        p.drawText(line, Qt.AlignHCenter | Qt.AlignVCenter, text)
        if self.frame.reference:
            p.setPen(QColor(T.TXT_LABEL))
            p.setFont(self._font(T.FONT_UI, line.height() * 0.36, bold=False))
            p.drawText(line, Qt.AlignRight | Qt.AlignTop, self.frame.reference)

        bar = QRectF(r.left(), r.bottom() - bar_h, r.width(), bar_h)
        p.fillRect(bar, QColor(255, 255, 255, 28))
        if delta is not None:
            half = bar.width() / 2.0
            size = min(1.0, abs(delta)) * half      # cheia com 1 s de diferença
            left = bar.center().x() - (0.0 if delta < 0 else size)
            p.fillRect(QRectF(left, bar.top(), size, bar.height()), color)

    def _paint_pedals(self, p: QPainter, r: QRectF):
        """Você em linha cheia, a referência pontilhada, com o que vem à frente."""
        span = BEHIND_S + self.ahead_s
        here = r.left() + r.width() * BEHIND_S / span
        p.fillRect(r, QColor(255, 255, 255, 12))
        p.save()
        p.setClipRect(r)

        def points(data) -> QPolygonF:
            xs, ys = data
            px = here + np.asarray(xs) * (r.width() / span)
            py = r.bottom() - np.clip(ys, 0.0, 1.0) * r.height()
            return QPolygonF([QPointF(a, b) for a, b in zip(px.tolist(), py.tolist())])

        theirs, mine = self.frame.theirs or {}, self.frame.mine or {}
        for ch, name in (("gas", T.CH_THROTTLE), ("brake", T.CH_BRAKE)):
            if ch in theirs and len(theirs[ch][0]) > 1:
                line = points(theirs[ch])
                if ch == "brake":
                    # A freada que vem é o que mais interessa: preenchida, dá
                    # para vê-la chegando sem tirar os olhos da pista
                    fill = QColor(name)
                    fill.setAlpha(70)
                    p.setPen(Qt.NoPen)
                    p.setBrush(fill)
                    p.drawPolygon(QPolygonF([QPointF(line.first().x(), r.bottom())])
                                  + line
                                  + QPolygonF([QPointF(line.last().x(), r.bottom())]))
                # Trecho sim, trecho não. O pontilhado do próprio Qt sai igual e
                # custa cinco vezes mais, a cada quadro, com o jogo rodando
                p.setPen(QPen(QColor(name), 1.6))
                p.drawLines([QLineF(line[i], line[i + 1])
                             for i in range(0, line.count() - 1, 2)])
            if ch in mine and len(mine[ch][0]) > 1:
                p.setBrush(Qt.NoBrush)
                p.setPen(QPen(QColor(name), 2.0))
                p.drawPolyline(points(mine[ch]))
        p.restore()

        p.setPen(QPen(QColor(255, 255, 255, 200), 1.2))
        p.drawLine(QPointF(here, r.top()), QPointF(here, r.bottom()))

    def _paint_edit_hint(self, p: QPainter, area: QRectF):
        """Moldura e instruções enquanto dá para arrastar."""
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(QColor(T.WARN), 1.5, Qt.DashLine))
        p.drawRoundedRect(area.adjusted(1, 1, -1, -1), 6, 6)
        c = area.bottomRight()
        for i in (5, 9, 13):
            p.drawLine(QPointF(c.x() - i, c.y() - 3), QPointF(c.x() - 3, c.y() - i))
        p.setPen(QColor(T.WARN))
        p.setFont(self._font(T.FONT_UI, max(10.0, area.height() * 0.085)))
        p.drawText(area.adjusted(10, 0, -20, -5), Qt.AlignLeft | Qt.AlignBottom,
                   "Arraste · canto redimensiona · duplo clique trava")
