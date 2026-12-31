# -*- coding: utf-8 -*-
"""
Mini-overlay sobre o jogo (`ui/overlay.py`) e a ligação dele com o dashboard —
e a do app de dentro do jogo, que recebe os mesmos quadros (`test_game_app.py`).

Não dá para provar aqui que ele aparece por cima do Assetto Corsa. O que se
prova é a conta (a freada da referência aparece no lugar certo, inclusive na
virada da volta), quando a janela aparece e some, e o que fica no config.
"""
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np
from PyQt5.QtCore import QEvent, QPoint, QPointF, Qt
from PyQt5.QtGui import QMouseEvent
from PyQt5.QtWidgets import QApplication, QLabel

import core.config as config
from core import apexview_link as link
from core import corner_analysis as ca
from core import lap_library, session_manager
from core.engine import TelemetryEngine
from core.models import TelemetryState
from providers.mock import MockTelemetryProvider
from ui import main_window as mw
from ui import theme as T
from ui.overlay import BEHIND_S, OverlayFrame, OverlayWindow, PedalTrace

app = QApplication.instance() or QApplication([])

COMPRIMENTO = 6000.0


def volta(total=100.0, hz=60, freada=(3000.0, 3200.0)):
    """Velocidade constante; freio só entre as duas distâncias de `freada`."""
    n = int(total * hz)
    dist = np.linspace(0.0, COMPRIMENTO, n)
    freio = ((dist >= freada[0]) & (dist <= freada[1])).astype(float)
    return {"times": np.linspace(0.0, total, n).tolist(), "distance": dist.tolist(),
            "gas": (1.0 - freio).tolist(), "brake": freio.tolist()}


def ate(tel, distancia):
    n = int(np.searchsorted(tel["distance"], distancia))
    return {k: v[:n] for k, v in tel.items()}


def comeco_da_freada(canais):
    x, y = canais["brake"]
    return float(x[np.argmax(y > 0.5)]) if (y > 0.5).any() else None


