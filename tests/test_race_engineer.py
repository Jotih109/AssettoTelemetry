"""
tests/test_race_engineer.py — Engenheiro de pista (regras)
==========================================================
As regras são o coração da funcionalidade: se elas falarem bobagem, a voz vai
repetir a bobagem em voz alta. Cada teste monta uma situação onde a resposta
certa é conhecida e cobra o conselho correto — e, tão importante quanto, cobra
SILÊNCIO quando não há nada a dizer.

Coberto aqui:
  * tempo — delta ao vivo, setor que fecha, melhor volta na reta final
  * curva — freou antes / entrou devagar / demorou a acelerar / marcha /
    velocidade de saída / traçado / curva de gás cheio
  * pedais — freio e acelerador juntos, freio solto em degraus
  * volante — subesterço e suavidade contra a referência
  * motor — trocas cedo demais e batidas no corte
  * carro e pista — pneu, freio, dano, limitador, bandeira, grip, vento
  * silêncio no box, no pit lane, em replay e com o jogo pausado
  * consistência e consumo entre voltas
  * nada de conselho quando a volta está boa

O engenheiro NÃO fala de setup (câmber, pressão, ganho de force feedback): há
teste cobrando esse silêncio, porque é fácil alguém reintroduzir.

As medidas de pilotagem estão em tests/test_driving_analysis.py e a fila de voz
em tests/test_voice_queue.py.

    python tests/test_race_engineer.py
"""

import os
import re
import sys
import traceback

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import core.corner_analysis as ca
from core.models import TelemetryState
from core.race_engineer import RaceEngineer, INFO, ATTENTION, CRITICAL

results = []


def check(name, fn):
    try:
        detail = fn()
        results.append((name, True, detail or ""))
    except Exception:
        results.append((name, False, traceback.format_exc(limit=4).strip().splitlines()[-1]))


# ---------------------------------------------------------------------------
# Fábricas
# ---------------------------------------------------------------------------

def corner(index=1, name="C1", start=0.1, end=0.2):
    return ca.Corner(index=index, name=name, start=start, end=end)


def comparison(index=1, name="C1", delta_t=None, d_vmin=None, d_brake=None,
               d_throttle=None, v_min=95.0, start=0.1, end=0.2, v_min_m=100.0,
               gears=(None, None), exits=(None, None)):
    """
    Monta um CornerComparison com os deltas que o teste quer.

    Os deltas são propriedades calculadas de lap x ref, então os valores são
    montados nas duas pontas para que a subtração dê o pedido.
    """
    c = corner(index, name, start, end)
    lap = ca.CornerMetrics(corner=c, v_min=v_min, v_min_m=v_min_m,
                           braking_point_m=500.0, throttle_point_m=700.0,
                           entry_time=10.0, apex_gear=gears[0], exit_speed=exits[0],
                           exit_time=10.0 + (delta_t if delta_t else 0.0) + 3.0)
    ref = ca.CornerMetrics(
        corner=c,
        v_min=(v_min - d_vmin) if d_vmin is not None else None,
        v_min_m=v_min_m,
        braking_point_m=(500.0 - d_brake) if d_brake is not None else None,
        throttle_point_m=(700.0 - d_throttle) if d_throttle is not None else None,
        apex_gear=gears[1], exit_speed=exits[1],
        entry_time=10.0, exit_time=13.0)
    return ca.CornerComparison(corner=c, lap=lap, ref=ref)


def state(**kw):
    st = TelemetryState(is_connected=True, track_name="Spa", car_name="911")
    st.speed_kmh = 180.0
    st.tyre_temp = [85.0] * 4
    st.brake_temp = [400.0] * 4
    st.track_temp = 30.0
    st.surface_grip = 1.0
    st.max_rpm = 8000.0
    st.track_length = 5000.0
    for k, v in kw.items():
        setattr(st, k, v)
    return st


def lap_channels(n=200, length=5000.0, **overrides):
    """
    Uma volta sintética plausível: acelera, freia, vira, troca de marcha.

    Serve de base neutra — cada teste substitui só o canal que quer testar.
    """
    dist = [i * (length / n) for i in range(n)]
    tel = {
        "times": [i * 0.05 for i in range(n)],
        "distance": dist,
        "speed": [150.0] * n,
        "gas": [1.0] * n,
        "brake": [0.0] * n,
        "rpm": [7800.0] * n,
        "gear": [5] * n,
        "steer": [0.0] * n,
        "g_lat": [0.0] * n,
        "car_x": [float(i) for i in range(n)],
        "car_z": [0.0] * n,
        "abs_intervention": [0.0] * n,
        "tc_intervention": [0.0] * n,
    }
    tel.update(overrides)
    return tel


def textos(advices):
    return " || ".join(a.text for a in advices)


def por_chave(advices, prefixo):
    return [a for a in advices if a.key.startswith(prefixo)]


def _state_com_pista(length=6000.0):
    """State mínimo: o engenheiro só precisa do comprimento da pista daqui."""
    class _S:
        track_length = length
        max_rpm = 0.0
        total_laps = 0
        session_type = "practice"
    return _S()



# ---------------------------------------------------------------------------
# Diagnóstico de curva
# ---------------------------------------------------------------------------

def test_freou_antes():
    eng = RaceEngineer()
    adv = eng.analyze_lap([comparison(delta_t=0.30, d_brake=-20.0)])
    alvo = [a for a in adv if a.corner == 1]
    assert alvo, "nenhum conselho para a curva"
    t = alvo[0].text
    assert t.startswith("Curva 1:"), t         # diz QUAL curva, pelo número
    assert "perdeu 0.30 segundos" in t, t      # quanto custou
    assert "20 metros antes" in t, t           # o que aconteceu
    assert "freada" in t, t                    # o que fazer
    assert alvo[0].severity == ATTENTION, alvo[0].severity
    return t


def test_entrou_devagar():
    eng = RaceEngineer()
    adv = eng.analyze_lap([comparison(delta_t=0.25, d_vmin=-6.0, v_min=88.0)])
    t = [a for a in adv if a.corner == 1][0].text
    assert "6 por hora mais devagar" in t, t
    # E diz o alvo concreto, que é o que o piloto consegue perseguir
    assert "94" in t, t
    return t


def test_demorou_a_acelerar():
    eng = RaceEngineer()
    adv = eng.analyze_lap([comparison(delta_t=0.20, d_throttle=35.0)])
    t = [a for a in adv if a.corner == 1][0].text
    assert "35 metros depois" in t, t
    return t


def test_ponto_de_freio_quase_certo():
    """Diferença pequena não é erro: é ajuste fino, e vale dizer que está bom."""
    eng = RaceEngineer()
    adv = eng.analyze_lap([comparison(delta_t=0.10, d_brake=-5.0)])
    t = [a for a in adv if a.corner == 1][0].text
    assert "ponto de freio bom" in t.lower(), t
    assert "5 metros" in t, t
    return t


def test_perda_sem_causa_identificada():
    """Perdeu tempo mas nenhuma métrica explica: diz a perda e não inventa nada."""
    eng = RaceEngineer()
    adv = eng.analyze_lap([comparison(delta_t=0.12)])
    t = [a for a in adv if a.corner == 1][0].text
    assert "perdeu 0.12 segundos" in t, t
    assert "freada" not in t and "gás" not in t, t
    return t


def test_prioridade_por_tempo_perdido():
    eng = RaceEngineer()
    adv = eng.analyze_lap([
        comparison(1, "C1", delta_t=0.05),
        comparison(2, "C2", delta_t=0.45, d_brake=-15.0),
        comparison(3, "C3", delta_t=0.20, d_vmin=-4.0),
    ])
    curvas = [a.corner for a in adv if a.corner is not None and a.time_at_stake > 0]
    assert curvas[0] == 2, f"ordem: {curvas}"
    return f"ordem das curvas: {curvas}"


def test_painel_lista_toda_curva_que_custou_tempo():
    """"Quero saber por curva": o painel não escolhe três e esconde o resto."""
    eng = RaceEngineer()
    muitas = [comparison(i, f"C{i}", delta_t=0.10 + i * 0.01) for i in range(1, 9)]
    adv = por_chave(eng.analyze_lap(muitas), "corner:")
    assert [a.corner for a in adv] == [8, 7, 6, 5, 4, 3, 2, 1], textos(adv)
    return "8 curvas de 8, da pior para a menor"


def test_painel_poe_as_curvas_antes_dos_vicios():
    """Largar o freio em todas as freadas é verdade, mas não vem antes do ONDE."""
    n = 200
    freio = [0.0] * n
    for k in range(4):
        for i in range(20 + k * 45, 32 + k * 45):
            freio[i] = 0.9
    adv = RaceEngineer().analyze_lap(
        [comparison(1, "C1", delta_t=0.08)],
        lap_telemetry=lap_channels(n, brake=freio, gas=[0.0] * n))
    assert por_chave(adv, "lap:brake_abrupt"), textos(adv)
    assert adv[0].key == "corner:1", textos(adv)
    return textos(adv)[:80]


def test_curva_perdida_por_erro_nao_vira_aula():
    adv = RaceEngineer().analyze_lap([comparison(1, "C1", delta_t=1.8, d_brake=-30.0)])
    t = por_chave(adv, "corner:")[0]
    assert t.text == "Curva 1: perdeu 1.80 segundos", t.text
    assert "erro ou tráfego" in t.detail, t.detail
    return t.display


def test_reforco_positivo():
    eng = RaceEngineer()
    adv = eng.analyze_lap([
        comparison(1, "C1", delta_t=0.30, d_brake=-12.0),
        comparison(2, "Eau Rouge", delta_t=-0.22),
    ])
    bons = por_chave(adv, "corner_ok:")
    assert bons, textos(adv)
    # Chamada pelo NÚMERO, não pelo nome próprio: "curva 2" o piloto localiza
    # na hora, "Eau Rouge" ele ainda precisa traduzir.
    assert "Curva 2" in bons[0].text and "0.22" in bons[0].text, bons[0].text
    assert "Eau Rouge" not in bons[0].text, bons[0].text
    return bons[0].text


