"""
core/live_coach.py — Coach de curva, com o carro andando
=========================================================

O engenheiro de pista ([core/race_engineer.py](core/race_engineer.py)) já dizia
onde o tempo tinha ido embora — mas só no fim da volta, quando o piloto já
tinha errado a mesma curva de novo. Este módulo fecha esse laço: ele fala
**antes** e **logo depois** de cada curva, enquanto dá para fazer alguma coisa
a respeito.

Dois momentos, e só dois:

* **Na aproximação** (~2 s antes da freada, na reta): uma dica curta e única,
  tirada do que o piloto vem repetindo NAQUELA curva nas últimas voltas.
  *"Ferradura, atrasa a freada uns 10 metros."* Chega com tempo de ser
  executada, e some — não é repetida na mesma volta.

* **Na saída** (~25 m depois do fim da curva): o veredito do que acabou de
  acontecer, medido nesta volta contra a referência. *"Perdeu 2 décimos na
  Curva 4, freou 12 metros antes."* A sensação ainda está fresca no volante; no
  fim da volta já não está. No treino, toda curva em que se perdeu tempo recebe
  o seu; em curvas coladas, na primeira reta em que a frase couber.

O que este módulo NÃO faz, de propósito:

* **Não fala entre a freada e a saída.** Da entrada ao ápice o piloto está
  ocupado; voz nessa janela atrapalha em vez de ajudar. Todo recado sai na
  reta anterior ou depois que o carro já está reto de novo.
* **Não dá ordem sobre toda curva.** Na aproximação, só as três em que o piloto
  mais perde, e só depois de ver o padrão se repetir — opinar sobre uma volta
  só é chute.
* **Não fala igual em toda sessão.** Em treino ele conversa; na classificação
  só na volta lançada; na corrida quase cala a boca, porque quem está brigando
  por posição não quer aula de ponto de freada.

As medidas vêm de `core/corner_analysis.py` e o porquê, de
`core/corner_diagnosis.py`; aqui só mora a decisão de QUANDO abrir a boca.
"""

from __future__ import annotations

import dataclasses
from typing import Dict, List, Optional

from core import corner_analysis as ca
from core import corner_diagnosis as cd
from core.race_engineer import Advice, ATTENTION, INFO


# ---------------------------------------------------------------------------
# Quando falar
# ---------------------------------------------------------------------------

#: Antecedência PREFERIDA da dica, em segundos até a freada. O gatilho é por
#: TEMPO, não por distância: saindo de uma curva lenta, 250 m de sobra são
#: sete segundos — o piloto ouve "Ferradura chegando" e passa por outra curva
#: antes de chegar nela. Por tempo, a dica cai sempre no mesmo lugar da
#: cabeça dele, seja numa reta longa ou saindo de uma segunda marcha.
#:
#: É o piso: frase comprida sai mais cedo, para terminar antes da freada
#: (ver `speech_s`).
APPROACH_PREFERRED_LEAD_S = 3.0
#: Ritmo da voz no ajuste padrão, em palavras por segundo (as "vinte palavras
#: em cinco segundos" de core/voice.py).
SPEECH_WORDS_PER_S = 4.0
#: Antecedência MÍNIMA. Abaixo disto o piloto ouve a frase enquanto já está
#: freando, e a dica vira atrapalho.
APPROACH_LEAD_S = 1.2
#: ...e nunca a menos disto em metros, por mais devagar que o carro esteja.
APPROACH_MIN_M = 45.0
#: Nem cedo demais — o piloto esquece antes de chegar.
#: A janela vai de APPROACH_MAX_M até a antecedência mínima, e a dica sai no
#: PRIMEIRO instante livre dentro dela. Numa pista de curvas coladas — a
#: Ferradura logo depois da Descida do Lago, aqui — a janela "ideal" cai
#: inteira dentro da curva anterior, onde o coach fica calado de propósito.
#: Com a janela larga ele aproveita a brecha que existir; com a janela
#: estreita, a dica saía colada na freada, sem tempo de ser usada.
APPROACH_MAX_M = 320.0
#: Metros depois do fim da curva em que o veredito de saída é dito. O carro já
#: está reto e acelerando; é a primeira janela livre depois do ápice.
EXIT_FEEDBACK_M = 25.0
#: Largura da janela de disparo, para o recado não se perder entre dois quadros.
TRIGGER_WINDOW_M = 140.0

#: Perda média na curva que justifica gastar uma dica com ela (s).
MIN_COACH_LOSS_S = 0.08
#: Quantas voltas medidas antes de opinar sobre uma curva. Com uma só, o que
#: parece vício é só uma volta ruim.
MIN_SAMPLES = 2
#: Peso da volta nova na média móvel de cada curva. 0.5 = a última volta pesa
#: metade — o coach acompanha quem está melhorando em vez de cobrar um erro
#: que o piloto já corrigiu.
PROFILE_ALPHA = 0.5

#: Perda na curva que rende veredito na saída (s).
EXIT_LOSS_S = 0.08
#: Ganho que rende elogio na saída (s).
EXIT_GAIN_S = 0.10

