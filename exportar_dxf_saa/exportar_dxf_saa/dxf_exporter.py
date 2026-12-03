# -*- coding: utf-8 -*-
"""
dxf_exporter.py - Leitura das camadas do QGIS e geração do arquivo DXF.

Responsabilidades
-----------------
* Validar camadas e campos configurados.
* Percorrer as feições, tratar atributos (rules_engine) e resolver a layer CAD.
* Criar as layers CAD (cor, espessura, tipo de linha) e gravar as polilinhas
  (LWPOLYLINE) usando a biblioteca ezdxf (DXF R2018 por padrão).
* Produzir um relatório (ExportReport) com contagens, layers e inconsistências.

A mesma rotina serve para a pré-visualização (``output_path=None``): nada é
gravado, apenas o relatório é calculado.
"""
from __future__ import annotations

import importlib
import os
import shutil
import subprocess
import sys
import traceback
from collections import Counter, OrderedDict
from datetime import datetime
from typing import Callable, Dict, List, Optional

from qgis.core import (
    NULL,
    Qgis,
    QgsFeatureRequest,
    QgsGeometry,
    QgsMessageLog,
    QgsUnitTypes,
    QgsVectorLayer,
    QgsWkbTypes,
)

from .rules_engine import (
    FIELD_KEYS,
    FIELD_LABELS,
    CadLayerDef,
    CadLayerResolver,
    RulesEngine,
)

LOG_TAG = "Exportar para DXF SAA"
PLUGIN_DIR = os.path.dirname(os.path.abspath(__file__))
EXT_LIBS_DIR = os.path.join(PLUGIN_DIR, "ext_libs")

# Padrões de tipos de linha usados caso o ezdxf não os traga prontos.
_FALLBACK_LINETYPES = {
    "DASHED2": ("Dashed (.5x) __ __ __ __ __", [0.25, 0.125, -0.125]),
    "DASHDOT": ("Dash dot __ . __ . __ . __", [1.4, 0.5, -0.2, 0.0, -0.2]),
    "DASHED": ("Dashed __ __ __ __ __", [0.75, 0.5, -0.25]),
}


class ExportError(Exception):
    """Erro de exportação com mensagem amigável ao usuário."""


# ---------------------------------------------------------------------- #
# Dependência: ezdxf
# ---------------------------------------------------------------------- #
def _register_ext_libs():
    """Permite usar bibliotecas instaladas na pasta ext_libs do plugin."""
    if os.path.isdir(EXT_LIBS_DIR) and EXT_LIBS_DIR not in sys.path:
        sys.path.append(EXT_LIBS_DIR)


_register_ext_libs()


def import_ezdxf():
    """Importa o ezdxf; devolve None se não estiver disponível."""
    _register_ext_libs()
    try:
        import ezdxf  # noqa: F401
        return ezdxf
    except Exception:  # ImportError ou erro de dependência interna
        return None


def _find_python() -> Optional[str]:
    """Localiza um interpretador Python capaz de executar o pip."""
    candidates = []
    exe = sys.executable or ""
    if "python" in os.path.basename(exe).lower():
        candidates.append(exe)
    if os.name == "nt":
        candidates.append(os.path.join(sys.exec_prefix, "python.exe"))
        candidates.append(os.path.join(sys.exec_prefix, "..", "..", "bin", "python3.exe"))
        candidates.append(os.path.join(sys.exec_prefix, "..", "..", "bin", "python.exe"))
    else:
        candidates.append(os.path.join(sys.exec_prefix, "bin", "python3"))
    for name in ("python3", "python"):
        found = shutil.which(name)
        if found:
            candidates.append(found)
    for path in candidates:
        if path and os.path.isfile(path):
            return os.path.normpath(path)
    return None


def install_ezdxf():
    """Instala o ezdxf (e dependências puras) na pasta ext_libs do plugin.

    O numpy não é instalado (já acompanha o QGIS), evitando conflitos.
    Retorna (sucesso, saída_do_pip).
    """
    python = _find_python()
    if not python:
        return False, "Interpretador Python não localizado."
    os.makedirs(EXT_LIBS_DIR, exist_ok=True)
    cmd = [
        python, "-m", "pip", "install", "--upgrade", "--no-deps",
        "--target", EXT_LIBS_DIR,
        "ezdxf", "pyparsing", "typing_extensions", "fonttools",
    ]
    kwargs = {}
    if os.name == "nt":
        kwargs["creationflags"] = 0x08000000  # CREATE_NO_WINDOW
    try:
        proc = subprocess.run(
            cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            universal_newlines=True, timeout=600, **kwargs
        )
    except Exception as exc:  # noqa: BLE001
        return False, str(exc)
    _register_ext_libs()
    importlib.invalidate_caches()
    return proc.returncode == 0, (proc.stdout or "")[-2000:]


