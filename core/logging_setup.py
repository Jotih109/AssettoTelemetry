"""
core/logging_setup.py — Log em arquivo e rede de segurança dos quatro apps
==========================================================================
Os apps são `.pyw`: abertos com dois cliques rodam no `pythonw.exe`, que não
tem console. Ali `sys.stdout` e `sys.stderr` são `None`, e tudo o que o app
tem a dizer — a voz escolhida, a exportação que falhou, o traceback — sumia.
Agora vai para `telemetry_data/logs/<app>.log`.

O que `start_app_logging` faz, uma vez, no começo de cada app:

* **Arquivo rotativo**, de no máximo `MAX_BYTES` com `BACKUPS` anteriores.
* **Console só quando ele existe.**
* **`print()` também entra no log.** O app inteiro fala por `print`; em vez de
  trocar cada um, a saída padrão passa a escrever nos dois lugares.
* **Crash guard.** O PyQt5 aborta o processo quando uma exceção escapa de um
  slot: um quadro de telemetria estranho fecharia o dashboard no meio da volta.
  Com um excepthook próprio o erro é registrado e o app continua.

Só usa a biblioteca padrão, para poder rodar ANTES dos imports pesados: sem o
PyQt5 instalado, é este módulo que consegue dizer por que o app não abriu.

Regra da casa: **o log nunca derruba o app.** Disco cheio, pasta protegida ou
arquivo preso por outra janela fazem perder linhas de log, não a sessão.
"""

from __future__ import annotations

import io
import logging
import os
import platform
import sys
import threading
import traceback
from logging.handlers import RotatingFileHandler
from typing import Dict, Optional

from core.paths import get_base_dir

MAX_BYTES = 1_000_000
BACKUPS = 3

FORMATO = "%(asctime)s %(levelname)-8s [%(threadName)s] %(message)s"

log = logging.getLogger("apexview")


class _ArquivoRotativo(RotatingFileHandler):
    """Rotação que aceita não conseguir girar, e erro que não vira outro erro."""

    def doRollover(self):
        """
        Duas janelas do mesmo app dividem o arquivo, e o Windows não renomeia o
        que outro processo tem aberto. Tentar a cada linha empurraria os
        backups para fora sem nunca girar o principal: na primeira recusa a
        rotação fica para a próxima vez que o app abrir.
        """
        if self.stream:
            self.stream.close()
            self.stream = None
        try:
            # Renomear para o próprio nome só falha se alguém o tem aberto
            os.rename(self.baseFilename, self.baseFilename)
        except OSError:
            self.maxBytes = 0
            return
        super().doRollover()

    def handleError(self, record):
        # O padrão imprime em sys.stderr, que aqui volta para este arquivo
        pass


class _Eco(io.TextIOBase):
    """
    Saída padrão que escreve no console (se houver) e no arquivo de log.

    O `print` chega em pedaços (o texto, depois a quebra de linha) e há várias
    threads falando: cada uma junta a sua linha antes de gravar.
    """

    def __init__(self, original, handler: logging.Handler, nivel: int):
        super().__init__()
        self._original = original
        self._handler = handler
        self._nivel = nivel
        self._local = threading.local()

    @property
    def encoding(self):
        return getattr(self._original, "encoding", None) or "utf-8"

    def writable(self):
        return True

    def isatty(self):
        return bool(self._original is not None and self._original.isatty())

    def fileno(self):
        if self._original is None:
            raise io.UnsupportedOperation("fileno")
        return self._original.fileno()

    def write(self, texto: str) -> int:
        if self._original is not None:
            try:
                self._original.write(texto)
            except UnicodeEncodeError:
                # Console em cp1252: melhor um "?" do que perder a linha
                cod = self.encoding
                self._original.write(texto.encode(cod, "replace").decode(cod))
            except (OSError, ValueError):
                pass
        pendente = getattr(self._local, "linha", "") + texto
        *linhas, self._local.linha = pendente.split("\n")
        for linha in linhas:
            if linha.strip():
                self._handler.handle(logging.LogRecord(
                    "print", self._nivel, "", 0, linha.rstrip(), None, None))
        return len(texto)

    def flush(self):
        if self._original is not None:
            try:
                self._original.flush()
            except (OSError, ValueError):
                pass


