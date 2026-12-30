# -*- coding: utf-8 -*-
"""
Janela de ajuste da voz (`ajustar_voz.pyw`), com um motor de mentira.

O que se prova: a janela não espera pelo sintetizador, fechar no meio de uma
comparação não deixa um motor novo para trás, e salvar antes de a lista de
vozes chegar não apaga a voz escolhida.
"""
import importlib.machinery
import importlib.util
import os
import shutil
import sys
import tempfile
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt5.QtWidgets import QApplication

from core import config as cfg

app = QApplication.instance() or QApplication([])


def carregar():
    caminho = os.path.join(ROOT, "ajustar_voz.pyw")
    loader = importlib.machinery.SourceFileLoader("ajustar_voz_module", caminho)
    spec = importlib.util.spec_from_loader(loader.name, loader)
    modulo = importlib.util.module_from_spec(spec)
    dont = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        loader.exec_module(modulo)
    finally:
        sys.dont_write_bytecode = dont
    return modulo


av = carregar()


class MotorFalso:
    """Um VoiceEngine que só fica pronto, e só termina de falar, quando mandam."""

    criados = []
    pronto_ao_nascer = True
    disponivel = True

    def __init__(self, **kw):
        self.kw = kw
        self.pronto = self.pronto_ao_nascer
        self.available = self.disponivel
        self.installed_voices = ["Microsoft Daniel - Portuguese (Brazil)",
                                 "Microsoft Maria - Portuguese (Brazil)"]
        self.voice_name = self.installed_voices[0]
        self.ditas = []
        self.falando = False
        self.parado = False
        self.esperas = []
        MotorFalso.criados.append(self)

    def wait_ready(self, timeout=5.0):
        self.esperas.append(timeout)
        return self.pronto

    def say(self, texto, **kw):
        self.ditas.append((texto, kw.get("volume")))
        self.falando = True

    def is_idle(self):
        return not self.falando

    def stop(self):
        self.parado = True


