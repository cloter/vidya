#!/usr/bin/env python3
# =====================================
# Analisar PDF via OpenWebUI + Ollama
# =====================================
import yaml
import glob
from pathlib import Path
from typing import Dict
import argparse
from typing import Optional, Type, Any, Dict, Tuple, List
import json
from jsonschema import Draft7Validator, ValidationError, FormatChecker
import os
import re
import sys
import requests
import pandas as pd
import time
from pydantic import BaseModel, Field, ValidationError, create_model
import random
import sqlite3
import base64

# To delete all containers including its volumes use,
# - docker rm -vf $(docker ps -aq)
# To delete all the images,
# - docker rmi -f $(docker images -aq)

# Bibliotecas de imagem
try:
    from PIL import Image, ExifTags
except ImportError:
    print("Erro: Biblioteca Pillow necessária. Instale com 'pip install Pillow'", file=sys.stderr)
    sys.exit(1)

# Tente importar json_repair, senão use json padrão (com menos tolerância a erros)
try:
    import json_repair
    USE_JSON_REPAIR = True
except ImportError:
    USE_JSON_REPAIR = False

"""
DOC="/home/$USER/Documentos/CASE 2017/Gmail - Confirmação de inscrição para CASE 2017 - Pedido AH34ML.pdf" 
python3 /home/$USER/Projetos/pattypan-code/code/openwebui-companion.py -a upload -d "$DOC"

FID=b3b78547-e012-4d4d-ba7e-1beb183e2667
python3 /home/$USER/Projetos/pattypan-code/code/openwebui-companion.py -a chat -c $FID -m 2
"""

DB_PATH = os.path.expanduser("~/vidya/projetos/process_metadata.db")
DB_TABLE="metadata"

# MoonShot API Key
# sk-cIJQ1UnWkiXgc2HgacQqCZxV3LoxTlNUEncSkvVSPPgkyvBm

# /home/$USER/Documentos/Documentos-PDF-Teste-IA/
#!/usr/bin/env python3

# time python3 openwebui-companion.py -a document -i "/home/museu01/Documentos/Documentos-PDF-Teste-IA/pattypan 2025-11-04 13_48_38.xls" -o /tmp/s.xls -s Data
# Endpoints configuration
WEBUI_UPLOAD = "/api/v1/files/"
WEBUI_CHAT = "/api/chat/completions"

# --- CONFIGURAÇÃO ---
OWUI_SERVER = 5  # 3 -> RPI local / 5 -> SAMSUNG local 
CONFIG_FILE = os.path.expanduser("~/vidya/servers/owui_servers.yaml")
LLMS_FILE = os.path.expanduser("~/vidya/servers/ia_models.yaml")
WEBUI_URL = "" # extraído do yaml de configuração
API_KEY = "" # extraído do yaml de configuração
# --------------------

LLM_MODELS = []
# ---------- vision start
VISION_MODELS = [] # Lista de tipos que são imagens (ex: ['fotografia', 'imagem'])
# ---------- vision end

classes_desc = None

# -------------------- COMEÇO INCLUIDO VISION

def get_config_from_db(key: str, default_value: str = "") -> str:
    """Busca configuração via script check_config_db.sh"""
    
    cmd = ["check_config_db", "-v", json.dumps({key: ""})]

    try:
        result = subprocess.run(cmd, capture_output=True, text=True, check=True)
        data = json.loads(result.stdout)
        return data.get(key, default_value)
    except Exception as e:
        # Silencioso ou debug
        return default_value

def load_vision_types():
    """Carrega a lista de tipos considerados 'imagem' do banco de config."""
    # Padrão caso o banco esteja vazio
    default_types = "Fotografia,Fotografia_Antigo,Imagem,Imagem_Antigo,Foto,Cartaz,Mapa,Desenho,Negativo,Negativo_Antigo,Pintura,Quadro"
    
    raw_val = get_config_from_db("modelos_imagens", "")
    
    if not raw_val:
        return default_types.split(',')
    
    # Limpa espaços e cria lista
    return [x.strip() for x in raw_val.split(',') if x.strip()]

def encode_image_base64(image_path: str) -> str:
    """Lê imagem e converte para string Base64."""
    with open(image_path, "rb") as image_file:
        return base64.b64encode(image_file.read()).decode('utf-8')

