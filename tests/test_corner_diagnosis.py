"""
tests/test_corner_diagnosis.py — Por que o tempo foi embora na curva
====================================================================

O piloto pediu: "quero saber por curva". Perdeu quanto, em qual, e POR QUÊ. Este
teste cobre a última parte, em duas camadas:

  * as regras: dada a medida da curva nas duas voltas, a causa certa sai em
    primeiro lugar, com o número e a ordem do que fazer;
  * as medidas: uma volta sintética em que o piloto comete UM erro de pedal na
    curva precisa sair diagnosticada com aquele erro, e só com ele.

    python tests/test_corner_diagnosis.py
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core import corner_analysis as ca
from core import corner_diagnosis as cd

LENGTH = 4000.0
CURVA = ca.Corner(index=4, name="Curva 4", start=0.25, end=0.30)    # 1000-1200 m


def passagem(**kw):
    base = dict(v_min=100.0, v_min_m=1100.0, braking_point_m=900.0,
                braking_speed=250.0, throttle_point_m=1130.0, exit_speed=150.0,
                brake_peak=0.95, brake_release_s=0.8, coast_s=0.1,
                throttle_lift=0.0, apex_gear=3, entry_time=0.0, exit_time=6.0)
    base.update(kw)
    return ca.CornerMetrics(corner=CURVA, **base)


def causas(volta, ref=None, **kw):
    cmp_ = ca.CornerComparison(corner=CURVA, lap=passagem(**volta),
                               ref=passagem(**(ref or {})), track_length=LENGTH)
    return cd.diagnose(cmp_, **kw)


class TestRegras(unittest.TestCase):

    def test_cada_erro_tem_a_sua_causa(self):
        """(o que mudou na volta, a causa, o que se ouve, o que fazer)"""
        casos = [
            (dict(braking_point_m=888.0), cd.BRAKE_EARLY,
             "freou 12 metros antes", "atrasa a freada uns 12 metros"),
            (dict(braking_point_m=915.0), cd.BRAKE_LATE,
             "freou 15 metros depois", "antecipa a freada uns 15 metros"),
            (dict(v_min=94.0), cd.VMIN,
             "passou 6 por hora mais devagar no ápice",
             "mais velocidade no ápice, tenta 100"),
            (dict(throttle_point_m=1155.0), cd.THROTTLE,
             "pé no fundo só 25 metros depois", "abre o gás mais cedo na saída"),
            (dict(brake_peak=0.70), cd.BRAKE_WEAK,
             "freou mais fraco", "pisa mais forte no começo da freada"),
            (dict(brake_release_s=0.2, v_min=98.5), cd.BRAKE_RELEASE,
             "soltou o freio de uma vez", "solta o freio aos poucos até o ápice"),
            (dict(coast_s=0.6), cd.COAST,
             "rolou 6 décimos sem pedal nenhum",
             "emenda o freio no gás, sem deixar rolar"),
            (dict(throttle_lift=0.5), cd.LIFT,
             "abriu o gás cedo e teve que tirar o pé",
             "espera o carro apontar pra abrir o gás"),
            (dict(apex_gear=2), cd.GEAR,
             "passou de 2ª onde a referência usa 3ª", "tenta a 3ª"),
            (dict(exit_speed=142.0), cd.EXIT,
             "saiu 8 por hora mais devagar",
             "prepara a saída, ela se paga na reta inteira"),
        ]
        for volta, chave, ouvido, ordem in casos:
            with self.subTest(chave):
                c = causas(volta)
                self.assertEqual([x.key for x in c], [chave])
                self.assertEqual(c[0].what, ouvido)
                self.assertEqual(c[0].fix, ordem)
                self.assertTrue(c[0].detail)

    def test_o_que_so_a_volta_inteira_conta(self):
        self.assertEqual(causas({}, flat_out=True)[0].key, cd.FLAT)
        self.assertEqual(causas({}, line_m=3.0)[0].key, cd.LINE)
        self.assertEqual(causas({}, line_m=1.0), [])

    def test_igual_a_referencia_nao_tem_causa(self):
        """Sem explicação medida, quem fala diz só o tempo. Nada é inventado."""
        self.assertEqual(causas({}), [])
        self.assertEqual(causas(dict(braking_point_m=895.0, v_min=99.0,
                                     throttle_point_m=1135.0)), [])

    def test_soltar_rapido_so_e_causa_se_o_carro_sentiu(self):
        """
        "Você tá soltando o freio muito rápido" — mas e aí? Se a curva não ficou
        mais lenta no meio nem atrasou o gás, não é isso que custou tempo.
        """
        self.assertEqual(causas(dict(brake_release_s=0.2)), [])
        # Mais rápido que a referência, mas ainda progressivo
        self.assertEqual(causas(dict(brake_release_s=0.5, v_min=98.5)), [])

    def test_a_freada_e_a_raiz(self):
        """Freou cedo, chegou devagar, demorou no gás: corrige-se a freada."""
        c = causas(dict(braking_point_m=875.0, v_min=97.0, throttle_point_m=1145.0))
        self.assertEqual(c[0].key, cd.BRAKE_EARLY)
        self.assertIn(cd.VMIN, [x.key for x in c])
        # O ápice pesa mais na conta, mas a freada explica boa parte: começa nela
        c = causas(dict(braking_point_m=888.0, v_min=94.0))
        self.assertLess(c[0].cost_s, c[1].cost_s)
        self.assertEqual([x.key for x in c], [cd.BRAKE_EARLY, cd.VMIN])
        # Mas 8 m de freada não explicam 15 km/h a menos no meio da curva
        c = causas(dict(braking_point_m=892.0, v_min=85.0))
        self.assertEqual([x.key for x in c], [cd.VMIN, cd.BRAKE_EARLY])

    def test_freada_dos_dois_lados_da_linha(self):
        c = causas(dict(braking_point_m=3990.0), dict(braking_point_m=10.0))
        self.assertEqual((c[0].key, round(c[0].value)), (cd.BRAKE_EARLY, 20))

    def test_melhor_passagem_antiga_sem_as_medidas_novas(self):
        """Alvo gravado sem pedal nem saída não derruba nem inventa causa."""
        vazio = dict(brake_peak=None, brake_release_s=None, coast_s=None,
                     throttle_lift=None, exit_speed=None, apex_gear=None,
                     braking_speed=None)
        self.assertEqual(causas(dict(coast_s=0.1), vazio), [])
        self.assertEqual(causas(dict(v_min=94.0), vazio)[0].key, cd.VMIN)
        self.assertEqual(cd.diagnose(ca.CornerComparison(
            corner=CURVA, lap=passagem(), ref=None)), [])

    def test_decimos(self):
        for s, dito in ((0.24, "2 décimos"), (0.1, "1 décimo"), (0.01, "quase nada"),
                        (0.96, "1,0 segundos"), (1.35, "1,4 segundos")):
            self.assertEqual(cd.tenths(s), dito)


def volta(*, freada=880.0, pico=0.95, soltura=(1000.0, 1090.0), gas=1110.0,
          tirada=False, vmin=100.0):
    """Uma volta em que só o que foi pedido muda na Curva 4."""
    dist = [i * 2.0 for i in range(2001)]
    vel, freio, acel, t, times = [], [], [], 0.0, []
    for d in dist:
        if d < freada:
            v, b, g = 250.0, 0.0, 1.0
        elif d < 1100.0:
            v = 250.0 - (250.0 - vmin) * (d - freada) / (1100.0 - freada)
            b = (pico if d < soltura[0]
                 else pico * max(0.0, 1.0 - (d - soltura[0]) / (soltura[1] - soltura[0])))
            g = 0.0
        else:
            v = min(250.0, vmin + (d - 1100.0) * 0.4)
            b, g = 0.0, 0.0 if d < gas else 1.0
            if tirada and 1150.0 <= d < 1170.0:
                g = 0.3
        vel.append(v), freio.append(b), acel.append(g), times.append(t)
        t += 2.0 / (v / 3.6)
    return {"distance": dist, "times": times, "speed": vel, "brake": freio,
            "gas": acel, "gear": [4] * len(dist)}


class TestMedidas(unittest.TestCase):

    def diagnostico(self, **erro):
        cmp_, = ca.compare_laps(volta(**erro), volta(), [CURVA], LENGTH)
        return cmp_, cd.diagnose(cmp_)

    def test_volta_igual_nao_acusa_nada(self):
        cmp_, c = self.diagnostico()
        self.assertEqual(c, [])
        self.assertAlmostEqual(cmp_.delta_time, 0.0, places=6)
        self.assertEqual(cmp_.lap.apex_gear, 3)

    def test_frear_cedo_custa_tempo_na_curva(self):
        """O tempo se perde na RETA: contado só da entrada, dava quase zero."""
        cmp_, c = self.diagnostico(freada=850.0)
        self.assertEqual(c[0].key, cd.BRAKE_EARLY)
        self.assertAlmostEqual(c[0].value, 30.0, delta=3.0)
        self.assertGreater(cmp_.delta_time, 0.08)

    def test_soltar_o_freio_de_uma_vez(self):
        cmp_, c = self.diagnostico(soltura=(1080.0, 1084.0), vmin=98.5)
        self.assertLess(cmp_.lap.brake_release_s, 0.3)
        self.assertGreater(cmp_.ref.brake_release_s, 0.9)
        self.assertEqual(c[0].key, cd.BRAKE_RELEASE)

    def test_rolar_sem_pedal(self):
        cmp_, c = self.diagnostico(soltura=(1000.0, 1050.0), gas=1118.0)
        self.assertGreater(cmp_.lap.coast_s, 1.0)
        self.assertEqual(c[0].key, cd.COAST)

    def test_abrir_o_gas_e_tirar_o_pe(self):
        cmp_, c = self.diagnostico(tirada=True)
        self.assertAlmostEqual(cmp_.lap.throttle_lift, 0.7, places=6)
        self.assertEqual(cmp_.ref.throttle_lift, 0.0)
        self.assertIn(cd.LIFT, [x.key for x in c])

    def test_freio_mais_fraco(self):
        cmp_, c = self.diagnostico(pico=0.6)
        self.assertAlmostEqual(cmp_.lap.brake_peak, 0.6, places=6)
        self.assertEqual(c[0].key, cd.BRAKE_WEAK)


if __name__ == "__main__":
    unittest.main(verbosity=2)
