# -*- coding: utf-8 -*-
"""
main_plugin.py - Classe principal do plugin (interface com o QGIS).

* Cria o botão "Exportar para DXF SAA" em uma barra de ferramentas própria.
* Botão direito no botão -> menu com "Configurações" e "Pré-visualizar".
* Menu Complementos > Exportar para DXF SAA > (Exportar / Pré-visualizar / Configurações).
* Orquestra o fluxo: camadas -> validação -> arquivo -> exportação -> relatório.
"""
from __future__ import annotations

import os

from qgis.core import Qgis, QgsMessageLog, QgsVectorLayer, QgsWkbTypes
from qgis.PyQt.QtCore import Qt
from qgis.PyQt.QtGui import QIcon
from qgis.PyQt.QtWidgets import (
    QAction,
    QApplication,
    QFileDialog,
    QMenu,
    QMessageBox,
    QProgressDialog,
)

from .config_manager import ConfigManager
from .dxf_exporter import (
    LOG_TAG,
    DxfExporter,
    ExportError,
    format_exception,
    import_ezdxf,
    install_ezdxf,
)
from .report_dialog import ReportDialog
from .rules_engine import sanitize_layer_name
from .settings_dialog import SettingsDialog

PLUGIN_DIR = os.path.dirname(os.path.abspath(__file__))
TITLE = "Exportar para DXF SAA"
MENU = "&Exportar para DXF SAA"


