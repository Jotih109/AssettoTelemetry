"""
ui/shared_laps.py — Pasta compartilhada na interface
=====================================================

Duas peças usadas pelas três janelas (dashboard, análise pós-sessão e estúdio):

* `SharedLapsSync` olha a pasta sem travar a tela e avisa quando chega volta.
* `SharedLapsDialog` é onde se escolhe a pasta, o nome e se o recorde é
  publicado sozinho.

A regra de cada arquivo está em `core/shared_laps.py`; aqui só se decide QUANDO.
"""

from __future__ import annotations

import os
import threading
import traceback
from typing import Callable, List, Optional

from PyQt5.QtCore import QObject, QTimer, pyqtSignal
from PyQt5.QtWidgets import (QCheckBox, QDialog, QDialogButtonBox, QFileDialog,
                             QHBoxLayout, QLabel, QLineEdit, QPushButton,
                             QVBoxLayout)

from core.lap_library import MAX_DRIVER_NAME, LapRecord, clean_driver
from core.logging_setup import log_hint
from core.shared_laps import SharedLaps
from ui import theme as T

#: Intervalo entre visitas à pasta, no dashboard
CHECK_EVERY_MS = 30_000

#: Quanto esperar pela publicação do recorde ao fechar o app
CLOSE_TIMEOUT_S = 5.0


class SharedLapsSync(QObject):
    """
    Traz as voltas novas da pasta e publica o recorde, fora da pista.

    `idle` diz se dá para trabalhar agora. Abrir e gravar uma volta segura o
    Python por uns décimos de segundo: com o carro na pista isso seria um
    soluço no delta, então espera-se o box, a pausa ou o menu.
    """

    #: Voltas que entraram no catálogo (lista de LapRecord, nunca vazia)
    sig_imported = pyqtSignal(object)
    _sig_collected = pyqtSignal(object)

    def __init__(self, library, config, *, idle: Callable[[], bool] = None,
                 periodic: bool = False, parent: QObject = None):
        super().__init__(parent)
        self.library = library
        self.config = config
        self._idle = idle or (lambda: True)
        self._thread: Optional[threading.Thread] = None
        self._shared: Optional[SharedLaps] = None
        self._waiting: List = []            # lidas, à espera de um bom momento
        self._arrived: List[LapRecord] = []  # importadas e ainda não avisadas
        self._best = None                   # (pista, carro, volta) a publicar
        self._closed = False
        self._sig_collected.connect(self._on_collected)
        self._timer = QTimer(self)
        self._timer.timeout.connect(self.check_now)
        if periodic:
            self._timer.start(CHECK_EVERY_MS)

    def shared(self) -> SharedLaps:
        """A pasta conforme o config de agora (muda no meio, pelo diálogo)."""
        folder = str(self.config.get("shared_laps_dir") or "").strip()
        driver = clean_driver(self.config.get("driver_name"))
        atual = self._shared
        if atual is None or (atual.folder, atual.driver) != (folder, driver):
            self._shared = SharedLaps(self.library, folder, driver)
        return self._shared

    def queue_best(self, track: str, car: str, rec: LapRecord) -> None:
        """Anota o recorde novo para publicar assim que o carro parar."""
        if rec is not None and self.config.get("shared_publish_best"):
            self._best = (track, car, rec)

    # -- pedidos do piloto ---------------------------------------------------

    def configure(self, parent=None) -> bool:
        """Abre o diálogo e, se algo foi salvo, já olha a pasta."""
        if SharedLapsDialog(self.config, parent).exec_() != QDialog.Accepted:
            return False
        self.check_now()
        return True

    def publish_now(self, laps, parent=None) -> str:
        """
        Publica as voltas marcadas (`[(pista, carro, volta)]`) e devolve o
        texto do resultado. Sem pasta ou nome, pergunta antes.
        """
        shared = self.shared()
        if not (shared.folder and shared.driver):
            self.configure(parent)
            shared = self.shared()
            if not (shared.folder and shared.driver):
                return "Para publicar, escolha a pasta compartilhada e um nome."
        if not shared.available:
            return f"A pasta compartilhada não está acessível agora: {shared.folder}"
        minhas = [item for item in laps if not item[2].imported]
        if not minhas:
            return "Só dá para publicar voltas suas, não as que vieram de outros."
        feitas = sum(bool(shared.publish(*item)) for item in minhas)
        if feitas < len(minhas):
            return (f"{feitas} de {len(minhas)} voltas publicadas; as outras falharam "
                    f"(detalhes em {log_hint()}).")
        return f"{feitas} volta(s) publicada(s) como {shared.driver}."

    # -- visitas à pasta -----------------------------------------------------

    def check_now(self) -> None:
        """Uma visita à pasta. Barata e segura de chamar a qualquer hora."""
        shared = self.shared()
        if self._closed or not shared.folder or not self._idle():
            return
        if self._waiting:
            self._on_collected([])
            return
        if self._thread is not None and self._thread.is_alive():
            return      # a pasta ainda não respondeu à visita anterior
        best, self._best = self._best, None
        self._thread = threading.Thread(
            target=self._work, args=(shared, best), daemon=True,
            name="pasta-compartilhada")
        self._thread.start()

    def _work(self, shared: SharedLaps, best) -> None:
        packages = []
        try:
            if best is not None:
                shared.publish(*best, best=True)
            packages = shared.collect()
        except Exception:
            print("[Pasta compartilhada] Falha ao ler a pasta; tento de novo depois:")
            traceback.print_exc()
        try:
            self._sig_collected.emit(packages)
        except RuntimeError:
            pass        # a janela fechou enquanto a pasta era lida

    def _on_collected(self, packages) -> None:
        self._waiting.extend(packages)
        if self._closed or not self._waiting or not self._idle():
            return
        # Uma por vez, devolvendo o controle à tela entre elas
        self._arrived.extend(self.shared().commit([self._waiting.pop(0)]))
        if self._waiting:
            QTimer.singleShot(0, lambda: self._on_collected([]))
            return
        arrived, self._arrived = self._arrived, []
        if arrived:
            self.sig_imported.emit(arrived)
        QTimer.singleShot(0, self.check_now)    # pode haver mais que um lote

    def close(self) -> None:
        """Encerra; se o recorde ainda não foi publicado, publica agora."""
        self._closed = True
        self._timer.stop()
        best, self._best = self._best, None
        shared = self.shared()
        if best is not None and shared.folder:
            # Em thread só para ter prazo: disco de rede desligado não pode
            # segurar o fechamento do app.
            t = threading.Thread(target=lambda: shared.publish(*best, best=True),
                                 daemon=True)
            t.start()
            t.join(CLOSE_TIMEOUT_S)


