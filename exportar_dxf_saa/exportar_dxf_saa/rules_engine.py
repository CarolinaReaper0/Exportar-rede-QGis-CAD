# -*- coding: utf-8 -*-
"""
rules_engine.py - Motor de regras (sem dependências do QGIS).

Responsabilidades
-----------------
1. Tratar os atributos de uma feição (tipo, diâmetro, material) conforme as
   regras configuradas pelo usuário  -> ``RulesEngine``.
2. Decidir o nome, a cor, a espessura e o tipo de linha da layer CAD a partir
   dos atributos já tratados  -> ``CadLayerResolver``.

Formato de uma regra de atributo
--------------------------------
    {"campo": "material", "valor": "PVC", "diametro": "50,75,100", "novo": "PBA"}

* campo    : "tipo", "diametro" ou "material".
* valor    : valor original do atributo (sem diferenciar maiúsculas/minúsculas
             nem espaços repetidos). ``*`` casa com qualquer valor.
* diametro : condição opcional sobre o diâmetro da feição (já tratado).
               ""            -> sem condição
               "40"          -> diâmetro igual a 40
               "50,75,100"   -> diâmetro igual a 50 OU 75 OU 100
               "!40,50,75"   -> diâmetro DIFERENTE de 40, 50 e 75
* novo     : valor que substituirá o original.

Dentro de uma mesma coluna, vale a PRIMEIRA regra que casar (a ordem da
lista é a ordem de prioridade). As colunas são tratadas na ordem
diâmetro -> tipo -> material, de modo que as regras de material enxergam o
diâmetro já tratado.
"""
from __future__ import annotations

import math
import re
import string
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

FIELD_KEYS = ("tipo", "diametro", "material")
FIELD_LABELS = {"tipo": "Tipo", "diametro": "Diâmetro", "material": "Material"}
APPLY_ORDER = ("diametro", "tipo", "material")

# Caracteres proibidos em nomes de layer do AutoCAD.
_INVALID_LAYER_CHARS = re.compile(r"""[<>/\\":;?*|,=`']""")
_NUM_RE = re.compile(r"[-+]?\d+(?:[.,]\d+)?")


# ---------------------------------------------------------------------- #
# Utilidades
# ---------------------------------------------------------------------- #
def normalize_text(value) -> str:
    """Texto sem espaços repetidos e sem diferenciar maiúsculas/minúsculas."""
    if value is None:
        return ""
    return re.sub(r"\s+", " ", str(value)).strip().casefold()


def _fmt_number(number: float) -> str:
    if math.isnan(number) or math.isinf(number):
        return ""
    if float(number).is_integer():
        return str(int(number))
    return ("%.6f" % number).rstrip("0").rstrip(".")


def parse_number(text) -> Optional[float]:
    """Converte '75', '62,5' ou '62.5' em float; devolve None se não for número."""
    try:
        return float(str(text).strip().replace(",", "."))
    except (TypeError, ValueError):
        return None