def test_reforco_positivo_diz_o_porque():
    """
    Elogio sem motivo o piloto não consegue repetir de propósito.
    """
    eng = RaceEngineer()
    esperado = {
        "saiu 10 por hora mais rápido": dict(exits=(160.0, 150.0), d_vmin=5.0),
        "passou 5 por hora mais rápido no ápice": dict(d_vmin=5.0, d_brake=12.0),
        "freou 12 metros mais dentro": dict(d_brake=12.0),
    }
    for motivo, kw in esperado.items():
        adv = eng.analyze_lap([comparison(2, "Mergulho", delta_t=-0.22, **kw)])
        t = por_chave(adv, "corner_ok:")[0].text
        assert t == f"Curva 2: ganhou 0.22 segundos, {motivo}", t
    return " || ".join(esperado)


def test_volta_boa_nao_gera_critica():
    """Volta melhor que a referência em tudo: nada de conselho de curva."""
    eng = RaceEngineer()
    adv = eng.analyze_lap(
        [comparison(1, "C1", delta_t=-0.10), comparison(2, "C2", delta_t=-0.05)])
    assert not por_chave(adv, "corner:"), textos(adv)
    return textos(adv)[:70]


def test_ruido_ignorado():
    """Diferença de milésimos não vira conselho."""
    eng = RaceEngineer()
    adv = eng.analyze_lap([comparison(1, "C1", delta_t=0.01)])
    assert not por_chave(adv, "corner:"), textos(adv)
    return "0.01s ignorado"


def test_sem_referencia_nao_fala_de_curva():
    """Sem volta de referência os deltas são None: nada a dizer sobre curvas."""
    eng = RaceEngineer()
    c = corner()
    sem_ref = ca.CornerComparison(
        corner=c,
        lap=ca.CornerMetrics(corner=c, v_min=90.0, entry_time=1.0, exit_time=4.0),
        ref=None)
    adv = eng.analyze_lap([sem_ref])
    assert not [a for a in adv if a.corner is not None], textos(adv)
    return "silêncio sem referência"


# ---------------------------------------------------------------------------
# Curva: o que só os canais brutos contam
# ---------------------------------------------------------------------------

def test_curva_marcha_errada_no_apice():
    eng = RaceEngineer()
    adv = eng.analyze_lap([comparison(1, "Ferradura", delta_t=0.30, gears=(2, 3))])
    t = [a for a in adv if a.corner == 1][0].text
    assert "2ª" in t and "3ª" in t, t
    return t


def test_curva_velocidade_de_saida():
    eng = RaceEngineer()
    adv = eng.analyze_lap([comparison(1, "Junção", delta_t=0.25,
                                      exits=(120.0, 130.0))])
    t = [a for a in adv if a.corner == 1][0].text
    assert "10 por hora mais devagar" in t, t
    assert "reta" in t.lower(), t
    return t


def test_curva_de_gas_cheio():
    """A referência passa sem freio; o piloto freou. É tempo de graça."""
    eng = RaceEngineer()
    n = 200
    freio = [0.0] * n
    for i in range(20, 45):
        freio[i] = 0.8
    lap = lap_channels(n, brake=freio)
    ref = lap_channels(n)                        # sem freio nenhum
    adv = eng.analyze_lap(
        [comparison(1, "Curva 3", delta_t=0.35, start=0.1, end=0.25)],
        lap_telemetry=lap, ref_telemetry=ref, state=state())
    t = [a for a in adv if a.corner == 1][0].text
    assert "sem freio" in t or "gás cheio" in t, t
    return t


def test_curva_fora_da_linha():
    eng = RaceEngineer()
    n = 200
    lap = lap_channels(n, car_z=[3.0] * n)       # 3 metros deslocado
    ref = lap_channels(n, car_z=[0.0] * n)
    adv = eng.analyze_lap(
        [comparison(1, "Curva 4", delta_t=0.28, start=0.1, end=0.25)],
        lap_telemetry=lap, ref_telemetry=ref, state=state())
    t = [a for a in adv if a.corner == 1][0].text
    assert "fora da linha" in t, t
    assert "3.0 metros" in t, t
    return t


def test_traçado_igual_nao_vira_conselho():
    eng = RaceEngineer()
    n = 200
    lap = lap_channels(n)
    adv = eng.analyze_lap(
        [comparison(1, "Curva 4", delta_t=0.28, start=0.1, end=0.25)],
        lap_telemetry=lap, ref_telemetry=lap_channels(n), state=state())
    t = [a for a in adv if a.corner == 1][0].text
    assert "fora da linha" not in t, t
    return "mesma linha: silêncio sobre traçado"


# ---------------------------------------------------------------------------
# Setores
# ---------------------------------------------------------------------------

def test_setores_apontam_o_pior():
    eng = RaceEngineer()
    adv = eng.analyze_lap([], sector_times_ms=[30000, 31500, 29900],
                          ref_sector_times_ms=[30100, 30000, 30000])
    setor = por_chave(adv, "lap:sector")
    assert setor, textos(adv)
    t = setor[0].text
    assert "S1 verde" in t and "S2 vermelho" in t, t
    assert "setor 2" in t, t
    return t


def test_setores_volta_bem_distribuida():
    eng = RaceEngineer()
    adv = eng.analyze_lap([], sector_times_ms=[30000, 30000, 30000],
                          ref_sector_times_ms=[30020, 30010, 30030])
    setor = por_chave(adv, "lap:sector_ok")
    assert setor, textos(adv)
    assert setor[0].severity == INFO
    return setor[0].text


def test_setor_forte_precisa_de_padrao():
    """
    Um setor bom numa volta é sorte; em três VOLTAS é ponto forte.

    Cada volta traz tempos ligeiramente diferentes, como na pista de verdade —
    repetir os mesmos milésimos seria a mesma volta reanalisada, e isso a regra
    ignora de propósito.
    """
    eng = RaceEngineer()
    ref = [30000, 30000, 30000]
    primeira = eng.analyze_lap([], sector_times_ms=[30000, 30000, 29700],
                               ref_sector_times_ms=ref)
    assert not por_chave(primeira, "lap:sector_forte"), textos(primeira)
    adv = None
    for s3 in (29740, 29680):
        adv = eng.analyze_lap([], sector_times_ms=[30000, 30000, s3],
                              ref_sector_times_ms=ref)
    forte = por_chave(adv, "lap:sector_forte")
    assert forte, textos(adv)
    assert "setor 3" in forte[0].text, forte[0].text
    return forte[0].text


def test_reanalise_nao_inventa_ponto_forte():
    """
    O botão ANALISAR reanalisa a MESMA volta quantas vezes o piloto clicar.

    Sem guarda, três cliques virariam "três voltas" e fabricariam um ponto
    forte que a regra exige justamente que seja padrão entre voltas distintas.
    """
    eng = RaceEngineer()
    ref = [30000, 30000, 30000]
    adv = None
    for _ in range(5):                       # cinco cliques na mesma volta
        adv = eng.analyze_lap([], sector_times_ms=[30000, 30000, 29700],
                              ref_sector_times_ms=ref)
    assert not por_chave(adv, "lap:sector_forte"), textos(adv)
    assert len(eng._sector_history) == 1, eng._sector_history

    # Voltas DIFERENTES continuam contando normalmente
    for s3 in (29710, 29720):
        adv = eng.analyze_lap([], sector_times_ms=[30000, 30000, s3],
                              ref_sector_times_ms=ref)
    assert por_chave(adv, "lap:sector_forte"), textos(adv)
    return "5 cliques = 1 volta; 3 voltas distintas = ponto forte"


def test_sem_setores_fica_calado():
    eng = RaceEngineer()
    adv = eng.analyze_lap([], sector_times_ms=None, ref_sector_times_ms=None)
    assert not por_chave(adv, "lap:sector"), textos(adv)
    return "sem tempos de setor: silêncio"


# ---------------------------------------------------------------------------
# Pedais
# ---------------------------------------------------------------------------

def test_freio_e_acelerador_juntos():
    eng = RaceEngineer()
    n = 200
    freio = [0.0] * n
    gas = [1.0] * n
    for i in range(40, 100):
        freio[i] = 0.7                           # freando 60 quadros...
    for i in range(40, 70):
        gas[i] = 0.6                             # ...com o pé no gás em metade
    for i in range(70, 100):
        gas[i] = 0.0
    adv = eng.analyze_lap([], lap_telemetry=lap_channels(n, brake=freio, gas=gas))
    ov = por_chave(adv, "lap:overlap")
    assert ov, textos(adv)
    assert "50%" in ov[0].detail, ov[0].detail
    return ov[0].text


def test_freio_limpo_fica_calado():
    eng = RaceEngineer()
    n = 200
    freio = [0.0] * n
    gas = [1.0] * n
    for i in range(40, 100):
        freio[i], gas[i] = 0.7, 0.0
    adv = eng.analyze_lap([], lap_telemetry=lap_channels(n, brake=freio, gas=gas))
    assert not por_chave(adv, "lap:overlap"), textos(adv)
    return "pedais separados: silêncio"


