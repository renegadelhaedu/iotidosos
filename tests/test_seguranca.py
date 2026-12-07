"""Testes de regressão das correções do security_best_practices_report.md.

Rodam com a biblioteca padrão (sem pytest), na imagem Docker do projeto, que tem eventlet e pygame:
  docker build -t sentinela-teste .
  docker run --rm --network none --read-only --tmpfs /tmp sentinela-teste python -m unittest discover -s tests -v

Cada execução usa um banco novo numa pasta temporária; nada toca o condominio.db de verdade.
"""
import hashlib
import hmac
import json
import os
import re
import sqlite3
import stat
import subprocess
import sys
import tempfile
import unittest

RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, RAIZ)

_PASTA = tempfile.mkdtemp(prefix='sentinela-teste-')
os.environ['SENTINELA_DB'] = os.path.join(_PASTA, 'teste.db')
os.environ['SENTINELA_SECRET_KEY'] = 'k' * 64
os.environ.pop('SENTINELA_DEBUG', None)

import eventlet  # noqa: E402
import server  # noqa: E402  (faz o eventlet.monkey_patch)
from controllers import auth  # noqa: E402
from database.dao import Base, OperadorDAO, Session, engine  # noqa: E402
from database.models_db import DispositivoDB, PessoaDB  # noqa: E402
from werkzeug.security import generate_password_hash  # noqa: E402

SENHA = 'uma senha de teste bem longa'
CHAVE_DISPOSITIVO = 'ab' * 32
CSRF = 'token-csrf-de-teste'
CASA = '7'

_envios_whatsapp = []
_resultado_whatsapp = {'valor': True}
_contador = {'valor': 0}


def _whatsapp_falso(telefone, apikey, texto):
    _envios_whatsapp.append((telefone, apikey, texto))
    return _resultado_whatsapp['valor']


def setUpModule():
    Base.metadata.create_all(engine)
    db = Session()
    try:
        OperadorDAO(db).salvar('porteiro', generate_password_hash(SENHA))
        db.add(DispositivoDB(id='esp-teste', numero_casa=CASA, chave=CHAVE_DISPOSITIVO,
                             ultimo_contador=0, ativo=True))
        db.add(PessoaDB(nome='Maria Teste', data_nascimento='1940-01-02', telefone='',
                        telefone_emergencia='+5583999999999', callmebot_apikey='123456',
                        historico_medico='hipertensão', numero_casa=CASA))
        db.commit()
    finally:
        db.close()
    # Sem rede no teste: o WhatsApp vira um registro em memória, e o som do servidor fica mudo
    server.enviar_whatsapp = _whatsapp_falso
    server.executar_audio = lambda: None


def cliente_anonimo():
    cliente = server.app.test_client()
    with cliente.session_transaction() as sessao:
        sessao['_csrf'] = CSRF
    return cliente


def fazer_login(cliente, usuario='porteiro', senha=SENHA, **extra):
    return cliente.post('/login', data={'usuario': usuario, 'senha': senha, 'csrf_token': CSRF, **extra})


def cliente_logado():
    cliente = cliente_anonimo()
    resposta = fazer_login(cliente)
    assert resposta.status_code == 302, resposta.status_code
    # O login começa uma sessão nova (sem o token CSRF anônimo): grava o token de novo
    with cliente.session_transaction() as sessao:
        sessao['_csrf'] = CSRF
    return cliente


def enviar_alerta(tipo='botao'):
    _contador['valor'] += 1
    corpo = json.dumps({'dispositivo': 'esp-teste', 'tipo': tipo, 'contador': _contador['valor']}).encode()
    assinatura = hmac.new(CHAVE_DISPOSITIVO.encode('ascii'), corpo, hashlib.sha256).hexdigest()
    # Cliente sem sessão nenhuma, como o ESP32
    return server.app.test_client().post('/alerta', data=corpo, headers={
        'X-Sentinela-Assinatura': assinatura, 'Content-Type': 'application/json'})


def pessoa_da_casa(casa):
    db = Session()
    try:
        return db.query(PessoaDB).filter_by(numero_casa=casa).first()
    finally:
        db.close()


def dados_pessoa(**mudancas):
    dados = {'nome': 'José Teste', 'numero_casa': '12', 'data_nascimento': '1938-05-06',
             'telefone': '', 'telefone_emergencia': '+55 (83) 98888-7777', 'callmebot_apikey': '654321',
             'historico_medico': '', 'csrf_token': CSRF}
    dados.update(mudancas)
    return dados