def normalize_diameter(value) -> str:
    """Normaliza diâmetros: 75.0 -> '75'; 'DN100' -> '100'; '62,5' -> '62.5'."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return str(value)
    if isinstance(value, (int, float)):
        return _fmt_number(float(value))
    text = str(value).strip()
    if not text:
        return ""
    match = _NUM_RE.search(text)
    if not match:
        return text
    return _fmt_number(float(match.group(0).replace(",", ".")))


def sanitize_layer_name(name: str) -> str:
    """Remove caracteres inválidos para nomes de layer do AutoCAD."""
    cleaned = _INVALID_LAYER_CHARS.sub("_", str(name)).strip()
    return cleaned[:255] or "SEM_NOME"


# ---------------------------------------------------------------------- #
# Condição de diâmetro
# ---------------------------------------------------------------------- #
class DiameterCondition(object):
    """Interpreta a condição de diâmetro de uma regra (ver docstring do módulo)."""

    _NEGATION = re.compile(r"^\s*(!=|<>|≠|!)\s*")
    _IGNORED_TOKENS = ("ou", "or", "e")

    def __init__(self, text=""):
        self.text = (text or "").strip()
        self.negate = False
        self.values: List[float] = []
        self.valid = True
        self.is_any = self.text in ("", "*")
        if not self.is_any:
            self._parse()

    def _parse(self):
        body = self.text
        match = self._NEGATION.match(body)
        if match:
            self.negate = True
            body = body[match.end():]
        for token in re.split(r"[,;|/\s]+", body):
            if not token or token.lower() in self._IGNORED_TOKENS:
                continue
            number = parse_number(token)
            if number is None:
                self.valid = False
            else:
                self.values.append(number)
        if not self.values:
            self.valid = False

    def matches(self, diameter_text) -> bool:
        if self.is_any:
            return True
        if not self.valid:
            return False
        number = parse_number(normalize_diameter(diameter_text))
        if number is None:
            return False  # diâmetro vazio/inválido nunca satisfaz a condição
        hit = any(abs(number - v) < 1e-9 for v in self.values)
        return (not hit) if self.negate else hit

    def __str__(self):
        return self.text


def is_valid_condition(text) -> bool:
    return DiameterCondition(text).valid


# ---------------------------------------------------------------------- #
# Regras de atributo
# ---------------------------------------------------------------------- #
@dataclass
class _CompiledRule:
    campo: str
    valor: str
    novo: str
    cond: DiameterCondition

    def matches_value(self, value: str) -> bool:
        if self.valor.strip() == "*":
            return True
        if not value:
            return False
        if self.campo == "diametro":
            a = parse_number(normalize_diameter(self.valor))
            b = parse_number(normalize_diameter(value))
            if a is not None and b is not None:
                return abs(a - b) < 1e-9
        return normalize_text(self.valor) == normalize_text(value)

    @property
    def description(self) -> str:
        cond = " [diâmetro %s]" % self.cond if not self.cond.is_any else ""
        return "%s: '%s'%s -> '%s'" % (self.campo, self.valor, cond, self.novo)


@dataclass
class TreatedAttributes:
    """Resultado do tratamento dos atributos de uma feição."""
    tipo: str = ""
    diametro: str = ""
    material: str = ""
    raw_tipo: str = ""
    raw_diametro: str = ""
    raw_material: str = ""
    hits: List[str] = field(default_factory=list)  # descrições das regras aplicadas


class RulesEngine(object):
    """Aplica as regras de atributos configuradas."""

    def __init__(self, rules):
        self._rules: Dict[str, List[_CompiledRule]] = {k: [] for k in FIELD_KEYS}
        for rule in rules or []:
            campo = normalize_text(rule.get("campo", ""))
            if campo not in self._rules:
                continue
            self._rules[campo].append(
                _CompiledRule(
                    campo=campo,
                    valor=str(rule.get("valor", "")).strip(),
                    novo=str(rule.get("novo", "")).strip(),
                    cond=DiameterCondition(rule.get("diametro", "")),
                )
            )

    def _apply(self, campo: str, value: str, diameter: str) -> Tuple[str, Optional[str]]:
        for rule in self._rules[campo]:
            if rule.matches_value(value) and rule.cond.matches(diameter):
                return rule.novo, rule.description
        return value, None

    def treat(self, tipo, diametro, material) -> TreatedAttributes:
        """Trata os três atributos e devolve o resultado."""
        raw_tipo = "" if tipo is None else str(tipo).strip()
        raw_mat = "" if material is None else str(material).strip()
        raw_dia = normalize_diameter(diametro)

        result = TreatedAttributes(
            raw_tipo=raw_tipo, raw_diametro=raw_dia, raw_material=raw_mat
        )

        dia, hit = self._apply("diametro", raw_dia, raw_dia)
        dia = normalize_diameter(dia)
        if hit:
            result.hits.append(hit)

        tip, hit = self._apply("tipo", raw_tipo, dia)
        if hit:
            result.hits.append(hit)

        mat, hit = self._apply("material", raw_mat, dia)
        if hit:
            result.hits.append(hit)

        result.tipo, result.diametro, result.material = tip.strip(), dia, mat.strip()
        return result


# ---------------------------------------------------------------------- #
# Layers CAD
# ---------------------------------------------------------------------- #
@dataclass
class CadLayerDef:
    """Definição de uma layer CAD (propriedades gravadas no DXF)."""
    name: str
    color: int = 7              # índice ACI (1-255)
    linetype: str = "CONTINUOUS"
    lineweight: int = 25        # centésimos de milímetro (40 = 0,40 mm)
    description: str = ""

    @property
    def lineweight_mm(self) -> float:
        return self.lineweight / 100.0


class _SafeDict(dict):
    def __missing__(self, key):
        return ""


class CadLayerResolver(object):
    """Determina a layer CAD de uma feição a partir dos atributos tratados."""

    def __init__(self, profile: dict, options: dict):
        self.options = options or {}
        self.styles = list(profile.get("layers") or [])

        self._index: Dict[str, dict] = {}
        for style in self.styles:
            for tipo in style.get("tipos") or []:
                self._index.setdefault(normalize_text(tipo), style)

        self.color_table: Dict[str, int] = {}
        for key, value in (profile.get("cores_diametro") or {}).items():
            try:
                self.color_table[normalize_diameter(key)] = int(value)
            except (TypeError, ValueError):
                continue

    @staticmethod
    def _int(value, default):
        try:
            return int(value)
        except (TypeError, ValueError):
            return default

    @staticmethod
    def _template_keys(template: str):
        try:
            return {name for _, name, _, _ in string.Formatter().parse(template) if name}
        except ValueError:
            return set()

    def resolve(self, treated: TreatedAttributes) -> Tuple[Optional[CadLayerDef], List[str]]:
        """Retorna (definição da layer ou None, lista de inconsistências)."""
        issues: List[str] = []
        tipo = treated.tipo
        if not tipo:
            return None, ["Tipo vazio: feição ignorada"]

        style = self._index.get(normalize_text(tipo)) or self._index.get("*")
        if style is None:
            issues.append("Tipo '%s' sem regra de layer CAD" % tipo)
            if self.options.get("exportar_nao_classificadas"):
                name = sanitize_layer_name(
                    self.options.get("layer_nao_classificadas") or "SAA-NAO-CLASSIFICADO"
                )
                return (
                    CadLayerDef(
                        name=name,
                        color=self._int(self.options.get("cor_nao_classificadas"), 8),
                        linetype="CONTINUOUS",
                        lineweight=25,
                        description="Feições sem regra de layer",
                    ),
                    issues,
                )
            return None, issues

        placeholder = str(self.options.get("valor_vazio") or "ND")
        template = style.get("nome") or "{tipo}"
        used = self._template_keys(template)

        values = {"tipo": tipo, "material": treated.material, "diametro": treated.diametro}
        for key in ("material", "diametro"):
            if not values[key] and key in used:
                issues.append(
                    "%s vazio: usado '%s' no nome da layer" % (FIELD_LABELS[key], placeholder)
                )
                values[key] = placeholder

        try:
            name = template.format_map(_SafeDict(values))
        except (ValueError, KeyError, IndexError, AttributeError):
            issues.append("Modelo de nome inválido '%s': usado o tipo" % template)
            name = tipo
        name = sanitize_layer_name(name)

        color = self._int(style.get("cor"), 7)
        if style.get("usar_tabela_cores"):
            mapped = self.color_table.get(treated.diametro) if treated.diametro else None
            if mapped is None:
                issues.append(
                    "Diâmetro '%s' sem cor na tabela: usada cor ACI %d"
                    % (treated.diametro or placeholder, color)
                )
            else:
                color = mapped

        try:
            lineweight = int(round(float(style.get("espessura_mm", 0.25)) * 100))
        except (TypeError, ValueError):
            lineweight = 25

        return (
            CadLayerDef(
                name=name,
                color=color,
                linetype=str(style.get("tipo_linha") or "CONTINUOUS").upper(),
                lineweight=lineweight,
                description=str(style.get("cor_desc") or ""),
            ),
            issues,
        )