def test_punta_taco_nao_vira_erro_de_overlap():
    eng = RaceEngineer()
    n = 200
    times = [i * 0.016 for i in range(n)]
    distance = [i * 10.0 for i in range(n)]
    speed = [200.0 - i * 0.8 for i in range(n)]
    brake = [0.0] * n
    gas = [0.0] * n
    gear = [5] * 70 + [4] * 70 + [3] * 60
    rpm = [6000] * n
    for i in range(50, 160):
        brake[i] = 0.8
    for i in range(65, 75):
        gas[i] = 0.7
        rpm[i] = 6800
    for i in range(135, 145):
        gas[i] = 0.65
        rpm[i] = 6700
    ch = lap_channels(n, times=times, distance=distance, speed=speed,
                      brake=brake, gas=gas, gear=gear, rpm=rpm)
    adv = eng.analyze_lap([], lap_telemetry=ch)
    assert not por_chave(adv, "lap:overlap"), f"acusou overlap indevidamente: {textos(adv)}"
    # ...e o punta-taco bem feito não é assunto: elogio não diz onde mexer
    assert not por_chave(adv, "lap:punta_taco"), textos(adv)
    return "punta-taco limpo: silêncio"


def test_punta_taco_com_oscilacao_no_freio():
    eng = RaceEngineer()
    n = 200
    times = [i * 0.016 for i in range(n)]
    distance = [i * 10.0 for i in range(n)]
    speed = [180.0 - i * 0.7 for i in range(n)]
    brake = [0.0] * n
    gas = [0.0] * n
    gear = [4] * 80 + [3] * 120
    rpm = [5000] * n
    for i in range(40, 140):
        brake[i] = 0.8
    for i in range(75, 85):
        gas[i] = 0.75
        brake[i] = 0.50
        rpm[i] = 6200
    ch = lap_channels(n, times=times, distance=distance, speed=speed,
                      brake=brake, gas=gas, gear=gear, rpm=rpm)
    adv = eng.analyze_lap([], lap_telemetry=ch)
    pt = por_chave(adv, "lap:punta_taco")
    assert pt, f"não gerou conselho de punta-taco: {textos(adv)}"
    assert "segura a pressão no freio" in pt[0].text, pt[0].text
    return pt[0].text


def test_freio_solto_em_degraus():
    eng = RaceEngineer()
    n = 400
    freio = [0.0] * n
    # Cinco freadas, cada uma solta em degrau (cai e volta a subir)
    for k in range(5):
        base = 40 + k * 60
        for i in range(base, base + 10):
            freio[i] = 0.9
        for i in range(base + 10, base + 16):
            freio[i] = 0.4                       # soltou...
        for i in range(base + 16, base + 22):
            freio[i] = 0.7                       # ...e pisou de novo
    adv = eng.analyze_lap([], lap_telemetry=lap_channels(n, brake=freio,
                                                        gas=[0.0] * n))
    jit = por_chave(adv, "lap:brake_jitter")
    assert jit, textos(adv)
    assert "5 das 5 freadas" in jit[0].detail, jit[0].detail
    return jit[0].text


# ---------------------------------------------------------------------------
# Volante
# ---------------------------------------------------------------------------

def test_freio_largado_de_uma_vez():
    """
    Erro diferente de repisar: aqui o pé pula fora do pedal e a dianteira
    perde carga bem na entrada.
    """
    eng = RaceEngineer()
    n = 200
    freio = [0.0] * n
    for k in range(4):
        base = 30 + k * 40
        for i in range(base, base + 20):
            freio[i] = 0.9
        freio[base + 20] = 0.3
    adv = eng.analyze_lap([], lap_telemetry=lap_channels(n, brake=freio,
                                                        gas=[0.0] * n))
    seco = por_chave(adv, "lap:brake_abrupt")
    assert seco, textos(adv)
    # A ORDEM fica na fala; o porquê ("tira carga da dianteira") foi para o
    # detalhe, porque uma frase de nove segundos não é recado de spotter.
    assert "alivia até o ápice" in seco[0].text.lower(), seco[0].text
    assert "largando o freio de uma vez" in seco[0].text.lower(), seco[0].text
    assert "4 das 4" in seco[0].detail, seco[0].detail
    assert "dianteira" in seco[0].detail, seco[0].detail
    # E não acusa degrau, que é outro problema
    assert not por_chave(adv, "lap:brake_jitter"), textos(adv)
    return seco[0].text


def test_freio_solto_progressivo_fica_calado():
    eng = RaceEngineer()
    n = 300
    freio = [0.0] * n
    for k in range(4):
        base = 30 + k * 60
        for i in range(base, base + 15):
            freio[i] = 0.9
        for j in range(15):
            freio[base + 15 + j] = 0.9 - j * 0.06
    adv = eng.analyze_lap([], lap_telemetry=lap_channels(n, brake=freio,
                                                        gas=[0.0] * n))
    assert not por_chave(adv, "lap:brake_"), textos(adv)
    return "soltura progressiva: silêncio"


def test_subesterco():
    eng = RaceEngineer()
    n = 200
    steer = [0.0] * n
    g_lat = [0.0] * n
    for i in range(0, 100):
        steer[i] = 100.0                         # volante no talo...
        g_lat[i] = 0.2                           # ...e o carro não vira
    for i in range(100, 200):
        steer[i] = 20.0
        g_lat[i] = 1.5                           # referência de G da volta
    adv = eng.analyze_lap([], lap_telemetry=lap_channels(n, steer=steer, g_lat=g_lat))
    sub = por_chave(adv, "lap:understeer")
    assert sub, textos(adv)
    assert "não está virando" in sub[0].text, sub[0].text
    assert "Abre a mão" in sub[0].text, sub[0].text
    assert "ângulo demais" in sub[0].detail, sub[0].detail
    return sub[0].detail


def test_volante_brusco_contra_a_referencia():
    eng = RaceEngineer()
    n = 200
    bruto = [(-1) ** i * 60.0 for i in range(n)]     # zigue-zague violento
    suave = [30.0 + 0.1 * i for i in range(n)]       # rampa mansa
    adv = eng.analyze_lap([], lap_telemetry=lap_channels(n, steer=bruto),
                          ref_telemetry=lap_channels(n, steer=suave))
    rough = por_chave(adv, "lap:steer_rough")
    assert rough, textos(adv)
    return rough[0].detail


def test_volante_suave_nao_e_assunto():
    eng = RaceEngineer()
    n = 200
    suave = [30.0 + 0.05 * i for i in range(n)]
    bruto = [30.0 + 0.5 * i for i in range(n)]
    adv = eng.analyze_lap([], lap_telemetry=lap_channels(n, steer=suave,
                                                         g_lat=[1.0] * n),
                          ref_telemetry=lap_channels(n, steer=bruto))
    assert not por_chave(adv, "lap:steer"), textos(adv)
    return "volante mais suave que a referência: silêncio"


# ---------------------------------------------------------------------------
# Motor
# ---------------------------------------------------------------------------

def test_troca_cedo_demais():
    eng = RaceEngineer()
    n = 200
    rpm = [4000.0] * n
    gear = [2] * n
    for k in range(1, 5):                        # quatro trocas a 4.000 giros
        i = k * 40
        gear[i:] = [2 + k] * (n - i)
    adv = eng.analyze_lap([], lap_telemetry=lap_channels(n, rpm=rpm, gear=gear),
                          state=state(max_rpm=8000.0))
    cedo = por_chave(adv, "lap:shift_early")
    assert cedo, textos(adv)
    assert "4 de 4" in cedo[0].detail, cedo[0].detail
    return cedo[0].text


def test_troca_na_faixa_fica_calado():
    eng = RaceEngineer()
    n = 200
    rpm = [7900.0] * n
    gear = [2] * n
    for k in range(1, 5):
        i = k * 40
        gear[i:] = [2 + k] * (n - i)
    adv = eng.analyze_lap([], lap_telemetry=lap_channels(n, rpm=rpm, gear=gear),
                          state=state(max_rpm=8000.0))
    assert not por_chave(adv, "lap:shift_early"), textos(adv)
    return "trocas na faixa de potência: silêncio"


def test_batendo_no_corte():
    eng = RaceEngineer()
    n = 200
    rpm = [8000.0] * n                           # a volta inteira no corte
    gear = [2] * n
    gear[100:] = [3] * 100
    adv = eng.analyze_lap([], lap_telemetry=lap_channels(n, rpm=rpm, gear=gear),
                          state=state(max_rpm=8000.0))
    corte = por_chave(adv, "lap:limiter")
    assert corte, textos(adv)
    return corte[0].text


def test_sem_rpm_maximo_nao_opina():
    """Sem o RPM máximo do carro não há como saber se 7.000 é cedo ou tarde."""
    eng = RaceEngineer()
    n = 200
    gear = [2] * n
    gear[100:] = [3] * 100
    adv = eng.analyze_lap([], lap_telemetry=lap_channels(n, rpm=[4000.0] * n,
                                                         gear=gear),
                          state=state(max_rpm=0.0))
    assert not por_chave(adv, "lap:shift"), textos(adv)
    return "sem max_rpm: silêncio sobre marcha"


# ---------------------------------------------------------------------------
# ABS / TC ao longo da volta
# ---------------------------------------------------------------------------

def test_abs_vicio_de_freada():
    eng = RaceEngineer()
    n = 200
    telem = lap_channels(n, abs_intervention=[0.9 if i % 10 == 0 else 0.0
                                              for i in range(n)],
                         distance=[i * 35.0 for i in range(n)])
    adv = eng.analyze_lap([], lap_telemetry=telem)
    abs_adv = por_chave(adv, "lap:abs")
    assert abs_adv, textos(adv)
    # O que é FALADO é o que o piloto sente ("travando a roda"); o jargão
    # ("ABS forte em X% da volta") fica no detalhe do painel.
    assert "travando a roda" in abs_adv[0].text, abs_adv[0].text
    assert "ABS" in abs_adv[0].detail, abs_adv[0].detail
    return abs_adv[0].detail


def test_abs_pontual_nao_vira_vicio():
    """Uma travada só na volta inteira não é vício de pilotagem."""
    eng = RaceEngineer()
    n = 200
    telem = lap_channels(n, abs_intervention=[0.9 if i == 50 else 0.0
                                              for i in range(n)],
                         distance=[i * 35.0 for i in range(n)])
    adv = eng.analyze_lap([], lap_telemetry=telem)
    assert not por_chave(adv, "lap:abs"), textos(adv)
    return "1 travada em 200 pontos: silêncio"


