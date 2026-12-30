"""
mapa.pyw — Análise pós-sessão (offline)
========================================

Abre as voltas que o dashboard gravou e deixa comparar até quatro delas
sobrepostas, com o traçado no mapa, os canais por distância e o delta contra
a primeira volta selecionada.

Não conecta no jogo e não grava nada: é a tela para depois da sessão, quando
o capacete já saiu.

    python mapa.pyw

Antes esta tela tinha um sistema de gravação SÓ DELA (`core/storage.py`,
pasta `telemetry_sessions/`), com nomes de canal diferentes dos do app
principal — `x`/`z`/`throttle` em vez de `car_x`/`car_z`/`gas`. Na prática
isso significava que ela nunca conseguiria abrir uma volta gravada pelo
dashboard. Agora as duas leem o mesmo catálogo (`core/lap_library.py`).
"""

import os
import sys

from core.logging_setup import log_hint, start_app_logging

if __name__ == "__main__":
    # Antes dos imports pesados: ver ApexView.pyw
    start_app_logging("mapa")

from PyQt5.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout, QLabel,
    QSplitter, QPushButton, QTreeWidget, QTreeWidgetItem, QFileDialog,
    QAbstractItemView, QComboBox, QMenu, QMessageBox, QTabWidget, QFrame,
)
from PyQt5.QtCore import Qt
from PyQt5.QtGui import QColor, QFont
import pyqtgraph as pg

from core.config import get_config
from core.lap_library import (LapLibrary, RetentionPolicy,
                              APEX_OPEN_FILTER, APEX_SAVE_FILTER,
                              suggest_apex_filename)
from core.models import format_gear
from ui import theme as T
from ui.lap_report_dialog import LapReportDialog
from ui.shared_laps import SharedLapsSync, describe

#: Cores das voltas sobrepostas, na ordem de seleção. A primeira é a base:
#: é contra ela que o delta das outras é medido.
LAP_COLORS = ("#00e5ff", "#ffb300", "#00e676", "#ff5252")

#: Quantas voltas dá para sobrepor de uma vez. Mais que isto e os gráficos
#: viram um novelo — a leitura útil é comparar duas ou três.
MAX_LAPS = len(LAP_COLORS)

#: Canais desenhados, na ordem, com o rótulo e o fator de escala para exibição
CHANNELS = (
    ("speed", "Velocidade (km/h)", 1.0),
    ("gas", "Acelerador (%)", 100.0),
    ("brake", "Freio (%)", 100.0),
    ("steer", "Volante (°)", 1.0),
)


