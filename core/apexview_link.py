# -*- coding: utf-8 -*-
"""
core/apexview_link.py — A conversa entre o ApexView e o app de dentro do jogo
=============================================================================

Um bloco de memória compartilhada do Windows, como os que o próprio Assetto
Corsa publica. O ApexView escreve o quadro pronto para desenhar; o app do jogo
(`ingame/apps/python/ApexView`) lê e desenha.

ESTE ARQUIVO RODA NOS DOIS LADOS: uma cópia dele vai no zip que se instala pelo
Content Manager (`core/game_app.py`). Lá dentro o Python é o 3.3 embutido no
jogo, sem numpy, sem `ctypes` e sem `socket` — daí a memória compartilhada pelo
`mmap`, que vem embutido, e a ausência de f-strings e anotações.

Layout (little-endian):

    0   uint32   sequência: ímpar enquanto o ApexView está escrevendo
    4   uint32   batida: o app do jogo soma 1 a cada quadro que desenha
    8   _HEAD    situação, delta, janela de tempo, nome da referência, contagens
    ..  float32  pontos das linhas, x e y alternados, na ordem de `LINES`

A batida existe para o ApexView só fazer a conta quando há alguém olhando.
"""

import mmap
import struct

#: Mudou o layout, muda o nome: um app antigo no jogo passa a não achar o
#: ApexView, em vez de desenhar lixo.
BLOCK_NAME = "ApexViewOverlay.v1"
BLOCK_SIZE = 8192

#: Linhas do gráfico. x em segundos a partir do carro, y de 0 a 1.
LINES = ("ref_gas", "ref_brake", "gas", "brake")
MAX_POINTS = 200

ON_TRACK, HAS_DELTA = 1, 2

_U32 = struct.Struct("<I")
_HEAD = struct.Struct("<Ifff64s4I")
_SEQ_AT, _BEAT_AT, _HEAD_AT = 0, 4, 8
_POINTS_AT = _HEAD_AT + _HEAD.size


class Frame(object):
    """Um instante pronto para desenhar."""

    def __init__(self, on_track=False, delta=None, behind=2.0, ahead=4.0,
                 reference="", lines=None):
        self.on_track = on_track
        #: Segundos contra a referência; None = não há referência
        self.delta = delta
        #: Segundos à esquerda e à direita do carro
        self.behind = behind
        self.ahead = ahead
        self.reference = reference
        #: `{nome em LINES: (x0, y0, x1, y1, ...)}`
        self.lines = lines or {}


def _open():
    # Abre ou cria: os dois lados fazem igual, então tanto faz quem chega antes
    return mmap.mmap(-1, BLOCK_SIZE, BLOCK_NAME)


class Publisher(object):
    """Lado do ApexView."""

    def __init__(self):
        self._block = _open()
        self._beat = self._read(_BEAT_AT)

    def _read(self, at):
        return _U32.unpack_from(self._block, at)[0]

    def beat_changed(self):
        """O app do jogo desenhou desde a última pergunta?"""
        beat = self._read(_BEAT_AT)
        changed = beat != self._beat
        self._beat = beat
        return changed

    def publish(self, frame):
        counts, points = [], []
        for name in LINES:
            line = tuple(frame.lines.get(name) or ())[:2 * MAX_POINTS]
            counts.append(len(line) // 2)
            points.extend(line[:2 * counts[-1]])
        flags = ((ON_TRACK if frame.on_track else 0)
                 | (HAS_DELTA if frame.delta is not None else 0))
        # Corta em caractere inteiro: meio "ã" no fim estouraria na leitura
        name = frame.reference.encode("utf-8")[:64].decode("utf-8", "ignore")
        head = _HEAD.pack(flags, frame.delta or 0.0, frame.behind, frame.ahead,
                          name.encode("utf-8"), *counts)
        body = struct.pack("<%df" % len(points), *points)

        # `| 1`: se um ApexView anterior morreu no meio da escrita, a sequência
        # ficou ímpar, e somar 1 a deixaria par durante a nossa
        writing = (self._read(_SEQ_AT) | 1) & 0xFFFFFFFF
        _U32.pack_into(self._block, _SEQ_AT, writing)
        self._block[_HEAD_AT:_HEAD_AT + len(head)] = head
        self._block[_POINTS_AT:_POINTS_AT + len(body)] = body
        _U32.pack_into(self._block, _SEQ_AT, (writing + 1) & 0xFFFFFFFF)

    def close(self):
        self._block.close()


class Reader(object):
    """Lado do jogo."""

    def __init__(self):
        self._block = _open()
        self._seq = _U32.unpack_from(self._block, _SEQ_AT)[0]

    def beat(self):
        """Avisa o ApexView de que o app está na tela."""
        beat = _U32.unpack_from(self._block, _BEAT_AT)[0]
        _U32.pack_into(self._block, _BEAT_AT, (beat + 1) & 0xFFFFFFFF)

    def read(self):
        """O quadro novo, ou None se nada mudou desde a última leitura."""
        seq = _U32.unpack_from(self._block, _SEQ_AT)[0]
        if seq == self._seq or seq & 1:
            return None
        raw = self._block[:BLOCK_SIZE]
        if _U32.unpack_from(self._block, _SEQ_AT)[0] != seq:
            return None         # o ApexView escreveu durante a cópia: no próximo
        self._seq = seq

        head = _HEAD.unpack_from(raw, _HEAD_AT)
        flags, delta, behind, ahead, name = head[:5]
        lines, at = {}, _POINTS_AT
        for line, count in zip(LINES, head[5:]):
            size = 2 * min(count, MAX_POINTS)
            lines[line] = struct.unpack_from("<%df" % size, raw, at)
            at += 4 * size
        return Frame(bool(flags & ON_TRACK), delta if flags & HAS_DELTA else None,
                     behind, ahead, name.rstrip(b"\0").decode("utf-8", "ignore"), lines)

    def close(self):
        self._block.close()
