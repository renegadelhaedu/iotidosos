import logging
import os
import threading
import time
import unicodedata

import requests

from controllers.alerta import ROTULOS_ALERTA

logger = logging.getLogger(__name__)

BREVO_SMS_URL = "https://api.brevo.com/v3/transactionalSMS/send"

# Mesmo critério do WhatsApp e do e-mail: o dispositivo já recebeu 200 e não reenvia
SMS_TENTATIVAS = 3
SMS_ESPERA_S = 30
# Cada SMS custa crédito: um intervalo mínimo por casa e tipo evita gastar com toques repetidos
SMS_INTERVALO_S = 300
# (numero_casa, tipo) -> time.monotonic() do último envio liberado; só em memória
_ultimo_sms = {}


def _so_ascii(texto):
    """Tira os acentos: texto só com ASCII cabe em 160 caracteres por SMS; com acento (Unicode), em 70."""
    return unicodedata.normalize("NFKD", texto).encode("ascii", "ignore").decode("ascii")


def _codigo_do_erro(resposta):
    """Campo "code" do erro do Brevo (ex.: unauthorized), para saber o motivo sem logar o corpo."""
    try:
        return repr(str(resposta.json().get("code", ""))[:40])
    except (ValueError, AttributeError):
        return "''"


def enviar_sms(chave, remetente, destinatario, texto):
    """Envia um SMS pelo Brevo a um número; devolve True se ele aceitou (qualquer 2xx).

    A chave vai só no cabeçalho api-key. Por isso só o tipo da exceção, o status e o código do erro
    vão para o log: nunca a chave, o texto nem o número. Erro de configuração (4xx, menos 429), como
    chave inválida, IP não autorizado ou falta de crédito, não melhora esperando: não repete.
    """
    for tentativa in range(1, SMS_TENTATIVAS + 1):
        try:
            resposta = requests.post(
                BREVO_SMS_URL,
                headers={"api-key": chave, "accept": "application/json"},
                json={"sender": remetente, "recipient": destinatario, "content": texto, "type": "transactional"},
                timeout=10,
            )
        except Exception as e:
            logger.warning("SMS: tentativa %s de %s falhou ao chamar o Brevo (%s)",
                           tentativa, SMS_TENTATIVAS, type(e).__name__)
        else:
            if 200 <= resposta.status_code < 300:
                logger.info("SMS: aceito pelo Brevo na tentativa %s", tentativa)
                return True
            logger.warning("SMS: tentativa %s de %s, Brevo respondeu %s %s",
                           tentativa, SMS_TENTATIVAS, resposta.status_code, _codigo_do_erro(resposta))
            if 400 <= resposta.status_code < 500 and resposta.status_code != 429:
                return False

        if tentativa < SMS_TENTATIVAS:
            # O server.py chama eventlet.monkey_patch() antes de importar este módulo: o sleep cede a vez
            time.sleep(SMS_ESPERA_S)

    logger.error("SMS: desistiu após %s tentativas", SMS_TENTATIVAS)
    return False


def avisar_por_sms(numero_casa, tipo_alerta):
    """Roda em segundo plano: manda o SMS a cada número de SMS_DESTINATARIOS.

    Só age com as três variáveis de ambiente definidas: BREVO_API_KEY, SMS_REMETENTE (nome de até 11
    letras ou números, sem espaço) e SMS_DESTINATARIOS (números com código do país, separados por vírgula).
    """
    chave = os.environ.get("BREVO_API_KEY", "").strip()
    remetente = os.environ.get("SMS_REMETENTE", "").strip()
    destinatarios = [d.strip() for d in os.environ.get("SMS_DESTINATARIOS", "").split(",") if d.strip()]
    if not (chave or remetente or destinatarios):
        return  # canal desligado
    if not (chave and remetente and destinatarios):
        logger.warning("SMS: configuração incompleta; defina BREVO_API_KEY, SMS_REMETENTE e SMS_DESTINATARIOS")
        return

    chave_intervalo = (numero_casa, tipo_alerta)
    agora = time.monotonic()
    ultimo = _ultimo_sms.get(chave_intervalo)
    if ultimo is not None and agora - ultimo < SMS_INTERVALO_S:
        logger.warning("SMS não enviado: casa %s, tipo %s, dentro do intervalo mínimo de %s s",
                       numero_casa, tipo_alerta, SMS_INTERVALO_S)
        return
    _ultimo_sms[chave_intervalo] = agora

    entregue = False
    try:
        # Só tipo (lista fechada) e número da casa: sem nome nem dado de saúde na mensagem (LGPD)
        texto = _so_ascii(f"SENTINELA: Casa {numero_casa} - {ROTULOS_ALERTA[tipo_alerta]}.")
        # Um envio por número, em paralelo: a espera das tentativas de um não atrasa os outros
        resultados = []
        threads = [threading.Thread(target=lambda d=d: resultados.append(enviar_sms(chave, remetente, d, texto)))
                   for d in destinatarios]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        entregue = any(resultados)
        if not entregue:
            logger.error("SMS: nenhum número recebeu o alerta %s da casa %s", tipo_alerta, numero_casa)
    except Exception:
        logger.exception("SMS: falha ao avisar a casa %s", numero_casa)
    finally:
        # Se ninguém recebeu, o próximo toque da casa tenta de novo em vez de ser calado pelo intervalo
        if not entregue and _ultimo_sms.get(chave_intervalo) == agora:
            del _ultimo_sms[chave_intervalo]