# ---------------------------------------------------------------------- #
# Relatório
# ---------------------------------------------------------------------- #
class LayerSummary(object):
    def __init__(self, definition: CadLayerDef):
        self.definition = definition
        self.count = 0


class ExportReport(object):
    """Resultado do processamento (exportação ou pré-visualização)."""

    MAX_EXAMPLES = 5

    def __init__(self, dry_run: bool = False):
        self.dry_run = dry_run
        self.layers: "OrderedDict[str, LayerSummary]" = OrderedDict()
        self.total = 0
        self.exported = 0
        self.skipped = 0
        self.cancelled = False
        self.output_path = ""
        self.profile_name = ""
        self.source_layers: List[str] = []
        self.issues: "OrderedDict[str, dict]" = OrderedDict()
        self.rule_hits: Counter = Counter()
        self.log: List[str] = []

    # -- registro ---------------------------------------------------- #
    def log_msg(self, text: str):
        line = "[%s] %s" % (datetime.now().strftime("%H:%M:%S"), text)
        self.log.append(line)
        QgsMessageLog.logMessage(text, LOG_TAG, Qgis.Info)

    def add_issue(self, message: str, context: Optional[str] = None):
        entry = self.issues.setdefault(message, {"count": 0, "examples": []})
        entry["count"] += 1
        if context and len(entry["examples"]) < self.MAX_EXAMPLES:
            entry["examples"].append(context)

    # -- apresentação ------------------------------------------------ #
    @property
    def issue_count(self) -> int:
        return sum(e["count"] for e in self.issues.values())

    def to_text(self) -> str:
        title = "PRÉ-VISUALIZAÇÃO" if self.dry_run else "RELATÓRIO DE EXPORTAÇÃO"
        out = [
            "%s - Exportar para DXF SAA" % title,
            "Data: %s" % datetime.now().strftime("%d/%m/%Y %H:%M:%S"),
        ]
        if self.output_path:
            out.append("Arquivo: %s" % self.output_path)
        out += [
            "Perfil: %s" % self.profile_name,
            "Camadas de origem: %s" % ", ".join(self.source_layers),
            "",
            "Feições lidas: %d" % self.total,
            "Feições %s: %d" % ("previstas" if self.dry_run else "exportadas", self.exported),
            "Feições ignoradas: %d" % self.skipped,
            "",
            "Layers CAD (%d):" % len(self.layers),
        ]
        for summ in self.layers.values():
            d = summ.definition
            out.append(
                "  - %s | ACI %d | %s | %.2f mm | %d feição(ões)"
                % (d.name, d.color, d.linetype, d.lineweight_mm, summ.count)
            )
        out += ["", "Inconsistências (%d tipo(s), %d ocorrência(s)):"
                % (len(self.issues), self.issue_count)]
        if not self.issues:
            out.append("  Nenhuma.")
        for msg, entry in self.issues.items():
            ex = "; ".join(entry["examples"])
            out.append("  - [%dx] %s%s" % (entry["count"], msg, " (ex.: %s)" % ex if ex else ""))
        if self.rule_hits:
            out += ["", "Regras aplicadas:"]
            for desc, n in self.rule_hits.most_common():
                out.append("  - %s: %dx" % (desc, n))
        out += ["", "Log:"] + ["  " + line for line in self.log]
        return "\n".join(out)


# ---------------------------------------------------------------------- #
# Utilidades
# ---------------------------------------------------------------------- #
def clean_value(value) -> str:
    """Converte um valor de atributo do QGIS (inclusive NULL) em texto."""
    if value is None:
        return ""
    try:
        if value == NULL:
            return ""
    except Exception:  # noqa: BLE001
        pass
    if hasattr(value, "isNull") and callable(value.isNull) and value.isNull():
        return ""
    return str(value).strip()


def line_parts(geometry: Optional[QgsGeometry]) -> List[list]:
    """Converte uma geometria linear em lista de partes [(x, y), ...]."""
    if geometry is None or geometry.isNull() or geometry.isEmpty():
        return []
    if QgsWkbTypes.isCurvedType(geometry.wkbType()):
        geometry = QgsGeometry(geometry)
        geometry.convertToStraightSegment()
    if QgsWkbTypes.geometryType(geometry.wkbType()) != QgsWkbTypes.LineGeometry:
        return []
    raw = geometry.asMultiPolyline() if geometry.isMultipart() else [geometry.asPolyline()]
    parts = []
    for line in raw:
        pts = [(p.x(), p.y()) for p in line]
        if len(pts) >= 2:
            parts.append(pts)
    return parts