class TestLoginObrigatorio(unittest.TestCase):
    """S-01: nenhuma rota de dados sem login."""

    def test_paginas_mandam_para_o_login(self):
        cliente = server.app.test_client()
        for caminho in ('/', '/logs', '/pessoa/', '/pessoa/homepessoa', '/pessoa/1', '/pessoa/modal/1',
                        '/pessoa/cadastrar', '/pessoa/editar/1', '/pessoa/por-casa/7'):
            with self.subTest(caminho=caminho):
                resposta = cliente.get(caminho)
                self.assertEqual(resposta.status_code, 302)
                self.assertTrue(resposta.headers['Location'].startswith('/login'))

    def test_api_e_fetch_respondem_401(self):
        cliente = server.app.test_client()
        for caminho in ('/pessoa/api/pessoas', '/pessoa/api/pessoas/1'):
            with self.subTest(caminho=caminho):
                resposta = cliente.get(caminho)
                self.assertEqual(resposta.status_code, 401)
                self.assertNotIn(b'hipertens', resposta.data)
        resposta = cliente.get('/pessoa/modal/1', headers={'X-Requested-With': 'fetch'})
        self.assertEqual(resposta.status_code, 401)

    def test_post_sem_login_nao_apaga_nem_edita(self):
        pessoa = pessoa_da_casa(CASA)
        cliente = cliente_anonimo()
        resposta = cliente.post(f'/pessoa/excluir/{pessoa.id_pessoa}', data={'csrf_token': CSRF})
        self.assertEqual(resposta.status_code, 302)
        resposta = cliente.post(f'/pessoa/editar/{pessoa.id_pessoa}',
                                data=dados_pessoa(numero_casa=CASA, telefone_emergencia='+5511900000000'))
        self.assertEqual(resposta.status_code, 302)
        depois = pessoa_da_casa(CASA)
        self.assertIsNotNone(depois)
        self.assertEqual(depois.telefone_emergencia, '+5583999999999')

    def test_rota_inexistente_continua_404_e_metodo_errado_405(self):
        cliente = server.app.test_client()
        self.assertEqual(cliente.get('/nao-existe').status_code, 404)
        self.assertEqual(cliente.post('/nao-existe').status_code, 404)
        self.assertEqual(cliente.get('/alerta').status_code, 405)

    def test_estaticos_e_login_sao_publicos(self):
        cliente = server.app.test_client()
        self.assertEqual(cliente.get('/static/js/socket.io.js').status_code, 200)
        self.assertEqual(cliente.get('/login').status_code, 200)

    def test_alerta_do_dispositivo_nao_exige_login_nem_csrf(self):
        self.assertEqual(enviar_alerta().status_code, 200)

    def test_alerta_sem_assinatura_continua_401(self):
        resposta = server.app.test_client().post('/alerta', data=b'{"dispositivo":"esp-teste","tipo":"botao","contador":999999}')
        self.assertEqual(resposta.status_code, 401)


