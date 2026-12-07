import logging
import time

import requests

logger = logging.getLogger(__name__)

CALLMEBOT_URL = "https://api.callmebot.com/whatsapp.php"

# O dispositivo já recebeu 200 do servidor e não reenvia o alerta: se o CallMeBot falhar,
# só uma nova tentativa daqui garante que o cuidador receba a mensagem
WHATSAPP_TENTATIVAS = 3
# Espera entre tentativas, para dar tempo de uma queda curta de rede ou do CallMeBot passar
WHATSAPP_ESPERA_S = 30


def enviar_whatsapp(telefone, apikey, texto):
    """Envia `texto` por WhatsApp (CallMeBot) para um contato; devolve True se o CallMeBot aceitou.

    Tenta até WHATSAPP_TENTATIVAS vezes e para no primeiro status 200.
    A apikey viaja na query string, então a URL montada pelo requests, o str() e o repr()
    das exceções dele carregam a chave: nada disso pode ir para log, print ou resposta.
    Por isso só o tipo da exceção, o status HTTP e o número da tentativa são registrados.
    """
    for tentativa in range(1, WHATSAPP_TENTATIVAS + 1):
        try:
            # params= codifica telefone (com o "+"), texto e apikey na URL
            resposta = requests.get(
                CALLMEBOT_URL,
                params={"phone": telefone, "text": texto, "apikey": apikey},
                timeout=10,
            )
        except Exception as e:
            # Exception e não só RequestException: qualquer erro aqui pode trazer a URL com a chave na mensagem
            logger.warning("WhatsApp: tentativa %s de %s falhou ao chamar o CallMeBot (%s)",
                           tentativa, WHATSAPP_TENTATIVAS, type(e).__name__)
        else:
            if resposta.status_code == 200:
                logger.info("WhatsApp: mensagem aceita pelo CallMeBot na tentativa %s", tentativa)
                return True
            logger.warning("WhatsApp: tentativa %s de %s, CallMeBot respondeu status %s",
                           tentativa, WHATSAPP_TENTATIVAS, resposta.status_code)

        if tentativa < WHATSAPP_TENTATIVAS:
            # O server.py chama eventlet.monkey_patch() antes de importar este módulo: este sleep
            # cede a vez a outros greenlets e não trava o servidor
            time.sleep(WHATSAPP_ESPERA_S)

    logger.error("WhatsApp: desistiu após %s tentativas", WHATSAPP_TENTATIVAS)
    return False
