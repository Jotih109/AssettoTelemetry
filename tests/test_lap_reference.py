"""
tests/test_lap_reference.py — A volta completa PRECISA valer como referência
============================================================================

O defeito que este arquivo existe para nunca deixar voltar: o piloto fechava a
volta, ela aparecia na tabela, e o app do jogo seguia "sem referência".

No Assetto Corsa há duas marcas independentes na pista. A linha de chegada zera
o cronômetro; o começo da linha da IA zera a posição (`normalizedCarPosition`).
Elas quase nunca caem no mesmo metro, e bastava UM de diferença para a volta ser
dada como incompleta: sem referência, sem mapa de curvas, e o engenheiro sem
nada para dizer além de elogio genérico. O simulador zerava as duas juntas, e
por isso nenhum teste via.

Duas camadas:

  * o SessionManager, com a linha fora do zero nos dois sentidos e os sinais do
    jogo chegando em qualquer ordem;
  * a janela de verdade, alimentada pelas estruturas de memória do AC, olhando o
    que chega ao app do jogo e o que o engenheiro FALA.

    python tests/test_lap_reference.py
"""

import contextlib
import io
import os
import re
import shutil
import sys
import tempfile
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from core import apexview_link as link
from core import config, lap_library, session_manager
from core import corner_analysis as ca
from core.models import TelemetryState
from core.session_manager import SessionManager, parse_lap_time_ms

L = 2000.0          # pista (m)
T = 40.0            # volta (s), a 180 km/h constantes
HZ = 20


def tempo(ms):
    return f"{ms // 60000}:{(ms % 60000) // 1000:02d}.{ms % 1000:03d}"


