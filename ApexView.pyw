"""
ApexView.pyw — Ponto de entrada do Dashboard de Telemetria do Assetto Corsa
===========================================================================
Fluxo de inicialização:
  1. AssettoCorsaTelemetryProvider — Abre a memória compartilhada do AC
  2. TelemetryEngine               — Thread a 60 Hz que chama get_state() e emite sinais Qt
  3. DashboardMainWindow           — Interface gráfica que reage aos sinais da Engine

NÃO É PRECISO CONFIGURAR NADA NO JOGO.
O Assetto Corsa 1 publica a telemetria automaticamente em memória
compartilhada (acpmf_physics / acpmf_graphics / acpmf_static). Basta abrir
o jogo e entrar na pista — o dashboard conecta sozinho e reconecta sozinho
se você sair para o menu ou fechar/reabrir o jogo.
"""

import argparse
import os
import sys

from core.logging_setup import start_app_logging

if __name__ == "__main__":
    # Antes dos imports pesados: no pythonw, se faltar o PyQt5, é o log (e uma
    # caixa de aviso) que diz por que a janela não abriu.
    start_app_logging("ApexView")

from PyQt5.QtWidgets import QApplication

from providers.assettocorsa import AssettoCorsaTelemetryProvider
from providers.mock import MockTelemetryProvider
from core.engine import TelemetryEngine
from core.config import get_config
from ui.main_window import DashboardMainWindow


# --------------------------------------------------------------------------
# Modo simulação
# --------------------------------------------------------------------------
# O MockTelemetryProvider gera telemetria interna, para testar a interface e a
# lógica de setores/deltas/gráficos numa máquina sem o Assetto Corsa instalado.
#
# Antes era preciso EDITAR ESTA LINHA para ligá-lo. Agora, em ordem de
# precedência:
#     python ApexView.pyw --mock    (ou --no-mock, para forçar o jogo real)
#     APEXVIEW_MOCK=1 python ApexView.pyw
#     "mock_mode": true             no config.json
def _resolve_mock_mode(argv=None) -> bool:
    parser = argparse.ArgumentParser(
        prog="ApexView.pyw", add_help=True,
        description="ApexView — dashboard de telemetria para Assetto Corsa")
    grupo = parser.add_mutually_exclusive_group()
    grupo.add_argument("--mock", dest="mock", action="store_true", default=None,
                       help="usa o simulador interno, sem o jogo aberto")
    grupo.add_argument("--no-mock", dest="mock", action="store_false",
                       help="força o provider real, ignorando o config.json")
    args, _desconhecidos = parser.parse_known_args(argv)

    if args.mock is not None:
        return args.mock
    env = os.environ.get("APEXVIEW_MOCK", "").strip().lower()
    if env:
        return env not in ("0", "false", "no", "nao", "não", "")
    return bool(get_config().get("mock_mode"))


def main():
    app = QApplication(sys.argv)

    if _resolve_mock_mode():
        print("[*] Modo simulação ativo — telemetria interna (sem o AC).")
        provider = MockTelemetryProvider()
    else:
        print("[*] Aguardando o Assetto Corsa... (nada a configurar no jogo)")
        provider = AssettoCorsaTelemetryProvider()

    # Injeta o provider na Engine central (60 Hz)
    engine = TelemetryEngine(provider=provider, hz=60)

    # Passa a Engine para a Interface Gráfica
    window = DashboardMainWindow(engine)
    window.show()

    sys.exit(app.exec_())


if __name__ == '__main__':
    main()
