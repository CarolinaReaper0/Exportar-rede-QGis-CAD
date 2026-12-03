# -*- coding: utf-8 -*-
"""
Exportar para DXF SAA - plugin para QGIS 3.x

Ponto de entrada chamado pelo QGIS ao carregar o plugin.
"""


def classFactory(iface):  # noqa: N802 (nome exigido pelo QGIS)
    """Carrega a classe principal do plugin.

    :param iface: instância de QgsInterface fornecida pelo QGIS.
    """
    from .main_plugin import ExportarDxfSaaPlugin
    return ExportarDxfSaaPlugin(iface)