def quadro(t, off=0.0, contador=0, oficial=0, **kw):
    """
    O jogo no instante `t`. `off` > 0: a posição zera depois do cronômetro (m).

    `contador` e `oficial` atrasam, em quadros, o número da volta e o tempo da
    volta fechada em relação ao zero do cronômetro.
    """
    s = TelemetryState(is_connected=True)
    s.track_name, s.car_name, s.track_length = "Pista", "Carro", L
    volta = int(t // T)
    ms = int(round((t - volta * T) * 1000))
    s.track_position = ((ms / 1000.0 / T) - off / L) % 1.0
    s.distance_traveled = s.track_position * L
    s.current_time = tempo(ms)
    s.completed_laps = max(0, int((t - contador / HZ) // T))
    s.lap_number = s.completed_laps + 1
    fechadas = max(0, int((t - oficial / HZ) // T))
    s.last_time = tempo(int(T * 1000) + fechadas) if fechadas else "--:--.---"
    s.sector_index = min(2, int(ms / 1000.0 / T * 3))
    s.speed_kmh, s.fuel, s.session_type = L / T * 3.6, 40.0, "Practice"
    for k, v in kw.items():
        setattr(s, k, v)
    return s


class ComPasta(unittest.TestCase):

    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="ac_ref_")
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)

    def sessao(self):
        with contextlib.redirect_stdout(io.StringIO()):
            sm = SessionManager(data_dir=tempfile.mkdtemp(dir=self.dir))
            sm.auto_load_ghosts(quadro(0.0))
        return sm

    @staticmethod
    def roda(sm, de, ate, **kw):
        """Dirige de `de` a `ate` (s) e devolve os deltas mostrados."""
        deltas = []
        with contextlib.redirect_stdout(io.StringIO()) as saida:
            for i in range(int(de * HZ), int(ate * HZ)):
                s = quadro(i / HZ, **kw)
                sm.process_state(s, reference_ghost=sm.session_best_lap_ghost)
                deltas.append(s.delta_time)
        sm.log = saida.getvalue()
        return deltas


class TestLinhaForaDoZero(ComPasta):

    def test_volta_inteira_vale_em_qualquer_pista_e_ordem_de_sinal(self):
        for off in (0.0, 1.0, 20.0, 60.0, -1.0, -20.0, -60.0):
            for contador, oficial in ((0, 0), (0, 5), (3, 5), (3, 30), (0, 30)):
                with self.subTest(off=off, contador=contador, oficial=oficial):
                    sm = self.sessao()
                    self.roda(sm, 0, 2.1 * T, off=off, contador=contador,
                              oficial=oficial)
                    voltas = sm.completed_laps
                    self.assertEqual(
                        [(v["lap_time_str"], v["metadata"]["full_lap"], v["valid"])
                         for v in voltas],
                        [("0:40.001", True, True), ("0:40.002", True, True)])
                    self.assertEqual(
                        sm.best_lap_ghost["metadata"]["lap_time_str"], "0:40.001")
                    tel = sm.telemetry_for(voltas[-1])
                    d, t = tel["distance"], tel["times"]
                    self.assertEqual(d, sorted(d), "a distância voltou para trás")
                    self.assertEqual(t, sorted(t))
                    self.assertGreater(d[-1] - d[0], 0.99 * L)
                    self.assertLess(t[0], 0.2)

    def test_o_delta_nao_salta_perto_da_linha(self):
        """No mesmo ritmo da referência o delta é zero — inclusive na linha."""
        for off in (20.0, -20.0):
            with self.subTest(off=off):
                sm = self.sessao()
                self.roda(sm, 0, 1.2 * T, off=off, oficial=5)
                deltas = self.roda(sm, 1.2 * T, 2.95 * T, off=off, oficial=5)
                self.assertLess(max(abs(d) for d in deltas), 0.06)

    def test_app_aberto_no_meio_da_volta(self):
        sm = self.sessao()
        self.roda(sm, 0.4 * T, 0.6 * T, off=20.0)
        self.assertEqual(sm.reference_hint(), "próxima volta conta")
        self.roda(sm, 0.6 * T, 1.3 * T, off=20.0, oficial=5)
        self.assertFalse(sm.best_lap_ghost["metadata"].get("lap_time_str"))
        self.assertIn("incompleta", sm.log)
        self.assertIn("incompleta", sm.historic_laps[-1]["why_not"])
        self.assertEqual(sm.reference_hint(), "feche esta volta")
        self.roda(sm, 1.3 * T, 2.3 * T, off=20.0, oficial=5)
        self.assertEqual(sm.best_lap_ghost["metadata"]["lap_time_str"], "0:40.002")
        self.assertNotIn("why_not", sm.historic_laps[-1])

    def test_voltar_ao_box_no_meio_nao_fecha_volta_inteira(self):
        """ESC > voltar ao box: posição e cronômetro zeram, e volta não houve."""
        sm = self.sessao()
        self.roda(sm, 0, 0.6 * T, off=20.0)
        self.roda(sm, 0, 2.0, off=20.0, in_pit=True, speed_kmh=0.0)
        self.assertEqual(sm.reference_hint(), "próxima volta conta")
        self.roda(sm, 2.0, 0.5 * T, off=20.0)
        self.assertFalse([v for v in sm.completed_laps if v["metadata"]["full_lap"]])
        self.assertFalse(sm.best_lap_ghost["metadata"].get("lap_time_str"))


class TestReferenciaProvisoria(ComPasta):

    def test_so_ate_a_primeira_volta_limpa(self):
        sm = self.sessao()
        self.roda(sm, 0, 0.5 * T, off=5.0)
        self.roda(sm, 0.5 * T, 0.52 * T, off=5.0, tyres_out=4)
        self.roda(sm, 0.52 * T, 1.3 * T, off=5.0, oficial=5)
        prov = sm.provisional_lap_ghost
        self.assertEqual((prov["metadata"]["lap_time_str"],
                          prov["metadata"]["provisional"]), ("0:40.001", True))
        self.assertTrue(prov["telemetry"]["times"])
        # Não é recorde de nada, e o corte ficou anotado no lugar certo
        self.assertFalse(sm.best_lap_ghost["metadata"].get("lap_time_str"))
        self.assertEqual(len(sm.completed_laps[-1]["cuts"]), 1)
        self.assertAlmostEqual(sm.completed_laps[-1]["cuts"][0], 0.5 * L - 5.0, delta=5.0)
        self.assertIn("saiu da pista", sm.historic_laps[-1]["why_not"])
        self.roda(sm, 1.3 * T, 2.3 * T, off=5.0, oficial=5)
        self.assertEqual(sm.best_lap_ghost["metadata"]["lap_time_str"], "0:40.002")


class TestFreadaAntesDaLinha(unittest.TestCase):

    def test_curva_1_com_a_volta_comecando_antes_do_metro_zero(self):
        """
        A volta vai de -20 a 1980 m. A freada da Curva 1 começa 50 m antes do
        zero, portanto na volta anterior — e é lá que ela tem que ser achada.
        """
        dist = [-20.0 + i * 2.0 for i in range(1001)]
        def volta():
            vel, freio = [], []
            for d in dist:
                r = d % L
                freando = r >= L - 50.0 or r < 40.0
                caiu = (r - (L - 50.0)) if r >= L - 50.0 else r + 50.0
                vel.append(220.0 - caiu if freando else min(220.0, 130.0 + max(0.0, r - 40.0)))
                freio.append(0.9 if freando else 0.0)
            return {"distance": dist, "times": [i * 0.04 for i in range(1001)],
                    "speed": vel, "brake": freio, "gas": [1.0 - 1.0 * (b > 0) for b in freio]}
        curva = ca.Corner(index=1, name="Curva 1", start=20.0 / L, end=90.0 / L)
        m = ca.analyze_corner(volta(), curva, L, search_from_m=-200.0,
                              search_to_m=300.0, previous=volta())
        self.assertIsNotNone(m.braking_point_m)
        self.assertAlmostEqual(m.braking_point_m % L, L - 50.0, delta=4.0)


# ---------------------------------------------------------------------------
# A janela inteira: memória do AC -> dashboard -> app do jogo e voz
# ---------------------------------------------------------------------------

#: A posição zera 7 m depois da linha de chegada
OFFSET = 7.0


class Voz:
    """Anota o que seria dito, e onde o carro estava."""
    enabled, volume = True, 100

    def __init__(self, onde):
        self.onde, self.ditos = onde, []

    def say(self, texto, priority=None, ttl=None, volume=None):
        self.ditos.append((*self.onde(), texto))

    def clear(self):
        pass

    stop = clear


class TestDashboardNoAssettoCorsa(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        from PyQt5.QtWidgets import QApplication
        import ui.main_window as mw
        import weekend_sim as sim
        from core.engine import TelemetryEngine
        from providers.mock import MockTelemetryProvider
        cls.mw, cls.sim = mw, sim
        cls.app = QApplication.instance() or QApplication([])
        cls.dir = tempfile.mkdtemp(prefix="ac_ref_ui_")
        cls.addClassCleanup(shutil.rmtree, cls.dir, ignore_errors=True)

        def pasta(nome):
            caminho = os.path.join(cls.dir, nome)
            os.makedirs(caminho, exist_ok=True)
            return caminho

        cls.relogio = [1000.0]
        patches = [mock.patch.object(config, "get_base_dir", lambda: cls.dir),
                   mock.patch.object(config, "_shared", None),
                   mock.patch.object(mw, "AUTO_EXPORT_ON_BEST_LAP", False),
                   mock.patch.object(mw.time, "monotonic", lambda: cls.relogio[0]),
                   mock.patch.object(link, "BLOCK_NAME", f"ApexViewTeste.r{os.getpid()}")]
        patches += [mock.patch.object(m, "get_app_dir", pasta)
                    for m in (session_manager, lap_library, mw, ca)]
        for p in patches:
            p.start()
            cls.addClassCleanup(p.stop)
        ca.save_corner_map(ca.CornerMap(track="Spa", track_length=sim.TRACK_LENGTH,
                                        corners=sim.CORNERS, source="manual"), auto=False)
        cls.win = w = mw.DashboardMainWindow(
            TelemetryEngine(provider=MockTelemetryProvider(), hz=60))
        cls.addClassCleanup(w.close)
        w.engine.stop()
        w.engine.on_update.disconnect()
        w.graph_every_n_frames = 10 ** 9      # desenhar curva não está em teste
        cls.modo_inicial = w.engineer_panel.mode
        cls.onde = (0, 0.0)
        cls.voz = w.voice = Voz(lambda: cls.onde)
        cls.dirige()

    @classmethod
    def pelo_jogo(cls, st):
        """O mesmo quadro, escrito e lido pelas estruturas de memória do AC."""
        from providers import assettocorsa as ac
        g, p, e = ac.SPageFileGraphic(), ac.SPageFilePhysics(), ac.SPageFileStatic()
        e.maxRpm, e.maxFuel, e.sectorCount = 8500, 60, 3
        e.trackSPlineLength = cls.sim.TRACK_LENGTH
        p.gas, p.brake, p.steerAngle = st.gas, st.brake, st.steer_norm
        p.speedKmh, p.gear, p.rpms, p.fuel = st.speed_kmh, st.gear, st.rpm, st.fuel
        p.accG[0], p.accG[2] = st.g_lat, st.g_lon
        for i in range(4):
            p.tyreCoreTemperature[i], p.brakeTemp[i], p.tyreWear[i] = 85, 300, 98
        p.numberOfTyresOut, p.roadTemp = st.tyres_out, 32
        g.status, g.session, g.surfaceGrip = ac.AC_LIVE, 0, 0.98
        g.completedLaps, g.currentSectorIndex = st.completed_laps, st.sector_index
        g.iCurrentTime = parse_lap_time_ms(st.current_time)
        g.iLastTime = parse_lap_time_ms(st.last_time)
        g.iBestTime = parse_lap_time_ms(st.best_time)
        g.normalizedCarPosition = ((st.distance_traveled - OFFSET)
                                   / cls.sim.TRACK_LENGTH) % 1.0
        g.isInPit, g.isInPitLane = st.in_pit, st.in_pit_lane
        g.carCoordinates[0], g.carCoordinates[2] = st.car_x, st.car_z
        prov = cls.provider = getattr(cls, "provider", None) or ac.AssettoCorsaTelemetryProvider()
        prov._static_names = ("GT3", "Spa", "Piloto")
        out = TelemetryState(is_connected=True)
        prov._fill_static(out, e)
        prov._fill_physics(out, p, e)
        prov._fill_graphics(out, g)
        return out

    @classmethod
    def dirige(cls):
        """Sai do box, corta a pista na volta 2, e fecha duas voltas limpas."""
        sim, win = cls.sim, cls.win
        jogo = link.Reader()
        cls.addClassCleanup(jogo.close)
        cls.telinha = []            # (volta, texto, tem delta) a cada mudança
        sess = sim.Session("Practice", sim.DriverStyle(), sample_hz=20)
        # A volta 4 é a melhor de todas, mas perde na Ferradura (curva 5): o
        # engenheiro precisa apontar a curva mesmo no recorde.
        roteiro = [
            (sim.DriverStyle(), sim.LapPlan(out_lap=True)),
            (sim.DriverStyle(vmin_deficit_kmh={2: 6.0}), sim.LapPlan(cut_corner=6)),
            (sim.DriverStyle(vmin_deficit_kmh={2: 9.0, 7: 9.0, 4: 9.0}), sim.LapPlan()),
            (sim.DriverStyle(brake_early_m={5: 45.0}), sim.LapPlan()),
        ]
        with contextlib.redirect_stdout(io.StringIO()) as saida:
            for estilo, plano in roteiro:
                sess.driver = estilo
                for i, st in enumerate(sess.lap_frames(plano)):
                    cls.relogio[0] += 1 / 20
                    cls.onde = (sess.lap_number, st.distance_traveled)
                    if i % 20 == 0:
                        jogo.beat()
                    # A 20 Hz cada quadro vale três: o engenheiro segue a 4 Hz
                    win._engineer_frame_skip = getattr(win, "_engineer_frame_skip", 0) + 2
                    win.on_telemetry_update(cls.pelo_jogo(st))
                    f = jogo.read()
                    if f is not None:
                        visto = (sess.lap_number, f.reference, f.delta is not None)
                        if not cls.telinha or cls.telinha[-1][1:] != visto[1:]:
                            cls.telinha.append(visto)
        cls.log = saida.getvalue()

    def ditos(self, volta=None):
        return [t for v, _, t in self.voz.ditos if volta in (None, v)]

    def test_1_a_telinha_mostra_a_referencia(self):
        textos = [(v, re.sub(r"\d:\d\d\.\d{3}", "T", t), d) for v, t, d in self.telinha]
        self.assertEqual(textos, [
            (1, "próxima volta conta", False),
            (2, "feche esta volta", False),
            (3, "T com corte", True),
            (4, "Ref T", True),
            (5, "Ref T", True),
        ], self.log[-1500:])

    def test_2_o_historico_diz_por_que_a_volta_nao_vale(self):
        tabela = self.win.lap_history_table
        dicas = [tabela.item(i, 0).toolTip() for i in range(4)]
        self.assertIn("passou pelo box", dicas[0])
        self.assertIn("saiu da pista", dicas[1])
        self.assertEqual(dicas[2:], ["", ""])

    def test_3_o_padrao_e_curva_a_curva(self):
        self.assertEqual(self.modo_inicial, self.win.engineer_panel.MODE_LIVE)

    def test_4_tudo_que_ele_fala_tem_lugar(self):
        """A queixa: só falava de punta-taco e de soltar o freio, sem dizer onde."""
        self.assertGreaterEqual(len(self.ditos()), 4, self.voz.ditos)
        for texto in self.ditos():
            self.assertRegex(texto, r"Curva \d|curva por curva|limites da pista")
            self.assertNotRegex(texto.lower(), "punta|suavidade|boa volta|delta")

    def test_5_o_resumo_de_cada_volta(self):
        resumos = {v: t for v, m, t in self.voz.ditos if re.match(r"(Primeira.*)?\d \w+", t)
                   or t.startswith("Primeira")}
        self.assertNotIn(2, resumos, "volta de saída do box não rende resumo")
        self.assertIn("não vale: saiu da pista", resumos[3])
        # As curvas 5 e 6 são emendadas, e o corte começa na divisa delas
        self.assertRegex(resumos[3], "Curva [56]")
        # O recorde é medido contra o que valia ANTES dele, não consigo mesmo
        self.assertRegex(resumos[5], r"melhorou [\d,]+ \w+\. Ainda tem \d décimos? "
                                     r"na Curva 5, freou \d+ metros antes")

    def test_6_o_veredito_sai_depois_da_curva_com_a_causa(self):
        na_volta = [(m, t) for v, m, t in self.voz.ditos if v == 3 and "Curva 7" in t]
        self.assertTrue(na_volta, self.voz.ditos)
        metro, texto = na_volta[-1]
        self.assertRegex(texto, r"^Perdeu \d décimos na Curva 7, "
                                r"passou \d+ por hora mais devagar no ápice$")
        # Ela emenda na 8: a brecha só vem depois das duas
        fim = self.sim.CORNERS[6].end * self.sim.TRACK_LENGTH
        self.assertTrue(0 < metro - fim < 600, metro)

    def test_7_mapa_de_volta_suja_e_so_ate_a_primeira_limpa(self):
        """Sem mapa nenhum, a volta com corte dá nome às curvas; a limpa refaz."""
        w = self.win
        os.remove(os.path.join(ca.corner_maps_dir(), "spa.json"))
        with contextlib.redirect_stdout(io.StringIO()):
            with mock.patch.object(w, "_corner_reference_traces", return_value=[]):
                w._refresh_corner_map()
            self.assertTrue(w._corners)
            self.assertEqual(w._corner_map.laps_used, 0)
            self.assertTrue(w._corner_map.is_provisional)
            w._refresh_corner_map()
        self.assertGreater(w._corner_map.laps_used, 0)


    def test_8_primeira_volta_nao_e_comparada_consigo_mesma(self):
        """
        Pista nova: o mapa de curvas nasce da própria volta que fechou, e o
        histórico que o coach lê em seguida é só ela. "Nenhuma curva perdida"
        seria mentira; o que há a dizer é que a conta começou.
        """
        w = self.win
        w.coach.reset()
        w._coach_seed_signature = None
        w._lap_reference = w.session_manager._empty_ghost()
        w.engineer._last_speak_at = -999.0
        self.voz.ditos.clear()
        with contextlib.redirect_stdout(io.StringIO()), \
                mock.patch.object(w.coach, "room_s", return_value=99.0):
            w._engineer_on_lap_completed(w._last_state)
        self.assertIn("Primeira volta na conta", self.ditos()[0])


if __name__ == "__main__":
    unittest.main(verbosity=2)