#: Intervalo mínimo entre dois recados do coach (s). O engenheiro tem o dele;
#: este é mais curto porque as frases daqui são curtas de propósito.
MIN_GAP_S = 3.0

#: Validade da dica de aproximação (s). Ela vale até a freada e nem um
#: segundo a mais: dita atrasada, o piloto ouve "Ferradura chegando" já dentro
#: da curva seguinte — e freia no lugar errado por causa do coach.
CUE_TTL_S = 3.5
#: Validade do veredito de saída (s). Um pouco mais folgada: "perdeu 2 décimos
#: ali" continua fazendo sentido alguns segundos depois, mas não a volta toda.
EXIT_TTL_S = 6.0

#: Queda de distância que caracteriza volta nova (m).
LAP_RESET_DROP_M = 100.0

#: Perda numa curva acima da qual o coach CALA A BOCA.
#: Dois segundos numa curva não é ponto de freada errado: é rodada, escapada,
#: tráfego ou volta de retorno. O piloto já sabe o que houve, e ouvir "você
#: perdeu dois segundos ali" depois de rodar é a definição de ruído.
MAX_MEANINGFUL_LOSS_S = cd.MAX_TECHNIQUE_LOSS_S

#: Folga entre o fim do veredito e a freada seguinte (s).
EXIT_ROOM_S = 0.5
#: Por quanto tempo um veredito que não coube espera uma reta (s). Em curvas
#: coladas a primeira brecha só vem depois da última: ele diz de que curva está
#: falando, e ainda dá para lembrar o que se fez nela.
VERDICT_KEEP_S = 12.0

#: Um corte de pista estraga a medida da curva em que aconteceu e do trecho
#: logo depois dela (m); as outras curvas da volta continuam valendo.
CUT_MARGIN_M = 60.0


# ---------------------------------------------------------------------------
# Modos de sessão
# ---------------------------------------------------------------------------

MODE_PRACTICE = "practice"
MODE_QUALIFY = "qualify"
MODE_RACE = "race"


@dataclasses.dataclass
class ModeProfile:
    """Quanto o coach fala em cada tipo de sessão."""
    max_cues_per_lap: int
    #: Dar o veredito na saída das curvas?
    verdicts: bool
    #: Perda média mínima para valer uma dica (s)
    min_loss_s: float
    #: Elogiar quando a curva sai boa?
    praise: bool
    #: Só falar na volta lançada (classificação)
    flying_lap_only: bool = False


MODE_PROFILES: Dict[str, ModeProfile] = {
    # Treino: é para isso que ele existe. Toda curva que custou tempo é dita.
    MODE_PRACTICE: ModeProfile(max_cues_per_lap=3, verdicts=True,
                               min_loss_s=MIN_COACH_LOSS_S, praise=True),
    # Classificação: a volta é uma só. Dica antes da curva sim, veredito não —
    # o piloto não pode gastar atenção com o que já passou.
    MODE_QUALIFY: ModeProfile(max_cues_per_lap=2, verdicts=False,
                              min_loss_s=0.10, praise=False,
                              flying_lap_only=True),
    # Corrida: quem está brigando por posição não quer aula. Só a curva onde
    # a perda é grande o bastante para custar a posição.
    MODE_RACE: ModeProfile(max_cues_per_lap=1, verdicts=False,
                           min_loss_s=0.20, praise=False),
}


def mode_for_session(state) -> str:
    """Modo do coach a partir do tipo de sessão que o jogo informa."""
    if (getattr(state, "total_laps", 0) or 0) > 0:
        return MODE_RACE
    tipo = (getattr(state, "session_type", "") or "").strip().lower()
    if "race" in tipo or "corrida" in tipo:
        return MODE_RACE
    # "Hotlap" fica no treino: é o piloto sozinho contra o relógio, volta após
    # volta — a sessão em que mais se quer ouvir curva por curva.
    if "qual" in tipo:
        return MODE_QUALIFY
    return MODE_PRACTICE


# ---------------------------------------------------------------------------
# O que o piloto vem fazendo em cada curva
# ---------------------------------------------------------------------------

CAUSE_BRAKE_EARLY = cd.BRAKE_EARLY
CAUSE_BRAKE_LATE = cd.BRAKE_LATE
CAUSE_VMIN = cd.VMIN
CAUSE_THROTTLE = cd.THROTTLE
CAUSE_NONE = cd.NONE