class TestLogin(unittest.TestCase):
    def setUp(self):
        auth._falhas_login.clear()

    def test_senha_errada_e_usuario_inexistente_dao_a_mesma_resposta(self):
        for usuario, senha in (('porteiro', 'senha errada mas longa'), ('ninguem', SENHA)):
            with self.subTest(usuario=usuario):
                cliente = cliente_anonimo()
                resposta = fazer_login(cliente, usuario, senha)
                self.assertEqual(resposta.status_code, 200)
                self.assertIn('Usuário ou senha inválidos'.encode(), resposta.data)
                with cliente.session_transaction() as sessao:
                    self.assertNotIn('operador_id', sessao)

    def test_login_certo_abre_o_painel(self):
        self.assertEqual(cliente_logado().get('/').status_code, 200)

    def test_login_com_maiusculas_e_espacos_no_usuario(self):
        resposta = fazer_login(cliente_anonimo(), usuario='  Porteiro ')
        self.assertEqual(resposta.status_code, 302)

    def test_next_so_aceita_caminho_interno(self):
        for proximo, esperado in (('/logs', '/logs'), ('//evil.example', '/'), ('https://evil.example', '/'),
                                  ('/\\evil.example', '/'), ('/\t/evil.example', '/'), ('', '/')):
            with self.subTest(proximo=proximo):
                resposta = fazer_login(cliente_anonimo(), next=proximo)
                self.assertEqual(resposta.status_code, 302)
                self.assertEqual(resposta.headers['Location'], esperado)

    def test_redireciona_para_a_pagina_pedida(self):
        cliente = server.app.test_client()
        resposta = cliente.get('/logs?casa_id=7')
        self.assertIn('next=', resposta.headers['Location'])

    def test_bloqueio_depois_de_muitas_tentativas_so_daquele_ip(self):
        atacante = {'REMOTE_ADDR': '10.9.9.9'}
        for _ in range(auth.LOGIN_MAX_FALHAS):
            cliente = cliente_anonimo()
            cliente.post('/login', data={'usuario': 'porteiro', 'senha': 'errada errada errada', 'csrf_token': CSRF},
                         environ_base=atacante)
        cliente = cliente_anonimo()
        resposta = cliente.post('/login', data={'usuario': 'porteiro', 'senha': SENHA, 'csrf_token': CSRF},
                                environ_base=atacante)
        self.assertEqual(resposta.status_code, 429)
        # Outro IP (o do operador) continua entrando
        self.assertEqual(fazer_login(cliente_anonimo()).status_code, 302)

    def test_login_descarta_a_sessao_anonima(self):
        cliente = cliente_anonimo()
        with cliente.session_transaction() as sessao:
            sessao['plantado'] = 'valor de quem montou a sessao'
        fazer_login(cliente)
        with cliente.session_transaction() as sessao:
            self.assertNotIn('plantado', sessao)
            self.assertTrue(sessao.permanent)

    def test_logout_derruba_ate_cookie_copiado(self):
        cliente = cliente_logado()
        cookie = cliente.get_cookie('session').value
        resposta = cliente.post('/logout', data={'csrf_token': CSRF})
        self.assertEqual(resposta.status_code, 302)
        ladrao = server.app.test_client()
        ladrao.set_cookie('session', cookie)
        self.assertEqual(ladrao.get('/').status_code, 302)

    def test_logout_exige_csrf(self):
        cliente = cliente_logado()
        self.assertEqual(cliente.post('/logout').status_code, 400)
        self.assertEqual(cliente.get('/').status_code, 200)

    def test_troca_de_senha_derruba_sessoes(self):
        cliente = cliente_logado()
        db = Session()
        try:
            OperadorDAO(db).salvar('porteiro', generate_password_hash(SENHA))
        finally:
            db.close()
        self.assertEqual(cliente.get('/').status_code, 302)

    def test_validar_senha(self):
        self.assertIsNotNone(auth.validar_senha('curta', 'porteiro'))
        self.assertIsNotNone(auth.validar_senha('porteiro', 'porteiro'))
        self.assertIsNotNone(auth.validar_senha('x' * 300, 'porteiro'))
        self.assertIsNone(auth.validar_senha('uma frase qualquer', 'porteiro'))


class TestCSRF(unittest.TestCase):
    def test_post_sem_token_ou_com_token_errado_e_recusado(self):
        cliente = cliente_logado()
        sem_token = dados_pessoa()
        sem_token.pop('csrf_token')
        self.assertEqual(cliente.post('/pessoa/cadastrar', data=sem_token).status_code, 400)
        self.assertEqual(cliente.post('/pessoa/cadastrar', data=dados_pessoa(csrf_token='outro')).status_code, 400)
        self.assertIsNone(pessoa_da_casa('12'))

    def test_token_no_header_e_aceito(self):
        cliente = cliente_logado()
        resposta = cliente.post('/logout', headers={'X-CSRF-Token': CSRF})
        self.assertEqual(resposta.status_code, 302)

    def test_login_sem_token_e_recusado(self):
        cliente = server.app.test_client()
        resposta = cliente.post('/login', data={'usuario': 'porteiro', 'senha': SENHA})
        self.assertEqual(resposta.status_code, 400)


