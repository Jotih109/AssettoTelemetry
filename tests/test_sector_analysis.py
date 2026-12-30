# -*- coding: utf-8 -*-
"""
Limites, tempos e velocidades de setores e mini-setores.

O caso normal (volta inteira, canal `sector` gravado) sempre funcionou; o que
está aqui é o resto: volta sem o canal, pista de setores desiguais e gravação
que termina no meio.
"""
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from core.sector_analysis import (analyze_sectors_and_micro,
                                  detect_sector_boundaries, get_micro_sector_at)

L = 4000.0
V = 50.0        # m/s (180 km/h)


def volta(ate=L, v=V, passo=5.0, sector=None, de=0.0):
    """Volta a velocidade constante, de `de` até `ate` metros."""
    dist = [de + i * passo for i in range(int((ate - de) / passo) + 1)]
    tel = {"distance": dist,
           "times": [(d - de) / v for d in dist],
           "speed": [v * 3.6] * len(dist)}
    if sector:
        s1, s2 = sector
        tel["sector"] = [0 if d < s1 else 1 if d < s2 else 2 for d in dist]
    return tel


class TestLimites(unittest.TestCase):
    def test_canal_do_simulador_manda(self):
        tel = volta(sector=(1200.0, 2900.0))
        # Os tempos oficiais discordam de propósito
        self.assertEqual(detect_sector_boundaries(tel, L, [30000, 20000, 30000]),
                         (1200.0, 2900.0))

    def test_tempos_oficiais_quando_falta_o_canal(self):
        # 20 s e 35 s a 50 m/s
        self.assertEqual(detect_sector_boundaries(volta(), L, [20000, 35000, 25000]),
                         (1000.0, 2750.0))

    def test_sem_nada_divide_em_tres(self):
        s1, s2 = detect_sector_boundaries(volta(), L)
        self.assertAlmostEqual(s1, L / 3, delta=0.1)
        self.assertAlmostEqual(s2, 2 * L / 3, delta=0.1)

    def test_s2_nunca_vem_antes_do_s1(self):
        """S1 até 75% da pista: o "2/3" do S2 caía antes dele."""
        tel = volta(ate=3500.0, sector=(3000.0, 9999.0))   # nunca chega ao S3
        s1, s2 = detect_sector_boundaries(tel, L)
        self.assertEqual(s1, 3000.0)
        self.assertGreater(s2, s1)
        self.assertLess(s2, L)

    def test_s1_perdido_fica_antes_do_s2(self):
        """A gravação começou já no setor 2: só a segunda fronteira é conhecida."""
        tel = volta(de=600.0, sector=(500.0, 1000.0))
        s1, s2 = detect_sector_boundaries(tel, L)
        self.assertEqual(s2, 1000.0)
        self.assertTrue(0.0 < s1 < s2, (s1, s2))

    def test_ordem_em_qualquer_combinacao(self):
        for s1_ms in (0, 1000, 20000, 45000, 63000, 70000, 79000):
            for s2_ms in (0, 100, 10000, 30000, 70000):
                s1, s2 = detect_sector_boundaries(volta(), L, [s1_ms, s2_ms, 1])
                self.assertTrue(0.0 < s1 < s2 < L, (s1_ms, s2_ms, s1, s2))


class TestAnalise(unittest.TestCase):
    def test_usa_os_tempos_oficiais(self):
        a = analyze_sectors_and_micro(volta(), sector_times_ms=[20000, 35000, 25000],
                                      track_length=L)
        self.assertEqual([round(s.time_s, 3) for s in a.sectors], [20.0, 35.0, 25.0])
        self.assertEqual(len(a.micro_sectors), 24)
        self.assertAlmostEqual(sum(m.time_s for m in a.micro_sectors), 80.0, places=3)
        for m in a.micro_sectors:
            self.assertAlmostEqual(m.avg_speed, 180.0, places=2)

    def test_volta_incompleta_nao_encolhe_a_pista(self):
        a = analyze_sectors_and_micro(volta(ate=3000.0), volta(), track_length=L)
        self.assertEqual(a.track_length, L)
        self.assertEqual(a.sectors[2].end_m, L)

    def test_trecho_nao_percorrido_fica_sem_tempo(self):
        a = analyze_sectors_and_micro(volta(ate=3000.0), volta(), track_length=L)
        s3 = a.sectors[2]
        self.assertEqual((s3.time_s, s3.delta_s, s3.status), (0.0, None, "neutral"))
        self.assertEqual(s3.formatted_time, "--.---")
        ultimo = a.micro_sectors[-1]
        self.assertEqual((ultimo.time_s, ultimo.delta_s, ultimo.avg_speed),
                         (0.0, None, 0.0))
        self.assertIsNotNone(ultimo.ref_time_s, "a referência passou ali")
        # O problema de origem: comprimento dividido por 0,001 s
        self.assertLess(max(m.avg_speed for m in a.micro_sectors), 200.0)
        # Dois setores não são uma volta: nada de ideal nem de delta total
        self.assertEqual((a.theoretical_best_s, a.ideal_gain_s), (0.0, 0.0))
        self.assertIsNone(a.total_delta_s)

    def test_ultima_amostra_antes_da_linha(self):
        """A 60 Hz a gravação para alguns metros antes: o setor continua valendo."""
        a = analyze_sectors_and_micro(volta(ate=3970.0), volta(), track_length=L)
        self.assertGreater(a.sectors[2].time_s, 0.0)
        self.assertAlmostEqual(a.micro_sectors[-1].avg_speed, 180.0, places=2)

    def test_carro_parado_nao_divide_por_zero(self):
        tel = volta()
        tel["times"] = [0.0] * len(tel["times"])
        a = analyze_sectors_and_micro(tel, track_length=L)
        self.assertEqual({m.avg_speed for m in a.micro_sectors}, {0.0})

    def test_delta_e_cor_contra_a_referencia(self):
        a = analyze_sectors_and_micro(volta(v=51.0), volta(), track_length=L)
        self.assertTrue(all(s.delta_s < 0 and s.status == "green" for s in a.sectors))
        self.assertAlmostEqual(a.total_delta_s, L / 51.0 - L / 50.0, places=3)
        a = analyze_sectors_and_micro(volta(v=49.0), volta(), track_length=L)
        self.assertTrue(all(s.status == "yellow" for s in a.sectors))

    def test_setor_melhor_da_vida_fica_roxo(self):
        a = analyze_sectors_and_micro(volta(), volta(v=49.0), track_length=L,
                                      best_sector_times_s=[99.0, 1.0, 1.0])
        self.assertEqual([s.status for s in a.sectors], ["purple", "green", "green"])

    def test_volta_vazia(self):
        self.assertEqual(analyze_sectors_and_micro({}).sectors, [])
        self.assertEqual(get_micro_sector_at(analyze_sectors_and_micro({}), 10.0),
                         (-1, None))

    def test_localiza_o_mini_setor(self):
        a = analyze_sectors_and_micro(volta(), track_length=L)
        for m in a.micro_sectors:
            i, achado = get_micro_sector_at(a, (m.start_m + m.end_m) / 2.0)
            self.assertEqual((i, achado.index), (m.index, m.index))


if __name__ == "__main__":
    unittest.main()