def get_exif_data(image_path: str) -> str:
    """Tenta extrair data e autor do EXIF para ajudar a IA."""
    info_str = []
    try:
        img = Image.open(image_path)
        exif = img._getexif()
        if exif:
            # Mapeamento reverso de tags (ID -> Nome)
            exif_data = {
                ExifTags.TAGS[k]: v
                for k, v in exif.items()
                if k in ExifTags.TAGS
            }
            
            # Procura campos relevantes
            # 36867 = DateTimeOriginal, 306 = DateTime
            date_original = exif_data.get('DateTimeOriginal') or exif_data.get('DateTime')
            artist = exif_data.get('Artist') or exif_data.get('XPAuthor') # XPAuthor é comum em Windows
            
            if date_original:
                # Tenta formatar AAAA-MM-DD se vier como AAAA:MM:DD HH:MM:SS
                date_clean = str(date_original).split(' ')[0].replace(':', '-')
                info_str.append(f"Data EXIF detectada: {date_clean}")
            
            if artist:
                info_str.append(f"Autor/Fotógrafo EXIF: {artist}")

    except Exception:
        pass # Falha silenciosa no EXIF não deve parar o script
        
    if info_str:
        return "\n[Informação Técnica do Arquivo (EXIF)]: " + "; ".join(info_str)
    return ""


def check_config_db(json_input):
    # Configurações de caminho
    db_path = os.path.expanduser("~/vidya/servers/config.db")
    db_dir = os.path.dirname(db_path)
    table_name = "config"

    # Garante que o diretório existe
    if not os.path.exists(db_dir):
        os.makedirs(db_dir)

    # Carrega o JSON de entrada
    data = json.loads(json_input)
    
    # Detecta modo: Se todos os valores forem strings vazias, é modo LEITURA
    is_read_mode = all(value == "" for value in data.values())

    # Conecta ao banco de dados
    conn = sqlite3.connect(db_path)
    # Permite acessar colunas pelo nome (row['mode'])
    conn.row_factory = sqlite3.Row
    cursor = conn.cursor()

    try:
        # 1. Garantir que a tabela e a linha inicial existam (Independente do modo)
        cursor.execute(f"CREATE TABLE IF NOT EXISTS {table_name} (mode TEXT)")
        
        row_count = cursor.execute(f"SELECT COUNT(*) FROM {table_name}").fetchone()[0]
        if row_count == 0:
            cursor.execute(f"INSERT INTO {table_name} (mode) VALUES ('manual')")
            conn.commit()

        if is_read_mode:
            # ==========================================
            # LÓGICA DE LEITURA
            # ==========================================
            last_row = cursor.execute(f"SELECT * FROM {table_name} LIMIT 1").fetchone()
            
            # Converte o resultado do banco para dicionário
            db_data = dict(last_row) if last_row else {}
            
            # Monta o retorno: usa o valor do banco se existir, senão usa o template original
            # Filtra apenas as chaves que foram solicitadas no input_json
            result = {key: db_data.get(key, data[key]) for key in data}
            return json.dumps(result)

        else:
            # ==========================================
            # LÓGICA DE ESCRITA
            # ==========================================
            # 1. Evolução Dinâmica do Schema (Adicionar colunas novas se necessário)
            cursor.execute(f"PRAGMA table_info({table_name})")
            existing_columns = [col[1] for col in cursor.fetchall()]

            for key in data.keys():
                if key not in existing_columns:
                    # Nota: Nomes de colunas não aceitam placeholders (?), 
                    # mas como as chaves vêm do seu código, é seguro.
                    cursor.execute(f'ALTER TABLE {table_name} ADD COLUMN "{key}" TEXT')

            # 2. Preparar e executar o UPDATE
            keys = list(data.keys())
            values = list(data.values())
            # Monta a string: "chave1 = ?, chave2 = ?"
            set_clause = ", ".join([f'"{k}" = ?' for k in keys])
            
            cursor.execute(f"UPDATE {table_name} SET {set_clause}", values)
            conn.commit()

            # 3. Retornar o estado atual do 'mode'
            current_row = cursor.execute(f"SELECT mode FROM {table_name} LIMIT 1").fetchone()
            return json.dumps({"mode": current_row["mode"]})

    finally:
        conn.close()

        
def get_value_from_config(key: str, default_value: str):
    try:
        # 1. json.dumps cria o JSON corretamente, tratando aspas automaticamente
        query_json = json.dumps({key: ""})
        
        # 2. Chama sua função de banco de dados
        raw_response = check_config_db(query_json)
        
        # 3. Converte a resposta e pega a chave desejada
        # Não precisa de f-string no .get() se key já for string
        return json.loads(raw_response).get(key, default_value)
        
    except Exception as e:
        return default_value

# -------------------- FIM INCLUIDO VISION


def load_llm_models(filepath=LLMS_FILE):
    try:
        with open(filepath, 'r', encoding='utf-8') as file:
            # Carrega a estrutura completa do YAML
            data = yaml.safe_load(file)
            
            # List comprehension para extrair apenas os nomes
            # Navega em: data -> 'modelos' -> lista -> item['nome']
            models = [item['nome'] for item in data.get('modelos', [])]
            return models
            
    except FileNotFoundError:
        print(f"Erro: Arquivo '{filepath}' não encontrado.")
        return []
    except yaml.YAMLError as exc:
        print(f"Erro ao processar YAML: {exc}")
        return []
        
