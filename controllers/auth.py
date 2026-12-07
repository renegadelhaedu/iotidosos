"""Login de operador, sessão, CSRF e cabeçalhos de segurança do painel Sentinela.

Regras aplicadas a todas as rotas por configurar_seguranca(app):
- Toda rota exige operador logado, menos ENDPOINTS_PUBLICOS: os arquivos estáticos, a tela de
  login e o POST /alerta dos dispositivos, que já se autentica por HMAC (controllers/alerta.py).
- Rota inexistente continua respondendo 404 (e método errado, 405) em vez de mandar ao login.
- Todo POST, menos o /alerta, exige o csrf_token da sessão, no campo do formulário
  ou no header X-CSRF-Token.
- A sessão guarda o id do operador e a versão de sessão dele. Sair ou trocar a senha grava uma
  versão nova no banco e derruba na hora todas as sessões abertas, inclusive um cookie copiado.
- O Socket.IO não passa por before_request: server.py confere operador_da_sessao() no connect,
  e controllers/paineis.py confere de novo a sessão de cada painel antes de cada alerta e no logout.

Operadores são criados com criar_operador.py.
"""
import hmac
import logging
import os
import re
import secrets
import time
from datetime import timedelta
from types import SimpleNamespace

from flask import Blueprint, abort, g, jsonify, redirect, render_template, request, session, url_for
from werkzeug.security import check_password_hash, generate_password_hash

from controllers import paineis
from database.dao import DATABASE_FILE, OperadorDAO, Session

logger = logging.getLogger(__name__)

auth_bp = Blueprint('auth', __name__)

# Sem atividade por este tempo, o login expira. Um painel já aberto continua recebendo alertas
# (o socket não expira por tempo, só por Sair ou troca de senha); se a conexão cair depois
# disso, condominio.js manda o operador de volta ao login.
SESSAO_DURACAO = timedelta(hours=12)

ENDPOINTS_PUBLICOS = {'static', 'auth.login', 'receber_alerta'}
ENDPOINTS_SEM_CSRF = {'receber_alerta'}
METODOS_SEGUROS = {'GET', 'HEAD', 'OPTIONS'}

USUARIO_FORMATO = re.compile(r'[a-z0-9._-]{3,32}')
SENHA_MIN = 12
# Limite de tamanho antes de calcular o hash: senha enorme custaria CPU a cada tentativa
SENHA_MAX = 256

# Tentativas de login erradas por IP antes de bloquear esse IP pela janela inteira
LOGIN_MAX_FALHAS = 10
LOGIN_JANELA_S = 15 * 60
# ip -> lista de time.monotonic() das falhas recentes; só em memória (gunicorn roda 1 worker)
_falhas_login = {}

# Sem SENTINELA_SECRET_KEY, a chave é gerada uma vez e guardada neste arquivo, ao lado do banco
ARQUIVO_CHAVE = '.sentinela-secret-key'
CHAVE_MIN = 32

CSP = ("default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
       "font-src 'self'; connect-src 'self'; object-src 'none'; base-uri 'none'; "
       "form-action 'self'; frame-ancestors 'none'")

# Com usuário inexistente o hash é conferido mesmo assim, contra este, para o tempo de resposta
# não revelar quais usuários existem
_HASH_FICTICIO = generate_password_hash(secrets.token_urlsafe(16))


