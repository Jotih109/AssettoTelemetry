# -*- coding: utf-8 -*-
"""
ApexView dentro do Assetto Corsa: delta e pedais contra a volta de referência.

Só desenha. A conta é do ApexView, aberto no mesmo PC, que entrega cada quadro
pronto pela memória compartilhada (`apexview_link.py`, copiado para cá na hora
de montar o zip).

Roda no Python 3.3 embutido no jogo: nada de f-string, anotação ou pacote de
fora. Tudo acontece em `on_render`, que o jogo só chama com o app na tela;
fechado, ele não custa nada.
"""

import configparser
import math
import os
import sys
import traceback

import ac
import acsys

APP_DIR = os.path.dirname(os.path.abspath(__file__))
if APP_DIR not in sys.path:
    sys.path.insert(0, APP_DIR)

import apexview_link as link

BASE_W, BASE_H = 420.0, 130.0
MARGIN = 8.0

SCALE_MIN, SCALE_MAX, SCALE_STEP = 60, 250, 10

#: Sem quadro novo por este tempo, o ApexView foi fechado ou travou
STALE_S = 1.0

#: Abaixo disto o carro está parado, e os botões de tamanho aparecem
STOPPED_KMH = 5.0

GAS = (0.24, 0.86, 0.52)
BRAKE = (1.0, 0.30, 0.30)
GRAY = (0.65, 0.71, 0.76)

#: Quadriláteros por glBegin. O limite do jogo não é documentado.
BATCH = 64


# -- geometria ---------------------------------------------------------------
# O jogo só desenha o quadrilátero cujos vértices giram no sentido anti-horário
# NA TELA (cima, baixo, baixo, cima). No outro sentido ele some, sem erro.

def line_quads(points, half):
    """Linha grossa: um quadrilátero por trecho."""
    out = []
    for (x0, y0), (x1, y1) in zip(points, points[1:]):
        size = math.hypot(x1 - x0, y1 - y0)
        if size > 0.0:
            nx, ny = -(y1 - y0) / size * half, (x1 - x0) / size * half
            out += [(x0 - nx, y0 - ny), (x0 + nx, y0 + ny),
                    (x1 + nx, y1 + ny), (x1 - nx, y1 - ny)]
    return out


def area_quads(points, base):
    """Preenchimento entre a linha e `base`."""
    out = []
    for (x0, y0), (x1, y1) in zip(points, points[1:]):
        if y0 < base or y1 < base:
            out += [(x0, y0), (x0, base), (x1, base), (x1, y1)]
    return out


def rect(x, y, w, h):
    return [(x, y), (x, y + h), (x + w, y + h), (x + w, y)]


# -- preferências ------------------------------------------------------------

def _clamp(value, low, high):
    return max(low, min(high, value))


def load_settings():
    ini = configparser.ConfigParser(inline_comment_prefixes=(";",), strict=False)
    for name in ("settings_defaults.ini", "settings.ini"):
        try:
            # utf-8-sig: o Bloco de Notas e o Content Manager podem pôr BOM
            with open(os.path.join(APP_DIR, name), encoding="utf-8-sig") as f:
                ini.read_file(f)
        except (IOError, OSError, UnicodeDecodeError, configparser.Error):
            pass

    def number(key, default, low, high):
        try:
            return int(_clamp(float(ini.get("OVERLAY", key)), low, high))
        except (ValueError, OverflowError, configparser.Error):
            return default

    return (number("SCALE", 100, SCALE_MIN, SCALE_MAX),
            number("BACKGROUND", 70, 0, 100))


def save_settings(scale, background):
    try:
        with open(os.path.join(APP_DIR, "settings.ini"), "w") as f:
            f.write("[OVERLAY]\nSCALE=%d\nBACKGROUND=%d\n" % (scale, background))
    except (IOError, OSError) as e:
        ac.log("ApexView: nao deu para salvar o tamanho: %s" % e)


# -- o app -------------------------------------------------------------------