class TestSocketIO(unittest.TestCase):
    """S-01 e S-11: o painel em tempo real só para operador logado."""

    def test_conexao_sem_login_e_recusada(self):
        cliente = server.app.test_client()
        socket = server.socketio.test_client(server.app, flask_test_client=cliente)
        self.assertFalse(socket.is_connected())

    def test_conexao_logada_recebe_o_alerta(self):
        socket = server.socketio.test_client(server.app, flask_test_client=cliente_logado())
        self.assertTrue(socket.is_connected())
        self.assertEqual(enviar_alerta('gas').status_code, 200)
        eventos = [e for e in socket.get_received() if e['name'] == 'novo_alerta']
        self.assertTrue(eventos)
        self.assertEqual(eventos[-1]['args'][0]['casa'], CASA)
        socket.disconnect()

    def test_cookie_de_sessao_encerrada_nao_conecta(self):
        cliente = cliente_logado()
        cookie = cliente.get_cookie('session').value
        cliente.post('/logout', data={'csrf_token': CSRF})
        ladrao = server.app.test_client()
        ladrao.set_cookie('session', cookie)
        socket = server.socketio.test_client(server.app, flask_test_client=ladrao)
        self.assertFalse(socket.is_connected())

    def test_sair_derruba_o_painel_aberto_em_outra_aba(self):
        # ASVS 7.4.1: depois do Sair, a sessão não serve para mais nada, nem no socket já aberto
        cliente = cliente_logado()
        socket = server.socketio.test_client(server.app, flask_test_client=cliente)
        self.assertTrue(socket.is_connected())
        self.assertEqual(cliente.post('/logout', data={'csrf_token': CSRF}).status_code, 302)
        self.assertFalse(socket.is_connected())

    def test_senha_trocada_por_outro_processo_derruba_o_painel_no_alerta_seguinte(self):
        socket = server.socketio.test_client(server.app, flask_test_client=cliente_logado())
        self.assertTrue(socket.is_connected())
        # criar_operador.py roda em outro processo: só a versão de sessão no banco muda
        db = Session()
        try:
            dao = OperadorDAO(db)
            dao.renovar_sessao(dao.obter_por_usuario('porteiro').id)
        finally:
            db.close()
        self.assertEqual(enviar_alerta('gas').status_code, 200)
        self.assertFalse(socket.is_connected())

    def test_sem_cors_coringa(self):
        self.assertNotIn('cors_allowed_origins', server.socketio.server_options)