def fmt_bytes(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024.0
    return f"{n:.1f} GB"


class LapAnalysisWindow(QMainWindow):
    """Navegador do catálogo de voltas + comparação sobreposta."""

    def __init__(self, library: LapLibrary):
        super().__init__()
        self.library = library
        #: [(track, car, LapRecord)] das voltas exibidas, na ordem de seleção
        self.selected = []
        #: [(LapRecord, telemetria, eixo_x, cor)] do que está desenhado
        self._loaded = []
        self._studio_win = None

        self.setWindowTitle("ApexView — Análise pós-sessão")
        self.resize(1400, 880)
        T.apply_app_style(self)

        self.config = get_config()
        self.shared_laps = SharedLapsSync(library, self.config, parent=self)
        self.shared_laps.sig_imported.connect(self._on_shared_imported)

        self._build_ui()
        self.reload_catalog()
        self.shared_laps.check_now()

    # -- construção ----------------------------------------------------------

    def _build_ui(self):
        pg.setConfigOption('background', T.BG_PANEL)
        pg.setConfigOption('foreground', T.TXT_UNIT)

        central = QWidget()
        self.setCentralWidget(central)
        root = QHBoxLayout(central)
        root.setContentsMargins(4, 4, 4, 4)
        root.setSpacing(4)

        splitter = QSplitter(Qt.Horizontal)
        splitter.addWidget(self._build_browser())

        self.tabs_main = QTabWidget()
        self.tabs_main.setStyleSheet(f"""
            QTabWidget::pane {{
                border: 1px solid {T.BORDER};
                background: {T.BG_PANEL};
            }}
            QTabBar::tab {{
                background: {T.BG_INSET};
                color: {T.TXT_LABEL};
                padding: 6px 14px;
                font-family: "{T.FONT_UI}";
                font-size: 11px;
                font-weight: bold;
                border: 1px solid {T.BORDER};
                border-bottom: none;
            }}
            QTabBar::tab:selected {{
                background-color: #00e5ff;
                color: #000000;
            }}
            QTabBar::tab:hover:!selected {{
                background-color: {T.BG_HEADER};
                color: #ffffff;
            }}
        """)
        self.tabs_main.addTab(self._build_charts(), "🏁 TELEMETRIA && MAPA")    # && = um "&" na tela
        self.tabs_main.addTab(self._build_stint_view(), "⏱️ STINT && ESTRATÉGIA")
        self.tabs_main.currentChanged.connect(self._on_main_tab_changed)

        splitter.addWidget(self.tabs_main)
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([360, 1040])
        root.addWidget(splitter)

    def _build_browser(self) -> QWidget:
        panel = QWidget()
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)

        title = QLabel("VOLTAS GRAVADAS")
        title.setFont(T.f_title(10))
        title.setStyleSheet(f"color: {T.TXT_TITLE}; background: transparent;")
        layout.addWidget(title)

        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["Volta", "Tempo", "Data"])
        self.tree.setColumnWidth(0, 170)
        self.tree.setColumnWidth(1, 80)
        # Seleção múltipla: é o que permite sobrepor voltas
        self.tree.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.tree.itemSelectionChanged.connect(self.on_selection_changed)
        self.tree.setStyleSheet(f"""
            QTreeWidget {{
                background-color: {T.BG_INSET};
                color: {T.TXT_VALUE};
                border: 1px solid {T.BORDER};
                font-family: "{T.FONT_UI}";
                font-size: 12px;
                outline: none;
            }}
            QTreeWidget::item:selected {{
                background-color: {T.BG_HEADER}; color: #ffffff;
            }}
            QHeaderView::section {{
                background-color: {T.BG_HEADER}; color: {T.TXT_TITLE};
                border: none; padding: 4px; font-size: 11px;
            }}
        """)
        self.tree.setContextMenuPolicy(Qt.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self._on_tree_context_menu)
        layout.addWidget(self.tree, 1)

        self.lbl_status = QLabel("")
        self.lbl_status.setWordWrap(True)
        self.lbl_status.setStyleSheet(
            f"color: {T.TXT_UNIT}; background: transparent; font-size: 11px;")
        layout.addWidget(self.lbl_status)

        btn_studio = QPushButton("⚡ ESTÚDIO PRO (PÓS)")
        btn_studio.setCursor(Qt.PointingHandCursor)
        btn_studio.setToolTip("Abre a estação de telemetria ponto a ponto estilo MoTeC (ApexView_POS.pyw) com traçado interativo, frenagem e replay")
        btn_studio.clicked.connect(self.on_open_studio)
        btn_studio.setStyleSheet(f"""
            QPushButton {{
                background-color: {T.BG_HEADER}; color: #00e5ff;
                border: 1px solid #00e5ff; padding: 6px;
                font-family: "{T.FONT_UI}"; font-size: 11px; font-weight: bold;
            }}
            QPushButton:hover {{ background-color: #00e5ff; color: #000; }}
        """)
        layout.addWidget(btn_studio)

        btn_import = QPushButton("📥 IMPORTAR VOLTA (.apex)")
        btn_import.setCursor(Qt.PointingHandCursor)
        btn_import.setToolTip("Importa uma volta externa (.apex / .json.gz) para o catálogo local")
        btn_import.clicked.connect(self.on_import_lap)
        btn_import.setStyleSheet(f"""
            QPushButton {{
                background-color: {T.BG_HEADER}; color: #00e676;
                border: 1px solid #00e676; padding: 6px;
                font-family: "{T.FONT_UI}"; font-size: 11px; font-weight: bold;
            }}
            QPushButton:hover {{ background-color: #00e676; color: #000; }}
        """)
        layout.addWidget(btn_import)

        btn_shared = QPushButton("📂 PASTA COMPARTILHADA")
        btn_shared.setCursor(Qt.PointingHandCursor)
        btn_shared.setToolTip("Escolhe a pasta de onde as voltas dos seus amigos "
                              "chegam sozinhas, e se o seu recorde vai para lá")
        btn_shared.clicked.connect(lambda: self.shared_laps.configure(self))
        btn_shared.setStyleSheet(btn_import.styleSheet())
        layout.addWidget(btn_shared)

        buttons = QHBoxLayout()
        buttons.setSpacing(4)
        for text, slot, tip in (
            ("ATUALIZAR", self.on_refresh_clicked,
             "Relê o catálogo do disco e a pasta compartilhada"),
            ("📌 FIXAR", self.on_pin_clicked,
             "Protege a volta selecionada da limpeza automática"),
            ("RELATÓRIO", self.on_generate_report,
             "Gera relatório analítico completo de desempenho (pontos positivos, negativos e onde melhorar)"),
            ("EXPORTAR (.apex)", self.on_export_apex,
             "Exporta a volta selecionada como pacote .apex"),
            ("CSV", self.on_export_csv,
             "Exporta a volta selecionada como CSV"),
            ("MoTeC (.ld)", self.on_export_motec,
             "Exporta a volta selecionada para o formato MoTeC i2 (.ld)"),
            ("APAGAR", self.on_delete_clicked,
             "Apaga do disco as voltas selecionadas"),
        ):
            btn = QPushButton(text)
            btn.setCursor(Qt.PointingHandCursor)
            btn.setToolTip(tip)
            btn.clicked.connect(slot)
            btn.setStyleSheet(f"""
                QPushButton {{
                    background-color: {T.BG_INSET}; color: {T.TXT_VALUE};
                    border: 1px solid {T.BORDER}; padding: 5px 6px;
                    font-family: "{T.FONT_UI}"; font-size: 11px; font-weight: bold;
                }}
                QPushButton:hover {{ background-color: {T.BG_HEADER}; color: #fff; }}
            """)
            buttons.addWidget(btn)
        layout.addLayout(buttons)
        return panel

    def _build_charts(self) -> QWidget:
        panel = QWidget()
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)

        header = QHBoxLayout()
        self.lbl_laps = QLabel("Selecione uma volta à esquerda "
                               "(Ctrl+clique compara várias)")
        self.lbl_laps.setStyleSheet(
            f"color: {T.TXT_VALUE}; background: transparent; font-size: 12px;")
        # Sem quebra, a legenda de quatro voltas alargava a janela inteira
        self.lbl_laps.setWordWrap(True)
        header.addWidget(self.lbl_laps, 1)

        header.addWidget(QLabel("Eixo X:"))
        self.combo_axis = QComboBox()
        self.combo_axis.addItem("Distância (m)", "distance")
        self.combo_axis.addItem("Tempo (s)", "times")
        self.combo_axis.currentIndexChanged.connect(self.redraw)
        self.combo_axis.setStyleSheet(f"""
            QComboBox {{
                background-color: {T.BG_INSET}; color: {T.TXT_VALUE};
                border: 1px solid {T.BORDER}; padding: 3px 8px; font-size: 12px;
            }}
        """)
        header.addWidget(self.combo_axis)
        layout.addLayout(header)

        body = QSplitter(Qt.Horizontal)

        # --- Mapa da pista ---
        self.map_plot = pg.PlotWidget()
        self.map_plot.setAspectLocked(True)
        self.map_plot.hideAxis('bottom')
        self.map_plot.hideAxis('left')
        self.map_plot.setMenuEnabled(False)
        body.addWidget(self.map_plot)

        # --- Pilha de gráficos ---
        stack_host = QWidget()
        stack = QVBoxLayout(stack_host)
        stack.setContentsMargins(0, 0, 0, 0)
        stack.setSpacing(2)

        self.plots = {}
        self.cursors = {}
        first = None
        for key, label, _scale in CHANNELS + (("__delta__", "Delta (s)", 1.0),):
            plot = pg.PlotWidget()
            plot.showGrid(x=True, y=True, alpha=0.15)
            plot.setMenuEnabled(False)
            plot.getAxis('left').setWidth(58)
            plot.setLabel('left', label)
            if first is None:
                first = plot
            else:
                # Uma régua de X só: arrastar num gráfico move todos
                plot.setXLink(first)
            cursor = pg.InfiniteLine(angle=90, movable=False,
                                     pen=pg.mkPen("#ffffff", width=1))
            plot.addItem(cursor)
            self.cursors[key] = cursor
            self.plots[key] = plot
            stack.addWidget(plot)

        body.addWidget(stack_host)
        body.setSizes([420, 900])
        layout.addWidget(body, 1)

        self.lbl_readout = QLabel("")
        self.lbl_readout.setStyleSheet(
            f"color: {T.TXT_VALUE}; background: {T.BG_INSET}; "
            f"border: 1px solid {T.BORDER}; padding: 4px; font-size: 12px;")
        layout.addWidget(self.lbl_readout)

        # O cursor acompanha o mouse sobre qualquer gráfico da pilha
        for plot in self.plots.values():
            plot.scene().sigMouseMoved.connect(self._make_mouse_handler(plot))
        return panel

    # -- catálogo ------------------------------------------------------------

    def on_refresh_clicked(self):
        # O dashboard é outro programa: sem esquecer o índice em memória, as
        # voltas gravadas com esta janela aberta nunca apareceriam aqui
        self.library.refresh()
        self._reload_keeping_selection()
        self.shared_laps.check_now()

    def _on_shared_imported(self, records):
        """Voltas novas da pasta compartilhada."""
        self._reload_keeping_selection()
        self.lbl_status.setText(f"📂 {describe(records)}")

    def _reload_keeping_selection(self):
        """Remonta a árvore com as mesmas voltas marcadas: os gráficos são delas."""
        marcadas = {(t, c, r.lap_id) for t, c, r in self._selected_records()}
        self.reload_catalog()
        self.tree.blockSignals(True)
        pilha = [self.tree.topLevelItem(i) for i in range(self.tree.topLevelItemCount())]
        while pilha:
            item = pilha.pop()
            pilha.extend(item.child(i) for i in range(item.childCount()))
            if item.data(0, Qt.UserRole) in marcadas:
                item.setSelected(True)
                item.parent().setExpanded(True)
        self.tree.blockSignals(False)

    def reload_catalog(self):
        """Remonta a árvore Pista > Carro > Sessão > Volta."""
        self.tree.blockSignals(True)
        self.tree.clear()

        total_bytes = 0
        total_laps = 0
        for combo in self.library.catalog():
            track, car = combo["track"], combo["car"]
            total_bytes += combo["bytes"]
            total_laps += combo["laps"]

            best = combo["best"]
            top = QTreeWidgetItem([f"{track} — {car}",
                                   best.lap_time_str if best else "",
                                   f"{combo['laps']} voltas"])
            top.setForeground(0, QColor(T.TXT_TITLE))
            self.tree.addTopLevelItem(top)

            for session in self.library.sessions(track, car):
                node = QTreeWidgetItem([
                    f"Sessão {session['date_str'] or session['session_id']}",
                    session["best"].lap_time_str if session["best"] else "",
                    f"{len(session['laps'])} voltas"])
                node.setForeground(0, QColor(T.TXT_UNIT))
                top.addChild(node)

                for rec in session["laps"]:
                    leaf = QTreeWidgetItem([rec.label(with_date=False, with_time=False),
                                            rec.lap_time_str, rec.date_str])
                    # É por aqui que a seleção sabe qual volta é qual
                    leaf.setData(0, Qt.UserRole, (track, car, rec.lap_id))
                    if not rec.valid:
                        leaf.setForeground(0, QColor("#c98a00"))
                    if best is not None and rec.lap_id == best.lap_id:
                        leaf.setForeground(1, QColor("#00e676"))
                    node.addChild(leaf)

        self.tree.expandToDepth(0)
        self.tree.blockSignals(False)

        if total_laps:
            self.lbl_status.setText(
                f"{total_laps} voltas gravadas · {fmt_bytes(total_bytes)} em disco")
        else:
            self.lbl_status.setText(
                "Nenhuma volta gravada ainda. Rode o dashboard "
                "(ApexView.pyw) e entre na pista.")

    def _selected_records(self):
        """[(track, car, LapRecord)] do que está marcado na árvore."""
        out = []
        for item in self.tree.selectedItems():
            data = item.data(0, Qt.UserRole)
            if not data:
                continue
            track, car, lap_id = data
            rec = self.library.find(track, car, lap_id)
            if rec is not None:
                out.append((track, car, rec))
        return out

    # -- desenho -------------------------------------------------------------

    def on_selection_changed(self):
        self.selected = self._selected_records()[:MAX_LAPS]
        self.redraw()

    def redraw(self):
        for plot in self.plots.values():
            plot.clear()
        for key, cursor in self.cursors.items():
            self.plots[key].addItem(cursor)
        self.map_plot.clear()
        self._loaded = []

        if not self.selected:
            self.lbl_laps.setText("Selecione uma volta à esquerda "
                                  "(Ctrl+clique compara várias)")
            self.lbl_readout.setText("")
            return

        axis_key = self.combo_axis.currentData()
        legend = []

        for i, (track, car, rec) in enumerate(self.selected):
            telemetry = self.library.load_telemetry(track, car, rec)
            if not telemetry:
                continue
            color = LAP_COLORS[i % len(LAP_COLORS)]
            x = telemetry.get(axis_key) or telemetry.get("times") or []
            self._loaded.append((rec, telemetry, x, color))

            for key, _label, scale in CHANNELS:
                values = telemetry.get(key) or []
                n = min(len(x), len(values))
                if n < 2:
                    continue
                self.plots[key].plot(x[:n], [v * scale for v in values[:n]],
                                     pen=pg.mkPen(color, width=1))

            cx, cz = telemetry.get("car_x") or [], telemetry.get("car_z") or []
            if len(cx) >= 2 and len(cz) >= 2:
                n = min(len(cx), len(cz))
                self.map_plot.plot(cx[:n], cz[:n], pen=pg.mkPen(color, width=2))

            legend.append(
                f'<span style="color:{color};">■</span> '
                f'{track} / {car} — Volta {rec.lap_number} '
                f'{rec.lap_time_str}{"" if rec.valid else " ⚠"}{rec.owner_tag}')

        aviso = self._aviso_de_mistura()
        if self._mesma_pista():
            self._draw_delta(axis_key)
        if aviso:
            legend.append(f'<span style="color:{T.WARN};">⚠ {aviso}</span>')
        self.lbl_laps.setText("&nbsp; ".join(legend))

    def _mesma_pista(self) -> bool:
        return len({track for track, _car, _rec in self.selected}) <= 1

    def _aviso_de_mistura(self) -> str:
        """
        O que não dá para comparar entre as voltas marcadas ("" = nada).

        Em pistas diferentes o metro 800 de uma não é o metro 800 da outra: os
        traçados se sobrepõem sem sentido e o delta, que casa as voltas por
        distância, sairia com cara de número certo — por isso nem é desenhado.
        Carros diferentes na mesma pista é comparação legítima, só avisada.
        """
        if not self._mesma_pista():
            return "PISTAS diferentes: sem delta, e os traçados não se comparam"
        if len({car for _track, car, _rec in self.selected}) > 1:
            return "Voltas de carros diferentes"
        return ""

    def _draw_delta(self, axis_key: str):
        """
        Delta das demais voltas contra a PRIMEIRA selecionada, interpolado por
        distância — comparar por tempo daria a diferença errada assim que uma
        volta ficasse para trás da outra.
        """
        plot = self.plots["__delta__"]
        if len(self._loaded) < 2:
            return
        base_rec, base_tel, _bx, _bc = self._loaded[0]
        base_d = base_tel.get("distance") or []
        base_t = base_tel.get("times") or []
        if len(base_d) < 2 or len(base_d) != len(base_t):
            return

        import bisect
        for rec, telemetry, x, color in self._loaded[1:]:
            dists = telemetry.get("distance") or []
            times = telemetry.get("times") or []
            n = min(len(dists), len(times), len(x))
            if n < 2:
                continue
            xs, deltas = [], []
            for i in range(n):
                d = dists[i]
                # Fora da faixa que a base cobre não existe delta: extrapolar
                # inventaria dezenas de segundos numa volta parcial.
                if d < base_d[0] or d > base_d[-1]:
                    continue
                j = bisect.bisect_left(base_d, d)
                if j <= 0:
                    ref = base_t[0]
                elif j >= len(base_d):
                    ref = base_t[-1]
                else:
                    d0, d1 = base_d[j - 1], base_d[j]
                    t0, t1 = base_t[j - 1], base_t[j]
                    ratio = (d - d0) / (d1 - d0) if d1 != d0 else 0.0
                    ref = t0 + ratio * (t1 - t0)
                xs.append(x[i])
                deltas.append(times[i] - ref)
            if len(xs) >= 2:
                plot.plot(xs, deltas, pen=pg.mkPen(color, width=1))
        plot.addLine(y=0, pen=pg.mkPen("#666666", style=Qt.DashLine))

    def _make_mouse_handler(self, plot):
        def handler(pos):
            if not getattr(self, "_loaded", None):
                return
            if not plot.sceneBoundingRect().contains(pos):
                return
            x = plot.getPlotItem().vb.mapSceneToView(pos).x()
            for cursor in self.cursors.values():
                cursor.setValue(x)
            self._update_readout(x)
        return handler

    def _update_readout(self, x: float):
        import bisect
        parts = []
        for rec, telemetry, xs, color in self._loaded:
            if len(xs) < 2:
                continue
            i = min(bisect.bisect_left(xs, x), len(xs) - 1)

            def at(key, scale=1.0, nd=0):
                arr = telemetry.get(key) or []
                return f"{arr[i] * scale:.{nd}f}" if i < len(arr) else "--"

            gears = telemetry.get("gear") or []
            marcha = format_gear(gears[i] if i < len(gears) else None)
            parts.append(
                f'<span style="color:{color};">'
                f'V{rec.lap_number}: {at("speed")} km/h · '
                f'gás {at("gas", 100.0)}% · freio {at("brake", 100.0)}% · '
                f'{marcha} · {at("rpm")} rpm</span>')
        self.lbl_readout.setText("&nbsp;&nbsp;|&nbsp;&nbsp;".join(parts))

    # -- ações ---------------------------------------------------------------

    def on_pin_clicked(self):
        marcadas = self._selected_records()
        if not marcadas:
            return
        for track, car, rec in marcadas:
            self.library.set_pinned(track, car, rec.lap_id, not rec.pinned)
        self.reload_catalog()

    def _confirma_apagar(self, marcadas) -> bool:
        """
        Apagar não tem volta e o botão fica ao lado dos de exportar.

        A resposta padrão é Não: um Enter dado sem ler não apaga nada.
        """
        linhas = [f"• {track} / {car} — Volta {rec.lap_number} · {rec.lap_time_str}"
                  + ("  (fixada)" if rec.pinned else "")
                  for track, car, rec in marcadas[:8]]
        if len(marcadas) > 8:
            linhas.append(f"… e mais {len(marcadas) - 8}")
        quantas = "esta volta" if len(marcadas) == 1 else f"estas {len(marcadas)} voltas"
        return QMessageBox.question(
            self, "Apagar voltas",
            f"Apagar {quantas} do disco? Não dá para desfazer.\n\n" + "\n".join(linhas),
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No) == QMessageBox.Yes

    def on_delete_clicked(self):
        marcadas = self._selected_records()
        if not marcadas or not self._confirma_apagar(marcadas):
            return
        for track, car, rec in marcadas:
            self.library.delete(track, car, rec.lap_id)
        self.selected = []
        self.reload_catalog()
        self.redraw()

    def on_export_csv(self):
        marcadas = self._selected_records()
        if not marcadas:
            return
        track, car, rec = marcadas[0]
        sugerido = f"{track}_{car}_V{rec.lap_number}_{rec.lap_time_str}.csv"
        sugerido = sugerido.replace(":", "-").replace(" ", "_")
        path, _ = QFileDialog.getSaveFileName(
            self, "Exportar volta como CSV", sugerido, "CSV (*.csv)")
        if not path:
            return
        if self.library.export_csv(track, car, rec, path):
            self.lbl_status.setText(f"Exportado: {os.path.basename(path)}")
        else:
            self.lbl_status.setText(f"Falha ao exportar (detalhes em {log_hint()}).")

    def on_export_motec(self):
        marcadas = self._selected_records()
        if not marcadas:
            return
        track, car, rec = marcadas[0]
        sugerido = f"{track}_{car}_V{rec.lap_number}_{rec.lap_time_str}.ld"
        sugerido = sugerido.replace(":", "-").replace(" ", "_")
        path, _ = QFileDialog.getSaveFileName(
            self, "Exportar volta no formato MoTeC i2", sugerido, "MoTeC i2 Log (*.ld)")
        if not path:
            return
        if not path.lower().endswith(".ld"):
            path += ".ld"
        if self.library.export_motec(track, car, rec, path):
            self.lbl_status.setText(f"MoTeC exportado: {os.path.basename(path)}")
        else:
            self.lbl_status.setText(f"Falha ao exportar MoTeC (detalhes em {log_hint()}).")

    def on_generate_report(self):
        marcadas = self._selected_records()
        if not marcadas:
            self.lbl_status.setText("Selecione pelo menos uma volta para gerar o relatório.")
            return
        track, car, rec = marcadas[0]
        ref_rec = None
        if len(marcadas) >= 2:
            if marcadas[1][:2] == (track, car):
                ref_rec = marcadas[1][2]
            else:
                self.lbl_status.setText(
                    "A segunda volta marcada é de outra pista ou carro: o relatório "
                    "usa a melhor volta deste conjunto como referência.")
        dlg = LapReportDialog(self, self.library, track, car, rec, ref_rec=ref_rec)
        dlg.exec_()

    def _on_tree_context_menu(self, pos):
        marcadas = self._selected_records()
        if not marcadas:
            return
        menu = QMenu(self)
        menu.setStyleSheet(f"""
            QMenu {{
                background-color: {T.BG_PANEL}; color: {T.TXT_VALUE};
                border: 1px solid {T.BORDER}; font-size: 11px;
            }}
            QMenu::item {{
                padding: 4px 12px;
            }}
            QMenu::item:selected {{
                background-color: {T.BG_HEADER}; color: #ffffff;
            }}
        """)
        act_studio = menu.addAction("⚡ Abrir no Estúdio Pro (ApexView_POS.pyw)")
        act_report = menu.addAction("📊 Gerar Relatório de Desempenho")
        act_export_apex = menu.addAction("📦 Exportar Pacote de Volta (.apex)")
        act_publish = menu.addAction("📂 Publicar na Pasta Compartilhada")
        act_motec = menu.addAction("Exportar MoTeC (.ld)")
        act_csv = menu.addAction("Exportar CSV")
        menu.addSeparator()
        act_pin = menu.addAction("📌 Fixar / Desafixar")
        act_del = menu.addAction("Apagar")

        action = menu.exec_(self.tree.viewport().mapToGlobal(pos))
        if action == act_studio:
            self.on_open_studio()
        elif action == act_report:
            self.on_generate_report()
        elif action == act_export_apex:
            self.on_export_apex()
        elif action == act_publish:
            self.lbl_status.setText(
                self.shared_laps.publish_now(self._selected_records(), self))
        elif action == act_motec:
            self.on_export_motec()
        elif action == act_csv:
            self.on_export_csv()
        elif action == act_pin:
            self.on_pin_clicked()
        elif action == act_del:
            self.on_delete_clicked()

    def on_import_lap(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "Importar Pacote de Volta", "", APEX_OPEN_FILTER)
        if not path:
            return
        rec = self.library.import_lap_file(path)
        if rec:
            self.reload_catalog()
            self.lbl_status.setText(f"Volta importada com sucesso: {rec.track} · {rec.car} ({rec.lap_time_str})")
        else:
            self.lbl_status.setText("Erro ao importar pacote de volta. Verifique a integridade do arquivo.")

    def on_export_apex(self):
        marcadas = self._selected_records()
        if not marcadas:
            self.lbl_status.setText("Selecione uma volta à esquerda para exportar o pacote .apex.")
            return
        track, car, rec = marcadas[0]
        path, _ = QFileDialog.getSaveFileName(
            self, "Exportar Pacote de Volta (.apex)",
            suggest_apex_filename(track, car, rec), APEX_SAVE_FILTER)
        if not path:
            return
        if self.library.export_lap_file(track, car, rec, path,
                                        driver=self.config.get("driver_name")):
            self.lbl_status.setText(f"Pacote .apex exportado para: {os.path.basename(path)}")
        else:
            self.lbl_status.setText("Erro ao exportar pacote .apex.")

    def on_open_studio(self):
        if self._studio_win is None:
            from ui.telemetry_studio import TelemetryStudioWindow
            self._studio_win = TelemetryStudioWindow(self.library)
        else:
            self._studio_win.reload_catalog()
        marcadas = self._selected_records()
        if marcadas:
            track, car, rec = marcadas[0]
            self._studio_win.load_lap(track, car, rec)
        self._studio_win.show()
        self._studio_win.raise_()
        self._studio_win.activateWindow()

    def closeEvent(self, event):
        # O estúdio aberto daqui vai junto: sozinho, ele manteria o processo
        # (e o replay) vivos depois de a janela principal sumir.
        if self._studio_win is not None:
            self._studio_win.close()
        self.shared_laps.close()
        super().closeEvent(event)

    def _on_main_tab_changed(self, index: int):
        if index == 1:
            self.update_stint_analysis()

    def _build_stint_view(self) -> QWidget:
        panel = QWidget()
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(6, 6, 6, 6)
        layout.setSpacing(6)

        header = QHBoxLayout()
        lbl_info = QLabel("ANÁLISE DE STINT: DEGRADAÇÃO DE PNEUS, RITMO & JANELA DE BOX")
        lbl_info.setFont(T.f_title(10))
        lbl_info.setStyleSheet(f"color: {T.TXT_TITLE};")
        header.addWidget(lbl_info, 1)

        self.btn_refresh_stint = QPushButton("RECALCULAR STINT")
        self.btn_refresh_stint.setCursor(Qt.PointingHandCursor)
        self.btn_refresh_stint.clicked.connect(self.update_stint_analysis)
        self.btn_refresh_stint.setStyleSheet(f"""
            QPushButton {{
                background-color: {T.BG_INSET}; color: #00e5ff;
                border: 1px solid #00e5ff; padding: 4px 10px; font-weight: bold; font-size: 11px;
            }}
            QPushButton:hover {{ background-color: #00e5ff; color: #000; }}
        """)
        header.addWidget(self.btn_refresh_stint)
        layout.addLayout(header)

        body = QSplitter(Qt.Vertical)

        # Gráficos de Stint
        charts_split = QSplitter(Qt.Horizontal)

        # 1. Gráfico de Desgaste dos 4 Pneus
        self.plot_tyre_wear = pg.PlotWidget()
        self.plot_tyre_wear.showGrid(x=True, y=True, alpha=0.15)
        self.plot_tyre_wear.setLabel('left', "Desgaste (%)")
        self.plot_tyre_wear.setLabel('bottom', "Volta do Stint")
        self.plot_tyre_wear.setYRange(0, 105)
        self.plot_tyre_wear.addLegend()
        self.curve_wear_fl = self.plot_tyre_wear.plot(pen=pg.mkPen("#00e5ff", width=2), name="FL (D.Esq)")
        self.curve_wear_fr = self.plot_tyre_wear.plot(pen=pg.mkPen("#00e676", width=2), name="FR (D.Dir)")
        self.curve_wear_rl = self.plot_tyre_wear.plot(pen=pg.mkPen("#ffd600", width=2), name="RL (T.Esq)")
        self.curve_wear_rr = self.plot_tyre_wear.plot(pen=pg.mkPen("#ff5252", width=2), name="RR (T.Dir)")
        self.line_cliff = pg.InfiniteLine(pos=40, angle=0, pen=pg.mkPen("#ff1744", width=1.5, style=Qt.DashLine))
        self.plot_tyre_wear.addItem(self.line_cliff)
        charts_split.addWidget(self.plot_tyre_wear)

        # 2. Gráfico de Ritmo e Degradação
        self.plot_pace = pg.PlotWidget()
        self.plot_pace.showGrid(x=True, y=True, alpha=0.15)
        self.plot_pace.setLabel('left', "Tempo de Volta (s)")
        self.plot_pace.setLabel('bottom', "Volta do Stint")
        self.plot_pace.addLegend()
        self.curve_pace_pts = self.plot_pace.plot(pen=None, symbol='o', symbolSize=7,
                                                  symbolBrush=pg.mkBrush("#00e5ff"), name="Tempo Real")
        self.curve_pace_trend = self.plot_pace.plot(pen=pg.mkPen("#ff9100", width=2, style=Qt.DashLine),
                                                    name="Regressão Degradação")
        charts_split.addWidget(self.plot_pace)

        # 3. Gráfico de Combustível
        self.plot_fuel = pg.PlotWidget()
        self.plot_fuel.showGrid(x=True, y=True, alpha=0.15)
        self.plot_fuel.setLabel('left', "Combustível (L)")
        self.plot_fuel.setLabel('bottom', "Volta do Stint")
        self.plot_fuel.addLegend()
        self.curve_fuel_level = self.plot_fuel.plot(pen=pg.mkPen("#76ff03", width=2), name="Nível (L)")
        self.curve_fuel_burn = self.plot_fuel.plot(pen=pg.mkPen("#ffab00", width=1.8, style=Qt.DotLine), name="Consumo (L/v)")
        charts_split.addWidget(self.plot_fuel)

        body.addWidget(charts_split)

        # Card de Estratégia de Parada
        self.card_strategy = QFrame()
        self.card_strategy.setStyleSheet(f"""
            QFrame {{
                background-color: {T.BG_INSET};
                border: 1px solid {T.BORDER};
                padding: 8px;
            }}
        """)
        strat_lay = QVBoxLayout(self.card_strategy)
        strat_lay.setContentsMargins(10, 8, 10, 8)
        strat_lay.setSpacing(4)

        lbl_strat_title = QLabel("📋 RECOMENDAÇÃO DE ESTRATÉGIA DE BOX & PIT WINDOW")
        lbl_strat_title.setFont(T.f_title(9))
        lbl_strat_title.setStyleSheet("color: #00e5ff;")
        strat_lay.addWidget(lbl_strat_title)

        self.lbl_strat_summary = QLabel("Selecione uma sessão ou volta com histórico à esquerda para gerar a projeção.")
        self.lbl_strat_summary.setFont(QFont(T.FONT_MONO, 10))
        self.lbl_strat_summary.setStyleSheet(f"color: {T.TXT_VALUE};")
        self.lbl_strat_summary.setWordWrap(True)
        strat_lay.addWidget(self.lbl_strat_summary)

        body.addWidget(self.card_strategy)
        body.setSizes([580, 160])

        layout.addWidget(body, 1)
        return panel

    def update_stint_analysis(self):
        avisos_ui = []
        lap_id = ""         # vazio = o stint mais longo da lista
        marcadas = self._selected_records()
        if not marcadas:
            all_recs = self.library.all_records()
            if not all_recs:
                self.lbl_strat_summary.setText("Nenhuma volta disponível no catálogo para calcular o stint.")
                return
            # A sessão mais recente do PILOTO; só há voltas de outros, vale delas
            rec = max(all_recs, key=lambda r: (not r.imported, r.timestamp))
            track, car = rec.track, rec.car
            session_laps = [r for r in all_recs if r.track == track and r.car == car and r.session_id == rec.session_id]
            avisos_ui.append(f"Nenhuma volta marcada: mostrando a sessão mais recente ({track} · {car}).")
        else:
            track, car, rec = marcadas[0]
            # Voltas do piloto e de amigos nunca formam o mesmo stint
            all_combo = [r for r in self.library.records(track, car)
                         if (r.imported, r.driver) == (rec.imported, rec.driver)]
            session_laps = [r for r in all_combo if r.session_id == rec.session_id]
            lap_id = rec.lap_id
            if len(session_laps) < 2:
                # Uma volta não é um stint. Vale o mais longo gravado com este
                # carro nesta pista, dito na tela: não é o da volta marcada.
                session_laps, lap_id = all_combo, ""
                avisos_ui.append(
                    "A sessão marcada tem menos de 2 voltas: mostrando o stint mais longo "
                    "gravado com este carro nesta pista.")

        if not session_laps:
            self.lbl_strat_summary.setText("Nenhuma volta gravada nesta sessão para análise de stint.")
            return

        from core.stint_analysis import analyze_stint
        result = analyze_stint(track, car, session_laps, self.library, lap_id=lap_id)

        if not result.laps_data:
            self.lbl_strat_summary.setText("Voltas incompletas ou sem telemetria suficiente para traçar tendências.")
            return

        # Eixo X: a volta DENTRO do stint (1, 2, 3...), que é o mesmo número em
        # que a janela de box e o cliff são projetados. Usar o contador da
        # sessão aqui faria o texto falar de uma volta que o gráfico não mostra.
        laps_x = [float(i + 1) for i in range(len(result.laps_data))]

        # Pneus — volta sem o canal simplesmente não vira ponto no gráfico.
        medidas = [(i + 1.0, l) for i, l in enumerate(result.laps_data) if l.wear_measured]
        wear_x = [x for x, _ in medidas]
        for curva, roda in ((self.curve_wear_fl, 0), (self.curve_wear_fr, 1),
                            (self.curve_wear_rl, 2), (self.curve_wear_rr, 3)):
            curva.setData(wear_x, [l.tyre_wear[roda] for _, l in medidas])
        self.line_cliff.setPos(result.cliff_threshold_pct)

        # Ritmo e Degradação
        times_y = [l.lap_time_s for l in result.laps_data]
        self.curve_pace_pts.setData(laps_x, times_y)
        if result.r2_time_deg > 0:
            trend_y = [result.base_lap_time_s + (result.time_deg_slope_s * x) for x in laps_x]
            self.curve_pace_trend.setData(laps_x, trend_y)
        else:
            self.curve_pace_trend.setData([], [])

        # Combustível
        fuel = [(i + 1.0, l) for i, l in enumerate(result.laps_data) if l.fuel_measured]
        fuel_x = [x for x, _ in fuel]
        self.curve_fuel_level.setData(fuel_x, [l.fuel_level for _, l in fuel])
        self.curve_fuel_burn.setData(fuel_x, [l.fuel_used for _, l in fuel])

        cabecalho = (
            f"🏎️ Pista: {result.track}  ·  Carro: {result.car}  ·  Voltas no Stint: {result.total_laps_analyzed}"
        )
        corpo = result.recommendation_text
        for aviso in avisos_ui:
            corpo += f"\n• ⚠ {aviso}"
        txt = (
            f"{cabecalho}\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"{corpo}"
        )
        self.lbl_strat_summary.setText(txt)


def main():
    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    # Retenção desligada de propósito: esta tela só lê. Apagar volta aqui é
    # sempre decisão explícita, pelo botão APAGAR.
    library = LapLibrary(retention=RetentionPolicy(enabled=False))
    window = LapAnalysisWindow(library)
    window.show()
    sys.exit(app.exec_())


if __name__ == "__main__":
    main()
