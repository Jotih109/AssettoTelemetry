"""
core/corner_diagnosis.py — Por que o tempo foi embora NAQUELA curva
====================================================================

Recebe uma curva medida na volta e na referência e devolve as causas da perda,
da que mais pesa para a que menos pesa, cada uma com o que aconteceu e o que
fazer.

É um lugar só de propósito. O coach ao vivo e o balanço de fim de volta falam da
mesma curva com segundos de diferença: se cada um tivesse as suas regras, um
diria "freou cedo" e o outro "faltou acelerador".

**Nada aqui é elogio nem vício geral.** "Você solta o freio rápido demais" não
ajuda ninguém: não diz onde, nem quanto custou. Soltar o freio de uma vez só
aparece quando foi pior que na referência, naquela curva, e ela custou tempo.
"""

from __future__ import annotations

import dataclasses
from typing import List, Optional

from core import corner_analysis as ca

# --- A partir de quando cada diferença conta ---
#: Ponto de frenagem (m), velocidade no ápice (km/h) e retomada (m)
BRAKE_DIFF_M = 8.0
VMIN_DIFF_KMH = 2.0
THROTTLE_DIFF_M = 10.0
#: Velocidade de saída (km/h)
EXIT_DIFF_KMH = 3.0
#: Tempo de soltura do freio (s): quanto mais curto que o da referência, e
#: acima de quanto a soltura já é progressiva o bastante para não ser assunto
RELEASE_DIFF_S = 0.20
RELEASE_FAST_S = 0.40
#: Pressão máxima do freio (0..1) e tempo sem pedal nenhum (s)
PEAK_DIFF = 0.15
COAST_DIFF_S = 0.20
#: Desvio médio de traçado (m)
LINE_DIFF_M = 1.5

#: Acima disto não é técnica: é rodada, escapada, tráfego ou volta de retorno (s).
MAX_TECHNIQUE_LOSS_S = 1.0

FLAT = "flat"
BRAKE_EARLY = "brake_early"
BRAKE_LATE = "brake_late"
BRAKE_WEAK = "brake_weak"
BRAKE_RELEASE = "brake_release"
COAST = "coast"
VMIN = "vmin"
LIFT = "lift"
THROTTLE = "throttle"
GEAR = "gear"
EXIT = "exit"
LINE = "line"
NONE = ""


@dataclasses.dataclass
class Cause:
    """Uma explicação para a perda."""
    key: str
    #: O tamanho dela, na unidade da causa (metros, km/h, segundos...)
    value: float
    #: Quanto do tempo ela deve explicar (s). É estimativa, e só serve para
    #: ordenar: na tela e na voz vai o tempo MEDIDO da curva.
    cost_s: float
    #: O alvo, quando dizer o número ajuda (km/h no ápice, marcha)
    target: Optional[float] = None
    #: Os números, para o painel
    detail: str = ""

    @property
    def what(self) -> str:
        return what_happened(self.key, self.value, self.target)

    @property
    def fix(self) -> str:
        return what_to_do(self.key, self.value, self.target)

    @property
    def self_evident(self) -> bool:
        """O que aconteceu já diz o que fazer? ("freou 12 metros antes")"""
        return self.key in (BRAKE_EARLY, BRAKE_LATE, BRAKE_WEAK, GEAR, FLAT,
                            VMIN, THROTTLE)


def _metros(value: float) -> str:
    n = int(round(value))
    return "1 metro" if n == 1 else f"{n} metros"


def tenths(seconds: float) -> str:
    """
    Tempo curto em palavras que se ouvem bem no volante.

    "2 décimos" entra melhor que "0,21 segundos" — e a precisão que o piloto
    perde aqui não muda nada no que ele vai fazer na curva seguinte.
    """
    s = abs(seconds)
    if s >= 0.95:
        return f"{s:.1f} segundos".replace(".", ",")
    d = int(round(s * 10))
    if d <= 0:
        return "quase nada"
    return "1 décimo" if d == 1 else f"{d} décimos"


