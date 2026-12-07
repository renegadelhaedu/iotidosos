import eventlet
eventlet.monkey_patch()
import logging
import os
import time
import tocarsom
import pygame
from controllers.buzzer import apitar
import threading

from flask import Flask, render_template, jsonify, request, session as sessao_http
from flask_socketio import SocketIO, ConnectionRefusedError as ConexaoRecusada
from controllers import paineis
from controllers.pessoa_bp import pessoa_bp
from controllers.log_bp import log_bp
from controllers.auth import configurar_seguranca, operador_da_sessao
from database.dao import engine, Base, PessoaDAO, Session, LogDAO
from models.log import Log
from werkzeug.exceptions import RequestEntityTooLarge
from controllers.alerta import verificar_alerta, ROTULOS_ALERTA, TAMANHO_MAX_CORPO
from controllers.whatsapp import enviar_whatsapp
from controllers.gmail import avisar_por_email
from controllers.sms import avisar_por_sms

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
# Em DEBUG o urllib3 registraria a URL do CallMeBot, que leva a API key na query string
logging.getLogger("urllib3").setLevel(logging.WARNING)
logger = logging.getLogger(__name__)

# Intervalo mínimo entre dois WhatsApps da mesma casa para o mesmo tipo de alerta.
# Dentro dele o alerta é registrado e vai ao painel, só não gera nova mensagem.
WHATSAPP_COOLDOWN_S = 300
# (numero_casa, tipo) -> time.monotonic() do último envio; só em memória, zera quando o servidor reinicia
ultimo_whatsapp = {}

app = Flask(__name__)
# SECRET_KEY fora do código, login em todas as rotas (menos /static, /login e /alerta), CSRF e
# cabeçalhos de segurança: controllers/auth.py
configurar_seguranca(app)
# Sem cors_allowed_origins: o Socket.IO só aceita conexão de página servida por este servidor
socketio = SocketIO(app)

app.register_blueprint(pessoa_bp)
app.register_blueprint(log_bp)
pode_tocar = True

def executar_audio():
    #apitar()
    global pode_tocar

    caminho_arquivo = os.path.abspath('lulu.mp3')
    if os.name == 'nt':
        caminho_arquivo = caminho_arquivo.replace("\\", "/")
        #tocarsom.tocar_som_linux(caminho_arquivo)
    else:
        #tocarsom.tocar_som_linux(caminho_arquivo)
        os.environ['SDL_AUDIODRIVER'] = 'alsa'
    try:
        pygame.mixer.init(frequency=44100, size=-16, channels=2, buffer=4096)
        pygame.mixer.music.load(caminho_arquivo)
        pygame.mixer.music.play(loops=0)
        while pygame.mixer.music.get_busy():
            pygame.time.Clock().tick(10)
        pygame.mixer.quit()
    except pygame.error as e:
        print(f"Erro: {e}")

    pode_tocar = True


def avisar_whatsapp(numero_casa, tipo_alerta, marca):
    """Roda em segundo plano: manda o WhatsApp para cada contato de emergência da casa.

    `marca` é o valor gravado em ultimo_whatsapp quando este envio foi liberado. Se nenhum
    contato recebeu (CallMeBot fora do ar, casa sem contato, erro), a marca é retirada: o
    próximo toque da casa tenta de novo em vez de ser calado pelo intervalo mínimo.
    """
    chave_intervalo = (numero_casa, tipo_alerta)
    algum_entregue = False
    try:
        session = Session()
        try:
            contatos = PessoaDAO(session).obter_contatos_whatsapp_da_casa(numero_casa)
        finally:
            session.close()

        if not contatos:
            logger.warning("WhatsApp: casa %s sem contato com telefone de emergência e API key do CallMeBot", numero_casa)
            return

        # Só tipo (lista fechada) e número da casa: sem nome nem dado de saúde na mensagem (LGPD)
        texto = f"ALERTA DO SISTEMA SENTINELA - Casa {numero_casa}: {ROTULOS_ALERTA[tipo_alerta]}."
        # Um envio por contato, em paralelo: um CallMeBot lento não atrasa os outros contatos
        envios = [eventlet.spawn(enviar_whatsapp, telefone, apikey, texto) for telefone, apikey in contatos]
        # Lista (não gerador): espera todos os envios, mesmo depois do primeiro que der certo
        resultados = [envio.wait() for envio in envios]
        algum_entregue = any(resultados)
        if not algum_entregue:
            logger.error("WhatsApp: nenhum contato da casa %s recebeu o alerta %s", numero_casa, tipo_alerta)
    except Exception:
        logger.exception("WhatsApp: falha ao avisar a casa %s", numero_casa)
    finally:
        if not algum_entregue and ultimo_whatsapp.get(chave_intervalo) == marca:
            del ultimo_whatsapp[chave_intervalo]