def describe(records: List[LapRecord]) -> str:
    """"Ana — Interlagos · Porsche (1:32.450)", para avisar na tela."""
    r = records[0]
    texto = f"{r.driver or 'Volta importada'} — {r.track} · {r.car} ({r.lap_time_str})"
    return texto if len(records) == 1 else f"{texto} e mais {len(records) - 1}"


class SharedLapsDialog(QDialog):
    """Onde se liga, desliga e configura a pasta compartilhada."""

    def __init__(self, config, parent=None):
        super().__init__(parent)
        self.config = config
        self.setWindowTitle("Pasta compartilhada de voltas")
        self.setMinimumWidth(560)

        layout = QVBoxLayout(self)
        layout.setSpacing(8)

        intro = QLabel(
            "Escolha uma pasta que você e seus amigos sincronizam (Google Drive, "
            "OneDrive, rede local). As voltas .apex que aparecerem nela entram "
            "sozinhas no seletor de referência, com o nome de quem as deu.")
        intro.setWordWrap(True)
        layout.addWidget(intro)

        row = QHBoxLayout()
        self.txt_folder = QLineEdit(str(config.get("shared_laps_dir") or ""))
        self.txt_folder.setPlaceholderText("Nenhuma pasta: recurso desligado")
        self.txt_folder.textChanged.connect(self._refresh)
        row.addWidget(self.txt_folder, 1)
        btn_browse = QPushButton("ESCOLHER…")
        btn_browse.clicked.connect(self._browse)
        row.addWidget(btn_browse)
        btn_off = QPushButton("DESLIGAR")
        btn_off.setToolTip("Para de olhar a pasta. As voltas já trazidas continuam aqui.")
        btn_off.clicked.connect(self.txt_folder.clear)
        row.addWidget(btn_off)
        layout.addLayout(row)

        row = QHBoxLayout()
        row.addWidget(QLabel("Seu nome para os outros:"))
        self.txt_driver = QLineEdit(str(config.get("driver_name") or ""))
        self.txt_driver.setMaxLength(MAX_DRIVER_NAME)
        self.txt_driver.setPlaceholderText("necessário para publicar")
        self.txt_driver.textChanged.connect(self._refresh)
        row.addWidget(self.txt_driver, 1)
        layout.addLayout(row)

        self.chk_publish = QCheckBox("Publicar meu recorde nessa pasta quando ele cair")
        self.chk_publish.setChecked(bool(config.get("shared_publish_best")))
        # O quadradinho padrão é preto, e some no fundo escuro do app
        self.chk_publish.setStyleSheet(f"""
            QCheckBox:disabled {{ color: {T.TXT_DIM}; }}
            QCheckBox::indicator {{
                width: 13px; height: 13px;
                border: 1px solid {T.TXT_LABEL}; background: {T.BG_INSET};
            }}
            QCheckBox::indicator:checked {{ background: {T.OK}; }}
            QCheckBox::indicator:disabled {{ border-color: {T.TXT_DIM}; }}
        """)
        layout.addWidget(self.chk_publish)

        self.lbl_warning = QLabel("")
        self.lbl_warning.setWordWrap(True)
        self.lbl_warning.setStyleSheet(f"color: {T.WARN};")
        layout.addWidget(self.lbl_warning)

        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Ok).setText("SALVAR")
        buttons.button(QDialogButtonBox.Cancel).setText("CANCELAR")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self._refresh()

    def _browse(self):
        path = QFileDialog.getExistingDirectory(
            self, "Pasta compartilhada de voltas", self.txt_folder.text())
        if path:
            self.txt_folder.setText(os.path.normpath(path))

    def _refresh(self):
        folder = self.txt_folder.text().strip()
        named = bool(clean_driver(self.txt_driver.text()))
        self.chk_publish.setEnabled(bool(folder) and named)
        aviso = ""
        if folder and not os.path.isdir(folder):
            aviso = "Esta pasta não existe agora. Ela será usada quando aparecer."
        elif folder and not named:
            aviso = "Sem um nome você recebe as voltas dos outros, mas não publica as suas."
        self.lbl_warning.setText(aviso)

    def accept(self):
        self.config.update({
            "shared_laps_dir": self.txt_folder.text().strip(),
            "driver_name": clean_driver(self.txt_driver.text()),
            "shared_publish_best": (self.chk_publish.isEnabled()
                                    and self.chk_publish.isChecked()),
        })
        super().accept()
