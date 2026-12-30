"""
tests/test_config.py — Preferências do usuário (core/config.py)
================================================================
O `config.json` é editado à mão e lido no meio de quadros de telemetria. O que
se cobre aqui é o que já derrubou o app ou estragou uma preferência em silêncio:

  * quem recebe a mesa de som não pode alterar os padrões do app inteiro
  * `true` onde se espera um número não vira 1
  * NaN, infinito, texto e zero onde não cabem caem no padrão

Roda num diretório temporário, sem tocar no config.json real:

    python tests/test_config.py
"""

import json
import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import core.config as config
from core.config import DEFAULTS, AppConfig


class TestConfig(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="ac_config_test_")
        self.path = os.path.join(self.dir, "config.json")

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def _config(self, conteudo=None) -> AppConfig:
        if conteudo is not None:
            with open(self.path, "w", encoding="utf-8") as f:
                f.write(conteudo if isinstance(conteudo, str) else json.dumps(conteudo))
        return AppConfig(self.path)

    def test_dicionario_devolvido_e_uma_copia(self):
        cfg = self._config()
        for chave in ("voice_mix", "retention"):
            antes = json.dumps(DEFAULTS[chave], sort_keys=True)
            cfg.get(chave)["intruso"] = 1
            self.assertEqual(json.dumps(DEFAULTS[chave], sort_keys=True), antes,
                             f"o padrão de {chave} foi alterado por fora")
            self.assertNotIn("intruso", cfg.get(chave))

    def test_alterar_e_gravar_o_dicionario_persiste(self):
        """Mexer no objeto devolvido e chamar set() com ele não gravava nada."""
        cfg = self._config()
        self.assertTrue(cfg.set("voice_mix", {"master": 50}))
        mix = cfg.get("voice_mix")
        mix["master"] = 80
        self.assertTrue(cfg.set("voice_mix", mix))
        mix["master"] = 10      # depois de gravado, o objeto não é mais dele
        self.assertEqual(cfg.get("voice_mix")["master"], 80)
        self.assertEqual(AppConfig(self.path).get("voice_mix")["master"], 80)

    def test_bool_nao_passa_por_numero(self):
        cfg = self._config({"voice_volume": True, "graph_redraw_every_n_frames": True})
        self.assertEqual(cfg.get("voice_volume"), DEFAULTS["voice_volume"])
        self.assertEqual(cfg.get("graph_redraw_every_n_frames"),
                         DEFAULTS["graph_redraw_every_n_frames"])

    def test_numero_em_campo_booleano_e_aceito(self):
        cfg = self._config({"auto_export_on_best_lap": 0})
        self.assertIs(cfg.get("auto_export_on_best_lap"), False)

    def test_float_em_campo_inteiro(self):
        cfg = self._config({"voice_volume": 80.0})
        self.assertEqual(cfg.get("voice_volume"), 80)
        self.assertIsInstance(cfg.get("voice_volume"), int)

    def test_nao_numeros_caem_no_padrao(self):
        for ruim in ("NaN", "Infinity", "-Infinity", '"alto"', "null", "[1]"):
            cfg = self._config('{"voice_volume": %s}' % ruim)
            self.assertEqual(cfg.get("voice_volume"), DEFAULTS["voice_volume"], ruim)

    def test_intervalo_de_redesenho_minimo(self):
        """Zero aqui era `% 0` a cada quadro."""
        for ruim in (0, -5):
            cfg = self._config({"graph_redraw_every_n_frames": ruim})
            self.assertGreaterEqual(cfg.get("graph_redraw_every_n_frames"), 1)
        self.assertEqual(
            self._config({"graph_redraw_every_n_frames": 1}).get(
                "graph_redraw_every_n_frames"), 1)

    def test_retencao_invalida_nao_derruba_nem_zera(self):
        cfg = self._config({"retention": {"keep_recent": "muitas", "keep_best": -3}})
        politica = cfg.retention_policy()
        self.assertGreater(politica.keep_recent, 0)
        self.assertGreaterEqual(politica.keep_best, 0)

    def test_arquivo_corrompido_usa_os_padroes(self):
        cfg = self._config('{"voice_volume": 1')
        self.assertEqual(cfg.get("voice_volume"), DEFAULTS["voice_volume"])

    def test_o_teste_nao_usa_o_config_real(self):
        self.assertTrue(os.path.realpath(self.path).startswith(
            os.path.realpath(tempfile.gettempdir())))
        self.assertIsNone(config._shared)


if __name__ == "__main__":
    unittest.main()