@dataclasses.dataclass
class CornerProfile:
    """
    Histórico do piloto numa curva, acumulado volta após volta.

    O alvo desta curva é `target_metrics`: a MELHOR versão dela que se
    conhece — a melhor passagem do próprio piloto ou, se a volta de
    referência for mais rápida ali, a dela.

    Isto é o que faz o coach funcionar já na terceira volta de um treino, sem
    referência externa nenhuma. Comparar o piloto só com a própria melhor
    VOLTA ensina consistência, não velocidade: se ele freia cedo na Ferradura
    em todas as voltas, a melhor volta dele também freia cedo, e a comparação
    não acusa nada. Curva por curva, o melhor de cada uma somado é um alvo
    real — é assim que a telemetria de verdade acha tempo escondido.
    """
    index: int
    name: str = ""
    samples: int = 0
    #: Média móvel do tempo perdido (+) ou ganho (-) nesta curva, em segundos
    avg_loss_s: float = 0.0
    last_loss_s: float = 0.0
    #: Voltas seguidas perdendo tempo aqui
    streak: int = 0
    cause: str = CAUSE_NONE
    cause_value: float = 0.0
    cause_target: Optional[float] = None
    #: Melhor tempo que o PRÓPRIO piloto já fez neste trecho (s), e as
    #: medidas daquela passagem. É o "você já fez melhor aqui".
    best_section_s: Optional[float] = None
    best_metrics: Optional["ca.CornerMetrics"] = None
    #: O ALVO efetivo: o mais rápido entre a melhor passagem do piloto e a da
    #: volta de referência. É contra ele que a perda é medida, e é o ponto de
    #: freada DELE que a dica de aproximação usa — mirar no ponto de freada da
    #: própria volta lenta faria a dica sair no lugar errado.
    target_section_s: Optional[float] = None
    target_metrics: Optional["ca.CornerMetrics"] = None
    #: O alvo veio do histórico (sessões anteriores), não desta sessão.
    #: Muda quantas voltas o coach precisa antes de opinar: com um alvo já
    #: estabelecido, UMA volta medida hoje basta para saber a distância até
    #: ele. Sem alvo, são duas — uma para virar alvo e outra para comparar.
    seeded: bool = False

    @property
    def label(self) -> str:
        """
        Como esta curva é chamada num recado.

        Guarda o nome do mapa em `name` (é ele que vai para o arquivo de
        melhores passagens e para o detalhe), mas o que é DITO sai de
        `ca.corner_label` — número, por padrão.
        """
        return ca.corner_label(ca.Corner(index=self.index, name=self.name,
                                         start=0.0, end=1.0))

    @property
    def is_problem(self) -> bool:
        """
        Já dá para dizer que esta curva é um problema, e não azar?

        Com alvo vindo do histórico, uma volta medida hoje já responde: o alvo
        não é chute, é uma passagem que o piloto realmente fez. Sem histórico,
        são necessárias duas — a primeira só serve para estabelecer o alvo.
        """
        minimo = 1 if self.seeded else MIN_SAMPLES
        return self.samples >= minimo and self.avg_loss_s >= MIN_COACH_LOSS_S

    def observe(self, delta_time: float, cause: str, cause_value: float,
                cause_target: float = None) -> None:
        self.samples += 1
        if self.samples == 1:
            self.avg_loss_s = delta_time
        else:
            self.avg_loss_s = ((1.0 - PROFILE_ALPHA) * self.avg_loss_s
                               + PROFILE_ALPHA * delta_time)
        self.last_loss_s = delta_time
        perdeu = delta_time > MIN_COACH_LOSS_S
        self.streak = self.streak + 1 if perdeu else 0
        # A causa é a da ÚLTIMA passagem. Guardar a antiga quando a curva saiu
        # boa fazia o coach mandar corrigir, na volta seguinte, o que o piloto
        # tinha acabado de corrigir.
        self.cause = cause if perdeu else CAUSE_NONE
        self.cause_value = cause_value if perdeu else 0.0
        self.cause_target = cause_target if perdeu else None


def dominant_cause(cmp_: "ca.CornerComparison"):
    """
    A causa que explica a perda naquela curva, e o número dela.

    Uma curva mal feita costuma acusar várias coisas ao mesmo tempo — freou
    cedo, chegou devagar no ápice, demorou a abrir o gás. Dizer todas é inútil
    no meio de uma reta: o piloto precisa de UMA coisa para mudar.
    """
    causas = cd.diagnose(cmp_)
    return (causas[0].key, causas[0].value) if causas else (CAUSE_NONE, 0.0)


_decimos = cd.tenths


def _speed_ms(state) -> float:
    """Velocidade em m/s, com um piso para as contas de tempo não explodirem."""
    return max(20.0, float(getattr(state, "speed_kmh", 0.0) or 0.0) / 3.6)


def speech_s(text: str) -> float:
    """Quanto tempo a voz leva para dizer a frase, em segundos."""
    return len(text.split()) / SPEECH_WORDS_PER_S


# ---------------------------------------------------------------------------
# O coach
# ---------------------------------------------------------------------------

@dataclasses.dataclass
class _LapState:
    """O que o coach já disse numa volta — e o que ele sabe sobre ela."""
    cued: set = dataclasses.field(default_factory=set)
    measured: set = dataclasses.field(default_factory=set)
    cues: int = 0
    touched_pits: bool = False
    telemetry: dict = dataclasses.field(default_factory=dict)


