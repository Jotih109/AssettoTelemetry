# -*- coding: utf-8 -*-
"""
O app de dentro do jogo: a conversa pela memória compartilhada, o zip para o
Content Manager e o próprio app (`ingame/`), rodado a partir desse zip.

Não dá para provar aqui que ele funciona no Assetto Corsa: o módulo `ac` é de
mentira (`fake_ac.py`). O que se prova é o que o jogo não perdoa — sintaxe que o
Python 3.3 dele não conhece, vértice no sentido errado, erro repetido a cada
quadro — e que os dois lados se entendem.
"""
import ast
import importlib
import json
import mmap
import os
import re
import shutil
import sys
import tempfile
import unittest
import zipfile
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.dirname(os.path.abspath(__file__))]

import numpy as np

from core import apexview_link as link
from core import game_app
from core.game_app import GameApp, build_package, simplify
from fake_ac import Game, turns_right_way
from ui import theme as T

#: O nome de verdade falaria com um jogo aberto durante os testes
BLOCO = "ApexViewTeste.%d" % os.getpid()

APP = "apps/python/ApexView/"


def linha(*pontos):
    return tuple(float(v) for p in pontos for v in p)


FREADA = {"ref_brake": linha((-2, 0), (1, 0), (1.2, 1), (2, 0.5), (3, 0), (4, 0)),
          "ref_gas": linha((-2, 1), (0.9, 1), (1, 0), (4, 0)),
          "gas": linha((-2, 1), (0, 1)), "brake": linha((-2, 0), (0, 0))}


class ComBloco(unittest.TestCase):
    """Cada teste com o seu bloco: ele some quando os dois lados o fecham."""

    def setUp(self):
        self.nome = "%s.%s" % (BLOCO, self.id())
        p = mock.patch.object(link, "BLOCK_NAME", self.nome)
        p.start()
        self.addCleanup(p.stop)

    def par(self):
        pub, rd = link.Publisher(), link.Reader()
        self.addCleanup(pub.close)
        self.addCleanup(rd.close)
        return pub, rd


class TestConversa(ComBloco):
    def test_o_quadro_chega_igual(self):
        pub, rd = self.par()
        self.assertIsNone(rd.read(), "ninguém publicou ainda")
        pub.publish(link.Frame(True, -0.25, 2.0, 4.0, "João 1:32.450", FREADA))
        f = rd.read()
        self.assertEqual((f.on_track, f.delta, f.behind, f.ahead, f.reference),
                         (True, -0.25, 2.0, 4.0, "João 1:32.450"))
        for nome, pontos in FREADA.items():
            np.testing.assert_allclose(f.lines[nome], pontos, atol=1e-6)
        self.assertIsNone(rd.read(), "o mesmo quadro não é novidade")

    def test_sem_referencia(self):
        pub, rd = self.par()
        pub.publish(link.Frame(False, None, reference="sem referência"))
        f = rd.read()
        self.assertEqual((f.on_track, f.delta), (False, None))
        self.assertEqual(f.lines["ref_gas"], ())

    def test_nome_comprido_corta_em_letra_inteira(self):
        pub, rd = self.par()
        for nome in ("ã" * 60, "x" + "ã" * 60):
            pub.publish(link.Frame(reference=nome))
            lido = rd.read().reference
            self.assertTrue(nome.startswith(lido) and len(lido) >= 31, lido)

    def test_pontos_demais_nao_estouram_o_bloco(self):
        pub, rd = self.par()
        muitos = tuple([0.5] * (2 * link.MAX_POINTS + 50))
        pub.publish(link.Frame(lines=dict.fromkeys(link.LINES, muitos)))
        f = rd.read()
        self.assertEqual({len(v) for v in f.lines.values()}, {2 * link.MAX_POINTS})
        self.assertLessEqual(link._POINTS_AT + 8 * link.MAX_POINTS * len(link.LINES),
                             link.BLOCK_SIZE)

    def test_nao_le_quadro_pela_metade(self):
        pub, rd = self.par()
        escrita = pub._read(link._SEQ_AT) | 1
        link._U32.pack_into(pub._block, link._SEQ_AT, escrita)
        self.assertIsNone(rd.read(), "o ApexView está escrevendo")
        # Morreu ali; outro ApexView abre e publica
        outro = link.Publisher()
        self.addCleanup(outro.close)
        outro.publish(link.Frame(reference="de volta"))
        self.assertEqual(outro._read(link._SEQ_AT) % 2, 0)
        self.assertEqual(rd.read().reference, "de volta")

    def test_escrita_durante_a_copia_fica_para_o_proximo(self):
        pub, rd = self.par()
        pub.publish(link.Frame(reference="velho"))

        class EscritaNoMeio(mmap.mmap):
            def __getitem__(self, corte):
                copia = super().__getitem__(corte)
                pub.publish(link.Frame(reference="novo"))
                return copia

        normal = rd._block
        rd._block = EscritaNoMeio(-1, link.BLOCK_SIZE, link.BLOCK_NAME)
        self.addCleanup(rd._block.close)
        self.assertIsNone(rd.read())
        rd._block = normal
        self.assertEqual(rd.read().reference, "novo")


