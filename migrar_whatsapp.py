"""Migra o condominio.db para a troca Telegram -> WhatsApp (CallMeBot).

Rode na mesma pasta de onde o servidor roda (o banco é procurado como no database/dao.py),
com o servidor parado. Pode rodar mais de uma vez: só altera o que ainda falta.

- Faz backup em ~/sentinela-backups/ antes de mexer e confere a cópia byte a byte.
- Adiciona a coluna pessoas.callmebot_apikey se ela não existir.
- Cria a tabela dispositivos (e as demais, se o banco ainda não existir).
A coluna antiga pessoas.id_telegram é mantida no arquivo, só não é mais usada.
"""
import datetime
import filecmp
import os
import shutil
import sys

from sqlalchemy import inspect, text

from database.dao import DATABASE_FILE, engine
from database.models_db import Base


def fazer_backup(caminho_db):
    pasta = os.path.expanduser("~/sentinela-backups")
    # 0o700: o banco tem dado de saúde e API keys, o backup não pode ficar legível para outros usuários
    os.makedirs(pasta, mode=0o700, exist_ok=True)
    base = os.path.join(pasta, f"condominio.db.bak-{datetime.date.today():%Y-%m-%d}-migracao-whatsapp")
    # Nunca sobrescreve um backup: rodar de novo no mesmo dia não pode apagar a cópia de antes da migração
    destino = base
    numero = 2
    while os.path.exists(destino):
        destino = f"{base}-{numero}"
        numero += 1
    shutil.copy2(caminho_db, destino)
    if not filecmp.cmp(caminho_db, destino, shallow=False):
        sys.exit(f"ERRO: o backup {destino} não ficou igual ao banco. Nada foi alterado.")
    print(f"Backup conferido: {destino}")


def main():
    caminho_db = os.path.abspath(DATABASE_FILE)
    if os.path.exists(caminho_db):
        print(f"Banco encontrado: {caminho_db}")
        fazer_backup(caminho_db)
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
            print("Coluna antiga pessoas.id_telegram mantida no arquivo (não é mais usada pelo sistema).")

    # create_all só cria o que não existe: aqui, a tabela dispositivos (ou tudo, num banco novo)
    Base.metadata.create_all(engine)
    tabelas_criadas = sorted(set(inspect(engine).get_table_names()) - set(tabelas))
    if tabelas_criadas:
        print(f"Tabelas criadas: {', '.join(tabelas_criadas)}")
    else:
        print("Nenhuma tabela nova: todas já existiam.")
    print("Migração concluída.")


if __name__ == "__main__":
    main()