def test_tc_localiza_a_curva():
    """O aviso de TC diz em qual curva foi o pior corte."""
    eng = RaceEngineer()
    n = 200
    telem = lap_channels(n, tc_intervention=[0.9 if 110 <= i <= 128 else 0.0
                                             for i in range(n)],
                         distance=[i * 35.0 for i in range(n)])
    comps = [comparison(1, "La Source"), comparison(2, "Pouhon")]
    comps[1].corner.start, comps[1].corner.end = 0.55, 0.65
    adv = eng.analyze_lap(comps, lap_telemetry=telem)
    tc = por_chave(adv, "lap:tc")
    assert tc, textos(adv)
    assert "Curva 2" in tc[0].text, tc[0].text
    assert tc[0].corner == 2, tc[0].corner
    return tc[0].text


# ---------------------------------------------------------------------------
# Nada de setup
# ---------------------------------------------------------------------------

def test_nao_fala_de_setup():
    """
    O engenheiro é de PILOTAGEM. Câmber, pressão e ganho de force feedback são
    conversa de box — no meio de uma volta, isso é ruído.
    """
    eng = RaceEngineer()
    st = state(tyre_temp_inner=[98.0, 85.0, 85.0, 85.0],
               tyre_temp_outer=[84.0, 85.0, 85.0, 85.0],
               ffb_level=0.99, brake_bias=0.75)
    tudo = eng.analyze_lap([comparison(delta_t=0.30, d_brake=-20.0)],
                           lap_telemetry=lap_channels(), state=st)
    tudo += eng.analyze_live(st, now=10.0)
    proibidas = ("câmber", "camber", "pressão", "force feedback", "ganho",
                 "asa", "asas", "mola", "molas", "barra", "estabilizadora",
                 "diferencial", "setup", "acerto")
    # Palavra inteira: "asa" não pode casar dentro de "atrasa".
    padrao = re.compile(r"\b(" + "|".join(proibidas) + r")\b")
    for a in tudo:
        achado = padrao.search(a.display.lower())
        assert not achado, f"{achado.group(0)!r} em {a.display!r}"
    return f"{len(tudo)} recados, nenhum de setup"


# ---------------------------------------------------------------------------
# Ao vivo: tempo
# ---------------------------------------------------------------------------

def test_live_delta_perdendo():
    eng = RaceEngineer()
    adv = eng.analyze_live(state(delta_time=0.45), now=10.0)
    d = por_chave(adv, "delta")
    assert d, textos(adv)
    assert "mais 0.45" in d[0].text and d[0].severity == ATTENTION, d[0].text
    return d[0].text


def test_live_delta_voando():
    eng = RaceEngineer()
    adv = eng.analyze_live(state(delta_time=-0.22), now=10.0)
    d = por_chave(adv, "delta")
    assert d and "menos 0.22" in d[0].text, textos(adv)
    assert "voando" in d[0].text, d[0].text
    return d[0].text


def test_live_delta_so_fala_quando_muda():
    """Repetir "mais 0.15" a cada dez segundos não informa nada novo."""
    eng = RaceEngineer()
    assert por_chave(eng.analyze_live(state(delta_time=0.20), now=10.0), "delta")
    # Muito depois do tempo de espera, mas com o mesmo delta: silêncio
    assert not por_chave(eng.analyze_live(state(delta_time=0.21), now=100.0), "delta")
    # Mudou de verdade: volta a falar
    assert por_chave(eng.analyze_live(state(delta_time=0.60), now=200.0), "delta")
    return "fala na mudança, cala na repetição"


def test_live_delta_pequeno_e_ruido():
    eng = RaceEngineer()
    adv = eng.analyze_live(state(delta_time=0.04), now=10.0)
    assert not por_chave(adv, "delta"), textos(adv)
    return "0.04s é ruído de medição: silêncio"


def test_live_setor_fechado():
    eng = RaceEngineer()
    ganhou = eng.analyze_live(state(s1_delta=-0.08), now=10.0)
    s = por_chave(ganhou, "sector:1")
    assert s, textos(ganhou)
    assert "setor 1" in s[0].text and "0.08" in s[0].text, s[0].text

    perdeu = eng.analyze_live(state(s1_delta=-0.08, s2_delta=0.30), now=40.0)
    s2 = por_chave(perdeu, "sector:2")
    assert s2 and s2[0].severity == ATTENTION, textos(perdeu)
    return f"{s[0].text} || {s2[0].text}"


def test_live_setor_nao_repete():
    eng = RaceEngineer()
    st = state(s1_delta=-0.08)
    assert por_chave(eng.analyze_live(st, now=10.0), "sector:1")
    assert not por_chave(eng.analyze_live(st, now=100.0), "sector:1")
    return "setor comentado uma vez só"


def test_live_melhor_volta_ameacada():
    eng = RaceEngineer()
    adv = eng.analyze_live(state(track_position=0.96, delta_time=0.10,
                                 track_length=5000.0), now=10.0)
    b = por_chave(adv, "best_lap")
    assert b, textos(adv)
    assert "ameaçada" in b[0].text and "200 metros" in b[0].text, b[0].text
    return b[0].text


def test_live_melhor_volta_na_mao():
    eng = RaceEngineer()
    adv = eng.analyze_live(state(track_position=0.98, delta_time=-0.30,
                                 track_length=5000.0), now=10.0)
    b = por_chave(adv, "best_lap")
    assert b and "na mão" in b[0].text, textos(adv)
    return b[0].text


def test_live_meio_da_volta_nao_fala_de_melhor_volta():
    eng = RaceEngineer()
    adv = eng.analyze_live(state(track_position=0.40, delta_time=-0.30), now=10.0)
    assert not por_chave(adv, "best_lap"), textos(adv)
    return "só na reta final"


# ---------------------------------------------------------------------------
# Ao vivo: carro e pista
# ---------------------------------------------------------------------------

def test_live_abs_e_tc():
    eng = RaceEngineer()
    adv = eng.analyze_live(state(abs_intervention=0.8, tc_intervention=0.7), now=100.0)
    chaves = {a.key for a in adv}
    assert "abs" in chaves and "tc" in chaves, chaves
    return textos(adv)[:80]


def test_live_respeita_tempo_de_espera():
    """O mesmo aviso não pode sair a cada quadro."""
    eng = RaceEngineer()
    st = state(abs_intervention=0.9)
    primeiro = eng.analyze_live(st, now=100.0)
    logo_depois = eng.analyze_live(st, now=100.5)
    bem_depois = eng.analyze_live(st, now=140.0)
    assert primeiro, "primeiro aviso não saiu"
    assert not logo_depois, "repetiu meio segundo depois"
    assert bem_depois, "não voltou a avisar depois da espera"
    return "1 aviso, silêncio em +0.5s, novo aviso em +40s"


def test_live_pneu_e_freio():
    eng = RaceEngineer()
    adv = eng.analyze_live(state(tyre_temp=[118.0, 85.0, 85.0, 85.0],
                                 brake_temp=[850.0, 400.0, 400.0, 400.0]),
                           now=10.0)
    pneu = por_chave(adv, "tyre_hot")
    freio = por_chave(adv, "brake_hot")
    assert pneu and pneu[0].severity == CRITICAL, textos(adv)
    assert "dianteiro esquerdo" in pneu[0].text
    assert freio, textos(adv)
    return f"{pneu[0].text} | {freio[0].text}"


def test_live_pneus_frios_em_um_recado_so():
    """
    Carro inteiro frio é UMA informação, não quatro.

    Na volta de saída do box os quatro pneus estão frios; quatro frases para
    dizer isso enchem a fila de voz e empurram para fora o que importa.
    """
    eng = RaceEngineer()
    adv = eng.analyze_live(state(tyre_temp=[55.0] * 4), now=10.0)
    frios = por_chave(adv, "tyre_cold")
    assert len(frios) == 1, textos(adv)
    assert "Pneus" in frios[0].text, frios[0].text

    eng2 = RaceEngineer()
    adv2 = eng2.analyze_live(state(tyre_temp=[55.0, 85.0, 85.0, 85.0]), now=10.0)
    um = por_chave(adv2, "tyre_cold")
    assert len(um) == 1 and "dianteiro esquerdo" in um[0].text, textos(adv2)
    return f"{frios[0].text} ({frios[0].detail})"


def test_live_combustivel_e_bandeira():
    eng = RaceEngineer()
    adv = eng.analyze_live(state(fuel_laps_remaining=0.8, flag="AZUL"), now=10.0)
    chaves = {a.key for a in adv}
    assert "fuel" in chaves and "flag:AZUL" in chaves, chaves
    assert adv[0].severity == CRITICAL, adv[0].severity
    return textos(adv)[:80]


def test_live_combustivel_tranquilo_so_em_corrida():
    """
    Num treino livre de tanque cheio, "dá pra mais 30 voltas" é ruído puro.
    """
    eng = RaceEngineer()
    adv = eng.analyze_live(state(fuel_laps_remaining=8.4, session_type="Race"),
                           now=10.0)
    ok = por_chave(adv, "fuel_ok")
    assert ok and "8 voltas" in ok[0].text, textos(adv)

    treino = RaceEngineer().analyze_live(
        state(fuel_laps_remaining=30.0, session_type="Practice"), now=10.0)
    assert not por_chave(treino, "fuel_ok"), textos(treino)
    return ok[0].text


def test_live_penalidade_e_corta_caminho():
    eng = RaceEngineer()
    adv = eng.analyze_live(state(penalty_time=5.0, tyres_out=4), now=10.0)
    chaves = {a.key for a in adv}
    assert "penalty" in chaves and "cut" in chaves, chaves
    return textos(adv)[:80]