def what_happened(key: str, value: float = 0.0, target: float = None) -> str:
    """O que o piloto fez de diferente. Entra depois de "perdeu 2 décimos,"."""
    n = int(round(value))
    return {
        FLAT: "freou numa curva que é de gás cheio",
        BRAKE_EARLY: f"freou {_metros(value)} antes",
        BRAKE_LATE: f"freou {_metros(value)} depois",
        BRAKE_WEAK: "freou mais fraco",
        BRAKE_RELEASE: "soltou o freio de uma vez",
        COAST: f"rolou {tenths(value)} sem pedal nenhum",
        VMIN: f"passou {n} por hora mais devagar no ápice",
        LIFT: "abriu o gás cedo e teve que tirar o pé",
        THROTTLE: f"pé no fundo só {_metros(value)} depois",
        GEAR: (f"passou de {n}ª onde a referência usa {int(target)}ª"
               if target else f"passou de {n}ª"),
        EXIT: f"saiu {n} por hora mais devagar",
        LINE: f"passou {value:.1f} metros fora da linha da referência",
    }.get(key, "")


def what_to_do(key: str, value: float = 0.0, target: float = None) -> str:
    """A ordem para a próxima volta: uma coisa só, que cabe na reta."""
    return {
        FLAT: "essa é sem freio, dá pra passar inteiro",
        BRAKE_EARLY: f"atrasa a freada uns {_metros(value)}",
        BRAKE_LATE: f"antecipa a freada uns {_metros(value)}",
        BRAKE_WEAK: "pisa mais forte no começo da freada",
        BRAKE_RELEASE: "solta o freio aos poucos até o ápice",
        COAST: "emenda o freio no gás, sem deixar rolar",
        VMIN: ("mais velocidade no ápice"
               + (f", tenta {target:.0f}" if target else "")),
        LIFT: "espera o carro apontar pra abrir o gás",
        THROTTLE: "abre o gás mais cedo na saída",
        GEAR: f"tenta a {int(target)}ª" if target else "",
        EXIT: "prepara a saída, ela se paga na reta inteira",
        LINE: "cola mais no ápice",
    }.get(key, "")


