"""
core/driving_analysis.py — Medidas de PILOTAGEM a partir dos canais da volta
============================================================================
Esta camada MEDE; quem decide o que falar é o `core/race_engineer.py`. A
separação importa porque as duas coisas erram de jeitos diferentes: uma medida
errada é um número que não bate com o gráfico, uma regra errada é um conselho
ruim dito com confiança.

Entra o mesmo dicionário de arrays que o SessionManager grava por volta
(`times`, `distance`, `speed`, `gas`, `brake`, `rpm`, `gear`, `steer`,
`g_lat`, `car_x`, `car_z`) e saem as medidas que um piloto consegue AGIR em
cima na volta seguinte:

    * pedais    — sobreposição freio/acelerador, trepidação ao soltar, pico
    * volante   — suavidade e trechos de volante travado sem o carro virar
    * motor     — trocas cedo demais, batidas no corte, marcha no ápice
    * traçado   — desvio em metros contra a linha da volta de referência

Toda medida devolve `None` quando não há dado suficiente. Isso é regra da casa:
é melhor o engenheiro ficar calado do que opinar sobre um canal que o ghost
antigo nem gravou.
"""

import bisect
import dataclasses
import math
from typing import Dict, List, Optional

# ---------------------------------------------------------------------------
# Limiares das medidas
# ---------------------------------------------------------------------------

#: Pedal acima disto conta como "pisado".
PEDAL_ON = 0.15
#: Amostras mínimas para uma medida valer alguma coisa.
MIN_SAMPLES = 30
#: Repisada de freio, em fração do curso do pedal, que conta como degrau.
#: Menos que isto é modulação normal e ruído de célula de carga.
BRAKE_STEP = 0.12
#: Freadas mínimas na volta para a medida de degrau valer alguma coisa.
MIN_BRAKE_ZONES = 4
#: Pressão que o pedal precisa ter alcançado para haver o que soltar...
RELEASE_MIN_PEAK = 0.25
#: ...e quanto ele precisa descer desse pico para o piloto estar soltando.
#: Menos que isto é a oscilação de quem ainda está pisando.
RELEASE_MIN_DROP = 0.05
#: Pressão a partir da qual a freada é "de verdade" (0..1).
BRAKE_HARD = 0.50
#: Sair da freada forte para o pedal solto em menos que isto é largar de uma
#: vez. Uma soltura progressiva de entrada de curva leva meio segundo ou mais;
#: 0.15 s é o pé pulando fora do pedal.
ABRUPT_RELEASE_S = 0.15
#: Abaixo disto o carro está parado o bastante para os canais não dizerem nada.
MIN_SPEED_KMH = 40.0
#: Volante acima desta fração do que a volta usa = "muito volante".
STEER_HIGH_FRACTION = 0.6
#: G lateral abaixo desta fração do que o carro faz NAQUELA velocidade = "o
#: carro não está virando".
GLAT_LOW_FRACTION = 0.55
#: "O que a volta usa" é este percentil, não o máximo: uma batida na zebra ou
#: o contravolante de uma rodada valem uma amostra, e mandavam na régua.
ROBUST_PERCENTILE = 0.98
#: Largura das faixas de velocidade em que o G é comparado (km/h).
SPEED_BAND_KMH = 25.0
#: Por mais devagar que a curva seja, o carro devia fazer pelo menos esta
#: fração do G da volta: abaixo disso o que falta não é asa, é aderência.
GLAT_SLOW_FLOOR = 0.6
#: Até onde, depois da curva, um corte de tração ainda é da saída dela (m).
TC_EXIT_M = 300.0
#: Subida de giro que caracteriza um golpe de acelerador (rpm).
BLIP_MIN_RPM = 200.0
#: Fração do RPM máximo abaixo da qual a troca foi cedo demais.
EARLY_SHIFT_FRACTION = 0.90
#: Só com o pé embaixo a troca é uma escolha de giro. Subir de marcha com meio
#: acelerador, no meio da curva, é técnica para acalmar o carro.
SHIFT_MIN_GAS = 0.75
#: Fração do RPM máximo a partir da qual está batendo no corte.
LIMITER_FRACTION = 0.985


def _floats(seq) -> List[float]:
    """
    Converte o canal para float, trocando o que não for número por 0.0.

    Substituir em vez de descartar é deliberado: os canais são lidos POR
    ÍNDICE (a amostra 40 do freio tem que ser a mesma amostra 40 da
    velocidade), e remover um buraco deslocaria todo o resto do canal — um
    erro silencioso e muito pior que um zero isolado.
    """
    if not seq:
        return []
    try:
        return list(map(float, seq))    # o caso de sempre: canal limpo
    except (TypeError, ValueError):
        pass
    out = []
    for v in seq:
        try:
            out.append(float(v))
        except (TypeError, ValueError):
            out.append(0.0)
    return out


def _mean(values) -> Optional[float]:
    values = list(values)
    return sum(values) / len(values) if values else None


def _percentile(values, fraction: float) -> float:
    """Valor abaixo do qual está `fraction` da lista (0.0 se vazia)."""
    ordenado = sorted(values)
    if not ordenado:
        return 0.0
    return ordenado[min(len(ordenado) - 1, int(fraction * len(ordenado)))]


# ---------------------------------------------------------------------------
# Canais
# ---------------------------------------------------------------------------