def load_server_config(server_n):
    # Verifica se o arquivo existe
    if not os.path.exists(CONFIG_FILE):
        print(f"Erro: Arquivo {CONFIG_FILE} não encontrado.")
        sys.exit(1)

    with open(CONFIG_FILE, 'r') as file:
        try:
            data = yaml.safe_load(file)
            server_list = data['servers']
            
            # Ajuste de índice: O usuário diz "1", o Python entende "0"
            index = server_n - 1
            
            # Verifica se o número escolhido existe na lista
            if index < 0 or index >= len(server_list):
                print(f"Erro: Servidor número {server_n} não existe no YAML.")
                sys.exit(1)

            # Seleciona o servidor
            selected = server_list[index]
            
            return selected['name'], selected['url'], selected['api_key']

        except yaml.YAMLError as exc:
            print(f"Erro ao ler YAML: {exc}")
            sys.exit(1)
        except KeyError as exc:
            print(f"Erro: Chave {exc} não encontrada no YAML.")
            sys.exit(1)


def _sanitizar_nome_campo(campo_id: str) -> str:
    """
    Converte 'dc:title' para 'dc_title' para ser um nome de variável Python válido.
    """
    # Substitui caracteres não alfanuméricos por underscore
    return re.sub(r'[^a-zA-Z0-9_]', '_', campo_id)

def criar_classe_dinamica(nome_modelo: str, yaml_data: dict) -> Type[BaseModel]:
    """
    Cria uma classe Pydantic em tempo de execução baseada nos campos do YAML.
    """
    campos_pydantic = {}
    
    for campo in yaml_data.get('campos', []):
        if campo.get('use') == "1":
            json_key = campo.get('id')  # Ex: "dc:title"
            python_var = _sanitizar_nome_campo(json_key) # Ex: "dc_title"
            
            # Configuração do Campo:
            # 1. Tipo: Optional[str] (para segurança, caso o LLM mande null)
            # 2. Field: alias=json_key permite que o Pydantic leia o JSON com "dc:title"
            #    mas salve no objeto Python como .dc_title
            campos_pydantic[python_var] = (Optional[str], Field(default=None, alias=json_key))

    # Cria a classe dinamicamente herdando de BaseModel
    modelo = create_model(
        nome_modelo, 
        **campos_pydantic
    )
    
    return modelo


def carregar_modelos_pydantic(directories: List[str]) -> Dict[str, Type[BaseModel]]:
    """
    Retorna um dict onde a chave é o nome do arquivo e o valor é a CLASSE Pydantic.
    Lê de múltiplas pastas. A ordem da lista define a prioridade (últimas sobrescrevem).
    """
    registry = {}

    for directory in directories:
        path_pattern = Path(directory) / "*.yaml"
        
        # print(f"🔍 Buscando modelos Pydantic em: {path_pattern}")

        for file_path in glob.glob(str(path_pattern)):
            filename = Path(file_path).stem # ex: 'fotografia'
            
            try:
                with open(file_path, 'r', encoding='utf-8') as f:
                    data = yaml.safe_load(f)
                    
                    # Nome da classe ex: FotografiaModel
                    class_name = filename.capitalize() + "Model"
                    
                    # Se já existe, avisa que está atualizando (opcional)
                    if filename in registry:
                        print(f"ℹ️  Atualizando modelo '{class_name}' com versão de {directory}")

                    # Cria a classe e salva no dicionário
                    # (Assume-se que 'criar_classe_dinamica' está disponível no escopo)
                    model_class = criar_classe_dinamica(class_name, data)
                    registry[filename] = model_class
                    
            except Exception as e:
                print(f"❌ Erro ao criar modelo para {filename} em {directory}: {e}")

    return registry
    
    
# --- 1. Definição do Modelo (Compatível com Py 3.8) ---
class AnaliseDocumento(BaseModel):
    titulo: str
    palavras_chave: str
    resumo: str
    # Python 3.8: Use Optional[str] em vez de str | None
    autor: Optional[str] = "Desconhecido"
    topicos: str
    