class TestPedalTrace(unittest.TestCase):
    def test_a_freada_aparece_antes_de_chegar_nela(self):
        ref = volta()               # 60 m/s: 3000 m aos 50 s
        mine, theirs = PedalTrace().window(ref, ate(ref, 2880), 2880.0, 4.0)
        self.assertAlmostEqual(comeco_da_freada(theirs), 2.0, delta=0.15)
        self.assertLessEqual(mine["gas"][0].max(), 0.0)
        self.assertAlmostEqual(mine["gas"][0].min(), -BEHIND_S, delta=0.05)

    def test_casa_por_lugar_e_nao_por_relogio(self):
        """Volta 20% mais lenta freando no mesmo ponto: as freadas coincidem."""
        ref, lenta = volta(100.0), volta(120.0)
        mine, theirs = PedalTrace().window(ref, ate(lenta, 3100), 3100.0, 4.0)
        self.assertAlmostEqual(comeco_da_freada(mine), comeco_da_freada(theirs), delta=0.15)

    def test_na_reta_a_primeira_curva_ja_aparece(self):
        ref = volta(freada=(60.0, 200.0))       # freia 1 s depois da largada
        _, theirs = PedalTrace().window(ref, {}, COMPRIMENTO - 60.0, 4.0)
        self.assertAlmostEqual(comeco_da_freada(theirs), 2.0, delta=0.15)
        x = theirs["brake"][0]
        self.assertTrue((np.diff(x) >= 0).all(), "o traço não pode voltar atrás")

    def test_depois_da_linha_o_fim_da_volta_fica_para_tras(self):
        ref = volta(freada=(5900.0, 5990.0))
        _, theirs = PedalTrace().window(ref, ate(ref, 30), 30.0, 4.0)
        self.assertLess(comeco_da_freada(theirs), 0.0)

    def test_a_linha_da_referencia_cobre_a_janela_inteira(self):
        ref, traco = volta(), PedalTrace()
        for d in np.linspace(0.0, COMPRIMENTO, 700):
            x = traco.window(ref, {}, d, 4.0)[1]["gas"][0]
            self.assertLessEqual(x[0], -BEHIND_S, d)
            # À direita, na emenda das voltas, pode faltar um ponto (2 pixels)
            self.assertGreaterEqual(x[-1], 4.0 - 0.06, d)
            self.assertTrue((np.diff(x) >= 0).all(), d)

    def test_sem_referencia_mostra_so_a_minha(self):
        tel = volta()
        mine, theirs = PedalTrace().window({}, ate(tel, 1000), 1000.0, 4.0)
        self.assertEqual(theirs, {})
        self.assertGreater(len(mine["gas"][0]), 100)

    def test_dados_incompletos_nao_estouram(self):
        ok = volta()
        for ref in ({}, None, {"times": [1.0], "distance": [2.0]},
                    {"times": [1.0, 2.0], "distance": [0.0]},
                    {"times": [1.0, 1.0], "distance": [0.0, 5.0]},
                    {k: ok[k] for k in ("times", "distance")}):
            for atual in ({}, {"times": []}, {**ate(ok, 500), "brake": []}):
                PedalTrace().window(ref, atual, 500.0, 4.0)

    def test_referencia_convertida_uma_vez(self):
        ref, traco = volta(), PedalTrace()
        traco.window(ref, {}, 100.0, 4.0)
        guardada = traco._ref
        traco.window(ref, {}, 200.0, 4.0)
        self.assertIs(traco._ref, guardada)
        traco.window(volta(), {}, 200.0, 4.0)
        self.assertIsNot(traco._ref, guardada)

    def test_pontos_por_quadro_limitados(self):
        """O custo do desenho é por ponto: 60 Hz inteiros seriam 360."""
        _, theirs = PedalTrace().window(volta(), {}, 3000.0, 4.0)
        self.assertLess(len(theirs["gas"][0]), 140)


class TestJanela(unittest.TestCase):
    def janela(self, *args, **kw):
        w = OverlayWindow(*args, **kw)
        self.addCleanup(w.close)
        return w

    def test_quando_aparece(self):
        w = self.janela([10, 10, 300, 100], locked=True)
        w.set_on_track(True)
        self.assertFalse(w.isVisible(), "desligado")
        w.set_enabled(True)
        self.assertTrue(w.isVisible())
        w.set_on_track(False)
        self.assertFalse(w.isVisible(), "travado some fora da pista")
        w.set_locked(False)
        self.assertTrue(w.isVisible(), "destravado aparece para ser ajustado")
        w.set_locked(True)
        self.assertFalse(w.isVisible())

    def test_travado_deixa_o_clique_passar(self):
        w = self.janela(locked=True)
        self.assertTrue(w.windowFlags() & Qt.WindowTransparentForInput)
        w.set_locked(False)
        self.assertFalse(w.windowFlags() & Qt.WindowTransparentForInput)
        for flag in (Qt.WindowStaysOnTopHint, Qt.FramelessWindowHint,
                     Qt.WindowDoesNotAcceptFocus):
            self.assertTrue(w.windowFlags() & flag)
        self.assertIsNone(w.parent(), "filha do dashboard, sumiria ao minimizá-lo")

    def test_posicao_salva_em_tela_que_sumiu(self):
        tela = app.primaryScreen().availableGeometry()
        for ruim in ([90000, 90000, 300, 100], [], None, [1, 2], ["a", 1, 2, 3], 7):
            self.assertTrue(tela.intersects(self.janela(ruim).geometry()), ruim)
        self.assertEqual(self.janela([20, 30, 300, 100]).geometry().getRect(),
                         (20, 30, 300, 100))

    def _mouse(self, w, tipo, local, tela):
        app.sendEvent(w, QMouseEvent(tipo, QPointF(local), QPointF(tela),
                                     Qt.LeftButton, Qt.LeftButton, Qt.NoModifier))

    def test_arrastar_e_redimensionar(self):
        w = self.janela([100, 100, 300, 100])
        w.set_enabled(True)
        salvas = []
        w.sig_geometry.connect(salvas.append)

        def arrastar(de, dx, dy):
            origem = w.geometry().topLeft() + de
            fim = origem + QPoint(dx, dy)
            self._mouse(w, QEvent.MouseButtonPress, de, origem)
            self._mouse(w, QEvent.MouseMove, de, fim)
            self._mouse(w, QEvent.MouseButtonRelease, de, fim)

        arrastar(QPoint(50, 50), 30, -20)
        self.assertEqual(salvas[-1], [130, 80, 300, 100])
        arrastar(QPoint(295, 95), 100, 40)
        self.assertEqual(salvas[-1], [130, 80, 400, 140])
        arrastar(QPoint(395, 135), -900, -900)
        self.assertEqual(salvas[-1][2:], list(OverlayWindow.MIN_SIZE))

    def test_desenha_em_qualquer_tamanho(self):
        ref = volta()
        mine, theirs = PedalTrace().window(ref, ate(ref, 2950), 2950.0, 4.0)
        for tamanho in ((240, 80), (420, 130), (1200, 500)):
            w = self.janela([0, 0, *tamanho])
            for frame in (OverlayFrame(), OverlayFrame(delta=0.0),
                          OverlayFrame(-0.2, "Ana 1:30.000", mine, theirs),
                          OverlayFrame(35.0, "x" * 80, {}, theirs)):
                w.show_frame(frame)
                self.assertFalse(w.grab().isNull())