class LapChannels:
    """
    Os arrays de uma volta, alinhados por índice.

    `distance` é crescente dentro da volta, então dá para cortar um trecho por
    metragem com busca binária — é assim que cada curva é isolada.
    """

    def __init__(self, telemetry: dict):
        t = telemetry or {}
        self.times = _floats(t.get("times"))
        self.distance = _floats(t.get("distance"))
        self.speed = _floats(t.get("speed"))
        self.gas = _floats(t.get("gas"))
        self.brake = _floats(t.get("brake"))
        self.rpm = _floats(t.get("rpm"))
        self.gear = _floats(t.get("gear"))
        self.steer = _floats(t.get("steer"))
        self.g_lat = _floats(t.get("g_lat"))
        self.car_x = _floats(t.get("car_x"))
        self.car_z = _floats(t.get("car_z"))
        # Eletrônica: entram aqui para que a análise de cada freada possa
        # dizer se o ABS atuou NAQUELA freada. Antes o canal só era olhado
        # como fração da volta inteira, e o recado saía sem lugar.
        self.abs_intervention = _floats(t.get("abs_intervention"))
        self.tc_intervention = _floats(t.get("tc_intervention"))
        self.clutch = _floats(t.get("clutch"))

    def __len__(self) -> int:
        return len(self.distance) or len(self.times)

    @property
    def lap_length_m(self) -> float:
        return max(self.distance) if self.distance else 0.0

    def has(self, *names, minimum: int = MIN_SAMPLES) -> bool:
        """Todos estes canais têm amostras suficientes?"""
        for name in names:
            arr = getattr(self, name, None)
            if not arr or len(arr) < minimum:
                return False
            if len(arr) < len(self) * 0.5:
                return False                    # canal truncado: não confia
        return True

    def window(self, start_m: float, end_m: float):
        """Índices [i0, i1) do trecho entre duas metragens da volta."""
        if not self.distance:
            return 0, 0
        i0 = bisect.bisect_left(self.distance, start_m)
        i1 = bisect.bisect_right(self.distance, end_m)
        return i0, min(i1, len(self.distance))

    def corner_window(self, corner, track_length: float):
        """Índices do trecho de uma `Corner` de core.corner_analysis."""
        length = track_length or self.lap_length_m
        return self.window(corner.start * length, corner.end * length)

    def index_at(self, meters: float) -> Optional[int]:
        """Índice da amostra mais próxima de uma metragem."""
        if not self.distance:
            return None
        i = bisect.bisect_left(self.distance, meters)
        if i >= len(self.distance):
            return len(self.distance) - 1
        if i > 0 and (meters - self.distance[i - 1]) < (self.distance[i] - meters):
            return i - 1
        return i

    @staticmethod
    def gear_number(raw_gear: float) -> Optional[int]:
        """
        O AC manda 0 = ré, 1 = neutro, 2 = primeira. Devolve a marcha como o
        piloto a chama (1, 2, 3...), ou None para ré/neutro.
        """
        g = int(round(raw_gear))
        return g - 1 if g >= 2 else None


# ---------------------------------------------------------------------------
# Pedais e Punta-Taco
# ---------------------------------------------------------------------------

@dataclasses.dataclass
class BlipEvent:
    """Um golpe de acelerador (blip) durante a frenagem para redução de marcha."""
    start_idx: int
    end_idx: int
    peak_idx: int
    peak_gas: float
    duration_s: float
    start_m: float
    end_m: float
    gear_before: Optional[int] = None
    gear_after: Optional[int] = None
    rpm_spike: float = 0.0
    brake_drop: float = 0.0     # quanto a pressão do freio variou durante o golpe
    is_downshift: bool = False
    clean: bool = True          # True se o freio permaneceu estável


@dataclasses.dataclass
class PuntaTacoReport:
    """Relatório da técnica de punta-taco / rev-matching na volta."""
    total_downshifts: int = 0
    matched_blips: int = 0
    clean_blips: int = 0
    unstable_blips: int = 0
    worst_brake_drop: float = 0.0
    worst_drop_m: Optional[float] = None
    heel_and_toe_detected: bool = False
    blips: List[BlipEvent] = dataclasses.field(default_factory=list)


