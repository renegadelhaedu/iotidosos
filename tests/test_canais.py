"""Testes dos canais de aviso por e-mail (controllers/gmail.py) e SMS (controllers/sms.py).

Rodam com a biblioteca padrão e sem rede: o smtplib e o requests são trocados por dobles.
  docker run --rm --network none -v "$PWD":/app:ro sentinela:latest \
      python -m unittest discover -s tests -p "test_canais.py" -v
"""
import io
import logging
import os
import smtplib
import ssl
import sys
import tempfile
import time
import unittest
from unittest import mock

RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, RAIZ)

import requests  # noqa: E402

# Os módulos de canal importam controllers.alerta, que importa database.dao, e o dao abre o banco no
# import. Por isso: (1) este arquivo só aponta SENTINELA_DB se ninguém apontou ainda e (2) importa os
# canais em setUpModule, depois de todos os arquivos de teste terem sido carregados. Sem isso, rodar
# junto com test_seguranca.py prenderia o banco no caminho padrão (só leitura) antes de ele definir o dele.
os.environ.setdefault('SENTINELA_DB', os.path.join(tempfile.mkdtemp(prefix='sentinela-canais-'), 'canais.db'))
gmail = sms = None


def setUpModule():
    global gmail, sms
    from controllers import gmail as modulo_gmail, sms as modulo_sms
    gmail, sms = modulo_gmail, modulo_sms

CASA = '7'
USUARIO = 'remetente@exemplo.test'
SENHA_APP = 'abcdefghijklmnop'
DEST1, DEST2 = 'um@exemplo.test', 'dois@exemplo.test'
CHAVE_BREVO = 'xkeysib-CHAVE-FALSA-DE-TESTE'
NUM1, NUM2 = '+5500000000001', '+5500000000002'
VARIAVEIS = ('GMAIL_USUARIO', 'GMAIL_SENHA_APP', 'GMAIL_DESTINATARIOS',
             'BREVO_API_KEY', 'SMS_REMETENTE', 'SMS_DESTINATARIOS')


class BaseCanal(unittest.TestCase):
    """Isola o ambiente, captura o log dos dois módulos e troca o sleep por um registro."""

    def setUp(self):
        self.ambiente = mock.patch.dict(os.environ, {}, clear=False)
        self.ambiente.start()
        for nome in VARIAVEIS:
            os.environ.pop(nome, None)
        self.pausas = []
        patch_sleep = mock.patch.object(time, 'sleep', lambda s: self.pausas.append(s))
        patch_sleep.start()
        self.addCleanup(patch_sleep.stop)
        self.addCleanup(self.ambiente.stop)

        self.saida = io.StringIO()
        self.handler = logging.StreamHandler(self.saida)
        self.niveis = {}
        for nome in ('controllers.gmail', 'controllers.sms'):
            logger = logging.getLogger(nome)
            self.niveis[nome] = logger.level
            logger.setLevel(logging.DEBUG)
            logger.addHandler(self.handler)
        gmail._ultimo_email.clear()
        sms._ultimo_sms.clear()

    def tearDown(self):
        for nome, nivel in self.niveis.items():
            logger = logging.getLogger(nome)
            logger.removeHandler(self.handler)
            logger.setLevel(nivel)

    @property
    def log(self):
        return self.saida.getvalue()


class SMTPFalso:
    """Substitui smtplib.SMTP_SSL. `roteiro` tem uma entrada por conexão: None ou a exceção a levantar."""
    historico = []
    contextos = []
    logins = []
    enviados = []
    roteiro = []
    recusados = set()
    login_aceito = True

    @classmethod
    def zerar(cls):
        cls.historico, cls.contextos, cls.logins, cls.enviados, cls.roteiro = [], [], [], [], []
        cls.recusados, cls.login_aceito = set(), True

    def __init__(self, host, porta, timeout=None, context=None):
        SMTPFalso.historico.append((host, porta, timeout))
        SMTPFalso.contextos.append(context)
        falha = SMTPFalso.roteiro.pop(0) if SMTPFalso.roteiro else None
        if falha is not None:
            raise falha

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def login(self, usuario, senha):
        SMTPFalso.logins.append((usuario, senha))
        if not SMTPFalso.login_aceito:
            # Como o servidor real, a mensagem pode trazer dados: o log do projeto não pode repeti-la
            raise smtplib.SMTPAuthenticationError(535, b'Not accepted ' + senha.encode())

    def send_message(self, mensagem):
        if mensagem['To'] in SMTPFalso.recusados:
            raise smtplib.SMTPRecipientsRefused({mensagem['To']: (550, b'no such user')})
        SMTPFalso.enviados.append((mensagem['To'], mensagem['Subject'], mensagem.get_content()))


