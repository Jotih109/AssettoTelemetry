# -*- coding: utf-8 -*-
"""
Log em arquivo e crash guard dos quatro apps `.pyw`.

O caso que importa é o do `pythonw.exe`, em que `sys.stdout` e `sys.stderr` são
None: ele é simulado aqui e, no fim, rodado de verdade num processo à parte.
"""
import io
import logging
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from core import logging_setup as ls


class ComLog(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        self.addCleanup(ls.stop_app_logging)
        # A saída do próprio teste não interessa: fica num console de mentira
        self.saidas = sys.stdout, sys.stderr
        self.addCleanup(self._devolver)
        sys.stdout, sys.stderr = io.StringIO(), io.StringIO()

    def _devolver(self):
        ls.stop_app_logging()
        sys.stdout, sys.stderr = self.saidas

    def ligar(self, nome="app"):
        self.caminho = ls.start_app_logging(nome, log_dir=self.dir)
        return self.caminho

    def lido(self, sufixo=""):
        with open(self.caminho + sufixo, encoding="utf-8") as f:
            return f.read()


class TestArquivo(ComLog):
    def test_grava_no_arquivo_do_app(self):
        self.assertEqual(self.ligar("mapa"), os.path.join(self.dir, "mapa.log"))
        logging.getLogger("qualquer").warning("aviso com acento: ação")
        texto = self.lido()
        self.assertIn("mapa iniciado", texto)
        self.assertIn("WARNING", texto)
        self.assertIn("aviso com acento: ação", texto)

    def test_print_vai_para_o_console_e_para_o_log(self):
        console = sys.stdout
        self.ligar()
        print("[LapLibrary] Falha ao exportar", 42)
        print("sem quebra", end="")
        print(" no fim")
        self.assertIn("[LapLibrary] Falha ao exportar 42\n", console.getvalue())
        linhas = [l for l in self.lido().splitlines() if "INFO" in l]
        self.assertTrue(linhas[-2].endswith("[LapLibrary] Falha ao exportar 42"))
        self.assertTrue(linhas[-1].endswith("sem quebra no fim"))

    def test_sem_console_nao_ha_stream_handler(self):
        """pythonw: stdout e stderr são None, e o print não pode quebrar."""
        sys.stdout = sys.stderr = None
        self.ligar()
        tipos = [type(h) for h in ls._estado["handlers"]]
        self.assertEqual(tipos, [ls._ArquivoRotativo])
        print("dito no vazio")
        sys.stderr.write("erro no vazio\n")
        sys.stdout.flush()
        self.assertFalse(sys.stdout.isatty())
        self.assertIn("dito no vazio", self.lido())
        self.assertIn("erro no vazio", self.lido())

    def test_com_console_ha_os_dois(self):
        self.ligar()
        self.assertEqual(len(ls._estado["handlers"]), 2)

    def test_console_que_nao_sabe_o_caractere(self):
        """Emoji num console cp1252 derrubava o print — e quem o chamou."""
        cru = io.BytesIO()
        sys.stdout = io.TextIOWrapper(cru, encoding="cp1252")
        self.ligar()
        print("volta 🏁 fechada")
        sys.stdout.flush()
        self.assertIn(b"volta ? fechada", cru.getvalue())
        self.assertIn("volta 🏁 fechada", self.lido())

    def test_threads_nao_embaralham_as_linhas(self):
        self.ligar()

        def falar(letra):
            for _ in range(200):
                print(letra * 10, letra * 10)

        ts = [threading.Thread(target=falar, args=(c,)) for c in "ABCD"]
        [t.start() for t in ts]
        [t.join() for t in ts]
        faladas = [l.split("] ", 1)[1] for l in self.lido().splitlines()[1:]]
        self.assertEqual(len(faladas), 800)
        self.assertEqual(set(faladas), {f"{c * 10} {c * 10}" for c in "ABCD"})

    def test_ligar_de_novo_nao_duplica(self):
        self.ligar()
        self.ligar()
        print("uma vez")
        self.assertEqual(self.lido().count("uma vez"), 1)

    def test_desligar_devolve_tudo(self):
        antes = sys.stdout, sys.stderr, sys.excepthook, threading.excepthook
        self.ligar()
        ls.stop_app_logging()
        self.assertEqual((sys.stdout, sys.stderr, sys.excepthook,
                          threading.excepthook), antes)
        os.remove(self.caminho)         # solto: o Windows deixa apagar

    def test_pasta_impossivel_nao_derruba(self):
        ocupado = os.path.join(self.dir, "arquivo")
        open(ocupado, "w").close()
        self.assertIsNone(ls.start_app_logging("app", log_dir=ocupado))
        print("segue o jogo")
        self.assertIn("logs", ls.log_hint())

    def test_dica_e_curta(self):
        self.assertEqual(ls.log_hint(), os.path.join("telemetry_data", "logs"))
        self.assertEqual(ls.default_log_dir(),
                         os.path.join(ROOT, "telemetry_data", "logs"))
        self.ligar()
        self.assertEqual(ls.log_hint(), self.caminho)   # fora da pasta do app


class TestRotacao(ComLog):
    def setUp(self):
        super().setUp()
        original = ls.MAX_BYTES
        ls.MAX_BYTES = 2000
        self.addCleanup(setattr, ls, "MAX_BYTES", original)

    def test_gira_e_guarda_os_ultimos(self):
        self.ligar()
        for i in range(300):
            print(f"linha {i:04d}")
        self.assertEqual(sorted(os.listdir(self.dir)),
                         ["app.log", "app.log.1", "app.log.2", "app.log.3"])
        self.assertIn("linha 0299", self.lido())
        self.assertLessEqual(os.path.getsize(self.caminho), 2000)

    @unittest.skipUnless(os.name == "nt", "só o Windows trava arquivo aberto")
    def test_arquivo_preso_por_outra_janela(self):
        self.ligar()
        with open(self.caminho, encoding="utf-8"):
            for i in range(200):
                print(f"linha {i:04d}")
        texto = self.lido()
        for i in range(200):
            self.assertIn(f"linha {i:04d}", texto)
        self.assertEqual(os.listdir(self.dir), ["app.log"])


class TestCrashGuard(ComLog):
    def explodir(self, msg="quadro torto"):
        try:
            raise ValueError(msg)
        except ValueError:
            sys.excepthook(*sys.exc_info())

    def test_registra_o_traceback(self):
        self.ligar()
        self.explodir()
        texto = self.lido()
        self.assertIn("CRITICAL", texto)
        self.assertIn("ValueError: quadro torto", texto)
        self.assertIn("in explodir", texto)

    def test_erro_a_60_hz_nao_enche_o_disco(self):
        self.ligar()
        for i in range(1000):
            self.explodir()
        texto = self.lido()
        self.assertEqual(texto.count("Traceback"), 1)
        self.assertEqual(texto.count("já repetido"), 3)     # 10, 100, 1000

    def test_erro_em_thread(self):
        self.ligar()
        t = threading.Thread(target=lambda: 1 / 0, name="Motor")
        t.start()
        t.join()
        self.assertIn("na thread Motor", self.lido())
        self.assertIn("ZeroDivisionError", self.lido())

    def test_ctrl_c_continua_encerrando(self):
        self.ligar()
        chamados = []
        original = sys.__excepthook__
        sys.__excepthook__ = lambda *a: chamados.append(a[0])
        try:
            sys.excepthook(KeyboardInterrupt, KeyboardInterrupt(), None)
        finally:
            sys.__excepthook__ = original
        self.assertEqual(chamados, [KeyboardInterrupt])
        self.assertNotIn("CRITICAL", self.lido())

    def test_app_que_nao_abriu_avisa_quem_deu_dois_cliques(self):
        avisos = []
        caixa, err = ls._caixa_de_erro, sys.__stderr__
        ls._caixa_de_erro = lambda *a: avisos.append(a)
        sys.__stderr__ = None
        try:
            self.ligar("mapa")
            self.explodir("faltou o PyQt5")
        finally:
            ls._caixa_de_erro, sys.__stderr__ = caixa, err
        self.assertEqual(len(avisos), 1)
        self.assertIn("mapa não abriu", avisos[0][0])
        self.assertIn("faltou o PyQt5", avisos[0][1])

    def test_com_console_nao_abre_caixa(self):
        avisos = []
        caixa = ls._caixa_de_erro
        ls._caixa_de_erro = lambda *a: avisos.append(a)
        try:
            self.ligar()
            self.explodir()
        finally:
            ls._caixa_de_erro = caixa
        self.assertEqual(avisos, [])


class TestApps(unittest.TestCase):
    APPS = {"ApexView.pyw": "ApexView", "ApexView_POS.pyw": "ApexView_POS",
            "mapa.pyw": "mapa", "ajustar_voz.pyw": "ajustar_voz"}

    def test_os_quatro_ligam_o_log_antes_dos_imports_pesados(self):
        for arquivo, nome in self.APPS.items():
            with open(os.path.join(ROOT, arquivo), encoding="utf-8") as f:
                fonte = f.read()
            liga = fonte.find(f'start_app_logging("{nome}")')
            self.assertGreater(liga, 0, arquivo)
            self.assertLess(liga, fonte.find("from PyQt5"), arquivo)
            self.assertNotIn("sys.excepthook =", fonte, arquivo)
            self.assertNotIn("veja o console", fonte, arquivo)

    @unittest.skipUnless(os.name == "nt", "pythonw só existe no Windows")
    def test_no_pythonw_de_verdade(self):
        """Exceção num slot do Qt, sem console: vai para o log e o app segue."""
        pythonw = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
        if not os.path.exists(pythonw):
            self.skipTest("instalação sem pythonw.exe")
        pasta = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, pasta, ignore_errors=True)
        script = os.path.join(pasta, "app.pyw")
        with open(script, "w", encoding="utf-8") as f:
            f.write(
                "import sys\n"
                "sys.path.insert(0, sys.argv[1])\n"
                "from core.logging_setup import start_app_logging\n"
                "assert sys.stdout is None and sys.stderr is None\n"
                "start_app_logging('app', log_dir=sys.argv[2])\n"
                "from PyQt5.QtCore import QCoreApplication, QTimer\n"
                "app = QCoreApplication([])\n"
                "QTimer.singleShot(0, lambda: 1 / 0)\n"
                "QTimer.singleShot(50, lambda: print('continua vivo'))\n"
                "QTimer.singleShot(100, app.quit)\n"
                "sys.exit(app.exec_())\n")
        # DEVNULL daria um stdout ao pythonw; sem herdar nada ele fica None
        proc = subprocess.Popen([pythonw, script, ROOT, pasta], close_fds=True)
        try:
            self.assertEqual(proc.wait(timeout=60), 0)
        finally:
            if proc.poll() is None:
                proc.kill()
        with open(os.path.join(pasta, "app.log"), encoding="utf-8") as f:
            texto = f.read()
        self.assertIn("ZeroDivisionError", texto)
        self.assertIn("(o app continua rodando)", texto)
        self.assertIn("continua vivo", texto)


if __name__ == "__main__":
    unittest.main()
