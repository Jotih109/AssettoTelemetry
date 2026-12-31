"""
tests/test_ui_performance.py — O que NÃO pode rodar a cada quadro
==================================================================
A telemetria chega 60 vezes por segundo, na thread que também desenha a tela.
Medir milissegundos num teste falharia conforme a máquina; aqui se CONTA o
trabalho, que é o que os defeitos antigos faziam demais:

  * ~3.000 folhas de estilo aplicadas por segundo com nada mudando na tela
  * a Volta Ideal Teórica relida do disco duas vezes por segundo
  * as linhas de S1/S2 procuradas de novo na referência inteira a cada quadro
  * pista, ghost e volta atual redesenhados do zero a cada pintura do mapa
  * o `mapa.pyw` inteiro executado a cada clique em RELATÓRIO

E confere que os atalhos não mudaram o resultado: o delta vetorizado e o mapa
desenhado aos pedaços são comparados com a conta e o desenho completos.

    python tests/test_ui_performance.py
"""

import bisect
import math
import os
import random
import shutil
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np
from PyQt5.QtGui import QColor, QImage, QPainter
from PyQt5.QtWidgets import QApplication, QLabel, QWidget

import core.config as config
import core.lap_library as lap_library
import core.session_manager as session_manager
import ui.main_window as mw
from core import corner_analysis as ca
from core.corner_bests import CornerBest, CornerBestStore, map_signature
from core.engine import TelemetryEngine
from core.lap_library import LapLibrary, RetentionPolicy
from core.models import TelemetryState
from providers.mock import MockTelemetryProvider
from ui import theme as T
from ui.components import (CustomPlot, GForceCard, ReferenceTimesLabel,
                           SteeringWheelWidget, TrackMapWidget, thin_curve)

app = QApplication.instance() or QApplication([])
TelemetryEngine.start = lambda self: None

PISTA, CARRO, COMPRIMENTO = "Pista", "Carro", 4000.0


class contar:
    """
    Conta as chamadas a `cls.metodo` sem mudar o que ele faz.

    À mão porque o `autospec` do mock não entende os métodos do Qt, que são
    descritores em C e não funções.
    """

    def __init__(self, cls, metodo):
        self.call_count = 0
        original = getattr(cls, metodo)

        def espiao(*args, **kwargs):
            self.call_count += 1
            return original(*args, **kwargs)

        self._patch = mock.patch.object(cls, metodo, espiao)

    def __enter__(self):
        self._patch.start()
        return self

    def __exit__(self, *_):
        self._patch.stop()