def detect_punta_tacos(ch: LapChannels) -> List[BlipEvent]:
    """
    Detecta golpes de acelerador (blips) durante frenagens associados a reduções de marcha (punta-taco / rev-matching).

    Critérios para identificar um punta-taco legítimo:
      1. O freio está acionado (brake > PEDAL_ON).
      2. O acelerador dá um pulso transitório (duração entre 0.04s e 0.58s).
      3. Há evidência de redução de marcha:
         - Redução no canal de marcha (gear diminui), OU
         - Acionamento da embreagem (clutch > 0.15) durante o pulso, OU
         - Salto de RPM (rpm SOBE >= 200 rpm a partir do começo do pulso)
           enquanto o carro desacelera ou mantém velocidade. Só a subida conta:
           numa freada o giro cai o tempo todo, e medir a diferença entre o
           maior e o menor fazia qualquer pé preso passar por punta-taco.
    """
    if not ch.has("gas", "brake"):
        return []

    tem_tempo = bool(ch.times)
    n = len(ch)

    def metro(i):
        return ch.distance[i] if i < len(ch.distance) else 0.0

    def instante(i):
        return ch.times[i] if tem_tempo and i < len(ch.times) else (i / 60.0)

    # Identifica blocos contíguos onde gas > PEDAL_ON
    gas_pulses = []
    in_pulse = False
    p_start = 0
    for i in range(n):
        g = ch.gas[i] if i < len(ch.gas) else 0.0
        if g > PEDAL_ON:
            if not in_pulse:
                in_pulse = True
                p_start = i
        else:
            if in_pulse:
                in_pulse = False
                gas_pulses.append((p_start, i - 1))
    if in_pulse:
        gas_pulses.append((p_start, n - 1))

    blips: List[BlipEvent] = []

    for start_i, end_i in gas_pulses:
        # Precisa coincidir com frenagem (freio pisado durante o pulso)
        freio_no_pulso = any(ch.brake[j] > PEDAL_ON for j in range(start_i, end_i + 1) if j < len(ch.brake))
        if not freio_no_pulso:
            continue

        t_start = instante(start_i)
        t_end = instante(end_i)
        dur_s = max(0.01, t_end - t_start)
        # Um golpe de punta-taco é rápido: entre ~0.04s e 0.58s.
        # Acima de 0.60s é pé preso/arrastando no acelerador, não blip de redução.
        if dur_s < 0.04 or dur_s > 0.58:
            continue

        # Verifica marcha antes e depois (janela de ~0.5s ao redor)
        w_before = max(0, start_i - 30)
        w_after = min(n, end_i + 30)

        gears_b = [LapChannels.gear_number(ch.gear[j]) for j in range(w_before, start_i)
                   if j < len(ch.gear) and LapChannels.gear_number(ch.gear[j]) is not None]
        gears_a = [LapChannels.gear_number(ch.gear[j]) for j in range(end_i, w_after)
                   if j < len(ch.gear) and LapChannels.gear_number(ch.gear[j]) is not None]

        g_before = gears_b[-1] if gears_b else None
        g_after = gears_a[0] if gears_a else None
        has_downshift = (g_before is not None and g_after is not None and g_after < g_before)

        # Verifica embreagem (se o canal existir)
        has_clutch = False
        if hasattr(ch, "clutch") and ch.clutch:
            c_win = ch.clutch[max(0, start_i - 15):min(len(ch.clutch), end_i + 15)]
            if c_win and max(c_win) > 0.15:
                has_clutch = True

        # Verifica pulso de RPM enquanto desacelera
        rpm_spike = 0.0
        if ch.rpm and len(ch.rpm) > end_i:
            rpm_spike = max(ch.rpm[start_i:end_i + 1]) - ch.rpm[start_i]

        v_start = ch.speed[start_i] if start_i < len(ch.speed) else 0.0
        v_end = ch.speed[end_i] if end_i < len(ch.speed) else 0.0
        decelerando = (v_end <= v_start + 8.0)
        is_rpm_blip = (rpm_spike >= BLIP_MIN_RPM and decelerando)

        if not (has_downshift or has_clutch or is_rpm_blip):
            continue

        # Calcula a oscilação do freio durante o blip:
        b_ref = ch.brake[start_i] if start_i < len(ch.brake) else 0.0
        if start_i > 0 and start_i - 1 < len(ch.brake):
            b_ref = max(b_ref, ch.brake[start_i - 1])
        b_min = min(ch.brake[j] for j in range(start_i, end_i + 1) if j < len(ch.brake))
        b_drop = max(0.0, b_ref - b_min)

        peak_g = max(ch.gas[j] for j in range(start_i, end_i + 1) if j < len(ch.gas))
        peak_idx = start_i + [ch.gas[j] for j in range(start_i, end_i + 1) if j < len(ch.gas)].index(peak_g)

        blips.append(BlipEvent(
            start_idx=start_i,
            end_idx=end_i,
            peak_idx=peak_idx,
            peak_gas=peak_g,
            duration_s=dur_s,
            start_m=metro(start_i),
            end_m=metro(end_i),
            gear_before=g_before,
            gear_after=g_after,
            rpm_spike=rpm_spike,
            brake_drop=b_drop,
            is_downshift=has_downshift,
            clean=(b_drop < 0.18)
        ))

    return blips


def punta_taco_analysis(ch: LapChannels,
                        blips: Optional[List[BlipEvent]] = None) -> PuntaTacoReport:
    """
    Balanço completo da técnica de punta-taco / rev-matching na volta.

    `blips` é o resultado de `detect_punta_tacos`, para quem já o tem: achar
    os golpes varre a volta inteira, e o balanço do fim da volta pede a mesma
    lista em quatro lugares.
    """
    if not ch.has("brake"):
        return PuntaTacoReport()

    if blips is None:
        blips = detect_punta_tacos(ch)

    total_downshifts = 0
    if len(ch.gear) >= 2:
        last_g = LapChannels.gear_number(ch.gear[0])
        for i in range(1, len(ch.gear)):
            g = LapChannels.gear_number(ch.gear[i])
            if g is not None and last_g is not None and g < last_g:
                spd = ch.speed[i] if i < len(ch.speed) else 0.0
                if spd >= 30.0:
                    total_downshifts += 1
            if g is not None:
                last_g = g

    clean_count = sum(1 for b in blips if b.clean)
    unstable_count = sum(1 for b in blips if not b.clean)

    worst_drop = 0.0
    worst_drop_m = None
    for b in blips:
        if b.brake_drop > worst_drop:
            worst_drop = b.brake_drop
            worst_drop_m = b.start_m

    heel_and_toe = len(blips) >= 2 or (len(blips) >= 1 and (total_downshifts <= 2 or len(blips) / max(1, total_downshifts) >= 0.4))

    return PuntaTacoReport(
        total_downshifts=total_downshifts,
        matched_blips=len(blips),
        clean_blips=clean_count,
        unstable_blips=unstable_count,
        worst_brake_drop=worst_drop,
        worst_drop_m=worst_drop_m,
        heel_and_toe_detected=heel_and_toe,
        blips=blips
    )


def unwanted_brake_throttle_overlap(
        ch: LapChannels,
        blips: Optional[List[BlipEvent]] = None) -> Optional[float]:
    """
    Fração das amostras de frenagem com acelerador acionado FORA de punta-taco.

    Se o piloto fez punta-taco para reduzir marcha, esses golpes não são
    sobreposição involuntária ("pé preso") — são técnica de pilotagem.
    """
    if not ch.has("gas", "brake"):
        return None
    freando = [i for i, b in enumerate(ch.brake) if b > PEDAL_ON]
    if len(freando) < MIN_SAMPLES:
        return None
    if blips is None:
        blips = detect_punta_tacos(ch)
    if not blips:
        return brake_throttle_overlap(ch)
    blip_indices = {i for b in blips for i in range(b.start_idx, b.end_idx + 1)}

    unwanted = sum(1 for i in freando
                   if i < len(ch.gas) and ch.gas[i] > PEDAL_ON and i not in blip_indices)
    return unwanted / len(freando)


def brake_throttle_overlap(ch: LapChannels) -> Optional[float]:
    """
    Fração das amostras de frenagem em que o acelerador também estava pisado.

    Um pouco de sobreposição é técnica (manter o turbo, estabilizar o eixo);
    muito é pé preso — o carro freia e acelera ao mesmo tempo e o tempo some
    sem aparecer em nenhum gráfico isolado.
    """
    if not ch.has("gas", "brake"):
        return None
    freando = [i for i, b in enumerate(ch.brake) if b > PEDAL_ON]
    if len(freando) < MIN_SAMPLES:
        return None
    juntos = sum(1 for i in freando if i < len(ch.gas) and ch.gas[i] > PEDAL_ON)
    return juntos / len(freando)


