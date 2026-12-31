"""
tests/test_live_coach.py — Disciplina do coach de curva
========================================================

O valor do coach ao vivo não está no que ele fala: está no que ele NÃO fala.
Um coach que abre a boca na entrada da curva, que repete a mesma dica quatro
vezes na mesma volta ou que comenta a volta de retorno aos boxes é desligado
pelo piloto na primeira sessão — e aí não ajuda em nada.

Este teste cobre exatamente essas fronteiras:

  * cala a boca com o carro carregado (freando ou virando de verdade);
  * cala a boca no box, em replay e com o jogo pausado;
  * a dica chega ANTES do ponto de freada, com antecedência proporcional à
    velocidade, e uma vez só por curva por volta;
  * o veredito chega DEPOIS da saída da curva;
  * dois segundos perdidos numa curva não rendem conselho de técnica (foi
    rodada ou tráfego, e o piloto já sabe);
  * volta de box e volta com corte de pista não entram no aprendizado;
  * o alvo de cada curva é a melhor passagem conhecida, própria ou da
    referência — o que faz o coach funcionar sem referência externa.

    python tests/test_live_coach.py
"""

import os
import re
import sys

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(errors="replace")

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.models import TelemetryState
from core import corner_analysis as ca
from core.live_coach import (
    LiveCoach, CornerProfile, dominant_cause, mode_for_session,
    MODE_PRACTICE, MODE_QUALIFY, MODE_RACE,
    CAUSE_BRAKE_EARLY, CAUSE_BRAKE_LATE, CAUSE_VMIN, CAUSE_THROTTLE,
    APPROACH_MIN_M, APPROACH_PREFERRED_LEAD_S, APPROACH_LEAD_S,
    MIN_GAP_S, MAX_MEANINGFUL_LOSS_S, _decimos, _cue_text, speech_s,
)

results = []


def check(name, condition, detail=""):
    results.append((name, bool(condition), detail))


TRACK_LENGTH = 4000.0
#: Duas curvas bem separadas: uma em 25% e outra em 60% da pista
CORNERS = [
    ca.Corner(index=1, name="Ferradura", start=0.25, end=0.32, direction="L"),
    ca.Corner(index=2, name="Pinheirinho", start=0.60, end=0.66, direction="R"),
]


def state(distance, *, speed=250.0, brake=0.0, gas=1.0, g_lat=0.0,
          session="Practice", delta=-0.1, **kw):
    st = TelemetryState(is_connected=True)
    st.track_length = TRACK_LENGTH
    st.distance_traveled = distance
    st.track_position = distance / TRACK_LENGTH
    st.speed_kmh = speed
    st.brake = brake
    st.gas = gas
    st.g_lat = g_lat
    st.session_type = session
    st.delta_time = delta
    for k, v in kw.items():
        setattr(st, k, v)
    return st


def metrics(corner, *, entry, exit_, vmin=110.0, brake_m=None, thr_m=None):
    m = ca.CornerMetrics(corner=corner)
    m.entry_time, m.exit_time = entry, exit_
    m.v_min = vmin
    m.v_min_m = (corner.start + corner.end) / 2 * TRACK_LENGTH
    m.braking_point_m = (brake_m if brake_m is not None
                         else corner.start_m(TRACK_LENGTH) - 100.0)
    m.throttle_point_m = thr_m if thr_m is not None else m.v_min_m + 20.0
    return m


def fresh_coach(*, with_reference=True):
    coach = LiveCoach()
    coach.set_track(CORNERS, TRACK_LENGTH)
    if with_reference:
        # Referência plantada à mão: assim o teste controla os números
        for c in CORNERS:
            coach.ref_metrics[c.index] = metrics(
                c, entry=0.0, exit_=6.0,
                brake_m=c.start_m(TRACK_LENGTH) - 100.0)
        coach._ref_signature = ("plantada",)
    return coach


def teach(coach, corner_index, *, loss_s, cause_offset_m=-20.0, laps=3):
    """Faz o coach aprender que o piloto perde tempo numa curva."""
    corner = next(c for c in CORNERS if c.index == corner_index)
    for i in range(laps):
        lap = metrics(corner, entry=0.0, exit_=6.0 + loss_s,
                      brake_m=corner.start_m(TRACK_LENGTH) - 100.0 + cause_offset_m)
        ref = metrics(corner, entry=0.0, exit_=6.0,
                      brake_m=corner.start_m(TRACK_LENGTH) - 100.0)
        coach.on_lap_completed([ca.CornerComparison(corner=corner, lap=lap,
                                                    ref=ref)])
    return coach.profiles[corner_index]


# ---------------------------------------------------------------------------
# 1. Modo por tipo de sessão
# ---------------------------------------------------------------------------

check("treino livre entra em modo treino",
      mode_for_session(state(0, session="Practice")) == MODE_PRACTICE)
check("classificação entra em modo classificação",
      mode_for_session(state(0, session="Qualify")) == MODE_QUALIFY)
check("hotlap é treino: o piloto sozinho quer ouvir curva por curva",
      mode_for_session(state(0, session="Hotlap")) == MODE_PRACTICE)
check("corrida entra em modo corrida",
      mode_for_session(state(0, session="Race")) == MODE_RACE)
check("sessão com número de voltas definido é corrida, "
      "mesmo sem o nome dizer",
      mode_for_session(state(0, session="", total_laps=12)) == MODE_RACE)


# ---------------------------------------------------------------------------
# 2. Quando o coach TEM que ficar calado
# ---------------------------------------------------------------------------

corner1 = CORNERS[0]
ponto_freio = corner1.start_m(TRACK_LENGTH) - 100.0


def silencio(**kw):
    """Roda o coach num ponto onde ELE FALARIA, com a condição de kw."""
    coach = fresh_coach()
    teach(coach, 1, loss_s=0.30)
    # Ponto de disparo da dica: um pouco antes da freada
    d = ponto_freio - 120.0
    return coach.update(state(d, **kw), {}, now=100.0)


