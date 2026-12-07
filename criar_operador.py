"""Cria um operador do painel, troca a senha de um existente ou remove um.

Uso (na mesma pasta de onde o servidor roda; no Docker: docker compose exec sentinela python criar_operador.py ...):
  python criar_operador.py --usuario porteiro            # cria, ou troca a senha se já existir
  python criar_operador.py --usuario porteiro --remover  # remove o operador

A senha é pedida no terminal: não aparece na tela nem fica no histórico do shell.
Trocar a senha ou remover o operador derruba na hora as sessões abertas dele.
"""
import argparse
import getpass
import sys

from werkzeug.security import generate_password_hash

from controllers.auth import USUARIO_FORMATO, SENHA_MIN, validar_senha
from database.dao import Base, OperadorDAO, Session, engine, restringir_permissao_do_banco


def main():
    parser = argparse.ArgumentParser(description="Cria, atualiza ou remove um operador do painel Sentinela.")
    parser.add_argument("--usuario", required=True, help="nome de login, ex.: porteiro")
    parser.add_argument("--remover", action="store_true", help="remove o operador em vez de definir a senha")
    args = parser.parse_args()

    usuario = args.usuario.strip().lower()
    if not USUARIO_FORMATO.fullmatch(usuario):
        parser.error("--usuario deve ter de 3 a 32 caracteres: letras minúsculas, números, ponto, hífen ou _")

    # Banco antigo: cria a tabela operadores (create_all não mexe nas tabelas que já existem)
    Base.metadata.create_all(engine)
    restringir_permissao_do_banco()

    session = Session()
    try:
        dao = OperadorDAO(session)
        if args.remover:
            if not dao.remover(usuario):
                sys.exit(f"Operador {usuario} não existe. Nada foi alterado.")
            print(f"Operador {usuario} removido.")
            return

        existia = dao.obter_por_usuario(usuario) is not None
        print(f"Senha de {usuario}: pelo menos {SENHA_MIN} caracteres; pode ser uma frase.")
        senha = getpass.getpass("Senha: ")
        erro = validar_senha(senha, usuario)
        if erro:
            sys.exit(f"{erro} Nada foi alterado.")
        if getpass.getpass("Repita a senha: ") != senha:
            sys.exit("As senhas não conferem. Nada foi alterado.")
        dao.salvar(usuario, generate_password_hash(senha))
    finally:
        session.close()

    if existia:
        print(f"Senha de {usuario} trocada; as sessões abertas dele foram encerradas.")
    else:
        print(f"Operador {usuario} criado. Entre no painel em /login.")


if __name__ == "__main__":
    main()