def test_live_pista_esfriando_e_esquentando():
    eng = RaceEngineer()
    eng.analyze_live(state(track_temp=34.0), now=10.0)      # referência
    frio = eng.analyze_live(state(track_temp=28.0), now=200.0)
    assert any("esfriando" in a.text for a in frio), textos(frio)
    quente = eng.analyze_live(state(track_temp=36.0), now=400.0)
    assert any("mais quente" in a.text for a in quente), textos(quente)
    return "asfalto esfriando e esquentando"


def test_live_pista_esfriando_nao_engole_a_queda():
    """
    A referência de temperatura só anda JUNTO com a fala.

    Se ela avançasse mesmo com o aviso engolido pelo tempo de espera, a pista
    esfriaria dez graus em silêncio, três a três — cada queda movendo a base e
    nenhuma sendo dita.
    """
    eng = RaceEngineer()
    eng.analyze_live(state(track_temp=34.0), now=10.0)          # referência
    primeiro = eng.analyze_live(state(track_temp=30.0), now=20.0)
    assert any("esfriando" in a.text for a in primeiro), textos(primeiro)

    # Dentro do tempo de espera: cala, mas NÃO perde a queda de vista
    engolido = eng.analyze_live(state(track_temp=27.0), now=30.0)
    assert not por_chave(engolido, "track_temp"), textos(engolido)

    # Passado o tempo de espera, a queda acumulada desde 30 graus sai
    depois = eng.analyze_live(state(track_temp=26.0), now=200.0)
    aviso = por_chave(depois, "track_temp")
    assert aviso, textos(depois)
    assert "30 para 26" in aviso[0].detail, aviso[0].detail
    return aviso[0].detail


def test_live_pista_verde_e_vento():
    eng = RaceEngineer()
    adv = eng.analyze_live(state(surface_grip=0.90, wind_speed=12.0), now=10.0)
    chaves = {a.key for a in adv}
    assert "grip" in chaves and "wind" in chaves, chaves
    return textos(adv)[:90]


def test_live_carro_saudavel_fica_calado():
    """Nada errado: o engenheiro não fala. É o teste mais importante da voz."""
    eng = RaceEngineer()
    adv = eng.analyze_live(state(), now=10.0)
    assert adv == [], textos(adv)
    return "silêncio absoluto"


def test_live_no_box_fica_calado():
    """
    Parado no box com pneu frio e delta ruim: nada disso é notícia.

    É o ruído que faz o piloto desligar a voz — e aí ele deixa de ouvir o que
    importa também.
    """
    eng = RaceEngineer()
    st = state(tyre_temp=[40.0] * 4, in_pit=True, speed_kmh=0.0, delta_time=2.0)
    assert eng.analyze_live(st, now=10.0) == []

    st_lane = state(tyre_temp=[40.0] * 4, in_pit_lane=True, speed_kmh=60.0)
    assert eng.analyze_live(st_lane, now=20.0) == []
    return "box e pit lane em silêncio"


def test_live_replay_e_pausa_ficam_calados():
    eng = RaceEngineer()
    assert eng.analyze_live(state(is_replay=True, tyre_temp=[130.0] * 4), now=1.0) == []
    assert eng.analyze_live(state(is_paused=True, tyre_temp=[130.0] * 4), now=2.0) == []
    return "replay e pausa em silêncio"


def test_live_bandeira_vale_ate_no_box():
    """Bandeira e penalidade não dependem de estar em pista."""
    eng = RaceEngineer()
    adv = eng.analyze_live(state(in_pit=True, flag="PRETA", penalty_time=5.0), now=10.0)
    chaves = {a.key for a in adv}
    assert "flag:PRETA" in chaves and "penalty" in chaves, chaves
    return textos(adv)[:70]


def test_live_limitador_ligado_na_pista():
    eng = RaceEngineer()
    adv = eng.analyze_live(state(pit_limiter=True, speed_kmh=120.0), now=10.0)
    lim = por_chave(adv, "limiter")
    assert lim and lim[0].severity == CRITICAL, textos(adv)
    parado = eng.analyze_live(state(pit_limiter=True, in_pit_lane=True,
                                    speed_kmh=60.0), now=30.0)
    assert not por_chave(parado, "limiter"), textos(parado)
    return lim[0].text


def test_live_dano_so_avisa_quando_piora():
    """A mesma amassada não pode ser anunciada a cada tempo de espera."""
    eng = RaceEngineer()
    primeiro = eng.analyze_live(state(car_damage=30.0), now=10.0)
    assert por_chave(primeiro, "damage"), textos(primeiro)

    igual = eng.analyze_live(state(car_damage=30.0), now=200.0)
    assert not por_chave(igual, "damage"), textos(igual)

    pior = eng.analyze_live(state(car_damage=70.0), now=400.0)
    dano = por_chave(pior, "damage")
    assert dano and dano[0].severity == CRITICAL, textos(pior)
    return "avisa em 30%, cala em 30%, volta a avisar em 70%"


def test_live_dano_volta_a_avisar_depois_do_reparo():
    """
    Consertou no box: a marca d'água desce junto.

    Sem isso, um amassado novo de 25% depois de um reparo ficaria mudo até
    superar os 70% de antes — exatamente quando o piloto mais precisa saber.
    """
    eng = RaceEngineer()
    grave = eng.analyze_live(state(car_damage=70.0), now=10.0)
    assert por_chave(grave, "damage"), textos(grave)

    eng.analyze_live(state(car_damage=0.0), now=100.0)          # reparado
    novo = eng.analyze_live(state(car_damage=25.0), now=200.0)
    dano = por_chave(novo, "damage")
    assert dano, textos(novo)
    assert "25%" in dano[0].detail, dano[0].detail
    return "avisa em 70%, repara, volta a avisar em 25%"


def test_live_ultima_volta():
    eng = RaceEngineer()
    adv = eng.analyze_live(state(total_laps=10, completed_laps=9), now=10.0)
    assert por_chave(adv, "last_lap"), textos(adv)
    meio = eng.analyze_live(state(total_laps=10, completed_laps=4), now=100.0)
    assert not por_chave(meio, "last_lap"), textos(meio)
    return "última volta anunciada uma vez"


# ---------------------------------------------------------------------------
# Escolha do que falar
# ---------------------------------------------------------------------------

def test_escolha_do_que_falar():
    """
    A voz recebe o essencial: o crítico e a curva onde mais se perdeu.

    O painel de texto mostra tudo; falar tudo em voz alta seria pior que não
    falar. E a curva que custou mais tempo precisa passar na frente de avisos
    de rotina, porque é ela que muda a próxima volta.
    """
    eng = RaceEngineer()
    curvas = [comparison(1, "C1", delta_t=0.12),
              comparison(2, "Ferradura", delta_t=0.42, d_brake=-20.0)]
    adv = eng.analyze_lap(
        curvas, state=state(total_laps=20, completed_laps=5, fuel_laps_remaining=6.0))

    falados = eng.pick_for_voice(adv, limit=2)
    assert len(falados) == 2, len(falados)
    assert any("Curva 2" in a.text for a in falados), textos(falados)

    # Com o resumo da volta, ele é o que se ouve: as curvas soltas repetiriam
    # o que ele já disse, e sobra lugar para o combustível.
    resumo = eng.lap_debrief(curvas, "1:30.100", 0.6)[0]
    falados = eng.pick_for_voice([resumo] + adv, limit=2)
    assert falados[0] is resumo, textos(falados)
    assert not [a for a in falados[1:] if a.corner], textos(falados)

    adv_crit = eng.analyze_live(state(fuel_laps_remaining=0.5), now=1.0) + adv
    falados = eng.pick_for_voice(adv_crit, limit=2)
    assert falados[0].severity == CRITICAL, falados[0].severity
    assert any("Curva 2" in a.text for a in falados), textos(falados)
    return textos(falados)[:90]


def debrief(*args, **kw):
    return [a.text for a in RaceEngineer().lap_debrief(*args, **kw)]


def test_resumo_diz_tempo_curva_e_causa():
    """Tempo, quanto custou, ONDE e POR QUÊ — a versão curta perde a 2ª curva."""
    curvas = [comparison(7, delta_t=0.12, d_throttle=25.0),
              comparison(4, delta_t=0.21, d_brake=-12.0),
              comparison(9, delta_t=0.10)]
    longa, curta = debrief(curvas, "1:32.456", 0.31)
    assert curta == ("1:32.4, 3 décimos atrás. Perdeu 2 décimos na Curva 4, "
                     "freou 12 metros antes"), curta
    assert longa == curta + (". E 1 décimo na Curva 7, pé no fundo só "
                             "25 metros depois"), longa
    return longa


def test_resumo_da_melhor_volta_ainda_aponta_curva():
    """Melhorar não é o fim da conversa: é quando mais se quer saber o resto."""
    t, = debrief([comparison(4, delta_t=0.21, d_vmin=-6.0, v_min=88.0)],
                 "1:31.900", -0.4)
    assert t == ("1:31.9, melhorou 4 décimos. Ainda tem 2 décimos na Curva 4, "
                 "passou 6 por hora mais devagar no ápice"), t
    # Quando o que aconteceu não diz o que fazer, a ordem vai junto
    lift = comparison(4, delta_t=0.21)
    lift.lap.throttle_lift, lift.ref.throttle_lift = 0.5, 0.0
    com_ordem, = debrief([lift], "1:31.900", 0.2)
    assert com_ordem.endswith("abriu o gás cedo e teve que tirar o pé: "
                              "espera o carro apontar pra abrir o gás"), com_ordem
    return t


def test_resumo_da_primeira_volta():
    """Sem nada para comparar, ele diz isso — em vez de ficar mudo ou inventar."""
    t, = debrief([], "1:32.456")
    assert "Primeira volta na conta" in t and "curva por curva" in t, t
    return t