def volta(total_s=90.0, n=400, **canais):
    tel = {
        "times": [i * total_s / (n - 1) for i in range(n)],
        "distance": [i * COMPRIMENTO / (n - 1) for i in range(n)],
        "speed": [160.0 + 40.0 * math.sin(i / 15.0) for i in range(n)],
        "gas": [0.0 if i % 100 < 20 else 1.0 for i in range(n)],
        "brake": [0.8 if i % 100 < 20 else 0.0 for i in range(n)],
        "steer": [20.0 * math.sin(i / 10.0) for i in range(n)],
        "gear": [4] * n,
        "sector": [min(2, i * 3 // n) for i in range(n)],
        "car_x": [300.0 * math.cos(2 * math.pi * i / n) for i in range(n)],
        "car_z": [200.0 * math.sin(2 * math.pi * i / n) for i in range(n)],
        "g_lat": [1.5 * math.sin(i / 10.0) for i in range(n)],
    }
    tel.update(canais)
    return tel


class TestEstilo(unittest.TestCase):
    def test_so_aplica_quando_muda(self):
        lbl = QLabel()
        self.assertTrue(T.set_style(lbl, "color: red;"))
        with contar(QWidget, "setStyleSheet") as aplicou:
            self.assertFalse(T.set_style(lbl, "color: red;"))
            self.assertEqual(aplicou.call_count, 0)
            self.assertTrue(T.set_style(lbl, "color: blue;"))
            self.assertEqual(aplicou.call_count, 1)

    def test_nao_se_engana_com_quem_aplica_direto(self):
        lbl = QLabel()
        T.set_style(lbl, "color: red;")
        lbl.setStyleSheet("color: green;")
        self.assertTrue(T.set_style(lbl, "color: red;"))
        self.assertEqual(lbl.styleSheet(), "color: red;")


class TestCabecalhos(unittest.TestCase):
    def test_dois_canais_sem_html(self):
        plot = CustomPlot("Pedais", unit="%")
        plot.set_live_channels((85, 0), ("#00ff00", "#ff0000"))
        partes = list(plot._hdr_parts)
        self.assertEqual([p.text() for p in partes], ["85", " / ", "0", " %"])
        self.assertIn("#00ff00", partes[0].styleSheet())
        self.assertIn("#ff0000", partes[2].styleSheet())

        for valores in ((100, 7), (9, 100), (0, 0)):
            plot.set_live_channels(valores, ("#00ff00", "#ff0000"))
            self.assertEqual(plot._hdr_parts, partes, "os rótulos são reaproveitados")
            self.assertEqual([partes[0].text(), partes[2].text()],
                             [str(v) for v in valores])
            fim = 0
            for lbl in partes:
                self.assertGreaterEqual(
                    lbl.width(), lbl.fontMetrics().horizontalAdvance(lbl.text()))
                self.assertGreaterEqual(lbl.x(), fim, "um não cobre o outro")
                fim = lbl.x() + lbl.width()

    def test_valor_nunca_sai_cortado(self):
        plot = CustomPlot("Velocidade", unit="km/h")
        for texto in ("0", "287", "-1080", "3", "+12.34"):
            plot.set_live_value(texto)
            lbl = plot.hdr_value
            self.assertEqual(lbl.text(), f"{texto} km/h")
            self.assertGreaterEqual(
                lbl.width(), lbl.fontMetrics().horizontalAdvance(lbl.text()))

    def test_ultima_ref_est(self):
        w = ReferenceTimesLabel()
        w.show()
        w.set_times("1:30.100", "1:29.500", "1:29.750")
        self.assertEqual((w.lbl_last.text(), w.lbl_ref.text(), w.lbl_est.text()),
                         ("Última: 1:30.100", "Ref: 1:29.500", "Est: 1:29.750"))
        self.assertIn("#eedd82", w.lbl_ref.styleSheet())
        for lbl in (w.lbl_last, w.lbl_ref, w.lbl_est):
            self.assertGreaterEqual(
                lbl.width(), lbl.fontMetrics().horizontalAdvance(lbl.text()))

        w.set_times("1:30.100", "", "")
        self.assertEqual((w.lbl_ref.text(), w.lbl_est.text()),
                         ("Ref: --:--.---", "Est: --:--.---"))
        self.assertIn("#888888", w.lbl_ref.styleSheet())
        w.close()

    def test_em_barra_estreita_ninguem_se_sobrepoe(self):
        w = ReferenceTimesLabel()
        w.show()
        w.resize(w.sizeHint())
        self.assertTrue(w.lbl_last.isVisible())
        for largura in (w.sizeHint().width(), w.sizeHint().width() - 1,
                        w.minimumSizeHint().width()):
            w.resize(largura, 24)
            visiveis = [lbl for lbl, _ in w._labels if lbl.isVisible()]
            self.assertIn(w.lbl_ref, visiveis)
            self.assertIn(w.lbl_est, visiveis)
            fim = 0
            for lbl in visiveis:
                self.assertGreaterEqual(lbl.x(), fim)
                fim = lbl.x() + lbl.width()
            self.assertLessEqual(fim, largura)
        self.assertFalse(w.lbl_last.isVisible())
        w.close()


class TestReducaoDePontos(unittest.TestCase):
    def test_guarda_picos_ordem_e_extremos(self):
        rnd = random.Random(3)
        n = 7201
        x = np.arange(n) / 60.0
        y = np.array([math.sin(i / 200.0) + rnd.uniform(-0.01, 0.01) for i in range(n)])
        y[1234], y[5678] = 9.0, -9.0          # picos de uma amostra
        rx, ry = thin_curve(x, y, 900)
        self.assertLess(len(rx), n / 3)
        self.assertEqual((ry.max(), ry.min()), (9.0, -9.0))
        self.assertTrue((np.diff(rx) >= 0).all(), "o tempo nunca volta")
        self.assertEqual((rx[0], rx[-1]), (x[0], x[-1]))
        # Só pontos que existem: nada de valor inventado entre dois
        self.assertTrue(np.array_equal(y[np.round(rx * 60).astype(int)], ry))

    def test_rampa_nao_fica_serrilhada(self):
        x = np.arange(3000) / 60.0
        _, ry = thin_curve(x, x * 2.0, 600)
        self.assertTrue((np.diff(ry) >= 0).all())

    def test_curva_que_ja_cabe_fica_como_esta(self):
        x = np.arange(1500) / 60.0
        rx, ry = thin_curve(x, x, 900)
        self.assertIs(rx, x)
        self.assertEqual([len(a) for a in thin_curve(x[:0], x[:0], 900)], [0, 0])


class TestDesenhos(unittest.TestCase):
    def test_grade_do_gg_e_feita_uma_vez_por_tamanho(self):
        card = GForceCard()
        card.resize(220, 300)
        with contar(type(card.canvas), "_paint_grid") as grade:
            for i in range(200):
                card.update_g(math.sin(i / 9), math.cos(i / 9))
                if i % 20 == 0:
                    card.grab()
            self.assertEqual(grade.call_count, 1)
            card.resize(320, 420)
            card.grab()
            self.assertEqual(grade.call_count, 2)

    def test_rastro_do_gg_aparece(self):
        card = GForceCard()
        card.resize(220, 300)
        antes = card.canvas.grab().toImage()
        for i in range(card.TRAIL_LEN):
            card.update_g(1.5, 1.0 - i / card.TRAIL_LEN)
        self.assertNotEqual(card.canvas.grab().toImage(), antes)

    def test_volante_ignora_tremor(self):
        w = SteeringWheelWidget()
        with contar(QWidget, "update") as repintou:
            w.set_angle(10.0)
            w.set_angle(10.1)
            w.set_angle(9.9)
            self.assertEqual(repintou.call_count, 1)
            # Uma deriva lenta não se perde: a conta é contra o último desenho
            for i in range(20):
                w.set_angle(10.0 + i * 0.1)
        self.assertAlmostEqual(w._angle, 11.9, delta=w.MIN_STEP_DEG)


class TestMapa(unittest.TestCase):
    def setUp(self):
        self.tel = volta()
        self.m = TrackMapWidget()
        self.m.resize(260, 220)

    def _ao_vivo(self, n, widget=None):
        t = self.tel
        (widget or self.m).set_live_data(t["car_x"][:n], t["car_z"][:n],
                                         t["gas"][:n], t["brake"][:n])

    def _imagem(self, widget):
        img = QImage(widget.size(), QImage.Format_ARGB32)
        img.fill(QColor("black"))
        p = QPainter(img)
        widget.render(p)
        p.end()
        return img

    def test_pista_e_ghost_so_uma_vez(self):
        t = self.tel
        self.m.set_base_trace(t["car_x"], t["car_z"])
        self.m.set_data(t["car_x"], t["car_z"], t["gas"], t["brake"])
        self.m.grab()
        camada = self.m._static_layer
        self.assertIsNotNone(camada)
        for n in range(10, 400, 30):
            self._ao_vivo(n)
            self.m.set_marker(t["car_x"][n - 1], t["car_z"][n - 1], 1.0, 0.0)
            self.m.grab()
            self.assertIs(self.m._static_layer, camada)

        self.m.resize(300, 300)
        self.m.grab()
        self.assertIsNot(self.m._static_layer, camada, "mudou o tamanho")
        camada = self.m._static_layer
        self.m.set_data([], [], [], [])
        self.m.grab()
        self.assertIsNot(self.m._static_layer, camada, "ghost retirado")

    def test_volta_atual_desenha_so_o_pedaco_novo(self):
        t = self.tel
        self.m.set_base_trace(t["car_x"], t["car_z"])
        inicios = []
        original = TrackMapWidget._draw_pedal_trace

        def espia(widget, painter, xs, zs, gas, brake, start, alpha, width):
            inicios.append((start, len(xs)))
            return original(widget, painter, xs, zs, gas, brake, start, alpha, width)

        with mock.patch.object(TrackMapWidget, "_draw_pedal_trace", espia):
            for n in (100, 105, 110, 110):
                self._ao_vivo(n)
                self.m.grab()
        self.assertEqual(inicios, [(0, 100), (100, 105), (105, 110)])

    def test_aos_pedacos_e_igual_a_de_uma_vez(self):
        t = self.tel
        inteiro = TrackMapWidget()
        inteiro.resize(self.m.size())
        for w in (self.m, inteiro):
            w.set_base_trace(t["car_x"], t["car_z"])
        for n in range(20, 361, 20):
            self._ao_vivo(n)
            self._imagem(self.m)
        self._ao_vivo(360, inteiro)

        a, b = self._imagem(self.m), self._imagem(inteiro)
        diferentes = sum(
            1 for x in range(a.width()) for y in range(a.height())
            if abs(QColor(a.pixel(x, y)).lightness()
                   - QColor(b.pixel(x, y)).lightness()) > 60)
        # Só o antisserrilhado das emendas pode diferir
        self.assertLess(diferentes, 40)

    def test_volta_nova_apaga_a_anterior(self):
        t = self.tel
        self.m.set_base_trace(t["car_x"], t["car_z"])
        vazio = self._imagem(self.m)
        self._ao_vivo(300)
        self.assertNotEqual(self._imagem(self.m), vazio)
        self.m.set_live_data([], [], [], [])
        self.assertEqual(self._imagem(self.m), vazio)

    def test_cursor_para_tras(self):
        t = self.tel
        limpo = TrackMapWidget()
        limpo.resize(self.m.size())
        for w in (self.m, limpo):
            w.set_base_trace(t["car_x"], t["car_z"])
        self._ao_vivo(300)
        self._imagem(self.m)
        self._ao_vivo(120)
        self._ao_vivo(120, limpo)
        self.assertEqual(self._imagem(self.m), self._imagem(limpo))

    def test_primeira_volta_sem_mapa_nao_sai_do_quadro(self):
        """Sem pista gravada, o enquadramento acompanha o carro."""
        t = self.tel
        versoes = set()
        for n in range(5, 401, 5):
            self._ao_vivo(n)
            self.m.set_marker(t["car_x"][n - 1], t["car_z"][n - 1])
            self.m.grab()
            versoes.add(self.m._bounds_version)
            escala, dx, dz = self.m._transform()
            for x, z in ((t["car_x"][n - 1], t["car_z"][n - 1]),
                         (t["car_x"][0], t["car_z"][0])):
                self.assertTrue(0 <= x * escala + dx <= self.m.width())
                self.assertTrue(0 <= -z * escala + dz <= self.m.height())
        # Com folga, o quadro muda poucas vezes; sem ela mudaria nas 80
        self.assertLess(len(versoes), 20)

    def test_widget_minusculo_nao_quebra(self):
        self.m.resize(5, 5)
        self.m.set_base_trace(self.tel["car_x"], self.tel["car_z"])
        self._ao_vivo(50)
        self.m.grab()


class TestMelhoresCurvas(unittest.TestCase):
    """O tempo de cada curva dentro do PB é calculado uma vez."""

    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="ac_perf_")
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.lib = LapLibrary(data_dir=self.dir,
                              retention=RetentionPolicy(enabled=False))
        self._salvar("1:30.000", 90.0)
        self.curvas = [ca.Corner(index=1, name="C1", start=0.1, end=0.2),
                       ca.Corner(index=2, name="C2", start=0.5, end=0.6)]
        self.store = CornerBestStore(self.lib)
        bests = {i: CornerBest(index=i, section_s=8.0) for i in (1, 2)}
        self.store.save(PISTA, CARRO, map_signature(self.curvas, "manual"), bests, [])

    def _salvar(self, tempo, total_s):
        return self.lib.save_lap(PISTA, CARRO, telemetry=volta(total_s),
                                 lap_time_str=tempo, sector_times_ms=[0, 0, 0],
                                 full_lap=True)

    def _resumo(self, curvas=None):
        return self.store.get_summary(PISTA, CARRO, corners=curvas or self.curvas,
                                      track_length=COMPRIMENTO)

    def test_nao_analisa_o_pb_de_novo(self):
        with mock.patch.object(ca, "analyze_lap", side_effect=ca.analyze_lap) as analisou:
            primeiro = self._resumo()
            self.assertGreater(primeiro.ideal_time_s, 0)
            for _ in range(10):
                self.assertEqual(self._resumo(), primeiro)
            self.assertEqual(analisou.call_count, 1)

    def test_pb_novo_refaz(self):
        antes = self._resumo()
        self._salvar("1:28.000", 88.0)
        depois = self._resumo()
        self.assertEqual(depois.pb_time_str, "1:28.000")
        self.assertLess(depois.delta_s, antes.delta_s)

    def test_mapa_novo_refaz(self):
        self._resumo()
        outras = [ca.Corner(index=1, name="C1", start=0.1, end=0.3),
                  self.curvas[1]]
        self.store.save(PISTA, CARRO, map_signature(outras, "manual"),
                        {1: CornerBest(index=1, section_s=8.0)}, [])
        # 20% de uma volta de 90 s são 18 s, mais a reta em que se freia
        reta = ca.SECTION_APPROACH_M / (COMPRIMENTO / 90.0)
        self.assertAlmostEqual(self._resumo(outras).corner_gains[1],
                               18.0 + reta - 8.0, delta=0.1)


class TestDashboard(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.mkdtemp(prefix="ac_perf_ui_")

        def pasta(nome):
            caminho = os.path.join(cls.dir, nome)
            os.makedirs(caminho, exist_ok=True)
            return caminho

        cls.patches = [mock.patch.object(config, "get_base_dir", lambda: cls.dir),
                       mock.patch.object(config, "_shared", None),
                       mock.patch.object(mw, "EXPORT_DIR", pasta("exportacoes")),
                       mock.patch.object(mw, "AUTO_EXPORT_ON_BEST_LAP", False)]
        # `ca` também: o mapa de curvas detectado iria para o track_maps/ real
        cls.patches += [mock.patch.object(m, "get_app_dir", pasta)
                        for m in (session_manager, lap_library, mw, ca)]
        for p in cls.patches:
            p.start()
        cls.win = mw.DashboardMainWindow(
            TelemetryEngine(provider=MockTelemetryProvider(), hz=60))
        cls.win.voice.enabled = False
        cls.win.resize(1400, 850)
        cls.win.show()
        cls.t = 0.0
        for _ in range(60):
            cls.quadro()
        app.processEvents()

    @classmethod
    def tearDownClass(cls):
        cls.win.close()
        for p in cls.patches:
            p.stop()
        shutil.rmtree(cls.dir, ignore_errors=True)

    @classmethod
    def quadro(cls, **campos):
        cls.t += 1 / 60.0
        s = TelemetryState()
        s.is_connected = True
        s.track_name, s.car_name, s.track_length = PISTA, CARRO, COMPRIMENTO
        s.lap_number, s.max_rpm, s.rpm, s.gear = 1, 8000, 6000.0, 4
        s.current_time = f"0:{cls.t:06.3f}"
        s.distance = cls.t * 50.0
        s.track_position = s.distance / COMPRIMENTO
        s.speed_kmh, s.gas, s.surface_grip = 180.0, 1.0, 0.98
        s.fuel, s.fuel_capacity = 40.0, 95.0
        s.car_x, s.car_z = cls.t * 10.0, cls.t * 5.0
        for k, v in campos.items():
            setattr(s, k, v)
        cls.win.on_telemetry_update(s)
        return s

    def _ghost(self, telemetry, tempo="1:30.000"):
        sm = self.win.session_manager
        sm.best_lap_ghost = {
            "metadata": {"lap_time_str": tempo, "sector_times_ms": [30000] * 3},
            "telemetry": telemetry}
        sm.ghosts_revision += 1
        self.win.ghost_selector.set_selection("pb")
        self.win.on_ghost_mode_changed()

    def test_estado_estavel_nao_aplica_estilo(self):
        for _ in range(5):
            self.quadro()
        with contar(QWidget, "setStyleSheet") as estilos:
            for _ in range(60):
                self.quadro()
            self.assertEqual(estilos.call_count, 0)
            # Mudou de faixa: aí sim, e só no que mudou
            self.quadro(tyre_temp=[130.0, 80.0, 80.0, 80.0])
            self.assertGreater(estilos.call_count, 0)
            self.assertLess(estilos.call_count, 12)

    def test_delta_sem_referencia_fica_cinza(self):
        self.win.card_delta.set_value("-0.30s", -0.3)
        self.win.ghost_selector.set_selection("none")
        self.quadro()
        estilo = self.win.card_delta.lbl_val.styleSheet()
        self.assertIn("#888888", estilo)
        self.assertIn("transparent", estilo)

    def test_ideal_nao_e_recalculada_por_quadro(self):
        with contar(mw.DashboardMainWindow, "_refresh_ideal_summary") as ideal:
            for _ in range(120):
                self.quadro()
            self.assertEqual(ideal.call_count, 0)
            self.win.on_ghost_mode_changed()
            self.assertEqual(ideal.call_count, 1, "trocar a referência atualiza")

    def test_ideal_atualiza_ao_trocar_de_carro(self):
        with contar(mw.DashboardMainWindow, "_refresh_ideal_summary") as ideal:
            self.quadro(car_name="Outro Carro")
            self.assertGreaterEqual(ideal.call_count, 1)
            self.quadro()
        self.assertEqual(self.win.session_manager.current_car, CARRO)

    def test_linhas_de_setor_so_quando_a_referencia_muda(self):
        self._ghost(volta(90.0))
        self.quadro()
        linha = self.win.sector1_line_speed
        self.assertAlmostEqual(linha.value(), 30.0, delta=0.5)
        with contar(type(linha), "setValue") as moveu:
            fontes = {id(self.win._sector_lines_source)}
            with mock.patch.object(self.win, "is_live", False):   # cursor parado
                for _ in range(30):
                    self.quadro()
                    fontes.add(id(self.win._sector_lines_source))
            self.assertEqual(moveu.call_count, 0)
            self.assertEqual(len(fontes), 1)

        self._ghost(volta(120.0), "2:00.000")
        self.quadro()
        self.assertAlmostEqual(linha.value(), 40.0, delta=0.5)

    def test_eixo_do_delta_anda_em_degraus(self):
        self.win._fit_delta_axis(0.0)
        with mock.patch.object(self.win.plot_delta, "setYRange") as eixo:
            for maior in (0.0, 0.3, 0.8, 1.0):
                self.win._fit_delta_axis(maior)
            self.assertEqual(eixo.call_count, 0)
            for maior in (1.1, 1.2, 1.4, 1.5):
                self.win._fit_delta_axis(maior)
            self.assertEqual(eixo.call_count, 1)
            self.assertAlmostEqual(self.win._delta_y_max, 1.8)
            self.win._fit_delta_axis(300.0)
            self.assertEqual(self.win._delta_y_max, 10.0)
        self.win._fit_delta_axis(0.0)

    def test_cabecalho_acompanha_as_curvas_e_nao_os_60_hz(self):
        with contar(CustomPlot, "set_live_value") as cabecalho:
            for _ in range(60):
                self.quadro()
        n = self.win.graph_every_n_frames
        self.assertEqual(cabecalho.call_count, 3 * 60 // n)
        self.assertEqual(self.win.plot_pedals._hdr_parts[0].text(), "100")

    def test_reducao_de_pontos_poupa_tc_e_abs(self):
        """Um pulso de TC de uma amostra só não pode sumir do gráfico."""
        tel = volta(n=12000)
        tel["tc_intervention"] = [0.0] * 12000
        tel["tc_intervention"][6050] = 0.5
        self.win._draw_lap_curves(tel)
        self.assertLess(len(self.win.curve_speed.xData), 6000)
        self.assertEqual(int(np.isfinite(self.win.curve_gas_tc.yData).sum()), 1)

    def test_delta_vetorizado_igual_a_conta_ponto_a_ponto(self):
        rnd = random.Random(7)
        n = 500
        atual = {"times": [], "distance": []}
        d = 0.0
        for i in range(n):
            d += rnd.uniform(2.0, 9.0)
            atual["times"].append(i * 0.1 + rnd.uniform(0.0, 0.05))
            atual["distance"].append(d)
        # A referência começa depois e acaba antes: fora dela não há delta
        ref_d = [100.0 + i * 5.0 for i in range(400)]
        ref_t = [i * 0.09 for i in range(400)]

        esperado = []
        for t, d in zip(atual["times"], atual["distance"]):
            if d <= 0 or t <= 0 or d < ref_d[0] or d > ref_d[-1]:
                esperado.append(0.0)
                continue
            i = max(1, bisect.bisect_left(ref_d, d))
            f = (d - ref_d[i - 1]) / (ref_d[i] - ref_d[i - 1])
            esperado.append(round(t - (ref_t[i - 1] + f * (ref_t[i] - ref_t[i - 1])), 3))

        obtido = self.win._calc_lap_delta(
            atual, {"telemetry": {"times": ref_t, "distance": ref_d}})
        self.assertEqual(len(obtido), n)
        for a, b in zip(obtido, esperado):
            self.assertAlmostEqual(a, b, delta=0.0011)

    def test_barra_encolhe_em_janela_estreita(self):
        w = self.win
        self.assertEqual((w.btn_export.text(), w.btn_open_studio.text()), ("PNG", "PÓS"))
        self.assertFalse(w.lbl_graph_legend.isVisible())
        # Mais um botão na barra (OVERLAY): quem cede é o título, não a escolha
        self.assertFalse(w.lap_selector.lbl_title.isVisible())
        self.assertEqual(w.ghost_selector.lbl_title.text(), "REF.")
        w.resize(1920, 1000)
        self.assertTrue(w.lap_selector.lbl_title.isVisible())
        self.assertEqual(w.ghost_selector.lbl_title.text(), "REFERÊNCIA")
        self.assertEqual(w.btn_open_studio.text(), "TELEMETRIA (PÓS)")
        self.assertTrue(w.lbl_graph_legend.isVisible())
        w.resize(1400, 850)

    def test_delta_sem_referencia_e_zero(self):
        tel = volta(n=20)
        for ref in ({}, {"telemetry": {}}, {"telemetry": {"times": [1.0]}}):
            self.assertEqual(list(self.win._calc_lap_delta(tel, ref)), [0.0] * 20)
        self.assertEqual(len(self.win._calc_lap_delta({}, {})), 0)

    def test_volta_antiga_com_canais_faltando(self):
        """Sem `steer` e com `speed` curto: lacuna, não exceção."""
        tel = volta(n=50)
        del tel["steer"], tel["g_lat"]
        tel["speed"] = tel["speed"][:30]
        self.win._draw_lap_curves(tel)
        self.assertEqual(len(self.win.curve_speed.yData), 50)
        self.assertTrue(math.isnan(self.win.curve_speed.yData[40]))
        self.assertTrue(math.isnan(self.win.curve_steer.yData[0]))


class TestDialogoDoRelatorio(unittest.TestCase):
    def test_estudio_nao_executa_o_mapa(self):
        import ui.lap_report_dialog as modulo
        import ui.telemetry_studio as ts
        self.assertIs(ts.LapReportDialog, modulo.LapReportDialog)
        with open(ts.__file__, encoding="utf-8") as f:
            self.assertNotIn("spec_from_file_location", f.read())

    def test_botao_relatorio_abre_o_dialogo(self):
        import ui.telemetry_studio as ts
        pasta = tempfile.mkdtemp(prefix="ac_perf_rel_")
        self.addCleanup(shutil.rmtree, pasta, True)
        lib = LapLibrary(data_dir=pasta, retention=RetentionPolicy(enabled=False))
        rec = lib.save_lap(PISTA, CARRO, telemetry=volta(), lap_time_str="1:30.000",
                           sector_times_ms=[0, 0, 0], full_lap=True)
        win = ts.TelemetryStudioWindow(lib)
        win.load_lap(PISTA, CARRO, rec)
        abertos = []
        with mock.patch.object(ts.LapReportDialog, "exec_",
                               lambda dlg: abertos.append(dlg)):
            win._on_export_report()
        self.assertEqual(len(abertos), 1)
        self.assertIn("1:30.000", abertos[0]._raw_content)
        win.close()


if __name__ == "__main__":
    unittest.main()