check("não fala com o freio pisado", not silencio(brake=0.6))
check("não fala com o carro virando de verdade", not silencio(g_lat=1.8))
check("não fala parado no box", not silencio(in_pit=True))
check("não fala no pit lane", not silencio(in_pit_lane=True))
check("não fala em replay", not silencio(is_replay=True))
check("não fala com o jogo pausado", not silencio(is_paused=True))
check("...mas fala na reta, com o carro leve", bool(silencio()))


# ---------------------------------------------------------------------------
# 3. A dica chega ANTES da freada
# ---------------------------------------------------------------------------

coach = fresh_coach()
perfil = teach(coach, 1, loss_s=0.30, cause_offset_m=-20.0)
check("o coach aprendeu a causa (freou cedo)",
      perfil.cause == CAUSE_BRAKE_EARLY, f"{perfil.cause} {perfil.cause_value:.0f}m")

disparos = []
for metro in range(0, int(TRACK_LENGTH), 5):
    for adv in coach.update(state(metro), {}, now=metro * 0.1):
        disparos.append((metro, adv))
check("a dica saiu uma vez", len(disparos) == 1,
      str([(m, a.text) for m, a in disparos]))
if disparos:
    metro, adv = disparos[0]
    check("a dica chegou ANTES do ponto de freada",
          metro < ponto_freio, f"dica em {metro} m, freada em {ponto_freio:.0f} m")
    check("a dica chegou com antecedência de sobra",
          ponto_freio - metro >= APPROACH_MIN_M,
          f"{ponto_freio - metro:.0f} m de antecedência")
    # O gatilho é por TEMPO até a freada, não por distância: saindo de uma
    # curva lenta, 250 m de sobra seriam sete segundos, e o piloto esqueceria.
    lead_s = (ponto_freio - metro) / (250.0 / 3.6)
    # E a frase tem de ACABAR antes da freada, com folga para reagir.
    fala_s = speech_s(adv.text)
    check("a antecedência é medida em SEGUNDOS de pista",
          fala_s + 0.8 <= lead_s
          <= max(APPROACH_PREFERRED_LEAD_S, fala_s + APPROACH_LEAD_S) + 0.4,
          f"{lead_s:.1f}s de antecedência para {fala_s:.1f}s de frase")
    check("a dica diz o que fazer e quanto",
          "atrasa a freada" in adv.text and "20 metros" in adv.text, adv.text)
    # Pelo NÚMERO, não pelo nome próprio: é o que casa com a tabela curva a
    # curva e com o número desenhado na faixa do gráfico.
    check("a dica identifica a curva pelo número", "Curva 1" in adv.text, adv.text)
    check("a dica não usa o nome próprio", "Ferradura" not in adv.text, adv.text)

# A antecedência em SEGUNDOS tem que ser parecida em velocidades diferentes —
# é isso que o gatilho por tempo garante e o por distância não garantiria.
leads = {}
for v in (100.0, 180.0, 280.0):
    c = fresh_coach()
    teach(c, 1, loss_s=0.30)
    for metro in range(0, int(TRACK_LENGTH), 4):
        saiu = c.update(state(metro, speed=v), {}, now=metro * 0.1)
        if saiu:
            leads[v] = (ponto_freio - metro) / (v / 3.6)
            break
check("a antecedência em segundos é estável entre 100 e 280 km/h",
      len(leads) == 3 and max(leads.values()) - min(leads.values()) <= 0.3,
      str({int(k): round(v, 1) for k, v in leads.items()}))

# Frase curta sai mais tarde que frase longa: o que se garante é o fim dela
curto, longo = fresh_coach(), fresh_coach()
teach(curto, 1, loss_s=0.30, laps=1)
curto.profiles[1].samples = 3
teach(longo, 1, loss_s=0.30, laps=3)
saida_da_dica = {}
for nome_c, c in (("curta", curto), ("longa", longo)):
    for metro in range(0, int(TRACK_LENGTH), 2):
        saiu = c.update(state(metro), {}, now=metro * 0.1)
        if saiu:
            saida_da_dica[nome_c] = (metro, saiu[0].text)
            break
check("a frase longa sai antes da curta",
      saida_da_dica["longa"][0] < saida_da_dica["curta"][0],
      str(saida_da_dica))

# Brecha que só apareceu em cima da hora: a versão curta ainda serve
tarde = fresh_coach()
teach(tarde, 1, loss_s=0.30)
em_cima = tarde.update(state(ponto_freio - 200.0), {}, now=1.0)   # 2,9 s
check("sem tempo para a frase completa, sai a ordem curta",
      len(em_cima) == 1 and "chegando" in em_cima[0].text
      and speech_s(em_cima[0].text) < 2.9,
      str([a.text for a in em_cima]))

# Segunda volta: a dica pode sair de novo (uma por volta)
coach._last_spoke_at = -999.0
coach.reset_lap()
de_novo = [a for m in range(0, int(TRACK_LENGTH), 5)
           for a in coach.update(state(m), {}, now=1000.0 + m * 0.1)]
check("na volta seguinte a dica volta a sair", len(de_novo) == 1,
      f"{len(de_novo)} recados")


# ---------------------------------------------------------------------------
# 4. Uma dica por curva por volta, e o intervalo mínimo
# ---------------------------------------------------------------------------

coach = fresh_coach()
teach(coach, 1, loss_s=0.30)
teach(coach, 2, loss_s=0.25)
todos = []
for metro in range(0, int(TRACK_LENGTH), 5):
    for adv in coach.update(state(metro), {}, now=metro * 0.5):
        todos.append((metro, adv))
chaves = [a.key for _, a in todos]
check("as duas curvas problemáticas foram avisadas",
      set(chaves) == {"coach_cue:1", "coach_cue:2"}, str(chaves))