class TestAjusteVoz(unittest.TestCase):
    def setUp(self):
        self.pasta = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.pasta, ignore_errors=True)
        self.config = cfg.AppConfig(os.path.join(self.pasta, "config.json"))
        original = av.VoiceEngine, av.get_config
        av.VoiceEngine, av.get_config = MotorFalso, lambda: self.config
        self.addCleanup(lambda: (setattr(av, "VoiceEngine", original[0]),
                                 setattr(av, "get_config", original[1])))
        MotorFalso.criados = []
        MotorFalso.pronto_ao_nascer = True
        MotorFalso.disponivel = True

    def janela(self, pronta=True):
        MotorFalso.pronto_ao_nascer = pronta
        w = av.AjusteVoz()
        w._timer.stop()             # o teste é quem dá os passos
        self.addCleanup(w.close)
        if pronta:
            w._tick()
        return w

    def test_abre_sem_esperar_o_sintetizador(self):
        w = self.janela(pronta=False)
        motor = MotorFalso.criados[0]
        w._tick()
        self.assertTrue(motor.esperas)
        self.assertEqual(set(motor.esperas), {0}, "bloqueou a thread da tela")
        self.assertFalse(w.combo_voz.isEnabled())

        motor.pronto = True
        w._tick()
        self.assertTrue(w.combo_voz.isEnabled())
        self.assertEqual(w.combo_voz.count(), 3)
        # Sem voz salva, o seletor mostra "automática" — e não um campo vazio
        self.assertEqual(w.combo_voz.currentText(), av.VOZ_AUTOMATICA)
        self.assertEqual(w.lb_estado.text(), "pronto")

    def test_frase_pedida_antes_da_hora_sai_quando_da(self):
        w = self.janela(pronta=False)
        w._falar("Box, box")
        self.assertEqual(MotorFalso.criados[0].ditas, [])
        MotorFalso.criados[0].pronto = True
        MotorFalso.pronto_ao_nascer = True
        w._tick()
        self.assertEqual(MotorFalso.criados[-1].ditas, [("Box, box", None)])

    def test_trocar_de_ajuste_nao_trava_a_janela(self):
        w = self.janela()
        MotorFalso.pronto_ao_nascer = False
        w.sl_ritmo.setValue(7)
        w._falar("Bandeira amarela", volume=60)
        motor = MotorFalso.criados[-1]
        self.assertEqual((motor.kw["rate"], motor.ditas), (7, []))
        self.assertIn("preparando", w.lb_estado.text())
        motor.pronto = True
        w._tick()
        self.assertEqual(motor.ditas, [("Bandeira amarela", 60)])
        self.assertEqual(set(motor.esperas), {0})
        motor.falando = False
        w._tick()
        self.assertIn("Bandeira amarela", w.log.item(0).text())

    def test_sintetizador_que_nunca_responde(self):
        w = self.janela(pronta=False)
        w._falar("alguém aí?")
        w._motor_desde = time.monotonic() - av.ESPERA_MOTOR_S - 1
        w._tick()
        self.assertEqual((w._fila, w._pendente), ([], None))
        self.assertTrue(w.combo_voz.isEnabled())
        self.assertIn("não respondeu", " ".join(
            w.log.item(i).text() for i in range(w.log.count())))
        # O clique seguinte monta outro motor
        antes = len(MotorFalso.criados)
        w._falar("de novo")
        self.assertEqual(len(MotorFalso.criados), antes + 1)

    def test_comparacao_fala_os_tres_ritmos(self):
        w = self.janela()
        w._comparar_ritmos()
        for _ in av.RITMOS_COMPARADOS:
            self.assertEqual(len(MotorFalso.criados[-1].ditas), 1)
            MotorFalso.criados[-1].falando = False
            w._tick()
            w._respiro.stop()
            w._bombear()
        ritmos = [m.kw["rate"] for m in MotorFalso.criados if m.ditas]
        self.assertEqual(ritmos, list(av.RITMOS_COMPARADOS))

    def test_fechar_no_respiro_nao_cria_outro_motor(self):
        w = self.janela()
        w._comparar_ritmos()
        MotorFalso.criados[-1].falando = False
        w._tick()
        self.assertTrue(w._respiro.isActive())
        antes = len(MotorFalso.criados)
        w.close()
        fim = time.monotonic() + (av.RESPIRO_MS + 200) / 1000.0
        while time.monotonic() < fim:
            app.processEvents()
            time.sleep(0.01)
        w._bombear()
        self.assertEqual(len(MotorFalso.criados), antes)
        self.assertTrue(all(m.parado for m in MotorFalso.criados))

    def test_salvar_antes_da_lista_mantem_a_voz(self):
        self.config.update({"voice_name": "Maria"})
        w = self.janela(pronta=False)
        w._salvar()
        self.assertEqual(self.config.get("voice_name"), "Maria")

    def test_voz_que_sumiu_continua_escolhida(self):
        self.config.update({"voice_name": "Voz Desinstalada"})
        w = self.janela()
        w._salvar()
        self.assertEqual(self.config.get("voice_name"), "Voz Desinstalada")

    def test_voz_salva_vem_marcada(self):
        self.config.update({"voice_name": "Maria"})
        w = self.janela()
        self.assertIn("Maria", w.combo_voz.currentText())
        self.assertEqual(w.combo_voz.count(), 3)

    def test_sem_sintetizador(self):
        MotorFalso.disponivel = False
        w = self.janela()
        w._falar("oi")
        self.assertEqual((w._fila, w._inicio), ([], None))
        self.assertEqual(w.lb_estado.text(), "pronto")

    def test_aviso_do_tom_fica_embaixo_do_tom(self):
        w = self.janela()
        w.resize(800, 700)
        w.sl_tom.setValue(-8)
        w.show()
        app.processEvents()
        self.assertIn("-8", w.lb_aviso_tom.text())
        self.assertLess(w.sl_tom.geometry().top(), w.lb_aviso_tom.geometry().top())
        self.assertLess(w.lb_aviso_tom.geometry().top(), w.sl_vol.geometry().top())

    def test_ouve_o_que_o_dashboard_vai_falar(self):
        self.config.update({"voice_backend": "sapi", "voice_prefer_male": False})
        self.janela()
        kw = MotorFalso.criados[0].kw
        self.assertEqual((kw["backend"], kw["prefer_male"]), ("sapi", False))


if __name__ == "__main__":
    unittest.main()