class _CrashGuard:
    """Registra a exceção que ninguém tratou, sem deixar que ela feche o app."""

    def __init__(self, app_name: str):
        self.app_name = app_name
        self._vistos: Dict[tuple, int] = {}
        self._lock = threading.Lock()

    def excepthook(self, exc_type, exc_value, exc_tb):
        if issubclass(exc_type, KeyboardInterrupt):
            sys.__excepthook__(exc_type, exc_value, exc_tb)
            return
        self._registrar(exc_type, exc_value, exc_tb, "")
        if not _app_rodando():
            self._nao_abriu(exc_type, exc_value)

    def threading_excepthook(self, args):
        if args.exc_type is SystemExit:
            return
        nome = args.thread.name if args.thread else "?"
        self._registrar(args.exc_type, args.exc_value, args.exc_traceback,
                        f" na thread {nome}")

    def _registrar(self, exc_type, exc_value, exc_tb, onde: str):
        """
        Traceback inteiro na primeira vez; depois, só a conta (10, 100, ...).

        Um erro no caminho de 60 Hz se repete sessenta vezes por segundo: em
        poucos minutos ele giraria o arquivo e apagaria a primeira ocorrência,
        que é a que explica o problema.
        """
        quadros = traceback.extract_tb(exc_tb)
        ultimo = quadros[-1] if quadros else None
        chave = (exc_type, ultimo.filename if ultimo else "",
                 ultimo.lineno if ultimo else 0)
        with self._lock:
            vezes = self._vistos[chave] = self._vistos.get(chave, 0) + 1
        if vezes == 1:
            log.critical("Erro não tratado%s%s", onde,
                         " (o app continua rodando)" if _app_rodando() else "",
                         exc_info=(exc_type, exc_value, exc_tb))
        elif vezes >= 10 and str(vezes).strip("0") == "1":
            log.critical("Erro não tratado%s, já repetido %d vezes: %s: %s",
                         onde, vezes, exc_type.__name__, exc_value)

    def _nao_abriu(self, exc_type, exc_value):
        """
        Erro antes de a janela existir: o processo vai morrer. Sem console,
        quem deu os dois cliques não veria nada acontecer.
        """
        if sys.__stderr__ is None:
            _caixa_de_erro(
                f"{self.app_name} não abriu",
                f"{exc_type.__name__}: {exc_value}\n\nDetalhes: {log_hint()}")


def _app_rodando() -> bool:
    """O laço de eventos do Qt está ativo? (o módulo não importa o Qt)"""
    qt = sys.modules.get("PyQt5.QtCore")
    app = qt.QCoreApplication.instance() if qt is not None else None
    return app is not None and app.thread().loopLevel() > 0


def _caixa_de_erro(titulo: str, texto: str):
    try:
        import ctypes
        ctypes.windll.user32.MessageBoxW(None, texto, titulo, 0x10)
    except (ImportError, AttributeError, OSError):
        pass


# ---------------------------------------------------------------------------
# Liga / desliga
# ---------------------------------------------------------------------------

_estado: Optional[dict] = None


def default_log_dir() -> str:
    return os.path.join(get_base_dir(), "telemetry_data", "logs")


def start_app_logging(app_name: str, log_dir: Optional[str] = None) -> Optional[str]:
    """
    Liga o log em arquivo e o crash guard. Devolve o caminho do arquivo, ou
    None se ele não pôde ser aberto — o app segue com o console que tiver.
    """
    global _estado
    stop_app_logging()

    raiz = logging.getLogger()
    antes = {"stdout": sys.stdout, "stderr": sys.stderr,
             "excepthook": sys.excepthook,
             "threading_excepthook": threading.excepthook,
             "nivel": raiz.level}
    handlers = []
    formato = logging.Formatter(FORMATO)

    if sys.stderr is not None:
        console = logging.StreamHandler(sys.stderr)
        console.setFormatter(formato)
        handlers.append(console)

    caminho = os.path.join(log_dir or default_log_dir(), f"{app_name}.log")
    try:
        os.makedirs(os.path.dirname(caminho), exist_ok=True)
        arquivo = _ArquivoRotativo(caminho, maxBytes=MAX_BYTES,
                                   backupCount=BACKUPS, encoding="utf-8")
    except OSError as e:
        caminho = None
        print(f"[Log] Sem arquivo de log: {e}")
    else:
        arquivo.setFormatter(formato)
        handlers.append(arquivo)
        sys.stdout = _Eco(sys.stdout, arquivo, logging.INFO)
        sys.stderr = _Eco(sys.stderr, arquivo, logging.WARNING)

    for h in handlers:
        raiz.addHandler(h)
    raiz.setLevel(logging.INFO)

    guarda = _CrashGuard(app_name)
    sys.excepthook = guarda.excepthook
    threading.excepthook = guarda.threading_excepthook

    _estado = {"antes": antes, "handlers": handlers, "caminho": caminho}
    log.info("%s iniciado — Python %s, %s", app_name,
             platform.python_version(), platform.platform())
    return caminho


def stop_app_logging():
    """Desfaz `start_app_logging`: devolve as saídas e solta o arquivo."""
    global _estado
    if _estado is None:
        return
    antes, raiz = _estado["antes"], logging.getLogger()
    sys.stdout, sys.stderr = antes["stdout"], antes["stderr"]
    sys.excepthook = antes["excepthook"]
    threading.excepthook = antes["threading_excepthook"]
    raiz.setLevel(antes["nivel"])
    for h in _estado["handlers"]:
        raiz.removeHandler(h)
        h.close()
    _estado = None


def log_hint() -> str:
    """Onde ler o que deu errado, curto o bastante para uma barra de status."""
    caminho = _estado["caminho"] if _estado else None
    if not caminho:
        return os.path.join("telemetry_data", "logs")
    try:
        curto = os.path.relpath(caminho, get_base_dir())
    except ValueError:              # outra unidade de disco
        return caminho
    return caminho if curto.startswith("..") else curto