check("nenhuma curva foi avisada duas vezes na mesma volta",
      len(chaves) == len(set(chaves)), str(chaves))
tempos = [m * 0.5 for m, _ in todos]
check("respeitou o intervalo mínimo entre recados",
      all(b - a >= MIN_GAP_S for a, b in zip(tempos, tempos[1:])),
      str([round(t, 1) for t in tempos]))

# Em corrida, só a curva pior — e só se a perda for grande
coach = fresh_coach()
teach(coach, 1, loss_s=0.30)
teach(coach, 2, loss_s=0.25)
na_corrida = [a for m in range(0, int(TRACK_LENGTH), 5)
              for a in coach.update(state(m, session="Race", total_laps=10),
                                    {}, now=m * 0.5)]
check("na corrida sai no máximo uma dica por volta",
      len(na_corrida) <= 1, str([a.text for a in na_corrida]))

coach = fresh_coach()
teach(coach, 1, loss_s=0.12)      # perda pequena
pouco = [a for m in range(0, int(TRACK_LENGTH), 5)
         for a in coach.update(state(m, session="Race", total_laps=10),
                               {}, now=m * 0.5)]
check("na corrida uma perda pequena não vira dica", not pouco,
      str([a.text for a in pouco]))
em_treino = fresh_coach()
teach(em_treino, 1, loss_s=0.12)
muito = [a for m in range(0, int(TRACK_LENGTH), 5)
         for a in em_treino.update(state(m), {}, now=m * 0.5)]
check("...mas em treino a MESMA perda vira dica", bool(muito),
      str([a.text for a in muito]))


# ---------------------------------------------------------------------------
# 5. Classificação: só na volta lançada, e sem veredito
# ---------------------------------------------------------------------------

coach = fresh_coach()
teach(coach, 1, loss_s=0.30)
na_saida = [a for m in range(0, int(TRACK_LENGTH), 5)
            for a in coach.update(state(m, session="Qualify", delta=0.0),
                                  {}, now=m * 0.5)]
check("na classificação o coach fica calado fora da volta lançada",
      not na_saida, str([a.text for a in na_saida]))

coach = fresh_coach()
teach(coach, 1, loss_s=0.30)
na_lancada = [a for m in range(0, int(TRACK_LENGTH), 5)
              for a in coach.update(state(m, session="Qualify", delta=-0.2),
                                    {}, now=m * 0.5)]
check("...e fala na volta lançada", bool(na_lancada),
      str([a.text for a in na_lancada]))


# ---------------------------------------------------------------------------
# 6. O veredito na saída da curva
# ---------------------------------------------------------------------------

def lap_telemetry(*, entry_t, exit_t, brake_offset=0.0):
    """
    Telemetria parcial da volta em andamento, cobrindo a curva 1.

    Simples de propósito: o que importa aqui é o tempo de trecho, e é dele
    que o veredito é tirado.
    """
    curva = corner1.start_m(TRACK_LENGTH)
    inicio = curva - ca.SECTION_APPROACH_M      # onde o tempo começa a contar
    fim = corner1.end_m(TRACK_LENGTH)
    n = 400
    dist, times, speed, brake, gas = [], [], [], [], []
    for i in range(n):
        d = (i / (n - 1)) * (fim + 300.0)
        dist.append(d)
        if d <= inicio:
            times.append(entry_t * (d / max(1.0, inicio)))
        elif d <= fim:
            frac = (d - inicio) / max(1.0, fim - inicio)
            times.append(entry_t + (exit_t - entry_t) * frac)
        else:
            times.append(exit_t + (d - fim) * 0.01)
        speed.append(120.0)
        no_freio = (curva - 100.0 + brake_offset) <= d <= curva
        brake.append(0.9 if no_freio else 0.0)
        gas.append(0.0 if no_freio else 1.0)
    return {"times": times, "distance": dist, "speed": speed,
            "brake": brake, "gas": gas}


coach = fresh_coach()
coach.profiles[1].avg_loss_s = 0.20      # já era uma curva problemática
coach.profiles[1].samples = 3
tel = lap_telemetry(entry_t=10.0, exit_t=16.25)     # 6.25 s: 0.25 pior que a ref
saida = corner1.end_m(TRACK_LENGTH)
vereditos = []
for metro in range(int(saida), int(saida) + 200, 5):
    for adv in coach.update(state(metro), tel, now=500.0 + metro * 0.1):
        vereditos.append((metro, adv))
check("o veredito saiu DEPOIS da curva",
      bool(vereditos) and vereditos[0][0] > saida,
      f"saída em {saida:.0f} m, veredito em "
      f"{vereditos[0][0] if vereditos else '-'} m")
if vereditos:
    texto = vereditos[0][1].text
    check("o veredito diz quanto e onde",
          "Perdeu" in texto and "Curva 1" in texto, texto)
    check("o veredito fala em décimos, não em milésimos",
          "décimo" in texto, texto)

# O que ele perdeu E por quê, na mesma frase
coach = fresh_coach()
tel_cedo = lap_telemetry(entry_t=10.0, exit_t=16.25, brake_offset=-20.0)
ditos = [a.text for m in range(int(saida), int(saida) + 200, 5)
         for a in coach.update(state(m), tel_cedo, now=600.0 + m * 0.1)]
# (a amostra é a cada 4 m, então o ponto de freada sai com essa folga)
check("o veredito diz a curva, quanto e POR QUÊ",
      len(ditos) == 1 and re.fullmatch(
          r"Perdeu 2 décimos na Curva 1, freou (1[6-9]|2[0-4]) metros antes", ditos[0]),
      str(ditos))

