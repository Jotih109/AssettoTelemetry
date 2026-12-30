# -*- coding: utf-8 -*-
"""
Pasta compartilhada de voltas e a regra que a sustenta: volta importada serve de
referência, mas não é do piloto.

Tudo em pastas temporárias. "Ana" e "Beto" são dois computadores: cada um tem o
seu catálogo, e só a pasta compartilhada é a mesma.
"""
import gzip
import importlib.machinery
import importlib.util
import json
import os
import shutil
import sys
import tempfile
import time
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import QApplication

from core import corner_analysis as ca
from core import lap_library as ll
from core.config import AppConfig
from core.corner_bests import CornerBest, CornerBestStore, map_signature
from core.lap_library import LapLibrary, RetentionPolicy
from core.shared_laps import SharedLaps
from ui import shared_laps as ui_shared

app = QApplication.instance() or QApplication([])


def carregar_mapa():
    """`mapa.pyw` não é importável por nome: a extensão não é .py."""
    caminho = os.path.join(ROOT, "mapa.pyw")
    loader = importlib.machinery.SourceFileLoader("mapa_module", caminho)
    spec = importlib.util.spec_from_loader(loader.name, loader)
    modulo = importlib.util.module_from_spec(spec)
    dont, sys.dont_write_bytecode = sys.dont_write_bytecode, True
    try:
        loader.exec_module(modulo)
    finally:
        sys.dont_write_bytecode = dont
    return modulo


PISTA, CARRO = "Interlagos", "Porsche Cup"


def telemetria(n=60, total=90.0):
    return {
        "times": [i * total / (n - 1) for i in range(n)],
        "distance": [i * 4309.0 / (n - 1) for i in range(n)],
        "speed": [150.0] * n, "gas": [0.9] * n, "brake": [0.0] * n,
        "gear": [4] * n, "rpm": [7000] * n,
    }


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="ac_shared_test_")
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.pasta = os.path.join(self.dir, "compartilhada")
        os.makedirs(self.pasta)

    def catalogo(self, nome, **retencao):
        return LapLibrary(os.path.join(self.dir, nome),
                          RetentionPolicy(**(retencao or {"enabled": False})))

    def salvar(self, lib, tempo, numero=1, **kw):
        kw.setdefault("telemetry", telemetria())
        return lib.save_lap(PISTA, CARRO, lap_time_str=tempo, full_lap=True,
                            sector_times_ms=[30000, 30000, 30000],
                            lap_number=numero, **kw)

    def pacote(self, nome="volta.apex", metadata=None, **telemetry):
        """Um .apex escrito à mão, como se viesse de outro programa."""
        dados = {"metadata": {"track": PISTA, "car": CARRO, "lap_time_str": "1:20.000",
                              "timestamp": "2026-01-02T10:00:00", "lap_number": 3,
                              "full_lap": True, "valid": True, **(metadata or {})},
                 "telemetry": {**telemetria(), **telemetry}}
        caminho = os.path.join(self.pasta, nome)
        with gzip.open(caminho, "wt", encoding="utf-8") as f:
            json.dump(dados, f)
        return caminho

    @staticmethod
    def sincronizar(shared):
        vindas = []
        while True:
            lote = shared.collect()
            if not lote:
                return vindas
            vindas += shared.commit(lote)


