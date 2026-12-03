# Exportar para DXF SAA (plugin QGIS 3.x)

Trata atributos (tipo, diâmetro, material) de redes de abastecimento de água e exporta
camadas lineares para DXF (AutoCAD 2018+), criando as layers CAD com cor, espessura e
tipo de linha.

## Instalação
1. QGIS > Complementos > Gerenciar e instalar complementos > **Instalar a partir de ZIP**
   e selecione `exportar_dxf_saa.zip`
   (ou copie a pasta `exportar_dxf_saa` para a pasta de plugins do perfil do QGIS).
2. Ative o plugin. Na primeira exportação, se o `ezdxf` não existir, o plugin oferece
   instalá-lo automaticamente em `ext_libs/`. Manualmente (OSGeo4W Shell):
   `python -m pip install ezdxf`

## Uso
* Selecione a(s) camada(s) linear(es) no painel Camadas e clique em **Exportar para DXF SAA**.
* Botão direito no botão da barra: **Configurações** / **Pré-visualizar layers DXF**.
* Também em Complementos > Exportar para DXF SAA.

## Configurações
Campos, regras, layers CAD, tabela de cores e opções ficam em QSettings.
Para esgoto ou outra cidade: Configurações > Perfil > Duplicar.

### Compartilhar perfis (uma cidade = um perfil)
* **Exportar perfil (JSON):** grava somente o perfil selecionado no topo da tela
  (sem as opções pessoais, como pré-visualização e versão do DXF).
* **Importar perfil (JSON):** o perfil é identificado pelo NOME (sem diferenciar
  maiúsculas, acentos e espaços repetidos).
  * Nome novo: o perfil é criado.
  * Nome já existente: o plugin pede confirmação e substitui as configurações desse perfil.
  * Nada é gravado até clicar em **Salvar**.
* Arquivos antigos (configuração completa, vários perfis) também podem ser importados.

`resources.qrc` é opcional: o ícone é carregado diretamente de `icon.png`.
