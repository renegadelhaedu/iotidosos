"""Migra o condominio.db para a troca Telegram -> WhatsApp (CallMeBot).

Rode na mesma pasta de onde o servidor roda (o banco é procurado como no database/dao.py),
com o servidor parado. Pode rodar mais de uma vez: só altera o que ainda falta.

- Faz backup em ~/sentinela-backups/ antes de mexer e confere a cópia byte a byte.
- Adiciona a coluna pessoas.callmebot_apikey se ela não existir.
- Apaga os valores da coluna antiga pessoas.id_telegram (a coluna fica, vazia): o sistema não
  usa mais o Telegram e os IDs são dados pessoais (LGPD, minimização). O backup guarda a cópia.
- Cria a tabela dispositivos e a de operadores (e as demais, se o banco ainda não existir).
- Deixa o banco, a pasta de backups e o backup legíveis só pelo dono.
"""
import datetime
import filecmp
import os
import shutil
import sys

from sqlalchemy import inspect, text

from database.dao import DATABASE_FILE, engine, restringir_permissao_do_banco
from database.models_db import Base


def fazer_backup(caminho_db):
    """Copia o banco para ~/sentinela-backups/ e devolve o caminho da cópia conferida."""
    pasta = os.path.expanduser("~/sentinela-backups")
    # O banco tem dado de saúde e API keys: pasta 0700 e cópia 0600. O mode do makedirs só vale
    # para pasta nova, e o copy2 copiaria a permissão do banco, por isso os chmod explícitos.
    os.makedirs(pasta, mode=0o700, exist_ok=True)
    if os.name == 'posix':
        os.chmod(pasta, 0o700)
    base = os.path.join(pasta, f"condominio.db.bak-{datetime.date.today():%Y-%m-%d}-migracao-whatsapp")
    # Nunca sobrescreve um backup: rodar de novo no mesmo dia não pode apagar a cópia de antes da migração
    destino = base
    numero = 2
    while os.path.exists(destino):
        destino = f"{base}-{numero}"
        numero += 1
    shutil.copy2(caminho_db, destino)
    if os.name == 'posix':
        os.chmod(destino, 0o600)
    if not filecmp.cmp(caminho_db, destino, shallow=False):
        sys.exit(f"ERRO: o backup {destino} não ficou igual ao banco. Nada foi alterado.")
    print(f"Backup conferido: {destino}")
    return destino


def main():
    caminho_db = os.path.abspath(DATABASE_FILE)
    backup = None
    if os.path.exists(caminho_db):
        print(f"Banco encontrado: {caminho_db}")
        backup = fazer_backup(caminho_db)
    else:
        print(f"Banco não encontrado em {caminho_db}: será criado com as tabelas novas.")

    tabelas = inspect(engine).get_table_names()
    if "pessoas" in tabelas:
        colunas = [coluna["name"] for coluna in inspect(engine).get_columns("pessoas")]
        if "callmebot_apikey" in colunas:
            print("Coluna pessoas.callmebot_apikey já existe: nada a fazer.")
        else:
            with engine.begin() as conexao:
                conexao.execute(text("ALTER TABLE pessoas ADD COLUMN callmebot_apikey VARCHAR"))
            print("Coluna pessoas.callmebot_apikey adicionada.")
        if "id_telegram" in colunas:
            with engine.begin() as conexao:
                apagados = conexao.execute(
                    text("UPDATE pessoas SET id_telegram = NULL WHERE id_telegram IS NOT NULL")).rowcount
            print(f"Coluna antiga pessoas.id_telegram: {apagados} valor(es) apagado(s); a coluna fica vazia.")

    # create_all só cria o que não existe: aqui, dispositivos e operadores (ou tudo, num banco novo)
    Base.metadata.create_all(engine)
    restringir_permissao_do_banco()
    tabelas_criadas = sorted(set(inspect(engine).get_table_names()) - set(tabelas))
    if tabelas_criadas:
        print(f"Tabelas criadas: {', '.join(tabelas_criadas)}")
    else:
        print("Nenhuma tabela nova: todas já existiam.")
    print("Migração concluída.")
    if backup:
        print(f"Depois de conferir que o sistema funciona, apague o backup (ele tem dados de saúde, "
              f"IDs do Telegram e chaves): {backup}")


if __name__ == "__main__":
    main()