class TestSimplificar(unittest.TestCase):
    def test_recorta_na_borda_e_joga_fora_o_que_nao_muda(self):
        x = np.linspace(-3, 6, 541)
        y = np.where(x < 1, 1.0, 0.0)
        pontos = np.array(simplify(x, y, -2.0, 4.0)).reshape(-1, 2)
        self.assertEqual((pontos[0, 0], pontos[-1, 0]), (-2.0, 4.0))
        self.assertLessEqual(len(pontos), 5)
        self.assertAlmostEqual(np.interp(1.0, *pontos.T), 0.5, delta=0.6)

    def test_o_desenho_continua_o_mesmo(self):
        x = np.linspace(-2, 4, 300)
        y = np.clip(np.sin(x * 2), 0, 1)
        pontos = np.array(simplify(x, y, -2.0, 4.0)).reshape(-1, 2)
        self.assertLess(np.abs(np.interp(x, *pontos.T) - y).max(), 0.02)

    def test_subida_lenta_nao_some(self):
        """Meio por cento por amostra: nenhuma, sozinha, parece mudança."""
        x = np.linspace(0, 1, 201)
        pontos = np.array(simplify(x, x, 0.0, 1.0)).reshape(-1, 2)
        self.assertLess(np.abs(np.interp(x, *pontos.T) - x).max(), 0.02)

    def test_entradas_ruins(self):
        for xs, ys in (([], []), ([1.0], [1.0]), ([5, 6], [0, 1]), ([-9, -8], [0, 1]),
                       ([np.nan, np.nan], [0, 1])):
            self.assertEqual(simplify(xs, ys, -2.0, 4.0), ())
        v = simplify([0, 1, 2], [0, np.nan, 7], -2.0, 4.0)
        self.assertTrue(np.isfinite(v).all() and max(v[1::2]) <= 1.0)

    def test_teto_de_pontos(self):
        x = np.linspace(-2, 4, 4000)
        v = simplify(x, np.random.default_rng(1).random(4000), -2.0, 4.0)
        self.assertEqual(len(v), 2 * link.MAX_POINTS)


class TestLadoDoDashboard(ComBloco):
    def test_so_esta_aberto_enquanto_o_jogo_desenha(self):
        app, rd = GameApp(), link.Reader()
        self.addCleanup(app.close)
        self.addCleanup(rd.close)
        with mock.patch.object(game_app.time, "monotonic") as agora:
            agora.return_value = 100.0
            self.assertFalse(app.is_open())
            rd.beat()
            self.assertTrue(app.is_open())
            agora.return_value = 100.5
            self.assertTrue(app.is_open(), "um quadro lento do jogo não é fechar")
            agora.return_value = 101.6
            self.assertFalse(app.is_open(), "fecharam o app")
            rd.beat()
            self.assertTrue(app.is_open())

    def test_batida_velha_nao_conta(self):
        """O jogo fechado com o app aberto deixa o contador no bloco."""
        rd = link.Reader()
        self.addCleanup(rd.close)
        for _ in range(5):
            rd.beat()
        app = GameApp()
        self.addCleanup(app.close)
        self.assertFalse(app.is_open())

    def test_bloco_negado_avisa_uma_vez_e_tenta_de_novo(self):
        app = GameApp()
        self.addCleanup(app.close)
        with mock.patch.object(game_app.time, "monotonic") as agora, \
                mock.patch.object(link, "Publisher", side_effect=PermissionError) as abrir:
            with self.assertLogs(game_app.log, "WARNING") as avisos:
                for t in (100.0, 100.1, 104.0, 106.0):
                    agora.return_value = t
                    self.assertFalse(app.is_open())
                    app.publish(True, None, "", {}, {}, 2.0, 4.0)
            self.assertEqual((abrir.call_count, len(avisos.output)), (2, 1))
        with mock.patch.object(game_app.time, "monotonic", return_value=200.0):
            app.is_open()
        self.assertIsNotNone(app._link)

    def test_publica_no_formato_do_app(self):
        app, rd = GameApp(), link.Reader()
        self.addCleanup(app.close)
        self.addCleanup(rd.close)
        app.is_open()
        x = np.linspace(-3, 5, 100)
        app.publish(True, 0.5, "Ana", {"gas": (x[x <= 0], x[x <= 0] * 0)},
                    {"brake": (x, (x > 1) * 1.0)}, 2.0, 4.0)
        f = rd.read()
        self.assertEqual(f.lines["gas"][-1], 0.0)
        self.assertEqual((f.lines["ref_brake"][0], f.lines["ref_brake"][-2]), (-2.0, 4.0))
        self.assertEqual((f.lines["brake"], f.lines["ref_gas"]), ((), ()))