class TestImportadaNaoEMinha(Base):
    def setUp(self):
        super().setUp()
        self.lib = self.catalogo("ana")
        self.minha = self.salvar(self.lib, "1:32.000")
        self.dele = self.lib.import_lap_file(self.pacote())

    def test_nao_vira_personal_best(self):
        self.assertEqual(self.lib.personal_best(PISTA, CARRO).lap_id, self.minha.lap_id)
        self.assertEqual(self.lib.catalog()[0]["best"].lap_id, self.minha.lap_id)

    def test_so_importadas_nao_ha_recorde(self):
        self.lib.delete(PISTA, CARRO, self.minha.lap_id)
        self.assertIsNone(self.lib.personal_best(PISTA, CARRO))
        self.assertIsNone(self.lib.catalog()[0]["best"])
        # A sessão é dele: o melhor tempo dela é o de quem a fez
        self.assertEqual(self.lib.sessions(PISTA, CARRO)[0]["best"].lap_id, self.dele.lap_id)

    def test_continua_servindo_de_referencia(self):
        self.assertTrue(self.dele.is_reference_material)
        self.assertIn(self.dele.lap_id, [r.lap_id for r in self.lib.records(
            PISTA, CARRO, only_full=True, only_valid=True)])

    def test_nao_toma_vaga_na_retencao(self):
        lib = self.catalogo("cheio", enabled=True, keep_best=1, keep_recent=2)
        minhas = [self.salvar(lib, f"1:3{i}.000", i + 1).lap_id for i in range(3)]
        # Chegam depois das minhas e são todas mais rápidas: disputariam as duas vagas
        for i in range(4):
            lib.import_lap_file(self.pacote(f"{i}.apex", {"lap_number": i + 1}))
        minhas.append(self.salvar(lib, "1:33.000", 4).lap_id)
        restaram = [r.lap_id for r in lib.records(PISTA, CARRO) if not r.imported]
        # A mais rápida e as duas últimas, como se as importadas não existissem
        self.assertEqual(sorted(restaram), sorted([minhas[0], minhas[2], minhas[3]]))

    def test_coach_nao_aprende_com_ela(self):
        curvas = [ca.Corner(index=1, name="C1", start=0.2, end=0.3)]
        _, vistas, lidas = CornerBestStore(self.lib).bootstrap(PISTA, CARRO, curvas, 4309.0)
        self.assertEqual((lidas, vistas), (1, [self.minha.lap_id]))

    def test_curva_ja_aprendida_com_importada_sai(self):
        """Arquivo gravado antes desta regra existir."""
        store = CornerBestStore(self.lib)
        curvas = [ca.Corner(index=i, name=f"C{i}", start=i / 10, end=i / 10 + 0.05)
                  for i in (1, 2)]
        assinatura = map_signature(curvas, "manual")
        store.save(PISTA, CARRO, assinatura, {
            1: CornerBest(index=1, section_s=5.0, lap_id=self.minha.lap_id),
            2: CornerBest(index=2, section_s=1.0, lap_id=self.dele.lap_id),
        }, [self.minha.lap_id, self.dele.lap_id])
        bests, vistas = store.load(PISTA, CARRO, assinatura)
        self.assertEqual(list(bests), [1])
        self.assertEqual(vistas, [], "as voltas do piloto precisam ser relidas")


class TestPacoteDeFora(Base):
    """Quem escreveu o arquivo foi outra pessoa: ele pode trazer qualquer coisa."""

    def importar(self, *args, **kw):
        return self.catalogo("x").import_lap_file(self.pacote(*args, **kw))

    def test_metadados_impossiveis_sao_recusados(self):
        for ruim in ({"lap_number": "sete"}, {"sector_times_ms": ["a", 1, 2]},
                     {"sector_times_ms": 5}, {"lap_number": float("inf")}):
            self.assertIsNone(self.importar(metadata=ruim), ruim)

    def test_canal_que_nao_da_para_desenhar_fica_de_fora(self):
        rec = self.importar(speed=["rápido"] * 60, gas=[0.5] * 10,
                            brake=[float("nan")] * 60)
        self.assertIsNotNone(rec)
        self.assertFalse({"speed", "gas", "brake"} & set(rec.channels))
        self.assertIn("distance", rec.channels)

    def test_tempo_ilegivel_recusa(self):
        self.assertIsNone(self.importar(times=["x"] * 60))

    def test_nome_do_piloto_e_limpo(self):
        rec = self.importar(metadata={"driver": "<b>Ana</b>\n" + "x" * 90})
        self.assertNotIn("<", rec.driver)
        self.assertNotIn("\n", rec.driver)
        self.assertLessEqual(len(rec.driver), ll.MAX_DRIVER_NAME)
        self.assertIn(f"[{rec.driver}]", rec.label())

    def test_arquivo_que_abre_grande_demais(self):
        caminho = self.pacote()
        with mock.patch.object(ll, "MAX_PACKAGE_JSON_BYTES", 500):
            self.assertIsNone(ll.read_lap_package(caminho))
        with mock.patch.object(ll, "MAX_PACKAGE_BYTES", 50):
            self.assertIsNone(ll.read_lap_package(caminho))
        self.assertIsNotNone(ll.read_lap_package(caminho))