def test_resumo_de_volta_com_corte_diz_onde():
    curva = corner(5, "C5", 0.40, 0.50)
    kw = dict(valid=False, corners=[curva], track_length=5000.0)
    t, = debrief([], "1:32.456", 0.3, cuts=[2250.0], **kw)
    assert t == "1:32.4, não vale: saiu da pista na Curva 5", t
    suja, = debrief([], "1:32.456", 0.3, **kw)
    assert "não vale" in suja and "pista" not in suja, suja
    return t


def test_resumo_sem_curva_perdida_ou_sem_tempo():
    limpo, = debrief([comparison(1, delta_t=0.02)], "1:32.456", 0.01)
    assert limpo == ("1:32.4, igual à referência. "
                     "Nenhuma curva passou de 1 décimo"), limpo
    for sem_tempo in ("", "--:--.---", None):
        assert debrief([], sem_tempo) == []
    erro, = debrief([comparison(6, delta_t=1.8, d_brake=-30.0)], "1:34.200", 1.7)
    assert erro.endswith("Perdeu 1,8 segundos na Curva 6"), erro
    return limpo


def test_tempo_de_volta_falado():
    falado = RaceEngineer().lap_debrief([], "1:05.432", 0.0)[0].spoken
    assert falado == "1 zero 5 e 4, igual à referência", falado
    falado = RaceEngineer().lap_debrief([], "2:32.456", 0.0)[0].spoken
    assert falado == "2 32 e 4, igual à referência", falado
    return falado


def test_texto_falado_usa_virgula():
    """
    O que vai para a voz usa vírgula decimal; o painel mantém o ponto.

    Em português, "0.42" é lido como "zero PONTO quarenta e dois" — soa errado.
    """
    eng = RaceEngineer()
    adv = [a for a in eng.analyze_lap([comparison(delta_t=0.42, d_brake=-20.0)])
           if a.corner == 1][0]
    assert "0.42" in adv.text, adv.text          # painel
    assert "0,42" in adv.spoken, adv.spoken      # voz
    assert "0.42" not in adv.spoken, adv.spoken
    assert adv.spoken.replace("0,42", "0.42") == adv.text
    return adv.spoken


def test_intervalo_minimo_entre_falas():
    eng = RaceEngineer()
    assert eng.should_speak(100.0)
    eng.mark_spoken(100.0)
    assert not eng.should_speak(101.0), "falou 1s depois da anterior"
    assert eng.should_speak(105.0), "não liberou depois do intervalo"
    return "intervalo entre falas respeitado"


# ---------------------------------------------------------------------------
# Entre voltas
# ---------------------------------------------------------------------------

def test_consistencia_ruim():
    eng = RaceEngineer()
    aviso = None
    for ms in (89000, 91500, 89200, 92000):
        aviso = eng.register_lap_time(ms)
    assert aviso is not None and aviso.key == "lap:consistencia", aviso
    assert "3.0 segundos" in aviso.text, aviso.text
    return aviso.text


def test_consistencia_boa():
    eng = RaceEngineer()
    aviso = None
    for ms in (89000, 89150, 89050, 89200):
        aviso = eng.register_lap_time(ms)
    assert aviso is not None and aviso.key == "lap:consistencia_ok", aviso
    return aviso.text


def test_consistencia_nao_se_repete():
    """
    O mesmo veredito não volta toda volta.

    "Ritmo consistente" repetido a cada volta é ruído; consistência só é
    notícia quando MUDA.
    """
    eng = RaceEngineer()
    for ms in (89000, 89150, 89050, 89200):
        primeiro = eng.register_lap_time(ms)
    assert primeiro is not None and primeiro.key == "lap:consistencia_ok"
    assert eng.register_lap_time(89100) is None, "repetiu o mesmo veredito"
    assert eng.register_lap_time(89050) is None, "repetiu o mesmo veredito"

    mudou = None
    for ms in (92000, 92500):
        mudou = eng.register_lap_time(ms) or mudou
    assert mudou is not None and mudou.key == "lap:consistencia", mudou
    return "fala na mudança, cala na repetição"


def test_consistencia_precisa_de_voltas():
    eng = RaceEngineer()
    assert eng.register_lap_time(89000) is None
    assert eng.register_lap_time(89100) is None
    return "só opina com voltas suficientes"


def test_consistencia_ignora_volta_de_box():
    eng = RaceEngineer()
    for ms in (89000, 89100, 89050):
        eng.register_lap_time(ms)
    assert eng.register_lap_time(12000) is None, "volta de 12s entrou na conta"
    return "volta curta descartada"


def test_consumo_alto():
    eng = RaceEngineer()
    # Três voltas gastando 2 L, depois uma gastando 3 L
    for litros in (50.0, 48.0, 46.0, 44.0):
        eng.register_fuel(litros)
    aviso = eng.register_fuel(41.0)
    assert aviso is not None and aviso.key == "lap:fuel_high", aviso
    assert "3.00 L" in aviso.detail and "2.00 L" in aviso.detail, aviso.detail
    return aviso.text


def test_consumo_na_media_fica_calado():
    eng = RaceEngineer()
    aviso = None
    for litros in (50.0, 48.0, 46.0, 44.0, 42.0):
        aviso = eng.register_fuel(litros)
    assert aviso is None, aviso
    return "consumo estável: silêncio"


def test_reabastecimento_nao_conta():
    """Encheu o tanque no pit: não é volta de consumo negativo."""
    eng = RaceEngineer()
    eng.register_fuel(20.0)
    assert eng.register_fuel(60.0) is None
    return "reabastecimento ignorado"


def test_combustivel_nao_fecha_a_corrida():
    eng = RaceEngineer()
    st = state(total_laps=20, completed_laps=5, fuel_laps_remaining=6.0)
    adv = eng.analyze_lap([], state=st)
    fuel = por_chave(adv, "lap:fuel_race")
    assert fuel, textos(adv)
    assert "6.0 voltas de autonomia para 15 restantes" in fuel[0].detail
    return fuel[0].detail


def test_combustivel_suficiente_fica_calado():
    eng = RaceEngineer()
    st = state(total_laps=20, completed_laps=5, fuel_laps_remaining=18.0)
    adv = eng.analyze_lap([], state=st)
    assert not por_chave(adv, "lap:fuel_race"), textos(adv)
    return "autonomia suficiente: silêncio"


# ---------------------------------------------------------------------------
# Localização: todo recado de pilotagem tem de dizer ONDE
# ---------------------------------------------------------------------------

def _volta_com_curvas(n=600, length=6000.0, **overrides):
    """
    Volta longa com duas curvas mapeadas e uma freada antes de cada uma.

    As curvas ficam em 2000–2300 m e 4000–4300 m; as freadas, nos 250 m que
    antecedem cada uma — que é onde elas acontecem de verdade, e era o que o
    localizador antigo não sabia ver.
    """
    dist = [i * (length / n) for i in range(n)]
    brake = []
    for d in dist:
        freando = (1750.0 <= d < 2000.0) or (3750.0 <= d < 4000.0)
        brake.append(0.9 if freando else 0.0)
    tel = {
        "times": [i * 0.05 for i in range(n)],
        "distance": dist,
        "speed": [150.0] * n,
        "gas": [0.0 if b > 0 else 1.0 for b in brake],
        "brake": brake,
        "rpm": [7800.0] * n,
        "gear": [5] * n,
        "steer": [0.0] * n,
        "g_lat": [0.0] * n,
        "car_x": [float(i) for i in range(n)],
        "car_z": [0.0] * n,
        "abs_intervention": [0.0] * n,
        "tc_intervention": [0.0] * n,
    }
    tel.update(overrides)
    return tel


def _curvas_mapeadas(length=6000.0):
    """Os CornerComparison de duas curvas nomeadas, como a UI os passa."""
    return [comparison(index=1, name="Ferradura",
                       start=2000.0 / length, end=2300.0 / length),
            comparison(index=2, name="Pinheirinho",
                       start=4000.0 / length, end=4300.0 / length)]


def test_abs_diz_em_qual_freada():
    """
    O recado de roda travada tem de nomear a curva.

    Este era o defeito principal: o ABS atua na FREADA, que acontece na reta
    antes da curva. O localizador antigo só reconhecia o interior da curva,
    não achava nada, e o recado saía "o ABS atuou muito nessa volta" — sem
    lugar, e por isso inútil numa volta de dois minutos.
    """
    eng = RaceEngineer()
    n, length = 600, 6000.0
    # ABS trabalhando na freada da SEGUNDA curva (3750–4000 m)
    absi = []
    for i in range(n):
        d = i * (length / n)
        absi.append(0.9 if 3750.0 <= d < 4000.0 else 0.0)
    telem = _volta_com_curvas(n, length, abs_intervention=absi)
    adv = eng.analyze_lap(_curvas_mapeadas(length), lap_telemetry=telem,
                          state=_state_com_pista(length))
    abs_adv = por_chave(adv, "lap:abs")
    assert abs_adv, textos(adv)
    texto = abs_adv[0].text
    assert "Curva 2" in texto, texto
    assert "freada" in texto, texto
    assert abs_adv[0].corner == 2, abs_adv[0].corner
    return texto


def test_recado_sem_mapa_de_curvas_nao_inventa_lugar():
    """
    Sem mapa de curvas o recado sai SEM lugar — nunca com um lugar inventado.

    Um lugar errado é pior que nenhum: o piloto passa a volta seguinte
    trabalhando a curva errada.
    """
    eng = RaceEngineer()
    n, length = 600, 6000.0
    absi = [0.9 if 3750.0 <= i * (length / n) < 4000.0 else 0.0
            for i in range(n)]
    telem = _volta_com_curvas(n, length, abs_intervention=absi)
    adv = eng.analyze_lap([], lap_telemetry=telem)      # sem curvas
    abs_adv = por_chave(adv, "lap:abs")
    assert abs_adv, textos(adv)
    texto = abs_adv[0].text
    assert "travando a roda" in texto, texto
    # Nenhum nome de curva e nenhuma fase: o recado sai só com o problema.
    # ("no ponto de freada" faz parte da instrução, não é localização.)
    assert "freada da" not in texto and "freada do" not in texto, texto
    assert "Curva" not in texto, texto
    assert abs_adv[0].corner is None
    return "recado dito sem localização inventada"