class BrakeReport:
    """
    Como o freio foi USADO ao longo da volta — duas falhas diferentes.

    `jitter_zones` são as freadas em que o piloto REPISOU depois de começar a
    soltar. `abrupt_zones` são as freadas em que ele largou o pedal DE UMA VEZ.
    São erros distintos e com correções distintas: o primeiro balança o carro
    na transição, o segundo tira carga do eixo dianteiro justo quando a curva
    precisa dela, e o carro para de girar na entrada.

    `abrupt_zones` fica None quando não deu para medir — a medida precisa do
    canal de tempo, e ghost antigo pode não ter.
    """

    __slots__ = ("zones", "jitter_zones", "abrupt_zones")

    def __init__(self, zones: int = 0, jitter_zones: int = 0,
                 abrupt_zones: Optional[int] = None):
        self.zones = zones                  # freadas da volta
        self.jitter_zones = jitter_zones    # quantas tiveram repisada
        self.abrupt_zones = abrupt_zones    # quantas foram largadas de uma vez

    @property
    def fraction(self) -> float:
        return self.jitter_zones / self.zones if self.zones else 0.0

    @property
    def abrupt_fraction(self) -> Optional[float]:
        if self.abrupt_zones is None or not self.zones:
            return None
        return self.abrupt_zones / self.zones


class BrakeZone:
    """
    UMA freada da volta, com onde ela aconteceu e o que houve nela.

    Existe para o engenheiro poder dizer o LUGAR. As medidas por volta
    ("repisada em 5 das 12 freadas") descrevem um vício corretamente, mas o
    piloto não tem o que fazer com elas: numa volta de dois minutos, saber que
    algo acontece "em 40% das freadas" não diz em qual curva chegar diferente.
    """

    __slots__ = ("start_m", "end_m", "peak_brake", "peak_m", "jitter",
                 "jitter_depth", "abrupt", "release_s", "abs_peak", "samples",
                 "overlap_samples", "_min_after_release", "blip_samples",
                 "unwanted_overlap_samples", "punta_taco_count", "worst_brake_drop")

    def __init__(self, start_m: float = 0.0):
        self.start_m = start_m          # onde o pé encostou no freio
        self.end_m = start_m            # onde saiu
        self.peak_brake = 0.0           # maior pressão da freada (0..1)
        self.peak_m = start_m           # e em que metro ela aconteceu
        self.jitter = False             # repisou depois de começar a soltar
        #: TAMANHO da repisada (fração do curso do pedal). É o que mede a
        #: gravidade: soltar até 60% e voltar a 85% incomoda; soltar até 35% e
        #: voltar a 85% joga o carro. Sem esta medida, doze freadas marcadas
        #: com o mesmo booleano empatavam e o recado apontava uma qualquer.
        self.jitter_depth = 0.0
        self.abrupt = False             # largou o pedal de uma vez
        self.release_s = None           # tempo do freio forte até o pé fora
        self.abs_peak = 0.0             # maior atuação do ABS nesta freada
        self.samples = 0                # amostras com o freio pisado
        self.overlap_samples = 0        # e quantas delas com o gás também
        self._min_after_release = None  # menor pressão desde que começou a soltar
        self.blip_samples = 0           # amostras de acelerador em punta-taco
        self.unwanted_overlap_samples = 0  # amostras de acelerador fora de punta-taco
        self.punta_taco_count = 0       # reduções com punta-taco nesta freada
        self.worst_brake_drop = 0.0     # maior oscilação de freio durante punta-taco

    @property
    def overlap_fraction(self) -> float:
        """Fração desta freada em que o acelerador também estava pisado."""
        return self.overlap_samples / self.samples if self.samples else 0.0

    @property
    def unwanted_overlap_fraction(self) -> float:
        """Fração desta freada em que o acelerador estava pisado FORA do punta-taco."""
        return self.unwanted_overlap_samples / self.samples if self.samples else 0.0

    @property
    def corner_anchor_m(self) -> float:
        """
        A metragem que diz PARA QUAL CURVA esta freada foi.

        É o fim da freada, não o pico. Toda freada termina na entrada da curva
        que a motivou, então o fim aponta essa curva com precisão. O pico não:
        numa sequência, o pico da freada para a curva seguinte cai dentro da
        curva anterior, e o recado saía dizendo "na saída da Curva 5" para um
        erro que o piloto comete freando para a Curva 6.
        """
        return self.end_m


