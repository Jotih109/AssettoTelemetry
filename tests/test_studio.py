"""
tests/test_studio.py — Regressões do Estúdio de Telemetria e das telas pós-sessão
==================================================================================
Cada verificação aqui corresponde a um defeito que já esteve na tela:

  * todas as telas mostravam uma marcha a mais (o jogo numera a 1ª como 2)
  * 0.25x, 0.5x e 1.0x do replay andavam na mesma velocidade
  * arrastar a barra do replay redesenhava tudo duas vezes por passo
  * abrir uma pista com uma volta só mantinha a referência da pista anterior
  * clicar numa curva sem freio pulava para o metro zero
  * a roda do mouse levava o zoom a zero
  * "1:01.000" contava como mais rápido que "59.999"

Precisa de PyQt5 e pyqtgraph; não precisa do jogo aberto.

    python tests/test_studio.py
"""

import importlib.util
import math
import os
import shutil
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np
from PyQt5.QtCore import QPoint, QPointF, Qt
from PyQt5.QtGui import QCloseEvent, QWheelEvent
from PyQt5.QtWidgets import QApplication

from core import corner_analysis as ca
from core.lap_library import LapLibrary, RetentionPolicy
from core.models import format_gear, raw_gear_to_display
from ui import telemetry_studio as ts
from ui import theme as T
from ui.components import get_sector_color
from ui.telemetry_studio import (GEAR_COLORS, CornerTableWidget, PlaybackController,
                                 TelemetryStudioWindow, TrackMapProWidget)
import core.config as _config

# As preferências de quem roda o teste não entram aqui: elas podem apontar uma
# pasta compartilhada de verdade, e as voltas de lá apareceriam nas listas.
_config._shared = _config.AppConfig(
    os.path.join(tempfile.gettempdir(), "apexview-sem-config", "config.json"))

app = QApplication.instance() or QApplication([])


