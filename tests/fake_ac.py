# -*- coding: utf-8 -*-
"""
O módulo `ac` do Assetto Corsa, de mentira, para rodar o app do jogo sem o jogo.

Guarda o que cada controle recebeu e o que foi desenhado. As funções são as que
o app usa: chamar outra estoura, que é o certo — a lista de verdade está na
documentação da API, e não na imaginação de quem escreve.
"""
import types


class Game(object):
    def __init__(self):
        self.controls = {}      # id -> {"kind", "text", "visible", ...}
        self.sent = []          # (função, controle, valores), na ordem
        self.quads = []         # (cor, [4 vértices]) do último quadro
        self.logs = []
        self.clicks = {}
        self.renders = {}
        self.kmh = 0.0
        self.fail = None        # exceção que a próxima leitura do carro lança
        self._color = self._vertices = None

    # -- módulos

    def modules(self):
        ac, acsys = types.ModuleType("ac"), types.ModuleType("acsys")
        acsys.GL = types.SimpleNamespace(Lines=0, LineStrip=1, Triangles=2, Quads=3)
        acsys.CS = types.SimpleNamespace(SpeedMS=0, SpeedMPH=1, SpeedKMH=2)
        ac.newApp = lambda name: self._new("app", name)
        ac.addLabel = lambda window, text: self._new("label", text)
        ac.addButton = lambda window, text: self._new("button", text)
        for name in ("setTitle", "setText", "setVisible", "setIconPosition", "setSize",
                     "setPosition", "setFontSize", "setFontColor", "drawBorder",
                     "setBackgroundOpacity"):
            setattr(ac, name, self._setter(name))
        ac.addOnClickedListener = self.clicks.__setitem__
        ac.addRenderCallback = self.renders.__setitem__
        ac.getCarState = self._car
        ac.log = ac.console = self.logs.append
        ac.glColor4f = lambda r, g, b, a: setattr(self, "_color", (r, g, b, a))
        ac.glBegin = self._begin
        ac.glVertex2f = lambda x, y: self._vertices.append((x, y))
        ac.glEnd = self._end
        return {"ac": ac, "acsys": acsys}

    # -- comportamento

    def _new(self, kind, text):
        control = len(self.controls) + 1
        self.controls[control] = {"kind": kind, "setText": (text,), "setVisible": (1,)}
        return control

    def _setter(self, name):
        def call(control, *values):
            self.controls[control][name] = values
            self.sent.append((name, control, values))
            return 1
        return call

    def _car(self, _car, _what):
        if self.fail is not None:
            raise self.fail
        return self.kmh

    def _begin(self, primitive):
        assert primitive == 3 and self._vertices is None, "glBegin sem glEnd"
        self._vertices = []

    def _end(self):
        assert len(self._vertices) % 4 == 0, "quadrilátero incompleto"
        self.quads += [(self._color, self._vertices[i:i + 4])
                       for i in range(0, len(self._vertices), 4)]
        self._vertices = None

    # -- o que os testes usam

    def render(self, delta_t=0.01):
        """Um quadro do jogo, com o app aberto na tela."""
        self.quads, self.sent = [], []
        for callback in self.renders.values():
            callback(delta_t)

    def text(self, kind):
        return [c["setText"][0] for c in self.controls.values() if c["kind"] == kind]

    def visible(self, kind):
        return [bool(c["setVisible"][0]) for c in self.controls.values() if c["kind"] == kind]


def turns_right_way(quad):
    """
    Anti-horário na tela (y para baixo)? No outro sentido o jogo não desenha.
    """
    area = sum(quad[i][0] * quad[(i + 1) % 4][1] - quad[(i + 1) % 4][0] * quad[i][1]
               for i in range(4))
    return area <= 1e-9