class LiveCoach:
    """
    Acompanha o carro na volta e fala nas duas janelas em que dá para ouvir.

    O relógio vem de fora (`now`, em segundos), como no RaceEngineer: os
    testes controlam o tempo e nada aqui depende do relógio real.
    """

    def __init__(self):
        self.corners: List[ca.Corner] = []
        self.track_length: float = 0.0
        self.mode: str = MODE_PRACTICE
        #: index da curva -> CornerMetrics da volta de referência
        self.ref_metrics: Dict[int, ca.CornerMetrics] = {}
        #: index da curva -> CornerProfile
        self.profiles: Dict[int, CornerProfile] = {}

        self._last_distance = -1.0
        self._last_spoke_at = -999.0
        #: Até quando a voz está ocupada com outro recado (ver `hold_until`)
        self._quiet_until = -999.0
        #: Vereditos medidos e ainda não ditos: (quando, versões da frase)
        self._verdicts: List[tuple] = []
        self._ref_signature = None
        self._bests_dirty = False
        # A pista é um círculo e as janelas de fala atravessam a linha: a dica
        # da Curva 1 sai ainda na volta anterior, e o veredito da última curva,
        # já na seguinte. Cada um conta na volta a que pertence.
        self._lap = _LapState()
        self._prev_lap = _LapState()
        self._next_lap = _LapState()

    # -- configuração --------------------------------------------------------

    def reset(self) -> None:
        """Zera tudo, inclusive o que foi aprendido. Trocou de pista ou carro."""
        self.ref_metrics.clear()
        self.profiles.clear()
        self._ref_signature = None
        self._bests_dirty = False
        self.reset_lap()
        self._last_spoke_at = -999.0
        self._quiet_until = -999.0

    def reset_lap(self) -> None:
        """Zera só o estado da volta: o aprendizado das curvas continua."""
        self._lap = _LapState()
        self._prev_lap = _LapState()
        self._next_lap = _LapState()
        self._verdicts = []

    def _turn_lap(self) -> None:
        """Cruzou a linha: a volta em curso vira a anterior."""
        self._prev_lap, self._lap = self._lap, self._next_lap
        self._next_lap = _LapState()

    def set_track(self, corners: List["ca.Corner"], track_length: float) -> None:
        """
        Curvas da pista atual. Mapa novo derruba o que foi aprendido.

        "Novo" é qualquer curva em outro lugar, não só outra quantidade delas:
        um mapa refeito com as mesmas dez curvas em posições diferentes faria
        o tempo aprendido num trecho ser cobrado em outro.
        """
        def geometria(curvas):
            return [(c.index, round(c.start, 5), round(c.end, 5), c.direction)
                    for c in curvas]

        if (geometria(corners or []) != geometria(self.corners)
                or track_length != self.track_length):
            self.profiles.clear()
            self.ref_metrics.clear()
            self._ref_signature = None
        self.corners = list(corners or [])
        self.track_length = float(track_length or 0.0)
        for c in self.corners:
            self.profiles.setdefault(
                c.index, CornerProfile(index=c.index, name=c.name or f"Curva {c.index}"))

    def set_reference(self, ref_telemetry: dict) -> None:
        """
        Mede a volta de referência curva a curva, uma vez só.

        É contra estes números que a volta em andamento é comparada. Refazer a
        conta a cada quadro seria varrer milhares de pontos 60 vezes por
        segundo para chegar sempre no mesmo resultado.
        """
        times = (ref_telemetry or {}).get("times") or []
        assinatura = (len(times), times[-1] if times else 0.0)
        if assinatura == self._ref_signature:
            return
        self._ref_signature = assinatura
        self.ref_metrics.clear()
        if not self.corners or not times:
            return
        for m in ca.analyze_lap(ref_telemetry, self.corners, self.track_length):
            self.ref_metrics[m.corner.index] = m

    def load_bests(self, bests) -> int:
        """
        Semeia o alvo de cada curva com o que foi aprendido em sessões
        anteriores (ver core/corner_bests.py). Devolve quantas curvas foram
        semeadas.

        É isto que faz o coach chegar na primeira volta do Treino 2 já sabendo
        onde o piloto perde — em vez de gastar duas voltas reconstruindo o que
        aprendeu na véspera.
        """
        n = 0
        for index, best in (bests or {}).items():
            corner = self._corner_by_index(index)
            if corner is None or not best or best.section_s <= 0:
                continue
            profile = self.profiles.setdefault(
                index, CornerProfile(index=index,
                                     name=corner.name or f"Curva {index}"))
            profile.name = corner.name or profile.name
            profile.best_section_s = best.section_s
            profile.best_metrics = best.to_metrics(corner)
            profile.target_section_s = best.section_s
            profile.target_metrics = profile.best_metrics
            profile.seeded = True
            n += 1
        self._bests_dirty = False
        return n

    def export_bests(self):
        """
        A melhor passagem que o coach conhece de cada curva, no formato do
        arquivo. Só as que ele mediu ou recebeu — nada inventado.
        """
        from core.corner_bests import CornerBest
        out = {}
        for index, profile in self.profiles.items():
            if profile.best_section_s is None or profile.best_metrics is None:
                continue
            best = CornerBest.from_metrics(profile.best_metrics)
            if best is None:
                continue
            # O índice e o nome vêm da curva do mapa em uso, não das medidas:
            # uma passagem semeada de outra sessão carrega a curva de então.
            corner = self._corner_by_index(index)
            best.index = index
            if corner is not None and corner.name:
                best.name = corner.name
            out[index] = best
        return out

    @property
    def bests_dirty(self) -> bool:
        """Alguma curva melhorou desde a última gravação?"""
        return self._bests_dirty

    def mark_bests_saved(self) -> None:
        self._bests_dirty = False

    def has_reference(self) -> bool:
        """
        O coach tem alvo para comparar?

        Basta ter medido cada curva uma vez: o melhor de cada trecho já é um
        alvo. Não precisa de volta de referência externa.
        """
        return bool(self.ref_metrics) or any(
            p.target_section_s is not None for p in self.profiles.values())

    # -- aprendizado ---------------------------------------------------------

    def on_lap_completed(self, comparisons: List["ca.CornerComparison"],
                         pit_lap: bool = False, valid: bool = True,
                         cuts: List[float] = None) -> None:
        """
        Atualiza o perfil de cada curva com o que a volta que fechou mostrou.

        Alimentado pela MESMA comparação que gera a tabela curva a curva, para
        o coach ao vivo e o painel nunca discordarem sobre onde o tempo foi.

        Volta de box é IGNORADA. Uma volta de retorno aos boxes é vinte
        segundos mais lenta: aprendendo com ela, o coach concluía que o piloto
        perdia dois segundos em cada curva da pista, e passava a repetir isso
        em todas as retas da volta seguinte.

        De uma volta com corte de pista, ficam de fora as curvas em que ele
        aconteceu (`cuts`, em metros): três rodas na grama na Curva 5 não dizem
        nada contra a Curva 9. Sem saber onde foi, fica de fora a volta toda.
        """
        if pit_lap or (not valid and not cuts):
            return
        for cmp_ in (comparisons or []):
            if not valid and self._was_cut(cmp_.corner, cuts):
                continue
            idx = cmp_.corner.index
            profile = self.profiles.setdefault(
                idx, CornerProfile(index=idx,
                                   name=cmp_.corner.name or f"Curva {idx}"))

            agora = cmp_.lap.section_time
            if agora is None:
                continue

            # A melhor passagem do próprio piloto nesta curva
            if profile.best_section_s is None or agora < profile.best_section_s:
                profile.best_section_s = agora
                profile.best_metrics = cmp_.lap
                self._bests_dirty = True

            # O alvo é o mais rápido entre ela e a volta de referência
            alvo_s, alvo_metrics = profile.best_section_s, profile.best_metrics
            ref_s = cmp_.ref.section_time if cmp_.ref else None
            if ref_s is not None and (alvo_s is None or ref_s < alvo_s):
                alvo_s, alvo_metrics = ref_s, cmp_.ref

            if alvo_s is None or alvo_metrics is None:
                continue
            profile.target_section_s = alvo_s
            profile.target_metrics = alvo_metrics
            if agora - alvo_s > MAX_MEANINGFUL_LOSS_S:
                # Rodada, escapada ou tráfego. O veredito de saída já se cala
                # nesses casos; aprender com eles poria a curva da rodada no
                # topo da lista por várias voltas.
                continue
            contra_alvo = ca.CornerComparison(corner=cmp_.corner, lap=cmp_.lap,
                                              ref=alvo_metrics,
                                              track_length=self.track_length)
            causas = cd.diagnose(contra_alvo)
            if causas:
                profile.observe(agora - alvo_s, causas[0].key, causas[0].value,
                                causas[0].target)
            else:
                profile.observe(agora - alvo_s, CAUSE_NONE, 0.0)

    def against_targets(self, comparisons: List["ca.CornerComparison"],
                        cuts: List[float] = None) -> List["ca.CornerComparison"]:
        """
        As curvas da volta contra o ALVO de cada uma: a melhor passagem
        conhecida, do piloto ou da referência.

        É o que o balanço de fim de volta usa. Comparar só com a volta de
        referência deixava a melhor volta sem nada a dizer, justamente quando o
        piloto quer saber onde ainda dá para tirar. Curva com corte de pista
        (`cuts`) fica de fora: o tempo dela não significa nada.

        Precisa ser pedido ANTES de `on_lap_completed`: depois dele, a volta que
        fechou já faz parte do alvo.
        """
        out = []
        for cmp_ in (comparisons or []):
            if cuts and self._was_cut(cmp_.corner, cuts):
                continue
            perfil = self.profiles.get(cmp_.corner.index)
            alvo = perfil.target_metrics if perfil is not None else None
            alvo_s = alvo.section_time if alvo is not None else None
            ref_s = cmp_.ref.section_time if cmp_.ref is not None else None
            if ref_s is not None and (alvo_s is None or ref_s < alvo_s):
                alvo, alvo_s = cmp_.ref, ref_s
            if alvo_s is None or cmp_.lap.section_time is None:
                continue
            out.append(ca.CornerComparison(corner=cmp_.corner, lap=cmp_.lap,
                                           ref=alvo,
                                           track_length=self.track_length))
        return out

    def _was_cut(self, corner: "ca.Corner", cuts: List[float]) -> bool:
        i = self.corners.index(corner) if corner in self.corners else None
        length = self.track_length
        inicio = (corner.start_m(length) if i is None
                  else ca.section_start_m(self.corners, i, length))
        fim = corner.end_m(length) + CUT_MARGIN_M
        return any(inicio <= m <= fim or inicio <= m - length <= fim
                   for m in cuts)

    def time_on_the_table(self) -> float:
        """
        Quanto tempo, somando as curvas, o piloto ainda deixa na mesa.

        É a diferença entre a volta que ele faz e a volta que ele JÁ MOSTROU
        saber fazer, curva por curva — a "volta ideal" clássica da telemetria,
        só que por trecho de curva em vez de por setor, que é bem mais fino.
        """
        return sum(max(0.0, p.avg_loss_s) for p in self.profiles.values()
                   if p.samples >= MIN_SAMPLES)

    def lap_summary(self) -> Optional[Advice]:
        """
        O resumo de fim de volta que responde "onde está o meu tempo?".

        Uma frase, com o total e as duas curvas que mais pesam. É o que faz o
        piloto saber onde gastar a atenção da próxima volta — e o que mostra
        que o número não veio de lugar nenhum: cada décimo aí é a diferença
        entre o que ele fez e o que ele já fez de melhor naquela curva.
        """
        total = self.time_on_the_table()
        if total < MIN_COACH_LOSS_S * 2:
            return None
        piores = self.problem_corners(limit=2)
        if not piores:
            return None
        detalhes = ", ".join(
            f"{_decimos(p.avg_loss_s)} "
            f"{ca.corner_article(p.label)} {p.label}"
            for p in piores)
        return Advice(
            key="coach_summary", severity=INFO,
            text=f"Tem {_decimos(total)} na mesa: {detalhes}",
            # O nome próprio da curva, quando existe, fica AQUI: no painel dá
            # tempo de ler "Ferradura" e associar ao número que foi falado.
            detail=" | ".join(
                f"{p.label}"
                + (f" ({p.name})" if p.name and p.name != p.label else "")
                + f" {p.avg_loss_s:+.3f}s (melhor {p.target_section_s:.3f}s)"
                for p in piores if p.target_section_s is not None),
            kind="lap", time_at_stake=total)

    def problem_corners(self, limit: int = None) -> List[CornerProfile]:
        """Curvas onde o piloto mais perde, da pior para a menos pior."""
        piores = [p for p in self.profiles.values() if p.is_problem]
        piores.sort(key=lambda p: -p.avg_loss_s)
        return piores[:limit] if limit else piores

    # -- o laço ao vivo ------------------------------------------------------

    def update(self, state, lap_telemetry: dict, now: float) -> List[Advice]:
        """
        Um quadro de telemetria. Devolve o que houver para falar AGORA.

        Chamada a alguns Hz pela interface — não precisa dos 60, porque as
        janelas de fala têm mais de 100 m de largura.
        """
        if not self.corners or self.track_length <= 0:
            return []

        self.mode = mode_for_session(state)
        profile = MODE_PROFILES.get(self.mode, MODE_PROFILES[MODE_PRACTICE])

        distance = float(getattr(state, "distance_traveled", 0.0) or 0.0)
        if distance < self._last_distance - LAP_RESET_DROP_M:
            self._turn_lap()
        self._last_distance = distance
        self._lap.telemetry = lap_telemetry or {}

        # Volta que passou pelo box é volta de saída ou de retorno: ela é
        # inteira 20 segundos mais lenta, e comentar curva a curva nela seria
        # anunciar "perdeu dois segundos" oito vezes seguidas.
        if getattr(state, "in_pit", False) or getattr(state, "in_pit_lane", False):
            self._lap.touched_pits = True

        # Medir não depende de poder falar: logo depois da curva o carro pode já
        # estar freando para a próxima.
        if profile.verdicts:
            self._measure_exits(distance, profile, now)
        if not self._can_speak(state, now, profile):
            return []

        # A saída vem primeiro: se as duas janelas caírem no mesmo quadro, o
        # que acabou de acontecer é mais urgente que o que ainda vai acontecer.
        adv = (self._pick_verdict(state, now)
               or self._approach_cue(state, distance, profile))
        if adv is None:
            return []
        self._last_spoke_at = now
        return [adv]

    def _can_speak(self, state, now: float, profile: ModeProfile) -> bool:
        """
        O piloto está numa janela em que ouvir ajuda?

        Fora da pista (box, pit lane, replay, pausa) o coach não existe. E,
        principalmente: nada de voz com o carro carregado — entre a freada e a
        saída da curva, uma frase no ouvido é atrapalho, não coaching.
        """
        if getattr(state, "is_replay", False) or getattr(state, "is_paused", False):
            return False
        if getattr(state, "in_pit", False) or getattr(state, "in_pit_lane", False):
            return False
        if (now - self._last_spoke_at) < MIN_GAP_S or now < self._quiet_until:
            return False
        if profile.flying_lap_only and not self._is_flying_lap(state):
            return False
        return not self.is_loaded(state)

    @staticmethod
    def is_loaded(state) -> bool:
        """Carro sob carga: freando ou virando de verdade."""
        return (float(getattr(state, "brake", 0.0) or 0.0) > 0.15
                or abs(float(getattr(state, "g_lat", 0.0) or 0.0)) > 1.2)

    def hold_until(self, when: float) -> None:
        """A voz está ocupada até `when`: o coach espera em vez de entrar na fila."""
        self._quiet_until = max(self._quiet_until, when)

    def room_s(self, state) -> float:
        """
        Quantos segundos de reta livre há pela frente, até o piloto agir de novo.

        Zero dentro de uma curva, da freada até a saída. Sem mapa de curvas não
        há como saber, e aí nada segura a fala.
        """
        if not self.corners or self.track_length <= 0:
            return float("inf")
        distance = float(getattr(state, "distance_traveled", 0.0) or 0.0)
        falta = self.track_length
        for corner in self.corners:
            acao = (self._action_point_m(corner) - distance) % self.track_length
            fim = (corner.end_m(self.track_length) - distance) % self.track_length
            if fim < acao:
                return 0.0
            falta = min(falta, acao)
        return falta / _speed_ms(state)

    @staticmethod
    def _is_flying_lap(state) -> bool:
        """
        Volta lançada: dá para cronometrar de verdade.

        Na classificação, a volta de saída e a de retorno não têm o que
        comparar — falar de ponto de freada nelas é falar por falar.
        """
        if getattr(state, "in_pit_lane", False) or getattr(state, "in_pit", False):
            return False
        return (getattr(state, "delta_time", 0.0) or 0.0) != 0.0

    # -- veredito na saída da curva -----------------------------------------

    def _action_point_m(self, corner: "ca.Corner") -> float:
        """
        Onde o piloto começa a agir para esta curva.

        É a freada da MELHOR passagem conhecida; sem ela, a da volta de
        referência; sem nenhuma das duas, a entrada da curva serve.
        """
        perfil = self.profiles.get(corner.index)
        for fonte in (perfil.target_metrics if perfil else None,
                      self.ref_metrics.get(corner.index)):
            if fonte is not None and fonte.braking_point_m is not None:
                return fonte.braking_point_m
        return corner.start_m(self.track_length)

    def _measure_exits(self, distance: float, profile: ModeProfile,
                       now: float) -> None:
        """Mede a curva que acabou de ficar para trás e guarda o veredito dela."""
        if not self.has_reference():
            return
        for i, corner in enumerate(self.corners):
            fim = corner.end_m(self.track_length)
            passou = ca.signed_dist_to(fim, distance, self.track_length)
            if not (EXIT_FEEDBACK_M <= passou
                    <= EXIT_FEEDBACK_M + TRIGGER_WINDOW_M):
                continue
            # Quem já cruzou a linha está ouvindo sobre a volta ANTERIOR
            cruzou = distance < fim
            volta = self._prev_lap if cruzou else self._lap
            if (corner.index in volta.measured or volta.touched_pits
                    or not volta.telemetry):
                continue

            perfil = self.profiles.get(corner.index)
            # O alvo já foi resolvido em on_lap_completed (o mais rápido entre
            # a melhor passagem do piloto e a da referência). Sem alvo ainda,
            # a volta de referência serve.
            alvo = (perfil.target_metrics
                    if perfil is not None and perfil.target_metrics is not None
                    else self.ref_metrics.get(corner.index))
            volta.measured.add(corner.index)
            if alvo is None or alvo.section_time is None:
                continue

            de, ate = ca.search_bounds(self.corners, i, self.track_length)
            agora = ca.analyze_corner(
                volta.telemetry, corner, self.track_length,
                search_from_m=de, search_to_m=ate,
                previous=None if cruzou else self._prev_lap.telemetry,
                section_from_m=ca.section_start_m(self.corners, i,
                                                  self.track_length))
            if agora.section_time is None:
                continue

            delta = agora.section_time - alvo.section_time
            if abs(delta) > MAX_MEANINGFUL_LOSS_S:
                # Rodada, escapada ou tráfego — nesta volta ou na que serve de
                # alvo. O piloto já sabe, e não é técnica.
                continue
            # Ganho vale quando é MELHORA: repetir "ganhou" numa curva que
            # sempre foi boa vira ruído em duas voltas.
            melhorou = (profile.praise and delta <= -EXIT_GAIN_S
                        and perfil is not None and perfil.avg_loss_s > 0.0)
            if delta >= EXIT_LOSS_S or melhorou:
                self._verdicts.append(
                    (now, self._verdict_versions(corner, agora, alvo, delta)))

    def _verdict_versions(self, corner: "ca.Corner", agora: "ca.CornerMetrics",
                          alvo: "ca.CornerMetrics", delta: float) -> List[Advice]:
        """O veredito com a causa e, se houver, sem ela — para quando não couber."""
        nome = ca.corner_label(corner)
        proprio = ca.corner_detail_name(corner)
        perdeu = delta > 0
        curto = (f"{'Perdeu' if perdeu else 'Ganhou'} {_decimos(delta)} "
                 f"{ca.corner_article(nome)} {nome}")
        causas = cd.diagnose(ca.CornerComparison(
            corner=corner, lap=agora, ref=alvo,
            track_length=self.track_length)) if perdeu else []
        textos = ([f"{curto}, {causas[0].what}"] if causas else []) + [curto]
        detalhe = " | ".join(
            [f"{delta:+.3f}s na curva" + (f" ({proprio})" if proprio else "")]
            + [c.detail for c in causas])
        return [Advice(key=f"{'coach_exit' if perdeu else 'coach_ok'}:{corner.index}",
                       severity=ATTENTION if delta >= 0.20 else INFO, text=texto,
                       detail=detalhe, corner=corner.index, kind="live",
                       time_at_stake=abs(delta), ttl_s=EXIT_TTL_S)
                for texto in textos]

    def _pick_verdict(self, state, now: float) -> Optional[Advice]:
        """
        O veredito a dizer agora: o que mais custou, se couber na reta.

        A frase tem que acabar antes de o piloto precisar agir de novo. O que
        não couber espera a próxima brecha; passou muito tempo, o balanço de fim
        de volta conta.
        """
        self._verdicts = [v for v in self._verdicts if now - v[0] <= VERDICT_KEEP_S]
        espaco = self.room_s(state) - EXIT_ROOM_S
        for item in sorted(self._verdicts,
                           key=lambda v: (v[1][0].key.startswith("coach_ok"),
                                          -v[1][0].time_at_stake)):
            cabe = next((a for a in item[1] if speech_s(a.text) <= espaco), None)
            if cabe is not None:
                self._verdicts.remove(item)
                return cabe
        return None

    # -- dica na aproximação -------------------------------------------------

    def _approach_cue(self, state, distance: float,
                      profile: ModeProfile) -> Optional[Advice]:
        alvos = [p for p in self.problem_corners()
                 if p.avg_loss_s >= profile.min_loss_s]
        if not alvos:
            return None
        alvos = alvos[:profile.max_cues_per_lap]

        velocidade_ms = _speed_ms(state)
        # Antecedência mínima em metros: 45 m a 60 km/h é sobra, mas a 290 km/h
        # são meio segundo. O piso é sempre o maior dos dois.
        minima = max(APPROACH_MIN_M, velocidade_ms * APPROACH_LEAD_S)

        for perfil in alvos:
            corner = self._corner_by_index(perfil.index)
            if corner is None:
                continue

            ponto = self._action_point_m(corner)
            falta = ca.signed_dist_to(distance, ponto, self.track_length)
            if falta < minima:
                continue
            # A freada da Curva 1 pode estar do outro lado da linha: a dica sai
            # agora, mas pertence à volta que vai começar.
            volta = self._next_lap if ponto < distance else self._lap
            if (perfil.index in volta.cued
                    or volta.cues >= profile.max_cues_per_lap):
                continue
            # Volta de saída do box não tem ritmo nenhum a cobrar. A dica para
            # a volta lançada que vem em seguida, essa sim, vale.
            if volta.touched_pits:
                continue

            nome = ca.corner_label(corner)
            texto = _cue_text(nome, perfil)
            segundos = falta / velocidade_ms
            if segundos < speech_s(texto):
                # A brecha apareceu tarde: a versão curta ainda termina antes
                # da freada, a completa seria ouvida em cima dela.
                texto = _cue_text(nome, perfil, curta=True)
            # Espera o momento em que falta, de pista, o tempo de ouvir a frase
            # e reagir a ela. Se o carro estiver ocupado (freando, virando) em
            # todo esse trecho, a dica simplesmente não sai nesta volta —
            # melhor calar do que falar em cima da freada.
            antecedencia = max(APPROACH_PREFERRED_LEAD_S,
                               speech_s(texto) + APPROACH_LEAD_S)
            if (segundos > antecedencia
                    or falta > max(APPROACH_MAX_M, velocidade_ms * antecedencia)):
                continue

            volta.cued.add(perfil.index)
            volta.cues += 1
            origem = ("histórico" if perfil.seeded and perfil.samples == 0
                      else f"{perfil.samples} volta(s)")
            return Advice(
                key=f"coach_cue:{corner.index}", severity=INFO, text=texto,
                detail=f"média {perfil.avg_loss_s:+.3f}s em {origem}",
                corner=corner.index, kind="live",
                time_at_stake=perfil.avg_loss_s, ttl_s=CUE_TTL_S)
        return None

    def _corner_by_index(self, index: int) -> Optional["ca.Corner"]:
        for c in self.corners:
            if c.index == index:
                return c
        return None


def _cue_text(nome: str, perfil: CornerProfile, curta: bool = False) -> str:
    """
    A frase da aproximação: a curva e UMA ordem, com o número quando ele ajuda.

    Quando o piloto insiste no mesmo erro, a frase diz também quanto ele está
    custando — a não ser que `curta` peça só a ordem, por falta de tempo até a
    freada.
    """
    ordem = cd.what_to_do(perfil.cause, perfil.cause_value, perfil.cause_target)
    custo = _decimos(perfil.avg_loss_s)
    if not ordem:
        return f"{nome} chegando: foco aqui, {custo} em jogo"
    if perfil.streak >= 2 and not curta:
        return f"{nome} de novo: {ordem}, vale {custo}"
    return f"{nome} chegando: {ordem}"
