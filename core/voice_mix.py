"""
core/voice_mix.py — Mesa de som do engenheiro
==============================================

O engenheiro fala de muita coisa: dica antes da curva, veredito depois,
balanço da volta, ABS, tração, bandeira, combustível, pneu, ritmo. Nem tudo
interessa ao mesmo piloto na mesma sessão — quem está aprendendo a pista quer
o coach de curva no ouvido e não quer saber de consumo; quem está em corrida
quer bandeira e combustível e não quer aula de ponto de freada.

Este módulo agrupa os recados em CANAIS e guarda o volume de cada um. É o
mesmo princípio de uma mesa de som: cada fonte tem o seu fader, e quem mistura
é você.

De fábrica, só fala o que tem LUGAR e CONSEQUÊNCIA: as curvas, o carro e as
bandeiras. Vício de pedal, ABS, setor e clima nascem mudos: são verdade sobre a
volta inteira, e no ouvido viram conversa de fundo que não diz onde mexer.
Estão todos no painel, e o fader deles está ali para quem quiser ouvir.

O que o mixer NÃO faz
---------------------
Ele mexe só na VOZ. O painel de texto continua mostrando tudo, sempre — um
canal no zero silencia a fala daquele assunto, não apaga a informação. É
deliberado: silenciar um aviso é escolher não ser interrompido, não escolher
ficar sem o dado.

Nada aqui depende de PyQt nem do sintetizador: é só classificação e números.
"""

from __future__ import annotations

import dataclasses
from typing import Dict, List, Optional

#: Volume de um canal vai de 0 (mudo) a 100 (cheio).
VOLUME_MIN = 0
VOLUME_MAX = 100


@dataclasses.dataclass(frozen=True)
class Channel:
    """Um canal da mesa: um assunto do engenheiro."""
    id: str
    label: str
    #: Uma linha explicando o que cai neste canal, para a interface.
    hint: str
    #: Prefixos de `Advice.key` que pertencem a este canal.
    prefixes: tuple
    #: Frase de exemplo, para o botão "ouvir" da mesa.
    sample: str
    #: Volume de fábrica. Zero = só no painel, até o piloto subir o fader.
    default: int = VOLUME_MAX


#: Os canais, na ordem em que aparecem na mesa — do que fala DURANTE a curva
#: ao que fala sobre a sessão inteira.
#:
#: A ordem importa: quem abre a mesa procura primeiro o assunto que o está
#: incomodando, e o que incomoda é sempre o que fala mais perto da pilotagem.
CHANNELS: List[Channel] = [
    Channel(
        id="coach_cue",
        label="Dica antes da curva",
        hint="Na reta, antes da freada: o que corrigir na curva que vem",
        prefixes=("coach_cue:",),
        sample="Curva 7 chegando, atrasa a freada uns 12 metros",
    ),
    Channel(
        id="coach_exit",
        label="Veredito na saída",
        hint="Logo depois da curva: quanto você perdeu ou ganhou nela",
        prefixes=("coach_exit:", "coach_ok:"),
        sample="Perdeu 2 décimos na Curva 5, freou 12 metros antes",
    ),
    Channel(
        id="corner",
        label="Resumo da volta",
        hint="Quando a volta fecha: o tempo dela e as curvas que mais custaram",
        prefixes=("lap:debrief", "corner:", "corner_ok:", "coach_summary"),
        sample=("1 32 e 4, 3 décimos atrás. Perdeu 2 décimos na Curva 5, "
                "freou 12 metros antes"),
    ),
    Channel(
        id="driving",
        label="Pedal, volante e marcha",
        hint="Vícios da volta: repisada, freio largado, subesterço, troca cedo, punta-taco",
        prefixes=("lap:overlap", "lap:brake_", "lap:understeer", "lap:steer_",
                  "lap:shift_", "lap:limiter", "lap:punta_taco"),
        sample="Tá largando o freio de uma vez na freada da Curva 4",
        default=0,
    ),
    Channel(
        id="electronics",
        label="ABS e tração",
        hint="Roda travando na freada, tração cortando na saída",
        prefixes=("lap:abs", "lap:tc", "abs", "tc"),
        sample="Tá travando a roda na freada da Curva 9. Chega mais suave",
        default=0,
    ),
    Channel(
        id="pace",
        label="Tempo, setor e delta",
        hint="Delta no meio da volta, setor que fechou, ritmo e teto teórico",
        prefixes=("lap:sector", "lap:consistencia",
                  "delta", "sector:", "best_lap", "theoretical_ceiling"),
        sample="Perdeu 0,35 no setor 2",
        default=0,
    ),
    Channel(
        id="car",
        label="Carro e consumo",
        hint="Combustível, pneu, freio quente, dano",
        prefixes=("lap:fuel", "fuel", "tyre_", "brake_hot", "damage"),
        sample="Combustível não fecha a corrida, vai precisar economizar",
    ),
    Channel(
        id="track",
        label="Pista e clima",
        hint="Asfalto esquentando, pista verde, vento",
        prefixes=("track_temp", "grip", "wind"),
        sample="O asfalto esfriou 4 graus, o grip mudou",
        default=0,
    ),
    Channel(
        id="flags",
        label="Bandeira e penalidade",
        hint=("Bandeira, penalidade, corte de pista, limitador ligado e última "
              "volta. Baixe por sua conta."),
        prefixes=("flag", "penalty", "cut", "limiter", "last_lap:"),
        sample="Bandeira amarela, reduza o ritmo",
    ),
]