def _gerar_template_prompt_new(doc_id: None, yaml_data: dict, multipart: int, is_vision: bool = False) -> str:
    """
    Gera o prompt. Se is_vision=True, adapta o texto para análise visual.
    """
    info = yaml_data.get('info', {})
 
    # 1.5 Conectar ao banco e buscar os dados existentes para o doc_id
    # Usamos sqlite3.Row para poder acessar os resultados pelo nome da coluna (como um dicionário)
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    cursor = conn.cursor()

    # Busca a linha correspondente ao doc_id. Usamos '?' para evitar SQL Injection
    cursor.execute(f'SELECT * FROM "{DB_TABLE}" WHERE "pro:embed_id" = ?', (doc_id,))
    row = cursor.fetchone()

    # Transforma a linha em um dicionário para facilitar a verificação. 
    # Se a linha não existir no banco, assumimos um dicionário vazio.
    db_data = dict(row) if row else {}

    conn.close()
        
    if is_vision:
        contexto = info.get('descricao', 'Você é um arquivista visual especialista em fotografia e iconografia.')
        intro = "Sua tarefa é ANALISAR A IMAGEM fornecida visualmente e extrair metadados."
    else:
        contexto = info.get('descricao', 'Você é um assistente arquivista especialista em catalogação.')
        intro = "Sua tarefa é ler o documento fornecido e extrair metadados."

    json_schema = {}
    
    for campo in yaml_data.get('campos', []):
        if campo.get('use') == "1":
            chave = campo.get('id')
            
            # VERIFICAÇÃO DO BANCO DE DADOS:
            # Pega o valor da coluna no banco. Retorna None se a coluna não existir.
            valor_no_banco = db_data.get(chave)

            # Só prossegue se o valor no banco for nulo (None) ou uma string vazia ("")
            if valor_no_banco is None or str(valor_no_banco).strip() == "":
                instrucao = campo.get('cmd')
                tipo = campo.get('tipo', '')

                dicas = {
                    "TITULO": " (IMPORTANTE, 7 palavras no máximo)",
                    "DATA": " (Data no formato ISO AAAA-MM-DD se possível)",
                    "CURTO": " (SEJA CONCISO, forneça um texto de 30 a 50 palavras)",
                    "LONGO": " (SEJA DETALHADO, forneça um texto de 100 a 150 palavras)",
                    "PALAVRAS": " (3 a 5 palavras separadas por vírgulas)",
                    "NUMERO": " (Algarismo decimal)",
                    "TAMANHO": " (DIMENSÕES, largura x altura x profundidade em milímetros)"
                }

                dica_extra = dicas.get(tipo, "")
                
                json_schema[chave] = f"<{instrucao} {dica_extra}>"

    prompt_base = f"""
{contexto}
{intro}
Responda ESTRITAMENTE com um JSON válido. 
- Não use blocos de código markdown (```json).
- Não inclua texto introdutório ou conclusivo.
- Se uma informação não estiver clara no documento, use uma string vazia.
- As respostas serão inteiramente em porguguês, traduza se necessário.
- Proibido o uso de aspas simples, remova do original se necessário.
"""
    if multipart == 1:
         return f"{prompt_base}\nModelo ARRAY JSON esperado:\n[ {json.dumps(json_schema, ensure_ascii=False)}, ... ]"
    else:
         return f"{prompt_base}\nModelo JSON esperado:\n{json.dumps(json_schema, ensure_ascii=False)}"

def load_prompt_library_new(doc_id: None, directories: List[str], multipart: int, is_vision: bool) -> Dict[str, str]:
    library = {}
    for directory in directories:
        for file_path in glob.glob(str(Path(directory) / "*.yaml")):
            filename = Path(file_path).stem
            try:
                with open(file_path, 'r', encoding='utf-8') as f:
                    data = yaml.safe_load(f)
                    library[filename] = _gerar_template_prompt_new(doc_id, data, multipart, is_vision)
            except: pass
    return library


