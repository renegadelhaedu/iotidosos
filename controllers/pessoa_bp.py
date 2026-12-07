from types import SimpleNamespace

from flask import Blueprint, render_template, request, jsonify, redirect, url_for
from database.dao import PessoaDAO, Session
from models.pessoa import Pessoa
from controllers.validacao import validar_dados_pessoa, validar_apikey, ERRO_APIKEY_SEM_TELEFONE

pessoa_bp = Blueprint('pessoa', __name__, url_prefix='/pessoa')


def get_session():
    # O mesmo banco do resto do servidor (database/dao.py, que respeita SENTINELA_DB).
    # Antes este arquivo tinha um engine próprio, preso a 'condominio.db' e com echo do SQL.
    return Session()


@pessoa_bp.route('/homepessoa')
def home_page():
    return render_template('pessoa/homepessoa.html')


@pessoa_bp.route('/')
def listar_pessoas():
    session = get_session()
    try:
        dao = PessoaDAO(session)
        pessoas = dao.obter_todas_pessoas()
        return render_template('pessoa/lista.html', pessoas=pessoas)
    finally:
        session.close()


@pessoa_bp.route('/modal/<int:id>')
def detalhes_modal_pessoa(id):

    session = get_session()
    try:
        dao = PessoaDAO(session)
        pessoa = dao.obter_pessoa_por_id(id)
        if not pessoa:
            return render_template('pessoa/erro.html', mensagem="Pessoa não encontrada"), 404

        return render_template('pessoa/detalhesmodal.html', pessoa=pessoa)
    finally:
        session.close()

@pessoa_bp.route('/<int:id>')
def detalhes_pessoa(id):
    session = get_session()
    try:
        dao = PessoaDAO(session)
        pessoa = dao.obter_pessoa_por_id(id)
        if not pessoa:
            return render_template('pessoa/erro.html', mensagem="Pessoa não encontrada"), 404

        return render_template('pessoa/detalhes.html', pessoa=pessoa)
    finally:
        session.close()


@pessoa_bp.route('/cadastrar', methods=['GET', 'POST'])
def cadastrar_pessoa():
    if request.method == 'POST':
        dados, erros = validar_dados_pessoa(request.form)
        # Campo em branco vira None (NULL): contato sem API key não recebe WhatsApp
        apikey, erro_apikey = validar_apikey(request.form.get('callmebot_apikey'))
        if erro_apikey:
            erros.append(erro_apikey)
        elif apikey and not dados['telefone_emergencia']:
            erros.append(ERRO_APIKEY_SEM_TELEFONE)
        if erros:
            # Reexibe o que foi digitado (menos a API key, que nunca volta para a tela)
            return render_template('pessoa/cadastropessoa.html', erros=erros, dados=dados), 400

        session = get_session()
        try:
            nova_pessoa = Pessoa(id_pessoa=None, callmebot_apikey=apikey, **dados)
            dao = PessoaDAO(session)
            dao.salvar_pessoa(nova_pessoa)

            return render_template('pessoa/homepessoa.html')
        finally:
            session.close()

    return render_template('pessoa/cadastropessoa.html', erros=[], dados={})


@pessoa_bp.route('/editar/<int:id>', methods=['GET', 'POST'])
def editar_pessoa(id):
    session = get_session()
    try:
        dao = PessoaDAO(session)
        pessoa_db = dao.obter_pessoa_por_id(id)
        if not pessoa_db:
            return render_template('pessoa/erro.html', mensagem="Pessoa não encontrada"), 404

        if request.method == 'POST':
            # Só os seis campos validados podem ser alterados pelo formulário. Repassar o
            # request.form inteiro deixaria quem envia o POST gravar qualquer coluna (ex.: id_pessoa).
            dados_novos, erros = validar_dados_pessoa(request.form)
            # A tela nunca mostra a API key salva: campo em branco mantém a atual;
            # a caixa "remover" apaga a key
            remover_apikey = request.form.get('remover_apikey') == '1'
            nova_apikey, erro_apikey = validar_apikey(request.form.get('callmebot_apikey'))
            if erro_apikey:
                erros.append(erro_apikey)
            if remover_apikey:
                apikey_final = None
            else:
                apikey_final = nova_apikey or pessoa_db.callmebot_apikey
            if apikey_final and not dados_novos['telefone_emergencia'] and not erro_apikey:
                erros.append(ERRO_APIKEY_SEM_TELEFONE)
            if erros:
                # Reexibe o que foi digitado; da API key a tela só sabe se existe uma salva
                pessoa_tela = SimpleNamespace(id_pessoa=pessoa_db.id_pessoa,
                                              callmebot_apikey=bool(pessoa_db.callmebot_apikey),
                                              **dados_novos)
                return render_template('pessoa/editar.html', pessoa=pessoa_tela, erros=erros), 400

            if remover_apikey:
                dados_novos['callmebot_apikey'] = None
            elif nova_apikey:
                dados_novos['callmebot_apikey'] = nova_apikey
            dao.atualizar_pessoa(pessoa_db, dados_novos)

            return redirect(url_for('pessoa.listar_pessoas'))

        return render_template('pessoa/editar.html', pessoa=pessoa_db, erros=[])
    finally:
        session.close()


@pessoa_bp.route('/excluir/<int:id>', methods=['POST'])
def excluir_pessoa(id):
    session = get_session()
    try:
        dao = PessoaDAO(session)
        excluido = dao.excluir_pessoa(id)
        if excluido:
            return redirect(url_for('pessoa.listar_pessoas'))
        else:
            return render_template('pessoa/erro.html', mensagem="Pessoa não removida"), 404

    finally:
        session.close()


@pessoa_bp.route('/api/pessoas', methods=['GET'])
def api_listar_pessoas():
    """API para listar todas as pessoas (JSON)"""
    session = get_session()
    try:
        dao = PessoaDAO(session)
        pessoas = dao.obter_todas_pessoas()
        return jsonify([{
            'id_pessoa': p.id_pessoa,
            'nome': p.nome,
            'data_nascimento': p.data_nascimento,
            'telefone': p.telefone,
            'telefone_emergencia': p.telefone_emergencia,
            'historico_medico': p.historico_medico,
            'numero_casa': p.numero_casa
        } for p in pessoas])
    finally:
        session.close()


@pessoa_bp.route('/api/pessoas/<int:id>', methods=['GET'])
def api_detalhes_pessoa(id):

    session = get_session()
    try:
        dao = PessoaDAO(session)
        pessoa = dao.obter_pessoa_por_id(id)
        if not pessoa:
            return jsonify({"erro": "Pessoa não encontrada"}), 404

        return jsonify({
            'id_pessoa': pessoa.id_pessoa,
            'nome': pessoa.nome,
            'data_nascimento': pessoa.data_nascimento,
            'telefone': pessoa.telefone,
            'telefone_emergencia': pessoa.telefone_emergencia,
            'historico_medico': pessoa.historico_medico,
            'numero_casa': pessoa.numero_casa
        })
    finally:
        session.close()


@pessoa_bp.route('/por-casa/<numero_casa>')
def pessoas_por_casa(numero_casa):

    session = get_session()
    try:
        dao = PessoaDAO(session)
        pessoas = dao.obter_pessoas_por_casa(numero_casa)
        return render_template('pessoa/lista.html', pessoas=pessoas, casa_filtrada=numero_casa)
    finally:
        session.close()