class TestValidacaoPessoa(unittest.TestCase):
    """S-04 (XSS pelo número da casa) e S-19 (telefone e API key)."""

    def test_casa_com_javascript_e_recusada(self):
        cliente = cliente_logado()
        resposta = cliente.post('/pessoa/cadastrar', data=dados_pessoa(numero_casa="1);alert(1);//"))
        self.assertEqual(resposta.status_code, 400)
        self.assertIsNone(pessoa_da_casa("1);alert(1);//"))

    def test_cadastro_valido_normaliza_telefone_e_painel_sem_handler_inline(self):
        cliente = cliente_logado()
        resposta = cliente.post('/pessoa/cadastrar', data=dados_pessoa(numero_casa='31'))
        self.assertEqual(resposta.status_code, 200)
        pessoa = pessoa_da_casa('31')
        self.assertEqual(pessoa.telefone_emergencia, '+5583988887777')
        self.assertEqual(pessoa.callmebot_apikey, '654321')
        painel = cliente.get('/').data.decode()
        self.assertIn('data-casa="31"', painel)
        self.assertNotRegex(painel, r'\son[a-z]+=')

    def test_formatos_recusados(self):
        cliente = cliente_logado()
        casos = {
            'sem código do país': dados_pessoa(numero_casa='41', telefone_emergencia='83999999999'),
            'apikey com frase': dados_pessoa(numero_casa='42', callmebot_apikey='Your APIKEY is 123123'),
            'apikey sem telefone': dados_pessoa(numero_casa='43', telefone_emergencia=''),
            'casa com texto': dados_pessoa(numero_casa='Casa 1'),
            'data inválida': dados_pessoa(numero_casa='44', data_nascimento='31/02/1940'),
            'sem nome': dados_pessoa(numero_casa='45', nome='  '),
        }
        for nome, dados in casos.items():
            with self.subTest(nome):
                resposta = cliente.post('/pessoa/cadastrar', data=dados)
                self.assertEqual(resposta.status_code, 400)
                self.assertIn(b'role="alert"', resposta.data)
        self.assertIsNone(pessoa_da_casa('41'))

    def test_cadastro_invalido_reexibe_o_que_foi_digitado_menos_a_apikey(self):
        cliente = cliente_logado()
        resposta = cliente.post('/pessoa/cadastrar', data=dados_pessoa(numero_casa='x', nome='Nome Digitado',
                                                                       callmebot_apikey='998877'))
        self.assertIn(b'Nome Digitado', resposta.data)
        self.assertNotIn(b'998877', resposta.data)

    def _criar(self, casa):
        cliente = cliente_logado()
        self.assertEqual(cliente.post('/pessoa/cadastrar', data=dados_pessoa(numero_casa=casa)).status_code, 200)
        return cliente, pessoa_da_casa(casa)

    def test_edicao_em_branco_mantem_e_caixa_remove_a_apikey(self):
        cliente, pessoa = self._criar('51')
        edicao = dados_pessoa(numero_casa='51', callmebot_apikey='')
        self.assertEqual(cliente.post(f'/pessoa/editar/{pessoa.id_pessoa}', data=edicao).status_code, 302)
        self.assertEqual(pessoa_da_casa('51').callmebot_apikey, '654321')
        edicao['remover_apikey'] = '1'
        self.assertEqual(cliente.post(f'/pessoa/editar/{pessoa.id_pessoa}', data=edicao).status_code, 302)
        self.assertIsNone(pessoa_da_casa('51').callmebot_apikey)

    def test_edicao_nao_grava_id_e_erro_nao_mostra_a_apikey(self):
        cliente, pessoa = self._criar('52')
        resposta = cliente.post(f'/pessoa/editar/{pessoa.id_pessoa}',
                                data=dados_pessoa(numero_casa='52', id_pessoa='999'))
        self.assertEqual(resposta.status_code, 302)
        self.assertEqual(pessoa_da_casa('52').id_pessoa, pessoa.id_pessoa)
        resposta = cliente.post(f'/pessoa/editar/{pessoa.id_pessoa}',
                                data=dados_pessoa(numero_casa='5 2', callmebot_apikey=''))
        self.assertEqual(resposta.status_code, 400)
        self.assertNotIn(b'654321', resposta.data)
        # A tela só diz se há uma key salva, e oferece removê-la
        self.assertIn('Há uma chave salva'.encode(), resposta.data)
        self.assertNotIn('Nenhuma chave salva'.encode(), resposta.data)
        self.assertIn(b'name="remover_apikey"', resposta.data)

    def test_formularios_levam_o_token_csrf(self):
        cliente = cliente_logado()
        pessoa = pessoa_da_casa(CASA)
        for caminho in ('/pessoa/cadastrar', f'/pessoa/editar/{pessoa.id_pessoa}', '/pessoa/', '/'):
            with self.subTest(caminho=caminho):
                pagina = cliente.get(caminho).data.decode()
                formularios_post = len(re.findall(r'<form[^>]*method="post"', pagina, flags=re.IGNORECASE))
                self.assertGreater(formularios_post, 0)
                self.assertEqual(pagina.count('name="csrf_token"'), formularios_post)


class TestCabecalhosELimites(unittest.TestCase):
    def test_csp_estrita_e_cabecalhos(self):
        resposta = server.app.test_client().get('/login')
        csp = resposta.headers['Content-Security-Policy']
        self.assertIn("script-src 'self'", csp)
        self.assertNotIn('unsafe-inline', csp)
        self.assertIn("frame-ancestors 'none'", csp)
        self.assertEqual(resposta.headers['X-Frame-Options'], 'DENY')
        self.assertEqual(resposta.headers['X-Content-Type-Options'], 'nosniff')
        self.assertEqual(resposta.headers['Cache-Control'], 'no-store')

    def test_estatico_pode_ir_para_o_cache(self):
        resposta = server.app.test_client().get('/static/js/socket.io.js')
        self.assertNotEqual(resposta.headers.get('Cache-Control'), 'no-store')

    def test_templates_sem_script_ou_handler_inline(self):
        pasta = os.path.join(RAIZ, 'templates')
        for raiz, _, arquivos in os.walk(pasta):
            for nome in arquivos:
                if not nome.endswith('.html'):
                    continue
                with open(os.path.join(raiz, nome), encoding='utf-8') as arquivo:
                    texto = arquivo.read()
                with self.subTest(template=nome):
                    self.assertNotRegex(texto, r'\son[a-z]+\s*=')
                    self.assertNotRegex(texto, r'<script(?![^>]*\ssrc=)')
                    self.assertNotRegex(texto, r'\sstyle\s*=')

    def test_corpo_grande_e_recusado(self):
        resposta = cliente_anonimo().post('/login', data={'usuario': 'x' * (100 * 1024), 'csrf_token': CSRF})
        self.assertEqual(resposta.status_code, 413)