class TestPasta(Base):
    def setUp(self):
        super().setUp()
        self.lib_ana, self.lib_beto = self.catalogo("ana"), self.catalogo("beto")
        self.ana = SharedLaps(self.lib_ana, self.pasta, "Ana")
        self.beto = SharedLaps(self.lib_beto, self.pasta, "Beto")

    def test_volta_vai_de_um_para_o_outro_com_o_nome(self):
        rec = self.salvar(self.lib_ana, "1:31.000")
        self.assertTrue(self.ana.publish(PISTA, CARRO, rec))
        vindas = self.sincronizar(self.beto)
        self.assertEqual([(r.driver, r.lap_time_str, r.imported) for r in vindas],
                         [("Ana", "1:31.000", True)])
        self.assertIn("[Ana]", vindas[0].label())
        self.assertEqual(self.lib_beto.load_telemetry(PISTA, CARRO, vindas[0])["distance"],
                         self.lib_ana.load_telemetry(PISTA, CARRO, rec)["distance"])
        # O nome vai no pacote, não no catálogo de quem deu a volta
        self.assertEqual(self.lib_ana.records(PISTA, CARRO, reload=True)[0].driver, "")

    def test_nao_importa_duas_vezes_nem_a_propria(self):
        rec = self.salvar(self.lib_ana, "1:31.000")
        origem = self.ana.publish(PISTA, CARRO, rec)
        self.assertEqual(self.sincronizar(self.ana), [])
        self.assertEqual(len(self.sincronizar(self.beto)), 1)
        shutil.copy(origem, os.path.join(self.pasta, "copia.apex"))
        for shared in (self.beto, SharedLaps(self.lib_beto, self.pasta)):
            self.assertEqual(self.sincronizar(shared), [])
        self.assertEqual(len(self.lib_beto.records(PISTA, CARRO, reload=True)), 1)

    def test_volta_apagada_nao_volta(self):
        self.pacote()
        rec, = self.sincronizar(self.beto)
        self.lib_beto.delete(PISTA, CARRO, rec.lap_id)
        os.utime(os.path.join(self.pasta, "volta.apex"))     # o Drive mexeu na data
        self.assertEqual(self.sincronizar(SharedLaps(self.lib_beto, self.pasta)), [])

    def test_a_propria_apagada_tambem_nao_volta(self):
        rec = self.salvar(self.lib_ana, "1:31.000")
        self.ana.publish(PISTA, CARRO, rec)
        self.lib_ana.delete(PISTA, CARRO, rec.lap_id)
        self.assertEqual(self.sincronizar(SharedLaps(self.lib_ana, self.pasta, "Ana")), [])

    def test_ja_importada_a_mao(self):
        self.lib_beto.import_lap_file(self.pacote())
        self.assertEqual(self.sincronizar(self.beto), [])
        self.assertEqual(len(self.lib_beto.records(PISTA, CARRO)), 1)

    def test_duas_janelas_acham_o_mesmo_arquivo(self):
        """Dashboard e análise são processos separados, com índices separados."""
        self.pacote()
        outra_lib = self.catalogo("beto")
        self.assertEqual(self.lib_beto.records(PISTA, CARRO), [])
        self.assertEqual(outra_lib.records(PISTA, CARRO), [])
        a, b = SharedLaps(self.lib_beto, self.pasta), SharedLaps(outra_lib, self.pasta)
        lote_a, lote_b = a.collect(), b.collect()
        a.commit(lote_a)
        b.commit(lote_b)
        self.assertEqual(len(self.catalogo("beto").records(PISTA, CARRO)), 1)

    def test_arquivos_ruins_sao_ignorados_e_nao_sao_tocados(self):
        ruins = {"texto.apex": b"nao sou uma volta", "metade.apex": b"\x1f\x8b\x08\x00abc",
                 "lista.apex": b"[1, 2]", "vazio.apex": b"",
                 "sem_pista.apex": b'{"metadata": {}, "telemetry": {"times": [1,2,3,4,5]}}'}
        for nome, conteudo in ruins.items():
            with open(os.path.join(self.pasta, nome), "wb") as f:
                f.write(conteudo)
        self.pacote("boa.apex")
        self.assertEqual(len(self.sincronizar(self.beto)), 1)
        for nome, conteudo in ruins.items():
            with open(os.path.join(self.pasta, nome), "rb") as f:
                self.assertEqual(f.read(), conteudo)
        # Terminou de baixar: agora vale
        self.pacote("metade.apex", {"lap_number": 9})
        self.assertEqual([r.lap_number for r in self.sincronizar(self.beto)], [9])

    def test_arquivo_parado_nao_e_reaberto(self):
        self.pacote()
        self.sincronizar(self.beto)
        with mock.patch("core.shared_laps.read_lap_package") as leitura:
            SharedLaps(self.lib_beto, self.pasta).collect()
        leitura.assert_not_called()

    def test_subpasta_sim_oculto_e_outros_formatos_nao(self):
        os.makedirs(os.path.join(self.pasta, "spa"))
        self.pacote("spa/a.apex", {"lap_number": 1})
        self.pacote(".b.apex", {"lap_number": 2})
        self.pacote("c.json.gz", {"lap_number": 4})
        self.assertEqual([r.lap_number for r in self.sincronizar(self.beto)], [1])

    def test_muitas_voltas_em_lotes(self):
        for i in range(9):
            self.pacote(f"{i}.apex", {"lap_number": i + 1})
        self.assertLessEqual(len(self.beto.collect(limit=4)), 4)
        self.assertEqual(len(self.sincronizar(SharedLaps(self.lib_beto, self.pasta))), 9)

    def test_recorde_troca_o_proprio_arquivo(self):
        a = self.ana.publish(PISTA, CARRO, self.salvar(self.lib_ana, "1:31.000", 1), best=True)
        b = self.ana.publish(PISTA, CARRO, self.salvar(self.lib_ana, "1:30.000", 2), best=True)
        self.assertEqual(a, b)
        self.assertEqual(os.listdir(self.pasta), [os.path.basename(a)])
        self.assertEqual([r.lap_time_str for r in self.sincronizar(self.beto)], ["1:30.000"])

    def test_nao_sobrescreve_arquivo_de_xara(self):
        outra_ana = SharedLaps(self.lib_beto, self.pasta, "Ana")
        a = self.ana.publish(PISTA, CARRO, self.salvar(self.lib_ana, "1:31.000"), best=True)
        b = outra_ana.publish(PISTA, CARRO, self.salvar(self.lib_beto, "1:33.000"), best=True)
        self.assertNotEqual(a, b)
        self.assertEqual(ll.read_lap_package(a)["metadata"]["lap_time_str"], "1:31.000")

    def test_quando_nao_publica(self):
        rec = self.salvar(self.lib_ana, "1:31.000")
        self.assertEqual(SharedLaps(self.lib_ana, self.pasta, "").publish(PISTA, CARRO, rec), "")
        sumida = os.path.join(self.dir, "disco-desligado")
        self.assertEqual(SharedLaps(self.lib_ana, sumida, "Ana").publish(PISTA, CARRO, rec), "")
        self.assertFalse(os.path.exists(sumida), "não se cria a pasta dos outros")
        self.pacote()
        dele, = self.sincronizar(self.ana)
        self.assertEqual(self.ana.publish(PISTA, CARRO, dele), "", "volta de outro")

    def test_desligada(self):
        for pasta in ("", "   ", os.path.join(self.dir, "nao-existe")):
            self.assertEqual(SharedLaps(self.lib_ana, pasta).collect(), [])