def _gerar_template_prompt(doc_id: None, yaml_data: dict, multipart: int) -> str:
    """
    Converte o dicionário do YAML em uma string de prompt otimizada para LLMs.
    """
    # 1. Extrai informações do cabeçalho (System Instruction)
    info = yaml_data.get('info', {})
    contexto = info.get('descricao', 'Você é um assistente arquivista especialista em catalogação e acervos documentais museais.')
    
    # 1.5 Conectar ao banco e buscar os dados existentes para o doc_id
    # Usamos sqlite3.Row para poder acessar os resultados pelo nome da coluna (como um dicionário)
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    cursor = conn.cursor()

    # Busca a linha correspondente ao doc_id. Usamos '?' para evitar SQL Injection
    cursor.execute(f'SELECT * FROM "{DB_TABLE}" WHERE "pro:embed_id" = ?', (doc_id,))
    row = cursor.fetchone()

    # Transforma a linha em um dicionário para facilitar a verificação. 
    # Se a linha não existir no banco, assumimos um dicionário vazio.
    db_data = dict(row) if row else {}

    conn.close()
    
    # 2. Constrói o esqueleto do JSON esperado
    # Mapeia o 'id' do YAML para a chave do JSON e o 'prompt' para a descrição do valor
    json_schema = {}
    
    for campo in yaml_data.get('campos', []):
        if campo.get('use') == "1":
            chave = campo.get('id')
            
            # VERIFICAÇÃO DO BANCO DE DADOS:
            # Pega o valor da coluna no banco. Retorna None se a coluna não existir.
            valor_no_banco = db_data.get(chave)

            # Só prossegue se o valor no banco for nulo (None) ou uma string vazia ("")
            if valor_no_banco is None or str(valor_no_banco).strip() == "":
                instrucao = campo.get('cmd')
                tipo = campo.get('tipo', '')

                dicas = {
                    "TITULO": " (IMPORTANTE, 7 palavras no máximo)",
                    "DATA": " (Data no formato ISO AAAA-MM-DD se possível)",
                    "CURTO": " (SEJA CONCISO, forneça um texto de 30 a 50 palavras)",
                    "LONGO": " (SEJA DETALHADO, forneça um texto de 100 a 150 palavras)",
                    "PALAVRAS": " (3 a 5 palavras separadas por vírgulas)",
                    "NUMERO": " (Algarismo decimal)",
                    "TAMANHO": " (DIMENSÕES, largura x altura x profundidade em milímetros)"
                }

                dica_extra = dicas.get(tipo, "")
                
                # O valor no exemplo JSON será a instrução para o LLM
                json_schema[chave] = f"<{instrucao} {dica_extra}>"

    # 3. Monta o texto final do prompt
    prompt_text = f"""
{contexto}

Sua tarefa é analisar o documento fornecido e extrair metadados estruturados.
Responda ESTRITAMENTE com um JSON válido. 
- Não use blocos de código markdown (```json).
- Não inclua texto introdutório ou conclusivo.
- Se uma informação não estiver clara no documento, use uma string vazia.
- As respostas serão inteiramente em porguguês, traduza se necessário.
- Proibido o uso de aspas simples, remova do original se necessário.

Modelo de resposta JSON esperado:
{json.dumps(json_schema, indent=2, ensure_ascii=False)}
"""
    prompt_text_deep = f"""
{contexto}

Sua tarefa é analisar o documento fornecido e extrair metadados estruturados.
Responda ESTRITAMENTE com um ARRAY JSON válido, cercado por colchetes '[' ... ']'.
- Não use blocos de código markdown (```json).
- Não inclua texto introdutório ou conclusivo.
- Se uma informação não estiver clara no documento, use uma string vazia.
- As respostas serão inteiramente em porguguês, traduza se necessário.
- Proibido o uso de aspas simples, remova do original se necessário.
- O exemplo abaixo é somente para formatação. Poderá haver muitos elementos no ARRAY JSON.

Modelo de resposta JSON esperado:
[ {json.dumps(json_schema, indent=2, ensure_ascii=False)}, {json.dumps(json_schema, indent=2, ensure_ascii=False)} ]
"""
    if multipart == 0:
        prmpt = prompt_text
    else: 
        prmpt = prompt_text_deep

    return prmpt

def load_prompt_library(doc_id: None, directories: List[str], multipart: int) -> Dict[str, str]:
    """
    Lê todos os YAMLs de uma lista de pastas e retorna um dicionário unificado.
    
    Args:
        directories (List[str]): Lista com os caminhos das pastas (ex: ["./modelos", "./custom_prompts"])
        
    Retorna:
        Dict[str, str]: Dicionário com chave = nome do arquivo e valor = prompt formatado.
        
    Nota: Se houver arquivos com o mesmo nome em pastas diferentes, o último lido sobrescreverá o anterior.
    """
    library = {}

    # Itera sobre cada diretório passado na lista
    for directory in directories:
        path_pattern = Path(directory) / "*.yaml"
        
        # print(f"🔍 Buscando arquivos em: {path_pattern}")

        for file_path in glob.glob(str(path_pattern)):
            filename = Path(file_path).stem  # ex: 'fotografia' de 'fotografia.yaml'

            try:
                with open(file_path, 'r', encoding='utf-8') as f:
                    data = yaml.safe_load(f)
                    
                    # Validação básica
                    if 'info' not in data or 'campos' not in data:
                        print(f"⚠️  Ignorando {filename}.yaml em {directory}: Estrutura inválida.")
                        continue
                    
                    # Se o arquivo já existe (sobrescrita), avisa (opcional)
                    if filename in library:
                        print(f"ℹ️  Atualizando definição de '{filename}' com versão de {directory}")

                    # Assume que _gerar_template_prompt está definido no escopo global ou importado
                    library[filename] = _gerar_template_prompt(doc_id, data, multipart)
                    
            except Exception as e:
                print(f"❌ Erro ao ler {filename}.yaml em {directory}: {e}")

    return library