# Só fala se der tempo de terminar antes da freada seguinte
for freada2, esperado in ((None, 1), (saida + 150.0, 1), (saida + 60.0, 0)):
    coach = fresh_coach()
    if freada2 is not None:
        coach.ref_metrics[2].braking_point_m = freada2
    ditos = [a.text for m in range(int(saida), int(saida) + 200, 5)
             for a in coach.update(state(m, speed=180.0), tel_cedo, now=600.0 + m * 0.1)]
    check(f"freada seguinte em {freada2}: {esperado} veredito(s)",
          len(ditos) == esperado, str(ditos))
    if freada2 == saida + 150.0:
        check("...sem espaço para a causa, sai a versão curta",
              ditos == ["Perdeu 2 décimos na Curva 1"], str(ditos))

# Não coube entre duas curvas coladas: sai na primeira reta, dizendo a curva
coach = fresh_coach()
coach.ref_metrics[2].braking_point_m = saida + 40.0        # emenda na Curva 2
fim2 = CORNERS[1].end_m(TRACK_LENGTH)
ouvido = [(m, a.text) for m in range(int(saida), int(fim2) + 300, 5)
          for a in coach.update(state(m, speed=250.0, g_lat=2.0 if m < fim2 else 0.0),
                                tel_cedo, now=600.0 + (m - saida) * 0.008)]
check("o veredito que não coube espera a próxima reta, com a causa",
      len(ouvido) == 1 and ouvido[0][0] >= fim2
      and "na Curva 1, freou" in ouvido[0][1], str(ouvido))
coach = fresh_coach()
coach.ref_metrics[2].braking_point_m = saida + 40.0
velho = [a.text for m in range(int(saida), int(fim2) + 300, 5)
         for a in coach.update(state(m, g_lat=2.0 if m < fim2 else 0.0), tel_cedo,
                               now=600.0 + (m - saida) * 0.05)]
check("...mas um minuto depois ele já não serve", not velho, str(velho))

# Em treino, TODA curva que custou tempo é comentada, não só duas por volta
muitas = [ca.Corner(index=i, name=f"C{i}", start=0.12 * i, end=0.12 * i + 0.03)
          for i in range(1, 8)]
coach = LiveCoach()
coach.set_track(muitas, TRACK_LENGTH)
for c in muitas:
    coach.ref_metrics[c.index] = metrics(c, entry=0.0, exit_=4.0)
dist = [i * 5.0 for i in range(801)]
trechos = [(c.start_m(TRACK_LENGTH) - ca.SECTION_APPROACH_M, c.end_m(TRACK_LENGTH))
           for c in muitas]
relogio, tempos = 0.0, []
for d in dist:
    dentro = any(a < d <= b for a, b in trechos)
    relogio += 5.0 * (4.2 / (trechos[0][1] - trechos[0][0])) if dentro else 5.0 / 70.0
    tempos.append(relogio)
tel_toda = {"distance": dist, "times": tempos, "speed": [150.0] * 801,
            "brake": [0.0] * 801, "gas": [1.0] * 801}
ouvidas = [a.corner for d, t in zip(dist, tempos)
           for a in coach.update(state(d, speed=150.0), tel_toda, now=t)
           if a.key.startswith("coach_exit")]
check("no treino, as 7 curvas perdidas recebem veredito",
      ouvidas == [1, 2, 3, 4, 5, 6, 7], str(ouvidas))

# Perda absurda: foi incidente, não técnica
coach = fresh_coach()
coach.profiles[1].avg_loss_s = 0.20
coach.profiles[1].samples = 3
tel_rodada = lap_telemetry(entry_t=10.0, exit_t=19.0)   # 3 s perdidos
absurdo = [a for m in range(int(saida), int(saida) + 200, 5)
           for a in coach.update(state(m), tel_rodada, now=900.0 + m * 0.1)]
check("perda absurda numa curva não rende conselho de técnica",
      not [a for a in absurdo if a.key.startswith("coach_exit")],
      str([a.text for a in absurdo]))

# Volta de box: nenhum veredito
coach = fresh_coach()
coach.profiles[1].avg_loss_s = 0.20
coach.profiles[1].samples = 3
coach.update(state(10.0, in_pit_lane=True), {}, now=1000.0)   # passou pelo box
na_volta_de_box = [a for m in range(int(saida), int(saida) + 200, 5)
                   for a in coach.update(state(m), tel, now=1100.0 + m * 0.1)]
check("volta que passou pelo box não recebe veredito nenhum",
      not [a for a in na_volta_de_box if a.key.startswith("coach_exit")],
      str([a.text for a in na_volta_de_box]))


# ---------------------------------------------------------------------------
# 7. Aprendizado: o que entra e o que não entra
# ---------------------------------------------------------------------------

coach = fresh_coach()
lap = metrics(corner1, entry=0.0, exit_=6.5)
ref = metrics(corner1, entry=0.0, exit_=6.0)
cmp_ = ca.CornerComparison(corner=corner1, lap=lap, ref=ref)

coach.on_lap_completed([cmp_], pit_lap=True)
check("volta de box não entra no aprendizado",
      coach.profiles[1].samples == 0, str(coach.profiles[1].samples))
coach.on_lap_completed([cmp_], valid=False)
check("volta suja, sem saber onde, não entra no aprendizado",
      coach.profiles[1].samples == 0, str(coach.profiles[1].samples))
for metro, entra in ((corner1.start_m(TRACK_LENGTH) + 20.0, 0),
                     (corner1.end_m(TRACK_LENGTH) + 40.0, 0),
                     (3500.0, 1)):
    coach = fresh_coach()
    coach.on_lap_completed([cmp_], valid=False, cuts=[metro])
    check(f"corte aos {metro:.0f} m: a Curva 1 {'entra' if entra else 'fica de fora'}",
          coach.profiles[1].samples == entra, str(coach.profiles[1].samples))
    check("...e no balanço da volta, igual",
          len(coach.against_targets([cmp_], [metro])) == entra)