class TestSincronizacaoNaTela(Base):
    def setUp(self):
        super().setUp()
        self.lib = self.catalogo("ana")
        self.config = AppConfig(os.path.join(self.dir, "config.json"))
        self.parado = True

    def sync(self, **config):
        self.config.update({"shared_laps_dir": self.pasta, **config})
        s = ui_shared.SharedLapsSync(self.lib, self.config, idle=lambda: self.parado)
        self.chegaram = []
        s.sig_imported.connect(self.chegaram.extend)
        self.addCleanup(s.close)
        return s

    def esperar(self, condicao, prazo=5.0):
        limite = time.monotonic() + prazo
        while not condicao() and time.monotonic() < limite:
            app.processEvents()
            time.sleep(0.005)
        return condicao()

    def test_traz_tudo_e_avisa(self):
        for i in range(6):
            self.pacote(f"{i}.apex", {"lap_number": i + 1, "driver": "Beto"})
        self.sync().check_now()
        self.assertTrue(self.esperar(lambda: len(self.chegaram) == 6), len(self.chegaram))
        self.assertIn("Beto", ui_shared.describe(self.chegaram))

    def test_com_o_carro_na_pista_nada_acontece(self):
        self.pacote()
        self.parado = False
        s = self.sync()
        s.check_now()
        self.assertIsNone(s._thread)
        # Saiu para a pista enquanto a pasta era lida: espera a próxima parada
        self.parado = True
        s.check_now()
        self.parado = False
        self.assertTrue(self.esperar(lambda: s._waiting))
        self.assertEqual(self.lib.records(PISTA, CARRO), [])
        self.parado = True
        s.check_now()
        self.assertTrue(self.esperar(lambda: self.chegaram))

    def test_recorde_so_e_publicado_se_pedido(self):
        rec = self.salvar(self.lib, "1:31.000")
        s = self.sync(driver_name="Ana")
        s.queue_best(PISTA, CARRO, rec)
        s.close()
        self.assertEqual(os.listdir(self.pasta), [])
        s = self.sync(driver_name="Ana", shared_publish_best=True)
        s.queue_best(PISTA, CARRO, rec)
        s.close()       # fechar o app sem ter parado no box também publica
        self.assertEqual(len(os.listdir(self.pasta)), 1)

    def test_sem_pasta_nao_ha_thread(self):
        s = self.sync(shared_laps_dir="")
        s.check_now()
        self.assertIsNone(s._thread)

    def test_dialogo(self):
        d = ui_shared.SharedLapsDialog(self.config)
        self.assertFalse(d.chk_publish.isEnabled())
        d.txt_folder.setText(self.pasta)
        self.assertFalse(d.chk_publish.isEnabled(), "sem nome não se publica")
        d.txt_driver.setText("Ana")
        self.assertTrue(d.chk_publish.isEnabled())
        d.chk_publish.setChecked(True)
        d.accept()
        lido = AppConfig(self.config.path)
        self.assertEqual((lido.get("shared_laps_dir"), lido.get("driver_name"),
                          lido.get("shared_publish_best")), (self.pasta, "Ana", True))
        d = ui_shared.SharedLapsDialog(self.config)
        d.txt_folder.clear()
        d.accept()
        self.assertFalse(self.config.get("shared_publish_best"))

    def test_publicar_pela_tela(self):
        s = self.sync(driver_name="Ana")
        minha = self.salvar(self.lib, "1:31.000")
        dele = self.lib.import_lap_file(self.pacote())
        self.assertIn("1 volta", s.publish_now([(PISTA, CARRO, minha), (PISTA, CARRO, dele)]))
        self.assertIn("suas", s.publish_now([(PISTA, CARRO, dele)]))
        self.config.set("shared_laps_dir", os.path.join(self.dir, "sumiu"))
        self.assertIn("não está acessível", s.publish_now([(PISTA, CARRO, minha)]))