def test_repisada_diz_em_qual_freada():
    """A repisada de freio também aponta a freada em que foi pior."""
    eng = RaceEngineer()
    n, length = 600, 6000.0
    telem = _volta_com_curvas(n, length)
    # Repisa em TODAS as freadas: o vício existe. Precisa haver freadas
    # suficientes para a medida valer (MIN_BRAKE_ZONES), então a volta ganha
    # mais quatro freadas curtas.
    dist = telem["distance"]
    brake = list(telem["brake"])
    for k, base in enumerate((500.0, 1000.0, 2800.0, 3200.0)):
        for i, d in enumerate(dist):
            if base <= d < base + 200.0:
                brake[i] = 0.9
    # Degrau de repisada no fim de cada freada
    dentro = False
    for i in range(1, len(brake)):
        if brake[i] > 0.15 and brake[i - 1] <= 0.15:
            dentro = True
            passo = 0
        if dentro and brake[i] > 0.15:
            passo += 1
            if passo == 8:
                brake[i] = 0.5              # começou a soltar
            elif passo == 9:
                brake[i] = 0.9              # e repisou
        if brake[i] <= 0.15:
            dentro = False
    telem["brake"] = brake
    telem["gas"] = [0.0 if b > 0 else 1.0 for b in brake]
    adv = eng.analyze_lap(_curvas_mapeadas(length), lap_telemetry=telem,
                          state=_state_com_pista(length))
    jit = por_chave(adv, "lap:brake_jitter")
    assert jit, textos(adv)
    texto = jit[0].text
    # Entre freadas de mesma gravidade, o engenheiro fala da que tem nome:
    # quatro das seis freadas desta volta caem em retas, e apontar uma delas
    # devolveria um recado sem lugar tendo lugar disponível.
    assert "Curva 1" in texto or "Curva 2" in texto, texto
    assert jit[0].corner in (1, 2), jit[0].corner
    return texto


def test_nome_proprio_da_curva_vai_para_o_detalhe():
    """
    A fala usa o número; o nome do mapa continua visível no painel.

    Chamar a curva pelo número é o que o piloto pediu — "curva 7" se localiza
    na hora. Mas quem mapeou a pista à mão escreveu "Ferradura" por um motivo,
    e o painel tem tempo de leitura que a fala não tem: o nome vai para o
    detalhe, onde amarra o número ao lugar sem atrapalhar o recado.
    """
    eng = RaceEngineer()
    adv = eng.analyze_lap([comparison(1, "Ferradura", delta_t=0.30,
                                      d_brake=-20.0)])
    alvo = [a for a in adv if a.corner == 1]
    assert alvo, textos(adv)
    assert "Curva 1" in alvo[0].text, alvo[0].text
    assert "Ferradura" not in alvo[0].text, alvo[0].text
    assert "Ferradura" in alvo[0].detail, alvo[0].detail
    return f"fala: {alvo[0].text[:38]}... | painel: {alvo[0].detail}"


def test_curva_sem_nome_nao_repete_o_rotulo_no_detalhe():
    """Pista sem mapeamento manual: nada de "Curva 1 | Curva 1" no painel."""
    eng = RaceEngineer()
    adv = eng.analyze_lap([comparison(1, "Curva 1", delta_t=0.30,
                                      d_brake=-20.0)])
    alvo = [a for a in adv if a.corner == 1]
    assert alvo, textos(adv)
    assert not alvo[0].detail.startswith("Curva 1"), alvo[0].detail
    return f"detalhe: {alvo[0].detail}"


def test_live_agravou_nao_espera():
    """
    "Esquentando" dito há cinco segundos não engole "superaquecido".

    O tempo de espera era um só por pneu: o recado crítico, que é o que faz o
    piloto agir, ficava preso atrás do aviso brando por até 25 segundos.
    """
    eng = RaceEngineer()

    def pneu(temp, now):
        adv = eng.analyze_live(state(tyre_temp=[temp, 85.0, 85.0, 85.0]), now)
        return [a.severity for a in por_chave(adv, "tyre_hot:0")]

    assert pneu(106.0, 10.0) == [ATTENTION]
    assert pneu(116.0, 15.0) == [CRITICAL], "o crítico ficou preso na espera"
    assert pneu(117.0, 16.0) == [], "crítico repetido espera a sua vez"
    assert pneu(106.0, 17.0) == [], "e o brando não volta logo depois dele"

    adv = eng.analyze_live(state(fuel_laps_remaining=1.5), now=100.0)
    assert por_chave(adv, "fuel")[0].severity == ATTENTION
    adv = eng.analyze_live(state(fuel_laps_remaining=0.9), now=105.0)
    assert por_chave(adv, "fuel")[0].severity == CRITICAL, textos(adv)

    eng.analyze_live(state(car_damage=45.0), now=200.0)
    adv = eng.analyze_live(state(car_damage=52.0), now=202.0)   # piorou só 7
    assert por_chave(adv, "damage")[0].severity == CRITICAL, textos(adv)
    return "pneu, combustível e dano"


def test_live_setor_engolido_pela_espera_ainda_e_dito():
    eng = RaceEngineer()
    assert por_chave(eng.analyze_live(state(s1_delta=0.20), 10.0), "sector")
    eng.analyze_live(state(s1_delta=0.0), 11.0)                 # volta nova
    assert not por_chave(eng.analyze_live(state(s1_delta=0.40), 12.0), "sector")
    adv = por_chave(eng.analyze_live(state(s1_delta=0.40), 13.5), "sector")
    assert adv and "0.40" in adv[0].text, "marcou como dito o que ninguém ouviu"
    assert not por_chave(eng.analyze_live(state(s1_delta=0.40), 60.0), "sector")
    return adv[0].text


def test_live_volta_invalida_nao_promete_melhor_volta():
    kw = dict(track_position=0.96, delta_time=-0.4)
    assert por_chave(RaceEngineer().analyze_live(state(**kw), 10.0), "best_lap")
    adv = RaceEngineer().analyze_live(state(is_valid_lap=False, **kw), 10.0)
    assert not por_chave(adv, "best_lap"), textos(adv)
    return "volta com corte: silêncio"


def test_live_combustivel_contra_o_fim_da_corrida():
    """O tanque se mede contra o que FALTA da corrida, não contra zero."""
    def em(autonomia, feitas, pos=0.5):
        adv = RaceEngineer().analyze_live(
            state(total_laps=10, completed_laps=feitas, track_position=pos,
                  fuel_laps_remaining=autonomia), 10.0)
        return {a.key: a for a in adv if a.key.startswith("fuel")}

    # Falta 1,5 volta e o tanque dá 1,9: sobra. Antes: "combustível baixo".
    final = em(1.9, 8)
    assert set(final) == {"fuel_ok"}, set(final)
    assert "até o fim" in final["fuel_ok"].text
    # Falta meia volta e o tanque dá 0,8: também sobra
    assert set(em(0.8, 9)) == {"fuel_ok"}
    # Falta 1,5 e o tanque dá 1,2: não chega
    assert set(em(1.2, 8)) == {"fuel"}
    # Autonomia de 6 com 8,5 por fazer: nada tranquilo
    assert em(6.0, 1) == {}, "chamou de tranquilo um tanque que não fecha"
    return final["fuel_ok"].text


def test_consumo_depois_da_parada():
    eng = RaceEngineer()
    for litros in (50.0, 48.0, 46.0, 44.0):
        eng.register_fuel(litros)
    # Duas voltas de box, com um pouco de gasolina a mais no meio
    assert eng.register_fuel(41.0, pit_lap=True) is None
    assert eng.register_fuel(40.0, pit_lap=True) is None
    assert eng.register_fuel(38.0) is None, "somou as voltas de box no consumo"
    assert eng._fuel_history == [2.0, 2.0, 2.0, 2.0], eng._fuel_history
    return "2 L por volta, antes e depois da parada"


def test_tc_soma_por_curva():
    """
    A curva do recado é a que mais cortou, não a do maior pico; e o corte na
    reta é da curva que ficou PARA TRÁS, ainda que a seguinte esteja perto.
    """
    n = 200
    tc = [0.0] * n
    tc[30] = 1.0                                    # pico solto na Curva 1
    for i in range(94, 110):                        # 2350-2725 m
        tc[i] = 0.7
    telem = lap_channels(n, tc_intervention=tc)     # 25 m por amostra
    comps = [comparison(1, "A", start=0.10, end=0.20),
             comparison(2, "B", start=0.40, end=0.50),   # 2000-2500 m
             comparison(3, "C", start=0.57, end=0.65)]   # começa a 125 m dali
    tc_adv = por_chave(RaceEngineer().analyze_lap(comps, lap_telemetry=telem),
                       "lap:tc")
    assert tc_adv[0].corner == 2, tc_adv[0].text
    assert "na saída da Curva 2" in tc_adv[0].text, tc_adv[0].text
    assert "94% disso na Curva 2" in tc_adv[0].detail, tc_adv[0].detail
    return f"{tc_adv[0].text} ({tc_adv[0].detail})"


