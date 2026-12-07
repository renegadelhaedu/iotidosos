"""Verificação do POST /alerta enviado pelos dispositivos (ESP32 e balanco_mao.py).

Fica fora do server.py, sem eventlet, para poder ser testada isoladamente.

Contrato (o firmware do ESP32 segue exatamente isto):
- corpo JSON de até 512 bytes: {"dispositivo": "<id>", "tipo": "<botao|gas|gesto>", "contador": <inteiro >= 1>}
- header X-Sentinela-Assinatura: HMAC-SHA256 em hex minúsculo dos BYTES BRUTOS do corpo,
  com chave = os 64 caracteres hex da chave do dispositivo usados como texto ASCII.
"""
import hashlib
import hmac
import json

from database.dao import DispositivoDAO

TAMANHO_MAX_CORPO = 512

# Lista fechada de tipos aceitos e o texto que vai no WhatsApp para cada um.
# A mensagem é montada só daqui e do número da casa: nada que o dispositivo mande vira texto.
ROTULOS_ALERTA = {
    "botao": "botão de alerta pressionado",
    "gas": "vazamento de gás detectado",
    "gesto": "pedido de ajuda por gesto detectado",
}

# Maior inteiro que o SQLite guarda; acima disso o UPDATE do contador estouraria (OverflowError)
CONTADOR_MAX = 2**63 - 1

# Com dispositivo inexistente o HMAC é calculado mesmo assim, contra esta chave, para o tempo
# de resposta não revelar quais ids existem
CHAVE_FICTICIA = "0" * 64

ERRO_CORPO_GRANDE = {"erro": "corpo muito grande"}
ERRO_INVALIDA = {"erro": "requisicao invalida"}
ERRO_NAO_AUTORIZADO = {"erro": "nao autorizado"}
ERRO_CONTADOR = {"erro": "contador repetido"}


def verificar_alerta(corpo, assinatura, session):
    """Confere corpo e assinatura de um alerta e, se tudo bater, aceita o contador.

    Devolve (status, dados): com 200, dados = {"numero_casa", "tipo"} para o servidor
    registrar o alerta; nos outros casos, dados é o JSON de erro a devolver ao cliente.
    """
    if len(corpo) > TAMANHO_MAX_CORPO:
        return 413, ERRO_CORPO_GRANDE

    try:
        dados = json.loads(corpo)
    except ValueError:
        # JSONDecodeError e UnicodeDecodeError são subclasses de ValueError
        return 400, ERRO_INVALIDA
    if not isinstance(dados, dict):
        return 400, ERRO_INVALIDA

    id_dispositivo = dados.get("dispositivo")
    tipo = dados.get("tipo")
    contador = dados.get("contador")
    if not isinstance(id_dispositivo, str) or not isinstance(tipo, str):
        return 400, ERRO_INVALIDA
    # bool é subclasse de int em Python: sem esta checagem, true passaria como contador 1
    if isinstance(contador, bool) or not isinstance(contador, int):
        return 400, ERRO_INVALIDA
    if contador < 1 or contador > CONTADOR_MAX:
        return 400, ERRO_INVALIDA

    dao = DispositivoDAO(session)
    dispositivo = dao.obter_dispositivo(id_dispositivo)
    chave = CHAVE_FICTICIA if dispositivo is None else dispositivo.chave
    # Assina os bytes recebidos, sem re-serializar o JSON (a ordem e os espaços fazem parte da assinatura)
    esperada = hmac.new(chave.encode("ascii"), corpo, hashlib.sha256).hexdigest()
    # Comparação em bytes: compare_digest com str estoura TypeError se o header tiver caractere não ASCII
    assinatura_ok = hmac.compare_digest(esperada.encode("ascii"), assinatura.encode("utf-8", "replace"))
    # Mesma resposta para id inexistente, dispositivo inativo e assinatura errada
    if dispositivo is None or not dispositivo.ativo or not assinatura_ok:
        return 401, ERRO_NAO_AUTORIZADO

    if tipo not in ROTULOS_ALERTA:
        return 400, ERRO_INVALIDA

    if not dao.aceitar_contador(id_dispositivo, contador):
        return 409, ERRO_CONTADOR

    # A casa vem do cadastro do dispositivo, nunca do corpo
    return 200, {"numero_casa": dispositivo.numero_casa, "tipo": tipo}