class TestNoDashboard(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.mkdtemp(prefix="ac_overlay_")

        def pasta(nome):
            caminho = os.path.join(cls.dir, nome)
            os.makedirs(caminho, exist_ok=True)
            return caminho

        cls.pasta = staticmethod(pasta)
        cls.patches = [mock.patch.object(config, "get_base_dir", lambda: cls.dir),
                       mock.patch.object(config, "_shared", None),
                       mock.patch.object(mw, "AUTO_EXPORT_ON_BEST_LAP", False),
                       # O nome de verdade falaria com um jogo aberto agora
                       mock.patch.object(link, "BLOCK_NAME", f"ApexViewTeste.o{os.getpid()}")]
        cls.patches += [mock.patch.object(m, "get_app_dir", pasta)
                        for m in (session_manager, lap_library, mw, ca)]
        for p in cls.patches:
            p.start()
        cls.win = mw.DashboardMainWindow(
            TelemetryEngine(provider=MockTelemetryProvider(), hz=60))
        # Só os quadros do teste: o simulador ligado misturaria os dele
        cls.win.engine.stop()
        cls.win.engine.on_update.disconnect()
        cls.win.voice.enabled = False
        cls.win.show()

    @classmethod
    def tearDownClass(cls):
        cls.win.close()
        for p in cls.patches:
            p.stop()
        shutil.rmtree(cls.dir, ignore_errors=True)

    def quadros(self, n=2, **campos):
        s = TelemetryState()
        s.is_connected = True
        s.track_name, s.car_name, s.track_length = "Spa", "GT3", COMPRIMENTO
        s.current_time, s.lap_number = "0:10.000", 1
        s.distance_traveled, s.max_rpm = 600.0, 8000
        for k, v in campos.items():
            setattr(s, k, v)
        for _ in range(n):
            self.win.on_telemetry_update(s)

    def test_1_ligar_travar_e_lembrar(self):
        w = self.win
        self.assertIsNone(w.overlay, "desligado, a janela nem é criada")
        w.btn_overlay.setChecked(True)
        self.assertTrue(w.overlay.isVisible())
        w.overlay.sig_geometry.emit([40, 50, 333, 111])
        w.overlay.mouseDoubleClickEvent(None)
        self.assertTrue(w.overlay.locked)
        lido = config.AppConfig(w.config.path)
        self.assertEqual((lido.get("overlay_enabled"), lido.get("overlay_locked"),
                          lido.get("overlay_geometry")), (True, True, [40, 50, 333, 111]))

    def test_2_some_fora_da_pista(self):
        w = self.win
        w.btn_overlay.setChecked(True)
        w.set_overlay_locked(True)
        self.quadros()
        self.assertTrue(w.overlay.isVisible())
        for campo in ("in_pit", "in_pit_lane", "is_paused", "is_replay"):
            self.quadros(**{campo: True})
            self.assertFalse(w.overlay.isVisible(), campo)
            self.quadros()
            self.assertTrue(w.overlay.isVisible())
        self.quadros(is_connected=False)
        self.assertFalse(w.overlay.isVisible(), "jogo fechado")

    def test_3_mostra_a_referencia_escolhida(self):
        w = self.win
        w.btn_overlay.setChecked(True)
        w.set_overlay_locked(True)
        self.quadros()
        self.assertIsNone(w.overlay.frame.delta)
        # Sem referência, a telinha diz o que falta para haver uma
        self.assertEqual(w.overlay.frame.reference,
                         "próxima volta conta")
        with mock.patch.object(w.ghost_selector, "selection",
                               return_value=(mw.GhostSelectorCard.REF_NONE, "")):
            self.quadros()
        self.assertEqual(w.overlay.frame.reference, "sem referência")
        ghost = {"metadata": {"lap_time_str": "1:40.000", "driver": "Ana",
                              "sector_times_ms": [0, 0, 0]}, "telemetry": volta()}
        with mock.patch.object(w, "reference_ghost", return_value=ghost):
            self.quadros()
        self.assertEqual(w.overlay.frame.reference, "Ana 1:40.000")
        self.assertIsNotNone(w.overlay.frame.delta)
        self.assertIn("brake", w.overlay.frame.theirs)

    def test_4_volta_de_amigo_entra_no_seletor(self):
        """Pasta compartilhada + dashboard: a volta chega com o carro no box."""
        w, sm = self.win, self.win.session_manager
        self.quadros(in_pit=True)
        self.assertTrue(w._off_track())
        rec = sm.library.save_lap(
            *sm.track_car, telemetry=volta(hz=5), lap_time_str="1:38.000",
            sector_times_ms=[1, 2, 3], full_lap=True)
        rec.imported, rec.driver = True, "Ana"
        w._on_shared_imported([rec])
        itens = [w.ghost_selector.combo.itemText(i)
                 for i in range(w.ghost_selector.combo.count())]
        self.assertTrue(any("[Ana]" in t for t in itens), itens)
        self.assertIn("ANA", w.engineer_panel.list_messages.item(0).text())
        self.quadros()
        self.assertFalse(w._off_track())

    def test_5_recorde_novo_vai_para_a_fila_uma_vez(self):
        w, sm = self.win, self.win.session_manager
        self.quadros()
        s = w._last_state
        with mock.patch.object(w.shared_laps, "queue_best") as fila:
            sm.save_lap(s, lap_time_str="1:36.000", lap_data=volta(hz=20),
                        sector_times=[32000, 32000, 32000], lap_number=1)
            self.quadros(4)
            sm.save_lap(s, lap_time_str="1:39.000", lap_data=volta(hz=20),
                        sector_times=[33000, 33000, 33000], lap_number=2)
            self.quadros(4)
        self.assertEqual([c.args[2].lap_time_str for c in fila.call_args_list], ["1:36.000"])

    def test_6_app_do_jogo_recebe_os_quadros(self):
        w = self.win
        w.btn_overlay.setChecked(False)
        self.quadros()
        jogo = link.Reader()
        self.addCleanup(jogo.close)
        with mock.patch.object(w._overlay_trace, "window") as conta:
            self.quadros(4)
        conta.assert_not_called()       # ninguém olhando, nada a calcular
        self.assertIsNone(jogo.read())

        ghost = {"metadata": {"lap_time_str": "1:40.000", "driver": "Ana",
                              "sector_times_ms": [0, 0, 0]}, "telemetry": volta()}
        with mock.patch.object(w, "reference_ghost", return_value=ghost):
            jogo.beat()
            self.quadros(1)
            f = jogo.read()
            self.assertEqual((f.reference, f.on_track), ("Ana 1:40.000", True))
            self.assertIsNotNone(f.delta)
            self.assertEqual(f.lines["ref_gas"][:2], (-BEHIND_S, 1.0))
            self.quadros(1, in_pit=True)
            self.assertFalse(jogo.read().on_track)
        with mock.patch.object(w, "reference_ghost", return_value={}):
            self.quadros(1)
        f = jogo.read()
        self.assertEqual((f.delta, f.reference),
                         (None, "próxima volta conta"))
        self.quadros(1, is_connected=False)
        self.assertIsNone(jogo.read())

    def test_7_gera_o_app_pelo_menu(self):
        w = self.win
        with mock.patch.object(mw, "QMenu") as menu, \
                mock.patch.object(w, "build_game_app") as gerar:
            escolhas = {}
            menu.return_value.addAction.side_effect = \
                lambda texto: escolhas.setdefault(texto, mock.Mock())
            menu.return_value.exec_.side_effect = \
                lambda *_: next(a for t, a in escolhas.items() if "Content Manager" in t)
            w._on_overlay_menu(QPoint(0, 0))
        gerar.assert_called_once_with()

        with mock.patch.object(mw.os, "startfile") as abrir, \
                mock.patch.object(mw, "QMessageBox") as caixa:
            w.build_game_app()
            pasta = abrir.call_args.args[0]
            self.assertEqual(os.listdir(pasta), ["ApexView_app_do_jogo.zip"])
            self.assertTrue(os.path.realpath(pasta).startswith(os.path.realpath(self.dir)))
            caixa.information.assert_called_once()
            with mock.patch.object(mw, "build_package", side_effect=PermissionError("em uso")):
                w.build_game_app()
            self.assertIn("em uso", caixa.warning.call_args.args[2])
            self.assertEqual(abrir.call_count, 1)

    def test_9_fecha_com_o_dashboard(self):
        w = self.win
        w.btn_overlay.setChecked(True)
        w.set_overlay_locked(False)
        self.assertTrue(w.overlay.isVisible())
        w.close()
        self.assertFalse(w.overlay.isVisible())
        self.assertIsNone(w.game_app._link)


class TestFontes(unittest.TestCase):
    """A folha de estilo geral trocava por Segoe UI todo número em Consolas."""

    def test_numero_monoespacado_e_texto_nao(self):
        from PyQt5.QtWidgets import QMainWindow
        win = QMainWindow()
        T.apply_app_style(win)
        row, valor = T.channel_row("Combustível", "60.0", "L")
        grande = QLabel("4")
        grande.setFont(T.f_big())
        solto = QLabel("texto")
        for w in (row, grande, solto):
            w.setParent(win)
        win.show()
        for w in (valor, grande):
            w.ensurePolished()
            self.assertEqual(w.font().family(), T.FONT_MONO)
        for w in (row.lbl_name, solto):
            w.ensurePolished()
            self.assertEqual(w.font().family(), T.FONT_UI)
        win.close()

    def test_rotulo_que_encurta(self):
        longo = "Autodromo Jose Carlos Pace — Grand Prix · Porsche 992 GT3 Cup " * 3
        rotulo = T.ElidedLabel(longo)
        self.assertLess(rotulo.minimumSizeHint().width(), 200)
        rotulo.setText(longo + "!")
        self.assertEqual(rotulo.toolTip(), longo + "!")
        rotulo.resize(150, 20)
        self.assertFalse(rotulo.grab().isNull())


if __name__ == "__main__":
    unittest.main()