class TestGmail(BaseCanal):

    def setUp(self):
        super().setUp()
        SMTPFalso.zerar()
        patch_smtp = mock.patch.object(smtplib, 'SMTP_SSL', SMTPFalso)
        patch_smtp.start()
        self.addCleanup(patch_smtp.stop)
        os.environ.update(GMAIL_USUARIO=USUARIO, GMAIL_SENHA_APP='abcd efgh ijkl mnop',
                          GMAIL_DESTINATARIOS=f'{DEST1}, {DEST2}')

    def test_sem_variaveis_o_canal_fica_desligado(self):
        for nome in VARIAVEIS:
            os.environ.pop(nome, None)
        gmail.avisar_por_email(CASA, 'botao')
        self.assertEqual(SMTPFalso.historico, [])

    def test_configuracao_incompleta_avisa_e_nao_conecta(self):
        os.environ.pop('GMAIL_SENHA_APP')
        gmail.avisar_por_email(CASA, 'botao')
        self.assertEqual(SMTPFalso.historico, [])
        self.assertIn('configuração incompleta', self.log)

    def test_envio_normal_uma_conexao_e_um_email_por_destinatario(self):
        gmail.avisar_por_email(CASA, 'gas')
        self.assertEqual(SMTPFalso.historico, [('smtp.gmail.com', 465, 10)])
        # os espaços do formato em que o Google mostra a senha de app são tirados
        self.assertEqual(SMTPFalso.logins, [(USUARIO, SENHA_APP)])
        self.assertEqual({e[0] for e in SMTPFalso.enviados}, {DEST1, DEST2})
        assunto, corpo = SMTPFalso.enviados[0][1], SMTPFalso.enviados[0][2]
        self.assertIn('Casa 7', assunto)
        self.assertIn('vazamento de gás', corpo)

    def test_conexao_exige_certificado_valido_do_gmail(self):
        """Sem `context`, o SMTP_SSL não confere o certificado e a senha de app iria a quem imitasse o Gmail."""
        gmail.avisar_por_email(CASA, 'botao')
        contexto = SMTPFalso.contextos[0]
        self.assertIs(contexto, gmail.CONTEXTO_TLS)
        self.assertEqual(contexto.verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(contexto.check_hostname)
        self.assertGreater(contexto.cert_store_stats()['x509_ca'], 0)

    def test_intervalo_minimo_por_casa_e_tipo(self):
        gmail.avisar_por_email(CASA, 'gas')
        gmail.avisar_por_email(CASA, 'gas')
        self.assertEqual(len(SMTPFalso.historico), 1)
        gmail.avisar_por_email(CASA, 'botao')
        self.assertEqual(len(SMTPFalso.historico), 2)

    def test_login_recusado_nao_repete_e_libera_o_intervalo(self):
        SMTPFalso.login_aceito = False
        gmail.avisar_por_email(CASA, 'botao')
        self.assertEqual(len(SMTPFalso.historico), 1)
        self.assertEqual(self.pausas, [])
        self.assertNotIn((CASA, 'botao'), gmail._ultimo_email)
        self.assertIn('recusou o login', self.log)
        self.assertNotIn(SENHA_APP, self.log)

    def test_falha_passageira_tenta_de_novo_com_espera(self):
        SMTPFalso.roteiro = [ConnectionError('a'), ConnectionError('b')]
        gmail.avisar_por_email(CASA, 'botao')
        self.assertEqual(len(SMTPFalso.historico), 3)
        self.assertEqual(self.pausas, [30, 30])
        self.assertEqual({e[0] for e in SMTPFalso.enviados}, {DEST1, DEST2})

    def test_esgotadas_as_tentativas_desiste_e_libera_o_intervalo(self):
        SMTPFalso.roteiro = [ConnectionError(), ConnectionError(), ConnectionError()]
        gmail.avisar_por_email(CASA, 'botao')
        self.assertEqual(len(SMTPFalso.historico), 3)
        self.assertIn('desistiu após 3 tentativas', self.log)
        self.assertNotIn((CASA, 'botao'), gmail._ultimo_email)

    def test_destinatario_recusado_sai_da_lista_e_os_outros_recebem(self):
        SMTPFalso.recusados = {DEST1}
        gmail.avisar_por_email(CASA, 'botao')
        self.assertEqual([e[0] for e in SMTPFalso.enviados], [DEST2])
        self.assertEqual(len(SMTPFalso.historico), 1)
        self.assertEqual(self.pausas, [])
        self.assertIn((CASA, 'botao'), gmail._ultimo_email)

    def test_o_log_nao_vaza_senha_nem_enderecos(self):
        texto = f'falha com {SENHA_APP} e {DEST1} e {USUARIO}'
        SMTPFalso.roteiro = [OSError(texto), OSError(texto), OSError(texto)]
        gmail.avisar_por_email(CASA, 'botao')
        self.assertIn('OSError', self.log)
        for segredo in (SENHA_APP, 'exemplo.test'):
            self.assertNotIn(segredo, self.log)


class Resposta:
    def __init__(self, status, corpo=None):
        self.status_code = status
        self._corpo = corpo

    def json(self):
        if self._corpo is None:
            raise ValueError('sem json')
        return self._corpo


class TestSms(BaseCanal):

    def setUp(self):
        super().setUp()
        self.chamadas = []
        self.respostas = {}  # número -> lista de Resposta/exceção; vazio = sempre 201
        patch_post = mock.patch.object(requests, 'post', self._post)
        patch_post.start()
        self.addCleanup(patch_post.stop)
        os.environ.update(BREVO_API_KEY=CHAVE_BREVO, SMS_REMETENTE='Sentinela',
                          SMS_DESTINATARIOS=f'{NUM1}, {NUM2}')

    def _post(self, url, **kwargs):
        self.chamadas.append((url, kwargs))
        roteiro = self.respostas.get(kwargs['json']['recipient'])
        resposta = roteiro.pop(0) if roteiro else Resposta(201)
        if isinstance(resposta, Exception):
            raise resposta
        return resposta

    def test_sem_variaveis_o_canal_fica_desligado(self):
        for nome in VARIAVEIS:
            os.environ.pop(nome, None)
        sms.avisar_por_sms(CASA, 'botao')
        self.assertEqual(self.chamadas, [])

    def test_configuracao_incompleta_avisa_e_nao_envia(self):
        os.environ.pop('SMS_REMETENTE')
        sms.avisar_por_sms(CASA, 'botao')
        self.assertEqual(self.chamadas, [])
        self.assertIn('configuração incompleta', self.log)

    def test_envio_normal_um_sms_por_numero_so_com_ascii(self):
        sms.avisar_por_sms(CASA, 'gas')
        self.assertEqual(len(self.chamadas), 2)
        url, kwargs = self.chamadas[0]
        self.assertEqual(url, 'https://api.brevo.com/v3/transactionalSMS/send')
        self.assertEqual(kwargs['headers']['api-key'], CHAVE_BREVO)
        self.assertEqual(kwargs['timeout'], 10)
        self.assertEqual({c[1]['json']['recipient'] for c in self.chamadas}, {NUM1, NUM2})
        corpo = kwargs['json']
        self.assertEqual(corpo['sender'], 'Sentinela')
        self.assertEqual(corpo['type'], 'transactional')
        self.assertEqual(corpo['content'], 'SENTINELA: Casa 7 - vazamento de gas detectado.')
        self.assertLessEqual(len(corpo['content']), 160)

    def test_todos_os_rotulos_cabem_em_um_sms_sem_acento(self):
        for tipo in ('botao', 'gas', 'gesto'):
            sms._ultimo_sms.clear()
            self.chamadas.clear()
            sms.avisar_por_sms('999', tipo)
            conteudo = self.chamadas[0][1]['json']['content']
            self.assertTrue(conteudo.isascii(), conteudo)
            self.assertLessEqual(len(conteudo), 160)

    def test_intervalo_minimo_por_casa_e_tipo(self):
        sms.avisar_por_sms(CASA, 'gas')
        sms.avisar_por_sms(CASA, 'gas')
        self.assertEqual(len(self.chamadas), 2)
        sms.avisar_por_sms(CASA, 'botao')
        self.assertEqual(len(self.chamadas), 4)

    def test_erro_de_configuracao_nao_repete_e_libera_o_intervalo(self):
        self.respostas = {NUM1: [Resposta(401, {'code': 'unauthorized'})],
                          NUM2: [Resposta(401, {'code': 'unauthorized'})]}
        sms.avisar_por_sms(CASA, 'botao')
        self.assertEqual(len(self.chamadas), 2)
        self.assertEqual(self.pausas, [])
        self.assertNotIn((CASA, 'botao'), sms._ultimo_sms)
        self.assertIn("401 'unauthorized'", self.log)

    def test_falha_passageira_tenta_de_novo_sem_atrasar_o_outro_numero(self):
        self.respostas = {NUM1: [Resposta(500), Resposta(429), Resposta(201)]}
        sms.avisar_por_sms(CASA, 'botao')
        por_numero = [c[1]['json']['recipient'] for c in self.chamadas]
        self.assertEqual(por_numero.count(NUM1), 3)
        self.assertEqual(por_numero.count(NUM2), 1)
        self.assertEqual(self.pausas, [30, 30])
        self.assertIn((CASA, 'botao'), sms._ultimo_sms)

    def test_o_log_nao_vaza_chave_nem_numeros(self):
        erro = requests.ConnectionError(f'falha {CHAVE_BREVO} {NUM1} {NUM2}')
        self.respostas = {NUM1: [erro, erro, erro], NUM2: [erro, erro, erro]}
        sms.avisar_por_sms(CASA, 'botao')
        self.assertEqual(len(self.chamadas), 6)
        self.assertIn('ConnectionError', self.log)
        self.assertIn('desistiu após 3 tentativas', self.log)
        for segredo in (CHAVE_BREVO, 'xkeysib', '+5500000000'):
            self.assertNotIn(segredo, self.log)

    def test_so_ascii_tira_acentos_e_cedilha(self):
        self.assertEqual(sms._so_ascii('botão de alerta, vazamento de gás, ação'),
                         'botao de alerta, vazamento de gas, acao')


if __name__ == '__main__':
    unittest.main()