class TestJanelas(Base):
    """As duas telas de análise recebem as voltas sem perder o que está aberto."""

    def setUp(self):
        super().setUp()
        self.lib = self.catalogo("ana")
        self.minha = self.salvar(self.lib, "1:32.000")
        self.config = AppConfig(os.path.join(self.dir, "config.json"))
        self.config.set("shared_laps_dir", self.pasta)

    def abrir(self, modulo, classe):
        with mock.patch.object(modulo, "get_config", lambda: self.config):
            win = getattr(modulo, classe)(self.lib)
        self.addCleanup(win.close)
        return win

    def folhas(self, win):
        """`{lap_id: item}` da árvore."""
        out, pilha = {}, [win.tree.topLevelItem(i)
                          for i in range(win.tree.topLevelItemCount())]
        while pilha:
            item = pilha.pop()
            pilha.extend(item.child(i) for i in range(item.childCount()))
            if item.data(0, Qt.UserRole):
                out[item.data(0, Qt.UserRole)[2]] = item
        return out

    def esperar_voltas(self, win, n):
        limite = time.monotonic() + 5
        while len(self.folhas(win)) < n and time.monotonic() < limite:
            app.processEvents()
            time.sleep(0.005)
        self.assertEqual(len(self.folhas(win)), n)

    def test_analise(self):
        mapa = carregar_mapa()
        win = self.abrir(mapa, "LapAnalysisWindow")
        self.folhas(win)[self.minha.lap_id].setSelected(True)
        self.pacote(metadata={"driver": "Beto"})
        win.on_refresh_clicked()
        self.esperar_voltas(win, 2)
        self.assertEqual([r.lap_id for _, _, r in win._selected_records()],
                         [self.minha.lap_id])
        self.assertIn("Beto", win.lbl_status.text())
        dele = next(r for r in self.lib.records(PISTA, CARRO) if r.imported)
        self.assertIn("[Beto]", self.folhas(win)[dele.lap_id].text(0))
        self.assertEqual(win.tree.topLevelItem(0).text(1), "1:32.000",
                         "o recorde da pista é o do piloto")

    def test_atualizar_enxerga_o_que_outro_programa_gravou(self):
        win = self.abrir(carregar_mapa(), "LapAnalysisWindow")
        self.salvar(self.catalogo("ana"), "1:31.500", 2)     # o dashboard
        win.on_refresh_clicked()
        self.assertEqual(len(self.folhas(win)), 2)

    def test_estudio(self):
        from ui import telemetry_studio as ts
        win = self.abrir(ts, "TelemetryStudioWindow")
        win.load_lap(PISTA, CARRO, self.minha)
        self.pacote(metadata={"driver": "Beto"})
        win._on_refresh_clicked()
        self.esperar_voltas(win, 2)
        self.assertEqual(win.current_rec.lap_id, self.minha.lap_id)
        estrelas = [i.text(0) for i in self.folhas(win).values() if "★" in i.text(0)]
        self.assertEqual(len(estrelas), 1)
        self.assertNotIn("Beto", estrelas[0])
        win.load_lap(PISTA, CARRO, self.minha)
        opcoes = [win.combo_ref.itemText(i) for i in range(win.combo_ref.count())]
        self.assertTrue(any("[Beto]" in t for t in opcoes), opcoes)


class TestConfigEntreProcessos(Base):
    def test_uma_janela_nao_desfaz_a_outra(self):
        """O dashboard aberto gravava por cima do que se escolhia na análise."""
        caminho = os.path.join(self.dir, "config.json")
        dashboard, analise = AppConfig(caminho), AppConfig(caminho)
        analise.set("shared_laps_dir", self.pasta)
        dashboard.set("reference_kind", "pb")
        lido = AppConfig(caminho)
        self.assertEqual(lido.get("shared_laps_dir"), self.pasta)
        self.assertEqual(lido.get("reference_kind"), "pb")
        # E a última escolha de uma mesma chave vale, venha de onde vier
        analise.set("reference_kind", "ideal")
        dashboard.set("voice_enabled", False)
        self.assertEqual(AppConfig(caminho).get("reference_kind"), "ideal")


if __name__ == "__main__":
    unittest.main()