coach = fresh_coach()
coach.on_lap_completed([cmp_])
check("volta boa entra no aprendizado", coach.profiles[1].samples == 1)
check("a melhor passagem do próprio piloto é registrada",
      abs(coach.profiles[1].best_section_s - 6.5) < 1e-9,
      str(coach.profiles[1].best_section_s))
check("...e a referência mais rápida vence como ALVO",
      abs(coach.profiles[1].target_section_s - 6.0) < 1e-9
      and abs(coach.profiles[1].avg_loss_s - 0.5) < 1e-9,
      f"alvo {coach.profiles[1].target_section_s} "
      f"média {coach.profiles[1].avg_loss_s:+.3f}")

# Uma passagem melhor rebaixa o alvo
melhor = metrics(corner1, entry=0.0, exit_=5.8)
coach.on_lap_completed([ca.CornerComparison(corner=corner1, lap=melhor, ref=ref)])
check("uma passagem melhor que a referência vira o novo alvo",
      abs(coach.profiles[1].best_section_s - 5.8) < 1e-9
      and abs(coach.profiles[1].target_section_s - 5.8) < 1e-9,
      f"melhor {coach.profiles[1].best_section_s} "
      f"alvo {coach.profiles[1].target_section_s}")

# Sem referência externa nenhuma, o coach ainda tem alvo
sozinho = LiveCoach()
sozinho.set_track(CORNERS, TRACK_LENGTH)
check("sem referência o coach começa sem alvo", not sozinho.has_reference())
sozinho.on_lap_completed([ca.CornerComparison(
    corner=corner1, lap=metrics(corner1, entry=0.0, exit_=7.0), ref=None)])
check("uma volta medida já dá alvo ao coach", sozinho.has_reference())
sozinho.on_lap_completed([ca.CornerComparison(
    corner=corner1, lap=metrics(corner1, entry=0.0, exit_=7.4), ref=None)])
# A média é móvel com peso 0.5: a primeira volta entrou como 0 (ela mesma virou
# o alvo) e a segunda como +0.4, então a média fica em 0.2. É de propósito — o
# coach acompanha quem está melhorando em vez de cobrar a pior volta para sempre.
check("sem referência externa, o alvo é a melhor passagem do próprio piloto",
      abs(sozinho.profiles[1].target_section_s - 7.0) < 1e-9
      and abs(sozinho.profiles[1].avg_loss_s - 0.2) < 1e-9,
      f"alvo {sozinho.profiles[1].best_section_s:.2f}s "
      f"média {sozinho.profiles[1].avg_loss_s:+.3f}s")

# Opinar exige repetição
uma_vez = LiveCoach()
uma_vez.set_track(CORNERS, TRACK_LENGTH)
uma_vez.on_lap_completed([cmp_])
check("com UMA volta o coach não chama a curva de problema",
      not uma_vez.problem_corners(), str(uma_vez.problem_corners()))
uma_vez.on_lap_completed([cmp_])
check("com duas voltas seguidas perdendo, aí sim",
      [p.index for p in uma_vez.problem_corners()] == [1])


# ---------------------------------------------------------------------------
# 7b. Alvo vindo do histórico: o coach chega na sessão nova já sabendo
# ---------------------------------------------------------------------------

from core.corner_bests import CornerBest

semente = {1: CornerBest(index=1, name="Ferradura", section_s=6.0,
                         braking_point_m=ponto_freio, v_min=115.0,
                         v_min_m=corner1.start_m(TRACK_LENGTH) + 100.0,
                         throttle_point_m=corner1.start_m(TRACK_LENGTH) + 160.0)}

com_historico = LiveCoach()
com_historico.set_track(CORNERS, TRACK_LENGTH)
check("um coach vazio não tem alvo nenhum", not com_historico.has_reference())
check("load_bests devolve quantas curvas semeou",
      com_historico.load_bests(semente) == 1)
check("...e o coach passa a ter alvo sem ter rodado uma volta",
      com_historico.has_reference())
p1 = com_historico.profiles[1]
check("o alvo semeado traz o ponto de freada da boa passagem",
      p1.target_metrics is not None
      and p1.target_metrics.braking_point_m == ponto_freio)
check("curva semeada ainda não é problema: falta medir o piloto de hoje",
      p1.seeded and not p1.is_problem)

# UMA volta hoje já basta
com_historico.on_lap_completed([ca.CornerComparison(
    corner=corner1, lap=metrics(corner1, entry=0.0, exit_=6.28,
                                brake_m=ponto_freio - 22.0), ref=None)])
check("com histórico, UMA volta de hoje já aponta a curva",
      [p.index for p in com_historico.problem_corners()] == [1],
      str([(p.index, round(p.avg_loss_s, 3))
           for p in com_historico.problem_corners()]))
dica_semeada = [a for m in range(0, int(TRACK_LENGTH), 4)
                for a in com_historico.update(state(m), {}, now=m * 0.5)]
cues = [a for a in dica_semeada if a.key.startswith("coach_cue")]
check("...e a dica sai na volta seguinte", len(cues) == 1,
      str([a.text for a in dica_semeada]))
if cues:
    check("a dica semeada aponta a causa medida hoje",
          "atrasa a freada" in cues[0].text, cues[0].text)

# Sem histórico, a mesma volta única não rende dica
sem_historico = LiveCoach()
sem_historico.set_track(CORNERS, TRACK_LENGTH)
sem_historico.on_lap_completed([ca.CornerComparison(
    corner=corner1, lap=metrics(corner1, entry=0.0, exit_=6.28,
                                brake_m=ponto_freio - 22.0), ref=None)])
check("sem histórico, a MESMA volta única não rende dica",
      not sem_historico.problem_corners(),
      str(sem_historico.problem_corners()))

# A dica e o veredito declaram a própria validade
val = fresh_coach()
teach(val, 1, loss_s=0.30)
recados = [a for m in range(0, int(TRACK_LENGTH), 5)
           for a in val.update(state(m), {}, now=m * 0.5)]
