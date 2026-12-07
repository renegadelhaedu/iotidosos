"""Teste ponta a ponta com o servidor de verdade (gunicorn + eventlet), só em 127.0.0.1.

Roda dentro da imagem do projeto, sem rede externa:
  docker run --rm --network none --read-only --tmpfs /tmp sentinela-teste python tests/e2e_servidor.py

Confere o que o test client do Flask não alcança: a checagem de origem do Socket.IO (S-11),
o handshake real com o cookie de sessão (S-01), o login pela página com o token CSRF, o
alerta assinado chegando pelo socket e o painel já conectado caindo no Sair. Nenhum contato
tem API key, então nenhum WhatsApp sai.
"""
import hashlib
import hmac
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import threading
import time

import requests
import socketio

RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PORTA = 5099
BASE = f'http://127.0.0.1:{PORTA}'
SENHA = 'senha ponta a ponta longa'
falhas = []


def conferir(condicao, descricao):
    print(('ok    ' if condicao else 'FALHA ') + descricao)
    if not condicao:
        falhas.append(descricao)


def token_csrf(html):
    achado = re.search(r'name="csrf_token" value="([^"]+)"', html)
    return achado.group(1) if achado else None


def esperar_porta(limite_s=30):
    fim = time.monotonic() + limite_s
    while time.monotonic() < fim:
        try:
            with socket.create_connection(('127.0.0.1', PORTA), timeout=1):
                return True
        except OSError:
            time.sleep(0.3)
    return False


def preparar(ambiente):
    subprocess.run([sys.executable, 'criarBD.py'], cwd=RAIZ, env=ambiente, check=True)
    subprocess.run([sys.executable, 'criar_operador.py', '--usuario', 'porteiro'], cwd=RAIZ, env=ambiente,
                   input=f'{SENHA}\n{SENHA}\n', text=True, check=True, capture_output=True)
    saida = subprocess.run([sys.executable, 'registrar_dispositivo.py', '--id', 'esp-e2e', '--casa', '3'],
                           cwd=RAIZ, env=ambiente, text=True, check=True, capture_output=True).stdout
    return re.search(r'^([0-9a-f]{64})$', saida, flags=re.MULTILINE).group(1)


def alerta(chave, contador):
    corpo = json.dumps({'dispositivo': 'esp-e2e', 'tipo': 'botao', 'contador': contador}).encode()
    assinatura = hmac.new(chave.encode('ascii'), corpo, hashlib.sha256).hexdigest()
    return requests.post(BASE + '/alerta', data=corpo, timeout=5,
                         headers={'X-Sentinela-Assinatura': assinatura, 'Content-Type': 'application/json'})


def conecta(cookie=None):
    cliente = socketio.Client(reconnection=False)
    recebidos = []
    chegou = threading.Event()
    caiu = threading.Event()

    @cliente.on('novo_alerta')
    def _(dados):
        recebidos.append(dados)
        chegou.set()

    @cliente.on('disconnect')
    def _(*_motivo):
        caiu.set()

    try:
        cliente.connect(BASE, transports=['polling'], headers={'Cookie': f'session={cookie}'} if cookie else {},
                        wait_timeout=5)
    except socketio.exceptions.ConnectionError as erro:
        return None, str(erro), recebidos, chegou, caiu
    return cliente, None, recebidos, chegou, caiu