def carregar_secret_key():
    """Devolve a SECRET_KEY: de SENTINELA_SECRET_KEY ou do arquivo ARQUIVO_CHAVE ao lado do banco.

    Sem a variável, gera 32 bytes aleatórios na primeira vez e grava o arquivo com permissão 0600.
    Assim a chave nunca fica no código e continua a mesma depois de reiniciar o servidor
    (os logins abertos não caem a cada restart).
    """
    chave = os.environ.get('SENTINELA_SECRET_KEY', '').strip()
    if chave:
        if len(chave) < CHAVE_MIN:
            raise RuntimeError(
                f"SENTINELA_SECRET_KEY precisa ter pelo menos {CHAVE_MIN} caracteres. Gere uma com: "
                "python -c \"import secrets; print(secrets.token_hex(32))\"")
        return chave

    caminho = os.path.join(os.path.dirname(os.path.abspath(DATABASE_FILE)), ARQUIVO_CHAVE)
    try:
        # O_EXCL: se dois processos subirem juntos, só um cria; o outro lê o arquivo
        descritor = os.open(caminho, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        if os.name == 'posix' and os.stat(caminho).st_mode & 0o077:
            os.chmod(caminho, 0o600)
        with open(caminho, encoding='ascii') as arquivo:
            chave = arquivo.read().strip()
        if len(chave) < CHAVE_MIN:
            raise RuntimeError(f"{caminho} não tem uma chave válida: apague o arquivo para gerar outra")
        return chave

    chave = secrets.token_hex(32)
    with os.fdopen(descritor, 'w', encoding='ascii') as arquivo:
        arquivo.write(chave + '\n')
    logger.warning("SECRET_KEY nova gerada em %s (permissão 0600). Mantenha o arquivo junto do banco "
                   "e fora do git.", caminho)
    return chave


def configurar_seguranca(app):
    """Liga login, CSRF, cookies e cabeçalhos de segurança no app."""
    app.config['SECRET_KEY'] = carregar_secret_key()
    app.config.update(
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE='Lax',
        # Na rede do condomínio o painel roda em HTTP; com HTTPS (proxy reverso), use SENTINELA_COOKIE_SEGURO=1
        SESSION_COOKIE_SECURE=os.environ.get('SENTINELA_COOKIE_SEGURO') == '1',
        PERMANENT_SESSION_LIFETIME=SESSAO_DURACAO,
        # Os formulários do painel são pequenos; o /alerta tem o próprio limite de 512 bytes
        MAX_CONTENT_LENGTH=64 * 1024,
    )
    app.register_blueprint(auth_bp)
    app.before_request(proteger_requisicao)
    app.after_request(cabecalhos_de_seguranca)
    app.register_error_handler(400, _pagina_400)
    app.jinja_env.globals['csrf_token'] = gerar_csrf_token


def validar_senha(senha, usuario):
    """Devolve a mensagem de erro, ou None se a senha serve. Qualquer caractere é aceito."""
    if len(senha) < SENHA_MIN:
        return f"A senha precisa ter pelo menos {SENHA_MIN} caracteres (uma frase curta serve)."
    if len(senha) > SENHA_MAX:
        return f"A senha pode ter no máximo {SENHA_MAX} caracteres."
    if senha.strip().lower() == usuario.lower():
        return "A senha não pode ser igual ao usuário."
    return None


def gerar_csrf_token():
    """Token CSRF da sessão; os templates usam {{ csrf_token() }} em todo formulário POST."""
    token = session.get('_csrf')
    if not token:
        token = secrets.token_urlsafe(32)
        session['_csrf'] = token
    return token


def _csrf_valido():
    esperado = session.get('_csrf')
    recebido = request.form.get('csrf_token') or request.headers.get('X-CSRF-Token', '')
    if not esperado or not recebido:
        return False
    # Comparação em bytes: compare_digest com str estoura TypeError se houver caractere não ASCII
    return hmac.compare_digest(esperado.encode('ascii'), recebido.encode('utf-8', 'replace'))


def operador_da_sessao():
    """Operador logado nesta sessão (SimpleNamespace com id e usuario), ou None.

    Confere no banco se o operador ainda existe e se a versão de sessão ainda vale.
    """
    id_operador = session.get('operador_id')
    versao = session.get('sessao_versao')
    if not isinstance(id_operador, int) or not isinstance(versao, str):
        return None
    db = Session()
    try:
        operador = OperadorDAO(db).obter_por_id(id_operador)
        if operador is None:
            return None
        if not hmac.compare_digest(operador.sessao_versao.encode('ascii'), versao.encode('utf-8', 'replace')):
            return None
        return SimpleNamespace(id=operador.id, usuario=operador.usuario)
    finally:
        db.close()


def _quer_json():
    return request.path.startswith('/pessoa/api/') or request.headers.get('X-Requested-With') == 'fetch'


def _pagina_400(erro):
    # CSRF recusado ou formulário malformado. O caso comum: a página ficou aberta até a sessão expirar.
    if _quer_json():
        return jsonify({"erro": "requisicao invalida"}), 400
    return render_template('pessoa/erro.html', mensagem="O formulário expirou ou chegou incompleto. "
                           "Volte, recarregue a página e tente de novo."), 400


def _resposta_sem_login():
    # fetch do painel e API JSON recebem 401; navegação vai para a tela de login
    if _quer_json():
        return jsonify({"erro": "nao autenticado"}), 401
    destino = request.full_path.rstrip('?') if request.method == 'GET' else None
    return redirect(url_for('auth.login', next=destino))


def proteger_requisicao():
    """before_request: login em tudo menos ENDPOINTS_PUBLICOS, e CSRF em todo POST."""
    if request.endpoint is None:
        # Rota inexistente ou método não permitido: o Flask responde 404/405 normalmente
        return None
    if request.endpoint not in ENDPOINTS_PUBLICOS:
        operador = operador_da_sessao()
        if operador is None:
            return _resposta_sem_login()
        g.operador = operador
    if request.method not in METODOS_SEGUROS and request.endpoint not in ENDPOINTS_SEM_CSRF:
        if not _csrf_valido():
            logger.warning("CSRF recusado: %s %s de %s", request.method, request.path, request.remote_addr)
            abort(400)
    return None


def cabecalhos_de_seguranca(resposta):
    """after_request: CSP estrita, sem iframe, sem sniffing de tipo e sem cache de dado pessoal."""
    resposta.headers.setdefault('Content-Security-Policy', CSP)
    resposta.headers.setdefault('X-Content-Type-Options', 'nosniff')
    resposta.headers.setdefault('X-Frame-Options', 'DENY')
    resposta.headers.setdefault('Referrer-Policy', 'same-origin')
    if request.endpoint != 'static':
        # Páginas com dado de saúde não ficam no cache do navegador (nem no "voltar" depois de sair)
        resposta.headers['Cache-Control'] = 'no-store'
    return resposta


def destino_seguro(destino):
    """Caminho interno para onde voltar depois do login; qualquer outra coisa vira '/'.

    Recusa URL de outro site ("//site", "https://site", "/\\site") e caracteres de controle,
    que o navegador apagaria transformando "/\\t/site" em "//site".
    """
    if (not destino or not destino.startswith('/') or destino.startswith('//') or '\\' in destino
            or any(ord(c) < 32 or ord(c) == 127 for c in destino)):
        return '/'
    return destino


def _ip_bloqueado(ip):
    agora = time.monotonic()
    recentes = [t for t in _falhas_login.get(ip, []) if agora - t < LOGIN_JANELA_S]
    if recentes:
        _falhas_login[ip] = recentes
    else:
        _falhas_login.pop(ip, None)
    return len(recentes) >= LOGIN_MAX_FALHAS


def _registrar_falha(ip):
    _falhas_login.setdefault(ip, []).append(time.monotonic())


def autenticar(usuario, senha):
    """Confere usuário e senha; devolve o OperadorDB (com sessao_versao) ou None."""
    if not USUARIO_FORMATO.fullmatch(usuario) or not senha or len(senha) > SENHA_MAX:
        return None
    db = Session()
    try:
        dao = OperadorDAO(db)
        operador = dao.obter_por_usuario(usuario)
        if operador is None:
            check_password_hash(_HASH_FICTICIO, senha)
            if dao.contar() == 0:
                logger.warning("Nenhum operador cadastrado: crie um com  python criar_operador.py --usuario <nome>")
            return None
        if not check_password_hash(operador.senha_hash, senha):
            return None
        return SimpleNamespace(id=operador.id, usuario=operador.usuario, sessao_versao=operador.sessao_versao)
    finally:
        db.close()


@auth_bp.route('/login', methods=['GET', 'POST'])
def login():
    destino = destino_seguro(request.values.get('next'))
    if request.method == 'GET':
        if operador_da_sessao() is not None:
            return redirect(destino)
        return render_template('login.html', proximo=destino)

    ip = request.remote_addr or '?'
    usuario = request.form.get('usuario', '').strip().lower()
    if _ip_bloqueado(ip):
        logger.warning("Login bloqueado por excesso de tentativas: IP %s", ip)
        return render_template('login.html', proximo=destino, usuario=usuario,
                               erro="Muitas tentativas erradas. Espere 15 minutos e tente de novo."), 429

    operador = autenticar(usuario, request.form.get('senha', ''))
    if operador is None:
        _registrar_falha(ip)
        # %r escapa quebras de linha: o usuário digitado não consegue forjar linhas no log
        logger.warning("Login recusado: usuário %r, IP %s", usuario[:64], ip)
        return render_template('login.html', proximo=destino, usuario=usuario,
                               erro="Usuário ou senha inválidos."), 200

    _falhas_login.pop(ip, None)
    # Sessão nova: nada da sessão anônima (nem o token CSRF dela) passa para a logada
    session.clear()
    session.permanent = True
    session['operador_id'] = operador.id
    session['sessao_versao'] = operador.sessao_versao
    logger.info("Login: operador %r, IP %s", operador.usuario, ip)
    return redirect(destino)


@auth_bp.route('/logout', methods=['POST'])
def logout():
    # Só chega aqui logado e com CSRF válido (proteger_requisicao)
    db = Session()
    try:
        OperadorDAO(db).renovar_sessao(g.operador.id)
    finally:
        db.close()
    # O painel aberto em outra aba cai agora e vai para o login, em vez de parecer conectado
    paineis.desconectar_sessoes_encerradas()
    logger.info("Logout: operador %r", g.operador.usuario)
    session.clear()
    return redirect(url_for('auth.login'))
