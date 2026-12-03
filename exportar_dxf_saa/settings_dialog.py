# -*- coding: utf-8 -*-
"""
settings_dialog.py - Tela de configurações do plugin (PyQt).

Abas
----
1. Campos       : nomes das colunas de tipo, diâmetro e material.
2. Regras       : regras de tratamento de atributos (adicionar/editar/remover).
3. Layers CAD   : nome (modelo), cor, espessura e tipo de linha por tipo de rede.
4. Cores        : tabela diâmetro -> cor ACI.
5. Opções       : comportamento geral e versão do DXF.

Os dados são organizados em PERFIS (ex.: "Água", "Esgoto"). Para criar um
novo tipo de rede, duplique um perfil e ajuste campos/regras/layers.

Nada é gravado até o usuário clicar em "Salvar".
"""
from __future__ import annotations

import copy
import re
import unicodedata

from qgis.PyQt.QtCore import Qt
from qgis.PyQt.QtWidgets import (
    QCheckBox,
    QComboBox,
    QCompleter,
    QDialog,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from .config_manager import ConfigManager
from .rules_engine import (
    FIELD_KEYS,
    FIELD_LABELS,
    is_valid_condition,
    normalize_diameter,
    parse_number,
)

LINETYPES = [
    "CONTINUOUS", "DASHED", "DASHED2", "DASHEDX2", "DASHDOT", "DASHDOT2",
    "DASHDOTX2", "DOT", "DOT2", "CENTER", "CENTER2", "PHANTOM", "DIVIDE",
]
DXF_VERSIONS = ["R2018", "R2013", "R2010", "R2007"]


def _slug(text):
    text = unicodedata.normalize("NFKD", text)
    text = "".join(c for c in text if not unicodedata.combining(c))
    slug = re.sub(r"[^a-z0-9]+", "_", text.strip().lower()).strip("_")
    return slug or "perfil"


class SettingsDialog(QDialog):
    def __init__(self, parent=None, preview_callback=None, field_names=None):
        """
        :param preview_callback: função(config) chamada pelo botão de pré-visualização.
        :param field_names: nomes de campos da camada ativa (usados no autocompletar).
        """
        super().__init__(parent)
        self.setWindowTitle("Exportar para DXF SAA - Configurações")
        self.resize(940, 640)

        self._preview_callback = preview_callback
        self._field_names = list(field_names or [])
        self._loading = False

        self.cfg = ConfigManager.load()
        self._pid = self.cfg["perfil_ativo"]

        self._build_ui()
        self._fill_profile_combo()
        self._load_profile_ui()

    # ================================================================== #
    # Construção da interface
    # ================================================================== #
    def _build_ui(self):
        root = QVBoxLayout(self)

        # --- perfil ---
        row = QHBoxLayout()
        row.addWidget(QLabel("Perfil de rede:"))
        self.cmb_profile = QComboBox()
        self.cmb_profile.setMinimumWidth(280)
        self.cmb_profile.currentIndexChanged.connect(self._on_profile_changed)
        row.addWidget(self.cmb_profile)
        for text, slot in (("Duplicar...", self._duplicate_profile),
                           ("Renomear...", self._rename_profile),
                           ("Remover", self._remove_profile)):
            btn = QPushButton(text)
            btn.clicked.connect(slot)
            row.addWidget(btn)
        row.addStretch(1)
        root.addLayout(row)

        # --- abas ---
        self.tabs = QTabWidget()
        self.tabs.addTab(self._build_tab_fields(), "Campos")
        self.tabs.addTab(self._build_tab_rules(), "Regras")
        self.tabs.addTab(self._build_tab_layers(), "Layers CAD")
        self.tabs.addTab(self._build_tab_colors(), "Cores por diâmetro")
        self.tabs.addTab(self._build_tab_options(), "Opções")
        root.addWidget(self.tabs, 1)

        # --- rodapé ---
        foot = QHBoxLayout()
        btn_reset = QPushButton("Restaurar padrão")
        btn_reset.clicked.connect(self._restore_defaults)
        btn_import = QPushButton("Importar perfil (JSON)...")
        btn_import.setToolTip(
            "Cria o perfil (cidade) se for novo ou atualiza o perfil de mesmo nome."
        )
        btn_import.clicked.connect(self._import_json)
        btn_export = QPushButton("Exportar perfil (JSON)...")
        btn_export.setToolTip("Exporta somente o perfil (cidade) selecionado no topo.")
        btn_export.clicked.connect(self._export_json)
        self.btn_preview = QPushButton("Pré-visualizar layers...")
        self.btn_preview.setEnabled(self._preview_callback is not None)
        self.btn_preview.clicked.connect(self._preview)
        foot.addWidget(btn_reset)
        foot.addWidget(btn_import)
        foot.addWidget(btn_export)
        foot.addWidget(self.btn_preview)
        foot.addStretch(1)
        btn_save = QPushButton("Salvar")
        btn_save.setDefault(True)
        btn_save.clicked.connect(self._save)
        btn_cancel = QPushButton("Cancelar")
        btn_cancel.clicked.connect(self.reject)
        foot.addWidget(btn_save)
        foot.addWidget(btn_cancel)
        root.addLayout(foot)

    # -- aba Campos ----------------------------------------------------- #
    def _build_tab_fields(self):
        page = QWidget()
        lay = QVBoxLayout(page)
        info = QLabel(
            "Informe o nome das colunas da tabela de atributos que o plugin deve ler.\n"
            "A comparação não diferencia maiúsculas de minúsculas."
        )
        info.setWordWrap(True)
        lay.addWidget(info)

        form = QFormLayout()
        self.field_edits = {}
        for key in FIELD_KEYS:
            edit = QLineEdit()
            if self._field_names:
                completer = QCompleter(self._field_names, edit)
                completer.setCaseSensitivity(Qt.CaseInsensitive)
                edit.setCompleter(completer)
            self.field_edits[key] = edit
            form.addRow("Campo de %s:" % FIELD_LABELS[key], edit)
        lay.addLayout(form)
        lay.addStretch(1)
        return page

    # -- aba Regras ----------------------------------------------------- #
    def _build_tab_rules(self):
        page = QWidget()
        lay = QVBoxLayout(page)
        info = QLabel(
            "As regras são aplicadas antes da exportação. Em cada coluna vale a PRIMEIRA regra "
            "que casar (de cima para baixo). Ordem de tratamento: Diâmetro, Tipo, Material.\n"
            "Valor original: texto exato (sem diferenciar maiúsculas) ou * para qualquer valor.\n"
            "Condição de diâmetro (opcional): 40  |  50,75,100  |  !40,50,75,100 "
            "(o ! significa 'diferente de')."
        )
        info.setWordWrap(True)
        lay.addWidget(info)

        self.tbl_rules = QTableWidget(0, 4)
        self.tbl_rules.setHorizontalHeaderLabels(
            ["Coluna", "Valor original", "Condição de diâmetro", "Novo valor"]
        )
        self.tbl_rules.verticalHeader().setVisible(False)
        self.tbl_rules.setSelectionBehavior(QTableWidget.SelectRows)
        hdr = self.tbl_rules.horizontalHeader()
        hdr.setSectionResizeMode(QHeaderView.Stretch)
        hdr.setSectionResizeMode(0, QHeaderView.ResizeToContents)
        lay.addWidget(self.tbl_rules, 1)

        row = QHBoxLayout()
        for text, slot in (("Adicionar regra", lambda: self._add_rule_row()),
                           ("Remover regra", lambda: self._remove_selected(self.tbl_rules)),
                           ("Subir", lambda: self._move_rule(-1)),
                           ("Descer", lambda: self._move_rule(1))):
            btn = QPushButton(text)
            btn.clicked.connect(slot)
            row.addWidget(btn)
        row.addStretch(1)
        lay.addLayout(row)
        return page

    def _add_rule_row(self, rule=None):
        rule = rule or {"campo": "material", "valor": "", "diametro": "", "novo": ""}
        row = self.tbl_rules.rowCount()
        self.tbl_rules.insertRow(row)
        combo = QComboBox()
        for key in FIELD_KEYS:
            combo.addItem(FIELD_LABELS[key], key)
        combo.setCurrentIndex(max(0, combo.findData(rule.get("campo", "material"))))
        self.tbl_rules.setCellWidget(row, 0, combo)
        for col, key in ((1, "valor"), (2, "diametro"), (3, "novo")):
            self.tbl_rules.setItem(row, col, QTableWidgetItem(str(rule.get(key, ""))))
        self.tbl_rules.setCurrentCell(row, 1)

    def _fill_rules(self, rules):
        self.tbl_rules.setRowCount(0)
        for rule in rules:
            self._add_rule_row(rule)

    def _read_rules(self):
        rules, errors = [], []
        for row in range(self.tbl_rules.rowCount()):
            campo = self.tbl_rules.cellWidget(row, 0).currentData()
            valor = self._text(self.tbl_rules, row, 1)
            cond = self._text(self.tbl_rules, row, 2)
            novo = self._text(self.tbl_rules, row, 3)
            if not valor and not cond and not novo:
                continue  # linha em branco
            if not valor:
                errors.append("Regras, linha %d: informe o valor original (ou * para qualquer)." % (row + 1))
            if not is_valid_condition(cond):
                errors.append("Regras, linha %d: condição de diâmetro inválida ('%s')." % (row + 1, cond))
            rules.append({"campo": campo, "valor": valor, "diametro": cond, "novo": novo})
        return rules, errors

    def _move_rule(self, delta):
        row = self.tbl_rules.currentRow()
        rules, _ = self._read_rules()
        new = row + delta
        if row < 0 or new < 0 or new >= len(rules):
            return
        rules[row], rules[new] = rules[new], rules[row]
        self._fill_rules(rules)
        self.tbl_rules.setCurrentCell(new, 1)

    # -- aba Layers CAD ------------------------------------------------- #
    def _build_tab_layers(self):
        page = QWidget()
        lay = QVBoxLayout(page)
        info = QLabel(
            "Defina como cada tipo de rede vira uma layer CAD. O modelo do nome aceita "
            "{tipo}, {material} e {diametro}  (ex.: {tipo}-{material}-{diametro}-EX).\n"
            "Use * em 'Tipos' para um estilo padrão. Com 'Cor pela tabela' marcado, a cor é "
            "obtida da aba Cores por diâmetro (a cor ACI da linha é usada como reserva)."
        )
        info.setWordWrap(True)
        lay.addWidget(info)

        headers = ["Tipos (separados por vírgula)", "Modelo do nome da layer", "Cor ACI",
                   "Descrição da cor", "Espessura (mm)", "Tipo de linha", "Cor pela tabela"]
        self.tbl_layers = QTableWidget(0, len(headers))
        self.tbl_layers.setHorizontalHeaderLabels(headers)
        self.tbl_layers.verticalHeader().setVisible(False)
        self.tbl_layers.setSelectionBehavior(QTableWidget.SelectRows)
        hdr = self.tbl_layers.horizontalHeader()
        hdr.setSectionResizeMode(QHeaderView.ResizeToContents)
        hdr.setSectionResizeMode(1, QHeaderView.Stretch)
        hdr.setSectionResizeMode(3, QHeaderView.Stretch)
        lay.addWidget(self.tbl_layers, 1)

        row = QHBoxLayout()
        btn_add = QPushButton("Adicionar layer")
        btn_add.clicked.connect(lambda: self._add_layer_row())
        btn_del = QPushButton("Remover layer")
        btn_del.clicked.connect(lambda: self._remove_selected(self.tbl_layers))
        row.addWidget(btn_add)
        row.addWidget(btn_del)
        row.addStretch(1)
        lay.addLayout(row)
        return page

    def _add_layer_row(self, style=None):
        style = style or {
            "tipos": [], "nome": "{tipo}", "cor": 7, "cor_desc": "",
            "espessura_mm": 0.25, "tipo_linha": "CONTINUOUS", "usar_tabela_cores": False,
        }
        t = self.tbl_layers
        row = t.rowCount()
        t.insertRow(row)
        t.setItem(row, 0, QTableWidgetItem(", ".join(style.get("tipos") or [])))
        t.setItem(row, 1, QTableWidgetItem(str(style.get("nome", "{tipo}"))))
        t.setItem(row, 2, QTableWidgetItem(str(style.get("cor", 7))))
        t.setItem(row, 3, QTableWidgetItem(str(style.get("cor_desc", ""))))
        t.setItem(row, 4, QTableWidgetItem("%.2f" % float(style.get("espessura_mm", 0.25))))
        combo = QComboBox()
        combo.setEditable(True)
        combo.addItems(LINETYPES)
        combo.setCurrentText(str(style.get("tipo_linha", "CONTINUOUS")).upper())
        t.setCellWidget(row, 5, combo)
        check = QTableWidgetItem()
        check.setFlags(Qt.ItemIsUserCheckable | Qt.ItemIsEnabled)
        check.setCheckState(Qt.Checked if style.get("usar_tabela_cores") else Qt.Unchecked)
        t.setItem(row, 6, check)

    def _read_layers(self):
        layers, errors = [], []
        t = self.tbl_layers
        for row in range(t.rowCount()):
            n = row + 1
            tipos = [x for x in re.split(r"[,;\s]+", self._text(t, row, 0)) if x]
            nome = self._text(t, row, 1)
            if not tipos:
                errors.append("Layers CAD, linha %d: informe ao menos um tipo." % n)
            if not nome:
                errors.append("Layers CAD, linha %d: informe o modelo do nome." % n)
            try:
                cor = int(self._text(t, row, 2))
                if not 1 <= cor <= 255:
                    raise ValueError
            except ValueError:
                errors.append("Layers CAD, linha %d: cor ACI deve ser um inteiro de 1 a 255." % n)
                cor = 7
            try:
                esp = float(self._text(t, row, 4).replace(",", "."))
                if esp <= 0:
                    raise ValueError
            except ValueError:
                errors.append("Layers CAD, linha %d: espessura deve ser um número maior que 0." % n)
                esp = 0.25
            layers.append({
                "tipos": tipos,
                "nome": nome,
                "cor": cor,
                "cor_desc": self._text(t, row, 3),
                "espessura_mm": esp,
                "tipo_linha": t.cellWidget(row, 5).currentText().strip().upper() or "CONTINUOUS",
                "usar_tabela_cores": t.item(row, 6).checkState() == Qt.Checked,
            })
        return layers, errors

    # -- aba Cores ------------------------------------------------------ #
    def _build_tab_colors(self):
        page = QWidget()
        lay = QVBoxLayout(page)
        info = QLabel("Tabela de cores AutoCAD (ACI, 1 a 255) por diâmetro. "
                      "Adicione novos diâmetros conforme necessário.")
        info.setWordWrap(True)
        lay.addWidget(info)

        self.tbl_colors = QTableWidget(0, 2)
        self.tbl_colors.setHorizontalHeaderLabels(["Diâmetro", "Cor ACI"])
        self.tbl_colors.verticalHeader().setVisible(False)
        self.tbl_colors.setSelectionBehavior(QTableWidget.SelectRows)
        self.tbl_colors.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        lay.addWidget(self.tbl_colors, 1)

        row = QHBoxLayout()
        btn_add = QPushButton("Adicionar diâmetro")
        btn_add.clicked.connect(lambda: self._add_color_row("", ""))
        btn_del = QPushButton("Remover diâmetro")
        btn_del.clicked.connect(lambda: self._remove_selected(self.tbl_colors))
        row.addWidget(btn_add)
        row.addWidget(btn_del)
        row.addStretch(1)
        lay.addLayout(row)
        return page

    def _add_color_row(self, diameter, color):
        row = self.tbl_colors.rowCount()
        self.tbl_colors.insertRow(row)
        self.tbl_colors.setItem(row, 0, QTableWidgetItem(str(diameter)))
        self.tbl_colors.setItem(row, 1, QTableWidgetItem(str(color)))
        self.tbl_colors.setCurrentCell(row, 0)

    def _read_colors(self):
        colors, errors = {}, []
        for row in range(self.tbl_colors.rowCount()):
            dia = self._text(self.tbl_colors, row, 0)
            cor = self._text(self.tbl_colors, row, 1)
            if not dia and not cor:
                continue
            dia_norm = normalize_diameter(dia)
            if parse_number(dia_norm) is None:
                errors.append("Cores, linha %d: diâmetro inválido ('%s')." % (row + 1, dia))
                continue
            try:
                value = int(cor)
                if not 1 <= value <= 255:
                    raise ValueError
            except ValueError:
                errors.append("Cores, linha %d: cor ACI deve ser um inteiro de 1 a 255." % (row + 1))
                continue
            colors[dia_norm] = value
        ordered = {k: colors[k] for k in sorted(colors, key=lambda s: float(s))}
        return ordered, errors

    # -- aba Opções ----------------------------------------------------- #
    def _build_tab_options(self):
        page = QWidget()
        form = QFormLayout(page)
        self.chk_preview = QCheckBox("Mostrar pré-visualização das layers antes de exportar")
        self.chk_selected = QCheckBox(
            "Exportar somente as feições selecionadas (quando houver seleção na camada)"
        )
        self.chk_unclassified = QCheckBox(
            "Exportar feições sem regra de layer para uma layer genérica (em vez de ignorá-las)"
        )
        self.edt_unclassified = QLineEdit()
        self.spn_unclassified = QSpinBox()
        self.spn_unclassified.setRange(1, 255)
        self.edt_empty = QLineEdit()
        self.cmb_version = QComboBox()
        self.cmb_version.addItems(DXF_VERSIONS)

        form.addRow(self.chk_preview)
        form.addRow(self.chk_selected)
        form.addRow(self.chk_unclassified)
        form.addRow("Nome da layer genérica:", self.edt_unclassified)
        form.addRow("Cor ACI da layer genérica:", self.spn_unclassified)
        form.addRow("Texto usado quando material/diâmetro estiver vazio:", self.edt_empty)
        form.addRow("Versão do DXF:", self.cmb_version)
        return page

    # ================================================================== #
    # Carga e leitura da interface
    # ================================================================== #
    @staticmethod
    def _text(table, row, col):
        item = table.item(row, col)
        return item.text().strip() if item else ""

    @staticmethod
    def _remove_selected(table):
        rows = sorted({i.row() for i in table.selectedIndexes()}, reverse=True)
        if not rows and table.currentRow() >= 0:
            rows = [table.currentRow()]
        for row in rows:
            table.removeRow(row)

    def _fill_profile_combo(self):
        self._loading = True
        self.cmb_profile.clear()
        for pid, prof in self.cfg["perfis"].items():
            self.cmb_profile.addItem(prof.get("nome", pid), pid)
        self.cmb_profile.setCurrentIndex(max(0, self.cmb_profile.findData(self._pid)))
        self._loading = False

    def _load_profile_ui(self):
        """Carrega o perfil atual (self._pid) nos controles."""
        self._loading = True
        prof = self.cfg["perfis"][self._pid]
        for key, edit in self.field_edits.items():
            edit.setText(str(prof["campos"].get(key, "")))
        self._fill_rules(prof.get("regras", []))

        self.tbl_layers.setRowCount(0)
        for style in prof.get("layers", []):
            self._add_layer_row(style)

        self.tbl_colors.setRowCount(0)
        for dia, cor in prof.get("cores_diametro", {}).items():
            self._add_color_row(dia, cor)

        opt = self.cfg["opcoes"]
        self.chk_preview.setChecked(bool(opt.get("mostrar_preview")))
        self.chk_selected.setChecked(bool(opt.get("somente_selecionadas")))
        self.chk_unclassified.setChecked(bool(opt.get("exportar_nao_classificadas")))
        self.edt_unclassified.setText(str(opt.get("layer_nao_classificadas", "")))
        self.spn_unclassified.setValue(int(opt.get("cor_nao_classificadas", 8)))
        self.edt_empty.setText(str(opt.get("valor_vazio", "ND")))
        self.cmb_version.setCurrentText(str(opt.get("versao_dxf", "R2018")))
        self._loading = False

    def _commit_ui(self):
        """Valida e copia os controles para self.cfg. Retorna lista de erros."""
        errors = []
        campos = {}
        for key, edit in self.field_edits.items():
            campos[key] = edit.text().strip()
            if not campos[key]:
                errors.append("O campo de %s não pode ficar vazio." % FIELD_LABELS[key])
        regras, err = self._read_rules()
        errors += err
        layers, err = self._read_layers()
        errors += err
        cores, err = self._read_colors()
        errors += err
        if self.chk_unclassified.isChecked() and not self.edt_unclassified.text().strip():
            errors.append("Informe o nome da layer genérica.")
        if errors:
            return errors

        prof = self.cfg["perfis"][self._pid]
        prof["campos"] = campos
        prof["regras"] = regras
        prof["layers"] = layers
        prof["cores_diametro"] = cores

        self.cfg["opcoes"].update({
            "mostrar_preview": self.chk_preview.isChecked(),
            "somente_selecionadas": self.chk_selected.isChecked(),
            "exportar_nao_classificadas": self.chk_unclassified.isChecked(),
            "layer_nao_classificadas": self.edt_unclassified.text().strip(),
            "cor_nao_classificadas": self.spn_unclassified.value(),
            "valor_vazio": self.edt_empty.text().strip() or "ND",
            "versao_dxf": self.cmb_version.currentText(),
        })
        self.cfg["perfil_ativo"] = self._pid
        return []

    def _show_errors(self, errors):
        QMessageBox.warning(self, "Configurações inválidas", "\n".join(errors[:15]))

    # ================================================================== #
    # Perfis
    # ================================================================== #
    def _on_profile_changed(self, index):
        if self._loading or index < 0:
            return
        new_pid = self.cmb_profile.itemData(index)
        errors = self._commit_ui()
        if errors:
            self._show_errors(errors)
            self._loading = True
            self.cmb_profile.setCurrentIndex(self.cmb_profile.findData(self._pid))
            self._loading = False
            return
        self._pid = new_pid
        self.cfg["perfil_ativo"] = new_pid
        self._load_profile_ui()

    def _unique_pid(self, name):
        base = _slug(name)
        pid, n = base, 2
        while pid in self.cfg["perfis"]:
            pid = "%s_%d" % (base, n)
            n += 1
        return pid

    def _duplicate_profile(self):
        errors = self._commit_ui()
        if errors:
            self._show_errors(errors)
            return
        name, ok = QInputDialog.getText(
            self, "Duplicar perfil", "Nome do novo perfil (ex.: Rede de Esgoto):"
        )
        if not ok or not name.strip():
            return
        pid = self._unique_pid(name)
        new_prof = copy.deepcopy(self.cfg["perfis"][self._pid])
        new_prof["nome"] = name.strip()
        self.cfg["perfis"][pid] = new_prof
        self._pid = pid
        self.cfg["perfil_ativo"] = pid
        self._fill_profile_combo()
        self._load_profile_ui()

    def _rename_profile(self):
        prof = self.cfg["perfis"][self._pid]
        name, ok = QInputDialog.getText(
            self, "Renomear perfil", "Novo nome:", text=prof.get("nome", self._pid)
        )
        if ok and name.strip():
            prof["nome"] = name.strip()
            self._fill_profile_combo()

    def _remove_profile(self):
        if len(self.cfg["perfis"]) <= 1:
            QMessageBox.information(self, "Remover perfil", "É necessário manter ao menos um perfil.")
            return
        prof = self.cfg["perfis"][self._pid]
        reply = QMessageBox.question(
            self, "Remover perfil", "Remover o perfil '%s'?" % prof.get("nome", self._pid)
        )
        if reply != QMessageBox.Yes:
            return
        del self.cfg["perfis"][self._pid]
        self._pid = next(iter(self.cfg["perfis"]))
        self.cfg["perfil_ativo"] = self._pid
        self._fill_profile_combo()
        self._load_profile_ui()

    # ================================================================== #
    # Ações do rodapé
    # ================================================================== #
    def _restore_defaults(self):
        reply = QMessageBox.question(
            self, "Restaurar padrão",
            "Isso substituirá TODAS as configurações (todos os perfis) pelos valores originais "
            "do plugin. Continuar?"
        )
        if reply != QMessageBox.Yes:
            return
        self.cfg = ConfigManager.normalize(ConfigManager.defaults())
        self._pid = self.cfg["perfil_ativo"]
        self._fill_profile_combo()
        self._load_profile_ui()

    def _import_json(self):
        """Importa perfil(is): cria os novos e atualiza os de mesmo nome."""
        errors = self._commit_ui()  # preserva o que já foi editado na tela
        if errors:
            self._show_errors(errors)
            return
        path, _ = QFileDialog.getOpenFileName(
            self, "Importar perfil de rede", "", "JSON (*.json)"
        )
        if not path:
            return
        try:
            profiles, exported_at = ConfigManager.read_profiles_file(path)
        except (OSError, ValueError) as exc:
            QMessageBox.critical(self, "Importar perfil", str(exc))
            return

        existing = {
            ConfigManager.profile_key(p.get("nome", pid)): pid
            for pid, p in self.cfg["perfis"].items()
        }
        to_update = [p["nome"] for p in profiles
                     if ConfigManager.profile_key(p["nome"]) in existing]
        if to_update:
            date = " (exportado em %s)" % exported_at if exported_at else ""
            reply = QMessageBox.question(
                self, "Atualizar perfis existentes",
                "Já existem perfis com o mesmo nome. As configurações deles serão "
                "SUBSTITUÍDAS pelas do arquivo%s:\n\n  - %s\n\nContinuar?"
                % (date, "\n  - ".join(to_update))
            )
            if reply != QMessageBox.Yes:
                return

        created, updated, last_pid = [], [], None
        for prof in profiles:
            key = ConfigManager.profile_key(prof["nome"])
            pid = existing.get(key)
            if pid is not None:
                prof["nome"] = self.cfg["perfis"][pid].get("nome", prof["nome"])
                self.cfg["perfis"][pid] = prof
                updated.append(prof["nome"])
            else:
                pid = self._unique_pid(prof["nome"])
                self.cfg["perfis"][pid] = prof
                existing[key] = pid
                created.append(prof["nome"])
            last_pid = pid

        self._pid = last_pid
        self.cfg["perfil_ativo"] = last_pid
        self._fill_profile_combo()
        self._load_profile_ui()

        lines = []
        if created:
            lines.append("Perfis criados: " + ", ".join(created))
        if updated:
            lines.append("Perfis atualizados: " + ", ".join(updated))
        lines.append("\nClique em Salvar para gravar as alterações.")
        QMessageBox.information(self, "Importar perfil", "\n".join(lines))

    def _export_json(self):
        """Exporta somente o perfil (cidade) selecionado."""
        errors = self._commit_ui()
        if errors:
            self._show_errors(errors)
            return
        prof = self.cfg["perfis"][self._pid]
        path, _ = QFileDialog.getSaveFileName(
            self, "Exportar perfil de rede",
            "perfil_%s.json" % _slug(prof.get("nome", self._pid)), "JSON (*.json)"
        )
        if not path:
            return
        try:
            ConfigManager.export_profile_file(prof, path)
        except OSError as exc:
            QMessageBox.critical(self, "Exportar perfil", str(exc))

    def _preview(self):
        errors = self._commit_ui()
        if errors:
            self._show_errors(errors)
            return
        if self._preview_callback:
            self._preview_callback(copy.deepcopy(self.cfg))

    def _save(self):
        errors = self._commit_ui()
        if errors:
            self._show_errors(errors)
            return
        ConfigManager.save(self.cfg)
        self.accept()
