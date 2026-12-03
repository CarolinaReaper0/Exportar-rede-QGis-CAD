# -*- coding: utf-8 -*-
"""
report_dialog.py - Janela de pré-visualização das layers e relatório final.

Uma única classe atende aos dois usos:
* ``confirm=True``  -> pré-visualização com botões "Exportar" / "Cancelar".
* ``confirm=False`` -> relatório final (ou pré-visualização somente leitura).
"""
from __future__ import annotations

from qgis.PyQt.QtCore import Qt
from qgis.PyQt.QtGui import QBrush, QColor, QFont
from qgis.PyQt.QtWidgets import (
    QApplication,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
)


def aci_to_qcolor(aci):
    """Converte um índice de cor ACI do AutoCAD em QColor (se o ezdxf existir)."""
    try:
        from ezdxf import colors
        rgb = colors.aci2rgb(int(aci))
        return QColor(rgb[0], rgb[1], rgb[2])
    except Exception:  # noqa: BLE001
        return None


class ReportDialog(QDialog):
    def __init__(self, report, parent=None, title="Relatório", headline="", confirm=False):
        super().__init__(parent)
        self.report = report
        self.setWindowTitle(title)
        self.resize(880, 560)

        root = QVBoxLayout(self)

        head = QLabel(headline)
        font = QFont(head.font())
        font.setBold(True)
        font.setPointSize(font.pointSize() + 2)
        head.setFont(font)
        head.setWordWrap(True)
        root.addWidget(head)

        verb = "Previstas" if report.dry_run else "Exportadas"
        summary = QLabel(
            "Feições lidas: %d   |   %s: %d   |   Ignoradas: %d   |   Layers CAD: %d   |   "
            "Inconsistências: %d"
            % (report.total, verb, report.exported, report.skipped,
               len(report.layers), report.issue_count)
        )
        summary.setWordWrap(True)
        root.addWidget(summary)
        if report.output_path:
            path_label = QLabel("Arquivo: %s" % report.output_path)
            path_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
            path_label.setWordWrap(True)
            root.addWidget(path_label)

        tabs = QTabWidget()
        tabs.addTab(self._layers_table(), "Layers CAD (%d)" % len(report.layers))
        tabs.addTab(self._issues_table(), "Inconsistências (%d)" % len(report.issues))
        tabs.addTab(self._log_view(), "Log")
        if report.issues:
            tabs.setCurrentIndex(0)
        root.addWidget(tabs, 1)

        buttons = QHBoxLayout()
        btn_copy = QPushButton("Copiar relatório")
        btn_copy.clicked.connect(self._copy)
        btn_save = QPushButton("Salvar relatório...")
        btn_save.clicked.connect(self._save)
        buttons.addWidget(btn_copy)
        buttons.addWidget(btn_save)
        buttons.addStretch(1)
        if confirm:
            btn_ok = QPushButton("Exportar")
            btn_ok.setDefault(True)
            btn_ok.clicked.connect(self.accept)
            btn_cancel = QPushButton("Cancelar")
            btn_cancel.clicked.connect(self.reject)
            buttons.addWidget(btn_ok)
            buttons.addWidget(btn_cancel)
        else:
            btn_close = QPushButton("Fechar")
            btn_close.setDefault(True)
            btn_close.clicked.connect(self.accept)
            buttons.addWidget(btn_close)
        root.addLayout(buttons)

    # ------------------------------------------------------------------ #
    def _layers_table(self):
        headers = ["Layer CAD", "Cor ACI", "Descrição da cor", "Tipo de linha",
                   "Espessura (mm)", "Feições"]
        table = QTableWidget(len(self.report.layers), len(headers))
        table.setHorizontalHeaderLabels(headers)
        table.setEditTriggers(QTableWidget.NoEditTriggers)
        table.setSelectionBehavior(QTableWidget.SelectRows)
        table.verticalHeader().setVisible(False)

        rows = sorted(self.report.layers.values(), key=lambda s: s.definition.name)
        for row, summ in enumerate(rows):
            d = summ.definition
            values = [d.name, str(d.color), d.description, d.linetype,
                      "%.2f" % d.lineweight_mm, str(summ.count)]
            for col, text in enumerate(values):
                item = QTableWidgetItem(text)
                if col >= 4:
                    item.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                table.setItem(row, col, item)
            color = aci_to_qcolor(d.color)
            if color is not None:
                table.item(row, 1).setBackground(QBrush(color))
                luminance = 0.299 * color.red() + 0.587 * color.green() + 0.114 * color.blue()
                table.item(row, 1).setForeground(
                    QBrush(QColor(0, 0, 0) if luminance > 140 else QColor(255, 255, 255))
                )
        table.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        for col in range(1, len(headers)):
            table.horizontalHeader().setSectionResizeMode(col, QHeaderView.ResizeToContents)
        return table

    def _issues_table(self):
        headers = ["Ocorrências", "Inconsistência", "Exemplos"]
        table = QTableWidget(len(self.report.issues), len(headers))
        table.setHorizontalHeaderLabels(headers)
        table.setEditTriggers(QTableWidget.NoEditTriggers)
        table.verticalHeader().setVisible(False)
        for row, (msg, entry) in enumerate(self.report.issues.items()):
            table.setItem(row, 0, QTableWidgetItem(str(entry["count"])))
            table.setItem(row, 1, QTableWidgetItem(msg))
            table.setItem(row, 2, QTableWidgetItem("; ".join(entry["examples"])))
        table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeToContents)
        table.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        table.horizontalHeader().setSectionResizeMode(2, QHeaderView.Stretch)
        return table

    def _log_view(self):
        view = QPlainTextEdit()
        view.setReadOnly(True)
        view.setPlainText(self.report.to_text())
        font = QFont("Consolas")
        font.setStyleHint(QFont.Monospace)
        view.setFont(font)
        return view

    # ------------------------------------------------------------------ #
    def _copy(self):
        QApplication.clipboard().setText(self.report.to_text())

    def _save(self):
        path, _ = QFileDialog.getSaveFileName(
            self, "Salvar relatório", "relatorio_dxf_saa.txt", "Texto (*.txt)"
        )
        if path:
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(self.report.to_text())