check("a dica declara validade curta (vale até a freada)",
      bool(recados) and recados[0].ttl_s is not None and recados[0].ttl_s <= 5.0,
      f"ttl={recados[0].ttl_s if recados else None}")

# reset() não pode jogar o histórico fora sem ser mandado
apos_reset = LiveCoach()
apos_reset.set_track(CORNERS, TRACK_LENGTH)
apos_reset.load_bests(semente)
apos_reset.reset()
check("reset limpa o alvo semeado (é para pista/carro novo)",
      not apos_reset.has_reference())
check("...e semear de novo o traz de volta",
      apos_reset.load_bests(semente) == 1 and apos_reset.has_reference())


# ---------------------------------------------------------------------------
# 8. Causa dominante e texto das frases
# ---------------------------------------------------------------------------

def cmp_com(*, brake=None, vmin=None, thr=None):
    lap = metrics(corner1, entry=0.0, exit_=6.5)
    ref = metrics(corner1, entry=0.0, exit_=6.0)
    if brake is not None:
        lap.braking_point_m = ref.braking_point_m + brake
    if vmin is not None:
        lap.v_min = ref.v_min + vmin
    if thr is not None:
        lap.throttle_point_m = ref.throttle_point_m + thr
    return ca.CornerComparison(corner=corner1, lap=lap, ref=ref)


check("freou antes -> causa é o ponto de freada",
      dominant_cause(cmp_com(brake=-20.0))[0] == CAUSE_BRAKE_EARLY)
check("freou depois -> causa é o ponto de freada",
      dominant_cause(cmp_com(brake=+20.0))[0] == CAUSE_BRAKE_LATE)
check("ponto de freada certo e ápice devagar -> causa é o ápice",
      dominant_cause(cmp_com(brake=0.0, vmin=-6.0))[0] == CAUSE_VMIN)
check("só a retomada atrasada -> causa é a retomada",
      dominant_cause(cmp_com(brake=0.0, thr=+25.0))[0] == CAUSE_THROTTLE)
check("a freada tem prioridade sobre o ápice "
      "(é ela que causa o resto)",
      dominant_cause(cmp_com(brake=-20.0, vmin=-6.0))[0] == CAUSE_BRAKE_EARLY)
check("nada fora do limiar -> nenhuma causa",
      dominant_cause(cmp_com(brake=2.0, vmin=-0.5))[0] == "")

check("décimos são ditos como décimos", _decimos(0.24) == "2 décimos", _decimos(0.24))
check("um décimo no singular", _decimos(0.1) == "1 décimo", _decimos(0.1))
check("acima de um segundo usa segundos com vírgula",
      _decimos(1.35) == "1,4 segundos", _decimos(1.35))
check("perda desprezível não ganha número",
      _decimos(0.01) == "quase nada", _decimos(0.01))

frases = {
    CAUSE_BRAKE_EARLY: "atrasa a freada",
    CAUSE_BRAKE_LATE: "antecipa a freada",
    CAUSE_VMIN: "mais velocidade no ápice",
    CAUSE_THROTTLE: "abre o gás mais cedo",
}
ok_frases = True
for causa, esperado in frases.items():
    p = CornerProfile(index=1, name="Ferradura", cause=causa, cause_value=12.0,
                      avg_loss_s=0.2, samples=3)
    if esperado not in _cue_text("Ferradura", p):
        ok_frases = False
check("cada causa tem uma ordem clara e curta", ok_frases)
sem_causa = CornerProfile(index=1, name="Ferradura", avg_loss_s=0.25, samples=3)
check("sem causa identificada, a dica ainda diz quanto está em jogo",
      "em jogo" in _cue_text("Ferradura", sem_causa),
      _cue_text("Ferradura", sem_causa))


# ---------------------------------------------------------------------------
# 9. Resumo: tempo na mesa
# ---------------------------------------------------------------------------

coach = fresh_coach()
teach(coach, 1, loss_s=0.30)
teach(coach, 2, loss_s=0.20)
resumo = coach.lap_summary()
check("o resumo soma o tempo na mesa",
      resumo is not None and "na mesa" in resumo.text, resumo.text if resumo else "")
check("o resumo cita as curvas que mais pesam",
      resumo is not None and "Curva 2" in resumo.text, resumo.text if resumo else "")
check("o resumo guarda o nome próprio da curva no detalhe",
      resumo is not None and "Ferradura" in resumo.detail,
      resumo.detail if resumo else "")
check("o resumo traz os números no detalhe, para o painel",
      resumo is not None and "melhor" in resumo.detail,
      resumo.detail if resumo else "")
check("o tempo na mesa é a soma das perdas médias",
      abs(coach.time_on_the_table()
          - sum(max(0.0, p.avg_loss_s) for p in coach.profiles.values()
                if p.samples >= 2)) < 1e-9)
limpo = fresh_coach()
check("piloto sem tempo na mesa não recebe resumo", limpo.lap_summary() is None)


# ---------------------------------------------------------------------------
# 9b. O balanço da volta e a voz ocupada
# ---------------------------------------------------------------------------

coach = LiveCoach()
coach.set_track(CORNERS, TRACK_LENGTH)
primeira = ca.CornerComparison(corner=corner1, ref=None,
                               lap=metrics(corner1, entry=0.0, exit_=6.0))
check("primeira volta: não há alvo, e nenhum é inventado",
      coach.against_targets([primeira]) == [])
coach.on_lap_completed([primeira])
recorde = ca.CornerComparison(corner=corner1,
                              lap=metrics(corner1, entry=0.0, exit_=6.3),
                              ref=metrics(corner1, entry=0.0, exit_=6.4))
alvos = coach.against_targets([recorde])
check("a volta que bateu a referência ainda é medida contra a melhor passagem",
      len(alvos) == 1 and abs(alvos[0].delta_time - 0.3) < 1e-9,
      str([a.delta_time for a in alvos]))
