"""
ui/lap_report_dialog.py — Janela do Relatório de Desempenho
===========================================================
Usada pela Análise pós-sessão (`mapa.pyw`) e pelo Telemetry Studio
(`ui/telemetry_studio.py`).

Morava dentro do `mapa.pyw`, que não é importável pelo nome por causa da
extensão: o estúdio executava aquele arquivo inteiro de novo a cada clique em
RELATÓRIO só para alcançar esta classe.
"""

import os
from typing import Optional

from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import (
    QApplication, QComboBox, QDialog, QFileDialog, QHBoxLayout, QLabel,
    QPushButton, QTextEdit, QVBoxLayout,
)

from core.lap_library import LapLibrary, LapRecord
from ui import theme as T


class LapReportDialog(QDialog):
    """
    Diálogo modal de visualização e exportação do Relatório de Desempenho.
    Exibe o diagnóstico da volta (positivos, negativos, onde melhorar e o porquê),
    permite alternar a volta de referência, copiar para o clipboard ou salvar em arquivo.
    """
    def __init__(self, parent, library: LapLibrary, track: str, car: str,
                 rec: LapRecord, ref_rec: Optional[LapRecord] = None):
        super().__init__(parent)
        self.library = library
        self.track = track
        self.car = car
        self.rec = rec
        self.ref_rec = ref_rec
        self._raw_content = ""

        self.setWindowTitle(
            f"Relatório de Desempenho — {track} · {car} · Volta {rec.lap_number} ({rec.lap_time_str})")
        self.resize(960, 720)
        self.setStyleSheet(f"""
            QDialog {{
                background-color: {T.BG_APP};
                color: {T.TXT_VALUE};
                font-family: "{T.FONT_UI}";
            }}
            QLabel {{
                color: {T.TXT_VALUE};
                font-size: 12px;
            }}
            QComboBox {{
                background-color: {T.BG_INSET};
                color: {T.TXT_VALUE};
                border: 1px solid {T.BORDER};
                padding: 4px 8px;
                font-size: 12px;
            }}
            QPushButton {{
                background-color: {T.BG_INSET};
                color: {T.TXT_VALUE};
                border: 1px solid {T.BORDER};
                padding: 6px 12px;
                font-family: "{T.FONT_UI}";
                font-size: 11px;
                font-weight: bold;
            }}
            QPushButton:hover {{
                background-color: {T.BG_HEADER};
                color: #ffffff;
            }}
            QTextEdit {{
                background-color: {T.BG_INSET};
                color: {T.TXT_VALUE};
                border: 1px solid {T.BORDER};
                padding: 10px;
                font-family: "Consolas", "{T.FONT_MONO}", monospace;
                font-size: 12px;
                line-height: 1.4;
            }}
        """)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(10)

        # Header com título e metadados
        header_box = QHBoxLayout()
        info_lbl = QLabel(
            f"<b>Pista:</b> {track} &nbsp;&nbsp;|&nbsp;&nbsp; "
            f"<b>Carro:</b> {car} &nbsp;&nbsp;|&nbsp;&nbsp; "
            f"<b>Volta {rec.lap_number}:</b> {rec.lap_time_str}"
        )
        info_lbl.setStyleSheet(f"font-size: 13px; color: {T.TXT_VALUE};")
        header_box.addWidget(info_lbl, 1)

        # Seletores de Referência e Formato
        header_box.addWidget(QLabel("Referência:"))
        self.combo_ref = QComboBox()
        self._populate_references()
        self.combo_ref.currentIndexChanged.connect(self._on_params_changed)
        header_box.addWidget(self.combo_ref)

        header_box.addWidget(QLabel("Formato:"))
        self.combo_format = QComboBox()
        self.combo_format.addItem("Markdown Renderizado", "md_rendered")
        self.combo_format.addItem("Markdown Código (.md)", "md_raw")
        self.combo_format.addItem("Texto Puro (.txt)", "txt")
        self.combo_format.currentIndexChanged.connect(self._on_params_changed)
        header_box.addWidget(self.combo_format)

        layout.addLayout(header_box)

        # Área de texto do relatório
        self.txt_content = QTextEdit()
        self.txt_content.setReadOnly(True)
        layout.addWidget(self.txt_content, 1)

        # Barra inferior de ações
        footer = QHBoxLayout()
        self.lbl_msg = QLabel("")
        self.lbl_msg.setStyleSheet(f"color: {T.TXT_UNIT}; font-size: 11px;")
        footer.addWidget(self.lbl_msg, 1)

        btn_copy = QPushButton("📋 COPIAR TEXTO")
        btn_copy.setCursor(Qt.PointingHandCursor)
        btn_copy.setToolTip("Copia o relatório inteiro para a área de transferência")
        btn_copy.clicked.connect(self.on_copy)
        footer.addWidget(btn_copy)

        btn_save = QPushButton("💾 SALVAR ARQUIVO...")
        btn_save.setCursor(Qt.PointingHandCursor)
        btn_save.setToolTip("Salva o relatório em arquivo Markdown (.md) ou Texto (.txt)")
        btn_save.clicked.connect(self.on_save)
        footer.addWidget(btn_save)

        btn_close = QPushButton("FECHAR")
        btn_close.setCursor(Qt.PointingHandCursor)
        btn_close.clicked.connect(self.accept)
        footer.addWidget(btn_close)

        layout.addLayout(footer)

        self._on_params_changed()

    def _populate_references(self):
        best = self.library.best_lap(self.track, self.car)
        all_recs = self.library.records(self.track, self.car)
        valid_recs = [r for r in all_recs if r.lap_id != self.rec.lap_id and r.is_reference_material]

        # 1. Opção Melhor Volta
        if best and best.lap_id != self.rec.lap_id:
            self.combo_ref.addItem(f"★ Melhor Volta (PB: {best.lap_time_str})", best)
        
        # 2. Outras voltas da sessão/catálogo
        for r in valid_recs:
            if best and r.lap_id == best.lap_id:
                continue
            self.combo_ref.addItem(
                f"Volta {r.lap_number} ({r.lap_time_str}) - {r.date_str}{r.owner_tag}", r)

        # 3. Sem referência
        self.combo_ref.addItem("Sem Referência (Análise Solo)", None)

        # Se passou ref_rec pré-selecionado, seleciona ele
        if self.ref_rec:
            for idx in range(self.combo_ref.count()):
                item_data = self.combo_ref.itemData(idx)
                if item_data and getattr(item_data, "lap_id", None) == self.ref_rec.lap_id:
                    self.combo_ref.setCurrentIndex(idx)
                    break

    def _on_params_changed(self):
        ref_rec = self.combo_ref.currentData()
        fmt_option = self.combo_format.currentData()

        # Gera o formato base (md ou txt)
        is_txt = (fmt_option == "txt")
        base_fmt = "txt" if is_txt else "md"
        content = self.library.generate_lap_report(
            self.track, self.car, self.rec, ref_rec=ref_rec, format=base_fmt)

        if content is None:
            self.txt_content.setPlainText("Não foi possível carregar a telemetria desta volta.")
            self._raw_content = ""
            return

        self._raw_content = content

        if fmt_option == "md_rendered":
            self.txt_content.setMarkdown(content)
        else:
            self.txt_content.setPlainText(content)

        self.lbl_msg.setText("Relatório atualizado.")

    def on_copy(self):
        if not self._raw_content:
            return
        QApplication.clipboard().setText(self._raw_content)
        self.lbl_msg.setText("✓ Conteúdo copiado para a área de transferência!")

    def on_save(self):
        if not self._raw_content:
            return
        fmt_option = self.combo_format.currentData()
        ext = "txt" if fmt_option == "txt" else "md"
        filt = "Markdown (*.md);;Texto Puro (*.txt)" if ext == "md" else "Texto Puro (*.txt);;Markdown (*.md)"
        sugerido = f"Relatorio_{self.track}_{self.car}_V{self.rec.lap_number}_{self.rec.lap_time_str}.{ext}"
        sugerido = sugerido.replace(":", "-").replace(" ", "_")

        path, _ = QFileDialog.getSaveFileName(self, "Salvar Relatório de Desempenho", sugerido, filt)
        if not path:
            return

        ref_rec = self.combo_ref.currentData()
        target_fmt = "txt" if path.lower().endswith(".txt") else "md"
        if self.library.export_report(self.track, self.car, self.rec, path, ref_rec=ref_rec, format=target_fmt):
            self.lbl_msg.setText(f"✓ Relatório salvo em: {os.path.basename(path)}")
        else:
            self.lbl_msg.setText("Falha ao salvar relatório.")
