import logging
import os
import smtplib
import ssl
import time
from email.message import EmailMessage

import certifi

from controllers.alerta import ROTULOS_ALERTA

logger = logging.getLogger(__name__)

GMAIL_HOST = "smtp.gmail.com"
GMAIL_PORTA = 465
GMAIL_TIMEOUT_S = 10
# O smtplib.SMTP_SSL sem `context` usa um contexto que NÃO confere o certificado (CERT_NONE): quem estiver
# na mesma rede, ou falsificar o DNS, atenderia em smtp.gmail.com e receberia a senha de app no login.
# Este contexto exige certificado válido para o nome do servidor, com as CAs do certifi (já vem com o
# requests; não depende dos certificados do sistema do contêiner).
CONTEXTO_TLS = ssl.create_default_context(cafile=certifi.where())

# O dispositivo já recebeu 200 e não reenvia: só uma nova tentativa daqui garante o aviso
# quando a falha é passageira (rede ou Gmail fora do ar por instantes)
GMAIL_TENTATIVAS = 3
GMAIL_ESPERA_S = 30
# Intervalo mínimo entre dois e-mails da mesma casa para o mesmo tipo de alerta
GMAIL_INTERVALO_S = 300
# (numero_casa, tipo) -> time.monotonic() do último envio liberado; só em memória
_ultimo_email = {}


def _rodada(usuario, senha, pendentes, entregues, assunto, texto):
    """Uma conexão: entra no Gmail e manda um e-mail a cada destinatário pendente.

    Quem recebeu vai para `entregues`; quem recebeu e quem o Gmail recusou saem de `pendentes`.
    Se a conexão cair no meio, o que já foi entregue continua contado.
    """
    with smtplib.SMTP_SSL(GMAIL_HOST, GMAIL_PORTA, timeout=GMAIL_TIMEOUT_S, context=CONTEXTO_TLS) as smtp:
        smtp.login(usuario, senha)
        for destinatario in list(pendentes):
            mensagem = EmailMessage()
            mensagem["From"] = usuario
            mensagem["To"] = destinatario
            mensagem["Subject"] = assunto
            mensagem.set_content(texto)
            try:
                smtp.send_message(mensagem)
            except smtplib.SMTPRecipientsRefused:
                # Endereço inexistente ou recusado: tentar de novo não muda nada
                logger.warning("E-mail: o Gmail recusou um destinatário; ele sai da lista deste alerta")
                pendentes.remove(destinatario)
            else:
                pendentes.remove(destinatario)
                entregues.append(destinatario)


def enviar_email(usuario, senha, destinatarios, assunto, texto):
    """Envia um e-mail de texto a cada destinatário, um por pessoa; devolve True se algum recebeu.

    A senha de app e os endereços podem estar na mensagem de uma exceção do smtplib: só o tipo da
    exceção e o código SMTP vão para o log. Senha recusada não melhora esperando: não repete.
    """
    pendentes = list(destinatarios)
    entregues = []
    for tentativa in range(1, GMAIL_TENTATIVAS + 1):
        try:
            _rodada(usuario, senha, pendentes, entregues, assunto, texto)
        except smtplib.SMTPAuthenticationError:
            logger.error("E-mail: o Gmail recusou o login; confira GMAIL_USUARIO e a senha de app (não repete)")
            break
        except Exception as e:
            logger.warning("E-mail: tentativa %s de %s falhou (%s %s)", tentativa, GMAIL_TENTATIVAS,
                           type(e).__name__, getattr(e, "smtp_code", ""))
        if not pendentes:
            break
        if tentativa < GMAIL_TENTATIVAS:
            # O server.py chama eventlet.monkey_patch() antes de importar este módulo: o sleep cede a vez
            time.sleep(GMAIL_ESPERA_S)
    else:
        logger.error("E-mail: desistiu após %s tentativas", GMAIL_TENTATIVAS)

    if entregues:
        logger.info("E-mail: %s de %s destinatários receberam", len(entregues), len(destinatarios))
    return bool(entregues)


def avisar_por_email(numero_casa, tipo_alerta):
    """Roda em segundo plano: avisa por e-mail cada endereço de GMAIL_DESTINATARIOS.

    Só age com as três variáveis de ambiente definidas: GMAIL_USUARIO, GMAIL_SENHA_APP (a "senha de app"
    do Google, não a senha da conta) e GMAIL_DESTINATARIOS (separados por vírgula).
    """
    usuario = os.environ.get("GMAIL_USUARIO", "").strip()
    # O Google mostra a senha de app em blocos separados por espaço; o login aceita sem eles
    senha = os.environ.get("GMAIL_SENHA_APP", "").replace(" ", "").strip()
    destinatarios = [d.strip() for d in os.environ.get("GMAIL_DESTINATARIOS", "").split(",") if d.strip()]
    if not (usuario or senha or destinatarios):
        return  # canal desligado
    if not (usuario and senha and destinatarios):
        logger.warning("E-mail: configuração incompleta; defina GMAIL_USUARIO, GMAIL_SENHA_APP e GMAIL_DESTINATARIOS")
        return

    chave_intervalo = (numero_casa, tipo_alerta)
    agora = time.monotonic()
    ultimo = _ultimo_email.get(chave_intervalo)
    if ultimo is not None and agora - ultimo < GMAIL_INTERVALO_S:
        logger.warning("E-mail não enviado: casa %s, tipo %s, dentro do intervalo mínimo de %s s",
                       numero_casa, tipo_alerta, GMAIL_INTERVALO_S)
        return
    _ultimo_email[chave_intervalo] = agora

    entregue = False
    try:
        # Só tipo (lista fechada) e número da casa: sem nome nem dado de saúde na mensagem (LGPD)
        rotulo = ROTULOS_ALERTA[tipo_alerta]
        assunto = f"Alerta Sentinela - Casa {numero_casa}: {rotulo}"
        texto = f"ALERTA DO SISTEMA SENTINELA - Casa {numero_casa}: {rotulo}."
        entregue = enviar_email(usuario, senha, destinatarios, assunto, texto)
        if not entregue:
            logger.error("E-mail: nenhum destinatário recebeu o alerta %s da casa %s", tipo_alerta, numero_casa)
    except Exception:
        logger.exception("E-mail: falha ao avisar a casa %s", numero_casa)
    finally:
        # Se ninguém recebeu, o próximo toque da casa tenta de novo em vez de ser calado pelo intervalo
        if not entregue and _ultimo_email.get(chave_intervalo) == agora:
            del _ultimo_email[chave_intervalo]