class TestPacote(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.mkdtemp(prefix="apexview_app_")
        cls.zip = build_package(cls.dir)
        with zipfile.ZipFile(cls.zip) as z:
            cls.arquivos = {n: z.read(n) for n in z.namelist()}

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.dir, ignore_errors=True)

    def test_o_que_o_content_manager_procura(self):
        """Regras lidas no código dele: `ContentScanner` e `PythonAppObject`."""
        self.assertEqual(sorted(self.arquivos), sorted([
            APP + "ApexView.py", APP + "apexview_link.py", APP + "settings_defaults.ini",
            APP + "ui/ui_app.json", "content/gui/icons/ApexView_ON.png",
            "content/gui/icons/ApexView_OFF.png"]))
        info = json.loads(self.arquivos[APP + "ui/ui_app.json"].decode("utf-8"))
        self.assertTrue(info["name"] and info["version"])
        # O ícone é achado pelo nome da janela, lido do texto do .py
        janela = re.search(r'\bac\.newApp\s*\(\s*"([^"]+)\s*"\)',
                           self.arquivos[APP + "ApexView.py"].decode("utf-8")).group(1)
        for estado in ("ON", "OFF"):
            png = self.arquivos["content/gui/icons/%s_%s.png" % (janela, estado)]
            self.assertEqual(png[:8] + png[16:24], b"\x89PNG\r\n\x1a\n\0\0\0\x40\0\0\0\x40")

    def test_leva_a_mesma_conversa_do_dashboard(self):
        with open(link.__file__, "rb") as f:
            self.assertEqual(self.arquivos[APP + "apexview_link.py"], f.read())

    def test_gerar_de_novo_e_pasta_incompleta(self):
        self.assertEqual(build_package(self.dir), self.zip)
        self.assertEqual(os.listdir(self.dir), [game_app.PACKAGE_NAME])
        with mock.patch.object(game_app, "get_base_dir", return_value=self.dir):
            with self.assertRaises(OSError):
                build_package(self.dir)

    def test_nao_leva_as_preferencias_de_ninguem(self):
        fonte = os.path.join(self.dir, "fonte")
        shutil.copytree(os.path.join(ROOT, "ingame"), os.path.join(fonte, "ingame"))
        with open(os.path.join(fonte, "ingame", APP, "settings.ini"), "w") as f:
            f.write("[OVERLAY]\nSCALE=200\n")
        with mock.patch.object(game_app, "get_base_dir", return_value=fonte):
            with zipfile.ZipFile(build_package(fonte)) as z:
                self.assertEqual(sorted(z.namelist()), sorted(self.arquivos))
        shutil.rmtree(fonte)

    def test_so_usa_o_que_o_python_do_jogo_tem(self):
        """
        O jogo traz o Python 3.3. Uma f-string aqui passa em tudo neste PC e lá
        o app nem abre.
        """
        novos = (ast.JoinedStr, ast.AnnAssign, ast.NamedExpr, ast.Await,
                 ast.AsyncFunctionDef, ast.MatMult, ast.Match)
        pode = {"ac", "acsys", "apexview_link", "configparser", "math", "mmap",
                "os", "struct", "sys", "traceback"}
        for nome in (APP + "ApexView.py", APP + "apexview_link.py"):
            arvore = ast.parse(self.arquivos[nome].decode("utf-8"), nome)
            for no in ast.walk(arvore):
                onde = "%s:%s" % (nome, getattr(no, "lineno", "?"))
                self.assertNotIsInstance(no, novos, onde)
                if isinstance(no, ast.FunctionDef):
                    args = no.args.args + no.args.kwonlyargs
                    self.assertFalse(no.returns or any(a.annotation for a in args), onde)
                if isinstance(no, ast.Import):
                    self.assertLessEqual({a.name for a in no.names}, pode, onde)
                self.assertNotIsInstance(no, ast.ImportFrom, onde)
                # `[*a, *b]` e `f(*a, *b)` são do 3.5
                if isinstance(no, (ast.List, ast.Tuple, ast.Set)) and \
                        isinstance(getattr(no, "ctx", None) or ast.Load(), ast.Load):
                    self.assertFalse(any(isinstance(e, ast.Starred) for e in no.elts), onde)
                if isinstance(no, ast.Call):
                    self.assertLessEqual(
                        sum(isinstance(a, ast.Starred) for a in no.args), 1, onde)


