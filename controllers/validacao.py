"""Validação dos formulários de pessoa (cadastro e edição), sem Flask, para testar isolado.

- numero_casa só com dígitos: o valor vai para atributos HTML e para o casamento com o
  número da casa dos dispositivos (registrar_dispositivo.py usa a mesma regra). "Casa 1"
  nunca recebia o WhatsApp do dispositivo da casa "1".
- telefone de emergência no formato internacional com "+": o CallMeBot recusa número sem o
  código do país, e a falha só aparecia no log, no meio de uma emergência.
"""
import re
from datetime import date

CASA_FORMATO = re.compile(r"\d{1,4}", re.ASCII)
TELEFONE_INTERNACIONAL = re.compile(r"\+\d{8,15}", re.ASCII)
SEPARADORES_TELEFONE = re.compile(r"[\s\-().]")
# O CallMeBot entrega números (ex.: 123456); letras ficam aceitas por precaução. Espaço ou
# frase (colar a mensagem inteira do CallMeBot) é recusado.
APIKEY_FORMATO = re.compile(r"[A-Za-z0-9]{4,64}", re.ASCII)

TAMANHO_MAX = {'nome': 120, 'telefone': 30, 'historico_medico': 5000}


def _texto(form, campo):
    return (form.get(campo) or '').strip()


def validar_dados_pessoa(form):
    """Valida e normaliza os campos do formulário de pessoa, menos a API key.

    Devolve (dados, erros): dados com os seis campos já normalizados; erros com as mensagens
    para a tela (lista vazia quando está tudo certo).
    """
    erros = []
    dados = {campo: _texto(form, campo) for campo in
             ('nome', 'numero_casa', 'data_nascimento', 'telefone', 'historico_medico')}
    # Guarda só "+" e dígitos: "+55 (83) 99999-9999" vira "+5583999999999"
    dados['telefone_emergencia'] = SEPARADORES_TELEFONE.sub('', form.get('telefone_emergencia') or '')

    if not dados['nome']:
        erros.append("Informe o nome.")
    for campo, limite in TAMANHO_MAX.items():
        if len(dados[campo]) > limite:
            erros.append(f"O campo {campo.replace('_', ' ')} aceita no máximo {limite} caracteres.")

    if not CASA_FORMATO.fullmatch(dados['numero_casa']):
        erros.append("O número da casa deve ter só dígitos (de 1 a 4), por exemplo 12.")

    if not dados['data_nascimento']:
        erros.append("Informe a data de nascimento.")
    else:
        try:
            date.fromisoformat(dados['data_nascimento'])
        except ValueError:
            erros.append("Data de nascimento inválida.")

    if dados['telefone_emergencia'] and not TELEFONE_INTERNACIONAL.fullmatch(dados['telefone_emergencia']):
        erros.append("O telefone de emergência precisa do código do país com +, por exemplo +5583999999999.")

    return dados, erros


def validar_apikey(valor):
    """Devolve (apikey, erro). Campo em branco devolve (None, None)."""
    apikey = (valor or '').strip()
    if not apikey:
        return None, None
    if not APIKEY_FORMATO.fullmatch(apikey):
        return None, ("A API key do CallMeBot tem só letras e números, sem espaços "
                      "(o CallMeBot manda algo como 123456).")
    return apikey, None


ERRO_APIKEY_SEM_TELEFONE = ("Com API key do CallMeBot, informe também o telefone de emergência: "
                            "sem ele o WhatsApp não sai.")