def brake_zones(ch: LapChannels,
                blips: Optional[List[BlipEvent]] = None) -> List[BrakeZone]:
    """
    Separa a volta em freadas e mede cada uma delas isoladamente.

    Uma freada começa quando o pedal passa de PEDAL_ON e termina quando o pé
    sai. Os erros são marcados uma vez por freada — repisar duas vezes na
    mesma freada é o mesmo erro, não dois.

    É a base de toda a localização dos recados: cada zona carrega a sua
    metragem, e `core/corner_analysis.corner_at` traduz metragem em nome de
    curva.

    Repisar é voltar a pisar DEPOIS de começar a soltar, e só começou a soltar
    quem já tinha chegado a uma pressão de verdade e desceu dela. Contar
    qualquer respiro da pressão acusava de repisada quem freava progressivo.
    """
    if not ch.brake or not ch.distance:
        return []

    if blips is None:
        blips = detect_punta_tacos(ch)
    blip_indices = {idx for b in blips for idx in range(b.start_idx, b.end_idx + 1)}

    tem_tempo = bool(ch.times)
    zonas: List[BrakeZone] = []
    zona = None
    soltando = False
    minimo = 1.0
    t_forte = None

    def metro(i):
        return ch.distance[i] if i < len(ch.distance) else 0.0

    def instante(i):
        return ch.times[i] if tem_tempo and i < len(ch.times) else None

    for i, valor in enumerate(ch.brake):
        if valor < PEDAL_ON:
            if zona is not None:
                zona.end_m = metro(i)
                # Soltura seca: do freio forte ao pedal solto num piscar. Tira
                # carga da dianteira justo quando a curva precisa dela.
                if zona.peak_brake >= BRAKE_HARD and t_forte is not None:
                    t_fim = instante(i)
                    if t_fim is not None:
                        zona.release_s = t_fim - t_forte
                        zona.abrupt = 0 <= zona.release_s <= ABRUPT_RELEASE_S
                zonas.append(zona)
            zona = None
            soltando = False
            minimo = 1.0
            t_forte = None
            continue

        if zona is None:
            zona = BrakeZone(start_m=metro(i))
        elif not soltando:
            if (zona.peak_brake >= RELEASE_MIN_PEAK
                    and valor <= zona.peak_brake - RELEASE_MIN_DROP):
                soltando = True
                minimo = valor
        elif valor < minimo:
            minimo = valor
        elif valor > minimo + BRAKE_STEP:
            # A profundidade é quanto o pedal SUBIU de volta a partir do
            # ponto mais aliviado. Guarda a maior repisada da freada.
            zona.jitter = True
            zona.jitter_depth = max(zona.jitter_depth, valor - minimo)

        if valor > zona.peak_brake:
            zona.peak_brake = valor
            zona.peak_m = metro(i)
        if valor >= BRAKE_HARD:
            t_forte = instante(i)
        if i < len(ch.abs_intervention):
            zona.abs_peak = max(zona.abs_peak, ch.abs_intervention[i])
        zona.samples += 1
        if i < len(ch.gas) and ch.gas[i] > PEDAL_ON:
            zona.overlap_samples += 1
            if i in blip_indices:
                zona.blip_samples += 1
            else:
                zona.unwanted_overlap_samples += 1
        zona.end_m = metro(i)

    if zona is not None:
        zonas.append(zona)

    for b in blips:
        for z in zonas:
            if (z.start_m <= b.start_m <= z.end_m) or (z.start_m <= b.end_m <= z.end_m):
                z.punta_taco_count += 1
                z.worst_brake_drop = max(z.worst_brake_drop, b.brake_drop)

    return zonas


def rank_zones(zones: List[BrakeZone], attr: str) -> List[BrakeZone]:
    """
    As freadas que acusam um problema, da PIOR para a menos pior.

    Cada defeito tem a sua medida de gravidade, e nenhuma delas é o booleano:

      * `jitter`  — o tamanho da repisada. Voltar de 60% a 85% incomoda;
        voltar de 35% a 85% joga o carro.
      * `abrupt`  — o tempo da soltura. Quanto MENOR, pior: 0.02 s é o pé
        pulando fora do pedal, 0.14 s já é quase progressivo.
      * o resto     — o próprio valor do campo (fração, pico de ABS).

    Existe como função única porque duas partes do código precisam da mesma
    ordem: quem escolhe a pior freada e quem procura a pior freada que dê
    para localizar. Se as duas ordenassem por conta própria, o painel poderia
    apontar uma curva e a voz dizer outra.
    """
    candidatas = [z for z in zones if getattr(z, attr, None)]
    if not candidatas:
        return []
    if attr == "jitter":
        # Desempate pela pressão: repisar numa freada forte custa mais.
        return sorted(candidatas, key=lambda z: (-z.jitter_depth, -z.peak_brake))
    if attr == "abrupt":
        return sorted(candidatas,
                      key=lambda z: (z.release_s if z.release_s is not None
                                     else ABRUPT_RELEASE_S, -z.peak_brake))
    return sorted(candidatas, key=lambda z: -float(getattr(z, attr)))


def worst_zone(zones: List[BrakeZone], attr: str) -> Optional[BrakeZone]:
    """A freada que mais acusa um problema — é dela que o recado fala."""
    ordenadas = rank_zones(zones, attr)
    return ordenadas[0] if ordenadas else None


def brake_release_report(
        ch: LapChannels,
        zonas: Optional[List[BrakeZone]] = None) -> Optional[BrakeReport]:
    """
    Como cada freada da volta terminou: com repisada, largada de uma vez, ou
    aliviada progressivamente (que é o certo).

    A conta é por FREADA, não por evento: uma pista de dezoito curvas teria
    naturalmente mais degraus que uma de oito, e o número absoluto faria o
    engenheiro reclamar mais de Spa que de Interlagos sem motivo. Uma marcação
    por freada já basta — o que importa é em que fração das freadas o problema
    aparece.

    A soltura é medida em TEMPO, não em derivada instantânea: o tempo que o
    pedal levou para sair da freada forte até solto é estável mesmo com pedal
    ruidoso, e é o número que o piloto entende ("meio segundo" contra "de uma
    vez").

    O resumo da volta e a lista de zonas saem da MESMA varredura
    (`brake_zones`): o painel e a voz nunca podem discordar sobre quantas
    freadas tiveram repisada.
    """
    if not ch.has("brake"):
        return None

    if zonas is None:
        zonas = brake_zones(ch)
    mede_soltura = ch.has("times")
    rep = BrakeReport(abrupt_zones=0 if mede_soltura else None)
    rep.zones = len(zonas)
    rep.jitter_zones = sum(1 for z in zonas if z.jitter)
    if mede_soltura:
        rep.abrupt_zones = sum(1 for z in zonas if z.abrupt)
    return rep if rep.zones >= MIN_BRAKE_ZONES else None


def peak_brake(ch: LapChannels, i0: int = 0, i1: Optional[int] = None) -> Optional[float]:
    """Maior pressão de freio no trecho (0..1)."""
    if not ch.brake:
        return None
    trecho = ch.brake[i0:i1 if i1 is not None else len(ch.brake)]
    return max(trecho) if trecho else None


def is_flat_out(ch: LapChannels, i0: int, i1: int) -> Optional[bool]:
    """A curva foi feita sem tocar no freio?"""
    trecho = ch.brake[i0:i1]
    if len(trecho) < 5:
        return None
    return max(trecho) <= PEDAL_ON


