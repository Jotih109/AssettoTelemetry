"""
run_tests.py — Roda a suíte inteira e devolve um código de saída honesto
========================================================================

    python run_tests.py              # tudo
    python run_tests.py -k corner    # só os arquivos cujo nome casa
    python run_tests.py -v           # mostra a saída de cada teste
    python run_tests.py -j 1         # um arquivo por vez (o padrão é em paralelo)
    python run_tests.py --list       # só lista o que seria rodado
    python run_tests.py --sintaxe    # só confere a sintaxe de todo .py e .pyw

Por que um runner próprio, e não `pytest` ou `unittest discover`:

* `unittest discover` não enxerga esta pasta — `tests/` não é um pacote, e
  transformá-la em um faria os testes em formato de script (a maioria daqui)
  rodarem na hora do import, fora de qualquer controle.
* Cada arquivo de `tests/` já é um programa completo: roda sozinho, imprime o
  próprio placar e termina com código 0 ou 1. Isso é bom — dá para depurar um
  teste rodando só ele. O que faltava era alguém somar os placares.

Então este runner executa cada arquivo em um processo separado e junta o
resultado. Processo separado também isola o Qt: uma janela que trave ou um
`QApplication` já criado não contamina os arquivos seguintes.

O Qt roda em modo `offscreen`, então nada pisca na tela e a suíte funciona em
máquina sem monitor (CI incluído).

Antes dos testes vem a checagem de sintaxe de TODO `.py` e `.pyw`. Ela é feita
aqui, em Python, porque `python -m compileall *.pyw` não confere nada no
PowerShell: ele não expande o curinga, e os quatro aplicativos passavam batido.
"""

from __future__ import annotations

import argparse
import os
import py_compile
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor

ROOT = os.path.dirname(os.path.abspath(__file__))
TESTS_DIR = os.path.join(ROOT, "tests")

#: Teste que passa disto travou — normalmente uma janela esperando alguém
#: fechá-la. O mais lento da suíte leva uns 15 s.
TIMEOUT_S = 120

#: Os que mais demoram largam primeiro. Na ordem alfabética o fim de semana
#: inteiro começava por último e a suíte ficava esperando só por ele.
LENTOS = ("test_lap_reference.py", "test_race_weekend.py", "test_ui_smoke.py")

#: Pastas com dados do piloto: a suíte não pode tocar em nada aqui. Em
#: `track_maps/` um mapa de teste apareceria como se fosse de uma pista real.
DO_PILOTO = ("telemetry_data", "exportacoes", "track_maps")

#: Pastas que não são código do projeto.
IGNORAR = {".git", "__pycache__", "venv", ".venv", "build", "dist",
           "telemetry_data", "exportacoes"}


def _console_utf8():
    """
    O console do Windows abre em cp1252, e aí acento e emoji viram lixo — ou
    pior, um `UnicodeEncodeError` no meio de um teste que tinha passado.
    """
    for fluxo in (sys.stdout, sys.stderr):
        try:
            fluxo.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, OSError):
            pass


_console_utf8()


def descobrir(padrao: str = "") -> list:
    """
    Arquivos de teste, em ordem alfabética, filtrados por `padrao`.

    Só `.py`. Um `.pyw` é, por definição, um programa de janela: em `tests/` o
    que tem essa extensão são bancadas para usar com a mão e o ouvido
    (`test_voice.pyw` abre a janela e fica em `app.exec_()`). Rodá-las aqui
    travaria a suíte para sempre, esperando alguém fechar a janela.
    """
    if not os.path.isdir(TESTS_DIR):
        return []
    nomes = sorted(
        n for n in os.listdir(TESTS_DIR)
        if n.startswith("test_") and n.endswith(".py")
    )
    if padrao:
        alvo = padrao.lower()
        nomes = [n for n in nomes if alvo in n.lower()]
    return nomes


def fontes() -> list:
    """Todo `.py` e `.pyw` do projeto, em caminho absoluto."""
    achados = []
    for pasta, subpastas, arquivos in os.walk(ROOT):
        subpastas[:] = sorted(d for d in subpastas if d not in IGNORAR)
        achados += [os.path.join(pasta, a) for a in sorted(arquivos)
                    if a.endswith((".py", ".pyw"))]
    return achados


def checar_sintaxe() -> list:
    """`[(arquivo, erro), ...]` dos arquivos que não compilam."""
    erros = []
    with tempfile.TemporaryDirectory() as lixo:
        for caminho in fontes():
            try:
                # cfile no temporário: não espalha .pyc ao lado dos .pyw
                py_compile.compile(caminho, cfile=os.path.join(lixo, "x.pyc"),
                                   doraise=True)
            except (py_compile.PyCompileError, OSError) as e:
                erros.append((os.path.relpath(caminho, ROOT), str(e)))
    return erros


def retrato_do_piloto() -> dict:
    """
    `{arquivo: (tamanho, data)}` do que é do piloto, sem abrir arquivo nenhum.

    Comparado antes e depois da suíte: teste que escreve no catálogo de voltas
    de verdade, nas imagens exportadas ou nas preferências está errado mesmo
    quando passa.
    """
    achados = {}
    caminhos = [os.path.join(ROOT, "config.json")]
    for nome in DO_PILOTO:
        for pasta, _, arquivos in os.walk(os.path.join(ROOT, nome)):
            caminhos += [os.path.join(pasta, a) for a in arquivos]
    for caminho in caminhos:
        try:
            info = os.stat(caminho)
        except OSError:
            continue
        achados[os.path.relpath(caminho, ROOT)] = (info.st_size, info.st_mtime_ns)
    return achados