def main():
    pasta = tempfile.mkdtemp(prefix='sentinela-e2e-')
    ambiente = {'PATH': os.environ.get('PATH', '/usr/local/bin:/usr/bin:/bin'), 'HOME': pasta, 'LANG': 'C.UTF-8',
                'SENTINELA_DB': os.path.join(pasta, 'e2e.db'), 'SENTINELA_SECRET_KEY': 'e' * 64,
                'PYTHONDONTWRITEBYTECODE': '1'}
    chave = preparar(ambiente)
    servidor = subprocess.Popen([sys.executable, '-m', 'gunicorn', '--worker-class', 'eventlet', '-w', '1',
                                 '--bind', f'127.0.0.1:{PORTA}', 'server:app'],
                                cwd=RAIZ, env=ambiente, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    try:
        conferir(esperar_porta(), 'gunicorn + eventlet subiu')

        resposta = requests.get(BASE + '/', allow_redirects=False, timeout=5)
        conferir(resposta.status_code == 302 and resposta.headers['Location'].startswith('/login'),
                 f'GET / sem login vai para /login ({resposta.status_code} {resposta.headers.get("Location")})')
        conferir("script-src 'self'" in resposta.headers.get('Content-Security-Policy', ''), 'CSP presente')

        estranha = requests.get(BASE + '/socket.io/?EIO=4&transport=polling', timeout=5,
                                headers={'Origin': 'http://site-de-fora.example'})
        conferir(estranha.status_code == 400, f'handshake com Origin de outro site recusado ({estranha.status_code})')
        mesma = requests.get(BASE + '/socket.io/?EIO=4&transport=polling', timeout=5, headers={'Origin': BASE})
        conferir(mesma.status_code == 200, f'handshake da mesma origem aceito ({mesma.status_code})')

        cliente, erro, _, _, _ = conecta()
        conferir(cliente is None, f'Socket.IO sem login recusado ({erro})')

        sessao = requests.Session()
        pagina = sessao.get(BASE + '/login', timeout=5).text
        token = token_csrf(pagina)
        conferir(token is not None, 'página de login traz o csrf_token')
        resposta = sessao.post(BASE + '/login', allow_redirects=False, timeout=10,
                               data={'usuario': 'porteiro', 'senha': SENHA, 'csrf_token': token, 'next': '/'})
        conferir(resposta.status_code == 302 and resposta.headers['Location'] == '/', 'login pela página')
        painel = sessao.get(BASE + '/', timeout=5)
        conferir(painel.status_code == 200, 'painel abre logado')
        cookie = sessao.cookies.get('session')
        conferir('HttpOnly' in resposta.headers.get('Set-Cookie', '') and 'SameSite=Lax' in resposta.headers.get('Set-Cookie', ''),
                 'cookie de sessão HttpOnly e SameSite=Lax')

        cliente, erro, recebidos, chegou, caiu = conecta(cookie)
        conferir(cliente is not None, f'Socket.IO logado conecta ({erro})')
        resposta = alerta(chave, 1)
        conferir(resposta.status_code == 200, f'alerta assinado aceito ({resposta.status_code})')
        conferir(chegou.wait(5) and recebidos[0]['casa'] == '3', f'alerta chegou pelo socket ({recebidos})')
        conferir(alerta(chave, 1).status_code == 409, 'mesmo contador recusado (replay)')

        # O painel continua aberto durante o Sair (como uma aba de monitoramento esquecida)
        token = token_csrf(painel.text)
        conferir(token is not None, 'painel traz o csrf_token do botão Sair')
        resposta = sessao.post(BASE + '/logout', data={'csrf_token': token}, allow_redirects=False, timeout=5)
        conferir(resposta.status_code == 302, f'logout ({resposta.status_code})')
        conferir(caiu.wait(5), 'Sair derruba o painel que já estava conectado')
        antes = len(recebidos)
        conferir(alerta(chave, 2).status_code == 200, 'alerta depois do Sair aceito')
        time.sleep(1)
        conferir(len(recebidos) == antes, f'painel da sessão encerrada não recebe o alerta seguinte ({recebidos[antes:]})')
        if cliente:
            cliente.disconnect()

        cliente, erro, _, _, _ = conecta(cookie)
        conferir(cliente is None, f'cookie copiado antes do logout não conecta mais ({erro})')
        copia = requests.get(BASE + '/', cookies={'session': cookie}, allow_redirects=False, timeout=5)
        conferir(copia.status_code == 302, 'cookie copiado antes do logout não abre o painel')
    finally:
        servidor.terminate()
        try:
            saida, _ = servidor.communicate(timeout=10)
        except subprocess.TimeoutExpired:
            servidor.kill()
            saida, _ = servidor.communicate()
        if falhas:
            print('--- saída do servidor (fim) ---')
            print('\n'.join(saida.splitlines()[-40:]))
    print(f'\n{len(falhas)} falha(s)')
    sys.exit(1 if falhas else 0)


if __name__ == '__main__':
    main()