# ---------------------------------------------------------------------------
# Volante
# ---------------------------------------------------------------------------

def steering_rate(ch: LapChannels) -> Optional[float]:
    """
    Velocidade média do volante nos trechos de curva, em graus por segundo.

    Comparada com a mesma medida da volta de referência, é o número que separa
    "entrou suave" de "jogou o carro para dentro".
    """
    if not ch.has("steer", "times"):
        return None
    taxas = []
    limite = max((abs(s) for s in ch.steer), default=0.0) * 0.15
    for i in range(1, min(len(ch.steer), len(ch.times))):
        dt = ch.times[i] - ch.times[i - 1]
        if dt <= 0 or dt > 0.2:                 # buraco na gravação
            continue
        if abs(ch.steer[i]) < limite:
            continue                            # reta: não conta
        taxas.append(abs(ch.steer[i] - ch.steer[i - 1]) / dt)
    return _mean(taxas)


def _understeer_reference(ch: LapChannels):
    """
    A régua do subesterço nesta volta: `(volante, {faixa de velocidade: G})`.

    O G que o carro consegue fazer depende da velocidade: com asa, a curva de
    alta faz o dobro do grampo. Medido contra o maior G da volta, todo grampo
    de um carro de downforce aparecia como subesterço. Cada faixa é medida
    contra ela mesma, com o piso de GLAT_SLOW_FLOOR para uma curva feita
    inteira escorregando não virar a própria referência.
    """
    if not ch.has("steer", "g_lat", "speed"):
        return None
    andando = [(abs(s), abs(g), v)
               for s, g, v in zip(ch.steer, ch.g_lat, ch.speed)
               if v >= MIN_SPEED_KMH]
    steer_ref = _percentile((s for s, _, _ in andando), ROBUST_PERCENTILE)
    glat_ref = _percentile((g for _, g, _ in andando), ROBUST_PERCENTILE)
    if steer_ref <= 0 or glat_ref <= 0:
        return None
    por_faixa: Dict[int, List[float]] = {}
    for _, g, v in andando:
        por_faixa.setdefault(int(v // SPEED_BAND_KMH), []).append(g)
    piso = glat_ref * GLAT_SLOW_FLOOR
    faixas = {
        faixa: (max(piso, _percentile(gs, ROBUST_PERCENTILE))
                if len(gs) >= MIN_SAMPLES else glat_ref)
        for faixa, gs in por_faixa.items()}
    return steer_ref, faixas


def understeer_fraction(ch: LapChannels, i0: int = 0,
                        i1: Optional[int] = None,
                        min_samples: int = None,
                        reference=None) -> Optional[float]:
    """
    Fração das amostras com MUITO volante e POUCO G lateral.

    É a assinatura do subesterço visto de fora: o piloto vira mais, o carro não
    vira mais. Comparar com o que a própria volta mostra deixa a medida
    independente do carro e da pista.

    `i0`/`i1` limitam a medida a um trecho — é assim que se mede curva por
    curva. A régua continua sendo a da VOLTA INTEIRA (`_understeer_reference`,
    que `reference` evita recalcular), de propósito: dentro de uma curva só, o
    maior volante e o maior G são os daquela curva, e a fração daria alta em
    toda curva da pista.
    """
    if reference is None:
        reference = _understeer_reference(ch)
    if reference is None:
        return None
    steer_ref, glat_por_faixa = reference

    n = min(len(ch.steer), len(ch.g_lat), len(ch.speed))
    fim = n if i1 is None else min(n, i1)
    inicio = max(0, i0)

    virando, travado = 0, 0
    for i in range(inicio, fim):
        if ch.speed[i] < MIN_SPEED_KMH:
            continue
        if abs(ch.steer[i]) < steer_ref * STEER_HIGH_FRACTION:
            continue
        virando += 1
        glat_ref = glat_por_faixa[int(ch.speed[i] // SPEED_BAND_KMH)]
        if abs(ch.g_lat[i]) < glat_ref * GLAT_LOW_FRACTION:
            travado += 1
    minimo = MIN_SAMPLES // 2 if min_samples is None else min_samples
    if virando < minimo:
        return None
    return travado / virando


def worst_understeer_corner(ch: LapChannels, corners, track_length: float):
    """
    A curva em que o carro mais deixou de virar, e a fração dela.

    Devolve `(corner, fração)` ou `(None, None)`. É o que troca "subesterço em
    38% do tempo de curva" — verdadeiro e inútil — por "o carro não está
    virando na entrada da Curva 7", que diz onde chegar diferente.

    O mínimo de amostras por curva é menor que o da volta: uma curva de
    segunda marcha tem poucas amostras de volante alto, e exigir o mínimo da
    volta inteira descartaria justamente as curvas lentas, que são onde o
    subesterço mais aparece.
    """
    if not corners or track_length <= 0 or not ch.distance:
        return None, None
    reference = _understeer_reference(ch)
    if reference is None:
        return None, None
    pior, pior_frac = None, None
    for corner in corners:
        i0, i1 = ch.corner_window(corner, track_length)
        if i1 - i0 < 5:
            continue
        frac = understeer_fraction(ch, i0, i1, min_samples=8,
                                   reference=reference)
        if frac is None:
            continue
        if pior_frac is None or frac > pior_frac:
            pior, pior_frac = corner, frac
    return pior, pior_frac


def worst_tc_corner(ch: LapChannels, corners, track_length: float,
                    threshold: float):
    """
    A curva em que o controle de tração mais cortou, e em quantas amostras.

    Devolve `(corner, amostras)` ou `(None, 0)`. Cada corte é da última curva
    cujo início ficou para trás: a tração some abrindo o gás do ápice em
    diante, e boa parte disso já é reta. Perguntar "que curva está perto"
    daria a resposta errada — a mais próxima costuma ser a SEGUINTE. Longe
    demais do fim da curva o corte não é mais da saída dela (uma lombada no
    fim da reta) e não conta para ninguém.
    """
    if not corners or track_length <= 0 or not ch.distance:
        return None, 0
    inicios = [c.start_m(track_length) for c in corners]
    contagem = [0] * len(corners)
    for metros, corte in zip(ch.distance, ch.tc_intervention):
        if corte < threshold:
            continue
        # -1 (antes da primeira curva) cai na última: a pista é um círculo
        k = bisect.bisect_right(inicios, metros) - 1
        if (metros - corners[k].end_m(track_length)) % track_length <= TC_EXIT_M \
                or metros <= corners[k].end_m(track_length):
            contagem[k] += 1
    maior = max(contagem)
    if maior == 0:
        return None, 0
    return corners[contagem.index(maior)], maior


# ---------------------------------------------------------------------------
# Motor e transmissão
# ---------------------------------------------------------------------------

class ShiftReport:
    """Resumo das trocas de marcha da volta."""

    __slots__ = ("upshifts", "early", "on_limiter", "worst_early_rpm", "max_rpm")

    def __init__(self, upshifts=0, early=0, on_limiter=0,
                 worst_early_rpm=None, max_rpm=0.0):
        self.upshifts = upshifts
        self.early = early                      # trocas abaixo da faixa de potência
        self.on_limiter = on_limiter            # amostras batendo no corte
        self.worst_early_rpm = worst_early_rpm
        self.max_rpm = max_rpm

    @property
    def early_fraction(self) -> float:
        return self.early / self.upshifts if self.upshifts else 0.0


def shift_report(ch: LapChannels, max_rpm: float) -> Optional[ShiftReport]:
    """
    Onde as marchas foram trocadas em relação à faixa útil do motor.

    `max_rpm` vem do bloco estático do carro — sem ele não há como saber se
    7.000 giros é cedo ou tarde.

    Só entram as trocas entre marchas engatadas e com o pé embaixo: engatar a
    primeira na saída do box e subir uma marcha a meio gás na curva não dizem
    nada sobre onde o piloto troca na reta.
    """
    if not ch.has("rpm", "gear") or not max_rpm or max_rpm <= 0:
        return None

    rep = ShiftReport(max_rpm=max_rpm)
    n = min(len(ch.rpm), len(ch.gear))
    tem_gas = ch.has("gas")
    for i in range(1, n):
        if ch.rpm[i] >= max_rpm * LIMITER_FRACTION:
            rep.on_limiter += 1
        if ch.gear[i] <= ch.gear[i - 1] or ch.gear[i - 1] < 2:
            continue                            # não é subida de marcha
        if tem_gas and i - 1 < len(ch.gas) and ch.gas[i - 1] <= SHIFT_MIN_GAS:
            continue
        rep.upshifts += 1
        # O RPM da troca é o do quadro ANTERIOR: no quadro da troca ele já caiu.
        rpm_troca = ch.rpm[i - 1]
        if rpm_troca < max_rpm * EARLY_SHIFT_FRACTION:
            rep.early += 1
            if rep.worst_early_rpm is None or rpm_troca < rep.worst_early_rpm:
                rep.worst_early_rpm = rpm_troca
    return rep if rep.upshifts else None


def gear_at(ch: LapChannels, meters: float) -> Optional[int]:
    """Marcha engatada numa metragem da volta (1, 2, 3... ou None)."""
    if not ch.gear:
        return None
    i = ch.index_at(meters)
    if i is None or i >= len(ch.gear):
        return None
    return LapChannels.gear_number(ch.gear[i])


def speed_at(ch: LapChannels, meters: float) -> Optional[float]:
    """Velocidade numa metragem da volta, em km/h."""
    if not ch.speed:
        return None
    i = ch.index_at(meters)
    if i is None or i >= len(ch.speed):
        return None
    return ch.speed[i]


# ---------------------------------------------------------------------------
# Traçado
# ---------------------------------------------------------------------------

def line_deviation_m(lap: LapChannels, ref: LapChannels,
                     start_m: float, end_m: float) -> Optional[float]:
    """
    Distância média, em metros, entre a linha da volta e a da referência num
    trecho.

    As duas voltas são casadas por metragem percorrida, não por tempo: é o
    único jeito de comparar traçado sem que a diferença de velocidade
    contamine a medida.
    """
    if not (lap.car_x and lap.car_z and ref.car_x and ref.car_z):
        return None
    if not (lap.distance and ref.distance):
        return None

    i0, i1 = lap.window(start_m, end_m)
    if i1 - i0 < 5:
        return None

    desvios = []
    for i in range(i0, i1):
        if i >= len(lap.car_x) or i >= len(lap.car_z):
            break
        j = ref.index_at(lap.distance[i])
        if j is None or j >= len(ref.car_x) or j >= len(ref.car_z):
            continue
        dx = lap.car_x[i] - ref.car_x[j]
        dz = lap.car_z[i] - ref.car_z[j]
        desvios.append(math.hypot(dx, dz))
    if len(desvios) < 5:
        return None
    return _mean(desvios)


# ---------------------------------------------------------------------------
# Trail Braking (Transição Freio vs. Volante)
# ---------------------------------------------------------------------------

@dataclasses.dataclass
class TrailBrakingAnalysis:
    """Diagnóstico forense da fase de transição de trail braking de uma curva."""
    corner_name: str = ""
    corner_index: int = 0
    start_m: float = 0.0
    end_m: float = 0.0
    has_trail: bool = False
    coactivation_samples: int = 0
    coactivation_duration_s: float = 0.0
    coactivation_pct: float = 0.0         # % do tempo da fase de entrada com co-ativação
    linearity_score: float = 0.0          # 0.0 a 100.0%
    steer_at_brake_release_deg: float = 0.0
    max_brake_during_turn: float = 0.0    # % (0..100)
    anomalies: List[str] = dataclasses.field(default_factory=list)
    steer_points: List[float] = dataclasses.field(default_factory=list) # Graus (|steer|)
    brake_points: List[float] = dataclasses.field(default_factory=list) # % (0..100)
    distance_points: List[float] = dataclasses.field(default_factory=list)


def analyze_corner_trail_braking(
    ch: LapChannels,
    start_m: float,
    end_m: float,
    apex_m: Optional[float] = None,
    corner_name: str = "",
    corner_index: int = 0,
    lookback_m: float = 80.0
) -> Optional[TrailBrakingAnalysis]:
    """
    Analisa o Trail Braking durante a fase de entrada da curva (desde a aproximação
    até o ápice ou fim da curva).

    Identifica a fase de transição entre o início do esterçamento e o ponto de soltura
    do freio (co-ativação de freio > 5% e ângulo de volante > 5°).
    Calcula a linearidade da descompressão do freio versus o aumento do ângulo de volante.
    Detecta anomalias como:
      - "Freio largado em degrau antes do ápice"
      - "Freio retido em linha reta sem rotação do volante"
    """
    if isinstance(ch, dict):
        ch = LapChannels(ch)
    if not (ch.distance and ch.brake and ch.steer and ch.times):
        return None

    window_start = max(0.0, start_m - lookback_m)
    window_end = apex_m if (apex_m and apex_m > start_m) else (start_m + (end_m - start_m) * 0.6)
    if window_end <= window_start:
        window_end = end_m

    i0, i1 = ch.window(window_start, window_end)
    if i1 - i0 < 4:
        return None

    steers_deg = []
    brakes_pct = []
    dists = []
    times = []

    coactive_indices = []
    max_brake_turn = 0.0
    steer_at_release = 0.0

    step_release_detected = False
    straight_brake_samples = 0
    total_braking_samples = 0

    for i in range(i0, i1):
        if i >= len(ch.steer) or i >= len(ch.brake) or i >= len(ch.times):
            break

        b = float(ch.brake[i])
        st = abs(float(ch.steer[i]))
        t = float(ch.times[i])
        d = float(ch.distance[i]) if i < len(ch.distance) else 0.0

        b_pct = b * 100.0
        steers_deg.append(st)
        brakes_pct.append(b_pct)
        dists.append(d)
        times.append(t)

        if b > 0.05:
            total_braking_samples += 1
            if st <= 5.0:
                straight_brake_samples += 1

        # Co-ativação: freio > 5% (0.05) e |volante| > 5°
        if b > 0.05 and st > 5.0:
            coactive_indices.append(len(steers_deg) - 1)
            if b_pct > max_brake_turn:
                max_brake_turn = b_pct

        # Detecção de degrau abrupto na descompressão (soltura brusca antes do ápice com volante virado)
        if len(brakes_pct) >= 2:
            prev_b = brakes_pct[-2]
            prev_st = steers_deg[-2]
            dt = t - times[-2] if len(times) >= 2 else 0.016
            if dt > 0 and (prev_b - b_pct) > 28.0 and dt < 0.12 and prev_st > 5.0:
                step_release_detected = True

    # Ponto de soltura do freio (quando cai abaixo de 5%)
    for idx in range(len(brakes_pct) - 1):
        if brakes_pct[idx] >= 5.0 and brakes_pct[idx + 1] < 5.0:
            steer_at_release = steers_deg[idx + 1]
            break

    n_samples = len(steers_deg)
    has_trail = len(coactive_indices) >= 3
    coact_dur = 0.0
    if has_trail:
        t_first = times[coactive_indices[0]]
        t_last = times[coactive_indices[-1]]
        coact_dur = max(0.0, t_last - t_first)

    coact_pct = (len(coactive_indices) / n_samples * 100.0) if n_samples else 0.0

    # Índice de linearidade da transição
    linearity_score = 0.0
    if has_trail and len(coactive_indices) >= 3:
        sub_brakes = [brakes_pct[idx] for idx in coactive_indices]
        sub_steers = [steers_deg[idx] for idx in coactive_indices]

        mean_b = sum(sub_brakes) / len(sub_brakes)
        mean_s = sum(sub_steers) / len(sub_steers)
        var_b = sum((b - mean_b) ** 2 for b in sub_brakes)
        var_s = sum((s - mean_s) ** 2 for s in sub_steers)
        cov_bs = sum((sub_brakes[k] - mean_b) * (sub_steers[k] - mean_s) for k in range(len(sub_brakes)))

        if var_b > 1e-4 and var_s > 1e-4:
            r = cov_bs / math.sqrt(var_b * var_s)
            if r < 0:
                raw_score = abs(r) * 100.0
            else:
                raw_score = max(5.0, 50.0 - (r * 45.0))
        else:
            raw_score = 65.0

        if step_release_detected:
            raw_score *= 0.65

        linearity_score = max(5.0, min(99.0, round(raw_score, 1)))
    elif not has_trail:
        linearity_score = 0.0

    anomalies = []
    if step_release_detected:
        anomalies.append("Freio largado em degrau antes do ápice")

    if total_braking_samples >= 8 and (straight_brake_samples / total_braking_samples) > 0.88 and not has_trail:
        anomalies.append("Freio retido em linha reta sem rotação do volante")

    if has_trail and linearity_score >= 80.0 and not step_release_detected:
        anomalies.append("Transição suave e progressiva (Trail Braking ideal)")
    elif has_trail and linearity_score < 50.0 and not anomalies:
        anomalies.append("Descompressão de freio irregular durante o esterçamento")
    elif not has_trail and not anomalies:
        anomalies.append("Freada finalizada antes do início do esterçamento (Sem trail braking)")

    return TrailBrakingAnalysis(
        corner_name=corner_name or f"Curva {corner_index}",
        corner_index=corner_index,
        start_m=start_m,
        end_m=end_m,
        has_trail=has_trail,
        coactivation_samples=len(coactive_indices),
        coactivation_duration_s=round(coact_dur, 3),
        coactivation_pct=round(coact_pct, 1),
        linearity_score=linearity_score,
        steer_at_brake_release_deg=round(steer_at_release, 1),
        max_brake_during_turn=round(max_brake_turn, 1),
        anomalies=anomalies,
        steer_points=steers_deg,
        brake_points=brakes_pct,
        distance_points=dists,
    )