def volta(n=360, velocidade=160.0, **canais):
    """Volta de 90 s num traçado fechado, com três freadas."""
    tel = {
        "times": [i * 90.0 / (n - 1) for i in range(n)],
        "distance": [i * 4000.0 / (n - 1) for i in range(n)],
        "speed": [velocidade + 40.0 * math.sin(i / 15.0) for i in range(n)],
        "gas": [0.0 if i % 120 < 20 else 1.0 for i in range(n)],
        "brake": [0.8 if i % 120 < 20 else 0.0 for i in range(n)],
        "steer": [20.0 * math.sin(i / 10.0) for i in range(n)],
        "gear": [2 + i % 6 for i in range(n)],
        "rpm": [6000 + i % 30 * 80 for i in range(n)],
        "sector": [min(2, i * 3 // n) for i in range(n)],
        "car_x": [300.0 * math.cos(2 * math.pi * i / n) for i in range(n)],
        "car_z": [200.0 * math.sin(2 * math.pi * i / n) for i in range(n)],
        "g_lat": [1.5 * math.sin(i / 10.0) for i in range(n)],
        "g_lon": [-1.2 if i % 120 < 20 else 0.4 for i in range(n)],
    }
    tel.update(canais)
    return tel


class TestMarcha(unittest.TestCase):
    def test_conversao(self):
        for bruta, numero, texto in ((0, -1, "R"), (1, 0, "N"), (2, 1, "1ª"),
                                     (3, 2, "2ª"), (8, 7, "7ª"), (4.0, 3, "3ª"),
                                     (-3, -1, "R")):
            self.assertEqual(raw_gear_to_display(bruta), numero, bruta)
            self.assertEqual(format_gear(bruta), texto, bruta)
        self.assertEqual(format_gear(5, ordinal=False), "4")

    def test_sem_marcha(self):
        for nada in (None, "x", float("nan"), float("inf")):
            self.assertIsNone(raw_gear_to_display(nada))
            self.assertEqual(format_gear(nada), "–")


class TestCorDeSetor(unittest.TestCase):
    def test_compara_tempo_e_nao_texto(self):
        # Como texto, "1:01.000" < "59.999"
        self.assertEqual(get_sector_color("1:01.000", "59.999", None), T.BAD)
        self.assertEqual(get_sector_color("59.999", "1:01.000", None), T.OK)
        self.assertEqual(get_sector_color("59.999", "1:01.000", "1:00.000"), T.PURPLE)
        self.assertEqual(get_sector_color("30.000", "30.000", None), T.OK)

    def test_sem_tempo_fica_apagado(self):
        for vazio in ("", None, "--:--", "--:--.---"):
            self.assertEqual(get_sector_color(vazio, "30.000", "29.000"), T.TXT_DIM)

    def test_sem_referencia_nao_e_ruim(self):
        self.assertEqual(get_sector_color("30.000", "--:--.---", None), T.TXT_DIM)


class TestReplay(unittest.TestCase):
    def setUp(self):
        self.pb = PlaybackController()
        self.pulos = []
        self.pb.sig_seek.connect(self.pulos.append)

    def _andar(self, fator, segundos=8.0, passo=0.025):
        self.pb.combo_speed.setCurrentIndex(self.pb.combo_speed.findData(fator))
        self.pb.update_display(0)
        for _ in range(round(segundos / passo)):
            self.pb.advance(passo)
        return self.pb.current_index

    def test_cada_velocidade_anda_o_que_promete(self):
        self.pb.set_total_points(6000)          # sem tempos: pontos a 60 Hz
        for fator in (0.25, 0.5, 1.0, 2.0):
            self.assertAlmostEqual(self._andar(fator), 8.0 * 60 * fator, delta=1,
                                   msg=f"{fator}x")

    def test_1x_e_o_tempo_real_da_volta(self):
        """Volta importada com 10 amostras por segundo: 8 s são 80 pontos."""
        self.pb.set_total_points(900, [i / 10.0 for i in range(900)])
        self.assertAlmostEqual(self._andar(1.0), 80, delta=1)
        self.assertAlmostEqual(self._andar(0.25), 20, delta=1)

    def test_tempos_fora_de_ordem_caem_nos_60_hz(self):
        self.pb.set_total_points(3, [0.0, 5.0, 1.0])
        self.assertEqual(self.pb._times, [])
        self.pb.set_total_points(3, [0.0, 1.0])       # canal mais curto
        self.assertEqual(self.pb._times, [])

    def test_recomeca_no_fim(self):
        self.pb.set_total_points(60)
        self.pb.update_display(58)
        self.pb.advance(0.05)
        self.assertEqual(self.pb.current_index, 0)
        self.pb.advance(0.05)
        self.assertEqual(self.pb.current_index, 3)

    def test_pular_no_meio_do_replay(self):
        self.pb.set_total_points(6000)
        self._andar(1.0, 1.0)
        self.pb.update_display(3000)            # clique no mapa ou no gráfico
        self.pb.advance(1.0)
        self.assertEqual(self.pb.current_index, 3060)

    def test_mexer_na_barra_emite_um_pulo_so(self):
        self.pb.set_total_points(1000)
        self.pb.slider.setSliderDown(True)
        self.pb.slider.setSliderPosition(400)   # arrastar: sliderMoved + valueChanged
        self.assertEqual(self.pulos, [400])
        self.pb.slider.setSliderDown(False)
        self.pb.toggle_play()
        try:
            self.pb.slider.setSliderPosition(700)
            self.assertEqual(self.pulos, [400, 700], "tocando, a barra precisa responder")
        finally:
            self.pb.pause()

    def test_ajuste_do_programa_nao_emite(self):
        self.pb.set_total_points(1000)
        self.pb.update_display(500)
        self.assertEqual(self.pulos, [])


class TestMapa(unittest.TestCase):
    def setUp(self):
        self.mapa = TrackMapProWidget()
        self.mapa.resize(600, 500)
        self.mapa.set_lap_data(volta())

    def _roda(self, sentido, vezes):
        for _ in range(vezes):
            self.mapa.wheelEvent(QWheelEvent(
                QPointF(300, 250), QPointF(300, 250), QPoint(), QPoint(0, 120 * sentido),
                Qt.NoButton, Qt.NoModifier, Qt.NoScrollPhase, False))

    def test_zoom_tem_limite_nos_dois_sentidos(self):
        cabe = self.mapa.scale
        self._roda(-1, 300)
        self.assertAlmostEqual(self.mapa.scale, cabe * ts.MIN_ZOOM)
        self._roda(+1, 600)
        self.assertAlmostEqual(self.mapa.scale, cabe * ts.MAX_ZOOM)
        x, z = self.mapa.screen_to_world(10, 10)
        self.assertTrue(math.isfinite(x) and math.isfinite(z))

    def test_redimensionar_reenquadra_ate_alguem_mexer(self):
        antes = self.mapa.scale
        self.mapa.resize(1200, 1000)
        self.mapa.grab()
        self.assertGreater(self.mapa.scale, antes * 1.5)
        self._roda(+1, 3)
        escolhido = self.mapa.scale
        self.mapa.resize(700, 600)
        self.mapa.grab()
        self.assertEqual(self.mapa.scale, escolhido)

    def test_portais_com_menos_de_dois_setores(self):
        for quantos in (0, 1, 2, 3):
            setores = [ts.sa.SectorInfo.__new__(ts.sa.SectorInfo) for _ in range(quantos)]
            for i, s in enumerate(setores):
                s.end_m = 1000.0 * (i + 1)
            analise = ts.sa.LapSectorAnalysis.__new__(ts.sa.LapSectorAnalysis)
            analise.sectors, analise.micro_sectors = setores, []
            self.mapa.set_sector_analysis(analise)
            self.assertFalse(self.mapa.grab().isNull(), f"{quantos} setores")

    def test_cor_da_marcha_e_a_da_marcha_certa(self):
        self.mapa.set_lap_data(volta(gear=[2] * 360))       # 2 = 1ª
        self.mapa.set_color_mode("gear")
        cores = {cor.name() for _, cor, _ in self.mapa._cached_segments}
        self.assertEqual(cores, {GEAR_COLORS[1]})

    def test_replay_so_cola_a_camada_pronta(self):
        self.mapa.grab()
        pintadas = []
        original = self.mapa._paint_static
        self.mapa._paint_static = lambda p: (pintadas.append(1), original(p))[1]
        for i in range(0, 300, 10):
            self.mapa.set_selected_index(i)
            self.mapa.grab()
        self.assertEqual(len(pintadas), 0, "o traçado foi redesenhado no replay")
        for mudanca in (lambda: self._roda(+1, 1),
                        lambda: self.mapa.set_color_mode("speed"),
                        lambda: self.mapa.set_show_markers(False),
                        lambda: self.mapa.set_reference_lap_data(volta()),
                        lambda: self.mapa.resize(640, 480)):
            pintadas.clear()
            mudanca()
            self.mapa.grab()
            self.mapa.grab()
            self.assertEqual(len(pintadas), 1)


class TestTabelaDeCurvas(unittest.TestCase):
    def test_curva_sem_freio_leva_ao_inicio_dela(self):
        curva = ca.Corner(name="C1", index=1, start=0.25, end=0.35)
        metrica = ca.CornerMetrics(corner=curva)
        self.assertIsNone(metrica.braking_point_m)
        for argumentos in ({"track_length": 4000.0}, {"distances": [0.0, 4000.0]}):
            tabela = CornerTableWidget()
            tabela.populate([metrica], **argumentos)
            destinos = []
            tabela.sig_corner_clicked.connect(destinos.append)
            tabela._on_item_clicked(tabela.item(0, 0))
            self.assertEqual(destinos, [1000.0], argumentos)


class TestEstudio(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.mkdtemp(prefix="ac_studio_test_")
        cls.lib = LapLibrary(data_dir=cls.dir, retention=RetentionPolicy(enabled=False))
        comum = dict(sector_times_ms=[30000, 30000, 30000], full_lap=True, session_id="s1")
        cls.a1 = cls.lib.save_lap("Pista A", "Carro", telemetry=volta(),
                                  lap_time_str="1:30.000", lap_number=1, **comum)
        cls.a2 = cls.lib.save_lap("Pista A", "Carro", telemetry=volta(velocidade=150.0),
                                  lap_time_str="1:31.000", lap_number=2, **comum)
        cls.b1 = cls.lib.save_lap("Pista B", "Carro", telemetry=volta(200),
                                  lap_time_str="1:40.000", lap_number=1, **comum)
        # O mapa de curvas detectado é gravado em track_maps/: nunca no repositório
        cls._mapas = ca.corner_maps_dir
        ca.corner_maps_dir = lambda: cls.dir
        cls.win = TelemetryStudioWindow(cls.lib)

    @classmethod
    def tearDownClass(cls):
        ca.corner_maps_dir = cls._mapas
        cls.win.close()
        shutil.rmtree(cls.dir, ignore_errors=True)

    def test_hud_mostra_a_marcha_do_piloto(self):
        self.win.load_lap("Pista A", "Carro", self.a1)
        self.win._on_point_seek(0)
        self.assertEqual(self.win.hud.lbl_gear.text(), "1ª")
        self.win._on_point_seek(2)
        self.assertEqual(self.win.hud.lbl_gear.text(), "3ª")

    def test_grafico_de_marcha_na_escala_do_piloto(self):
        self.win.load_lap("Pista A", "Carro", self.a1)
        ys = np.concatenate([c.yData for c in self.win.plots["gear"].listDataItems()])
        self.assertEqual((ys.min(), ys.max()), (1.0, 6.0))

    def test_pista_com_uma_volta_so_limpa_a_referencia(self):
        self.win.load_lap("Pista A", "Carro", self.a2)
        self.assertEqual(self.win.ref_rec.lap_id, self.a1.lap_id)
        self.assertIn("delta", self.win.current_tel)

        self.win.load_lap("Pista B", "Carro", self.b1)
        self.assertIsNone(self.win.ref_rec)
        self.assertEqual(self.win.ref_tel, {})
        self.assertEqual(self.win.corner_comparisons, [])
        self.assertNotIn("delta", self.win.current_tel)
        self.assertEqual(len(self.win.track_map.ref_cx), 0)
        self.assertEqual(self.win.hud.gg_widget.ref_lat_g, [])
        self.assertIn("solo", self.win.hud.lbl_delta.text())

    def test_volta_demo_nao_e_referencia_de_outra_pista(self):
        self.win.load_demo_session()
        try:
            self.assertIn("DEMO", self.win.lbl_session_title.text())
            self.assertEqual(self.win.ref_rec.lap_id, "demo_01")
            self.win.load_lap("Pista B", "Carro", self.b1)
            opcoes = [self.win.combo_ref.itemData(i)
                      for i in range(self.win.combo_ref.count())]
            self.assertEqual(opcoes, [None])
        finally:
            self.win._demo_records = []

    def test_volta_demo_nao_se_exporta(self):
        """Ela não está em disco: os três exportadores falhavam, o MoTeC calado."""
        win = self.win
        rec = win.current_rec
        self.assertEqual(len(win._export_buttons), 3)
        self.assertTrue(all(b.isEnabled() for b in win._export_buttons))
        pedidos = []
        dialogo = ts.QFileDialog.getSaveFileName
        ts.QFileDialog.getSaveFileName = staticmethod(
            lambda *a, **kw: pedidos.append(a) or ("", ""))
        try:
            win.load_demo_session()
            self.assertFalse(any(b.isEnabled() for b in win._export_buttons))
            for exportar in (win._on_export_apex, win._on_export_motec,
                             win._on_export_report):
                win.lbl_status.setText("")
                exportar()
                self.assertEqual(win.lbl_status.text(), win.DEMO_EXPORT_MSG)
            self.assertEqual(pedidos, [], "pediu um arquivo para nada")

            # De volta a uma volta de verdade, volta a valer
            win.load_lap(rec.track, rec.car, rec)
            self.assertTrue(all(b.isEnabled() for b in win._export_buttons))
            win._on_export_motec()
            self.assertEqual(len(pedidos), 1)
        finally:
            ts.QFileDialog.getSaveFileName = dialogo
            win._demo_records = []

    def test_abrir_uma_volta_desenha_uma_vez(self):
        contagem = {}

        def conta(obj, nome):
            original = getattr(obj, nome)
            setattr(obj, nome, lambda *a, **k: (
                contagem.__setitem__(nome, contagem.get(nome, 0) + 1), original(*a, **k))[1])
            self.addCleanup(lambda: delattr(obj, nome))

        conta(self.win, "redraw_charts")
        conta(self.win, "_on_point_seek")
        conta(self.win.corner_table, "populate")
        conta(self.win.trail_braking_widget, "set_data")
        self.win.load_lap("Pista A", "Carro", self.a2)
        self.assertEqual(set(contagem.values()), {1}, contagem)
        contagem.clear()
        self.win.combo_ref.setCurrentIndex(0)
        self.assertEqual(set(contagem.values()), {1}, contagem)

    def test_o_delta_da_tela_nao_vaza_para_o_catalogo(self):
        original = self.lib.load_telemetry("Pista A", "Carro", self.a2)
        self.assertNotIn("delta", original)
        self.win.load_lap("Pista A", "Carro", self.a2)
        self.assertNotIn("delta", self.lib.load_telemetry("Pista A", "Carro", self.a2))

    def test_canais_de_tamanhos_diferentes(self):
        torta = volta(speed=[100.0] * 50, gas=[1.0] * 900, gear=[], steer=[1.0],
                      brake=[0.5] * 360, g_lon=[0.1] * 3)
        rec = self.lib.save_lap("Pista C", "Carro", telemetry=torta, session_id="s1",
                                lap_time_str="1:30.000", lap_number=1, full_lap=True,
                                sector_times_ms=[0, 0, 0])
        self.win.load_lap("Pista C", "Carro", rec)
        for i in (0, 100, 359):
            self.win._on_point_seek(i)
        self.assertEqual(self.win.hud.lbl_gear.text(), "–")

    def test_delta_em_duas_cores(self):
        """Número fixo de itens, e as duas cores se encontram no zero."""
        x = np.arange(1000.0)
        for y in (np.sin(x / 7.0), np.ones(1000), -np.ones(1000), np.zeros(1000)):
            plot = self.win.plots["delta"]
            plot.clear()
            self.win._plot_bicolor_delta(plot, x, y)
            itens = plot.listDataItems()
            self.assertEqual(len(itens), 4)
            perde, ganha = itens[1], itens[3]
            self.assertGreaterEqual(np.nanmin(np.append(perde.yData, 0.0)), 0.0)
            self.assertLessEqual(np.nanmax(np.append(ganha.yData, 0.0)), 0.0)
            # Todo ponto da volta aparece em pelo menos uma das duas
            self.assertFalse(np.any(np.isnan(perde.yData) & np.isnan(ganha.yData)))

    def test_curva_sem_freio_apaga_a_nota_anterior(self):
        w = self.win.trail_braking_widget
        curva = ca.Corner(name="C1", index=1, start=0.1, end=0.2)
        w.lbl_score_badge.setText("Linearidade: 91.0%")
        w.set_data([ca.CornerMetrics(corner=curva)], volta(brake=[0.0] * 360), {},
                   ca.CornerMap(track="X", track_length=4000.0, corners=[curva]))
        self.assertEqual(w.lbl_score_badge.text(), "Linearidade: --")

    def test_fechar_a_janela_para_o_replay(self):
        self.win.load_lap("Pista A", "Carro", self.a1)
        self.win.playback.toggle_play()
        self.assertTrue(self.win.playback._timer.isActive())
        self.win.closeEvent(QCloseEvent())
        self.assertFalse(self.win.playback._timer.isActive())
        self.assertFalse(self.win.playback.is_playing)

    def test_telemetria_que_nao_abre_mantem_a_tela(self):
        self.win.load_lap("Pista A", "Carro", self.a1)
        quebrada = type(self.a1)(lap_id="sumiu", track="Pista A", car="Carro",
                                 file="laps/nao_existe.json.gz")
        self.win.load_lap("Pista A", "Carro", quebrada)
        self.assertIn("Falha", self.win.lbl_status.text())
        self.assertEqual(self.win.current_rec.lap_id, self.a1.lap_id)

    def test_mapa_pyw_reaproveita_e_fecha_o_estudio(self):
        spec = importlib.util.spec_from_file_location(
            "mapa_module", os.path.join(ROOT, "mapa.pyw"))
        mapa = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mapa)
        janela = mapa.LapAnalysisWindow(self.lib)
        janela.on_open_studio()
        primeira = janela._studio_win
        primeira.playback.toggle_play()
        janela.on_open_studio()
        self.assertIs(janela._studio_win, primeira)
        self.assertTrue(primeira.isVisible())
        janela.close()
        self.assertFalse(primeira.isVisible())
        self.assertFalse(primeira.playback._timer.isActive())

        # A leitura embaixo dos gráficos também usa a marcha do piloto
        janela.selected = [("Pista A", "Carro", self.a1)]
        janela.redraw()
        janela._update_readout(0.0)
        self.assertIn("1ª", janela.lbl_readout.text())
        self.assertNotIn("2ª", janela.lbl_readout.text())


if __name__ == "__main__":
    unittest.main()