class ExportarDxfSaaPlugin(object):
    def __init__(self, iface):
        self.iface = iface
        self.toolbar = None
        self.action_export = None
        self.action_preview = None
        self.action_settings = None
        self.context_menu = None

    # ================================================================== #
    # Ciclo de vida do plugin
    # ================================================================== #
    def initGui(self):  # noqa: N802
        main = self.iface.mainWindow()
        icon = QIcon(os.path.join(PLUGIN_DIR, "icon.png"))

        self.action_export = QAction(icon, TITLE, main)
        self.action_export.setToolTip("%s - clique com o botão direito para configurar" % TITLE)
        self.action_export.triggered.connect(self.run_export)

        self.action_preview = QAction("Pré-visualizar layers DXF", main)
        self.action_preview.triggered.connect(lambda: self.preview_layers())

        self.action_settings = QAction("Configurações", main)
        self.action_settings.triggered.connect(self.open_settings)

        # Barra de ferramentas própria
        self.toolbar = self.iface.addToolBar(TITLE)
        self.toolbar.setObjectName("ExportarDxfSaaToolbar")
        self.toolbar.addAction(self.action_export)

        # Menu de contexto (botão direito) no botão da barra
        self.context_menu = QMenu(main)
        self.context_menu.addAction(self.action_settings)
        self.context_menu.addAction(self.action_preview)
        button = self.toolbar.widgetForAction(self.action_export)
        if button is not None:
            button.setContextMenuPolicy(Qt.CustomContextMenu)
            button.customContextMenuRequested.connect(
                lambda pos, b=button: self.context_menu.exec_(b.mapToGlobal(pos))
            )

        # Menu Complementos > Exportar para DXF SAA
        self.iface.addPluginToMenu(MENU, self.action_export)
        self.iface.addPluginToMenu(MENU, self.action_preview)
        self.iface.addPluginToMenu(MENU, self.action_settings)

    def unload(self):
        for action in (self.action_export, self.action_preview, self.action_settings):
            if action is not None:
                self.iface.removePluginMenu(MENU, action)
        if self.toolbar is not None:
            self.iface.mainWindow().removeToolBar(self.toolbar)
            self.toolbar.deleteLater()
            self.toolbar = None
        self.context_menu = None

    # ================================================================== #
    # Utilidades de interface
    # ================================================================== #
    def _message(self, text, level=Qgis.Info, duration=6):
        self.iface.messageBar().pushMessage(TITLE, text, level=level, duration=duration)

    def _active_layer_fields(self):
        layer = self.iface.activeLayer()
        if isinstance(layer, QgsVectorLayer):
            return [f.name() for f in layer.fields()]
        return []

    def _selected_line_layers(self):
        """Camadas lineares selecionadas no painel Camadas (ou a camada ativa)."""
        view = self.iface.layerTreeView()
        selected = list(view.selectedLayers()) if view is not None else []
        if not selected and self.iface.activeLayer() is not None:
            selected = [self.iface.activeLayer()]

        lines, ignored = [], []
        for layer in selected:
            if (
                isinstance(layer, QgsVectorLayer)
                and layer.isValid()
                and layer.geometryType() == QgsWkbTypes.LineGeometry
            ):
                lines.append(layer)
            else:
                ignored.append(layer.name())
        if ignored and lines:
            self._message("Camadas ignoradas (não lineares): %s" % ", ".join(ignored),
                          Qgis.Warning, 8)
        return lines

    def _get_layers_or_warn(self):
        layers = self._selected_line_layers()
        if not layers:
            QMessageBox.warning(
                self.iface.mainWindow(), TITLE,
                "Nenhuma camada linear selecionada.\n\n"
                "Selecione no painel Camadas uma ou mais camadas de linhas "
                "(ex.: RDA-Trechos) e clique novamente."
            )
        return layers

    # ================================================================== #
    # Dependência ezdxf
    # ================================================================== #
    def _ensure_ezdxf(self):
        if import_ezdxf() is not None:
            return True
        main = self.iface.mainWindow()
        reply = QMessageBox.question(
            main, TITLE,
            "A biblioteca Python 'ezdxf', necessária para gerar o DXF, não está instalada.\n\n"
            "Deseja instalá-la agora na pasta do plugin? (requer conexão com a internet)"
        )
        if reply == QMessageBox.Yes:
            QApplication.setOverrideCursor(Qt.WaitCursor)
            try:
                ok, output = install_ezdxf()
            finally:
                QApplication.restoreOverrideCursor()
            if ok and import_ezdxf() is not None:
                QMessageBox.information(main, TITLE, "ezdxf instalado com sucesso.")
                return True
            QgsMessageLog.logMessage(output, LOG_TAG, Qgis.Warning)
            detail = "Falha na instalação automática.\n\n" + output[-600:] + "\n\n"
        else:
            detail = ""
        QMessageBox.critical(
            main, TITLE,
            detail + "Instale manualmente:\n"
            "  - Windows: abra o 'OSGeo4W Shell' e execute:  python -m pip install ezdxf\n"
            "  - Linux/macOS: python3 -m pip install ezdxf (no mesmo Python do QGIS)\n\n"
            "Depois reinicie o QGIS."
        )
        return False

    # ================================================================== #
    # Configurações
    # ================================================================== #
    def open_settings(self):
        dialog = SettingsDialog(
            self.iface.mainWindow(),
            preview_callback=lambda cfg: self.preview_layers(cfg),
            field_names=self._active_layer_fields(),
        )
        dialog.exec_()

    # ================================================================== #
    # Pré-visualização
    # ================================================================== #
    def preview_layers(self, config=None):
        """Mostra as layers CAD que seriam criadas, sem gravar arquivo."""
        main = self.iface.mainWindow()
        config = config or ConfigManager.load()
        layers = self._get_layers_or_warn()
        if not layers:
            return
        exporter = DxfExporter(config)
        errors = exporter.validate(layers)
        if errors:
            QMessageBox.critical(main, TITLE, "\n\n".join(errors))
            return
        try:
            report = self._run_with_progress(
                exporter, layers, None, bool(config["opcoes"].get("somente_selecionadas"))
            )
        except Exception as exc:  # noqa: BLE001
            self._fail(exc)
            return
        if report.cancelled:
            return
        ReportDialog(
            report, main, title="%s - Pré-visualização" % TITLE,
            headline="Pré-visualização: nenhum arquivo foi gerado.", confirm=False
        ).exec_()

    # ================================================================== #
    # Exportação
    # ================================================================== #
    def run_export(self):
        main = self.iface.mainWindow()

        if not self._ensure_ezdxf():
            return

        try:
            config = ConfigManager.load()
        except RuntimeError as exc:
            QMessageBox.critical(main, TITLE, str(exc))
            return

        layers = self._get_layers_or_warn()
        if not layers:
            return

        exporter = DxfExporter(config)
        errors = exporter.validate(layers)
        if errors:
            QMessageBox.critical(
                main, TITLE,
                "\n\n".join(errors) + "\n\nAjuste os nomes em: botão direito > Configurações."
            )
            return

        only_selected = bool(config["opcoes"].get("somente_selecionadas"))

        # Pré-visualização opcional
        if config["opcoes"].get("mostrar_preview"):
            try:
                preview = self._run_with_progress(exporter, layers, None, only_selected)
            except Exception as exc:  # noqa: BLE001
                self._fail(exc)
                return
            if preview.cancelled:
                return
            dlg = ReportDialog(
                preview, main, title="%s - Pré-visualização" % TITLE,
                headline="Confirme as layers que serão criadas.", confirm=True
            )
            if dlg.exec_() != dlg.Accepted:
                return

        # Escolha do arquivo
        path = self._ask_output_path(layers)
        if not path:
            return

        # Exportação
        try:
            report = self._run_with_progress(exporter, layers, path, only_selected)
        except ExportError as exc:
            QMessageBox.critical(main, TITLE, str(exc))
            return
        except Exception as exc:  # noqa: BLE001
            self._fail(exc)
            return

        if report.cancelled:
            self._message("Exportação cancelada.", Qgis.Warning)
            return

        if report.exported == 0:
            self._message("Nenhuma feição foi exportada. Veja o relatório.", Qgis.Warning, 10)
            headline = "Nenhuma feição foi exportada."
        else:
            self._message("Exportação concluída com sucesso.", Qgis.Success, 8)
            headline = "Exportação concluída com sucesso."
            if report.issues:
                headline += " (com inconsistências - veja a aba correspondente)"

        ReportDialog(
            report, main, title="%s - Relatório" % TITLE, headline=headline, confirm=False
        ).exec_()

    # ------------------------------------------------------------------ #
    def _ask_output_path(self, layers):
        main = self.iface.mainWindow()
        name = sanitize_layer_name(layers[0].name()) if len(layers) == 1 else "rede_saa"
        start = os.path.join(ConfigManager.last_dir() or os.path.expanduser("~"), name + ".dxf")
        path, _ = QFileDialog.getSaveFileName(
            main, "Salvar arquivo DXF", start, "AutoCAD DXF (*.dxf)"
        )
        if not path:
            return None
        if not path.lower().endswith(".dxf"):
            path += ".dxf"
        ConfigManager.set_last_dir(os.path.dirname(path))
        return path

    def _run_with_progress(self, exporter, layers, path, only_selected):
        main = self.iface.mainWindow()
        dialog = QProgressDialog(
            "Processando feições..." if path is None else "Exportando feições...",
            "Cancelar", 0, 100, main
        )
        dialog.setWindowTitle(TITLE)
        dialog.setWindowModality(Qt.WindowModal)
        dialog.setMinimumDuration(400)

        def progress(done, total):
            dialog.setMaximum(max(total, 1))
            dialog.setValue(done)
            QApplication.processEvents()
            return not dialog.wasCanceled()

        try:
            return exporter.run(layers, path, only_selected, progress)
        finally:
            dialog.close()

    def _fail(self, exc):
        QgsMessageLog.logMessage(format_exception(exc), LOG_TAG, Qgis.Critical)
        QMessageBox.critical(
            self.iface.mainWindow(), TITLE,
            "Ocorreu um erro inesperado:\n%s\n\nDetalhes no painel de mensagens de log "
            "do QGIS (aba '%s')." % (exc, LOG_TAG)
        )
