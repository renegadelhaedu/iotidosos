"""Painéis de monitoramento abertos (conexões Socket.IO) e a sessão de login de cada um.

O Socket.IO só confere a sessão no connect (server.py). Sem este registro, um painel aberto
antes do Sair, da troca de senha ou da remoção do operador seguiria recebendo os alertas.
A versão de sessão de cada painel é conferida de novo no banco:
- antes de cada alerta: o painel cuja sessão acabou não recebe o alerta e é desconectado;
- no logout: o painel da sessão encerrada cai na hora e o condominio.js leva ao login, em vez
  de a aba seguir mostrando "Conectado" sem receber mais nada.
Troca de senha e remoção pelo criar_operador.py rodam em outro processo; o painel cai no
alerta seguinte.
"""
import logging

from flask import current_app

from database.dao import OperadorDAO, Session

logger = logging.getLogger(__name__)

# sid do Socket.IO -> (id do operador, versão de sessão com que o painel conectou)
_paineis = {}


def registrar(sid, id_operador, versao):
    _paineis[sid] = (id_operador, versao)


def esquecer(sid):
    _paineis.pop(sid, None)


def _separar_por_sessao():
    """Devolve (sids com sessão válida, sids cuja sessão acabou), com uma consulta por operador."""
    paineis = list(_paineis.items())
    if not paineis:
        return [], []
    db = Session()
    try:
        dao = OperadorDAO(db)
        versao_atual = {}
        for id_operador in {id_operador for id_operador, _ in _paineis.values()}:
            operador = dao.obter_por_id(id_operador)
            versao_atual[id_operador] = operador.sessao_versao if operador else None
    finally:
        db.close()
    validos, encerrados = [], []
    for sid, (id_operador, versao) in paineis:
        if versao is not None and versao == versao_atual.get(id_operador):
            validos.append(sid)
        else:
            encerrados.append(sid)
    return validos, encerrados


def _desconectar(sids):
    servidor = current_app.extensions['socketio'].server
    for sid in sids:
        esquecer(sid)
        logger.info("Painel %s desconectado: a sessão de login dele acabou", sid)
        servidor.disconnect(sid, namespace='/')


def emitir(evento, dados):
    """Emite o evento só para os painéis com sessão válida e desconecta os outros."""
    validos, encerrados = _separar_por_sessao()
    socketio = current_app.extensions['socketio']
    for sid in validos:
        socketio.emit(evento, dados, to=sid)
    _desconectar(encerrados)


def desconectar_sessoes_encerradas():
    """Chamado logo depois do logout, que já gravou uma versão de sessão nova."""
    _, encerrados = _separar_por_sessao()
    _desconectar(encerrados)