class Overlay(object):

    def __init__(self):
        # O Content Manager acha o ícone procurando este texto no arquivo
        self.window = ac.newApp("ApexView")
        ac.setTitle(self.window, "")
        ac.setIconPosition(self.window, 0, -10000)
        ac.drawBorder(self.window, 0)
        ac.setBackgroundOpacity(self.window, 0)

        self.lbl_delta = ac.addLabel(self.window, "")
        self.lbl_reference = ac.addLabel(self.window, "")
        ac.setFontColor(self.lbl_reference, GRAY[0], GRAY[1], GRAY[2], 1)
        self.buttons = [ac.addButton(self.window, "-"), ac.addButton(self.window, "+")]
        self._shown = {}        # último valor mandado a cada controle

        self.scale, self.background = load_settings()
        self.frame = None
        self.age = 0.0          # segundos desde o último quadro
        self.batches = []       # [(r, g, b, a, vértices)]
        self.layout()

        # Por último: sem o bloco, o jogo ainda tem uma janela com o aviso
        self.link = None
        try:
            self.link = link.Reader()
        except (OSError, ValueError) as e:
            ac.log("ApexView: sem memoria compartilhada: %s" % e)

    # -- tamanho

    def layout(self):
        """Posições e fontes na escala atual. Texto sempre alinhado à esquerda."""
        s = self.scale / 100.0
        self.w, self.h = BASE_W * s, BASE_H * s
        ac.setSize(self.window, int(self.w), int(self.h))
        m = MARGIN * s
        inner = self.h - 2 * m
        self.top = inner * 0.38
        self.bar = (m, m + self.top - 5 * s, self.w - 2 * m, 4 * s)
        self.graph = (m, m + self.top + m / 2, self.w - 2 * m, inner - self.top - m / 2)

        big = self.top - 6 * s
        ac.setPosition(self.lbl_delta, m, m - 3 * s)
        ac.setFontSize(self.lbl_delta, big)
        ac.setPosition(self.lbl_reference, m + big * 3.6, m + big * 0.42)
        ac.setFontSize(self.lbl_reference, 15 * s)
        side = int(22 * s)
        for i, button in enumerate(self.buttons):
            ac.setSize(button, side, side)
            ac.setFontSize(button, 15 * s)
            ac.setPosition(button, self.w - m - (2 - i) * (side + 2 * s), m)
        self.build()

    def resize(self, step):
        self.scale = int(_clamp(self.scale + step, SCALE_MIN, SCALE_MAX))
        self.layout()
        save_settings(self.scale, self.background)

    # -- conteúdo

    def _show(self, control, setter, *value):
        """Só chama o jogo quando o valor mudou."""
        key = (control, setter)
        if self._shown.get(key) != value:
            self._shown[key] = value
            setter(control, *value)

    def update_text(self):
        frame = self.frame
        color = GRAY
        if frame is None:
            delta, reference = "--.--", "esperando o ApexView no PC"
        else:
            delta, reference = "--.--", frame.reference
            if frame.delta is not None:
                delta = "%+.2f" % _clamp(frame.delta, -99.99, 99.99)
                color = GAS if frame.delta < 0 else BRAKE
        self._show(self.lbl_delta, ac.setText, delta)
        self._show(self.lbl_delta, ac.setFontColor, color[0], color[1], color[2], 1)
        self._show(self.lbl_reference, ac.setText, reference)

    def build(self):
        """Refaz a lista de desenho. Só quando há quadro novo ou outro tamanho."""
        s = self.scale / 100.0
        gx, gy, gw, gh = self.graph
        bx, by, bw, bh = self.bar
        out = [((0.03, 0.04, 0.05, self.background / 100.0), rect(0, 0, self.w, self.h)),
               ((1, 1, 1, 0.05), rect(gx, gy, gw, gh)),
               ((1, 1, 1, 0.12), rect(bx, by, bw, bh))]

        frame = self.frame
        if frame is not None:
            if frame.delta is not None:
                # Cresce para a direita quando você ganha; cheia com 1 s
                size = min(1.0, abs(frame.delta)) * bw / 2
                left = bx + bw / 2 - (0 if frame.delta < 0 else size)
                color = GAS if frame.delta < 0 else BRAKE
                out.append((color + (1.0,), rect(left, by, size, bh)))

            span = max(0.1, frame.behind + frame.ahead)
            here = gx + gw * frame.behind / span
            base = gy + gh
            # No box e no replay as linhas são da última passada: apagadas
            fade = 1.0 if frame.on_track else 0.35

            def on_screen(name):
                line = frame.lines.get(name) or ()
                return [(here + x * gw / span, base - y * gh)
                        for x, y in zip(line[::2], line[1::2])]

            # A referência fina e transparente, você por cima em linha cheia. A
            # freada dela é preenchida: é o que se quer ver chegando
            ref_brake = on_screen("ref_brake")
            out.append((BRAKE + (0.30 * fade,), area_quads(ref_brake, base)))
            out.append((GAS + (0.55 * fade,), line_quads(on_screen("ref_gas"), 0.7 * s)))
            out.append((BRAKE + (0.75 * fade,), line_quads(ref_brake, 0.7 * s)))
            out.append((GAS + (fade,), line_quads(on_screen("gas"), 1.2 * s)))
            out.append((BRAKE + (fade,), line_quads(on_screen("brake"), 1.2 * s)))
            out.append(((1, 1, 1, 0.8 * fade), rect(here - 0.6 * s, gy, 1.2 * s, gh)))

        self.batches = [(color, vertices[i:i + 4 * BATCH]) for color, vertices in out
                        for i in range(0, len(vertices), 4 * BATCH)]

    # -- a cada quadro do jogo

    def render(self, delta_t):
        # Arrastar a janela devolve o fundo do jogo: tem que ser a cada quadro
        ac.setBackgroundOpacity(self.window, 0)

        new = None
        if self.link is not None:
            self.link.beat()
            new = self.link.read()
        self.age = 0.0 if new is not None else self.age + delta_t
        if new is not None or (self.frame is not None and self.age > STALE_S):
            self.frame = new
            self.build()
        self.update_text()

        stopped = 1 if ac.getCarState(0, acsys.CS.SpeedKMH) < STOPPED_KMH else 0
        for button in self.buttons:
            self._show(button, ac.setVisible, stopped)

        vertex = ac.glVertex2f
        for color, vertices in self.batches:
            ac.glColor4f(*color)
            ac.glBegin(acsys.GL.Quads)
            for x, y in vertices:
                vertex(x, y)
            ac.glEnd()
        ac.glColor4f(1, 1, 1, 1)


overlay = None


def on_render(delta_t):
    global overlay
    if overlay is None:
        return
    try:
        overlay.render(delta_t)
    except Exception:
        # Uma vez só: o mesmo erro a cada quadro encheria o log e pesaria no jogo
        ac.log("ApexView parou: " + traceback.format_exc())
        ac.console("ApexView parou por um erro; veja o py_log.txt")
        overlay = None


def on_smaller(*_args):
    if overlay is not None:
        overlay.resize(-SCALE_STEP)


def on_bigger(*_args):
    if overlay is not None:
        overlay.resize(SCALE_STEP)


def acMain(ac_version):
    global overlay
    overlay = Overlay()
    ac.addOnClickedListener(overlay.buttons[0], on_smaller)
    ac.addOnClickedListener(overlay.buttons[1], on_bigger)
    ac.addRenderCallback(overlay.window, on_render)
    return "ApexView"