# ---------------------------------------------------------------------- #
# Exportador
# ---------------------------------------------------------------------- #
class DxfExporter(object):
    """Processa camadas lineares e grava o DXF."""

    def __init__(self, config: dict):
        self.config = config
        self.profile = config["perfis"][config["perfil_ativo"]]
        self.options = config.get("opcoes", {})
        self.field_names: Dict[str, str] = self.profile.get("campos", {})
        self.engine = RulesEngine(self.profile.get("regras", []))
        self.resolver = CadLayerResolver(self.profile, self.options)

    # -- campos ------------------------------------------------------ #
    def resolve_fields(self, layer: QgsVectorLayer) -> Dict[str, Optional[str]]:
        """Mapeia tipo/diametro/material para o nome real do campo na camada.

        A busca ignora maiúsculas/minúsculas (comum em shapefiles).
        """
        names = [f.name() for f in layer.fields()]
        lower = {n.casefold(): n for n in names}
        result = {}
        for key in FIELD_KEYS:
            expected = str(self.field_names.get(key, "")).strip()
            if expected in names:
                result[key] = expected
            else:
                result[key] = lower.get(expected.casefold())
        return result

    def validate(self, layers: List[QgsVectorLayer]) -> List[str]:
        """Valida camadas e campos. Retorna lista de mensagens de erro."""
        errors = []
        if not layers:
            errors.append("Nenhuma camada linear selecionada.")
        for layer in layers:
            if not isinstance(layer, QgsVectorLayer) or not layer.isValid():
                errors.append("Camada inválida: %s" % getattr(layer, "name", lambda: "?")())
                continue
            if layer.geometryType() != QgsWkbTypes.LineGeometry:
                errors.append("A camada '%s' não é linear." % layer.name())
                continue
            fields = self.resolve_fields(layer)
            available = [f.name() for f in layer.fields()]
            for key in FIELD_KEYS:
                if fields[key] is None:
                    shown = ", ".join(available[:30]) + ("..." if len(available) > 30 else "")
                    errors.append(
                        "Campo de %s não encontrado.\n"
                        "Campo esperado: %s\n"
                        "Camada: %s\n"
                        "Campos disponíveis: %s"
                        % (FIELD_LABELS[key], self.field_names.get(key, ""), layer.name(), shown)
                    )
        return errors

    # -- DXF --------------------------------------------------------- #
    def _new_doc(self, ezdxf, layers: List[QgsVectorLayer], report: ExportReport):
        version = str(self.options.get("versao_dxf") or "R2018")
        doc = ezdxf.new(dxfversion=version, setup=True)
        try:
            doc.header["$LWDISPLAY"] = 1  # exibir espessuras de linha
        except Exception:  # noqa: BLE001
            pass

        crs_ids = OrderedDict()
        for layer in layers:
            crs_ids[layer.crs().authid() or layer.crs().description()] = layer.crs()
        if len(crs_ids) > 1:
            report.add_issue(
                "Camadas com SRC diferentes (%s): coordenadas exportadas sem reprojeção"
                % ", ".join(crs_ids.keys())
            )
        if all(c.mapUnits() == QgsUnitTypes.DistanceMeters for c in crs_ids.values()):
            try:
                from ezdxf import units
                doc.units = units.M
            except Exception:  # noqa: BLE001
                pass
        return doc

    @staticmethod
    def _snap_lineweight(value: int) -> int:
        try:
            from ezdxf.lldxf.const import VALID_DXF_LINEWEIGHTS
            return min(VALID_DXF_LINEWEIGHTS, key=lambda v: abs(v - value))
        except Exception:  # noqa: BLE001
            return value

    @staticmethod
    def _ensure_linetype(doc, name: str, report: ExportReport) -> str:
        name = (name or "CONTINUOUS").upper()
        if name in doc.linetypes:
            return name
        fallback = _FALLBACK_LINETYPES.get(name)
        if fallback:
            try:
                doc.linetypes.add(name, pattern=fallback[1], description=fallback[0])
                return name
            except Exception:  # noqa: BLE001
                pass
        report.add_issue("Tipo de linha '%s' inexistente: usado CONTINUOUS" % name)
        return "CONTINUOUS"

    def _ensure_cad_layer(self, doc, definition: CadLayerDef, report: ExportReport):
        name = definition.name
        if name in doc.layers:
            return
        layer = doc.layers.add(name)
        color = definition.color if 1 <= definition.color <= 255 else 7
        if color != definition.color:
            report.add_issue("Cor ACI %d inválida na layer %s: usada 7" % (definition.color, name))
        layer.dxf.color = color
        layer.dxf.linetype = self._ensure_linetype(doc, definition.linetype, report)
        layer.dxf.lineweight = self._snap_lineweight(definition.lineweight)
        if definition.description:
            try:
                layer.description = definition.description
            except Exception:  # noqa: BLE001
                pass

    # -- processamento principal -------------------------------------- #
    def run(
        self,
        layers: List[QgsVectorLayer],
        output_path: Optional[str] = None,
        only_selected: bool = False,
        progress: Optional[Callable[[int, int], bool]] = None,
    ) -> ExportReport:
        """Processa as camadas.

        :param output_path: caminho do DXF; ``None`` = apenas pré-visualização.
        :param progress: função (feitas, total) -> bool; retornar False cancela.
        """
        report = ExportReport(dry_run=output_path is None)
        report.profile_name = self.profile.get("nome", self.config["perfil_ativo"])
        report.source_layers = [l.name() for l in layers]
        report.output_path = output_path or ""

        doc = msp = None
        if output_path:
            ezdxf = import_ezdxf()
            if ezdxf is None:
                raise ExportError("A biblioteca 'ezdxf' não está instalada.")
            doc = self._new_doc(ezdxf, layers, report)
            msp = doc.modelspace()

        report.log_msg(
            "Início (%s) - perfil '%s'" % ("pré-visualização" if report.dry_run else "exportação", report.profile_name)
        )

        use_selected = {}
        total = 0
        for layer in layers:
            sel = layer.selectedFeatureCount()
            use_selected[layer.id()] = bool(only_selected and sel > 0)
            total += sel if use_selected[layer.id()] else layer.featureCount()
            if only_selected and sel == 0:
                report.log_msg("Camada '%s': sem seleção, todas as feições serão usadas." % layer.name())

        done = 0
        canceled = False
        for layer in layers:
            fields = self.resolve_fields(layer)
            names = [n for n in fields.values() if n]
            request = QgsFeatureRequest()
            request.setSubsetOfAttributes(names, layer.fields())
            iterator = (
                layer.getSelectedFeatures(request)
                if use_selected[layer.id()]
                else layer.getFeatures(request)
            )
            report.log_msg("Processando camada '%s'" % layer.name())

            for feat in iterator:
                done += 1
                report.total += 1
                if progress and (done % 100 == 0 or done == total):
                    if not progress(done, total):
                        canceled = True
                        break

                ctx = "%s (id %s)" % (layer.name(), feat.id())
                treated = self.engine.treat(
                    clean_value(feat[fields["tipo"]]),
                    clean_value(feat[fields["diametro"]]),
                    clean_value(feat[fields["material"]]),
                )
                report.rule_hits.update(treated.hits)

                definition, issues = self.resolver.resolve(treated)
                for msg in issues:
                    report.add_issue(msg, ctx)
                if definition is None:
                    report.skipped += 1
                    continue

                parts = line_parts(feat.geometry())
                if not parts:
                    report.add_issue("Geometria vazia ou não linear: feição ignorada", ctx)
                    report.skipped += 1
                    continue

                key = definition.name.upper()  # nomes de layer não diferenciam caixa
                summary = report.layers.get(key)
                if summary is None:
                    summary = LayerSummary(definition)
                    report.layers[key] = summary
                elif summary.definition.name != definition.name:
                    report.add_issue(
                        "Layers com grafia diferente unificadas: '%s' e '%s'"
                        % (summary.definition.name, definition.name)
                    )
                    definition = summary.definition
                summary.count += 1
                report.exported += 1

                if doc is not None:
                    self._ensure_cad_layer(doc, definition, report)
                    for pts in parts:
                        msp.add_lwpolyline(
                            pts, format="xy", dxfattribs={"layer": definition.name}
                        )
            if canceled:
                break

        if canceled:
            report.cancelled = True
            report.log_msg("Processamento cancelado pelo usuário. Nenhum arquivo foi gravado.")
            return report

        if doc is not None:
            try:
                doc.saveas(output_path)
            except (IOError, OSError) as exc:
                raise ExportError(
                    "Não foi possível gravar o arquivo:\n%s\n\n%s\n"
                    "Verifique se ele não está aberto em outro programa (ex.: AutoCAD)."
                    % (output_path, exc)
                )
            report.log_msg("Arquivo gravado: %s" % output_path)

        report.log_msg(
            "Fim: %d feição(ões) %s, %d ignorada(s), %d layer(s) CAD."
            % (report.exported, "previstas" if report.dry_run else "exportadas",
               report.skipped, len(report.layers))
        )
        return report


def format_exception(exc: BaseException) -> str:
    """Texto completo de uma exceção (para o log do QGIS)."""
    return "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