@socketio.on('connect')
def conectar_painel(auth=None):
    # before_request não vale para o Socket.IO: sem esta checagem, qualquer um na rede
    # receberia os eventos novo_alerta (casa, tipo e horário)
    operador = operador_da_sessao()
    if operador is None:
        raise ConexaoRecusada('nao_autenticado')
    # Guarda com que sessão o painel entrou: cada alerta confere de novo (controllers/paineis.py)
    paineis.registrar(request.sid, operador.id, sessao_http.get('sessao_versao'))


@socketio.on('disconnect')
def desconectar_painel(*_motivo):
    paineis.esquecer(request.sid)


@app.route('/')
def monitoramento():
    session = Session()
    try:
        dao = PessoaDAO(session)
        pessoas = dao.obter_todas_pessoas()
        return render_template('condominio.html', pessoas=pessoas)
    finally:
        session.close()


@app.route('/alerta', methods=['POST'])
def receber_alerta():
    """Recebe o alerta assinado de um dispositivo (contrato em controllers/alerta.py)."""
    global pode_tocar

    # Content-Length acima do contrato: recusa sem ler o corpo
    if request.content_length is not None and request.content_length > TAMANHO_MAX_CORPO:
        return jsonify({"erro": "corpo muito grande"}), 413
    # Sem Content-Length (envio chunked), este limite faz o Werkzeug parar de ler logo após 512 bytes
    request.max_content_length = TAMANHO_MAX_CORPO
    try:
        corpo = request.get_data(cache=True)
    except RequestEntityTooLarge:
        return jsonify({"erro": "corpo muito grande"}), 413

    session = Session()
    try:
        status, dados = verificar_alerta(corpo, request.headers.get('X-Sentinela-Assinatura', ''), session)
        if status != 200:
            return jsonify(dados), status

        numero_casa = dados['numero_casa']
        tipo_alerta = dados['tipo']
        descricao = f"Alerta recebido da casa {numero_casa}: {tipo_alerta}"

        novo_log = Log(
            id_log=None,
            tipo_ocorrencia=tipo_alerta,
            numero_casa=numero_casa,
            descricao=descricao
        )
        dao = LogDAO(session)
        log_salvo = dao.salvar_log(novo_log)

        # Só para painéis cuja sessão ainda vale; os de sessão encerrada são desconectados
        paineis.emitir('novo_alerta', {
            'casa': numero_casa,
            'alerta': tipo_alerta,
            'log_id': log_salvo.id_log,
            'data_hora': log_salvo.horario.isoformat()
        })

        if pode_tocar:
            pode_tocar = False
            eventlet.spawn_n(executar_audio)
            #threading.Thread(target=executar_audio).start()

        print('tocou')

        # WhatsApp por último e em segundo plano: falha ou demora do CallMeBot não pode
        # impedir o alerta de chegar ao painel nem atrasar a resposta ao dispositivo
        chave_intervalo = (numero_casa, tipo_alerta)
        agora = time.monotonic()
        ultimo_envio = ultimo_whatsapp.get(chave_intervalo)
        if ultimo_envio is not None and agora - ultimo_envio < WHATSAPP_COOLDOWN_S:
            logger.warning("WhatsApp não enviado: casa %s, tipo %s, dentro do intervalo mínimo de %s s",
                           numero_casa, tipo_alerta, WHATSAPP_COOLDOWN_S)
        else:
            ultimo_whatsapp[chave_intervalo] = agora
            eventlet.spawn_n(avisar_whatsapp, numero_casa, tipo_alerta, agora)

        # E-mail (Gmail) e SMS (Brevo): canais alternativos ao WhatsApp. Cada um fica desligado sem as
        # suas variáveis de ambiente (veja .env.example) e tem o próprio intervalo mínimo
        eventlet.spawn_n(avisar_por_email, numero_casa, tipo_alerta)
        eventlet.spawn_n(avisar_por_sms, numero_casa, tipo_alerta)

        return jsonify({"ok": True}), 200

    except Exception:
        # O detalhe fica só no log do servidor; o dispositivo recebe mensagem genérica
        logger.exception("Erro inesperado no /alerta")
        return jsonify({"erro": "erro interno"}), 500
    finally:
        session.close()


def opcoes_de_execucao():
    """host/port/debug do `python server.py`.

    O debug só liga com SENTINELA_DEBUG=1, e aí o servidor escuta só em 127.0.0.1: o console do
    depurador executa Python e não pode ficar exposto na rede. Os ESP32 só alcançam o servidor
    com o debug desligado.
    """
    debug = os.environ.get('SENTINELA_DEBUG') == '1'
    return {'host': '127.0.0.1' if debug else '0.0.0.0', 'port': 5000, 'debug': debug}


if __name__ == '__main__':
    #NAO APAGUE
    #gunicorn --worker-class eventlet -w 1 --bind 0.0.0.0:5000 server:app
    opcoes = opcoes_de_execucao()
    if opcoes['debug']:
        logger.warning("Modo debug ligado: escutando só em 127.0.0.1 (os dispositivos não alcançam)")
    socketio.run(app, allow_unsafe_werkzeug=True, **opcoes)