# --- 2. Função de Limpeza e Parsing ---
def extrair_json_llm(texto_llm: str, multipart: int = 0) -> Any:
    """
    Limpa a string da LLM.
    Se multipart=1, prioriza encontrar uma lista [...].
    Se multipart=0, prioriza encontrar um objeto {...}.
    """
    # 1. Tenta encontrar bloco de código Markdown ```json ... ```
    padrao_markdown = r"```(?:json)?\s*(.*?)\s*```"
    match = re.search(padrao_markdown, texto_llm, re.DOTALL)
    
    if match:
        json_str = match.group(1)
    else:
        # 2. Fallback: Busca baseada no modo (Simples vs Multipart)
        if multipart == 1:
            # Modo Array: Busca primeiro '[' e último ']'
            start = texto_llm.find('[')
            end = texto_llm.rfind(']') + 1
        else:
            # Modo Objeto: Busca primeiro '{' e último '}'
            start = texto_llm.find('{')
            end = texto_llm.rfind('}') + 1
        
        if start != -1 and end != 0:
            json_str = texto_llm[start:end]
        else:
            json_str = texto_llm

    # 3. Parsing
    if USE_JSON_REPAIR:
        return json_repair.loads(json_str)
    else:
        return json.loads(json_str)

# --- 3. Função Principal de Validação ---
def processar_resposta(llm_output: str, doc_type: str, multipart: int) -> Any:
    """
    Converte a string JSON em objetos Pydantic validados.
    Retorna um objeto único (se multipart=0) ou uma lista de objetos (se multipart=1).
    """
    ClasseDesejada = classes_desc.get(doc_type)
    if not ClasseDesejada:
        print(f"Erro: Modelo para '{doc_type}' não encontrado.")
        return None

    try:
        # Passo A: Limpeza (String -> Dict ou List)
        dados = extrair_json_llm(llm_output, multipart)
        
        # Passo B: Validação Pydantic Híbrida
        if multipart == 1:
            # --- MODO MULTIPART (Espera Lista) ---
            if isinstance(dados, dict):
                # Se o LLM mandou um objeto único por engano, transformamos em lista
                dados = [dados]
            
            lista_validada = []
            if isinstance(dados, list):
                for i, item in enumerate(dados):
                    try:
                        # Valida cada item individualmente
                        obj = ClasseDesejada(**item)
                        lista_validada.append(obj)
                    except ValidationError as ve:
                        print(f"⚠️ Item {i} inválido ignorado: {ve.json()}")
                        # Opcional: Adicionar um objeto vazio ou placeholder aqui se desejar
            return lista_validada

        else:
            # --- MODO SIMPLES (Espera Dict) ---
            if isinstance(dados, list):
                # Se o LLM mandou lista por engano, pegamos o primeiro item
                if len(dados) > 0:
                    dados = dados[0]
                else:
                    return None
            
            # Validação única
            modelo = ClasseDesejada(**dados)
            return modelo
        
    except json.JSONDecodeError as e:
        print(f"Erro fatal: O texto não contém um JSON válido.\nErro: {e}")
    except ValidationError as e:
        print("Erro de Schema Global:")
        print(e.json())
    except Exception as e:
        print(f"Erro inesperado no processamento: {e}")
    
    return None

def vocab_colonize_json(json_str: str) -> str:
    """
    Convert a JSON string whose keys use underscore notation
    (vocab_field) into colon notation (vocab:field).
    Returns the transformed JSON string.
    """
    # 1. parse the incoming string
    data = json.loads(json_str)

    # 2. helper: fix one key
    def _fix(k: str) -> str:
        prefix, _, rest = k.partition("_")
        return f"{prefix}:{rest}" if rest else k

    # 3. rebuild object with new keys
    fixed = {_fix(k): v for k, v in data.items()}

    # 4. dump back to string
    return json.dumps(fixed, ensure_ascii=False, indent=None)

    
def get_llm_model(i: int) -> str:
    global LLM_MODELS
    size = len(LLM_MODELS)
    if size == 0:
        raise ValueError("LLM_MODELS is empty")

    return LLM_MODELS[i]

def validate_json_with_schema(instance: Any, schema: Dict) -> Tuple[bool, List[str]]:
    """
    Validate a Python object (parsed JSON) against a JSON Schema (dict).

    Returns:
        (is_valid, errors) where errors is a list of human-readable messages.
    """
    validator = Draft7Validator(schema, format_checker=FormatChecker())
    errors = []
    for err in validator.iter_errors(instance):
        # Build a readable path + message
        path = '.'.join(map(str, err.absolute_path)) or "<root>"
        errors.append(f"{path}: {err.message}")
    return (len(errors) == 0, errors)

def to_json_string(pydantic_obj):
    """
    Converts a Pydantic model back into a valid JSON string.
    Compatible with both Pydantic V1 and V2.
    """
    if pydantic_obj is None:
        return "{}"
        
    # Try Pydantic V2 method first (standard for new installations)
    if hasattr(pydantic_obj, 'model_dump_json'):
        return pydantic_obj.model_dump_json()
    
    # Fallback to Pydantic V1 method
    elif hasattr(pydantic_obj, 'json'):
        return pydantic_obj.json()
        
    # Ultimate fallback using standard json library
    else:
        return json.dumps(pydantic_obj.__dict__, default=str)


