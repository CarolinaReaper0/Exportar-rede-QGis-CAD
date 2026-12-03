# -*- coding: utf-8 -*-
"""
config_manager.py - Persistência das configurações do plugin.

* Os valores padrão ficam no arquivo ``config.json`` (distribuído com o plugin).
* As configurações do usuário são gravadas com QSettings (como um JSON único
  na chave ``ExportarDxfSAA/configuracao_json``), de modo que sobrevivem a
  atualizações do plugin e são específicas de cada perfil de usuário do QGIS.
* A configuração pode ser importada/exportada como arquivo JSON, o que permite
  compartilhar regras entre projetos ou máquinas.

Estrutura (resumo):

    {
      "perfil_ativo": "agua",
      "opcoes": {...},
      "perfis": {
        "agua": {
          "nome": "...",
          "campos":  {"tipo": "tipo", "diametro": "dia", "material": "mat"},
          "regras":  [{"campo": "tipo", "valor": "AAL", "diametro": "", "novo": "RDA"}, ...],
          "layers":  [{"tipos": ["AAB"], "nome": "{tipo}", "cor": 15, ...}, ...],
          "cores_diametro": {"40": 85, ...}
        }
      }
    }

Para suportar esgoto (ou qualquer outra rede) basta criar um novo perfil;
nenhum código precisa ser alterado.
"""
from __future__ import annotations

import copy
import json
import os
import re
import unicodedata
from datetime import datetime

from qgis.PyQt.QtCore import QSettings

PLUGIN_DIR = os.path.dirname(os.path.abspath(__file__))
DEFAULT_CONFIG_PATH = os.path.join(PLUGIN_DIR, "config.json")

KEY_CONFIG = "ExportarDxfSAA/configuracao_json"
KEY_LAST_DIR = "ExportarDxfSAA/ultimo_diretorio"

# Identificador do arquivo JSON de um único perfil (compartilhamento entre usuários).
FORMATO_PERFIL = "saa_dxf_perfil"