def test_volta_e_varrida_uma_vez():
    """Golpes de acelerador e freadas saem de uma varredura por volta."""
    from core import driving_analysis as da
    n = 400
    freio = [0.8 if i % 50 < 20 else 0.0 for i in range(n)]
    telem = lap_channels(n, brake=freio, gas=[1.0 - b for b in freio],
                         abs_intervention=[b for b in freio])
    contas = {"detect_punta_tacos": 0, "brake_zones": 0}
    originais = {k: getattr(da, k) for k in contas}

    def espiao(nome):
        def f(*a, **kw):
            contas[nome] += 1
            return originais[nome](*a, **kw)
        return f

    for k in contas:
        setattr(da, k, espiao(k))
    try:
        adv = RaceEngineer().analyze_lap([], lap_telemetry=telem)
    finally:
        for k, f in originais.items():
            setattr(da, k, f)
    assert por_chave(adv, "lap:abs"), "o cenário precisa usar as freadas"
    assert contas == {"detect_punta_tacos": 1, "brake_zones": 1}, contas
    return str(contas)


for nome, fn in [
    ("ao vivo: agravou para crítico, não espera", test_live_agravou_nao_espera),
    ("ao vivo: setor engolido pela espera ainda é dito",
     test_live_setor_engolido_pela_espera_ainda_e_dito),
    ("ao vivo: volta inválida não promete melhor volta",
     test_live_volta_invalida_nao_promete_melhor_volta),
    ("ao vivo: combustível contra o fim da corrida",
     test_live_combustivel_contra_o_fim_da_corrida),
    ("consumo depois da parada", test_consumo_depois_da_parada),
    ("TC somado por curva", test_tc_soma_por_curva),
    ("a volta é varrida uma vez", test_volta_e_varrida_uma_vez),
    ("curva: freou antes", test_freou_antes),
    ("curva: entrou devagar no ápice", test_entrou_devagar),
    ("curva: demorou a acelerar", test_demorou_a_acelerar),
    ("curva: ponto de freio quase certo", test_ponto_de_freio_quase_certo),
    ("curva: perda sem causa não inventa motivo", test_perda_sem_causa_identificada),
    ("curva: prioridade pelo tempo perdido", test_prioridade_por_tempo_perdido),
    ("curva: o painel lista todas as que custaram", test_painel_lista_toda_curva_que_custou_tempo),
    ("curva: vem antes dos vícios da volta", test_painel_poe_as_curvas_antes_dos_vicios),
    ("curva: erro grande não vira aula", test_curva_perdida_por_erro_nao_vira_aula),
    ("curva: reforço positivo onde ganhou", test_reforco_positivo),
    ("curva: reforço positivo diz o porquê", test_reforco_positivo_diz_o_porque),
    ("curva: marcha errada no ápice", test_curva_marcha_errada_no_apice),
    ("curva: velocidade de saída", test_curva_velocidade_de_saida),
    ("curva: de gás cheio virou freada", test_curva_de_gas_cheio),
    ("curva: fora da linha da referência", test_curva_fora_da_linha),
    ("curva: mesmo traçado não vira conselho", test_traçado_igual_nao_vira_conselho),
    ("volta boa não gera crítica", test_volta_boa_nao_gera_critica),
    ("ruído de milésimos é ignorado", test_ruido_ignorado),
    ("sem referência, silêncio sobre curvas", test_sem_referencia_nao_fala_de_curva),
    ("setores: aponta o pior", test_setores_apontam_o_pior),
    ("setores: volta bem distribuída", test_setores_volta_bem_distribuida),
    ("setores: ponto forte precisa de padrão", test_setor_forte_precisa_de_padrao),
    ("setores: reanálise não inventa ponto forte", test_reanalise_nao_inventa_ponto_forte),
    ("setores: sem tempos, silêncio", test_sem_setores_fica_calado),
    ("pedais: freio e acelerador juntos", test_freio_e_acelerador_juntos),
    ("pedais: freio limpo fica calado", test_freio_limpo_fica_calado),
    ("pedais: punta-taco não vira overlap", test_punta_taco_nao_vira_erro_de_overlap),
    ("pedais: punta-taco com oscilação no freio", test_punta_taco_com_oscilacao_no_freio),
    ("pedais: freio solto em degraus", test_freio_solto_em_degraus),
    ("pedais: freio largado de uma vez", test_freio_largado_de_uma_vez),
    ("pedais: soltura progressiva fica calada", test_freio_solto_progressivo_fica_calado),
    ("volante: subesterço", test_subesterco),
    ("volante: brusco contra a referência", test_volante_brusco_contra_a_referencia),
    ("volante: suave não é assunto", test_volante_suave_nao_e_assunto),
    ("motor: troca cedo demais", test_troca_cedo_demais),
    ("motor: troca na faixa fica calado", test_troca_na_faixa_fica_calado),
    ("motor: batendo no corte", test_batendo_no_corte),
    ("motor: sem RPM máximo não opina", test_sem_rpm_maximo_nao_opina),
    ("ABS: vício de freada na volta", test_abs_vicio_de_freada),
    ("ABS: o recado diz em qual freada", test_abs_diz_em_qual_freada),
    ("sem mapa de curvas não inventa lugar",
     test_recado_sem_mapa_de_curvas_nao_inventa_lugar),
    ("repisada: o recado diz em qual freada",
     test_repisada_diz_em_qual_freada),
    ("ABS: travada isolada não vira vício", test_abs_pontual_nao_vira_vicio),
    ("TC: aponta a curva do pior corte", test_tc_localiza_a_curva),
    ("nome próprio da curva vai para o detalhe",
     test_nome_proprio_da_curva_vai_para_o_detalhe),
    ("curva sem nome não repete o rótulo no detalhe",
     test_curva_sem_nome_nao_repete_o_rotulo_no_detalhe),
    ("não fala de setup", test_nao_fala_de_setup),
    ("ao vivo: delta perdendo tempo", test_live_delta_perdendo),
    ("ao vivo: delta voando", test_live_delta_voando),
    ("ao vivo: delta só fala quando muda", test_live_delta_so_fala_quando_muda),
    ("ao vivo: delta pequeno é ruído", test_live_delta_pequeno_e_ruido),
    ("ao vivo: setor que fechou", test_live_setor_fechado),
    ("ao vivo: setor não repete", test_live_setor_nao_repete),
    ("ao vivo: melhor volta ameaçada", test_live_melhor_volta_ameacada),
    ("ao vivo: melhor volta na mão", test_live_melhor_volta_na_mao),
    ("ao vivo: melhor volta só na reta final", test_live_meio_da_volta_nao_fala_de_melhor_volta),
    ("ao vivo: ABS e TC", test_live_abs_e_tc),
    ("ao vivo: tempo de espera entre repetições", test_live_respeita_tempo_de_espera),
    ("ao vivo: pneu e freio superaquecidos", test_live_pneu_e_freio),
    ("ao vivo: pneus frios em um recado só", test_live_pneus_frios_em_um_recado_so),
    ("ao vivo: combustível e bandeira", test_live_combustivel_e_bandeira),
    ("ao vivo: combustível tranquilo só em corrida", test_live_combustivel_tranquilo_so_em_corrida),
    ("ao vivo: penalidade e corta-caminho", test_live_penalidade_e_corta_caminho),
    ("ao vivo: asfalto esfriando e esquentando", test_live_pista_esfriando_e_esquentando),
    ("ao vivo: queda de temperatura não é engolida", test_live_pista_esfriando_nao_engole_a_queda),
    ("ao vivo: pista verde e vento", test_live_pista_verde_e_vento),
    ("ao vivo: carro saudável fica calado", test_live_carro_saudavel_fica_calado),
    ("ao vivo: no box e no pit lane fica calado", test_live_no_box_fica_calado),
    ("ao vivo: replay e pausa ficam calados", test_live_replay_e_pausa_ficam_calados),
    ("ao vivo: bandeira vale até no box", test_live_bandeira_vale_ate_no_box),
    ("ao vivo: limitador ligado na pista", test_live_limitador_ligado_na_pista),
    ("ao vivo: dano só avisa quando piora", test_live_dano_so_avisa_quando_piora),
    ("ao vivo: dano volta a avisar depois do reparo", test_live_dano_volta_a_avisar_depois_do_reparo),
    ("ao vivo: última volta", test_live_ultima_volta),
    ("escolha do que vai para a voz", test_escolha_do_que_falar),
    ("resumo: tempo, curva e causa", test_resumo_diz_tempo_curva_e_causa),
    ("resumo: a melhor volta ainda aponta curva", test_resumo_da_melhor_volta_ainda_aponta_curva),
    ("resumo: primeira volta", test_resumo_da_primeira_volta),
    ("resumo: volta com corte diz onde", test_resumo_de_volta_com_corte_diz_onde),
    ("resumo: sem curva perdida, sem tempo", test_resumo_sem_curva_perdida_ou_sem_tempo),
    ("resumo: tempo de volta falado", test_tempo_de_volta_falado),
    ("texto falado usa vírgula decimal", test_texto_falado_usa_virgula),
    ("intervalo mínimo entre falas", test_intervalo_minimo_entre_falas),
    ("consistência ruim", test_consistencia_ruim),
    ("consistência boa", test_consistencia_boa),
    ("consistência não se repete", test_consistencia_nao_se_repete),
    ("consistência exige voltas suficientes", test_consistencia_precisa_de_voltas),
    ("consistência ignora volta de box", test_consistencia_ignora_volta_de_box),
    ("consumo alto na volta", test_consumo_alto),
    ("consumo na média fica calado", test_consumo_na_media_fica_calado),
    ("reabastecimento não conta como consumo", test_reabastecimento_nao_conta),
    ("combustível não fecha a corrida", test_combustivel_nao_fecha_a_corrida),
    ("combustível suficiente fica calado", test_combustivel_suficiente_fica_calado),
]:
    check(nome, fn)

print()
fails = [r for r in results if not r[1]]
for nome, ok, detail in results:
    print(f"  [{'OK ' if ok else 'ERRO'}] {nome}" + (f"   ({detail})" if detail else ""))
print(f"\n=== {len(results) - len(fails)}/{len(results)} verificacoes passaram ===")
sys.exit(1 if fails else 0)