def upload_file_to_openwebui(file_path: str) -> str:
    """Upload a file to OpenWebUI and return the file ID."""
    if not os.path.isfile(file_path):
        raise FileNotFoundError(f"Arquivo não encontrado: {file_path}")

    url = WEBUI_URL + WEBUI_UPLOAD
    headers = {"Authorization": f"Bearer {API_KEY}"}
    with open(file_path, "rb") as f:
        files = {"file": f}
        response = requests.post(url, headers=headers, files=files)

    if response.status_code not in (200, 201):
        raise RuntimeError(f"UPLOAD_ERROR:{response.status_code}:{response.text}")

    try:
        data = response.json()
        # Try common keys for file ID
        file_id = (
            data.get("id")
            or data.get("file_id")
            or (data.get("result", {}).get("id") if isinstance(data.get("result"), dict) else None)
        )
        if not file_id:
            raise ValueError("NO_ID_IN_RESPONSE:" + response.text)
        return str(file_id)
    except json.JSONDecodeError:
        raise ValueError("NO_ID_IN_RESPONSE:" + response.text)


def chat_with_file(file_id: str, prompt_used: str, model_used: str, doc_type: str, multipart: int) -> Any:
    """Send prompt + file to LLM and parse structured response."""
    headers = {
        "Content-Type": "application/json",
    }
    if API_KEY:
        headers["Authorization"] = f"Bearer {API_KEY}"

    payload = {
        "model": model_used,
        "format": "json",
        "messages": [{"role": "user", "content": prompt_used}],
        "files": [{"type": "file", "id": file_id}],
        "stream": False,
    }

    # print(f"⏳ Enviando requisição para o modelo... (Multipart: {multipart})")
    response = requests.post(WEBUI_URL + WEBUI_CHAT, headers=headers, json=payload)
    response.raise_for_status()

    try:
        content = response.json()["choices"][0]["message"]["content"]
        # print("DEBUG RAW CONTENT:", content[:100], "...") # Descomente para debug
    except (KeyError, IndexError, TypeError):
        raise RuntimeError("Resposta inesperada da API de chat")

    # Processa a resposta usando a lógica Pydantic
    resultado_estruturado = processar_resposta(content, doc_type, multipart)
    
    # Se falhar a validação estruturada, tenta retornar o JSON cru como fallback
    if resultado_estruturado is None:
        print("⚠️ Validação Pydantic falhou ou retornou vazio. Tentando retornar JSON bruto.")
        try:
            return json.loads(content)
        except:
            return content

    # Prepara para retorno serializável (Dict ou List[Dict])
    if multipart == 1 and isinstance(resultado_estruturado, list):
        return [item.model_dump() if hasattr(item, 'model_dump') else item.dict() for item in resultado_estruturado]
    elif hasattr(resultado_estruturado, 'model_dump'):
        return resultado_estruturado.model_dump() # Pydantic v2
    elif hasattr(resultado_estruturado, 'dict'):
        return resultado_estruturado.dict() # Pydantic v1
    else:
        return resultado_estruturado


def chat_with_image(file_path: str, prompt_used: str, model_used: str, doc_type: str, multipart: int) -> Any:
    """NOVA FUNÇÃO: Processamento Visual (Base64)"""
    
    # 1. Prepara Imagem
    b64_image = encode_image_base64(file_path)
    exif_info = get_exif_data(file_path)
    
    # 2. Injeta EXIF no prompt se existir
    prompt_final = prompt_used
    if exif_info:
        prompt_final = f"{exif_info}\n\n{prompt_used}"

    headers = {"Content-Type": "application/json", "Authorization": f"Bearer {API_KEY}"}
    
    # 3. Payload Vision (OpenAI Compatible)
    # Nota: Alguns modelos via Ollama exigem 'images' separado, mas via OpenWebUI geralmente segue o padrão OpenAI Vision
    payload = {
        "model": model_used,
        "format": "json",
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt_final},
                    {
                        "type": "image_url",
                        "image_url": {
                            "url": f"data:image/jpeg;base64,{b64_image}"
                        }
                    }
                ]
            }
        ],
        "stream": False,
    }
    
    # print(f"DEBUG: Enviando imagem para {model_used} (DocType: {doc_type})")
    
    # print(f"⏳ Enviando requisição para o modelo... (Multipart: {multipart})")
    response = requests.post(WEBUI_URL + WEBUI_CHAT, headers=headers, json=payload)
    response.raise_for_status()

    try:
        content = response.json()["choices"][0]["message"]["content"]
        # print("DEBUG RAW CONTENT:", content[:100], "...") # Descomente para debug
    except (KeyError, IndexError, TypeError):
        raise RuntimeError("Resposta inesperada da API de chat")

    # Processa a resposta usando a lógica Pydantic
    resultado_estruturado = processar_resposta(content, doc_type, multipart)
    
    # Se falhar a validação estruturada, tenta retornar o JSON cru como fallback
    if resultado_estruturado is None:
        print("⚠️ Validação Pydantic falhou ou retornou vazio. Tentando retornar JSON bruto.")
        try:
            return json.loads(content)
        except:
            return content

    # Prepara para retorno serializável (Dict ou List[Dict])
    if multipart == 1 and isinstance(resultado_estruturado, list):
        return [item.model_dump() if hasattr(item, 'model_dump') else item.dict() for item in resultado_estruturado]
    elif hasattr(resultado_estruturado, 'model_dump'):
        return resultado_estruturado.model_dump() # Pydantic v2
    elif hasattr(resultado_estruturado, 'dict'):
        return resultado_estruturado.dict() # Pydantic v1
    else:
        return resultado_estruturado
    