class ConfigManager(object):
    """Carrega, valida e salva a configuração do plugin."""

    # ------------------------------------------------------------------ #
    # Padrões
    # ------------------------------------------------------------------ #
    @staticmethod
    def defaults():
        """Lê o ``config.json`` distribuído com o plugin."""
        try:
            with open(DEFAULT_CONFIG_PATH, "r", encoding="utf-8") as fh:
                return json.load(fh)
        except (OSError, ValueError) as exc:
            raise RuntimeError(
                "Não foi possível ler o arquivo de configuração padrão:\n%s\n%s"
                % (DEFAULT_CONFIG_PATH, exc)
            )

    # ------------------------------------------------------------------ #
    # Leitura / gravação
    # ------------------------------------------------------------------ #
    @classmethod
    def load(cls):
        """Retorna a configuração do usuário (ou o padrão, se não existir)."""
        raw = QSettings().value(KEY_CONFIG, "", type=str)
        if raw:
            try:
                return cls.normalize(json.loads(raw))
            except ValueError:
                pass  # configuração corrompida -> volta ao padrão
        return cls.normalize(cls.defaults())

    @classmethod
    def save(cls, cfg):
        """Grava a configuração no QSettings."""
        cfg = cls.normalize(cfg)
        QSettings().setValue(KEY_CONFIG, json.dumps(cfg, ensure_ascii=False))

    @classmethod
    def reset(cls):
        """Remove a configuração do usuário e retorna o padrão."""
        QSettings().remove(KEY_CONFIG)
        return cls.normalize(cls.defaults())

    # ------------------------------------------------------------------ #
    # Importar / exportar arquivo JSON
    # ------------------------------------------------------------------ #
    @classmethod
    def import_file(cls, path):
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        if not isinstance(data, dict) or not isinstance(data.get("perfis"), dict):
            raise ValueError("Arquivo inválido: a chave 'perfis' não foi encontrada.")
        return cls.normalize(data)

    @classmethod
    def export_file(cls, cfg, path):
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(cfg, fh, ensure_ascii=False, indent=2)

    # ------------------------------------------------------------------ #
    # Compartilhamento de perfis (um perfil = uma cidade)
    # ------------------------------------------------------------------ #
    @staticmethod
    def profile_key(name):
        """Chave de comparação de nomes de perfil.

        Ignora maiúsculas/minúsculas, acentos e espaços repetidos:
        'SAA - Cidade Ágape' e 'saa - cidade  agape' são o mesmo perfil.
        """
        text = unicodedata.normalize("NFKD", str(name or ""))
        text = "".join(c for c in text if not unicodedata.combining(c))
        return re.sub(r"\s+", " ", text).strip().casefold()

    @classmethod
    def export_profile_file(cls, profile, path):
        """Grava SOMENTE o perfil informado (sem as opções pessoais do usuário)."""
        data = {
            "formato": FORMATO_PERFIL,
            "versao_formato": 1,
            "exportado_em": datetime.now().strftime("%Y-%m-%d %H:%M"),
            "perfil": copy.deepcopy(profile),
        }
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=2)

    @classmethod
    def read_profiles_file(cls, path):
        """Lê um JSON de perfil e devolve (lista de perfis, data de exportação).

        Aceita o formato novo (um perfil) e o formato antigo (configuração
        completa, com vários perfis).
        """
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        if not isinstance(data, dict):
            raise ValueError("Arquivo inválido.")
        exported_at = str(data.get("exportado_em", ""))

        if data.get("formato") == FORMATO_PERFIL and isinstance(data.get("perfil"), dict):
            raw = {"perfil_importado": data["perfil"]}
            if not str(data["perfil"].get("nome", "")).strip():
                raise ValueError("Arquivo inválido: o perfil não tem nome.")
        elif isinstance(data.get("perfis"), dict):
            raw = data["perfis"]
        else:
            raise ValueError("Arquivo inválido: nenhum perfil de rede encontrado.")

        raw = {k: v for k, v in raw.items() if isinstance(v, dict)}
        if not raw:
            raise ValueError("Arquivo inválido: nenhum perfil de rede encontrado.")
        normalized = cls.normalize({"perfis": raw})
        return list(normalized["perfis"].values()), exported_at

    # ------------------------------------------------------------------ #
    # Normalização
    # ------------------------------------------------------------------ #
    @classmethod
    def normalize(cls, data):
        """Garante que todas as chaves esperadas existam.

        Chaves ausentes (por exemplo, opções criadas em versões novas do
        plugin) são preenchidas com os valores padrão.
        """
        d = cls.defaults()
        if not isinstance(data, dict):
            return d

        cfg = {"versao": d.get("versao", 1)}

        opcoes = copy.deepcopy(d.get("opcoes", {}))
        if isinstance(data.get("opcoes"), dict):
            opcoes.update(data["opcoes"])
        cfg["opcoes"] = opcoes

        base = next(iter(d["perfis"].values()))
        perfis = {}
        src = data.get("perfis")
        if isinstance(src, dict):
            for pid, prof in src.items():
                if not isinstance(prof, dict):
                    continue
                campos = dict(base["campos"])
                if isinstance(prof.get("campos"), dict):
                    campos.update(prof["campos"])
                perfis[str(pid)] = {
                    "nome": str(prof.get("nome", pid)),
                    "campos": campos,
                    "regras": list(prof.get("regras") or []),
                    "layers": list(prof.get("layers") or []),
                    "cores_diametro": dict(prof.get("cores_diametro") or {}),
                }
        if not perfis:
            perfis = copy.deepcopy(d["perfis"])
        cfg["perfis"] = perfis

        ativo = data.get("perfil_ativo")
        cfg["perfil_ativo"] = ativo if ativo in perfis else next(iter(perfis))
        return cfg

    @staticmethod
    def active_profile(cfg):
        """Retorna o dicionário do perfil ativo."""
        return cfg["perfis"][cfg["perfil_ativo"]]

    # ------------------------------------------------------------------ #
    # Último diretório usado na exportação
    # ------------------------------------------------------------------ #
    @staticmethod
    def last_dir():
        return QSettings().value(KEY_LAST_DIR, "", type=str)

    @staticmethod
    def set_last_dir(path):
        QSettings().setValue(KEY_LAST_DIR, path)