class TestConfiguracao(unittest.TestCase):
    """S-03 (debug) e S-09 (SECRET_KEY)."""

    def test_debug_desligado_por_padrao_e_ligado_so_em_127(self):
        self.assertEqual(server.opcoes_de_execucao(), {'host': '0.0.0.0', 'port': 5000, 'debug': False})
        os.environ['SENTINELA_DEBUG'] = '1'
        try:
            self.assertEqual(server.opcoes_de_execucao(), {'host': '127.0.0.1', 'port': 5000, 'debug': True})
        finally:
            del os.environ['SENTINELA_DEBUG']

    def test_sem_chave_fixa_no_codigo(self):
        with open(os.path.join(RAIZ, 'server.py'), encoding='utf-8') as arquivo:
            self.assertNotIn('LJlhr3324DH1', arquivo.read())
        self.assertEqual(server.app.config['SECRET_KEY'], 'k' * 64)

    def test_chave_gerada_em_arquivo_0600_e_reutilizada(self):
        pasta = tempfile.mkdtemp(prefix='sentinela-chave-')
        original_db, original_env = auth.DATABASE_FILE, os.environ.pop('SENTINELA_SECRET_KEY')
        auth.DATABASE_FILE = os.path.join(pasta, 'x.db')
        try:
            primeira = auth.carregar_secret_key()
            caminho = os.path.join(pasta, auth.ARQUIVO_CHAVE)
            self.assertEqual(stat.S_IMODE(os.stat(caminho).st_mode), 0o600)
            self.assertEqual(auth.carregar_secret_key(), primeira)
            self.assertGreaterEqual(len(primeira), 64)
        finally:
            auth.DATABASE_FILE = original_db
            os.environ['SENTINELA_SECRET_KEY'] = original_env

    def test_chave_curta_no_ambiente_e_recusada(self):
        original = os.environ['SENTINELA_SECRET_KEY']
        os.environ['SENTINELA_SECRET_KEY'] = 'curta'
        try:
            with self.assertRaises(RuntimeError):
                auth.carregar_secret_key()
        finally:
            os.environ['SENTINELA_SECRET_KEY'] = original


class TestIntervaloWhatsApp(unittest.TestCase):
    """S-18: o intervalo mínimo só vale depois de um envio que deu certo."""

    def setUp(self):
        _envios_whatsapp.clear()
        server.ultimo_whatsapp.clear()

    def tearDown(self):
        _resultado_whatsapp['valor'] = True

    def test_falha_libera_o_intervalo(self):
        _resultado_whatsapp['valor'] = False
        server.ultimo_whatsapp[(CASA, 'botao')] = 1.0
        server.avisar_whatsapp(CASA, 'botao', 1.0)
        self.assertEqual(len(_envios_whatsapp), 1)
        self.assertNotIn((CASA, 'botao'), server.ultimo_whatsapp)

    def test_sucesso_mantem_o_intervalo(self):
        server.ultimo_whatsapp[(CASA, 'botao')] = 2.0
        server.avisar_whatsapp(CASA, 'botao', 2.0)
        self.assertEqual(server.ultimo_whatsapp[(CASA, 'botao')], 2.0)

    def test_falha_nao_apaga_marca_mais_nova(self):
        _resultado_whatsapp['valor'] = False
        server.ultimo_whatsapp[(CASA, 'botao')] = 9.0
        server.avisar_whatsapp(CASA, 'botao', 3.0)
        self.assertEqual(server.ultimo_whatsapp[(CASA, 'botao')], 9.0)

    def test_casa_sem_contato_libera_o_intervalo(self):
        server.ultimo_whatsapp[('999', 'gas')] = 4.0
        server.avisar_whatsapp('999', 'gas', 4.0)
        self.assertNotIn(('999', 'gas'), server.ultimo_whatsapp)

    def test_segundo_toque_depois_de_falha_manda_de_novo(self):
        _resultado_whatsapp['valor'] = False
        self.assertEqual(enviar_alerta('gesto').status_code, 200)
        eventlet.sleep(0.2)
        self.assertEqual(enviar_alerta('gesto').status_code, 200)
        eventlet.sleep(0.2)
        self.assertEqual(len(_envios_whatsapp), 2)