LLM_MODELS = load_llm_models()
    
def main():
    global classes_desc
    global WEBUI_URL
    global API_KEY
    global VISION_MODELS
    
    parser = argparse.ArgumentParser(
        description="Fill doc descriptions into a spreadsheet."
    )

    parser.add_argument("-a", "--action", required=True, help="Ação")
    parser.add_argument("-d", "--doc", required=False, help="Nome do arquivo")
    parser.add_argument("-c", "--code", required=False, help="Código do arquivo")
    parser.add_argument("-t", "--type", required=False, help="Tipo de documento")
    parser.add_argument("-m", "--model", default=7, required=False, help="Modelo LLM (default: 7)")    
    parser.add_argument("-f", "--fractioned", default=0, required=False, help="0: Nornal | 1: Profunda")    
    args = parser.parse_args()

    args = parser.parse_args()
    action = args.action
    doc_path = args.doc
    doc_id = args.code
    
    model_llm = int(args.model)
    multipart = int(args.fractioned)
    doc_type = args.type
    
    # Desempacota os valores retornados pela função nas variáveis globais
    VISION_MODELS = load_vision_types()
    OWUI_SERVER = int(get_value_from_config('owui_server', 1))    
    WEBUI_NAME, WEBUI_URL, API_KEY = load_server_config(OWUI_SERVER)

    user = os.environ["USER"]    
    model_used = get_llm_model(model_llm)
    
    pastas_modelos = [f"/home/{user}/vidya/modelos", f"/home/{user}/vidya/modelos_deep"]    
    classes_desc = carregar_modelos_pydantic(pastas_modelos)

    # Verifica se é visão
    IS_VISION = doc_type in VISION_MODELS

    # Carrega os prompts na memória na inicialização do script
    # Supondo que seus yamls estejam na pasta 'modelos_yaml'
    PROMPTS = load_prompt_library(doc_id, pastas_modelos, multipart)
    dt = doc_type if action == "chat" else "livro"
    prompt_used = PROMPTS[dt]
    #print(f'PROMPT ANTIGO:{prompt_used}')
    
    PROMPTS_N = load_prompt_library_new(doc_id, pastas_modelos, multipart, is_vision=IS_VISION)
    dt_n = doc_type if action == "chat" else "livro"
    prompt_used_n = PROMPTS_N[dt_n]
    #print(f'PROMPT NOVO:{prompt_used_n}')


    if action == "upload":
        if IS_VISION:
            print("VISION_NO_UPLOAD_NEEDED") # Sinalizador
            return
    
        if not doc_path:
            print("Uso: script.py -a ['upload'|'chat'] [-c 'file_id' | -d caminho/do/arquivo.pdf]", file=sys.stderr)
            sys.exit(1)
        try:
            file_id = upload_file_to_openwebui(doc_path)
            print(file_id)
        except Exception as e:
            # Try to show GUI error if zenity is available (optional)
            error_msg = f"Erro ao enviar arquivo:\n{str(e)}"
            print(error_msg, file=sys.stderr)
            # Optional: try zenity
            try:
                import subprocess
                subprocess.run(["zenity", "--error", "--text", error_msg], check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            except (FileNotFoundError, subprocess.SubprocessError):
                pass  # zenity not available
            sys.exit(1)
        return

    if action == "chat":
        try:
            if IS_VISION:
                result = chat_with_image(doc_path, prompt_used, model_used, doc_type, multipart)
            else:
                result = chat_with_file(doc_id, prompt_used_n, model_used, doc_type, multipart)

            print(json.dumps(result, indent=2, ensure_ascii=False))

        except Exception as e:
            print(f"Erro no chat: {e}", file=sys.stderr)
            sys.exit(1)

if __name__ == "__main__":
    main()