def diagnose(cmp_: "ca.CornerComparison", *, flat_out: bool = False,
             line_m: float = None) -> List[Cause]:
    """
    As causas da perda nesta curva, da principal para a menor. Vazia se nada
    medido explica — e aí quem chama diz só o tempo, sem inventar motivo.

    `flat_out`: a referência passa sem freio e esta volta freou. `line_m`:
    desvio médio do traçado. Os dois precisam das voltas inteiras, que nem
    sempre existem (a melhor passagem de outro dia é só um punhado de números).
    """
    lap, ref = cmp_.lap, cmp_.ref
    if lap is None or ref is None:
        return []

    # Quanto custa cada metro andado na velocidade do ápice em vez da de reta.
    # É o que põe metros de freada e km/h de ápice na mesma balança.
    v_mid = max(8.0, (lap.v_min or 100.0) / 3.6)
    fast_kmh = max(v for v in (lap.braking_speed, ref.braking_speed,
                               lap.exit_speed, 2.0 * v_mid * 3.6) if v)
    per_m = max(0.0, 1.0 / v_mid - 3.6 / fast_kmh)
    length = (cmp_.corner.length_m(cmp_.track_length)
              if cmp_.track_length > 0 else 0.0) or 150.0

    causes: List[Cause] = []

    def add(key, value, cost, detail, target=None):
        causes.append(Cause(key, value, cost, target, detail))

    if flat_out:
        add(FLAT, 0.0, 10.0, "referência: sem freio")

    d_brake = cmp_.delta_braking_m
    if d_brake is not None and abs(d_brake) >= BRAKE_DIFF_M:
        early = d_brake < 0
        add(BRAKE_EARLY if early else BRAKE_LATE, abs(d_brake),
            abs(d_brake) * per_m * (0.6 if early else 0.4),
            f"freio {d_brake:+.0f} m")

    d_vmin = cmp_.delta_v_min
    if d_vmin is not None and d_vmin <= -VMIN_DIFF_KMH and ref.v_min:
        add(VMIN, -d_vmin, length / 2.0 * (3.6 / lap.v_min - 3.6 / ref.v_min)
            if lap.v_min else 0.1,
            f"V.min {lap.v_min:.0f} km/h ({d_vmin:+.1f})", target=ref.v_min)

    d_thr = cmp_.delta_throttle_m
    late_gas = d_thr is not None and d_thr >= THROTTLE_DIFF_M
    if late_gas:
        add(THROTTLE, d_thr, d_thr * per_m * 0.3, f"retomada {d_thr:+.0f} m")

    if lap.brake_peak is not None and ref.brake_peak is not None \
            and ref.brake_peak - lap.brake_peak >= PEAK_DIFF:
        gap = ref.brake_peak - lap.brake_peak
        add(BRAKE_WEAK, gap, gap * 0.4,
            f"pressão {lap.brake_peak * 100:.0f}% x {ref.brake_peak * 100:.0f}%")

    if lap.brake_release_s is not None and ref.brake_release_s is not None \
            and lap.brake_release_s <= RELEASE_FAST_S \
            and ref.brake_release_s - lap.brake_release_s >= RELEASE_DIFF_S \
            and (late_gas or (d_vmin is not None and d_vmin < 0)):
        # Só é o motivo se o carro sentiu: sem perder velocidade no meio nem
        # atrasar o gás, soltar rápido foi escolha, e funcionou
        add(BRAKE_RELEASE, lap.brake_release_s,
            0.08 + 0.15 * (ref.brake_release_s - lap.brake_release_s),
            f"soltura {lap.brake_release_s:.2f} s x {ref.brake_release_s:.2f} s")

    if lap.coast_s is not None and lap.coast_s - (ref.coast_s or 0.0) >= COAST_DIFF_S:
        extra = lap.coast_s - (ref.coast_s or 0.0)
        add(COAST, lap.coast_s, extra * 0.35,
            f"sem pedal {lap.coast_s:.2f} s x {ref.coast_s or 0.0:.2f} s")

    if lap.throttle_lift and not ref.throttle_lift:
        add(LIFT, lap.throttle_lift, 0.08 + 0.2 * lap.throttle_lift,
            f"tirou {lap.throttle_lift * 100:.0f}% do gás na saída")

    if lap.apex_gear and ref.apex_gear and lap.apex_gear != ref.apex_gear:
        add(GEAR, lap.apex_gear, 0.05, f"marcha {lap.apex_gear}ª x {ref.apex_gear}ª",
            target=ref.apex_gear)

    # Sair devagar e passar fora da linha são consequência do que veio antes:
    # só viram o motivo principal quando nada mais explica.
    if lap.exit_speed is not None and ref.exit_speed is not None \
            and lap.exit_speed - ref.exit_speed <= -EXIT_DIFF_KMH:
        add(EXIT, ref.exit_speed - lap.exit_speed, 0.02,
            f"saída {lap.exit_speed:.0f} km/h "
            f"({lap.exit_speed - ref.exit_speed:+.0f})")
    if line_m is not None and line_m >= LINE_DIFF_M:
        add(LINE, line_m, 0.01, f"traçado {line_m:.1f} m fora")

    if not causes:
        return []
    causes.sort(key=lambda c: -c.cost_s)
    # O ponto de freada é a raiz: quem freia cedo chega devagar ao ápice e
    # demora a abrir o gás. Pesando pelo menos metade da maior causa, é ele que
    # se corrige primeiro — o resto costuma vir junto.
    for i, c in enumerate(causes):
        if c.key in (BRAKE_EARLY, BRAKE_LATE) and c.cost_s >= causes[0].cost_s * 0.5:
            causes.insert(0, causes.pop(i))
            break
    return causes