class TestAppNoJogo(ComBloco):
    """O app saído do zip, com o ApexView de verdade do outro lado."""

    def setUp(self):
        super().setUp()
        self.dir = tempfile.mkdtemp(prefix="apexview_jogo_")
        self.addCleanup(shutil.rmtree, self.dir, True)
        with zipfile.ZipFile(build_package(self.dir)) as z:
            z.extractall(self.dir)
        self.pasta = os.path.join(self.dir, *APP.strip("/").split("/"))
        self.abrir()

    def abrir(self):
        """Entra na pista: módulos novos, como o jogo faz a cada sessão."""
        self.jogo = Game()
        path = list(sys.path)
        with mock.patch.dict(sys.modules, self.jogo.modules()):
            for nome in ("ApexView", "apexview_link"):
                sys.modules.pop(nome, None)
            sys.path.insert(0, self.pasta)
            try:
                self.app = importlib.import_module("ApexView")
            finally:
                sys.path[:] = path
        self.app.link.BLOCK_NAME = self.nome
        self.assertEqual(self.app.acMain("1.16.4"), "ApexView")
        if self.app.overlay.link is not None:
            self.addCleanup(self.app.overlay.link.close)

    def publicar(self, **campos):
        if not hasattr(self, "pub"):
            self.pub = link.Publisher()
            self.addCleanup(self.pub.close)
        base = dict(on_track=True, delta=-0.32, reference="Ana 1:32.450", lines=FREADA)
        base.update(campos)
        self.pub.publish(link.Frame(**base))

    def cores(self):
        return {cor[:3] for cor, _ in self.jogo.quads}

    def test_sem_apexview_avisa_e_nao_estoura(self):
        self.jogo.render()
        self.assertEqual(self.jogo.text("label"), ["--.--", "esperando o ApexView no PC"])
        self.assertEqual((len(self.jogo.quads), self.jogo.logs), (3, []))

    def test_desenha_o_quadro(self):
        self.jogo.kmh = 200.0
        self.publicar()
        self.jogo.render()
        self.assertEqual(self.jogo.text("label"), ["-0.32", "Ana 1:32.450"])
        self.assertLessEqual({self.app.GAS, self.app.BRAKE}, self.cores())
        # O delta negativo cresce para a direita, em verde
        cor, q = self.jogo.quads[3]
        self.assertEqual(cor[:3], self.app.GAS)
        self.assertAlmostEqual(min(x for x, _ in q), 210.0)
        self.publicar(delta=0.5)
        self.jogo.render()
        self.assertEqual(self.jogo.text("label")[0], "+0.50")
        self.assertAlmostEqual(max(x for x, _ in self.jogo.quads[3][1]), 210.0)

    def test_a_freada_aparece_a_frente_do_carro(self):
        self.jogo.kmh = 200.0
        self.publicar()
        self.jogo.render()
        cheia = [q for cor, q in self.jogo.quads
                 if cor[:3] == self.app.BRAKE and abs(cor[3] - 0.30) < 1e-6]
        x, _, w, _ = self.app.overlay.graph
        aqui = x + w * 2.0 / 6.0
        self.assertAlmostEqual(min(px for q in cheia for px, _ in q), aqui + w / 6.0, delta=0.5)

    def test_o_jogo_desenha_todos_os_quadrilateros(self):
        """Todos no sentido que o jogo aceita e dentro da janela."""
        rng = np.random.default_rng(7)
        x = np.sort(rng.uniform(-2, 4, 80))
        serra = tuple(np.column_stack([x, rng.random(80)]).ravel().tolist())
        for escala in (60, 100, 250):
            self.app.overlay.resize(escala - self.app.overlay.scale)
            self.publicar(delta=-7.0, lines=dict.fromkeys(link.LINES, serra))
            self.jogo.render()
            self.assertGreater(len(self.jogo.quads), 300)
            w, h = self.app.overlay.w, self.app.overlay.h
            for _, q in self.jogo.quads:
                self.assertTrue(turns_right_way(q), q)
                for px, py in q:
                    self.assertTrue(-1 <= px <= w + 1 and -1 <= py <= h + 1, (px, py))

    def test_no_box_fica_apagado(self):
        def mais_forte():
            return max(c[3] for c, _ in self.jogo.quads[4:])
        self.publicar()
        self.jogo.render()
        na_pista = mais_forte()
        self.publicar(on_track=False)
        self.jogo.render()
        self.assertLess(mais_forte(), na_pista / 2)

    def test_apexview_fechado_no_meio(self):
        self.publicar()
        self.jogo.render()
        for _ in range(9):
            self.jogo.render(0.1)
        self.assertEqual(self.jogo.text("label")[0], "-0.32", "engasgo não apaga")
        self.jogo.render(0.2)
        self.assertEqual(self.jogo.text("label")[1], "esperando o ApexView no PC")
        self.assertEqual(len(self.jogo.quads), 3)
        self.publicar()
        self.jogo.render()
        self.assertEqual(self.jogo.text("label")[0], "-0.32")

    def test_botoes_so_com_o_carro_parado(self):
        self.jogo.render()
        self.assertEqual(self.jogo.visible("button"), [True, True])
        self.jogo.kmh = 80.0
        self.jogo.render()
        self.assertEqual(self.jogo.visible("button"), [False, False])

    def test_tamanho_muda_e_fica_para_a_proxima_sessao(self):
        menor, maior = self.app.overlay.buttons
        for _ in range(3):
            self.jogo.clicks[maior](0, 0)
        self.assertEqual(self.jogo.controls[self.app.overlay.window]["setSize"], (546, 169))
        self.abrir()
        self.assertEqual(self.app.overlay.scale, 130)
        for _ in range(30):
            self.jogo.clicks[self.app.overlay.buttons[0]](0, 0)
        self.assertEqual(self.app.overlay.scale, self.app.SCALE_MIN)

    def test_preferencias_do_content_manager(self):
        self.assertEqual((self.app.overlay.scale, self.app.overlay.background), (100, 70))
        casos = {"\ufeff[OVERLAY]\nSCALE=150 ; Tamanho\nBACKGROUND=0\n": (150, 0),
                 "[OVERLAY]\nSCALE=9999\nBACKGROUND=abc\n": (250, 70),
                 "lixo sem seção\n": (100, 70), "[OUTRA]\nX=1\n": (100, 70)}
        for texto, esperado in casos.items():
            with open(os.path.join(self.pasta, "settings.ini"), "w", encoding="utf-8") as f:
                f.write(texto)
            self.assertEqual(self.app.load_settings(), esperado, texto)

    def test_erro_vira_uma_linha_no_log_e_nao_uma_por_quadro(self):
        self.jogo.fail = RuntimeError("quebrou")
        for _ in range(5):
            self.jogo.render()
        self.assertEqual(len(self.jogo.logs), 2)
        self.assertIn("quebrou", self.jogo.logs[0])
        self.jogo.clicks[2 + 2](0, 0)       # botão depois do erro: nada acontece

    def test_nao_repete_chamada_a_toa(self):
        self.jogo.kmh = 200.0
        self.publicar()
        self.jogo.render()
        self.jogo.render()
        self.assertEqual([nome for nome, _, _ in self.jogo.sent], ["setBackgroundOpacity"])
        lista = self.app.overlay.batches
        self.jogo.render()
        self.assertIs(self.app.overlay.batches, lista, "refez o desenho sem novidade")

    def test_avisa_que_esta_na_tela(self):
        lado = GameApp()
        self.addCleanup(lado.close)
        self.assertFalse(lado.is_open())
        self.jogo.render()
        self.assertTrue(lado.is_open())

    def test_sem_memoria_compartilhada_o_app_abre_igual(self):
        with mock.patch.object(self.app.link, "_open", side_effect=PermissionError("negado")):
            self.app.acMain("x")
        self.jogo.render()
        self.assertIn("negado", self.jogo.logs[0])

    def test_mesmas_cores_do_dashboard(self):
        for cor, tema in ((self.app.GAS, T.CH_THROTTLE), (self.app.BRAKE, T.CH_BRAKE)):
            rgb = [int(tema[i:i + 2], 16) / 255 for i in (1, 3, 5)]
            np.testing.assert_allclose(cor, rgb, atol=0.01)


if __name__ == "__main__":
    unittest.main()