amigo = ca.CornerComparison(corner=corner1,
                            lap=metrics(corner1, entry=0.0, exit_=6.3),
                            ref=metrics(corner1, entry=0.0, exit_=5.5))
check("...e contra a referência, quando ela é mais rápida ali",
      abs(coach.against_targets([amigo])[0].delta_time - 0.8) < 1e-9)

coach = fresh_coach()
ini1, fim1 = corner1.start_m(TRACK_LENGTH), corner1.end_m(TRACK_LENGTH)
freada1 = ini1 - 100.0
check("reta livre: 500 m a 250 km/h são 7,2 s até a freada",
      abs(coach.room_s(state(freada1 - 500.0)) - 7.2) < 0.01,
      str(coach.room_s(state(freada1 - 500.0))))
check("da freada até a saída não há espaço nenhum",
      [coach.room_s(state(m)) for m in (freada1 + 5, ini1 + 50, fim1 - 5)] == [0, 0, 0])
check("a reta que cruza a linha de chegada conta inteira",
      abs(coach.room_s(state(TRACK_LENGTH - 100.0)) - (freada1 + 100.0) / (250 / 3.6)) < 0.01)
check("sem mapa de curvas, nada segura a fala",
      LiveCoach().room_s(state(0.0)) == float("inf"))

coach = fresh_coach()
teach(coach, 1, loss_s=0.30)
coach.hold_until(1e6)
check("com a voz ocupada o coach espera, em vez de entrar na fila",
      not [a for m in range(0, int(freada1), 5)
           for a in coach.update(state(m), {}, now=m * 0.5)])
coach.hold_until(0.0)
coach.reset()
teach(coach, 1, loss_s=0.30)
check("...e volta a falar depois",
      bool([a for m in range(0, int(freada1), 5)
            for a in coach.update(state(m), {}, now=m * 0.5)]))


# ---------------------------------------------------------------------------
# 10. reset: o que some e o que fica
# ---------------------------------------------------------------------------

coach = fresh_coach()
teach(coach, 1, loss_s=0.30)
coach.update(state(50.0), {}, now=10.0)
coach.reset_lap()
check("reset_lap preserva o que foi aprendido",
      coach.profiles[1].samples == 3
      and coach.profiles[1].target_section_s is not None)
coach.reset()
check("reset zera o aprendizado (pista ou carro novo)",
      not coach.problem_corners() and not coach.ref_metrics)
check("reset preserva as curvas da pista", len(coach.corners) == 2)

trocou = fresh_coach()
teach(trocou, 1, loss_s=0.30)
trocou.set_track([ca.Corner(index=1, name="Outra", start=0.1, end=0.2)],
                 TRACK_LENGTH)
check("trocar o mapa de curvas derruba o aprendizado antigo",
      trocou.profiles[1].samples == 0, str(trocou.profiles[1].samples))

# O mapa refeito tem as MESMAS duas curvas, em outro lugar
refeito = fresh_coach()
teach(refeito, 1, loss_s=0.30)
refeito.set_track([ca.Corner(1, "Ferradura", 0.28, 0.36, "L"), CORNERS[1]],
                  TRACK_LENGTH)
check("mesma quantidade de curvas em outro lugar também é mapa novo",
      refeito.profiles[1].samples == 0 and not refeito.ref_metrics)
mesmo = fresh_coach()
teach(mesmo, 1, loss_s=0.30)
mesmo.set_track([ca.Corner(c.index, c.name, c.start, c.end, c.direction)
                 for c in CORNERS], TRACK_LENGTH)
check("reaplicar o mesmo mapa preserva o aprendizado",
      mesmo.profiles[1].samples == 3)


# ---------------------------------------------------------------------------
# 11. A pista é um círculo: Curva 1 e última curva
# ---------------------------------------------------------------------------

PRIMEIRA = ca.Corner(index=1, name="Primeira", start=0.02, end=0.05)    # 80-200 m
ULTIMA = ca.Corner(index=2, name="Última", start=0.95, end=0.998)       # 3800-3992 m


def coach_da_linha(brake_m=30.0, laps=1):
    """Coach que já sabe que o piloto freia 20 m cedo na Curva 1."""
    c = LiveCoach()
    c.set_track([PRIMEIRA, ULTIMA], TRACK_LENGTH)
    for _ in range(laps):
        ref = metrics(PRIMEIRA, entry=0.0, exit_=3.0, brake_m=brake_m)
        lap = metrics(PRIMEIRA, entry=0.0, exit_=3.3,
                      brake_m=(brake_m - 20.0) % TRACK_LENGTH)
        c.on_lap_completed([ca.CornerComparison(PRIMEIRA, lap, ref)])
    c.profiles[1].samples = 3
    return c


def duas_voltas(c, tel=None, **kw):
    """Fim de uma volta e começo da outra, a 250 km/h. `[(volta, metro, recado)]`."""
    ouvidos = []
    tel = tel or ({}, {})
    for volta, metros in ((0, range(3000, 4000, 4)), (1, range(0, 1000, 4))):
        for m in metros:
            agora = ((volta * TRACK_LENGTH) + m) / (250.0 / 3.6)
            for adv in c.update(state(float(m), **kw), tel[volta], now=agora):
                ouvidos.append((volta, m, adv))
    return ouvidos


for brake_m, nome_caso in ((30.0, "logo depois da linha"),
                           (3990.0, "antes da linha")):
    c = coach_da_linha(brake_m)
    causa = c.profiles[1].cause, round(c.profiles[1].cause_value)
    check(f"freada {nome_caso}: a causa é 20 m cedo, e não 4 km",
          causa == (CAUSE_BRAKE_EARLY, 20), str(causa))
    ouvidos = duas_voltas(c)
    check(f"freada {nome_caso}: a dica da Curva 1 sai na reta principal, uma vez",
          len(ouvidos) == 1 and ouvidos[0][0] == 0 and ouvidos[0][1] > 3600
          and ouvidos[0][2].key == "coach_cue:1",
          str([(v, m, a.text) for v, m, a in ouvidos]))