def ambiente() -> dict:
    env = dict(os.environ)
    # Sem janela na tela: a suíte precisa rodar em máquina sem monitor.
    env.setdefault("QT_QPA_PLATFORM", "offscreen")
    # Os testes imprimem acentos e emojis; o console do Windows é cp1252 e
    # estouraria em UnicodeEncodeError no meio de um teste que passou.
    env["PYTHONIOENCODING"] = "utf-8"
    return env


def rodar(nome: str, env: dict):
    """`(ok, segundos, saida)` de um arquivo de teste."""
    inicio = time.monotonic()
    try:
        proc = subprocess.run(
            [sys.executable, os.path.join("tests", nome)],
            cwd=ROOT, env=env, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=TIMEOUT_S,
        )
        ok = proc.returncode == 0
        saida = (proc.stdout or "") + (proc.stderr or "")
    except subprocess.TimeoutExpired as e:
        def texto(x):
            return x.decode("utf-8", "replace") if isinstance(x, bytes) else (x or "")
        ok = False
        saida = (texto(e.stdout) + texto(e.stderr)
                 + f"\nTRAVOU: passou de {TIMEOUT_S}s e foi encerrado.")
    return ok, time.monotonic() - inicio, saida


def paralelismo_padrao() -> int:
    """
    Metade dos núcleos, no máximo 4.

    Os arquivos são processos independentes, então rodar juntos é seguro; o
    teto existe porque alguns testes têm threads com prazo (a fila de voz) e
    máquina saturada faria um prazo estourar sem haver erro nenhum.
    """
    return max(1, min(4, (os.cpu_count() or 2) // 2))


def resumo_de(saida: str) -> str:
    """
    A última linha de placar que o teste imprimiu.

    Os arquivos usam dois formatos: `=== 36/36 verificacoes passaram ===` nos
    escritos como script, e `OK` / `FAILED (...)` nos de `unittest`.
    """
    for linha in reversed(saida.splitlines()):
        t = linha.strip()
        if t.startswith("===") and "verificac" in t:
            return t.strip("= ").strip()
        if t == "OK" or t.startswith("FAILED") or t.startswith("Ran "):
            return t
    # Alguns arquivos só usam `assert` e não imprimem placar nenhum. Passaram
    # se o processo saiu com 0, mas é honesto dizer que não há número aqui.
    return "(sem placar; validado pelo código de saída)"


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        prog="run_tests.py",
        description="Roda a suíte de testes do ApexView.")
    parser.add_argument("-k", dest="padrao", default="",
                        help="roda só os arquivos cujo nome contém este texto")
    parser.add_argument("-v", "--verbose", action="store_true",
                        help="mostra a saída completa de cada teste")
    parser.add_argument("-j", dest="jobs", type=int, default=paralelismo_padrao(),
                        help="quantos arquivos rodar ao mesmo tempo (1 = em série)")
    parser.add_argument("--list", action="store_true",
                        help="lista os arquivos e sai, sem rodar nada")
    parser.add_argument("--sintaxe", action="store_true",
                        help="só confere a sintaxe de todo .py e .pyw")
    args = parser.parse_args(argv)

    if not args.list:
        erros = checar_sintaxe()
        for arquivo, erro in erros:
            print(f"SINTAXE: {arquivo}\n{erro}")
        if erros:
            return 1
        print(f"Sintaxe ok em {len(fontes())} arquivos .py/.pyw")
        if args.sintaxe:
            return 0

    nomes = descobrir(args.padrao)
    if not nomes:
        alvo = f" para '{args.padrao}'" if args.padrao else ""
        print(f"Nenhum teste encontrado{alvo} em {TESTS_DIR}")
        return 1

    if args.list:
        for n in nomes:
            print(n)
        return 0

    antes = retrato_do_piloto()
    env = ambiente()
    largura = max(len(n) for n in nomes)
    falhados = []
    inicio = time.monotonic()

    jobs = max(1, args.jobs)
    print(f"Rodando {len(nomes)} arquivo(s) de teste, {jobs} por vez\n")
    with ThreadPoolExecutor(max_workers=jobs) as pool:
        largada = sorted(nomes, key=lambda n: (n not in LENTOS, n))
        futuros = {n: pool.submit(rodar, n, env) for n in largada}
        # Lê na ordem de `nomes`, não na de término: a listagem sai sempre
        # igual, e comparar duas rodadas continua fácil.
        for nome in nomes:
            ok, duracao, saida = futuros[nome].result()
            if args.verbose:
                print(saida)
            marca = "ok  " if ok else "FALHOU"
            print(f"  {nome:<{largura}} {marca} {duracao:5.1f}s  {resumo_de(saida)}",
                  flush=True)
            if not ok:
                falhados.append((nome, saida))

    total = time.monotonic() - inicio
    print()
    depois = retrato_do_piloto()
    mexidos = sorted(c for c in antes.keys() | depois.keys()
                     if antes.get(c) != depois.get(c))
    if mexidos:
        falhados.append(("dados do piloto", (
            "Arquivos do piloto mudaram durante a suíte:\n  "
            + "\n  ".join(mexidos[:20])
            + "\nSe o ApexView estava aberto gravando voltas, feche-o e rode de "
              "novo; senão, algum teste escreveu onde não devia.")))
    if falhados:
        for nome, saida in falhados:
            print("=" * 72)
            print(f"FALHOU: {nome}")
            print("=" * 72)
            # Sem -v a saída já foi engolida; aqui ela importa.
            if not args.verbose:
                print(saida.rstrip()[-4000:])
            print()
        print(f"{len(falhados)} falha(s) em {len(nomes)} arquivo(s)  ({total:.1f}s)")
        return 1

    print(f"Todos os {len(nomes)} arquivos passaram  ({total:.1f}s)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