#: Canal usado quando a chave não casa com nenhum prefixo. Existe para um
#: recado novo NUNCA nascer mudo: quem adiciona uma regra no engenheiro e
#: esquece de classificá-la vai ouvi-la, e não passar semanas sem entender por
#: que ela nunca falou. Por isso precisa ser um canal que nasce audível.
DEFAULT_CHANNEL_ID = "corner"

_BY_ID: Dict[str, Channel] = {c.id: c for c in CHANNELS}


def channel_for(advice_key: str) -> Channel:
    """
    O canal de um recado, pela sua chave.

    Casa pelo prefixo MAIS LONGO, não pelo primeiro que servir: "lap:fuel_high"
    tem de cair em "Carro e consumo" (prefixo `lap:fuel`) e não em "Tempo e
    setor" só porque este também lista prefixos que começam com `lap:`.
    """
    chave = (advice_key or "").strip()
    melhor: Optional[Channel] = None
    melhor_tam = -1
    for canal in CHANNELS:
        for prefixo in canal.prefixes:
            if chave.startswith(prefixo) and len(prefixo) > melhor_tam:
                melhor, melhor_tam = canal, len(prefixo)
    return melhor or _BY_ID[DEFAULT_CHANNEL_ID]


@dataclasses.dataclass
class VoiceMix:
    """
    O volume de cada canal, de 0 a 100.

    Canal ausente vale o de fábrica (`Channel.default`): a mesa guarda só o que
    o piloto mexeu.
    """

    levels: Dict[str, int] = dataclasses.field(default_factory=dict)

    # -- consulta ----------------------------------------------------------

    def level(self, channel_id: str) -> int:
        fabrica = _BY_ID[channel_id].default if channel_id in _BY_ID else VOLUME_MAX
        try:
            return max(VOLUME_MIN, min(VOLUME_MAX,
                                       int(self.levels.get(channel_id, fabrica))))
        except (TypeError, ValueError):
            return fabrica

    def set_level(self, channel_id: str, value: int) -> None:
        self.levels[channel_id] = max(VOLUME_MIN, min(VOLUME_MAX, int(value)))

    def is_muted(self, channel_id: str) -> bool:
        return self.level(channel_id) <= VOLUME_MIN

    # -- o que a voz precisa saber ----------------------------------------

    def volume_for(self, advice_key: str, master: int = 100) -> Optional[int]:
        """
        Volume final de um recado, ou None se ele não deve ser falado.

        O canal MULTIPLICA o volume geral em vez de substituí-lo: baixar o
        volume da sessão inteira tem de baixar tudo, e um canal a 50% continua
        sendo "metade do que estiver valendo". E volume geral no zero é mudo,
        como o canal no zero: não é um sussurro a 1%.
        """
        canal = channel_for(advice_key)
        nivel = self.level(canal.id)
        mestre = max(VOLUME_MIN, min(VOLUME_MAX, int(master)))
        if nivel <= VOLUME_MIN or mestre <= VOLUME_MIN:
            return None
        return max(1, round(mestre * nivel / 100.0))

    # -- disco -------------------------------------------------------------

    def to_dict(self) -> dict:
        """Só o que difere da fábrica — mesa no padrão não polui o config."""
        return {cid: v for cid, v in sorted(self.levels.items())
                if cid in _BY_ID and v != _BY_ID[cid].default}

    @classmethod
    def from_dict(cls, data) -> "VoiceMix":
        mix = cls()
        if not isinstance(data, dict):
            return mix
        for cid, valor in data.items():
            if cid not in _BY_ID or isinstance(valor, bool):
                continue
            try:
                mix.set_level(cid, valor)
            except (TypeError, ValueError, OverflowError):
                # Um canal ilegível fica no de fábrica; os outros não podem se
                # perder por causa dele.
                continue
        return mix