# A dica da Curva 1 é da volta que VAI começar: a cota da volta que está
# acabando já pode ter sido gasta.
c = coach_da_linha()
c._lap.cues = 2
check("a dica da Curva 1 não gasta a cota da volta que termina",
      len(duas_voltas(c)) == 1 and c._lap.cues == 1)

# Volta de saída do box: calado nela, mas a Curva 1 da volta lançada vale
c = coach_da_linha()
c.update(state(1000.0, in_pit_lane=True), {}, now=1.0)
check("a volta de saída do box não apaga a dica da volta lançada",
      [a.key for _, _, a in duas_voltas(c)] == ["coach_cue:1"])
c = fresh_coach()
teach(c, 1, loss_s=0.30)
c.update(state(10.0, in_pit_lane=True), {}, now=1.0)
na_saida = [a for m in range(20, 1100, 5)
            for a in c.update(state(m), {}, now=100.0 + m * 0.1)]
check("na volta de saída do box não sai dica de curva", not na_saida,
      str([a.text for a in na_saida]))


def volta_com_ultima_curva(section_s):
    """Uma volta inteira em que a última curva levou `section_s`."""
    ini = ULTIMA.start_m(TRACK_LENGTH) - ca.SECTION_APPROACH_M
    fim = ULTIMA.end_m(TRACK_LENGTH)
    dist = [i * 4.0 for i in range(1001)]
    times = [d / 60.0 if d <= ini
             else ini / 60.0 + section_s * min(1.0, (d - ini) / (fim - ini))
             for d in dist]
    return {"distance": dist, "times": times, "speed": [200.0] * 1001,
            "brake": [0.0] * 1001, "gas": [1.0] * 1001}


c = LiveCoach()
# Com 400 m de reta depois da linha: colada nela, a frase não caberia
c.set_track([ca.Corner(1, "Primeira", 0.10, 0.13), ULTIMA], TRACK_LENGTH)
melhor = metrics(ULTIMA, entry=0.0, exit_=4.0)
c.on_lap_completed([ca.CornerComparison(ULTIMA, melhor, None)])
nova = {"distance": [0.0, 4.0], "times": [0.0, 0.05], "speed": [200.0] * 2,
        "brake": [0.0] * 2, "gas": [1.0] * 2}
ouvidos = duas_voltas(c, (volta_com_ultima_curva(4.3), nova))
check("o veredito da última curva sai depois da linha, medido na volta certa",
      [(v, a.key) for v, _, a in ouvidos] == [(1, "coach_exit:2")]
      and "3 décimos" in ouvidos[0][2].text,
      str([(v, m, a.text) for v, m, a in ouvidos]))
check("o veredito não precisa de volta de referência: o alvo próprio basta",
      not c.ref_metrics and c.has_reference())


# ---------------------------------------------------------------------------
# 12. O que não se aprende, e como se fala
# ---------------------------------------------------------------------------

c = fresh_coach()
teach(c, 1, loss_s=0.10)
media = c.profiles[1].avg_loss_s
teach(c, 1, loss_s=MAX_MEANINGFUL_LOSS_S + 2.0, laps=1)
check("uma rodada não entra na média da curva",
      c.profiles[1].avg_loss_s == media and c.profiles[1].samples == 3,
      f"{media:.3f} -> {c.profiles[1].avg_loss_s:.3f}")

c = fresh_coach()
teach(c, 1, loss_s=0.40)
teach(c, 1, loss_s=0.02, cause_offset_m=0.0, laps=1)
perfil = c.profiles[1]
check("acertou a freada: a causa antiga não é mais cobrada",
      perfil.is_problem and perfil.cause == "" and perfil.streak == 0,
      f"causa={perfil.cause!r} média={perfil.avg_loss_s:.2f}")

ca.label_style = ca.CORNER_LABEL_NAME
try:
    falas = {}
    for corner in CORNERS:
        c = fresh_coach()
        c.profiles[corner.index].avg_loss_s = 0.20
        c.profiles[corner.index].samples = 3
        fim = corner.end_m(TRACK_LENGTH)
        for ganho in (0.25, -0.25):
            c.reset_lap()
            c._last_spoke_at = -999.0
            ini = corner.start_m(TRACK_LENGTH) - ca.SECTION_APPROACH_M
            dist = [i * 5.0 for i in range(801)]
            tempo = [d / 60.0 if d <= ini else ini / 60.0
                     + (6.0 + ganho) * min(1.0, (d - ini) / (fim - ini))
                     for d in dist]
            tel = {"distance": dist, "times": tempo, "speed": [120.0] * 801,
                   "brake": [0.0] * 801, "gas": [1.0] * 801}
            ditos = c.update(state(fim + 40.0), tel, now=50.0)
            falas[(corner.name, ganho > 0)] = ditos[0].text if ditos else ""
finally:
    ca.label_style = ca.CORNER_LABEL_NUMBER
check("'na Ferradura' e 'no Pinheirinho', na perda e no ganho",
      "na Ferradura" in falas[("Ferradura", True)]
      and "na Ferradura" in falas[("Ferradura", False)]
      and "no Pinheirinho" in falas[("Pinheirinho", True)]
      and "no Pinheirinho" in falas[("Pinheirinho", False)], str(falas))


print()
falhas = 0
for name, ok, detail in results:
    tag = "[OK ]" if ok else "[ERRO]"
    print(f"  {tag} {name}" + (f"\n         -> {detail}" if detail else ""))
    if not ok:
        falhas += 1

print()
print(f"=== {len(results) - falhas}/{len(results)} verificacoes passaram ===")
sys.exit(1 if falhas else 0)