class TestArquivosEScripts(unittest.TestCase):
    """S-16 (banco 0600), S-17 (migração) e o script de operador."""

    def _ambiente(self, banco, home):
        return {'PATH': os.environ.get('PATH', '/usr/bin:/bin'), 'HOME': home, 'SENTINELA_DB': banco,
                'PYTHONDONTWRITEBYTECODE': '1', 'LANG': 'C.UTF-8'}

    def test_banco_fica_0600(self):
        self.assertEqual(stat.S_IMODE(os.stat(os.environ['SENTINELA_DB']).st_mode), 0o600)

    def test_migracao_protege_backup_e_apaga_id_telegram(self):
        pasta = tempfile.mkdtemp(prefix='sentinela-migracao-')
        banco, home = os.path.join(pasta, 'antigo.db'), os.path.join(pasta, 'home')
        os.makedirs(os.path.join(home, 'sentinela-backups'), mode=0o755)
        os.chmod(os.path.join(home, 'sentinela-backups'), 0o755)
        conexao = sqlite3.connect(banco)
        conexao.execute('CREATE TABLE pessoas (id_pessoa INTEGER PRIMARY KEY, nome VARCHAR, data_nascimento VARCHAR, '
                        'telefone VARCHAR, telefone_emergencia VARCHAR, id_telegram VARCHAR, '
                        'historico_medico VARCHAR, numero_casa VARCHAR)')
        conexao.execute("INSERT INTO pessoas (nome, id_telegram, numero_casa) VALUES ('Ana', '123456789', '3')")
        conexao.commit()
        conexao.close()
        os.chmod(banco, 0o644)

        saida = subprocess.run([sys.executable, 'migrar_whatsapp.py'], cwd=RAIZ, env=self._ambiente(banco, home),
                               capture_output=True, text=True, timeout=60)
        self.assertEqual(saida.returncode, 0, saida.stderr)
        pasta_backup = os.path.join(home, 'sentinela-backups')
        self.assertEqual(stat.S_IMODE(os.stat(pasta_backup).st_mode), 0o700)
        backups = os.listdir(pasta_backup)
        self.assertEqual(len(backups), 1)
        self.assertEqual(stat.S_IMODE(os.stat(os.path.join(pasta_backup, backups[0])).st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(os.stat(banco).st_mode), 0o600)
        conexao = sqlite3.connect(banco)
        try:
            self.assertEqual(conexao.execute('SELECT id_telegram FROM pessoas').fetchall(), [(None,)])
            tabelas = {linha[0] for linha in conexao.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            self.assertTrue({'dispositivos', 'operadores'} <= tabelas)
        finally:
            conexao.close()

    def test_criar_operador_pela_linha_de_comando(self):
        pasta = tempfile.mkdtemp(prefix='sentinela-operador-')
        banco = os.path.join(pasta, 'op.db')
        ambiente = self._ambiente(banco, pasta)
        comando = [sys.executable, 'criar_operador.py', '--usuario', 'Zelador']
        curta = subprocess.run(comando, cwd=RAIZ, env=ambiente, input='curta\ncurta\n',
                               capture_output=True, text=True, timeout=60)
        self.assertNotEqual(curta.returncode, 0)
        certa = subprocess.run(comando, cwd=RAIZ, env=ambiente, input=f'{SENHA}\n{SENHA}\n',
                               capture_output=True, text=True, timeout=60)
        self.assertEqual(certa.returncode, 0, certa.stderr)
        conexao = sqlite3.connect(banco)
        try:
            usuarios = [linha[0] for linha in conexao.execute('SELECT usuario FROM operadores')]
            senha_hash = conexao.execute('SELECT senha_hash FROM operadores').fetchone()[0]
        finally:
            conexao.close()
        self.assertEqual(usuarios, ['zelador'])
        self.assertNotIn(SENHA, senha_hash)
        self.assertEqual(stat.S_IMODE(os.stat(banco).st_mode), 0o600)


if __name__ == '__main__':
    unittest.main()
